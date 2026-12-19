"""
File access for the assistant, limited to folders you choose.

Folders and their access level live in ~/.jarvis/folders.json:

    {"folders": [
        {"path": "~/Documents/Atlas", "access": "readwrite"},
        {"path": "~/Downloads",       "access": "read"}
    ]}

Rules:
  * Nothing outside these folders can be read or written (symlinks are resolved first).
  * "read" folders: list, search, read, open.  "readwrite" folders: also create,
    write, append, make folders and move/rename.
  * Nothing is ever deleted. Overwriting a file first saves a copy in ~/.jarvis/backups.
"""

import datetime as dt
import fnmatch
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path

DATA_DIR = Path(os.getenv("JARVIS_HOME", Path.home() / ".jarvis"))
CONFIG = DATA_DIR / "folders.json"
BACKUPS = DATA_DIR / "backups"
MAX_READ_CHARS = int(os.getenv("JARVIS_MAX_READ", "8000"))  # keep small models' context happy
TEXT_EXT_SKIP = {".png", ".jpg", ".jpeg", ".gif", ".heic", ".mp3", ".mp4", ".mov", ".wav",
                 ".zip", ".dmg", ".pkg", ".app", ".exe", ".bin", ".onnx", ".gguf", ".so", ".dylib"}


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
def load_folders() -> list[dict]:
    try:
        data = json.loads(CONFIG.read_text())
        out = []
        for f in data.get("folders", []):
            access = "readwrite" if f.get("access") == "readwrite" else "read"
            out.append({"path": str(f["path"]), "access": access})
        return out
    except (FileNotFoundError, json.JSONDecodeError, KeyError, TypeError):
        return []


def save_folders(folders: list[dict]) -> list[dict]:
    clean, seen = [], set()
    for f in folders:
        p = Path(os.path.expanduser(str(f.get("path", "")).strip()))
        if not str(p) or not p.is_absolute() or not p.is_dir():
            continue
        real = str(p.resolve())
        if real in seen or real == "/":
            continue
        seen.add(real)
        clean.append({"path": str(p).replace(str(Path.home()), "~", 1),
                      "access": "readwrite" if f.get("access") == "readwrite" else "read"})
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps({"folders": clean}, indent=2))
    return clean


def _roots() -> list[tuple[Path, str]]:
    return [(Path(os.path.expanduser(f["path"])).resolve(), f["access"]) for f in load_folders()]


def describe_access() -> str:
    """One line for the system prompt."""
    folders = load_folders()
    if not folders:
        return ("You have no file access yet. If asked to work with files, tell the user to add "
                "folders in Settings → Folders (or ~/.jarvis/folders.json).")
    parts = [f"{f['path']} ({'read & write' if f['access'] == 'readwrite' else 'read only'})"
             for f in folders]
    return ("You can work with files in these folders only: " + "; ".join(parts) +
            ". Use list_files/search_files to find things before reading. Never claim to have "
            "changed a file unless the tool said so. You cannot delete files.")


# --------------------------------------------------------------------------- #
# Path checking
# --------------------------------------------------------------------------- #
class AccessDenied(Exception):
    pass


def _resolve(path: str, need_write: bool = False) -> Path:
    """Turn a user/model supplied path into a real path inside an allowed folder."""
    roots = _roots()
    if not roots:
        raise AccessDenied("No folders have been shared yet. Add one in Settings → Folders.")
    raw = os.path.expanduser(str(path or "").strip())
    candidates = []
    if os.path.isabs(raw):
        candidates.append(Path(raw))
    else:  # relative: try each shared folder (also allow naming a shared folder by its name)
        for root, _ in roots:
            if raw and (raw == root.name or raw.startswith(root.name + "/")):
                candidates.append(root.parent / raw)  # "Notes/x.md" where Notes is shared
            candidates.append(root / raw)
    best = None
    for cand in candidates:
        real = cand.resolve()
        for root, access in roots:
            if real == root or root in real.parents:
                if need_write and access != "readwrite":
                    best = best or AccessDenied(f"{root} is shared read-only.")
                    continue
                if cand.exists() or need_write:
                    return real
                best = best or real
    if isinstance(best, AccessDenied):
        raise best
    if best is not None:
        return best
    raise AccessDenied(f"'{path}' is outside the folders you've shared.")


