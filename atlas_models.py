"""Atlas – choose the model: local Ollama, Google Gemini, OpenAI or Anthropic Claude.

All four are reached through the OpenAI-style chat API, so the rest of Atlas
doesn't care which one is answering. This module smooths over the differences:

* Gemini 3 signs each tool call ("thought signature") and refuses the next turn if
  the signature isn't sent back, so we carry it through the conversation (and use
  Google's documented placeholder for tool calls made by another model).
* OpenAI's newest models only allow tool use in this API with reasoning set to
  "none"; they also reject custom temperatures.
* Claude rejects temperatures below 1 on current models, and ignores
  reasoning_effort (it thinks adaptively).
* Ollama gets its usual "thinking off" switch and a bigger context window.

A model is written "provider/model", e.g. "gemini/gemini-3.8-flash" or
"ollama/qwen3:8b". A bare name means an Ollama model.

API keys: environment variables (GEMINI_API_KEY, OPENAI_API_KEY, ANTHROPIC_API_KEY)
or entered in the window, which stores them in the macOS Keychain (elsewhere: a
file only you can read, ~/.jarvis/api_keys.json).
"""
from __future__ import annotations

import copy
import json
import os
import stat
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from openai import OpenAI

try:
    import anthropic as _ant_sdk
except ImportError:
    _ant_sdk = None

DATA_DIR = Path(os.getenv("JARVIS_HOME", Path.home() / ".jarvis"))
KEYS_FILE = DATA_DIR / "api_keys.json"
KEYCHAIN_SERVICE = "Atlas assistant API key"
SKIP_SIGNATURE = "skip_thought_signature_validator"   # Google's documented placeholder

PROVIDERS = {
    "ollama": {"name": "Ollama (on this Mac)", "local": True, "keys_url": "https://ollama.com/library"},
    "gemini": {"name": "Google Gemini", "env": "GEMINI_API_KEY",
               "base": "https://generativelanguage.googleapis.com/v1beta/openai/",
               "keys_url": "https://aistudio.google.com/apikey"},
    "openai": {"name": "OpenAI", "env": "OPENAI_API_KEY",
               "base": "https://api.openai.com/v1/",
               "keys_url": "https://platform.openai.com/api-keys"},
    "anthropic": {"name": "Anthropic Claude", "env": "ANTHROPIC_API_KEY",
                  "base": "https://api.anthropic.com/v1/",
                  "keys_url": "https://platform.claude.com/settings/keys"},
}
CLOUD = [p for p in PROVIDERS if not PROVIDERS[p].get("local")]

# models we don't offer for chat (speech, images, embeddings, video…)
_SKIP = ("embed", "tts", "image", "imagen", "veo", "lyria", "live", "transcribe", "audio",
         "realtime", "robotics", "computer-use", "omni", "native", "aqa", "search", "moderation",
         "dall-e", "whisper", "sora", "babbage", "davinci", "instruct", "deep-research")


def split(ref: str) -> tuple[str, str]:
    """'gemini/gemini-3.8-flash' → ('gemini', 'gemini-3.8-flash'); bare names are Ollama."""
    ref = (ref or "").strip()
    head, _, rest = ref.partition("/")
    if rest and head in PROVIDERS:
        return head, rest
    return "ollama", ref


def label(ref: str) -> str:
    p, m = split(ref)
    return m if p == "ollama" else f"{m} ({PROVIDERS[p]['name'].split()[-1]})"


# --------------------------------------------------------------------------- #
# API keys
# --------------------------------------------------------------------------- #
def _mac() -> bool:
    return sys.platform == "darwin"


def get_key(provider: str) -> str:
    info = PROVIDERS.get(provider, {})
    if os.getenv(info.get("env", "") or "_none_"):
        return os.environ[info["env"]].strip()
    if _mac():
        try:
            r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE,
                                "-a", provider, "-w"], capture_output=True, text=True, timeout=10)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        return json.loads(KEYS_FILE.read_text()).get(provider, "")
    except (OSError, ValueError):
        return ""


