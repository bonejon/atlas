#!/usr/bin/env python3
"""
Graphical interface for the assistant.

    python gui.py          (or  python atlas.py --gui)

Opens a native window if pywebview is installed, otherwise your web browser.
Everything is served locally on http://127.0.0.1:8765 and never leaves your Mac.
"""

import json
import secrets
import os
import queue
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Migrate data directory from ~/.jarvis to ~/.atlas on first run after rename
def _migrate_data_dir():
    import shutil
    old, new = Path.home() / ".jarvis", Path.home() / ".atlas"
    if old.exists() and not new.exists():
        shutil.move(str(old), str(new))
_migrate_data_dir()

import atlas as core  # noqa: E402
import atlas_files  # noqa: E402
import atlas_history  # noqa: E402
import atlas_wake  # noqa: E402
import atlas_agents  # noqa: E402
import atlas_remote  # noqa: E402
import tempfile  # noqa: E402
from urllib.parse import quote, urlparse, parse_qs  # noqa: E402
import atlas_audio  # noqa: E402
import atlas_voiceid  # noqa: E402
import atlas_models  # noqa: E402
import atlas_notify  # noqa: E402
import subprocess  # noqa: E402

HOST = "127.0.0.1"
PORT = int(os.getenv("ATLAS_GUI_PORT", "8765"))
HERE = Path(__file__).resolve().parent
HTML_FILE = HERE / "gui.html"
STATIC = {"/mark.svg": (HERE / "atlas_mark.svg", "image/svg+xml"),
          "/icon.png": (HERE / "atlas_icon.png", "image/png"),
          # phone home-screen icons: full square, the phone rounds the corners itself
          "/apple-touch-icon.png": (HERE / "atlas_touch_180.png", "image/png"),
          "/icon-192.png": (HERE / "atlas_192.png", "image/png"),
          "/icon-512.png": (HERE / "atlas_512.png", "image/png"),
          # shows notifications on a phone while Atlas is in the background
          "/sw.js": (HERE / "atlas_sw.js", "text/javascript; charset=utf-8")}
AUTO_LISTEN = os.getenv("ATLAS_AUTO_LISTEN", "1") == "1"  # start in hands-free mode
# While you're mid-conversation you don't need the wake word. After this many seconds
# with no back-and-forth, the assistant waits for its name again.
CONVO_SECS = int(os.getenv("ATLAS_CONVERSATION_TIMEOUT", "30"))


# --------------------------------------------------------------------------- #
# Event hub: pushes live updates to the window (Server-Sent Events)
# --------------------------------------------------------------------------- #
class Hub:
    """Sends events to every open window/phone. Each event carries a number; when a phone
    comes back (switching apps drops its connection) it says which number it saw last, and
    only what came after that is sent, so nothing is shown or spoken twice."""
    REPLAY = {"user", "assistant", "start", "say", "tool", "done", "notice", "error", "agentdone", "question"}

    def __init__(self):
        self.clients: list[queue.Queue] = []
        self.backlog: list[tuple[int, str]] = []  # conversation so far, replayed when a window connects
        self.lock = threading.Lock()
        self.boot = secrets.token_hex(3)   # new numbering each time Atlas starts
        self.seq = 0

    def subscribe(self, last_id: str | None = None) -> queue.Queue:
        """last_id: the Last-Event-ID a reconnecting browser sends ("<boot>-<n>")."""
        seen = 0
        if last_id and "-" in last_id:
            boot, _, n = last_id.partition("-")
            if boot == self.boot and n.isdigit():
                seen = int(n)
        q = queue.Queue()
        with self.lock:
            for seq, frame in self.backlog:
                if seq > seen:
                    q.put(frame)
            self.clients.append(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)

    def emit(self, kind: str, **data):
        msg = json.dumps({"type": kind, **data})
        with self.lock:
            self.seq += 1
            frame = f"id: {self.boot}-{self.seq}\ndata: {msg}\n\n"
            if kind == "cleared":
                self.backlog.clear()
            elif kind in self.REPLAY:
                self.backlog.append((self.seq, frame))
                del self.backlog[:-400]
            for q in self.clients:
                q.put(frame)


