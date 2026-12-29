#!/usr/bin/env python3
"""
Graphical interface for the assistant — FastAPI + WebSocket edition.

    python gui.py          (or  python atlas.py --gui)

Opens a native window if pywebview is installed, otherwise your web browser.
Everything is served locally on http://127.0.0.1:8765 and never leaves your Mac.
"""

import asyncio
import json
import os
import queue
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections import deque
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Migrate data directory from ~/.jarvis to ~/.atlas on first run after rename
def _migrate_data_dir():
    import shutil
    old, new = Path.home() / ".jarvis", Path.home() / ".atlas"
    if old.exists() and not new.exists():
        shutil.move(str(old), str(new))
_migrate_data_dir()

import atlas as core  # noqa: E402
import atlas_agents  # noqa: E402
import atlas_audio  # noqa: E402
import atlas_files  # noqa: E402
import atlas_history  # noqa: E402
import atlas_models  # noqa: E402
import atlas_notify  # noqa: E402
import atlas_remote  # noqa: E402
import atlas_storage  # noqa: E402
import atlas_voiceid  # noqa: E402
import atlas_wake  # noqa: E402

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

HOST = "127.0.0.1"
PORT = int(os.getenv("ATLAS_GUI_PORT", "8765"))
HERE = Path(__file__).resolve().parent
HTML_FILE = HERE / "gui.html"
STATIC_DIR = HERE / "static"
STATIC_ICONS = {
    "/mark.svg": (HERE / "atlas_mark.svg", "image/svg+xml"),
    "/icon.png": (HERE / "atlas_icon.png", "image/png"),
    "/apple-touch-icon.png": (HERE / "atlas_touch_180.png", "image/png"),
    "/icon-192.png": (HERE / "atlas_192.png", "image/png"),
    "/icon-512.png": (HERE / "atlas_512.png", "image/png"),
    "/sw.js": (HERE / "atlas_sw.js", "text/javascript; charset=utf-8"),
}
AUTO_LISTEN = os.getenv("ATLAS_AUTO_LISTEN", "1") == "1"
CONVO_SECS = int(os.getenv("ATLAS_CONVERSATION_TIMEOUT", "30"))


# --------------------------------------------------------------------------- #
# Event hub: pushes live updates over WebSocket
# --------------------------------------------------------------------------- #
class Hub:
    """Broadcasts events to every connected window/phone. The same boot+seq
    envelope as before: a reconnecting client sends its last-seen numbers and
    only missed events are replayed."""
    REPLAY = {"user", "assistant", "start", "say", "tool", "done",
              "notice", "error", "agentdone", "question"}
    BACKLOG = 400

    def __init__(self):
        self._clients: set[WebSocket] = set()
        self._backlog: deque = deque(maxlen=self.BACKLOG)
        self._lock = asyncio.Lock()
        self.boot = secrets.token_hex(3)
        self._seq = 0
        self._loop: asyncio.AbstractEventLoop | None = None

    async def connect(self, ws: WebSocket, last_boot: str, last_n: int):
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)
        # replay what was missed on the same boot session
        if last_boot == self.boot:
            for ev in self._backlog:
                if ev.get("n", 0) > last_n:
                    try:
                        await ws.send_json(ev)
                    except Exception:  # noqa: BLE001
                        break
        else:
            # new boot: send the full backlog so the page renders its history
            for ev in self._backlog:
                try:
                    await ws.send_json(ev)
                except Exception:  # noqa: BLE001
                    break

    async def disconnect(self, ws: WebSocket):
        async with self._lock:
            self._clients.discard(ws)

    async def _broadcast(self, payload: dict):
        async with self._lock:
            dead = set()
            for ws in self._clients:
                try:
                    await ws.send_json(payload)
                except Exception:  # noqa: BLE001
                    dead.add(ws)
            self._clients -= dead

    async def emit_async(self, kind: str, **data):
        self._seq += 1
        payload = {"kind": kind, "n": self._seq, "boot": self.boot, **data}
        if kind == "cleared":
            self._backlog.clear()
        elif kind in self.REPLAY:
            self._backlog.append(payload)
        await self._broadcast(payload)

    def emit(self, kind: str, **data):
        """Thread-safe emit — called from agent worker threads and the App."""
        loop = self._loop
        if loop is None or not loop.is_running():
            return
        asyncio.run_coroutine_threadsafe(self.emit_async(kind, **data), loop)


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
        saved = atlas_audio.load_settings()
        self.speak_on = bool(saved.get("speak_replies", True))
        self.hands_free_saved = saved.get("hands_free")
        self.state = "loading"
        self.error = ""
        self.speaking = False
        self.speech_started_at = 0.0
        self.last_level_emit = 0.0
        self.speech_onset = None
        self.last_activity = 0.0
        self.wake_required = atlas_audio.load_settings().get("wake_word_required", True)
        self.enrolling = False
        self.enroll_clips: dict = {}
        self.voiceid = None
        if atlas_voiceid.available():
            try:
                self.voiceid = atlas_voiceid.VoiceID.shared()
                if self.voiceid.enabled:
                    threading.Thread(target=self.voiceid.ensure_model, daemon=True).start()
            except Exception as e:  # noqa: BLE001
                print(f"(Voice recognition unavailable: {e})")

        try:
            core.SPEAKER = core.Speaker()
            core.SPEAKER.on_state = self._on_speaking
        except Exception as e:  # noqa: BLE001
            print(f"(Voice output unavailable: {e})")
        self.notes = atlas_notify.Notifications()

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
            self.mark_activity()
            self.set_state(self.idle_state())

    def _agent_event(self, kind: str, task: dict, **extra):
        self.hub.emit("task", event=kind, task=task)
        if kind == "question":
            self.hub.emit("question", id=task["id"], question=extra.get("question", ""),
                          agent=task.get("agent_name", ""))
            self.notes.notify("agents", core.ASSISTANT_NAME, extra.get("question", ""),
                              subtitle=f"{task.get('agent_name') or 'An agent'} needs your input")
        if kind in ("finished", "failed"):
            msg = self.brain.announcement(task)
            loud = self.brain.should_announce(kind, task)
            chain = task.get("chain") or {}
            self.hub.emit("agentdone", text=msg, id=task["id"], status=task["status"], quiet=not loud,
                          agent=task.get("agent_name", ""), run=chain.get("run", ""),
                          pos=chain.get("pos", 0), len=chain.get("len", 0))
            if loud and core.SPEAKER and self.speak_on:
                core.SPEAKER.say(msg)
            if loud:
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
        self.brain.ollama.on_event = self._ollama_event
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
        try:
            text = atlas_audio.Transcriber.shared().transcribe_file(path, hotwords=core.ASSISTANT_NAME)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        _, stripped = atlas_wake.match_wake(text, core.WAKE_WORD)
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
            if self.speaking or self.speech_started_at > started:
                continue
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
                    self.mark_activity()
                    if core.SPEAKER and self.speak_on:
                        core.SPEAKER.say(core.atlas_profile.with_name("Yes") + "?")
                    continue
            elif in_convo or not self.wake_required:
                request = text
            else:
                self.hub.emit("heard", text=text)
                self.set_state(self.idle_state())
                continue
            self.ask(request, source="voice", stt=stt)


