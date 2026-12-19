"""
The assistant's personality profile, saved in ~/.jarvis/profile.json.

Edit it in the app (Settings → Personality) or by hand. It's turned into the system
prompt on every request, so changes apply from the next reply.
"""

import datetime as dt
import json
import os
import platform
from pathlib import Path

DATA_DIR = Path(os.getenv("JARVIS_HOME", Path.home() / ".jarvis"))
PROFILE_FILE = DATA_DIR / "profile.json"

STYLES = {
    "butler": {
        "label": "Witty butler",
        "hint": "Polished, dry British wit, quietly capable",
        "prompt": "You are polished and quietly capable, with a dry, understated British wit. "
                  "Calm under pressure, never sycophantic.",
    },
    "friendly": {
        "label": "Friendly",
        "hint": "Warm and relaxed, like a helpful friend",
        "prompt": "You are warm, relaxed and encouraging, like a knowledgeable friend. "
                  "Casual everyday language, never stiff or formal.",
    },
    "professional": {
        "label": "Professional",
        "hint": "Clear, efficient, businesslike",
        "prompt": "You are clear, efficient and businesslike. Precise wording, no small talk, "
                  "no filler.",
    },
    "minimal": {
        "label": "Calm & minimal",
        "hint": "Says only what's needed",
        "prompt": "You are calm and minimal. Say only what is needed, plainly, with no "
                  "pleasantries.",
    },
    "playful": {
        "label": "Playful",
        "hint": "Upbeat, cheeky, enjoys a joke",
        "prompt": "You are upbeat and playful, with a cheeky sense of humour and a light touch, "
                  "while still getting things done.",
    },
}
HUMOUR = {
    "none": "Do not use jokes or humour.",
    "light": "Use humour sparingly: an occasional light remark at most.",
    "plenty": "Humour is welcome: be witty when the moment allows, but never at the expense "
              "of being useful.",
}
LENGTH = {
    "short": "Keep replies very short: one or two sentences unless the user asks for more.",
    "normal": "Keep replies concise: usually one to three sentences unless asked for detail.",
    "detailed": "Give fuller answers with useful detail and context, while staying focused.",
}

DEFAULTS = {
    "assistant_name": os.getenv("JARVIS_NAME", "Atlas"),
    "user_name": os.getenv("JARVIS_USER", ""),   # blank = don't use a name or title
    "style": "butler",
    "humour": "light",
    "length": "normal",
    "custom": "",                                # free-text instructions
}


def load_profile() -> dict:
    p = dict(DEFAULTS)
    try:
        saved = json.loads(PROFILE_FILE.read_text())
        p.update({k: v for k, v in saved.items() if k in DEFAULTS and isinstance(v, str)})
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    if p["style"] not in STYLES:
        p["style"] = DEFAULTS["style"]
    if p["humour"] not in HUMOUR:
        p["humour"] = DEFAULTS["humour"]
    if p["length"] not in LENGTH:
        p["length"] = DEFAULTS["length"]
    p["assistant_name"] = p["assistant_name"].strip() or "Atlas"
    return p


def save_profile(changes: dict) -> dict:
    p = load_profile()
    for k, v in changes.items():
        if k in DEFAULTS and isinstance(v, str):
            p[k] = v.strip()[:2000]
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PROFILE_FILE.write_text(json.dumps(p, indent=2, ensure_ascii=False))
    return load_profile()


def address(profile: dict | None = None) -> str:
    """How to address the user in fixed phrases ('' = no name)."""
    return (profile or load_profile())["user_name"]


def with_name(phrase: str, profile: dict | None = None) -> str:
    """'Good morning' → 'Good morning, Jon' or just 'Good morning'."""
    name = address(profile)
    return f"{phrase}, {name}" if name else phrase


def build_prompt(profile: dict | None = None) -> str:
    p = profile or load_profile()
    name = p["user_name"]
    if name:
        addressing = (f'Address the user as "{name}" now and then, where it sounds natural; '
                      "don't put it in every reply.")
    else:
        addressing = ('Do not address the user with any name or title: never say "sir", '
                      '"madam", "boss" or similar.')
    lines = [
        f"You are {p['assistant_name']}, a personal AI assistant running entirely on the "
        "user's own computer.",
        STYLES[p["style"]]["prompt"],
        HUMOUR[p["humour"]],
        LENGTH[p["length"]],
        addressing,
        "Replies are often spoken aloud: no markdown, no bullet points, no emojis.",
        "Use your tools when they help (time, opening apps/websites, notes, files, "
        "remembering facts, system info, past conversations). Never invent tool results. "
        "If a tool fails, say so briefly.",
        f"Today is {dt.date.today():%A %d %B %Y}. Platform: {platform.system()}.",
    ]
    if p["custom"]:
        lines.append("The user's own instructions (follow these): " + p["custom"])
    return "\n".join(lines)


def options() -> dict:
    """Choices for the settings panel."""
    return {
        "styles": [{"id": k, "label": v["label"], "hint": v["hint"]} for k, v in STYLES.items()],
        "humour": [{"id": "none", "label": "None"}, {"id": "light", "label": "A little"},
                   {"id": "plenty", "label": "Plenty"}],
        "length": [{"id": "short", "label": "Short"}, {"id": "normal", "label": "Normal"},
                   {"id": "detailed", "label": "Detailed"}],
    }
