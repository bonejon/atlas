"""
Audio in and out for the assistant.

Why it's built this way (to avoid pops and clicks):
  * One speaker stream and one microphone stream are opened ONCE and stay open.
    Opening/closing streams per sentence makes the audio hardware click.
  * Both run at the Mac's native sample rate (usually 48 kHz). Asking the hardware
    for 16/24 kHz can make macOS reconfigure the device, which also clicks. We
    convert sample rates ourselves instead.
  * Speech is faded in/out by a few milliseconds and never clipped.

Voices:
  say     Apple's voices (default on a Mac). Download Premium voices for Siri-like
          quality: System Settings → Accessibility → Spoken Content → System voice →
          Manage Voices.
  kokoro  Open-source neural voice (pip install kokoro-onnx).
  pyttsx3 Windows / Linux system voices.

Choices made in the app's Voices panel are saved to ~/.atlas/settings.json and
take priority over environment variables.
"""

import json
import os
import platform
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from difflib import SequenceMatcher
from pathlib import Path

DATA_DIR = Path(os.getenv("ATLAS_HOME", Path.home() / ".atlas"))
SETTINGS_FILE = DATA_DIR / "settings.json"
IS_MAC = platform.system() == "Darwin"


# --------------------------------------------------------------------------- #
# Settings (Voices panel → settings.json → environment → defaults)
# --------------------------------------------------------------------------- #
def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_settings(**changes) -> dict:
    s = load_settings()
    s.update({k: v for k, v in changes.items() if v is not None})
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(s, indent=2))
    return s


def _cfg(env: str, key: str, default):
    s = load_settings()
    if key in s and s[key] not in (None, ""):
        return s[key]
    return os.getenv(env) or default


# Emoji and pictograph Unicode ranges — stripped before TTS so they aren't read aloud.
_EMOJI_RE = re.compile(
    "["
    "\U0001F600-\U0001F64F"  # emoticons
    "\U0001F300-\U0001F5FF"  # misc symbols & pictographs
    "\U0001F680-\U0001F6FF"  # transport & map
    "\U0001F700-\U0001FAFF"  # extended symbols blocks
    "\U00002600-\U000027BF"  # misc symbols, dingbats
    "\U0001F1E0-\U0001F1FF"  # regional indicator letters (flags)
    "\U0000FE00-\U0000FE0F"  # variation selectors
    "\U0000200D"             # zero-width joiner (emoji sequences)
    "]+",
    flags=re.UNICODE,
)

TTS_ENGINE = _cfg("ATLAS_TTS", "tts", "say" if IS_MAC else "auto")   # say / kokoro / pyttsx3 / auto
MAC_VOICE = _cfg("ATLAS_VOICE", "mac_voice", "auto")                 # auto = best British voice installed
KOKORO_VOICE = _cfg("ATLAS_KOKORO_VOICE", "kokoro_voice", "bm_george")
VOICE_SPEED = float(_cfg("ATLAS_VOICE_SPEED", "speed", 1.0))
SAY_DIRECT = os.getenv("ATLAS_SAY_DIRECT", "0") == "1"  # let macOS play `say` itself

WHISPER_SIZE = os.getenv("ATLAS_WHISPER", "base.en")
WHISPER_DEVICE = os.getenv("ATLAS_WHISPER_DEVICE", "auto")
MIC_THRESHOLD = float(os.getenv("ATLAS_MIC_THRESHOLD", "0"))
SILENCE_SECS = float(os.getenv("ATLAS_SILENCE", "0.6"))

KOKORO_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
KOKORO_FILES = ("kokoro-v1.0.onnx", "voices-v1.0.bin")
KOKORO_VOICES = [
    ("bm_george", "George", "British male"), ("bm_fable", "Fable", "British male"),
    ("bm_lewis", "Lewis", "British male"), ("bm_daniel", "Daniel", "British male"),
    ("bf_emma", "Emma", "British female"), ("bf_isabella", "Isabella", "British female"),
    ("bf_alice", "Alice", "British female"), ("bf_lily", "Lily", "British female"),
    ("af_heart", "Heart", "American female"), ("af_bella", "Bella", "American female"),
    ("am_michael", "Michael", "American male"), ("am_fenrir", "Fenrir", "American male"),
    ("am_puck", "Puck", "American male"),
]
ACCENTS = {"en_GB": "British", "en_US": "American", "en_AU": "Australian", "en_IE": "Irish",
           "en_IN": "Indian", "en_ZA": "South African", "en_SC": "Scottish", "en_NZ": "New Zealand"}
