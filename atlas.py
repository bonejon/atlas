#!/usr/bin/env python3
"""
ATLAS - a local personal assistant powered by Ollama. (Rename with ATLAS_NAME.)

Talks to Ollama's OpenAI-compatible API (default http://localhost:11434/v1),
so everything runs on your own machine.

Modes:
  python atlas.py --gui      # graphical interface (recommended)
  python atlas.py            # type in the terminal, it replies in text (and speaks if --speak)
  python atlas.py --speak    # text in, voice out
  python atlas.py --voice    # hands-free: say "Atlas, ..." and it answers out loud
"""

import argparse
import datetime as dt
import json
import os
import platform
import re
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

try:
    from openai import OpenAI
except ImportError:
    sys.exit("Missing dependency: run  pip install -r requirements.txt")

# --------------------------------------------------------------------------- #
# Config (override with environment variables)
# --------------------------------------------------------------------------- #
BASE_URL = os.getenv("ATLAS_BASE_URL", "http://localhost:11434/v1")
MODEL = os.getenv("ATLAS_MODEL", "")            # blank = first installed model
sys.path.insert(0, str(Path(__file__).resolve().parent))
import atlas_profile  # noqa: E402  (personality: ~/.atlas/profile.json)
import atlas_wake  # noqa: E402

ASSISTANT_NAME = atlas_profile.load_profile()["assistant_name"]
WAKE_WORD = os.getenv("ATLAS_WAKE_WORD", ASSISTANT_NAME).lower()


def apply_profile():
    """Pick up a changed profile (e.g. a new assistant name) without restarting."""
    global ASSISTANT_NAME, WAKE_WORD
    ASSISTANT_NAME = atlas_profile.load_profile()["assistant_name"]
    WAKE_WORD = (os.getenv("ATLAS_WAKE_WORD") or ASSISTANT_NAME).lower()
# Migrate data directory from the old ~/.jarvis location
def _migrate_data_dir():
    import shutil
    old, new = Path.home() / ".jarvis", Path.home() / ".atlas"
    if old.exists() and not new.exists():
        shutil.move(str(old), str(new))
_migrate_data_dir()

