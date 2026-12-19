"""Atlas – recognise the owner's voice (speaker verification), on-device.

You read a few sentences once; Atlas keeps a 'voiceprint' (an average speaker
embedding) in ~/.jarvis/voiceid. After that each thing the mic hears is scored
against it, and speech that isn't yours (other people, TV, phone videos, Atlas's
own voice) is ignored before it's even transcribed.

Model: WeSpeaker ResNet34 trained on VoxCeleb (≈26 MB, runs on the CPU in a few
tens of milliseconds) via sherpa-onnx. Downloaded on first set-up.
Needs: pip install sherpa-onnx
"""
from __future__ import annotations

import json
import threading
import time
import urllib.request
from pathlib import Path

import atlas_audio

MODEL_NAME = "wespeaker_en_voxceleb_resnet34.onnx"
MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
             "speaker-recongition-models/" + MODEL_NAME)   # (sic: that's the release's name)
DIR = atlas_audio.DATA_DIR / "voiceid"
MODEL = DIR / MODEL_NAME
PRINT = DIR / "voiceprint.json"
RATE = 16000

# Scores are cosine similarity, 0–1. Your own voice through the same mic is usually
# 0.6–0.9; other people 0.0–0.35; your voice replayed through a speaker ~0.5–0.65.
DEFAULT_THRESHOLD = 0.50
SHORT_RELIEF = 0.15        # a 1-word clip ("yes") scores lower, so it needs a bit less
MIN_SECS = 0.4             # shorter than this: too little to judge, let it through
LEARN_ABOVE = 0.12         # learn from clips that beat the threshold by this much…
LEARN_MIN_SECS = 2.0       # …and are long enough to be reliable
MAX_LEARNED = 40

PHRASES = [
    "Atlas, what's on my calendar for tomorrow morning?",
    "The quick brown fox jumps over the lazy dog by the river.",
    "Could you read me back the notes I saved yesterday afternoon?",
    "Set a timer for twenty minutes, then remind me to check the oven.",
    "I'd like a short summary of the documents in my projects folder.",
    "On Sunday we're going for a long walk along the coast, weather permitting.",
]


def available() -> bool:
    try:
        import sherpa_onnx  # noqa: F401
        return True
    except ImportError:
        return False