APP: App


# --------------------------------------------------------------------------- #
# Auth helpers (ported from the old Handler._gate / _mac_only)
# --------------------------------------------------------------------------- #
def _is_local(request: Request) -> bool:
    return atlas_remote.is_local(request.client.host if request.client else "127.0.0.1",
                                 request.headers)


def _is_local_ws(ws: WebSocket) -> bool:
    return atlas_remote.is_local(ws.client.host if ws.client else "127.0.0.1",
                                 ws.headers)


def _authed(request: Request) -> bool:
    if _is_local(request):
        return True
    cookies = request.cookies
    key = cookies.get(atlas_remote.COOKIE)
    return atlas_remote.key_ok(key)


def _authed_ws(ws: WebSocket) -> bool:
    if _is_local_ws(ws):
        return True
    cookies = ws.cookies
    key = cookies.get(atlas_remote.COOKIE)
    return atlas_remote.key_ok(key)


PUBLIC_PATHS = {"/icon.png", "/mark.svg", "/apple-touch-icon.png", "/icon-192.png", "/icon-512.png"}

UNPAIRED_PAGE = lambda name: (
    f"<!doctype html><meta name=viewport content='width=device-width,initial-scale=1,viewport-fit=cover'>"
    f"<meta name=theme-color content='#0e1017'><title>{name}</title>"
    f"<body style='margin:0;background:#0e1017;color:#f0ece2;font:16px ui-rounded,-apple-system,sans-serif;"
    f"display:grid;place-items:center;min-height:100vh;text-align:center;padding:24px;box-sizing:border-box'>"
    f"<div><img src='/apple-touch-icon.png' width=96 height=96 style='border-radius:22px' alt=''>"
    f"<h2 style='margin:18px 0 8px'>Not paired</h2>"
    f"<p style='color:#7880a0;max-width:320px;line-height:1.5'>On your Mac, open {name} → "
    f"<b>Settings → Phone</b> and scan the QR code with this phone's camera.</p></div>"
)


# --------------------------------------------------------------------------- #
# FastAPI application
# --------------------------------------------------------------------------- #
app = FastAPI(docs_url=None, redoc_url=None)


@app.on_event("startup")
async def _startup():
    global APP
    APP = App()
    APP.hub._loop = asyncio.get_event_loop()
    # run the file migration and brain boot in background threads
    await asyncio.to_thread(_do_startup)
    threading.Thread(target=APP.mic_worker, daemon=True).start()


def _do_startup():
    atlas_storage.migrate_from_files()
    APP.boot()


@app.on_event("shutdown")
async def _shutdown():
    pass