# Voice/microphone settings: see atlas_audio.py
DATA_DIR = Path(os.getenv("ATLAS_HOME", Path.home() / ".atlas"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
MEMORY_FILE = DATA_DIR / "memory.json"
NOTES_FILE = DATA_DIR / "notes.md"
MAX_HISTORY = 30  # messages kept in context
THINK = os.getenv("ATLAS_THINK", "0") == "1"
# Context length (how much text the model can handle at once). Ollama's default is small,
# which cuts off long agent documents. 'auto' picks by the Mac's memory; 0 = leave Ollama's.
CONTEXT = os.getenv("ATLAS_CONTEXT", "auto")
VARIANT_PREFIX = "atlas-"    # 0 = no hidden reasoning (much faster)

# The system prompt is built from the personality profile: see atlas_profile.py


# --------------------------------------------------------------------------- #
# Persistent memory
# --------------------------------------------------------------------------- #
def load_memory() -> dict:
    if MEMORY_FILE.exists():
        try:
            return json.loads(MEMORY_FILE.read_text())
        except json.JSONDecodeError:
            pass
    return {}


def save_memory(mem: dict) -> None:
    MEMORY_FILE.write_text(json.dumps(mem, indent=2))


# --------------------------------------------------------------------------- #
# Tools the model can call
# --------------------------------------------------------------------------- #
def tool_get_datetime() -> str:
    return dt.datetime.now().strftime("%A %d %B %Y, %H:%M")


def tool_open_website(url: str) -> str:
    if not re.match(r"^https?://", url):
        url = "https://" + url
    webbrowser.open(url)
    return f"Opened {url}"


def tool_web_search(query: str) -> str:
    from urllib.parse import quote_plus
    webbrowser.open(f"https://duckduckgo.com/?q={quote_plus(query)}")
    return f"Opened a web search for '{query}' in the browser."


def tool_open_app(name: str) -> str:
    system = platform.system()
    try:
        if system == "Darwin":
            subprocess.Popen(["open", "-a", name])
        elif system == "Windows":
            subprocess.Popen(f'start "" "{name}"', shell=True)
        else:
            subprocess.Popen([name.lower()], start_new_session=True)
        return f"Launching {name}"
    except Exception as e:  # noqa: BLE001
        return f"Couldn't open {name}: {e}"


def tool_remember(key: str, value: str) -> str:
    mem = load_memory()
    mem[key] = value
    save_memory(mem)
    return f"Remembered {key} = {value}"


def tool_forget(key: str) -> str:
    mem = load_memory()
    if mem.pop(key, None) is None:
        return f"I had nothing stored for {key}"
    save_memory(mem)
    return f"Forgot {key}"


def tool_add_note(text: str) -> str:
    with NOTES_FILE.open("a") as f:
        f.write(f"- [{dt.datetime.now():%Y-%m-%d %H:%M}] {text}\n")
    return "Note saved."


def tool_read_notes(limit: int = 10) -> str:
    if not NOTES_FILE.exists():
        return "No notes yet."
    lines = NOTES_FILE.read_text().strip().splitlines()
    return "\n".join(lines[-int(limit):]) or "No notes yet."


def tool_system_info() -> str:
    info = {
        "os": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(),
        "python": platform.python_version(),
    }
    try:
        import psutil
        info["cpu_percent"] = psutil.cpu_percent(interval=0.5)
        vm = psutil.virtual_memory()
        info["ram_used"] = f"{vm.percent}% of {vm.total / 1e9:.1f} GB"
        bat = psutil.sensors_battery()
        if bat:
            info["battery"] = f"{bat.percent:.0f}%{' (charging)' if bat.power_plugged else ''}"
    except Exception:  # noqa: BLE001
        pass
    return json.dumps(info)


def tool_set_timer(seconds: int, label: str = "Timer") -> str:
    def ring():
        msg = atlas_profile.with_name(f"{label} is done") + "."
        print(f"\n⏰ {msg}")
        if NOTIFY:
            NOTIFY(msg)
        if SPEAKER:
            SPEAKER.say(msg)
    threading.Timer(int(seconds), ring).start()
    return f"Timer set for {seconds} seconds."


TOOLS_IMPL = {
    "get_datetime": tool_get_datetime,
    "open_website": tool_open_website,
    "web_search": tool_web_search,
    "open_app": tool_open_app,
    "remember": tool_remember,
    "forget": tool_forget,
    "add_note": tool_add_note,
    "read_notes": tool_read_notes,
    "system_info": tool_system_info,
    "set_timer": tool_set_timer,
}


def _fn(name, desc, props=None, required=None):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": props or {},
                "required": required or [],
            },
        },
    }


TOOLS_SCHEMA = [
    _fn("get_datetime", "Get the current local date and time."),
    _fn("open_website", "Open a website in the default browser.",
        {"url": {"type": "string"}}, ["url"]),
    _fn("web_search", "Search the web in the user's browser.",
        {"query": {"type": "string"}}, ["query"]),
    _fn("open_app", "Launch an application on this computer by name, e.g. 'Spotify'.",
        {"name": {"type": "string"}}, ["name"]),
    _fn("remember", "Store a long-term fact about the user.",
        {"key": {"type": "string"}, "value": {"type": "string"}}, ["key", "value"]),
    _fn("forget", "Delete a stored fact.", {"key": {"type": "string"}}, ["key"]),
    _fn("add_note", "Save a note or to-do item.", {"text": {"type": "string"}}, ["text"]),
    _fn("read_notes", "Read the most recent notes.",
        {"limit": {"type": "integer", "default": 10}}),
    _fn("system_info", "Get OS, CPU, RAM and battery status."),
    _fn("set_timer", "Set a countdown timer that announces when done.",
        {"seconds": {"type": "integer"}, "label": {"type": "string"}}, ["seconds"]),
]

# File access, limited to folders you share (see atlas_files.py)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import atlas_files  # noqa: E402
import atlas_history  # noqa: E402
import atlas_agents  # noqa: E402
import atlas_exec  # noqa: E402  (agents' "Run tests" skill)
import atlas_models  # noqa: E402  (Ollama, Gemini, OpenAI, Claude)
import atlas_audio  # noqa: E402

