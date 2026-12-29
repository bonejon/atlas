"""
"Run tests" and "Run commands" skills.

Both run inside the macOS sandbox: they can only change files in folders shared as read &
write (plus temp folders), and can't read your home folder except the shared folders and
the toolchains compilers need. API keys and tokens are left out of their environment.

"Run tests" lets an agent run a project's automated tests.

Deliberately narrow:
  * only well-known test commands (pytest, unittest, npm test, go test, …)
  * no shell: no pipes, redirects, chaining or variables
  * only inside a folder shared as read & write
  * time limit, output trimmed

Note: tests are code. They run with your user account's permissions, so only give
this skill to agents whose work you're happy to run.
"""

import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

import atlas_files

TIMEOUT = int(os.getenv("ATLAS_TEST_TIMEOUT", "300"))
ALLOWED = [
    ["pytest"], ["python", "-m", "pytest"], ["python", "-m", "unittest"],
    ["npm", "test"], ["npm", "run", "test"], ["npx", "jest"], ["npx", "vitest", "run"],
    ["node", "--test"], ["go", "test"], ["cargo", "test"], ["swift", "test"],
    ["dotnet", "test"], ["mvn", "test"], ["gradle", "test"], ["./gradlew", "test"],
]
SHELL_CHARS = set(";|&><`$\n\\")


def _allowed(argv: list[str]) -> bool:
    return any(argv[:len(p)] == p for p in ALLOWED)


def tool_run_tests(command: str, folder: str) -> str:
    if any(c in SHELL_CHARS for c in command):
        return "Refused: only a plain test command is allowed (no pipes, redirects or chaining)."
    try:
        argv = shlex.split(command)
    except ValueError as e:
        return f"Couldn't read that command: {e}"
    if argv and argv[0] in ("python3", "py"):
        argv[0] = "python"
    if not argv or not _allowed(argv):
        return ("Refused: not a recognised test command. Allowed: "
                + ", ".join(" ".join(p) for p in ALLOWED))
    try:
        cwd = atlas_files._resolve(folder, need_write=True)
    except atlas_files.AccessDenied as e:
        return f"Access denied: {e} (tests can only run in a read & write folder)."
    if not cwd.is_dir():
        return f"{folder} isn't a folder."
    if argv[0] == "python":
        # the same Python the assistant runs on; a packaged Atlas.app has none of its own,
        # so there it's the Mac's python3
        argv[0] = "python3" if getattr(sys, "frozen", False) else sys.executable
    code, out = run_sandboxed(argv, cwd, TIMEOUT)
    if code is None:
        return out
    if "No module named pytest" in out:
        out += "\n\nHint: pytest isn't installed. Use 'python -m unittest' or install it in the project."
    return f"Exit code {code} ({'passed' if code == 0 else 'FAILED'})\n{out}"


# --------------------------------------------------------------------------- #
# Sandbox: commands (and tests) can only touch the folders you've shared
# --------------------------------------------------------------------------- #
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
COMMAND_TIMEOUT = int(os.getenv("ATLAS_COMMAND_TIMEOUT", "600"))
MAX_COMMAND_TIMEOUT = 1800
SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|AUTH|COOKIE|SESSION", re.I)
CACHE_DIR = Path(tempfile.gettempdir()) / "atlas-command-cache"
# read-only, inside your home folder: what compilers and package managers need to run
TOOLCHAIN_DIRS = [".cargo", ".rustup", ".nvm", ".pyenv", ".rbenv", ".volta", ".bun", ".deno",
                  ".local/bin", ".local/lib", ".local/share/uv", "go", ".sdkman", ".gradle/wrapper",
                  ".gitconfig", ".config/git", ".npmrc"]


def _sb(path) -> str:
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _profile() -> str:
    """Writes only inside read & write folders (and temp); no reading your home folder
    except shared folders and toolchains. Everything else (network, system files) as usual."""
    home = Path.home().resolve()
    roots = atlas_files._roots()
    rw = [r for r, access in roots if access == "readwrite"]
    readable = [r for r, _ in roots] + [home / d for d in TOOLCHAIN_DIRS] + [
        Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve(), CACHE_DIR]
    temp = [Path("/private/tmp"), Path("/private/var/folders"), Path(tempfile.gettempdir()).resolve()]
    sub = lambda ps: " ".join(f"(subpath {_sb(p)})" for p in ps)  # noqa: E731
    return "\n".join([
        "(version 1)",
        "(allow default)",
        "(deny file-write*)",
        f"(allow file-write* {sub(rw + temp)} (subpath \"/dev\"))",
        f"(deny file-read* (subpath {_sb(home)}))",
        "(allow file-read-metadata)",
        f"(allow file-read* {sub(readable)})",
    ])