# --------------------------------------------------------------------------- #
# The app: owns the brain, the voice and the microphone
# --------------------------------------------------------------------------- #
class App:
    def __init__(self):
        self.hub = Hub()
        self.brain: "core.Atlas | None" = None
        self.listener: "core.Listener | None" = None
        self.ask_lock = threading.Lock()
        self.mic_lock = threading.Lock()
        self.voice_on = threading.Event()
        self.listen_once = threading.Event()
        # Voice (speak replies) and Hands-free remember how you left them
        saved = atlas_audio.load_settings()
        self.speak_on = bool(saved.get("speak_replies", True))
        self.hands_free_saved = saved.get("hands_free")   # None = never changed: use the default
        self.state = "loading"
        self.error = ""
        self.speaking = False
        self.speech_started_at = 0.0
        self.last_level_emit = 0.0
        self.speech_onset = None   # when you started talking in the current recording
        self.last_activity = 0.0   # end of the last exchange (reply spoken, request handled…)
        # In hands-free mode, must requests start with the assistant's name?
        self.wake_required = atlas_audio.load_settings().get("wake_word_required", True)
        # recognise the owner's voice (ignore other people, TV, videos)
        self.enrolling = False     # voice set-up in progress: the mic loop stands aside
        self.enroll_clips: dict = {}
        self.voiceid = None
        if atlas_voiceid.available():
            try:
                self.voiceid = atlas_voiceid.VoiceID.shared()
                if self.voiceid.enabled:  # load the model now, not on the first thing you say
                    threading.Thread(target=self.voiceid.ensure_model, daemon=True).start()
            except Exception as e:  # noqa: BLE001
                print(f"(Voice recognition unavailable: {e})")

        try:
            core.SPEAKER = core.Speaker()
            core.SPEAKER.on_state = self._on_speaking
        except Exception as e:  # noqa: BLE001
            print(f"(Voice output unavailable: {e})")
        self.notes = atlas_notify.Notifications()   # Mac notifications + phone push

        def reminder(text):
            self.hub.emit("notice", text="⏰ " + text)
            self.notes.notify("reminders", core.ASSISTANT_NAME, text, subtitle="Reminder")
        core.NOTIFY = reminder

    # -- state ---------------------------------------------------------------
    def set_state(self, state: str):
        self.state = state
        self.hub.emit("state", state=state)

    def idle_state(self) -> str:
        if self.ask_lock.locked():
            return "thinking"
        return "listening" if (self.voice_on.is_set() or self.listen_once.is_set()) else "idle"

    def _on_speaking(self, speaking: bool):
        self.speaking = speaking
        if speaking:
            self.speech_started_at = time.time()
            self.set_state("speaking")
        else:
            self.mark_activity()  # the quiet period counts from when it stops talking
            self.set_state(self.idle_state())

    def _agent_event(self, kind: str, task: dict, **extra):
        """Progress from a background agent: update the window; announce when done."""
        self.hub.emit("task", event=kind, task=task)
        if kind == "question":
            self.hub.emit("question", id=task["id"], question=extra.get("question", ""),
                          agent=task.get("agent_name", ""))
        if kind in ("finished", "failed"):
            msg = self.brain.announcement(task)
            loud = self.brain.should_announce(kind, task)
            chain = task.get("chain") or {}
            self.hub.emit("agentdone", text=msg, id=task["id"], status=task["status"], quiet=not loud,
                          agent=task.get("agent_name", ""), run=chain.get("run", ""),
                          pos=chain.get("pos", 0), len=chain.get("len", 0))
            if loud and core.SPEAKER and self.speak_on:
                core.SPEAKER.say(msg)
            if loud:   # team runs: once at the end (or if a step fails), not every hand-over
                who = (task.get("agent_name") or "Background work") if not chain else "Team"
                self.notes.notify("agents", core.ASSISTANT_NAME, msg,
                                  subtitle=f"{who} " + ("failed" if kind == "failed" else "finished"))

    def _ollama_event(self, kind: str, **kw):
        self.hub.emit(kind, **kw)
        if kind == "pull" and kw.get("status") in ("done", "failed"):
            ok = kw["status"] == "done"
            self.notes.notify("downloads", core.ASSISTANT_NAME,
                              f"{kw.get('model', 'The model')} is ready to use." if ok
                              else (kw.get("error") or "The download didn't finish."),
                              subtitle="Download finished" if ok else "Download failed")

    def mark_activity(self):
        """Something just happened in the conversation: keep it open (no wake word)."""
        self.last_activity = time.time()
        self.hub.emit("convo", secs=CONVO_SECS)

    def in_conversation(self, at: float) -> bool:
        return self.last_activity > 0 and at - self.last_activity < CONVO_SECS

    def snapshot(self) -> dict:
        return {
            "name": core.ASSISTANT_NAME, "user": core.atlas_profile.address(),
            "model": self.brain.model if self.brain else "",
            "model_ref": self.brain.chat_ref if self.brain else "",
            "state": self.state, "voice": self.voice_on.is_set(),
            "speak": self.speak_on, "wake": core.WAKE_WORD, "error": self.error,
            "wake_required": self.wake_required,
        }

    # -- start-up --------------------------------------------------------------
    def boot(self):
        self.hub.emit("status", text="Connecting to Ollama…")
        try:
            self.brain = core.Atlas()
        except SystemExit as e:
            self.error = str(e).strip() or "Couldn't start the language model."
            self.hub.emit("error", text=self.error)
            self.set_state("offline")
            return
        self.brain.agent_listener = self._agent_event
        self.brain.ollama.on_event = self._ollama_event  # loads, downloads
        self.hub.emit("ready", **self.snapshot())
        self.set_state("idle")
        greeting = core.greeting_text()
        self.hub.emit("assistant", text=greeting)
        if core.SPEAKER and self.speak_on:
            core.SPEAKER.say(greeting)
        hands_free = AUTO_LISTEN if self.hands_free_saved is None else bool(self.hands_free_saved)
        if hands_free:
            self.voice_on.set()
            self.hub.emit("voice", on=True)

    # -- conversation ------------------------------------------------------------
    def ask(self, text: str, source: str = "typed", stt: float | None = None,
            origin: str = "", speak_local: bool = True):
        """origin: id of the window/phone that asked (its replies are spoken there).
        speak_local: speak the reply on the Mac (False when the question came from a phone)."""
        text = text.strip()
        if not text or not self.brain:
            return
        with self.ask_lock:
            if core.SPEAKER:
                core.SPEAKER.stop()
            self.hub.emit("user", text=text, source=source, origin=origin)
            self.set_state("thinking")
            self.hub.emit("start", origin=origin)
            t0 = time.time()
            first: list[float] = []

            def on_sentence(sentence: str):
                if not first:
                    first.append(time.time() - t0)
                self.hub.emit("say", text=sentence, origin=origin)
                if core.SPEAKER and self.speak_on and speak_local:
                    core.SPEAKER.say(sentence)

            def on_tool(name, args, result):
                self.hub.emit("tool", name=name, args=args, result=result)

            reply = self.brain.ask(text, on_sentence, on_tool, source=source)
            if not first:
                first.append(time.time() - t0)
                on_sentence(reply)
            timing = f"first words {first[0]:.1f}s · full {time.time() - t0:.1f}s"
            if stt is not None:
                timing = f"heard {stt:.1f}s · " + timing
            self.hub.emit("done", text=reply, timing=timing, origin=origin)
            # you typed it and wandered off (spoken questions get a spoken answer instead);
            # a phone's question goes back to that phone if it's in the background
            if speak_local and source == "typed":
                self.notes.notify("replies", core.ASSISTANT_NAME, reply, subtitle=f"Re: {text[:60]}",
                                  phones=False)
            elif not speak_local and origin:
                self.notes.notify("replies", core.ASSISTANT_NAME, reply, subtitle=f"Re: {text[:60]}",
                                  origin=origin, mac=False)
        self.mark_activity()
        if not self.speaking:
            self.set_state(self.idle_state())

    def phone_clip(self, path: str, origin: str) -> str:
        """Transcribe a recording sent from a phone and answer it (spoken on the phone)."""
        try:
            text = atlas_audio.Transcriber.shared().transcribe_file(path, hotwords=core.ASSISTANT_NAME)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        _, stripped = atlas_wake.match_wake(text, core.WAKE_WORD)  # "Atlas, …" not needed but fine
        request = stripped or text
        if request:
            threading.Thread(target=self.ask, args=(request,),
                             kwargs={"source": "phone", "origin": origin, "speak_local": False},
                             daemon=True).start()
        return request

    def clear(self):
        if self.brain:
            self.brain.new_conversation()
        self.hub.emit("cleared")
        self.hub.emit("notice", text="New conversation")

    def open_conversation(self, conv_id: str) -> bool:
        """Load an earlier conversation into the window and carry on from it."""
        if not self.brain:
            return False
        with self.ask_lock:
            if core.SPEAKER:
                core.SPEAKER.stop()
            records = self.brain.resume(conv_id)
            if not records:
                return False
            self.hub.emit("cleared")
            when = records[0].get("t", "")[:16].replace("T", " ")
            self.hub.emit("notice", text=f"Continuing conversation from {when}")
            for r in records:
                role, content = r.get("role"), r.get("content") or ""
                if role == "user":
                    self.hub.emit("user", text=content, source=r.get("source", "typed"))
                elif role == "assistant" and content:
                    self.hub.emit("assistant", text=content)
                elif role == "tool":
                    self.hub.emit("tool", name=r.get("name", "tool"), args="", result=content)
        return True

    # -- microphone ---------------------------------------------------------------
    def _ensure_listener(self) -> bool:
        if self.listener:
            return True
        self.set_state("loading")
        self.hub.emit("status", text="Loading speech recognition… stay quiet for a second.")
        try:
            if core.SPEAKER:
                core.SPEAKER.wait()
            self.listener = core.Listener()
            self.hub.emit("status", text=f"Speech recognition on {self.listener.device}.")
            return True
        except Exception as e:  # noqa: BLE001
            self.hub.emit("error", text=f"Microphone unavailable: {e}. "
                                        "Install voice extras: pip install -r requirements.txt")
            self.voice_on.clear()
            self.listen_once.clear()
            self.hub.emit("voice", on=False)
            self.set_state("idle")
            return False

    def _level(self, v: float):
        now = time.time()
        if v > 0.25 and self.speech_onset is None:
            self.speech_onset = now
        if now - self.last_level_emit > 0.08:
            self.last_level_emit = now
            self.hub.emit("level", v=round(v, 3))

    def mic_worker(self):
        """Runs forever in the background; listens whenever voice mode or
        push-to-talk is active."""
        while True:
            if self.enrolling or not (self.voice_on.is_set() or self.listen_once.is_set()):
                time.sleep(0.1)
                continue
            if not self._ensure_listener():
                continue
            if core.SPEAKER:
                core.SPEAKER.wait()
            while self.ask_lock.locked():
                time.sleep(0.1)
            self.set_state("listening")
            self.speech_onset = None
            started = time.time()
            with self.mic_lock:
                audio = self.listener.record_utterance(
                    should_stop=lambda: self.enrolling or not (self.voice_on.is_set() or self.listen_once.is_set()),
                    on_level=self._level)
            self.hub.emit("level", v=0)
            if audio is None or len(audio) == 0:
                self.set_state(self.idle_state())
                continue
            # discard anything recorded while the assistant itself was talking
            if self.speaking or self.speech_started_at > started:
                continue
            # is it you? (other people, the TV, a video on a phone are ignored)
            if self.voiceid and self.voiceid.enabled:
                v = self.voiceid.check(audio)
                if not v["ok"]:
                    print(f"  ignored a voice that isn't yours (match {v['score']:.2f}, "
                          f"needs {v['needed']:.2f}, {v['secs']}s)")
                    self.hub.emit("voiceid", **v)
                    self.set_state(self.idle_state())
                    continue
            self.set_state("thinking")
            t = time.time()
            text = self.listener.transcribe(audio, hotwords=core.ASSISTANT_NAME)
            stt = time.time() - t
            once = self.listen_once.is_set()
            if not text or (core.SPEAKER and core.SPEAKER.is_echo(text)):
                self.set_state(self.idle_state())
                continue
            addressed, stripped = atlas_wake.match_wake(text, core.WAKE_WORD)
            in_convo = self.in_conversation(self.speech_onset or started)
            print(f"  heard: {text!r}  (addressed={addressed}, in conversation={in_convo})")
            if once:
                self.listen_once.clear()
                request = stripped if addressed else text
            elif addressed:
                request = stripped
                if not request:
                    self.mark_activity()  # "Atlas?" → "Yes?" → just say your request
                    if core.SPEAKER and self.speak_on:
                        core.SPEAKER.say(core.atlas_profile.with_name("Yes") + "?")
                    continue
            elif in_convo or not self.wake_required:
                request = text
            else:
                # not sure it was meant for us: show it, with a button to send it anyway
                self.hub.emit("heard", text=text)
                self.set_state(self.idle_state())
                continue
            self.ask(request, source="voice", stt=stt)