def _rel(p: Path) -> str:
    return str(p).replace(str(Path.home()), "~", 1)


def _backup(p: Path):
    BACKUPS.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = BACKUPS / f"{p.stem}.{stamp}{p.suffix}"
    shutil.copy2(p, dest)
    return dest


def _is_text(p: Path) -> bool:
    if p.suffix.lower() in TEXT_EXT_SKIP:
        return False
    try:
        with p.open("rb") as f:
            return b"\0" not in f.read(2048)
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# Tools
# --------------------------------------------------------------------------- #
def tool_list_shared_folders() -> str:
    folders = load_folders()
    if not folders:
        return "No folders are shared yet."
    return "\n".join(f"{f['path']}  [{f['access']}]" for f in folders)


def tool_list_files(path: str = "", pattern: str = "*") -> str:
    if not path:
        return tool_list_shared_folders()
    p = _resolve(path)
    if not p.is_dir():
        return f"{_rel(p)} is not a folder."
    rows = []
    for child in sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower())):
        if child.name.startswith(".") or not fnmatch.fnmatch(child.name.lower(), pattern.lower()):
            continue
        if child.is_dir():
            rows.append(f"[folder] {child.name}/")
        else:
            size = child.stat().st_size
            rows.append(f"{child.name}  ({size / 1024:.0f} KB)" if size >= 1024 else f"{child.name}  ({size} B)")
        if len(rows) >= 150:
            rows.append("… (more not shown; use a pattern)")
            break
    return f"{_rel(p)}:\n" + ("\n".join(rows) or "(empty)")


def tool_search_files(query: str, folder: str = "", search_contents: bool = True) -> str:
    roots = [_resolve(folder)] if folder else [r for r, _ in _roots()]
    if not roots:
        raise AccessDenied("No folders have been shared yet.")
    q = query.lower()
    hits, scanned = [], 0
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in ("node_modules", ".git")]
            for name in filenames:
                if name.startswith("."):
                    continue
                fp = Path(dirpath) / name
                scanned += 1
                if q in name.lower():
                    hits.append(f"{_rel(fp)}  (name)")
                elif search_contents and fp.stat().st_size < 2_000_000 and _is_text(fp):
                    try:
                        for i, line in enumerate(fp.open(errors="ignore"), 1):
                            if q in line.lower():
                                hits.append(f"{_rel(fp)}:{i}  {line.strip()[:120]}")
                                break
                    except OSError:
                        pass
                if len(hits) >= 40 or scanned > 20000:
                    break
            if len(hits) >= 40 or scanned > 20000:
                break
    return "\n".join(hits) if hits else f"Nothing matching '{query}' found."


def tool_read_file(path: str, start_line: int = 1) -> str:
    p = _resolve(path)
    if not p.is_file():
        return f"{_rel(p)} doesn't exist or isn't a file."
    if p.suffix.lower() == ".pdf":
        try:
            from pypdf import PdfReader
            text = "\n".join((pg.extract_text() or "") for pg in PdfReader(str(p)).pages)
        except ImportError:
            return "Reading PDFs needs:  pip install pypdf"
    elif p.suffix.lower() == ".docx":
        try:
            import docx  # python-docx
            text = "\n".join(par.text for par in docx.Document(str(p)).paragraphs)
        except ImportError:
            return "Reading Word files needs:  pip install python-docx"
    elif not _is_text(p):
        return f"{_rel(p)} isn't a text file, so I can't read it (try open_file)."
    else:
        text = p.read_text(errors="replace")
    lines = text.splitlines()
    start = max(1, int(start_line))
    chunk = "\n".join(lines[start - 1:])
    if len(chunk) > MAX_READ_CHARS:
        shown = chunk[:MAX_READ_CHARS]
        end_line = start - 1 + shown.count("\n") + 1
        return (f"{_rel(p)} (lines {start}-{end_line} of {len(lines)}):\n{shown}\n"
                f"… [truncated; call read_file with start_line={end_line + 1} for more]")
    return f"{_rel(p)} ({len(lines)} lines):\n{chunk}"