def _clean_env(extra: dict | None = None) -> dict:
    env = {k: v for k, v in os.environ.items() if not SECRET_ENV.search(k)}
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    c = str(CACHE_DIR)
    env.update({"CI": "1", "NO_COLOR": "1", "TERM": "dumb", "GIT_TERMINAL_PROMPT": "0",
                "PAGER": "cat", "GIT_PAGER": "cat", "PYTHONDONTWRITEBYTECODE": "1",
                "npm_config_cache": c + "/npm", "PIP_CACHE_DIR": c + "/pip", "XDG_CACHE_HOME": c,
                "UV_CACHE_DIR": c + "/uv", "GOCACHE": c + "/go-build", "GOMODCACHE": c + "/go-mod",
                "YARN_CACHE_FOLDER": c + "/yarn", "HOMEBREW_NO_AUTO_UPDATE": "1"})
    env.update(extra or {})
    return env


def run_sandboxed(argv: list[str], cwd: Path, timeout: int, env: dict | None = None) -> tuple[int | None, str]:
    """Run argv in the sandbox. Returns (exit code, output); exit code None means it didn't run."""
    if not os.path.exists(SANDBOX_EXEC):
        return None, "Refused: the macOS sandbox isn't available, so commands can't be run safely."
    try:
        p = subprocess.Popen([SANDBOX_EXEC, "-p", _profile(), *argv], cwd=cwd, env=_clean_env(env),
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, errors="replace", start_new_session=True)
    except FileNotFoundError:
        return None, f"'{argv[0]}' isn't installed on this computer."
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        out, _ = p.communicate()
        return None, f"Stopped: it took longer than {timeout} seconds.\n{_trim(out)}"
    return p.returncode, _trim(out)


def _trim(out: str) -> str:
    out = (out or "").strip()
    return "…(start trimmed)…\n" + out[-6000:] if len(out) > 6000 else out


def tool_run_command(command: str, folder: str, timeout_seconds: int = 0) -> str:
    command = str(command or "").strip()
    if not command:
        return "Error: command was empty."
    try:
        cwd = atlas_files._resolve(folder, need_write=True)
    except atlas_files.AccessDenied as e:
        return f"Access denied: {e} (commands can only run in a read & write folder)."
    if not cwd.is_dir():
        return f"{folder} isn't a folder."
    try:
        timeout = max(5, min(MAX_COMMAND_TIMEOUT, int(timeout_seconds or COMMAND_TIMEOUT)))
    except (TypeError, ValueError):
        timeout = COMMAND_TIMEOUT
    code, out = run_sandboxed(["/bin/zsh", "-f", "-c", command], cwd, timeout)
    if code is None:
        return out
    if "Operation not permitted" in out:
        out += ("\n\nNote: commands are sandboxed and can only use files in the shared folders "
                "(read & write folders for changes). Work inside the project folder.")
    return f"Exit code {code}\n{out}"


TOOLS_IMPL = {"run_tests": tool_run_tests, "run_command": tool_run_command}
TOOLS_SCHEMA = [{"type": "function", "function": {
    "name": "run_tests",
    "description": ("Run the project's automated tests and see the results. Only standard test "
                    "commands are allowed, e.g. 'python -m pytest tests', 'python -m unittest "
                    "discover -s tests', 'npm test', 'node --test', 'go test ./...'. "
                    "folder: the project folder (must be shared read & write)."),
    "parameters": {"type": "object", "properties": {
        "command": {"type": "string"}, "folder": {"type": "string"}},
        "required": ["command", "folder"]}}},
    {"type": "function", "function": {
    "name": "run_command",
    "description": ("Run a terminal command (zsh) in a project folder and get its output: install "
                    "packages, use git, build, run scripts or the app, check versions. folder: the "
                    "project folder (must be shared read & write); the command starts there. The "
                    "command is sandboxed: it can only read the shared folders and only change "
                    "files in read & write ones. Nothing can be typed into it, so use "
                    "non-interactive flags (e.g. -y, --yes). Don't start servers that never exit; "
                    "use a time limit or a one-off check instead."),
    "parameters": {"type": "object", "properties": {
        "command": {"type": "string"}, "folder": {"type": "string"},
        "timeout_seconds": {"type": "integer",
                            "description": f"Optional, up to {MAX_COMMAND_TIMEOUT}. Default {COMMAND_TIMEOUT}."}},
        "required": ["command", "folder"]}}}]