# --------------------------------------------------------------------------- #
# WebSocket endpoint (replaces SSE /events)
# --------------------------------------------------------------------------- #
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    if not _authed_ws(ws):
        await ws.close(code=4001)
        return
    # client sends its last-seen boot+n as headers or query params
    last_boot = ws.headers.get("x-last-boot", "") or ws.query_params.get("boot", "")
    try:
        last_n = int(ws.headers.get("x-last-n", "0") or ws.query_params.get("n", "0"))
    except ValueError:
        last_n = 0
    await APP.hub.connect(ws, last_boot, last_n)
    # send hello immediately
    try:
        is_local = _is_local_ws(ws)
        await ws.send_json({"kind": "hello", **APP.snapshot(), "client_local": is_local})
    except Exception:  # noqa: BLE001
        await APP.hub.disconnect(ws)
        return
    try:
        while True:
            # Keep connection alive; client may send ping JSON or last-seen updates
            msg = await ws.receive_text()
            try:
                data = json.loads(msg)
                # client can send updated last-seen without reconnecting
                if "lastBoot" in data and "lastN" in data:
                    pass  # acknowledged; replay already done on connect
            except (json.JSONDecodeError, TypeError):
                pass
    except WebSocketDisconnect:
        pass
    finally:
        await APP.hub.disconnect(ws)


# --------------------------------------------------------------------------- #
# Auth middleware for page/key redirect
# --------------------------------------------------------------------------- #
@app.middleware("http")
async def _auth_middleware(request: Request, call_next):
    path = urlparse(str(request.url)).path
    if path in PUBLIC_PATHS:
        return await call_next(request)
    # ?key=… on the root page → set cookie and redirect
    if path in ("/", "/index.html") and request.method == "GET":
        key = request.query_params.get("key")
        if key and atlas_remote.key_ok(key):
            secure = "; Secure" if atlas_remote.is_https(request.headers) else ""
            resp = Response(status_code=302, headers={
                "Location": "/",
                "Set-Cookie": (f"{atlas_remote.COOKIE}={key}; Path=/; Max-Age=31536000; "
                               f"HttpOnly; SameSite=Lax{secure}"),
            })
            return resp
    is_local = atlas_remote.is_local(
        request.client.host if request.client else "127.0.0.1",
        request.headers)
    key = request.cookies.get(atlas_remote.COOKIE)
    if is_local or atlas_remote.key_ok(key):
        return await call_next(request)
    # unauthenticated
    if path in ("/", "/index.html"):
        return HTMLResponse(UNPAIRED_PAGE(core.ASSISTANT_NAME), status_code=401)
    return JSONResponse({"error": "not paired"}, status_code=401)


# --------------------------------------------------------------------------- #
# CSRF check for POST (same as old Handler.do_POST origin check)
# --------------------------------------------------------------------------- #
def _check_origin(request: Request) -> bool:
    origin = request.headers.get("origin", "")
    if origin:
        host = request.headers.get("host", "")
        if urlparse(origin).netloc != host:
            return False
    return True


# --------------------------------------------------------------------------- #
# GET routes
# --------------------------------------------------------------------------- #
@app.get("/")
async def serve_root():
    return FileResponse(str(HTML_FILE), media_type="text/html")


@app.get("/index.html")
async def serve_index():
    return FileResponse(str(HTML_FILE), media_type="text/html")