def tool_write_file(path: str, content: str, mode: str = "create") -> str:
    """mode: create (fails if it exists), overwrite (backs up first), append."""
    p = _resolve(path, need_write=True)
    if p.exists() and p.is_dir():
        return f"{_rel(p)} is a folder."
    p.parent.mkdir(parents=True, exist_ok=True)
    if mode == "append":
        with p.open("a") as f:
            f.write(content if content.endswith("\n") else content + "\n")
        return f"Appended to {_rel(p)}."
    if p.exists():
        if mode != "overwrite":
            return f"{_rel(p)} already exists. Use mode 'overwrite' (a backup is kept) or 'append'."
        b = _backup(p)
        p.write_text(content)
        return f"Overwrote {_rel(p)} (previous version backed up to {_rel(b)})."
    p.write_text(content)
    return f"Created {_rel(p)}."


def tool_make_folder(path: str) -> str:
    p = _resolve(path, need_write=True)
    p.mkdir(parents=True, exist_ok=True)
    return f"Folder ready: {_rel(p)}"


def tool_move_file(source: str, destination: str) -> str:
    src = _resolve(source, need_write=True)
    if not src.exists():
        return f"{_rel(src)} doesn't exist."
    dst = _resolve(destination, need_write=True)
    if dst.is_dir():
        dst = dst / src.name
    if dst.exists():
        return f"{_rel(dst)} already exists; I won't overwrite it by moving."
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return f"Moved {_rel(src)} → {_rel(dst)}"


def tool_open_file(path: str) -> str:
    p = _resolve(path)
    if not p.exists():
        return f"{_rel(p)} doesn't exist."
    if platform.system() == "Darwin":
        subprocess.Popen(["open", str(p)])
    elif platform.system() == "Windows":
        os.startfile(str(p))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(p)])
    return f"Opened {_rel(p)}"


def _guard(fn):
    def wrapped(**kwargs):
        try:
            return fn(**kwargs)
        except AccessDenied as e:
            return f"Access denied: {e}"
        except PermissionError:
            return ("macOS blocked access. Allow your Terminal (or Python) in System Settings → "
                    "Privacy & Security → Files and Folders (or Full Disk Access).")
    return wrapped


TOOLS_IMPL = {name: _guard(fn) for name, fn in {
    "list_shared_folders": tool_list_shared_folders,
    "list_files": tool_list_files,
    "search_files": tool_search_files,
    "read_file": tool_read_file,
    "write_file": tool_write_file,
    "make_folder": tool_make_folder,
    "move_file": tool_move_file,
    "open_file": tool_open_file,
}.items()}


def _fn(name, desc, props=None, required=None):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props or {}, "required": required or []}}}


S = {"type": "string"}
TOOLS_SCHEMA = [
    _fn("list_shared_folders", "List the folders you're allowed to use and their access level."),
    _fn("list_files", "List what's inside a folder (only within shared folders).",
        {"path": S, "pattern": {"type": "string", "description": "e.g. *.pdf"}}, ["path"]),
    _fn("search_files", "Find files by name or by text inside them, across shared folders.",
        {"query": S, "folder": S, "search_contents": {"type": "boolean"}}, ["query"]),
    _fn("read_file", "Read a text, PDF or Word file.",
        {"path": S, "start_line": {"type": "integer"}}, ["path"]),
    _fn("write_file", "Create or change a text file in a read-write folder. "
        "mode: create (new file), overwrite (replaces; a backup is kept), append.",
        {"path": S, "content": S, "mode": {"type": "string", "enum": ["create", "overwrite", "append"]}},
        ["path", "content"]),
    _fn("make_folder", "Create a folder inside a read-write folder.", {"path": S}, ["path"]),
    _fn("move_file", "Move or rename a file/folder within read-write folders.",
        {"source": S, "destination": S}, ["source", "destination"]),
    _fn("open_file", "Open a file with its default app on the computer.", {"path": S}, ["path"]),
]