APP: App


# --------------------------------------------------------------------------- #
# HTTP server
# --------------------------------------------------------------------------- #
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # -- who's allowed in ------------------------------------------------------
    PUBLIC = {"/icon.png", "/mark.svg", "/apple-touch-icon.png", "/icon-192.png", "/icon-512.png"}

    def _gate(self) -> bool:
        """The Mac itself is always allowed. Anything else (phone over Wi-Fi or Tailscale)
        needs the pairing key, given once as ?key=… (from the QR code) and then kept in a
        cookie. Returns False if it has already sent a response."""
        self.local = atlas_remote.is_local(self.client_address[0], self.headers)
        url = urlparse(self.path)
        if url.path in self.PUBLIC:
            return True
        key = parse_qs(url.query).get("key", [None])[0]
        if key is not None and url.path in ("/", "/index.html"):
            if atlas_remote.key_ok(key):
                secure = "; Secure" if atlas_remote.is_https(self.headers) else ""
                self.send_response(302)
                self.send_header("Set-Cookie", f"{atlas_remote.COOKIE}={key}; Path=/; Max-Age=31536000; "
                                               f"HttpOnly; SameSite=Lax{secure}")
                self.send_header("Location", "/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False
        if self.local or atlas_remote.key_ok(atlas_remote.cookie_key(self.headers)):
            return True
        if url.path in ("/", "/index.html"):
            page = (f"<!doctype html><meta name=viewport content='width=device-width,initial-scale=1,viewport-fit=cover'>"
                    f"<meta name=theme-color content='#0a1310'><title>{core.ASSISTANT_NAME}</title>"
                    f"<body style='margin:0;background:#0a1310;color:#e2ede6;font:16px ui-rounded,-apple-system,sans-serif;"
                    f"display:grid;place-items:center;min-height:100vh;text-align:center;padding:24px;box-sizing:border-box'>"
                    f"<div><img src='/apple-touch-icon.png' width=96 height=96 style='border-radius:22px' alt=''>"
                    f"<h2 style='margin:18px 0 8px'>Not paired</h2>"
                    f"<p style='color:#97ab9f;max-width:320px;line-height:1.5'>On your Mac, open {core.ASSISTANT_NAME} → "
                    f"<b>Settings → Phone</b> and scan the QR code with this phone's camera.</p></div>")
            self._send(401, page.encode(), "text/html; charset=utf-8")
        else:
            self._send(401, b'{"error":"not paired"}', "application/json")
        return False

    def _mac_only(self) -> bool:
        if not self.local:
            self._send(403, b'{"error":"only available on the Mac"}', "application/json")
            return False
        return True

    def do_GET(self):
        if not self._gate():
            return
        self.path = urlparse(self.path).path if self.path.startswith("/?") else self.path
        if self.path in ("/", "/index.html"):
            return self._send(200, HTML_FILE.read_bytes(), "text/html; charset=utf-8")
        if self.path == "/api/phone":
            if not self._mac_only():
                return
            return self._json(phone_info())
        if self.path == "/events":
            return self._events()
        if self.path == "/manifest.webmanifest":
            return self._manifest()
        if self.path in STATIC:
            path, ctype = STATIC[self.path]
            if path.exists():
                return self._send(200, path.read_bytes(), ctype)
        if self.path == "/api/folders":
            return self._json({"folders": atlas_files.load_folders()})
        if self.path == "/api/profile":
            return self._json({"profile": core.atlas_profile.load_profile(),
                               "options": core.atlas_profile.options()})
        if self.path == "/api/agents":
            return self._json({"agents": atlas_agents.list_agents(), "team": atlas_agents.TEAM_ORDER,
                               "skills": {k: {"label": v["label"], "desc": v["desc"]}
                                          for k, v in atlas_agents.SKILLS.items()}})
        if self.path == "/api/workflows":
            return self._json({"workflows": atlas_agents.list_workflows()})
        if self.path == "/api/tasks":
            return self._json({"tasks": APP.brain.agents.list() if APP.brain else []})
        if self.path.startswith("/api/tasks/"):
            task = APP.brain.agents.load(self.path.rsplit("/", 1)[-1]) if APP.brain else None
            return self._json(task or {"error": "not found"}, 200 if task else 404)
        if self.path.split("?")[0] == "/api/models":
            if not APP.brain:
                return self._json({"error": "Still starting up"}, 503)
            b = APP.brain
            cat = b.models.catalogue(refresh="refresh=1" in self.path)
            agent_default = atlas_audio.load_settings().get("agent_model", "")
            return self._json({**cat, "chat": b.chat_ref, "chat_label": b.model,
                               "agent": agent_default, "can_edit_keys": self.local,
                               "ollama": b.ollama.status()})
        if self.path == "/api/notify":
            return self._json(APP.notes.status(self.local))
        if self.path == "/api/voiceid":
            if not self._mac_only():
                return
            return self._json(APP.voiceid.status() if APP.voiceid else
                              {"available": False, "phrases": atlas_voiceid.PHRASES})
        if self.path == "/api/voices":
            if not core.SPEAKER:
                return self._json({"error": "Voice output unavailable"}, 503)
            return self._json(core.SPEAKER.status())
        if self.path.startswith("/api/history"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query).get("q", [""])[0]
            items = APP.brain.store.list(q) if APP.brain else []
            return self._json({"items": items, "days": atlas_history.RETENTION_DAYS})
        self._send(404, b"not found", "text/plain")

    def _manifest(self):
        """Lets a phone add Atlas to its home screen as an app. A home-screen app keeps its
        own cookies, separate from the browser's, so a paired phone's app starts at an address
        that pairs it again the first time it opens (only a phone that's already paired is
        ever given this)."""
        start = "/?source=homescreen"
        key = None if self.local else atlas_remote.cookie_key(self.headers)
        if key and atlas_remote.key_ok(key):
            start = f"/?key={quote(key)}&source=homescreen"
        manifest = {
            "id": "/", "name": core.ASSISTANT_NAME, "short_name": core.ASSISTANT_NAME,
            "description": "Your personal assistant, running on your Mac.",
            "start_url": start, "scope": "/", "display": "standalone", "orientation": "portrait",
            "background_color": "#0a1310", "theme_color": "#0a1310",
            "icons": [
                {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
            ],
        }
        body = json.dumps(manifest).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/manifest+json")
        self.send_header("Cache-Control", "no-store")   # it carries this phone's pairing
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _models_post(self, data: dict):
        """Pick the chat / agent models; add or remove API keys (keys: on the Mac only)."""
        b = APP.brain
        if not b:
            return self._json({"error": "Still starting up"}, 503)
        act = self.path.rsplit("/", 1)[-1]
        try:
            if act == "select":
                b.set_models(chat=data.get("chat") or None,
                             agent=data["agent"] if "agent" in data else None)
                APP.hub.emit("model", label=b.model, ref=b.chat_ref)
                return self._json({"ok": True, "chat": b.chat_ref, "chat_label": b.model})
            if act == "pull":        # download a model into Ollama
                b.ollama.pull(str(data.get("model", "")))
                return self._json({"ok": True})
            if act in ("load", "unload"):
                wire = b.models.wire_name("ollama/" + str(data.get("model", "")))
                if act == "unload":
                    b.ollama.unload(wire, "you asked")
                else:
                    def go():
                        b.ollama.before(wire)
                        try:
                            b.ollama.load(wire, "you asked")
                        except Exception as e:  # noqa: BLE001
                            APP.hub.emit("ollama", text=f"Couldn't load it: {e}")
                        finally:
                            b.ollama.after(wire)
                    threading.Thread(target=go, daemon=True).start()
                return self._json({"ok": True})
            if act == "memory":
                b.ollama.set_config(**{k: data.get(k) for k in ("auto", "idle_minutes", "keep_chat", "budget_gb")})
                return self._json({"ok": True, "config": b.ollama.config()})
            if act == "show":        # which models appear in the pickers
                refs = [str(r) for r in data.get("refs", [])][:500]
                atlas_models.set_shown(refs, bool(data.get("shown", True)))
                return self._json({"ok": True})
            if act == "custom_add":
                return self._json({"ok": True, "ref": atlas_models.add_custom(str(data.get("ref", "")))})
            if act == "custom_remove":
                atlas_models.remove_custom(str(data.get("ref", "")))
                return self._json({"ok": True})
            if act == "ollama_url":
                if not self._mac_only():
                    return
                names, err = b.set_ollama_url(str(data.get("url", "")))
                if err:
                    return self._json({"error": f"Couldn't reach Ollama there: {err}"}, 400)
                return self._json({"ok": True, "models": len(names)})
            if act == "open_keys_page":   # open the provider's API-key page in the browser
                if not self._mac_only():
                    return
                url = atlas_models.PROVIDERS.get(str(data.get("provider", "")), {}).get("keys_url")
                if url:
                    import webbrowser
                    webbrowser.open(url)
                return self._json({"ok": bool(url)})
            if act == "ant_login":
                if not self._mac_only():
                    return
                import shutil
                if not shutil.which("ant"):
                    return self._json({"error": "ant is not installed. Run: curl -fsSL https://platform.claude.com/install/ant.sh | sh"}, 400)
                import subprocess
                subprocess.Popen(["ant", "auth", "login"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return self._json({"ok": True})
            if act == "ant_logout":
                if not self._mac_only():
                    return
                import shutil, subprocess
                if shutil.which("ant"):
                    subprocess.run(["ant", "auth", "logout", "--force"],
                                   capture_output=True, timeout=15)
                b.models.forget_client("anthropic")
                return self._json({"ok": True})
            if act in ("key", "key_delete"):
                if not self._mac_only():
                    return
                provider = str(data.get("provider", ""))
                if provider not in atlas_models.CLOUD:
                    return self._json({"error": "unknown provider"}, 400)
                if act == "key_delete":
                    atlas_models.delete_key(provider)
                    b.models.forget_client(provider)
                    return self._json({"ok": True})
                key = str(data.get("key", "")).strip()
                if len(key) < 10 or any(ch.isspace() for ch in key):
                    return self._json({"error": "That doesn't look like an API key."}, 400)
                old = atlas_models.get_key(provider)
                atlas_models.save_key(provider, key)
                b.models.forget_client(provider)
                names, err = b.models.available(provider, refresh=True)
                if err:                                   # check it works before keeping it
                    if old:
                        atlas_models.save_key(provider, old)
                    else:
                        atlas_models.delete_key(provider)
                    b.models.forget_client(provider)
                    return self._json({"error": f"Couldn't use that key: {err}"}, 400)
                return self._json({"ok": True, "models": len(names)})
        except (ValueError, RuntimeError, OSError) as e:
            return self._json({"error": str(e)}, 400)
        return self._json({"error": "unknown"}, 404)

    def _voiceid_post(self, data: dict):
        """Set-up and settings for recognising your voice. Recording uses the Mac's mic."""
        vid = APP.voiceid
        if not vid:
            return self._json({"error": "Voice recognition needs one more package: "
                                        "pip install sherpa-onnx  (then restart Atlas)"}, 503)
        act = self.path.rsplit("/", 1)[-1]
        try:
            if act == "start":          # pause listening, make sure the model is here
                APP.enrolling, APP.enroll_clips = True, {}
                if core.SPEAKER:
                    core.SPEAKER.stop()
                vid.ensure_model(on_status=lambda t: APP.hub.emit("status", text=t))
                if not APP._ensure_listener():
                    APP.enrolling = False
                    return self._json({"error": "The microphone isn't available."}, 503)
                return self._json({"ok": True, "phrases": atlas_voiceid.PHRASES})
            if act in ("record", "test"):  # record one phrase (or a test sentence)
                if not APP.enrolling:
                    return self._json({"error": "Set-up isn't running"}, 409)
                if core.SPEAKER:
                    core.SPEAKER.wait()
                deadline = time.time() + 12
                with APP.mic_lock:
                    audio = APP.listener.record_utterance(
                        silence_secs=1.0, max_secs=12, on_level=APP._level,
                        should_stop=lambda: not APP.enrolling or time.time() > deadline)
                APP.hub.emit("level", v=0)
                secs = 0 if audio is None else len(audio) / atlas_voiceid.RATE
                if secs < 1.2:
                    return self._json({"ok": False, "secs": round(secs, 1),
                                       "error": "I didn't catch enough of that. Try again, a little closer."})
                if act == "test":
                    if not vid.trained():
                        return self._json({"error": "Set up your voice first"}, 409)
                    s = vid.score(audio)
                    need = vid.needed(secs)
                    return self._json({"ok": True, "score": round(s, 3), "needed": need,
                                       "match": s >= need, "secs": round(secs, 1)})
                APP.enroll_clips[int(data.get("i", len(APP.enroll_clips)))] = audio
                return self._json({"ok": True, "secs": round(secs, 1), "count": len(APP.enroll_clips)})
            if act == "finish":
                clips = [APP.enroll_clips[k] for k in sorted(APP.enroll_clips)]
                result = vid.enroll(clips)
                APP.enrolling, APP.enroll_clips = False, {}
                APP.hub.emit("notice", text="Voice recognition is on: I'll only respond to your voice.")
                return self._json({"ok": True, **result, **vid.status()})
            if act in ("cancel", "done"):
                APP.enrolling, APP.enroll_clips = False, {}
                return self._json(vid.status())
            if act == "settings":
                vid.settings(enabled=data.get("enabled"), threshold=data.get("threshold"),
                             learn=data.get("learn"))
                if vid.enabled:
                    threading.Thread(target=vid.ensure_model, daemon=True).start()
                return self._json(vid.status())
            if act == "reset":
                vid.reset()
                APP.hub.emit("notice", text="Voiceprint deleted: I'll respond to any voice again.")
                return self._json(vid.status())
        except (ValueError, RuntimeError, OSError) as e:
            return self._json({"ok": False, "error": str(e)}, 400)
        return self._json({"error": "unknown"}, 404)

    def _agents_post(self, data: dict):
        mgr = APP.brain.agents if APP.brain else None
        try:
            if self.path == "/api/agents/save":
                return self._json({"agent": atlas_agents.save_agent(data.get("agent", {}))})
            if self.path == "/api/agents/delete":
                return self._json({"ok": atlas_agents.delete_agent(str(data.get("id", "")))})
            if self.path == "/api/workflows/save":
                return self._json({"workflow": atlas_agents.save_workflow(data.get("workflow", {}))})
            if self.path == "/api/workflows/delete":
                return self._json({"ok": atlas_agents.delete_workflow(str(data.get("id", "")))})
            if not mgr:
                return self._json({"error": "Still starting up"}, 503)
            if self.path == "/api/tasks/start":
                if data.get("agent_id") == "__team__":
                    roles = data.get("roles") or None
                    if roles:
                        roles = [str(r) for r in roles if str(r).strip()]
                    return self._json({"task": mgr.start_team(str(data.get("request", "")),
                                                              str(data.get("folder", "")),
                                                              roles=roles)})
                return self._json({"task": mgr.start(str(data.get("agent_id", "")),
                                                     str(data.get("request", "")))})
            if self.path == "/api/tasks/cancel":
                return self._json({"ok": mgr.cancel(str(data.get("id", "")))})
            if self.path == "/api/tasks/pause":
                return self._json({"ok": mgr.pause(str(data.get("id", "")))})
            if self.path == "/api/tasks/resume":
                return self._json({"ok": mgr.resume(str(data.get("id", "")))})
            if self.path == "/api/tasks/all":   # pause or resume everything
                action = data.get("action")
                ids = [t["id"] for t in mgr.list(100)
                       if t["status"] in (("running", "queued") if action == "pause" else ("paused", "interrupted"))]
                fn = mgr.pause if action == "pause" else mgr.resume
                return self._json({"count": sum(1 for i in ids if fn(i))})
            if self.path == "/api/tasks/delete":
                return self._json({"ok": mgr.delete(str(data.get("id", "")))})
            if self.path == "/api/tasks/reply":
                ok = mgr.reply(str(data.get("id", "")), str(data.get("text", "")))
                return self._json({"ok": ok})
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        return self._send(404, b"not found", "text/plain")

    def _voice_clip(self, raw: bytes, client: str):
        if not raw:
            return self._json({"error": "empty recording"}, 400)
        ctype = (self.headers.get("Content-Type") or "").lower()
        ext = ".m4a" if "mp4" in ctype or "m4a" in ctype or "aac" in ctype else \
              ".ogg" if "ogg" in ctype else ".wav" if "wav" in ctype else ".webm"
        fd, path = tempfile.mkstemp(suffix=ext, prefix="atlas-phone-")
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        try:
            text = APP.phone_clip(path, client[:40])
        except Exception as e:  # noqa: BLE001
            return self._json({"error": f"Couldn't understand the recording: {e}"}, 500)
        return self._json({"text": text})

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        q = APP.hub.subscribe(self.headers.get("Last-Event-ID"))
        try:
            hello = {"type": "hello", **APP.snapshot(), "client_local": self.local}
            self.wfile.write(f"data: {json.dumps(hello)}\n\n".encode())
            self.wfile.flush()
            while True:
                try:
                    frame = q.get(timeout=15)
                    self.wfile.write(frame.encode())
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            APP.hub.unsubscribe(q)
            self.close_connection = True

    def _notify_api(self, data: dict):
        notes = APP.notes
        if self.path == "/api/focus":
            if self.local and not data.get("endpoint"):
                notes.page_focus(bool(data.get("visible")))
            if data.get("endpoint"):
                notes.push.seen(str(data["endpoint"]), bool(data.get("visible")), str(data.get("client", ""))[:40])
            return self._json({"ok": True})
        if self.path == "/api/push/subscribe":
            if not atlas_notify.push_available():
                return self._json({"error": "Phone notifications need one more package on the Mac: "
                                            "pip install pywebpush"}, 400)
            try:
                notes.push.subscribe(data.get("subscription") or {}, str(data.get("name", "Phone")),
                                     str(data.get("client", ""))[:40])
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            return self._json(notes.status(self.local))
        if self.path == "/api/push/unsubscribe":
            notes.push.unsubscribe(str(data.get("endpoint", "")))
            return self._json(notes.status(self.local))
        if self.path == "/api/notify/settings":
            atlas_notify.save_settings(**{k: v for k, v in data.items() if k in atlas_notify.DEFAULTS})
            return self._json(notes.status(self.local))
        if self.path == "/api/notify/test":
            if data.get("where") == "phone":
                return self._json(notes.test("phone", str(data.get("endpoint", ""))))
            if not self._mac_only():
                return
            return self._json(notes.test("mac"))
        if self.path == "/api/notify/open_settings":
            if not self._mac_only():
                return
            atlas_notify.open_mac_settings()
            return self._json({"ok": True})
        return self._send(404, b'{"error":"not found"}', "application/json")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 25_000_000:
            return self._send(413, b"too large", "text/plain")
        raw = self.rfile.read(length) if length else b""
        if not self._gate():
            return
        # only accept requests from our own page (protects against other websites)
        origin = self.headers.get("Origin", "")
        if origin and urlparse(origin).netloc != (self.headers.get("Host") or ""):
            return self._send(403, b"forbidden", "text/plain")
        url = urlparse(self.path)
        if url.path == "/api/voice_clip":
            return self._voice_clip(raw, parse_qs(url.query).get("client", [""])[0])
        try:
            data = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            data = {}
        if self.path in ("/api/pick_folder", "/api/open_voice_settings") or self.path.startswith("/api/phone/"):
            if not self._mac_only():
                return
        if self.path == "/api/phone/lan":
            set_lan_access(bool(data.get("on")))
            return self._json(phone_info())
        if self.path == "/api/phone/reset":
            atlas_remote.reset_key()
            APP.notes.push.forget_all()     # unpaired phones stop getting notifications too
            APP.hub.emit("notice", text="Phone pairing reset: paired phones need to scan the new code")
            return self._json(phone_info())
        if self.path == "/api/phone/tailscale":
            out = atlas_remote.tailscale_serve(PORT)
            return self._json(dict(phone_info(), output=out))

        if self.path == "/api/folders":
            saved = atlas_files.save_folders(data.get("folders", []))
            APP.hub.emit("notice", text=f"File access updated: {len(saved)} folder(s) shared")
            return self._json({"folders": saved})
        if self.path == "/api/history/open":
            ok = False
            try:
                ok = APP.open_conversation(str(data.get("id", "")))
            except ValueError:
                pass
            return self._json({"ok": ok}, 200 if ok else 404)
        if self.path == "/api/history/delete":
            try:
                conv_id = str(data.get("id", ""))
                was_current = APP.brain and APP.brain.store.current_id == conv_id
                ok = bool(APP.brain) and APP.brain.store.delete(conv_id)
                if ok and was_current:
                    APP.clear()
            except ValueError:
                ok = False
            return self._json({"ok": ok})
        if self.path.startswith("/api/agents/") or self.path.startswith("/api/tasks/") or self.path.startswith("/api/workflows/"):
            return self._agents_post(data)
        if self.path.startswith("/api/models/"):
            return self._models_post(data)
        if self.path.startswith("/api/voiceid/"):
            if not self._mac_only():
                return
            return self._voiceid_post(data)
        if self.path == "/api/profile":
            old_name = core.ASSISTANT_NAME
            profile = core.atlas_profile.save_profile(data.get("profile", {}))
            core.apply_profile()
            APP.hub.emit("ready", **APP.snapshot())
            msg = "Personality updated"
            if core.ASSISTANT_NAME != old_name:
                msg += f". Wake word is now “{core.WAKE_WORD.title()}”"
            APP.hub.emit("notice", text=msg)
            return self._json({"profile": profile})
        if self.path == "/api/voice/preview" and core.SPEAKER:
            core.SPEAKER.preview(str(data.get("engine", "")), str(data.get("voice", "")),
                                 data.get("speed"),
                                 f"{core.atlas_profile.with_name('Hello')}. This is how {core.ASSISTANT_NAME} would sound.")
            return self._json({"ok": True})
        if self.path == "/api/voice/set" and core.SPEAKER:
            core.SPEAKER.configure(engine=data.get("engine"), mac_voice=data.get("mac_voice"),
                                   kokoro_voice=data.get("kokoro_voice"), speed=data.get("speed"))
            APP.hub.emit("notice", text=f"Voice changed: {core.SPEAKER.describe()}")
            return self._json(core.SPEAKER.status())
        if self.path == "/api/open_voice_settings":
            if sys.platform == "darwin":
                subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.universalaccess"])
            return self._json({"ok": True})
        if self.path == "/api/pick_folder":
            return self._json({"path": pick_folder()})
        if self.path.startswith("/api/notify") or self.path in ("/api/focus", "/api/push/subscribe",
                                                                  "/api/push/unsubscribe"):
            return self._notify_api(data)
        if self.path == "/api/ask":
            threading.Thread(target=APP.ask, args=(str(data.get("text", "")),), kwargs={
                "source": "typed" if self.local else "phone", "origin": str(data.get("client", ""))[:40],
                "speak_local": self.local}, daemon=True).start()
        elif self.path == "/api/voice":
            if data.get("on"):
                APP.voice_on.set()
            else:
                APP.voice_on.clear()
            atlas_audio.save_settings(hands_free=APP.voice_on.is_set())
            APP.hub.emit("voice", on=APP.voice_on.is_set())
            if not APP.ask_lock.locked() and not APP.speaking:
                APP.set_state(APP.idle_state())
        elif self.path == "/api/wake":
            APP.wake_required = bool(data.get("required", True))
            atlas_audio.save_settings(wake_word_required=APP.wake_required)
            APP.hub.emit("wake", required=APP.wake_required)
        elif self.path == "/api/listen":
            if core.SPEAKER:
                core.SPEAKER.stop()
            APP.listen_once.set()
        elif self.path == "/api/speak":
            APP.speak_on = bool(data.get("on"))
            atlas_audio.save_settings(speak_replies=APP.speak_on)
            if not APP.speak_on and core.SPEAKER:
                core.SPEAKER.stop()
            APP.hub.emit("speak", on=APP.speak_on)
        elif self.path == "/api/stop":
            APP.listen_once.clear()
            if core.SPEAKER:
                core.SPEAKER.stop()
        elif self.path == "/api/clear":
            APP.clear()
        else:
            return self._send(404, b"not found", "text/plain")
        self._send(200, b'{"ok":true}', "application/json")


def pick_folder() -> str:
    """Show the native macOS folder picker. Returns '' if cancelled or unavailable."""
    if sys.platform != "darwin":
        return ""
    script = (f'POSIX path of (choose folder with prompt '
              f'"Choose a folder to share with {core.ASSISTANT_NAME}")')
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=300)
        return r.stdout.strip().rstrip("/") if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def set_mac_app_identity():
    """Show our icon in the Dock and our name in the menu bar instead of Python's."""
    if sys.platform != "darwin":
        return
    try:
        from Foundation import NSBundle
        info = NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = core.ASSISTANT_NAME
        from AppKit import NSApplication, NSImage
        icon = HERE / "atlas_icon.png"
        if icon.exists():
            image = NSImage.alloc().initWithContentsOfFile_(str(icon))
            NSApplication.sharedApplication().setApplicationIconImage_(image)
    except Exception as e:  # noqa: BLE001  (pyobjc missing etc. — purely cosmetic)
        print(f"(couldn't set app icon: {e})")


def fix_mac_first_click():
    """On a Mac, a window that isn't the active app swallows the first click (it only
    brings the window forward), so every button needs two clicks. Tell the web view to
    act on the first click straight away."""
    if sys.platform != "darwin":
        return
    try:
        import objc
        from webview.platforms.cocoa import BrowserView

        def acceptsFirstMouse_(self, event):
            return True

        objc.classAddMethods(BrowserView.WebKitHost, [
            objc.selector(acceptsFirstMouse_, selector=b"acceptsFirstMouse:", signature=b"Z@:@")])
    except Exception as e:  # noqa: BLE001  (cosmetic; never stop the app over it)
        print(f"(couldn't enable first-click: {e})")


def activate_mac_window():
    """Runs once the window is up: make it the active app, so clicks and typing go
    straight to it (newer macOS doesn't always do this for apps started from Terminal)."""
    if sys.platform != "darwin":
        return
    try:
        time.sleep(0.6)
        from AppKit import NSApplication, NSRunningApplication
        from PyObjCTools import AppHelper

        def bring_forward():
            app = NSApplication.sharedApplication()
            NSRunningApplication.currentApplication().activateWithOptions_(1 << 1)  # ignore other apps
            app.activateIgnoringOtherApps_(True)
            for w in app.windows():
                w.makeKeyAndOrderFront_(None)
        AppHelper.callAfter(bring_forward)
    except Exception as e:  # noqa: BLE001
        print(f"(couldn't activate window: {e})")


SERVER: "ThreadingHTTPServer | None" = None
SERVER_LOCK = threading.Lock()


def lan_access_enabled() -> bool:
    return bool(atlas_audio.load_settings().get("lan_access", False))


def start_server(lan: bool):
    """Listen on this Mac only, or (lan=True) on the Wi-Fi network too."""
    global SERVER
    with SERVER_LOCK:
        old = SERVER
        if old:
            old.shutdown()
            old.server_close()
        server = ThreadingHTTPServer(("0.0.0.0" if lan else HOST, PORT), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        SERVER = server


def set_lan_access(on: bool):
    atlas_audio.save_settings(lan_access=on)
    # switch over after this response has gone out (open pages reconnect by themselves)
    threading.Timer(0.3, start_server, args=(on,)).start()
    APP.hub.emit("notice", text="Wi-Fi access " + ("on" if on else "off"))


def phone_info() -> dict:
    key = atlas_remote.get_key()
    info = {"lan": lan_access_enabled(), "port": PORT, "lan_url": None, "lan_qr": None,
            "tailscale": atlas_remote.tailscale_status(PORT), "ts_qr": None}
    ip = atlas_remote.lan_ip()
    if ip:
        info["lan_url"] = f"http://{ip}:{PORT}/?key={key}"
        info["lan_qr"] = atlas_remote.qr_svg(info["lan_url"]) if info["lan"] else None
    ts = info["tailscale"]
    if ts.get("url"):
        ts["pair_url"] = f"{ts['url']}/?key={key}"
        info["ts_qr"] = atlas_remote.qr_svg(ts["pair_url"]) if ts.get("serving") else None
    info["qr_available"] = atlas_remote.qr_svg("x") is not None
    return info


def main():
    global APP
    APP = App()
    start_server(lan_access_enabled())
    threading.Thread(target=APP.boot, daemon=True).start()
    threading.Thread(target=APP.mic_worker, daemon=True).start()
    url = f"http://{HOST}:{PORT}/"
    print(f"{core.ASSISTANT_NAME} interface running at {url}  (Ctrl+C to quit)")

    try:
        import webview  # pywebview: a native window instead of a browser tab
        set_mac_app_identity()
        webview.create_window(core.ASSISTANT_NAME, url, width=1180, height=780,
                              min_size=(760, 560), background_color="#05080f")
        fix_mac_first_click()
        webview.start(activate_mac_window)
    except ImportError:
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    print(f"\n{core.ASSISTANT_NAME} offline.")
    os._exit(0)


if __name__ == "__main__":
    main()