TOOLS_IMPL.update(atlas_files.TOOLS_IMPL)
TOOLS_IMPL.update(atlas_exec.TOOLS_IMPL)  # only agents with the skill are offered it
TOOLS_SCHEMA += atlas_files.TOOLS_SCHEMA
TOOLS_SCHEMA.append(atlas_history.TOOL_SCHEMA)  # implemented per-session in Atlas.__init__
TOOLS_SCHEMA += atlas_agents.assistant_tools_schema()  # ditto (background agents)


# --------------------------------------------------------------------------- #
# Voice in/out lives in atlas_audio.py
# --------------------------------------------------------------------------- #
from atlas_audio import Speaker, Listener, AudioOut  # noqa: E402,F401

SPEAKER: "Speaker | None" = None
NOTIFY = None  # optional callback(text) for announcements, used by the GUI


# --------------------------------------------------------------------------- #
# The brain
# --------------------------------------------------------------------------- #
class Atlas:
    def __init__(self):
        # Ollama's address: environment, else Settings → Models, else this Mac
        base = os.getenv("ATLAS_BASE_URL") or atlas_audio.load_settings().get("ollama_url") or BASE_URL
        base = atlas_models.normalise_ollama_url(base)
        self.client = OpenAI(base_url=base, api_key="ollama")
        self.is_ollama = True
        # which model answers: local Ollama, Gemini, OpenAI or Claude (Settings → Models)
        self.models = atlas_models.Models(base, self._with_context, VARIANT_PREFIX)
        # loads local models when they're needed and unloads idle ones (Settings → Models)
        self.ollama = atlas_models.OllamaManager(self.models, on_event=lambda *a, **k: None)
        self.models.manager = self.ollama
        self.chat_ref = self._initial_chat_ref()
        self.history: list = []
        self.store = atlas_history.HistoryStore()  # saved conversations (~/.atlas/history)
        TOOLS_IMPL["search_history"] = lambda **kw: self.store.search_tool(**kw)
        self.busy = threading.Event()        # set while answering the user
        self.pending_notes: list[str] = []   # agent results to mention in the conversation
        self.agent_listener = None           # the GUI sets this to show task progress
        self.tools_ok = True
        self.no_think = not THINK
        self._warm_up()
        # background agents share the tools and the shared-folder rules; each can use its
        # own model. While you're being answered, local agents wait (they'd share the Mac).
        self.agents = atlas_agents.AgentManager(
            self.models, self.agent_ref, TOOLS_IMPL, TOOLS_SCHEMA + atlas_exec.TOOLS_SCHEMA,
            atlas_files.describe_access,
            busy=lambda: self.busy.is_set() and atlas_models.split(self.chat_ref)[0] == "ollama",
            on_event=self._agent_event)
        TOOLS_IMPL.update(atlas_agents.assistant_tools_impl(self.agents, self._agents_requested))

    def _agents_requested(self) -> bool:
        """Did the user's latest message ask for background work? (Or say yes to an offer.)"""
        user, prev = "", ""
        for m in reversed(self.history):
            if not user:
                if m.get("role") == "user":
                    user = m.get("content") or ""
            elif m.get("role") == "assistant" and m.get("content") and \
                    not m["content"].startswith("[Background task"):
                prev = m["content"]
                break
        return atlas_agents.asked_for_agents(user, prev)

    @staticmethod
    def should_announce(kind: str, t: dict) -> bool:
        """Speak up when a task finishes or fails; for a team run, only at the end."""
        if kind == "failed":
            return True
        chain = t.get("chain")
        return kind == "finished" and (not chain or chain["pos"] == chain["len"])

    @staticmethod
    def announcement(t: dict) -> str:
        """One or two spoken sentences about a finished task."""
        chain = t.get("chain")
        if chain and t["status"] == "done" and chain["pos"] < chain["len"]:
            return f"{t['agent_name']} done ({chain['pos']}/{chain['len']}), handing over."
        if t["status"] == "done":
            result = re.sub(r"[#*_`>]", "", t.get("result") or "").strip()
            first = re.split(r"(?<=[.!?])\s+", result)[0] if result else ""
            if len(first) > 220:
                first = first[:217].rsplit(" ", 1)[0] + "…"
            if chain:
                return f"The team has finished “{chain['brief'][:60]}”. {first}".strip()
            return f"{t['agent_name']} has finished. {first}".strip()
        return f"{t['agent_name']} couldn't finish the task: {t.get('error') or t['status']}."

    def _agent_event(self, kind: str, t: dict, **extra):
        if kind in ("finished", "failed"):
            full = (f"[Background task #{t['id'][-4:]} by {t['agent_name']} {t['status']}] "
                    f"Request: {t['request'][:200]}\nResult: {(t.get('result') or t.get('error') or '')[:1500]}")
            self.pending_notes.append(full)
        if self.agent_listener:
            self.agent_listener(kind, t, **extra)
        elif kind in ("finished", "failed"):  # terminal mode: print and say it
            msg = self.announcement(t)
            if not self.should_announce(kind, t):
                print(f"\n🤖 {msg}")
                return
            print(f"\n🤖 {msg}")
            if SPEAKER:
                SPEAKER.say(msg)

    # -- which model ---------------------------------------------------------------
    @property
    def model(self) -> str:
        return atlas_models.label(self.chat_ref)

    def _initial_chat_ref(self) -> str:
        saved = atlas_audio.load_settings().get("chat_model", "")
        if saved:
            p, _ = atlas_models.split(saved)
            if p == "ollama" or atlas_models.get_key(p):
                return saved
        if MODEL:
            return "ollama/" + MODEL
        try:
            return "ollama/" + self._pick_model(exit_on_error=False)
        except RuntimeError as e:
            for p in atlas_models.CLOUD:  # no Ollama, but a cloud model is set up: use it
                if atlas_models.get_key(p):
                    names, _ = self.models.available(p)
                    if names:
                        print(f"({e} Using {p}/{names[0]} instead.)")
                        return f"{p}/{names[0]}"
            sys.exit(str(e))

    def agent_ref(self, agent: dict | None = None) -> str:
        """The model a background agent uses: its own choice, else the agents' default,
        else the chat model."""
        own = (agent or {}).get("model", "")
        return own or atlas_audio.load_settings().get("agent_model", "") or self.chat_ref

    def set_models(self, chat: str | None = None, agent: str | None = None):
        """Switch models (from Settings → Models). Takes effect from the next message."""
        if chat:
            p, m = atlas_models.split(chat)
            if not atlas_models.configured(p):
                raise ValueError(f"Add a {atlas_models.PROVIDERS[p]['name']} API key first.")
            self.chat_ref = f"{p}/{m}"
            self.tools_ok, self.no_think = True, not THINK
            atlas_audio.save_settings(chat_model=self.chat_ref)
            threading.Thread(target=self._warm_up, daemon=True).start()  # (cloud: just unpins)
        if agent is not None:
            atlas_audio.save_settings(agent_model=agent)

    def set_ollama_url(self, url: str) -> tuple[list, str]:
        """Point Atlas at another Ollama (e.g. a bigger PC on the network). Checks it first."""
        old = self.models.ollama_base
        self.models.set_ollama_base(url)
        names, err = self.models.available("ollama", refresh=True)
        if err:
            self.models.set_ollama_base(old)
            return [], err
        self.client = OpenAI(base_url=self.models.ollama_base, api_key="ollama")
        atlas_audio.save_settings(ollama_url=self.models.ollama_base)
        return names, ""

    def _pick_model(self, exit_on_error: bool = True) -> str:
        try:
            models = [m.id for m in self.client.models.list().data]
        except Exception as e:  # noqa: BLE001
            msg = (f"\nCan't reach Ollama at {self.client.base_url} ({e}).\n"
                   "Make sure Ollama is running (open the Ollama app, or run  ollama serve).\n")
            if exit_on_error:
                sys.exit(msg)
            raise RuntimeError(msg.strip()) from e
        chat = [m for m in models if "embed" not in m.lower()]
        if not chat:
            msg = "Ollama is running but no models are installed. Try:  ollama pull qwen3:8b"
            if exit_on_error:
                sys.exit(msg)
            raise RuntimeError(msg)
        originals = [m for m in chat if not m.startswith(VARIANT_PREFIX)]  # not our own copies
        return (originals or chat)[0]

    # -- context length ------------------------------------------------------------
    @staticmethod
    def _context_size() -> int:
        if CONTEXT != "auto":
            try:
                return max(0, int(CONTEXT))
            except ValueError:
                return 0
        try:
            import psutil
            gb = psutil.virtual_memory().total / 2**30
        except Exception:  # noqa: BLE001
            return 16384
        return 32768 if gb >= 31 else 16384 if gb >= 15 else 8192

    def _with_context(self, model: str) -> str:
        """Use a copy of the model with a bigger context length. Ollama shares the model's
        files, so the copy takes no extra disk space; it's just different settings.
        (Ollama's own default is small and cuts off long documents.)"""
        size = self._context_size()
        if not size or model.startswith(VARIANT_PREFIX):
            return model
        import urllib.request
        root = self.models.ollama_base.rsplit("/v1", 1)[0]
        variant = f"{VARIANT_PREFIX}{re.sub(r'[^a-zA-Z0-9._-]', '-', model)}:ctx{size // 1024}k"

        def api(path, body):
            req = urllib.request.Request(f"{root}{path}", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read() or b"{}")
        try:
            try:
                shown = api("/api/show", {"model": variant})
                if f"num_ctx {size}" in re.sub(r"\s+", " ", shown.get("parameters", "")):
                    print(f"Context length: {size:,} tokens ({variant})")
                    return variant
            except Exception:  # noqa: BLE001  (doesn't exist yet)
                pass
            api("/api/create", {"model": variant, "from": model,
                                "parameters": {"num_ctx": size}, "stream": False})
            shown = api("/api/show", {"model": variant})
            if f"num_ctx {size}" not in re.sub(r"\s+", " ", shown.get("parameters", "")):
                raise RuntimeError("Ollama didn't apply the setting")
            print(f"Context length: {size:,} tokens (created {variant} from {model})")
            return variant
        except Exception as e:  # noqa: BLE001
            print(f"(Couldn't raise the context length automatically: {e}. Alternative: start "
                  f"Ollama with  OLLAMA_CONTEXT_LENGTH={size} ollama serve)")
            return model

    # -- keep the model in memory so replies don't wait for it to load ---------
    def _warm_up(self):
        """Load the chat model now so the first reply is quick. The model manager keeps it
        loaded (if 'keep the chat model loaded' is on) and reloads it when there's room."""
        if atlas_models.split(self.chat_ref)[0] != "ollama":
            self.ollama.pinned = ""
            print(f"Model: {self.model} (cloud)")
            return
        wire = self.models.wire_name(self.chat_ref)
        self.ollama.pinned = wire
        print(f"Loading {self.model} into memory…")
        t = time.time()
        try:
            self.ollama.before(wire)
            try:
                self.ollama.load(wire, "chat model")
            finally:
                self.ollama.after(wire)
            print(f"  ready in {time.time() - t:.1f}s")
        except Exception as e:  # noqa: BLE001
            print(f"  (warm-up skipped: {e})")

    def _messages(self):
        mem = load_memory()
        sys_prompt = atlas_profile.build_prompt()
        if mem:
            sys_prompt += "\nThings you know about the user: " + json.dumps(mem)
        sys_prompt += "\n" + atlas_files.describe_access()
        agents = ", ".join(f"{a['name']} ({a['role']})" for a in atlas_agents.list_agents())
        if agents:
            sys_prompt += (
                "\nAgent rules:"
                "\n- save_agent / delete_agent / save_workflow / delete_workflow: use immediately "
                "whenever the user asks you to create, update or delete an agent or workflow — "
                "no confirmation needed, do it in this turn."
                "\n- start_agent_task / start_team_task: only use when the user explicitly asks "
                "for an agent, the team or background work. Otherwise do the job yourself; if it's "
                "genuinely too big, offer one agent in one sentence and wait for a yes."
                f"\nAvailable agents: {agents}."
            )
        running = self.agents.describe_for_assistant() if hasattr(self, "agents") else ""
        if running:
            sys_prompt += "\n" + running
        recent = self.history[-MAX_HISTORY:]
        # never start mid tool-exchange: begin at the first user message in the window
        while recent and recent[0].get("role") != "user":
            recent = recent[1:]
        return [{"role": "system", "content": sys_prompt}] + recent

    # -- conversation history ----------------------------------------------------
    def _add(self, msg: dict, **extra):
        self.history.append(msg)
        try:
            self.store.append(msg, **extra)
        except OSError as e:
            print(f"(couldn't save history: {e})")

    def new_conversation(self):
        self.history.clear()
        self.store.new_conversation()

    def resume(self, conv_id: str) -> list[dict]:
        """Continue an earlier conversation. Returns its saved records."""
        records = self.store.resume(conv_id)
        self.history = self.store.to_api(records)
        return records

    @staticmethod
    def _consume(stream, on_sentence):
        """Read a streamed reply. Speak complete sentences as soon as they arrive."""
        content, buf, calls = "", "", {}
        for chunk in stream:
            if not chunk.choices:
                continue
            d = chunk.choices[0].delta
            for tc in (d.tool_calls or []):
                key = tc.index if tc.index is not None else len(calls)
                c = calls.setdefault(key, {"id": "", "name": "", "arguments": ""})
                if tc.id:
                    c["id"] = tc.id
                if tc.function and tc.function.name:
                    c["name"] = tc.function.name
                if tc.function and tc.function.arguments:
                    c["arguments"] += tc.function.arguments
                extra = atlas_models.extra_of(tc)   # Gemini's thought signature
                if extra:
                    c["extra"] = extra
            if d.content:
                content += d.content
                buf += d.content
                buf = re.sub(r"<think>.*?</think>", "", buf, flags=re.S)
                if "<think>" in buf or not on_sentence:
                    continue
                parts = re.split(r"(?<=[.!?])\s+", buf)
                for sentence in parts[:-1]:
                    if sentence.strip():
                        on_sentence(sentence.strip())
                buf = parts[-1]
        buf = re.sub(r"<think>.*?(</think>|$)", "", buf, flags=re.S).strip()
        if buf and on_sentence:
            on_sentence(buf)
        content = re.sub(r"<think>.*?(</think>|$)", "", content, flags=re.S).strip()
        return content, [calls[k] for k in sorted(calls)]

    def ask(self, text: str, on_sentence=None, on_tool=None, source: str = "typed") -> str:
        """Returns the reply. If on_sentence is given, it's called with each sentence
        as soon as it's generated (so speech can start before the reply is finished)."""
        self.busy.set()  # background agents pause while we answer
        try:
            return self._ask(text, on_sentence, on_tool, source)
        finally:
            self.busy.clear()

    def _ask(self, text, on_sentence, on_tool, source) -> str:
        while self.pending_notes:  # let the assistant know what agents have finished
            self._add({"role": "assistant", "content": self.pending_notes.pop(0)})
        self._add({"role": "user", "content": text}, source=source)
        for _ in range(6):  # a few rounds of tool use, plus fallbacks
            local = atlas_models.split(self.chat_ref)[0] == "ollama"
            try:
                reply, calls = self._consume(self.models.chat(
                    self.chat_ref, think=not self.no_think, stream=True,
                    tools=TOOLS_SCHEMA if self.tools_ok else None,
                    max_tokens=400, temperature=0.6, messages=self._messages()), on_sentence)
            except Exception as e:  # noqa: BLE001
                err = str(e).lower()
                if local and self.tools_ok and "tool" in err:
                    self.tools_ok = False  # model doesn't support tools; carry on without
                    continue
                if not local:
                    return f"{self.model} returned an error: {atlas_models._short_error(e)}"
                return f"I'm having trouble reaching my brain: {e}"

            if not calls:
                self._add({"role": "assistant", "content": reply})
                return reply

            for i, c in enumerate(calls):
                c["id"] = c["id"] or f"call_{i}"
            self._add({
                "role": "assistant", "content": reply,
                "tool_calls": [{"id": c["id"], "type": "function",
                                "function": {"name": c["name"], "arguments": c["arguments"]},
                                **({"extra_content": c["extra"]} if c.get("extra") else {})}
                               for c in calls],
            })
            for c in calls:
                fn = TOOLS_IMPL.get(c["name"])
                try:
                    args = json.loads(c["arguments"] or "{}")
                    result = fn(**args) if fn else f"Unknown tool {c['name']}"
                except Exception as e:  # noqa: BLE001
                    result = f"Tool error: {e}"
                print(f"  ⚙  {c['name']}({c['arguments']}) → {result}")
                if on_tool:
                    on_tool(c["name"], c["arguments"], str(result))
                self._add({"role": "tool", "tool_call_id": c["id"],
                           "content": str(result)}, name=c["name"])
        return "I got a bit tangled up there. Could you rephrase?"