class VoiceID:
    _shared = None

    @classmethod
    def shared(cls) -> "VoiceID":
        if cls._shared is None:
            cls._shared = cls()
        return cls._shared

    def __init__(self):
        import numpy as np
        self.np = np
        self.lock = threading.Lock()
        self.ex = None
        s = atlas_audio.load_settings()
        self.enabled = bool(s.get("voiceid_enabled", False))
        self.threshold = float(s.get("voiceid_threshold", DEFAULT_THRESHOLD))
        self.learn = bool(s.get("voiceid_learn", True))
        self.ref = None          # the voiceprint (unit vector)
        self.base = []           # embeddings from the set-up recordings
        self.learned = []        # embeddings picked up in use (adapts to room / mic / cold)
        self.last = None         # last check: {score, needed, ok, secs, at}
        self._load()

    # -- storage --------------------------------------------------------------------
    def _load(self):
        try:
            d = json.loads(PRINT.read_text())
            self.base = [self.np.array(e, dtype=self.np.float32) for e in d.get("base", [])]
            self.learned = [self.np.array(e, dtype=self.np.float32) for e in d.get("learned", [])]
            self._rebuild()
        except (OSError, ValueError, KeyError):
            pass

    def _save(self):
        DIR.mkdir(parents=True, exist_ok=True)
        PRINT.write_text(json.dumps({
            "created": time.strftime("%Y-%m-%d %H:%M"),
            "base": [e.round(5).tolist() for e in self.base],
            "learned": [e.round(5).tolist() for e in self.learned[-MAX_LEARNED:]]}))

    def _rebuild(self):
        np = self.np
        if not self.base:
            self.ref = None
            return
        # the set-up recordings count for at least half, whatever's been learned since
        base = np.mean(self.base, axis=0)
        if self.learned:
            v = 0.5 * base / np.linalg.norm(base) + 0.5 * np.mean(self.learned[-MAX_LEARNED:], axis=0)
            w = min(1.0, len(self.learned) / 10)          # ease learning in
            v = (1 - w) * base / np.linalg.norm(base) + w * v
        else:
            v = base
        self.ref = v / np.linalg.norm(v)

    def settings(self, enabled=None, threshold=None, learn=None):
        if enabled is not None:
            self.enabled = bool(enabled) and self.trained()
        if threshold is not None:
            self.threshold = min(0.8, max(0.2, float(threshold)))
        if learn is not None:
            self.learn = bool(learn)
        atlas_audio.save_settings(voiceid_enabled=self.enabled, voiceid_threshold=self.threshold,
                                  voiceid_learn=self.learn)

    def reset(self):
        with self.lock:
            self.base, self.learned, self.ref = [], [], None
            try:
                PRINT.unlink()
            except OSError:
                pass
        self.settings(enabled=False)

    # -- model --------------------------------------------------------------------------
    def ensure_model(self, on_status=None):
        if not MODEL.exists():
            DIR.mkdir(parents=True, exist_ok=True)
            if on_status:
                on_status("Downloading the voice-recognition model (26 MB, one time only)…")
            tmp = MODEL.with_suffix(".part")
            urllib.request.urlretrieve(MODEL_URL, tmp)
            if tmp.stat().st_size < 5_000_000:
                tmp.unlink()
                raise RuntimeError("the voice model download looks incomplete; try again")
            tmp.rename(MODEL)
        if self.ex is None:
            import sherpa_onnx
            cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(MODEL), num_threads=2)
            self.ex = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)

    def embed(self, audio):
        """audio: float32 mono at 16 kHz → unit-length speaker embedding."""
        np = self.np
        self.ensure_model()
        a = np.asarray(audio, dtype=np.float32)
        peak = float(np.max(np.abs(a))) if len(a) else 0.0
        if peak > 0:
            a = a * (0.7 / peak)          # level doesn't matter to us, only the voice
        with self.lock:
            st = self.ex.create_stream()
            st.accept_waveform(RATE, a)
            st.input_finished()
            e = np.array(self.ex.compute(st), dtype=np.float32)
        return e / (np.linalg.norm(e) or 1.0)

    # -- set-up -----------------------------------------------------------------------
    def trained(self) -> bool:
        return self.ref is not None

    def enroll(self, clips: list) -> dict:
        """Build the voiceprint from the set-up recordings (16 kHz arrays)."""
        np = self.np
        embs = [self.embed(c) for c in clips if len(c) >= RATE * 1.0]
        if len(embs) < 3:
            raise ValueError("I need at least three clear recordings of a second or more.")
        mean = np.mean(embs, axis=0)
        mean /= np.linalg.norm(mean)
        fit = [float(e @ mean) for e in embs]
        # drop one odd recording out (a cough, someone else talking), if there's one
        if len(embs) > 3 and min(fit) < 0.55:
            i = int(np.argmin(fit))
            embs.pop(i)
            fit.pop(i)
            mean = np.mean(embs, axis=0)
            mean /= np.linalg.norm(mean)
            fit = [float(e @ mean) for e in embs]
        with self.lock:
            self.base, self.learned = embs, []
            self._rebuild()
            self._save()
        self.settings(enabled=True)
        return {"samples": len(embs), "consistency": round(min(fit), 2)}

    # -- in use -------------------------------------------------------------------------
    def needed(self, secs: float) -> float:
        """Short clips score lower even for you, so they need a little less."""
        relief = SHORT_RELIEF * max(0.0, min(1.0, (2.0 - secs) / 1.2))
        return round(self.threshold - relief, 3)

    def score(self, audio) -> float:
        return float(self.embed(audio) @ self.ref)

    def check(self, audio) -> dict:
        """Is this the owner speaking? Returns {ok, score, needed, secs, skipped}."""
        secs = len(audio) / RATE
        if not (self.enabled and self.trained()):
            return {"ok": True, "skipped": "off"}
        if secs < MIN_SECS:
            return {"ok": True, "skipped": "too short", "secs": round(secs, 2)}
        try:
            e = self.embed(audio)
        except Exception as ex:  # noqa: BLE001 – never block the mic over this
            return {"ok": True, "skipped": f"error: {ex}"}
        s = float(e @ self.ref)
        need = self.needed(secs)
        ok = s >= need
        if ok and self.learn and secs >= LEARN_MIN_SECS and s >= self.threshold + LEARN_ABOVE:
            with self.lock:
                self.learned.append(e)
                self.learned = self.learned[-MAX_LEARNED:]
                self._rebuild()
                self._save()
        self.last = {"ok": ok, "score": round(s, 3), "needed": need, "secs": round(secs, 1),
                     "at": time.time()}
        return dict(self.last)

    def status(self) -> dict:
        return {"available": available(), "model": MODEL.exists(), "trained": self.trained(),
                "enabled": self.enabled, "threshold": self.threshold, "learn": self.learn,
                "samples": len(self.base), "learned": len(self.learned), "last": self.last,
                "phrases": PHRASES}