@app.get("/manifest.webmanifest")
async def serve_manifest(request: Request):
    start = "/?source=homescreen"
    is_local = _is_local(request)
    key = None if is_local else request.cookies.get(atlas_remote.COOKIE)
    if key and atlas_remote.key_ok(key):
        start = f"/?key={quote(key)}&source=homescreen"
    manifest = {
        "id": "/", "name": core.ASSISTANT_NAME, "short_name": core.ASSISTANT_NAME,
        "description": "Your personal assistant, running on your Mac.",
        "start_url": start, "scope": "/", "display": "standalone", "orientation": "portrait",
        "background_color": "#0e1017", "theme_color": "#0e1017",
        "icons": [
            {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    return Response(json.dumps(manifest), media_type="application/manifest+json",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/phone")
async def api_phone(request: Request):
    if not _is_local(request):
        return JSONResponse({"error": "only available on the Mac"}, status_code=403)
    return JSONResponse(phone_info())


@app.get("/api/folders")
async def api_folders():
    return JSONResponse({"folders": atlas_files.load_folders()})


@app.get("/api/profile")
async def api_profile():
    return JSONResponse({"profile": core.atlas_profile.load_profile(),
                         "options": core.atlas_profile.options()})


@app.get("/api/agents")
async def api_agents():
    return JSONResponse({"agents": atlas_agents.list_agents(), "team": atlas_agents.TEAM_ORDER,
                         "decide_default": atlas_agents.decide_threshold(),
                         "skills": {k: {"label": v["label"], "desc": v["desc"]}
                                    for k, v in atlas_agents.SKILLS.items()}})


@app.get("/api/workflows")
async def api_workflows():
    return JSONResponse({"workflows": atlas_agents.list_workflows()})


@app.get("/api/tasks")
async def api_tasks():
    return JSONResponse({"tasks": APP.brain.agents.list() if APP.brain else []})


@app.get("/api/tasks/{task_id}")
async def api_task_detail(task_id: str):
    task = APP.brain.agents.load(task_id) if APP.brain else None
    return JSONResponse(task or {"error": "not found"}, status_code=200 if task else 404)


@app.get("/api/models")
async def api_models(request: Request, refresh: str = ""):
    if not APP.brain:
        return JSONResponse({"error": "Still starting up"}, status_code=503)
    b = APP.brain
    cat = b.models.catalogue(refresh=bool(refresh))
    agent_default = atlas_audio.load_settings().get("agent_model", "")
    is_local = _is_local(request)
    return JSONResponse({**cat, "chat": b.chat_ref, "chat_label": b.model,
                         "agent": agent_default, "can_edit_keys": is_local,
                         "ollama": b.ollama.status()})


@app.get("/api/notify")
async def api_notify(request: Request):
    return JSONResponse(APP.notes.status(_is_local(request)))


@app.get("/api/voiceid")
async def api_voiceid(request: Request):
    if not _is_local(request):
        return JSONResponse({"error": "only available on the Mac"}, status_code=403)
    return JSONResponse(APP.voiceid.status() if APP.voiceid else
                        {"available": False, "phrases": atlas_voiceid.PHRASES})


@app.get("/api/voices")
async def api_voices():
    if not core.SPEAKER:
        return JSONResponse({"error": "Voice output unavailable"}, status_code=503)
    return JSONResponse(core.SPEAKER.status())


@app.get("/api/history")
async def api_history(q: str = ""):
    items = APP.brain.store.list(q) if APP.brain else []
    return JSONResponse({"items": items, "days": atlas_history.RETENTION_DAYS})


# static icon routes — no-store so iOS always fetches fresh on add-to-homescreen
_NO_CACHE = {"Cache-Control": "no-store"}
for _path, (_file, _ctype) in STATIC_ICONS.items():
    def _make_route(fp=_file, ct=_ctype):
        async def _route():
            if fp.exists():
                return FileResponse(str(fp), media_type=ct, headers=_NO_CACHE)
            return Response(status_code=404)
        return _route
    app.get(_path)(_make_route())


# --------------------------------------------------------------------------- #
# POST helpers
# --------------------------------------------------------------------------- #
async def _body(request: Request) -> dict:
    try:
        return await request.json()
    except Exception:  # noqa: BLE001
        return {}


def _mac_only(request: Request):
    if not _is_local(request):
        return JSONResponse({"error": "only available on the Mac"}, status_code=403)
    return None


# --------------------------------------------------------------------------- #
# Models POST
# --------------------------------------------------------------------------- #
@app.post("/api/models/{act}")
async def api_models_post(act: str, request: Request):
    if not APP.brain:
        return JSONResponse({"error": "Still starting up"}, status_code=503)
    b = APP.brain
    data = await _body(request)
    try:
        if act == "select":
            b.set_models(chat=data.get("chat") or None,
                         agent=data["agent"] if "agent" in data else None)
            APP.hub.emit("model", label=b.model, ref=b.chat_ref)
            return JSONResponse({"ok": True, "chat": b.chat_ref, "chat_label": b.model})
        if act == "pull":
            await asyncio.to_thread(b.ollama.pull, str(data.get("model", "")))
            return JSONResponse({"ok": True})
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
            return JSONResponse({"ok": True})
        if act == "memory":
            b.ollama.set_config(**{k: data.get(k) for k in ("auto", "idle_minutes", "keep_chat", "budget_gb")})
            return JSONResponse({"ok": True, "config": b.ollama.config()})
        if act == "show":
            refs = [str(r) for r in data.get("refs", [])][:500]
            atlas_models.set_shown(refs, bool(data.get("shown", True)))
            return JSONResponse({"ok": True})
        if act == "custom_add":
            return JSONResponse({"ok": True, "ref": atlas_models.add_custom(str(data.get("ref", "")))})
        if act == "custom_remove":
            atlas_models.remove_custom(str(data.get("ref", "")))
            return JSONResponse({"ok": True})
        if act == "ollama_url":
            err_resp = _mac_only(request)
            if err_resp:
                return err_resp
            names, err = b.set_ollama_url(str(data.get("url", "")))
            if err:
                return JSONResponse({"error": f"Couldn't reach Ollama there: {err}"}, status_code=400)
            return JSONResponse({"ok": True, "models": len(names)})
        if act == "open_keys_page":
            err_resp = _mac_only(request)
            if err_resp:
                return err_resp
            url = atlas_models.PROVIDERS.get(str(data.get("provider", "")), {}).get("keys_url")
            if url:
                webbrowser.open(url)
            return JSONResponse({"ok": bool(url)})
        if act == "ant_login":
            err_resp = _mac_only(request)
            if err_resp:
                return err_resp
            import shutil
            if not shutil.which("ant"):
                return JSONResponse({"error": "ant is not installed. Run: curl -fsSL https://platform.claude.com/install/ant.sh | sh"}, status_code=400)
            subprocess.Popen(["ant", "auth", "login"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return JSONResponse({"ok": True})
        if act == "ant_logout":
            err_resp = _mac_only(request)
            if err_resp:
                return err_resp
            import shutil
            if shutil.which("ant"):
                subprocess.run(["ant", "auth", "logout", "--force"],
                               capture_output=True, timeout=15)
            b.models.forget_client("anthropic")
            return JSONResponse({"ok": True})
        if act in ("key", "key_delete"):
            err_resp = _mac_only(request)
            if err_resp:
                return err_resp
            provider = str(data.get("provider", ""))
            if provider not in atlas_models.CLOUD:
                return JSONResponse({"error": "unknown provider"}, status_code=400)
            if act == "key_delete":
                atlas_models.delete_key(provider)
                b.models.forget_client(provider)
                return JSONResponse({"ok": True})
            key = str(data.get("key", "")).strip()
            if len(key) < 10 or any(ch.isspace() for ch in key):
                return JSONResponse({"error": "That doesn't look like an API key."}, status_code=400)
            old = atlas_models.get_key(provider)
            atlas_models.save_key(provider, key)
            b.models.forget_client(provider)
            names, err = await asyncio.to_thread(b.models.available, provider, True)
            if err:
                atlas_models.save_key(provider, old) if old else atlas_models.delete_key(provider)
                b.models.forget_client(provider)
                return JSONResponse({"error": f"Couldn't use that key: {err}"}, status_code=400)
            return JSONResponse({"ok": True, "models": len(names)})
    except (ValueError, RuntimeError, OSError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse({"error": "unknown"}, status_code=404)


# --------------------------------------------------------------------------- #
# VoiceID POST
# --------------------------------------------------------------------------- #
@app.post("/api/voiceid/{act}")
async def api_voiceid_post(act: str, request: Request):
    err_resp = _mac_only(request)
    if err_resp:
        return err_resp
    vid = APP.voiceid
    if not vid:
        return JSONResponse({"error": "Voice recognition needs one more package: "
                                      "pip install sherpa-onnx  (then restart Atlas)"}, status_code=503)
    data = await _body(request)
    try:
        if act == "start":
            APP.enrolling, APP.enroll_clips = True, {}
            if core.SPEAKER:
                core.SPEAKER.stop()
            await asyncio.to_thread(vid.ensure_model,
                                    on_status=lambda t: APP.hub.emit("status", text=t))
            if not APP._ensure_listener():
                APP.enrolling = False
                return JSONResponse({"error": "The microphone isn't available."}, status_code=503)
            return JSONResponse({"ok": True, "phrases": atlas_voiceid.PHRASES})
        if act in ("record", "test"):
            if not APP.enrolling:
                return JSONResponse({"error": "Set-up isn't running"}, status_code=409)
            if core.SPEAKER:
                core.SPEAKER.wait()
            deadline = time.time() + 12

            def _record():
                return APP.listener.record_utterance(
                    silence_secs=1.0, max_secs=12, on_level=APP._level,
                    should_stop=lambda: not APP.enrolling or time.time() > deadline)

            with APP.mic_lock:
                audio = await asyncio.to_thread(_record)
            APP.hub.emit("level", v=0)
            secs = 0 if audio is None else len(audio) / atlas_voiceid.RATE
            if secs < 1.2:
                return JSONResponse({"ok": False, "secs": round(secs, 1),
                                     "error": "I didn't catch enough of that. Try again, a little closer."})
            if act == "test":
                if not vid.trained():
                    return JSONResponse({"error": "Set up your voice first"}, status_code=409)
                s = vid.score(audio)
                need = vid.needed(secs)
                return JSONResponse({"ok": True, "score": round(s, 3), "needed": need,
                                     "match": s >= need, "secs": round(secs, 1)})
            APP.enroll_clips[int(data.get("i", len(APP.enroll_clips)))] = audio
            return JSONResponse({"ok": True, "secs": round(secs, 1), "count": len(APP.enroll_clips)})
        if act == "finish":
            clips = [APP.enroll_clips[k] for k in sorted(APP.enroll_clips)]
            result = await asyncio.to_thread(vid.enroll, clips)
            APP.enrolling, APP.enroll_clips = False, {}
            APP.hub.emit("notice", text="Voice recognition is on: I'll only respond to your voice.")
            return JSONResponse({"ok": True, **result, **vid.status()})
        if act in ("cancel", "done"):
            APP.enrolling, APP.enroll_clips = False, {}
            return JSONResponse(vid.status())
        if act == "settings":
            vid.settings(enabled=data.get("enabled"), threshold=data.get("threshold"),
                         learn=data.get("learn"))
            if vid.enabled:
                threading.Thread(target=vid.ensure_model, daemon=True).start()
            return JSONResponse(vid.status())
        if act == "reset":
            vid.reset()
            APP.hub.emit("notice", text="Voiceprint deleted: I'll respond to any voice again.")
            return JSONResponse(vid.status())
    except (ValueError, RuntimeError, OSError) as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return JSONResponse({"error": "unknown"}, status_code=404)


# --------------------------------------------------------------------------- #
# Agents / Workflows / Tasks POST
# --------------------------------------------------------------------------- #
@app.post("/api/agents/save")
async def api_agents_save(request: Request):
    data = await _body(request)
    return JSONResponse({"agent": atlas_agents.save_agent(data.get("agent", {}))})


@app.post("/api/agents/delete")
async def api_agents_delete(request: Request):
    data = await _body(request)
    return JSONResponse({"ok": atlas_agents.delete_agent(str(data.get("id", "")))})


@app.post("/api/workflows/save")
async def api_workflows_save(request: Request):
    data = await _body(request)
    return JSONResponse({"workflow": atlas_agents.save_workflow(data.get("workflow", {}))})


@app.post("/api/workflows/delete")
async def api_workflows_delete(request: Request):
    data = await _body(request)
    return JSONResponse({"ok": atlas_agents.delete_workflow(str(data.get("id", "")))})


@app.post("/api/tasks/start")
async def api_tasks_start(request: Request):
    if not APP.brain:
        return JSONResponse({"error": "Still starting up"}, status_code=503)
    data = await _body(request)
    mgr = APP.brain.agents
    try:
        if data.get("agent_id") == "__team__":
            roles = data.get("roles") or None
            if roles:
                roles = atlas_agents.clean_steps(roles)
            return JSONResponse({"task": mgr.start_team(str(data.get("request", "")),
                                                        str(data.get("folder", "")),
                                                        roles=roles)})
        return JSONResponse({"task": mgr.start(str(data.get("agent_id", "")),
                                               str(data.get("request", "")))})
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@app.post("/api/tasks/cancel")
async def api_tasks_cancel(request: Request):
    if not APP.brain:
        return JSONResponse({"error": "Still starting up"}, status_code=503)
    data = await _body(request)
    return JSONResponse({"ok": APP.brain.agents.cancel(str(data.get("id", "")))})


@app.post("/api/tasks/pause")
async def api_tasks_pause(request: Request):
    if not APP.brain:
        return JSONResponse({"error": "Still starting up"}, status_code=503)
    data = await _body(request)
    return JSONResponse({"ok": APP.brain.agents.pause(str(data.get("id", "")))})


@app.post("/api/tasks/resume")
async def api_tasks_resume(request: Request):
    if not APP.brain:
        return JSONResponse({"error": "Still starting up"}, status_code=503)
    data = await _body(request)
    return JSONResponse({"ok": APP.brain.agents.resume(str(data.get("id", "")))})


@app.post("/api/tasks/all")
async def api_tasks_all(request: Request):
    if not APP.brain:
        return JSONResponse({"error": "Still starting up"}, status_code=503)
    data = await _body(request)
    mgr = APP.brain.agents
    action = data.get("action")
    ids = [t["id"] for t in mgr.list(100)
           if t["status"] in (("running", "queued") if action == "pause" else ("paused", "interrupted"))]
    fn = mgr.pause if action == "pause" else mgr.resume
    return JSONResponse({"count": sum(1 for i in ids if fn(i))})


@app.post("/api/tasks/delete")
async def api_tasks_delete(request: Request):
    if not APP.brain:
        return JSONResponse({"error": "Still starting up"}, status_code=503)
    data = await _body(request)
    return JSONResponse({"ok": APP.brain.agents.delete(str(data.get("id", "")))})


@app.post("/api/tasks/reply")
async def api_tasks_reply(request: Request):
    if not APP.brain:
        return JSONResponse({"error": "Still starting up"}, status_code=503)
    data = await _body(request)
    ok = APP.brain.agents.reply(str(data.get("id", "")), str(data.get("text", "")))
    return JSONResponse({"ok": ok})


# --------------------------------------------------------------------------- #
# Misc POST routes
# --------------------------------------------------------------------------- #
@app.post("/api/ask")
async def api_ask(request: Request):
    if not _check_origin(request):
        return Response("forbidden", status_code=403)
    data = await _body(request)
    is_local = _is_local(request)
    threading.Thread(target=APP.ask, args=(str(data.get("text", "")),), kwargs={
        "source": "typed" if is_local else "phone",
        "origin": str(data.get("client", ""))[:40],
        "speak_local": is_local}, daemon=True).start()
    return JSONResponse({"ok": True})


@app.post("/api/voice_clip")
async def api_voice_clip(request: Request):
    if not _check_origin(request):
        return Response("forbidden", status_code=403)
    client = request.query_params.get("client", "")
    raw = await request.body()
    if not raw:
        return JSONResponse({"error": "empty recording"}, status_code=400)
    ctype = (request.headers.get("content-type") or "").lower()
    ext = ".m4a" if "mp4" in ctype or "m4a" in ctype or "aac" in ctype else \
          ".ogg" if "ogg" in ctype else ".wav" if "wav" in ctype else ".webm"
    fd, path = tempfile.mkstemp(suffix=ext, prefix="atlas-phone-")
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    try:
        text = await asyncio.to_thread(APP.phone_clip, path, client[:40])
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"Couldn't understand the recording: {e}"}, status_code=500)
    return JSONResponse({"text": text})


@app.post("/api/voice")
async def api_voice(request: Request):
    data = await _body(request)
    if data.get("on"):
        APP.voice_on.set()
    else:
        APP.voice_on.clear()
    atlas_audio.save_settings(hands_free=APP.voice_on.is_set())
    APP.hub.emit("voice", on=APP.voice_on.is_set())
    if not APP.ask_lock.locked() and not APP.speaking:
        APP.set_state(APP.idle_state())
    return JSONResponse({"ok": True})


@app.post("/api/wake")
async def api_wake(request: Request):
    data = await _body(request)
    APP.wake_required = bool(data.get("required", True))
    atlas_audio.save_settings(wake_word_required=APP.wake_required)
    APP.hub.emit("wake", required=APP.wake_required)
    return JSONResponse({"ok": True})


@app.post("/api/listen")
async def api_listen():
    if core.SPEAKER:
        core.SPEAKER.stop()
    APP.listen_once.set()
    return JSONResponse({"ok": True})


@app.post("/api/speak")
async def api_speak(request: Request):
    data = await _body(request)
    APP.speak_on = bool(data.get("on"))
    atlas_audio.save_settings(speak_replies=APP.speak_on)
    if not APP.speak_on and core.SPEAKER:
        core.SPEAKER.stop()
    APP.hub.emit("speak", on=APP.speak_on)
    return JSONResponse({"ok": True})


@app.post("/api/stop")
async def api_stop():
    APP.listen_once.clear()
    if core.SPEAKER:
        core.SPEAKER.stop()
    return JSONResponse({"ok": True})


@app.post("/api/clear")
async def api_clear():
    APP.clear()
    return JSONResponse({"ok": True})


@app.post("/api/folders")
async def api_folders_post(request: Request):
    data = await _body(request)
    saved = atlas_files.save_folders(data.get("folders", []))
    APP.hub.emit("notice", text=f"File access updated: {len(saved)} folder(s) shared")
    return JSONResponse({"folders": saved})


@app.post("/api/profile")
async def api_profile_post(request: Request):
    data = await _body(request)
    old_name = core.ASSISTANT_NAME
    profile = core.atlas_profile.save_profile(data.get("profile", {}))
    core.apply_profile()
    APP.hub.emit("ready", **APP.snapshot())
    msg = "Personality updated"
    if core.ASSISTANT_NAME != old_name:
        msg += ". Wake word is now “" + core.WAKE_WORD.title() + "”"
    APP.hub.emit("notice", text=msg)
    return JSONResponse({"profile": profile})


@app.post("/api/history/open")
async def api_history_open(request: Request):
    data = await _body(request)
    ok = False
    try:
        ok = APP.open_conversation(str(data.get("id", "")))
    except ValueError:
        pass
    return JSONResponse({"ok": ok}, status_code=200 if ok else 404)


@app.post("/api/history/delete")
async def api_history_delete(request: Request):
    data = await _body(request)
    try:
        conv_id = str(data.get("id", ""))
        was_current = APP.brain and APP.brain.store.current_id == conv_id
        ok = bool(APP.brain) and APP.brain.store.delete(conv_id)
        if ok and was_current:
            APP.clear()
    except ValueError:
        ok = False
    return JSONResponse({"ok": ok})


@app.post("/api/voice/preview")
async def api_voice_preview(request: Request):
    if not core.SPEAKER:
        return JSONResponse({"error": "unavailable"}, status_code=503)
    data = await _body(request)
    core.SPEAKER.preview(str(data.get("engine", "")), str(data.get("voice", "")),
                         data.get("speed"),
                         f"{core.atlas_profile.with_name('Hello')}. This is how {core.ASSISTANT_NAME} would sound.")
    return JSONResponse({"ok": True})


@app.post("/api/voice/set")
async def api_voice_set(request: Request):
    if not core.SPEAKER:
        return JSONResponse({"error": "unavailable"}, status_code=503)
    data = await _body(request)
    core.SPEAKER.configure(engine=data.get("engine"), mac_voice=data.get("mac_voice"),
                           kokoro_voice=data.get("kokoro_voice"), speed=data.get("speed"))
    APP.hub.emit("notice", text=f"Voice changed: {core.SPEAKER.describe()}")
    return JSONResponse(core.SPEAKER.status())


@app.post("/api/open_voice_settings")
async def api_open_voice_settings(request: Request):
    err_resp = _mac_only(request)
    if err_resp:
        return err_resp
    if sys.platform == "darwin":
        subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.universalaccess"])
    return JSONResponse({"ok": True})


@app.post("/api/pick_folder")
async def api_pick_folder(request: Request):
    err_resp = _mac_only(request)
    if err_resp:
        return err_resp
    path = await asyncio.to_thread(pick_folder)
    return JSONResponse({"path": path})


# -- Phone management --------------------------------------------------------
@app.post("/api/phone/lan")
async def api_phone_lan(request: Request):
    err_resp = _mac_only(request)
    if err_resp:
        return err_resp
    data = await _body(request)
    await asyncio.to_thread(set_lan_access, bool(data.get("on")))
    return JSONResponse(phone_info())


@app.post("/api/phone/reset")
async def api_phone_reset(request: Request):
    err_resp = _mac_only(request)
    if err_resp:
        return err_resp
    atlas_remote.reset_key()
    APP.notes.push.forget_all()
    APP.hub.emit("notice", text="Phone pairing reset: paired phones need to scan the new code")
    return JSONResponse(phone_info())


@app.post("/api/phone/tailscale")
async def api_phone_tailscale(request: Request):
    err_resp = _mac_only(request)
    if err_resp:
        return err_resp
    out = await asyncio.to_thread(atlas_remote.tailscale_serve, PORT)
    return JSONResponse(dict(phone_info(), output=out))


# -- Notifications -----------------------------------------------------------
@app.post("/api/focus")
async def api_focus(request: Request):
    data = await _body(request)
    notes = APP.notes
    is_local = _is_local(request)
    if is_local and not data.get("endpoint"):
        notes.page_focus(bool(data.get("visible")))
    if data.get("endpoint"):
        notes.push.seen(str(data["endpoint"]), bool(data.get("visible")), str(data.get("client", ""))[:40])
    return JSONResponse({"ok": True})


@app.post("/api/push/subscribe")
async def api_push_subscribe(request: Request):
    if not atlas_notify.push_available():
        return JSONResponse({"error": "Phone notifications need one more package on the Mac: "
                                      "pip install pywebpush"}, status_code=400)
    data = await _body(request)
    try:
        APP.notes.push.subscribe(data.get("subscription") or {}, str(data.get("name", "Phone")),
                                 str(data.get("client", ""))[:40])
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse(APP.notes.status(_is_local(request)))


@app.post("/api/push/unsubscribe")
async def api_push_unsubscribe(request: Request):
    data = await _body(request)
    APP.notes.push.unsubscribe(str(data.get("endpoint", "")))
    return JSONResponse(APP.notes.status(_is_local(request)))


@app.post("/api/notify/settings")
async def api_notify_settings(request: Request):
    data = await _body(request)
    atlas_notify.save_settings(**{k: v for k, v in data.items() if k in atlas_notify.DEFAULTS})
    return JSONResponse(APP.notes.status(_is_local(request)))


@app.post("/api/notify/test")
async def api_notify_test(request: Request):
    data = await _body(request)
    if data.get("where") == "phone":
        return JSONResponse(APP.notes.test("phone", str(data.get("endpoint", ""))))
    err_resp = _mac_only(request)
    if err_resp:
        return err_resp
    return JSONResponse(APP.notes.test("mac"))


@app.post("/api/notify/open_settings")
async def api_notify_open_settings(request: Request):
    err_resp = _mac_only(request)
    if err_resp:
        return err_resp
    atlas_notify.open_mac_settings()
    return JSONResponse({"ok": True})


# -- Serve static assets (CSS/JS extracted from gui.html) ---------------------
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# --------------------------------------------------------------------------- #
# Utilities
# --------------------------------------------------------------------------- #
def pick_folder() -> str:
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
    if sys.platform != "darwin":
        return
    try:
        from Foundation import NSBundle, NSProcessInfo
        name = core.ASSISTANT_NAME
        info = NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = name
            info["CFBundleDisplayName"] = name   # dock tooltip reads this first
        # Also patch the process name so the dock shows it before the bundle loads
        try:
            NSProcessInfo.processInfo().setValue_forKey_(name, "processName")
        except Exception:
            pass
        from AppKit import NSApplication, NSImage
        icon = HERE / "atlas_icon.png"
        if icon.exists():
            image = NSImage.alloc().initWithContentsOfFile_(str(icon))
            NSApplication.sharedApplication().setApplicationIconImage_(image)
    except Exception as e:  # noqa: BLE001
        print(f"(couldn't set app icon: {e})")


def fix_mac_first_click():
    if sys.platform != "darwin":
        return
    try:
        import objc
        from webview.platforms.cocoa import BrowserView

        def acceptsFirstMouse_(self, event):
            return True

        objc.classAddMethods(BrowserView.WebKitHost, [
            objc.selector(acceptsFirstMouse_, selector=b"acceptsFirstMouse:", signature=b"Z@:@")])
    except Exception as e:  # noqa: BLE001
        print(f"(couldn't enable first-click: {e})")


def activate_mac_window():
    if sys.platform != "darwin":
        return
    try:
        time.sleep(0.6)
        from AppKit import NSApplication, NSRunningApplication
        from PyObjCTools import AppHelper

        def bring_forward():
            app = NSApplication.sharedApplication()
            NSRunningApplication.currentApplication().activateWithOptions_(1 << 1)
            app.activateIgnoringOtherApps_(True)
            for w in app.windows():
                w.makeKeyAndOrderFront_(None)
        AppHelper.callAfter(bring_forward)
    except Exception as e:  # noqa: BLE001
        print(f"(couldn't activate window: {e})")


_lan_on = False


def lan_access_enabled() -> bool:
    return bool(atlas_audio.load_settings().get("lan_access", False))


def set_lan_access(on: bool):
    atlas_audio.save_settings(lan_access=on)
    APP.hub.emit("notice", text="Wi-Fi access " + ("on" if on else "off"))
    # uvicorn is single-process; LAN/localhost switch is handled at the OS level;
    # a note is emitted here but actual binding change requires a server restart
    # (acceptable UX trade-off; previously required restart of the HTTP server too)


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


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def main():
    import uvicorn

    url = f"http://{HOST}:{PORT}/"
    print(f"{core.ASSISTANT_NAME} interface running at {url}  (Ctrl+C to quit)")

    host = "0.0.0.0" if lan_access_enabled() else HOST
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=PORT, log_level="warning"))

    try:
        import webview
        set_mac_app_identity()

        # uvicorn runs in a background thread; webview must own the main thread
        threading.Thread(target=server.run, daemon=True).start()
        while not server.started:   # wait until uvicorn is accepting connections
            time.sleep(0.05)

        webview.create_window(core.ASSISTANT_NAME, url, width=1180, height=780,
                              min_size=(760, 560), background_color="#0e1017")
        fix_mac_first_click()
        webview.start(activate_mac_window)
    except ImportError:
        webbrowser.open(url)
        server.run()  # blocks main thread until Ctrl+C

    print(f"\n{core.ASSISTANT_NAME} offline.")
    os._exit(0)


if __name__ == "__main__":
    main()