NOVELTY = {"Albert", "Bad News", "Bahh", "Bells", "Boing", "Bubbles", "Cellos", "Good News",
           "Jester", "Organ", "Superstar", "Trinoids", "Whisper", "Wobble", "Zarvox", "Junior",
           "Ralph", "Fred", "Kathy"}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _np():
    import numpy as np
    return np


def resample(audio, src: int, dst: int):
    """Sample-rate conversion. Uses scipy if present, otherwise linear interpolation
    (fine for speech)."""
    np = _np()
    audio = np.asarray(audio, dtype=np.float32).flatten()
    if src == dst or len(audio) == 0:
        return audio
    try:
        from math import gcd
        from scipy.signal import resample_poly
        g = gcd(int(src), int(dst))
        return resample_poly(audio, int(dst) // g, int(src) // g).astype(np.float32)
    except ImportError:
        if src > dst:  # crude anti-alias before going down
            k = max(1, round(src / dst))
            audio = np.convolve(audio, np.ones(k, dtype=np.float32) / k, mode="same")
        x = np.linspace(0, len(audio) - 1, int(len(audio) * dst / src))
        return np.interp(x, np.arange(len(audio)), audio).astype(np.float32)


def device_rate(kind: str) -> int:
    import sounddevice as sd
    try:
        return int(sd.query_devices(kind=kind)["default_samplerate"]) or 48000
    except Exception:  # noqa: BLE001
        return 48000


def list_mac_voices() -> list[dict]:
    """English voices installed on this Mac, best quality first."""
    if not (IS_MAC and shutil.which("say")):
        return []
    out = subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout
    voices = []
    for line in out.splitlines():
        m = re.match(r"^(.+?)\s+([a-z]{2,3}[_-][A-Za-z0-9]+)\s+#", line)
        if not m:
            continue
        name, lang = m.group(1).strip(), m.group(2).replace("-", "_")
        base = re.sub(r"\s*\(.*\)$", "", name)
        if not lang.startswith("en") or base in NOVELTY:
            continue
        low = name.lower()
        quality = "Premium" if "premium" in low else "Enhanced" if "enhanced" in low else "Standard"
        voices.append({"name": name, "lang": lang, "accent": ACCENTS.get(lang, lang),
                       "quality": quality})
    rank = {"Premium": 0, "Enhanced": 1, "Standard": 2}
    voices.sort(key=lambda v: (rank[v["quality"]], v["lang"] != "en_GB", v["name"]))
    return voices


def resolve_mac_voice(wanted: str) -> str | None:
    """'auto' → best British voice installed; 'Jamie' → 'Jamie (Premium)' if installed."""
    voices = list_mac_voices()
    if not voices:
        return None
    if not wanted or wanted == "auto":
        gb = [v for v in voices if v["lang"] == "en_GB"]
        return (gb or voices)[0]["name"]
    w = wanted.lower()
    exact = [v for v in voices if v["name"].lower() == w]
    if exact:
        return exact[0]["name"]
    family = [v for v in voices if v["name"].lower().startswith(w + " (")]
    return family[0]["name"] if family else resolve_mac_voice("auto")


def _download(url: str, dest: Path):
    import urllib.request
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=60) as r, tmp.open("wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done, shown = 0, -10
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            pct = int(done * 100 / total) if total else 0
            if pct >= shown + 10:
                shown = pct
                print(f"    {dest.name}: {pct}%", flush=True)
    tmp.rename(dest)


# --------------------------------------------------------------------------- #
# Speaker output: one stream, always open, at the device's native rate
# --------------------------------------------------------------------------- #
class AudioOut:
    def __init__(self):
        import sounddevice as sd
        np = _np()
        self.np = np
        self.rate = device_rate("output")
        self.lock = threading.Lock()
        self.chunks: list = []
        self.idle = threading.Event()
        self.idle.set()
        self.fade_out = False
        # Outputting silence continuously also keeps the speaker amplifier awake,
        # so it doesn't 'thump' on and off around each sentence.
        self.stream = sd.OutputStream(samplerate=self.rate, channels=1, dtype="float32",
                                      latency="high", callback=self._callback)
        self.stream.start()

    def _callback(self, out, frames, _time, _status):
        np = self.np
        out.fill(0)
        with self.lock:
            if self.fade_out:
                n = min(frames, int(self.rate * 0.02))
                if self.chunks:
                    head = self.chunks[0][:n]
                    out[:len(head), 0] = head * np.linspace(1, 0, n, dtype=np.float32)[:len(head)]
                self.chunks.clear()
                self.fade_out = False
            else:
                filled = 0
                while filled < frames and self.chunks:
                    c = self.chunks[0]
                    take = min(len(c), frames - filled)
                    out[filled:filled + take, 0] = c[:take]
                    filled += take
                    if take == len(c):
                        self.chunks.pop(0)
                    else:
                        self.chunks[0] = c[take:]
            if not self.chunks:
                self.idle.set()

    def prepare(self, audio, rate: int):
        """Resample, level and fade a sentence so it's ready to play."""
        np = self.np
        audio = resample(audio, rate, self.rate)
        peak = float(np.abs(audio).max()) if len(audio) else 0
        if peak > 0.95:
            audio = audio * (0.95 / peak)
        n = min(len(audio) // 2, int(self.rate * 0.008))
        if n:
            ramp = np.linspace(0, 1, n, dtype=np.float32)
            audio[:n] *= ramp
            audio[-n:] *= ramp[::-1]
        return audio

    def play(self, prepared):
        """Queue a prepared sentence and block until it has played."""
        gap = self.np.zeros(int(self.rate * 0.12), dtype=self.np.float32)
        with self.lock:
            self.idle.clear()
            self.chunks.append(prepared)
            self.chunks.append(gap)
        self.idle.wait()

    def stop(self):
        with self.lock:
            if self.chunks:
                self.fade_out = True


# --------------------------------------------------------------------------- #
# Speaker: turns sentences into speech, one sentence ahead of playback
# --------------------------------------------------------------------------- #
class Speaker:
    def __init__(self):
        self.text_q: "queue.Queue[tuple]" = queue.Queue()
        self.audio_q: "queue.Queue[tuple]" = queue.Queue()
        self.cv = threading.Condition()
        self.pending = 0
        self.gen = 0
        self.speaking = False
        self.last = ""
        self.on_state = None
        self.proc = None
        self.kokoro = None
        self._out: "AudioOut | None" = None
        self._out_lock = threading.Lock()
        self.engine = self._available(TTS_ENGINE)
        self.mac_voice = resolve_mac_voice(MAC_VOICE)
        self.kokoro_voice = KOKORO_VOICE
        self.speed = VOICE_SPEED
        print(f"Voice: {self.describe()}")
        threading.Thread(target=self._synth_loop, daemon=True).start()
        threading.Thread(target=self._play_loop, daemon=True).start()

    # -- configuration ---------------------------------------------------------
    @staticmethod
    def kokoro_installed() -> bool:
        try:
            import kokoro_onnx  # noqa: F401
            import sounddevice  # noqa: F401
            return True
        except Exception:  # noqa: BLE001
            return False

    def _available(self, want: str) -> str:
        if want == "kokoro" or (want == "auto" and not IS_MAC):
            if self.kokoro_installed():
                return "kokoro"
            if want == "kokoro":
                print("(Kokoro voice not installed: pip install kokoro-onnx. Using another voice.)")
        if IS_MAC and shutil.which("say"):
            return "say"
        if want == "auto" and self.kokoro_installed():
            return "kokoro"
        import pyttsx3  # noqa: F401
        return "pyttsx3"

    def describe(self) -> str:
        if self.engine == "kokoro":
            return f"Kokoro neural voice '{self.kokoro_voice}'"
        if self.engine == "say":
            return f"Apple voice '{self.mac_voice or 'system default'}'"
        return "system voice (pyttsx3)"

    def configure(self, engine=None, mac_voice=None, kokoro_voice=None, speed=None, persist=True):
        self.stop()
        if engine:
            self.engine = self._available(engine)
        if mac_voice:
            self.mac_voice = resolve_mac_voice(mac_voice)
        if kokoro_voice:
            self.kokoro_voice = kokoro_voice
        if speed:
            self.speed = max(0.6, min(1.6, float(speed)))
        if persist:
            save_settings(tts=self.engine, mac_voice=self.mac_voice,
                          kokoro_voice=self.kokoro_voice, speed=self.speed)
        print(f"Voice: {self.describe()}")

    def status(self) -> dict:
        return {"engine": self.engine, "mac_voice": self.mac_voice,
                "kokoro_voice": self.kokoro_voice, "speed": self.speed,
                "mac_voices": list_mac_voices(), "kokoro_available": self.kokoro_installed(),
                "kokoro_voices": [{"id": i, "name": n, "accent": a} for i, n, a in KOKORO_VOICES],
                "say_available": bool(IS_MAC and shutil.which("say"))}

    # -- engines ----------------------------------------------------------------
    def out(self) -> "AudioOut | None":
        with self._out_lock:
            if self._out is None:
                try:
                    self._out = AudioOut()
                except Exception as e:  # noqa: BLE001
                    print(f"(audio output unavailable, letting macOS play speech: {e})")
                    self._out = False  # type: ignore[assignment]
            return self._out or None

    def _load_kokoro(self):
        from kokoro_onnx import Kokoro
        import onnxruntime as ort
        folder = DATA_DIR / "kokoro"
        folder.mkdir(parents=True, exist_ok=True)
        for name in KOKORO_FILES:
            if not (folder / name).exists():
                print(f"  Downloading voice model {name} (one-time)…")
                _download(KOKORO_URL + name, folder / name)
        opts = ort.SessionOptions()  # leave CPU free so playback is never starved
        opts.intra_op_num_threads = max(1, min(4, (os.cpu_count() or 4) // 2))
        opts.inter_op_num_threads = 1
        session = ort.InferenceSession(str(folder / KOKORO_FILES[0]), sess_options=opts,
                                       providers=["CPUExecutionProvider"])
        self.kokoro = Kokoro.from_session(session, str(folder / KOKORO_FILES[1]))

    def _render(self, text: str, opts: dict):
        """Returns ('audio', samples) ready for AudioOut, or ('direct', text)."""
        engine = opts.get("engine", self.engine)
        speed = opts.get("speed", self.speed)
        out = self.out() if engine == "kokoro" or (engine == "say" and not SAY_DIRECT) else None
        if engine == "kokoro":
            if self.kokoro is None:
                self._load_kokoro()
            voice = opts.get("voice", self.kokoro_voice)
            audio, rate = self.kokoro.create(text, voice=voice, speed=speed,
                                             lang="en-gb" if voice.startswith("b") else "en-us")
            if out:
                return "audio", out.prepare(audio, rate)
            return "direct", text
        if engine == "say" and out:
            voice = opts.get("voice", self.mac_voice)
            with tempfile.TemporaryDirectory() as td:
                path = Path(td) / "s.wav"
                cmd = ["say", "-o", str(path), "--file-format=WAVE",
                       f"--data-format=LEI16@{out.rate}"]
                if voice:
                    cmd += ["-v", voice]
                if abs(speed - 1.0) > 0.01:
                    cmd += ["-r", str(int(185 * speed))]
                subprocess.run(cmd + ["--", text], check=True, capture_output=True)
                with wave.open(str(path)) as w:
                    rate, frames = w.getframerate(), w.readframes(w.getnframes())
                    channels = w.getnchannels()
            np = _np()
            audio = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
            if channels > 1:
                audio = audio.reshape(-1, channels).mean(axis=1)
            return "audio", out.prepare(audio, rate)
        return "direct", text

    # -- worker threads -----------------------------------------------------------
    def _synth_loop(self):
        while True:
            gen, text, opts = self.text_q.get()
            if gen != self.gen:
                self._finished()
                continue
            try:
                kind, item = self._render(text, opts)
                self.audio_q.put((gen, kind, item, opts))
            except Exception as e:  # noqa: BLE001
                print(f"(speech error: {e})")
                self.audio_q.put((gen, "direct", text, opts))  # still say it somehow

    def _play_loop(self):
        engine = None
        while True:
            gen, kind, item, opts = self.audio_q.get()
            if gen != self.gen:
                self._finished()
                continue
            if not self.speaking:
                self.speaking = True
                if self.on_state:
                    self.on_state(True)
            try:
                if kind == "audio":
                    self._out.play(item)
                elif IS_MAC and shutil.which("say"):
                    voice = opts.get("voice") if opts.get("engine") == "say" else self.mac_voice
                    cmd = ["say"] + (["-v", voice] if voice else []) + ["--", item]
                    self.proc = subprocess.Popen(cmd)
                    self.proc.wait()
                    self.proc = None
                else:
                    if engine is None:
                        import pyttsx3
                        engine = pyttsx3.init()
                    engine.say(item)
                    engine.runAndWait()
            except Exception as e:  # noqa: BLE001
                print(f"(speech error: {e})")
            self._finished()

    def _finished(self):
        with self.cv:
            self.pending -= 1
            if self.pending <= 0:
                self.pending = 0
                if self.speaking:
                    self.speaking = False
                    if self.on_state:
                        self.on_state(False)
                self.cv.notify_all()

    # -- public API ---------------------------------------------------------------
    def say(self, text: str, **opts):
        text = re.sub(r"[*_#`>]", "", text).strip()
        text = _EMOJI_RE.sub("", text).strip()
        if text:
            self.last = text
            with self.cv:
                self.pending += 1
            self.text_q.put((self.gen, text, opts))

    def preview(self, engine: str, voice: str, speed: float | None = None, text: str = ""):
        """Play a short sample in a given voice without changing the setting."""
        self.stop()
        self.say(text or "Good day. This is how I would sound as your assistant.",
                 engine=engine, voice=voice, speed=speed or self.speed)

    def stop(self):
        with self.cv:
            self.gen += 1
        if self.proc:
            self.proc.terminate()
        if self._out:
            self._out.stop()

    def wait(self):
        with self.cv:
            self.cv.wait_for(lambda: self.pending == 0)
        time.sleep(0.4)

    def is_echo(self, heard: str) -> bool:
        if not self.last:
            return False
        a, b = heard.lower(), self.last.lower()
        return SequenceMatcher(None, a, b).ratio() > 0.6 or (len(a) > 15 and a in b)


# --------------------------------------------------------------------------- #
# Microphone: one stream, always open, at the device's native rate
# --------------------------------------------------------------------------- #
class Transcriber:
    """The Whisper speech model, loaded once and shared by the Mac's microphone and by
    recordings sent from your phone."""
    _shared: "Transcriber | None" = None
    _lock = threading.Lock()

    @classmethod
    def shared(cls) -> "Transcriber":
        with cls._lock:
            if cls._shared is None:
                cls._shared = cls()
            return cls._shared

    def __init__(self):
        print(f"Loading speech model ({WHISPER_SIZE})… first run downloads it.")
        self.model, self.device = Listener._load_model()
        self.busy = threading.Lock()
        print(f"  speech recognition running on: {self.device}")

    def transcribe(self, audio, hotwords: str | None = None) -> str:
        """hotwords: names to listen out for (e.g. the assistant's name), which makes
        Whisper much more likely to spell them correctly."""
        with self.busy:
            try:
                kwargs = {"language": "en", "vad_filter": True}
                if hotwords:
                    kwargs["hotwords"] = hotwords
                try:
                    segments, _ = self.model.transcribe(audio, **kwargs)
                except TypeError:  # older faster-whisper without hotwords
                    kwargs.pop("hotwords", None)
                    segments, _ = self.model.transcribe(audio, **kwargs)
                return " ".join(s.text for s in segments).strip()
            except Exception as e:  # noqa: BLE001
                if self.device == "cpu":
                    raise
                print(f"  ({self.device} transcription failed: {e}; switching to CPU)")
                self.model, self.device = Listener._load_model(force_cpu=True)
        return self.transcribe(audio, hotwords)

    def transcribe_file(self, path: str, hotwords: str | None = None) -> str:
        """A recording from the phone (m4a/webm/ogg/wav…), decoded to 16 kHz first."""
        from faster_whisper import decode_audio
        return self.transcribe(decode_audio(path, sampling_rate=16000), hotwords)


class Listener:
    RATE = 16000  # what Whisper wants

    def __init__(self):
        import sounddevice as sd
        self.np = _np()
        self.tx = Transcriber.shared()
        self.mic_rate = device_rate("input")
        self.block = int(self.mic_rate * 0.1)
        self.q: "queue.Queue" = queue.Queue()
        self.capturing = False
        self.stream = sd.InputStream(samplerate=self.mic_rate, channels=1, dtype="float32",
                                     blocksize=self.block, latency="high", callback=self._cb)
        self.stream.start()
        self.threshold = MIC_THRESHOLD or self._calibrate()

    def _cb(self, data, _frames, _time, _status):
        if self.capturing:
            self.q.put(data[:, 0].copy())

    def _to16k(self, x):
        return resample(x, self.mic_rate, self.RATE)

    def _start(self):
        while not self.q.empty():  # throw away anything stale
            try:
                self.q.get_nowait()
            except queue.Empty:
                break
        self.capturing = True

    @staticmethod
    def _load_model(force_cpu=False):
        from faster_whisper import WhisperModel
        apple_silicon = IS_MAC and platform.machine() == "arm64"
        if force_cpu:
            attempts = [("cpu", "int8")]
        elif WHISPER_DEVICE != "auto":
            attempts = [(WHISPER_DEVICE, "default")]
        elif apple_silicon:
            attempts = [("mps", "default"), ("mps", "float16"), ("cpu", "int8")]
        else:
            attempts = [("auto", "int8")]
        last_err = None
        for device, compute in attempts:
            try:
                return WhisperModel(WHISPER_SIZE, device=device, compute_type=compute), device
            except Exception as e:  # noqa: BLE001
                last_err = e
                print(f"  ({device}/{compute} unavailable: {e})")
        raise RuntimeError(f"Couldn't load the speech model: {last_err}")

    def _calibrate(self) -> float:
        np = self.np
        print("Calibrating microphone… stay quiet for a second.")
        self._start()
        blocks = []
        try:
            while len(blocks) < 10:
                blocks.append(self.q.get(timeout=3))
        except queue.Empty:
            pass
        finally:
            self.capturing = False
        audio = np.concatenate(blocks) if blocks else np.zeros(1, np.float32)
        noise = float(np.sqrt(np.mean(audio ** 2)))
        threshold = max(0.01, noise * 3.5)
        print(f"  background {noise:.4f} → speech threshold {threshold:.4f}"
              "  (override with ATLAS_MIC_THRESHOLD)")
        return threshold

    def record_utterance(self, silence_secs=SILENCE_SECS, max_secs=15,
                         should_stop=None, on_level=None):
        """Wait for speech, return it (16 kHz) once you pause. None if stopped."""
        np = self.np
        frames, speaking, silent = [], False, 0
        self._start()
        try:
            while True:
                try:
                    data = self.q.get(timeout=0.5)
                except queue.Empty:
                    if should_stop and should_stop():
                        return None
                    continue
                level = float(np.sqrt(np.mean(data ** 2)))
                if on_level:
                    on_level(min(1.0, level / (self.threshold * 4)))
                if should_stop and should_stop():
                    return None
                if level > self.threshold:
                    speaking, silent = True, 0
                elif speaking:
                    silent += 1
                if speaking:
                    frames.append(data)
                    if silent * 0.1 >= silence_secs or len(frames) * 0.1 >= max_secs:
                        break
        finally:
            self.capturing = False
        return self._to16k(np.concatenate(frames))

    @property
    def device(self) -> str:
        return self.tx.device

    def transcribe(self, audio, hotwords: str | None = None) -> str:
        return self.tx.transcribe(audio, hotwords)