def configured(provider: str) -> bool:
    """True if the provider is ready to use (API key present, or ant auth active)."""
    if provider == "ollama":
        return True
    if get_key(provider):
        return True
    return provider == "anthropic" and _ant_auth_ok()


def key_source(provider: str) -> str:
    info = PROVIDERS.get(provider, {})
    if os.getenv(info.get("env", "") or "_none_"):
        return "environment"
    if get_key(provider):
        return "saved"
    if provider == "anthropic" and _ant_auth_ok():
        return "ant"
    return ""


def save_key(provider: str, key: str):
    key = key.strip()
    if provider not in CLOUD or not key:
        raise ValueError("unknown provider or empty key")
    if _mac():
        r = subprocess.run(["security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE,
                            "-a", provider, "-w", key], capture_output=True, text=True, timeout=10)
        if r.returncode == 0:
            return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        keys = json.loads(KEYS_FILE.read_text())
    except (OSError, ValueError):
        keys = {}
    keys[provider] = key
    KEYS_FILE.write_text(json.dumps(keys))
    os.chmod(KEYS_FILE, stat.S_IRUSR | stat.S_IWUSR)


def delete_key(provider: str):
    if _mac():
        subprocess.run(["security", "delete-generic-password", "-s", KEYCHAIN_SERVICE,
                        "-a", provider], capture_output=True, timeout=10)
    try:
        keys = json.loads(KEYS_FILE.read_text())
        if keys.pop(provider, None) is not None:
            KEYS_FILE.write_text(json.dumps(keys))
    except (OSError, ValueError):
        pass


# --------------------------------------------------------------------------- #
# Which models appear in the pickers (Settings → Models)
# --------------------------------------------------------------------------- #
def _settings():
    import atlas_audio
    return atlas_audio.load_settings()


def _save(**kw):
    import atlas_audio
    atlas_audio.save_settings(**kw)


def hidden() -> set:
    return set(_settings().get("models_hidden", []))


def custom() -> list:
    return list(_settings().get("models_custom", []))


def set_shown(refs: list, shown: bool):
    h = hidden()
    h = h - set(refs) if shown else h | set(refs)
    _save(models_hidden=sorted(h))


def add_custom(ref: str) -> str:
    p, m = split(ref)
    m = m.strip()
    if not m or len(m) > 120 or any(ch.isspace() for ch in m):
        raise ValueError("Type the model's ID exactly, e.g. gemini-3.8-flash")
    ref = f"{p}/{m}"
    c = custom()
    if ref not in c:
        _save(models_custom=c + [ref])
    set_shown([ref], True)
    return ref


def remove_custom(ref: str):
    _save(models_custom=[c for c in custom() if c != ref])


def normalise_ollama_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if not url:
        return "http://localhost:11434/v1"
    if "://" not in url:
        url = "http://" + url
    return url if url.endswith("/v1") else url + "/v1"