# --------------------------------------------------------------------------- #
# Main loops
# --------------------------------------------------------------------------- #
def greeting_text() -> str:
    h = dt.datetime.now().hour
    part = "morning" if h < 12 else "afternoon" if h < 18 else "evening"
    return f"{atlas_profile.with_name('Good ' + part)}. {ASSISTANT_NAME} online."


def respond(atlas: Atlas, text: str, stt_secs: float | None = None):
    t0 = time.time()
    first = []

    def on_sentence(sentence):
        if not first:
            first.append(time.time() - t0)
            print(f"{ASSISTANT_NAME.upper()}:", end=" ", flush=True)
        print(sentence, end=" ", flush=True)
        if SPEAKER:
            SPEAKER.say(sentence)

    reply = atlas.ask(text, on_sentence, source="voice" if stt_secs is not None else "typed")
    if not first:  # nothing was streamed (e.g. an error message)
        first.append(time.time() - t0)
        print(f"{ASSISTANT_NAME.upper()}: {reply}", end="")
        if SPEAKER:
            SPEAKER.say(reply)
    timing = f"first words {first[0]:.1f}s · full reply {time.time() - t0:.1f}s"
    if stt_secs is not None:
        timing = f"heard you in {stt_secs:.1f}s · " + timing
    print(f"\n  ⏱ {timing}\n")