def key_hint(key: str) -> str:
    return f"••••{key[-4:]}" if len(key) > 8 else "set"


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #
class Models:
    """Clients, model lists and provider quirks, in one place."""

    def __init__(self, ollama_base: str, ollama_variant=None, variant_prefix: str = "atlas-"):
        self.ollama_base = ollama_base
        self.ollama_variant = ollama_variant or (lambda m: m)   # bigger-context copy
        self.variant_prefix = variant_prefix
        self._clients: dict = {}
        self._variants: dict = {}
        self._lists: dict = {}          # provider → (time, [names], error)
        self.lock = threading.Lock()
        self.manager: "OllamaManager | None" = None   # loads/unloads local models

    # -- clients ----------------------------------------------------------------
    def client(self, provider: str) -> OpenAI:
        if provider == "ollama":
            key = ("ollama", "")
            base, api_key = self.ollama_base, "ollama"
        else:
            api_key = get_key(provider)
            if not api_key:
                raise RuntimeError(f"No {PROVIDERS[provider]['name']} API key. Add one in "
                                   "Settings → Models.")
            key, base = (provider, api_key), PROVIDERS[provider]["base"]
        with self.lock:
            if key not in self._clients:
                self._clients = {k: v for k, v in self._clients.items() if k[0] != provider}
                self._clients[key] = OpenAI(base_url=base, api_key=api_key, max_retries=2,
                                            timeout=600)
            return self._clients[key]

    def forget_client(self, provider: str):
        with self.lock:
            self._clients = {k: v for k, v in self._clients.items() if k[0] != provider}
            self._lists.pop(provider, None)

    def wire_name(self, ref: str) -> str:
        """The model name to send: for Ollama, the bigger-context copy."""
        p, m = split(ref)
        if p != "ollama":
            return m
        if m not in self._variants:
            self._variants[m] = self.ollama_variant(m)
        return self._variants[m]

    # -- lists --------------------------------------------------------------------
    def available(self, provider: str, refresh: bool = False) -> tuple[list[str], str]:
        """(model names, error). Cached for ten minutes."""
        hit = self._lists.get(provider)
        if hit and not refresh and time.time() - hit[0] < 600:
            return hit[1], hit[2]
        names, err = [], ""
        try:
            if provider == "anthropic":
                api_key = get_key("anthropic")
                if api_key:   # API key → native models list endpoint
                    req = urllib.request.Request(
                        PROVIDERS["anthropic"]["base"] + "models?limit=100",
                        headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"})
                    with urllib.request.urlopen(req, timeout=20) as r:
                        names = [m["id"] for m in json.loads(r.read())["data"]]
                elif _ant_auth_ok() and _ant_sdk is not None:  # ant auth login
                    names = [m.id for m in _ant_sdk.Anthropic().models.list()]
                else:
                    raise RuntimeError("no API key")
            else:
                if provider != "ollama" and not get_key(provider):
                    raise RuntimeError("no API key")
                names = [m.id.removeprefix("models/") for m in self.client(provider).models.list().data]
            names = [n for n in names if self._chat_capable(provider, n)]
            names.sort(key=lambda n: self._rank(provider, n))
        except Exception as e:  # noqa: BLE001
            err = _short_error(e)
        self._lists[provider] = (time.time(), names, err)
        return names, err

    def _chat_capable(self, provider: str, name: str) -> bool:
        low = name.lower()
        if provider == "ollama":
            return "embed" not in low and not name.startswith(self.variant_prefix)
        if any(s in low for s in _SKIP):
            return False
        if provider == "gemini":
            return low.startswith("gemini")
        if provider == "openai":
            return low.startswith(("gpt-", "o1", "o3", "o4", "o5", "chatgpt"))
        return True

    @staticmethod
    def _rank(provider: str, name: str):
        """Newest/most useful first: by version number, then a sensible order of tiers."""
        import re
        nums = [int(x) for x in re.findall(r"\d+", name)[:3]]
        dated = bool(re.search(r"\d{4}-?\d{2}-?\d{2}|\d{8}|preview|exp", name))
        if provider == "ollama":
            return (0,)
        return (dated, [-n for n in nums], name)

    def catalogue(self, refresh: bool = False) -> dict:
        """Everything the settings and the pickers need. 'models' = the ones shown in
        pickers; 'all' = every model found (plus ones you added), with on/off."""
        out = []
        hide, extra = hidden(), custom()
        for p, info in PROVIDERS.items():
            ant = p == "anthropic" and _ant_auth_ok()
            names, err = self.available(p, refresh) if (p == "ollama" or get_key(p) or ant) else ([], "")
            mine = [split(r)[1] for r in extra if split(r)[0] == p]
            every = [{"name": n, "shown": f"{p}/{n}" not in hide, "custom": False} for n in names]
            every += [{"name": n, "shown": f"{p}/{n}" not in hide, "custom": True}
                      for n in mine if n not in names]
            k = get_key(p) if p != "ollama" else ""
            out.append({"id": p, "name": info["name"], "local": bool(info.get("local")),
                        "configured": p == "ollama" or bool(k) or ant,
                        "key_source": key_source(p) if p != "ollama" else "",
                        "key_hint": key_hint(k) if k else ("ant login" if ant else ""),
                        "keys_url": info.get("keys_url", ""),
                        "models": [m["name"] for m in every if m["shown"]] if (p == "ollama" or k or ant) else [],
                        "all": every, "error": err,
                        "address": self.ollama_base.removesuffix("/v1") if p == "ollama" else ""})
        return {"providers": out}

    def set_ollama_base(self, url: str):
        self.ollama_base = normalise_ollama_url(url)
        self.forget_client("ollama")
        self._variants.clear()

    def default_ollama(self) -> str:
        names, _ = self.available("ollama")
        return f"ollama/{names[0]}" if names else ""

    # -- the call -----------------------------------------------------------------------
    def chat(self, ref: str, *, think: bool = False, tools: list | None = None,
             max_tokens: int = 1000, temperature: float | None = None, stream: bool = False,
             messages: list):
        """One chat completion on any provider. Raises with a readable message."""
        p, m = split(ref)
        kw: dict = {"model": self.wire_name(ref), "messages": self.adapt_messages(p, messages),
                    "stream": stream}
        if tools:
            kw["tools"] = tools
        if p == "ollama":
            kw["max_tokens"] = max_tokens
            if temperature is not None:
                kw["temperature"] = temperature
            caps = self.manager.capabilities(kw["model"]) if self.manager else []
            if not think and (not caps or "thinking" in caps):   # (coder models don't think)
                kw["reasoning_effort"] = "none"
        elif p == "gemini":
            # thinking counts towards the limit; Gemini 3 can't switch it off, only down
            kw["max_tokens"] = max(max_tokens, 4096)
            if not think:
                kw["reasoning_effort"] = "none" if "2.5" in m and "pro" not in m else "low"
        elif p == "openai":
            kw["max_completion_tokens"] = max(max_tokens, 4096)
            if tools or not think:
                kw["reasoning_effort"] = "none"   # required for tools in this API on new models
        elif p == "anthropic":
            kw["max_tokens"] = max(max_tokens, 4096)   # room for its adaptive thinking
        try:
            return self._create(p, kw)
        except Exception as e:  # noqa: BLE001
            msg = str(e).lower()
            if ("reasoning" in msg or "think" in msg) and "reasoning_effort" in kw:
                kw.pop("reasoning_effort")           # model can't take that setting: drop it
                if p == "openai" and tools:
                    raise RuntimeError(
                        f"{m} can't use tools through this API with reasoning switched off. "
                        "Pick another OpenAI model (e.g. gpt-6-sol or gpt-6-luna).") from e
                return self._create(p, kw)
            raise

    def _create_ant_native(self, kw: dict):
        """Call Anthropic's native SDK — used when authenticated via `ant auth login`."""
        if _ant_sdk is None:
            raise RuntimeError("Install the 'anthropic' package: pip install anthropic")
        client = _ant_sdk.Anthropic()
        system, messages = _oai_messages_to_ant(kw["messages"])
        tools = _oai_tools_to_ant(kw.get("tools") or []) or None
        kwargs: dict = {"model": kw["model"], "messages": messages,
                        "max_tokens": kw.get("max_tokens", 4096)}
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
        if kw.get("stream"):
            return _ant_stream(client.messages.stream(**kwargs))
        return _ant_response(client.messages.create(**kwargs))

    def _create(self, p: str, kw: dict):
        """Send it; for local models, let the manager make room and track use."""
        if p == "anthropic" and not get_key("anthropic") and _ant_auth_ok():
            return self._create_ant_native(kw)
        mgr = self.manager if p == "ollama" else None
        if not mgr:
            return self.client(p).chat.completions.create(**kw)
        wire = kw["model"]
        mgr.before(wire)
        try:
            res = self.client(p).chat.completions.create(**kw)
        except Exception:
            mgr.after(wire)
            raise
        if kw.get("stream"):
            return mgr.wrap_stream(res, wire)
        mgr.after(wire)
        return res

    @staticmethod
    def adapt_messages(provider: str, messages: list) -> list:
        """Gemini needs the thought signatures back; the others must not see them."""
        out = []
        for msg in messages:
            if msg.get("role") != "assistant" or not msg.get("tool_calls"):
                out.append(msg)
                continue
            msg = copy.deepcopy(msg)
            calls = msg["tool_calls"]
            if provider == "gemini":
                first = calls[0]
                sig = ((first.get("extra_content") or {}).get("google") or {}).get("thought_signature")
                if not sig:   # made by another model (or before we kept them): placeholder
                    first["extra_content"] = {"google": {"thought_signature": SKIP_SIGNATURE}}
            else:
                for c in calls:
                    c.pop("extra_content", None)
            out.append(msg)
        return out


def extra_of(obj) -> dict | None:
    """The provider-specific 'extra_content' on a tool call (Gemini's thought signature)."""
    v = getattr(obj, "extra_content", None)
    if v is None:
        v = (getattr(obj, "model_extra", None) or {}).get("extra_content")
    if v is not None and hasattr(v, "model_dump"):
        v = v.model_dump()
    return v or None


def _ant_auth_ok() -> bool:
    """True when `ant auth login` credentials are present."""
    cred = Path.home() / ".config" / "anthropic" / "credentials" / "default.json"
    try:
        return bool(cred.exists() and json.loads(cred.read_text()))
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- #
# Native Anthropic SDK bridge (used when ant auth login is active)
# --------------------------------------------------------------------------- #
class _NS:
    """Minimal namespace so Anthropic responses look like OpenAI objects to the rest of Jarvis."""
    __slots__ = ("__dict__",)
    def __init__(self, **kw): self.__dict__.update(kw)


def _ant_stream_chunk(content=None, tc_idx=None, tc_id=None, tc_name=None, tc_args=None):
    tc = None
    if tc_idx is not None:
        tc = [_NS(index=tc_idx, id=tc_id or "",
                  function=_NS(name=tc_name or "", arguments=tc_args or ""))]
    return _NS(choices=[_NS(delta=_NS(content=content, tool_calls=tc))])


def _oai_tools_to_ant(tools: list) -> list:
    out = []
    for t in tools:
        f = t.get("function", {})
        out.append({"name": f["name"], "description": f.get("description", ""),
                    "input_schema": f.get("parameters", {"type": "object", "properties": {}})})
    return out


def _oai_messages_to_ant(messages: list) -> tuple[str, list]:
    """Split system out and convert tool calls/results to Anthropic's block format."""
    system, out = "", []
    for msg in messages:
        role = msg.get("role", "")
        if role == "system":
            system = msg.get("content", "")
            continue
        if role == "tool":
            out.append({"role": "user", "content": [{"type": "tool_result",
                        "tool_use_id": msg["tool_call_id"],
                        "content": msg.get("content", "")}]})
            continue
        if role == "assistant" and msg.get("tool_calls"):
            blocks = []
            if msg.get("content"):
                blocks.append({"type": "text", "text": msg["content"]})
            for tc in msg["tool_calls"]:
                f = tc.get("function", {})
                try:
                    args = json.loads(f.get("arguments") or "{}")
                except (json.JSONDecodeError, TypeError):
                    args = {}
                blocks.append({"type": "tool_use", "id": tc["id"],
                               "name": f["name"], "input": args})
            out.append({"role": "assistant", "content": blocks})
            continue
        out.append({"role": role, "content": msg.get("content") or ""})
    return system, out


def _ant_stream(stream):
    """Yield OpenAI-compatible chunks from an Anthropic streaming context manager."""
    block_to_tc: dict[int, int] = {}
    tc_count = 0
    with stream as s:
        for event in s:
            t = getattr(event, "type", "")
            if t == "content_block_start":
                blk = event.content_block
                if getattr(blk, "type", "") == "tool_use":
                    idx = tc_count
                    block_to_tc[event.index] = idx
                    tc_count += 1
                    yield _ant_stream_chunk(tc_idx=idx, tc_id=blk.id, tc_name=blk.name)
            elif t == "content_block_delta":
                d = event.delta
                dt = getattr(d, "type", "")
                if dt == "text_delta":
                    yield _ant_stream_chunk(content=d.text)
                elif dt == "input_json_delta":
                    tc_i = block_to_tc.get(event.index, 0)
                    yield _ant_stream_chunk(tc_idx=tc_i, tc_args=d.partial_json)


def _ant_response(msg) -> "_NS":
    """Wrap a non-streaming Anthropic Message as an OpenAI-style response."""
    content, tool_calls = "", []
    for block in (msg.content or []):
        bt = getattr(block, "type", "")
        if bt == "text":
            content += block.text
        elif bt == "tool_use":
            tool_calls.append(_NS(id=block.id, type="function",
                                  function=_NS(name=block.name,
                                               arguments=json.dumps(block.input))))
    finish = {"end_turn": "stop", "tool_use": "tool_calls",
              "max_tokens": "length", "stop_sequence": "stop"}.get(
                  getattr(msg, "stop_reason", None) or "", "stop")
    return _NS(choices=[_NS(message=_NS(content=content or None,
                                        tool_calls=tool_calls or None),
                             finish_reason=finish)])


def _short_error(e: Exception) -> str:
    s = str(e)
    for marker in ("'message': '", '"message": "'):
        if marker in s:
            s = s.split(marker, 1)[1].split(marker[-1], 1)[0]
            break
    low = s.lower()
    if "401" in low or "invalid" in low and "key" in low or "unauthorized" in low or "api key" in low:
        return "The API key was rejected."
    if "connection" in low or "connect" in low:
        return "Can't connect."
    return s[:200]


# --------------------------------------------------------------------------- #
# Local models: download, and load/unload as needed (Settings → Models → Ollama)
# --------------------------------------------------------------------------- #
class OllamaManager:
    """Keeps the right local models in memory.

    * Before a local model is used, make room: unload idle models (least recently used
      first, the chat model last) if the new one won't fit in the memory budget.
    * Unload models nobody has used for a while (default 10 minutes).
    * Keep the chat model loaded (optional), and reload it when there's room again.
    * Never unload a model that's in the middle of answering.
    """

    def __init__(self, models: "Models", on_event=None):
        self.models = models
        self.on_event = on_event or (lambda kind, **kw: None)
        self.in_use: dict = {}       # wire name → requests running
        self.last_used: dict = {}    # wire name → time
        self.pinned = ""             # wire name of the chat model (if local)
        self.pulls: dict = {}        # model → {status, pct, done, error}
        self.caps: dict = {}         # model → capabilities
        self.lock = threading.Lock()
        self.events: list = []       # recent load/unload notes for the settings screen
        threading.Thread(target=self._loop, daemon=True).start()

    # -- settings --------------------------------------------------------------------
    @staticmethod
    def total_ram() -> int:
        try:
            import psutil
            return int(psutil.virtual_memory().total)
        except Exception:  # noqa: BLE001
            return 16 * 2**30

    def config(self) -> dict:
        s = _settings()
        default_budget = round(self.total_ram() * 0.65 / 2**30, 1)   # leave room for macOS + apps
        return {"auto": bool(s.get("ollama_auto", True)),
                "idle_minutes": int(s.get("ollama_idle_minutes", 10)),
                "keep_chat": bool(s.get("ollama_keep_chat", True)),
                "budget_gb": float(s.get("ollama_budget_gb", default_budget)),
                "default_budget_gb": default_budget,
                "ram_gb": round(self.total_ram() / 2**30, 1)}

    def set_config(self, **kw):
        m = {"auto": "ollama_auto", "idle_minutes": "ollama_idle_minutes",
             "keep_chat": "ollama_keep_chat", "budget_gb": "ollama_budget_gb"}
        _save(**{m[k]: v for k, v in kw.items() if k in m and v is not None})

    # -- Ollama's own API -----------------------------------------------------------
    def _root(self) -> str:
        return self.models.ollama_base.rsplit("/v1", 1)[0]

    def _api(self, path: str, body: dict | None = None, timeout: int = 30):
        req = urllib.request.Request(self._root() + path,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")

    def loaded(self) -> dict:
        """wire name → bytes in memory."""
        try:
            return {m["name"]: int(m.get("size") or 0) for m in self._api("/api/ps").get("models", [])}
        except Exception:  # noqa: BLE001
            return {}

    def installed(self) -> dict:
        """name → size on disk."""
        try:
            return {m["name"]: int(m.get("size") or 0) for m in self._api("/api/tags").get("models", [])}
        except Exception:  # noqa: BLE001
            return {}

    def capabilities(self, wire: str) -> list:
        if wire not in self.caps:
            try:
                self.caps[wire] = list(self._api("/api/show", {"model": wire}).get("capabilities") or [])
            except Exception:  # noqa: BLE001
                return []
        return self.caps[wire]

    def _base_of(self, wire: str) -> str:
        """atlas-qwen3-8b:ctx32k → the model it was made from (for sizes)."""
        for base, variant in self.models._variants.items():
            if variant == wire:
                return base
        return wire

    def estimate(self, wire: str) -> int:
        """Rough memory need: weights plus room for a long conversation."""
        disk = self.installed().get(self._base_of(wire)) or self.installed().get(wire) or 6 * 2**30
        return int(disk * 1.15 + 1.5 * 2**30)

    def unload(self, wire: str, why: str = ""):
        try:
            self._api("/api/generate", {"model": wire, "keep_alive": 0}, timeout=60)
            self._note(f"Unloaded {self._base_of(wire)}" + (f" ({why})" if why else ""))
        except Exception as e:  # noqa: BLE001
            self._note(f"Couldn't unload {self._base_of(wire)}: {e}")

    def load(self, wire: str, why: str = ""):
        self._api("/api/generate", {"model": wire, "keep_alive": self._keep()}, timeout=600)
        self._note(f"Loaded {self._base_of(wire)}" + (f" ({why})" if why else ""))

    def _keep(self) -> str:
        cfg = self.config()
        return f"{max(1, cfg['idle_minutes']) + 5}m" if cfg["auto"] and cfg["idle_minutes"] > 0 else "-1"

    def _note(self, text: str):
        self.events = (self.events + [{"t": time.time(), "text": text}])[-12:]
        print(f"  [models] {text}")
        self.on_event("ollama", text=text)

    # -- around each request ----------------------------------------------------------
    def before(self, wire: str):
        """Called just before a local model is used. Makes room if needed."""
        with self.lock:
            self.in_use[wire] = self.in_use.get(wire, 0) + 1
            self.last_used[wire] = time.time()
        if not self.config()["auto"]:
            return
        try:
            self._make_room(wire)
        except Exception as e:  # noqa: BLE001  (never block a reply over housekeeping)
            print(f"  [models] {e}")

    def after(self, wire: str):
        with self.lock:
            self.in_use[wire] = max(0, self.in_use.get(wire, 1) - 1)
            self.last_used[wire] = time.time()

    def _make_room(self, wire: str):
        loaded = self.loaded()
        if wire in loaded:
            return
        budget = self.config()["budget_gb"] * 2**30
        need = self.estimate(wire)
        used = sum(loaded.values())
        if used + need <= budget:
            return
        # idle models, least recently used first; the chat model goes last
        idle = [m for m in loaded if not self.in_use.get(m)]
        idle.sort(key=lambda m: (m == self.pinned, self.last_used.get(m, 0)))
        for m in idle:
            if used + need <= budget:
                break
            self.unload(m, f"making room for {self._base_of(wire)}")
            used -= loaded[m]

    def wrap_stream(self, stream, wire: str):
        """Mark the model free again when a streamed reply ends."""
        try:
            yield from stream
        finally:
            self.after(wire)

    # -- housekeeping -------------------------------------------------------------------
    def _loop(self):
        while True:
            time.sleep(30)
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                pass

    def tick(self):
        cfg = self.config()
        if not cfg["auto"]:
            return
        loaded = self.loaded()
        now = time.time()
        for m in loaded:
            if self.in_use.get(m):
                continue
            keep = cfg["keep_chat"] and m == self.pinned
            if m not in self.last_used:
                continue        # not one of ours (e.g. `ollama run` in Terminal): leave it
            idle_for = now - self.last_used[m]
            if not keep and cfg["idle_minutes"] > 0 and idle_for > cfg["idle_minutes"] * 60:
                self.unload(m, f"unused for {int(idle_for // 60)} min")
            elif keep or idle_for < cfg["idle_minutes"] * 60:
                try:   # extend Ollama's own timer while we still want it
                    self._api("/api/generate", {"model": m, "keep_alive": self._keep()}, timeout=30)
                except Exception:  # noqa: BLE001
                    pass
        # chat model was moved out to make room: bring it back once it fits again
        if cfg["keep_chat"] and self.pinned and self.pinned not in loaded:
            budget = cfg["budget_gb"] * 2**30
            if sum(loaded.values()) + self.estimate(self.pinned) <= budget and \
                    not any(self.in_use.values()):
                self.load(self.pinned, "chat model")

    def status(self) -> dict:
        loaded = self.loaded()
        inst = self.installed()
        names = {}
        for wire, size in loaded.items():
            names[self._base_of(wire)] = {"bytes": size, "busy": bool(self.in_use.get(wire)),
                                         "chat": wire == self.pinned}
        return {"loaded": names, "installed": {n: s for n, s in inst.items()
                                               if not n.startswith(self.models.variant_prefix)},
                "used": sum(loaded.values()), "config": self.config(), "events": self.events[-6:],
                "pulls": self.pulls}

    # -- downloading ---------------------------------------------------------------------
    def pull(self, name: str):
        name = name.strip()
        if not name or any(ch.isspace() for ch in name) or len(name) > 120:
            raise ValueError("Type the model's name as on ollama.com, e.g. qwen2.5-coder:14b")
        if self.pulls.get(name, {}).get("active"):
            return
        self.pulls[name] = {"active": True, "status": "starting", "pct": 0, "error": ""}
        threading.Thread(target=self._pull, args=(name,), daemon=True).start()

    def _pull(self, name: str):
        p = self.pulls[name]
        last_emit = 0.0
        try:
            req = urllib.request.Request(self._root() + "/api/pull",
                                         data=json.dumps({"model": name, "stream": True}).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=3600) as r:
                for line in r:
                    if not line.strip():
                        continue
                    d = json.loads(line)
                    if d.get("error"):
                        raise RuntimeError(d["error"])
                    p["status"] = d.get("status", "")
                    if d.get("total"):
                        p["pct"] = round(100 * d.get("completed", 0) / d["total"], 1)
                        p["total"] = d["total"]
                    if time.time() - last_emit > 0.5:
                        last_emit = time.time()
                        self.on_event("pull", model=name, **{k: v for k, v in p.items()})
            p.update(active=False, status="done", pct=100)
            self.models.forget_client("ollama")    # refresh the list
            self.caps.pop(name, None)
            if "tools" not in self.capabilities(name):
                p["warning"] = "This model can't use tools, so it can chat but can't run agent tasks."
            self._note(f"Downloaded {name}")
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if "file does not exist" in msg or "not found" in msg.lower():
                msg = f"Ollama doesn't have a model called '{name}'. Check the name on ollama.com/library."
            p.update(active=False, status="failed", error=msg)
        self.on_event("pull", model=name, **{k: v for k, v in p.items()})