def text_loop(atlas: Atlas):
    print(f"Type to talk to {ASSISTANT_NAME}. 'exit' to quit.\n")
    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text.lower() in {"exit", "quit", "bye"}:
            break
        if text:
            respond(atlas, text)


def voice_loop(atlas: Atlas):
    if SPEAKER:
        SPEAKER.wait()  # don't calibrate or listen while the greeting is playing
    listener = Listener()
    print(f'Listening… say "{WAKE_WORD.title()}, <your request>". Ctrl+C to quit.\n')
    awake_until = 0.0
    voiceid = None
    try:
        import atlas_voiceid
        if atlas_voiceid.available():
            voiceid = atlas_voiceid.VoiceID.shared()
    except Exception:  # noqa: BLE001
        pass
    while True:
        if SPEAKER:
            SPEAKER.wait()  # never record while Atlas is talking
        audio = listener.record_utterance()
        if voiceid and voiceid.enabled:  # only your voice (set it up in Settings → Recognise my voice)
            v = voiceid.check(audio)
            if not v["ok"]:
                print(f"  (ignored a voice that isn't yours: match {v['score']:.2f})")
                continue
        t = time.time()
        text = listener.transcribe(audio, hotwords=ASSISTANT_NAME)
        stt_secs = time.time() - t
        if not text:
            continue
        if SPEAKER and SPEAKER.is_echo(text):
            continue  # it heard itself (e.g. a timer announcement); ignore
        addressed, stripped = atlas_wake.match_wake(text, WAKE_WORD)
        if addressed:
            request = stripped
        elif time.time() < awake_until:
            request = text  # follow-up without the wake word
        else:
            continue
        print(f"You: {text}")
        if not request:
            if SPEAKER:
                SPEAKER.say(atlas_profile.with_name("Yes") + "?")
                SPEAKER.wait()
            awake_until = time.time() + 8
            continue
        respond(atlas, request, stt_secs)
        if SPEAKER:
            SPEAKER.wait()
        awake_until = time.time() + 8  # follow-ups for 8s after Atlas finishes


def main():
    global SPEAKER
    p = argparse.ArgumentParser(description=f"{ASSISTANT_NAME} local assistant")
    p.add_argument("--voice", action="store_true", help="hands-free voice mode")
    p.add_argument("--speak", action="store_true", help="speak replies aloud")
    p.add_argument("--gui", action="store_true", help="open the graphical interface")
    args = p.parse_args()
    if args.gui:
        import gui
        gui.main()
        return

    if args.voice or args.speak:
        try:
            SPEAKER = Speaker()
        except Exception as e:  # noqa: BLE001
            print(f"(Voice output unavailable: {e})")

    atlas = Atlas()
    print(f"{ASSISTANT_NAME} online · model: {atlas.model}\n")
    greeting = greeting_text()
    print(greeting + "\n")
    if SPEAKER:
        SPEAKER.say(greeting)

    try:
        voice_loop(atlas) if args.voice else text_loop(atlas)
    except KeyboardInterrupt:
        pass
    print(f"\n{ASSISTANT_NAME} offline.")
    os._exit(0)


if __name__ == "__main__":
    main()
