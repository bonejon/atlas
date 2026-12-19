"""
"Run tests" skill: lets an agent run a project's automated tests.

Deliberately narrow:
  * only well-known test commands (pytest, unittest, npm test, go test, …)
  * no shell: no pipes, redirects, chaining or variables
  * only inside a folder shared as read & write
  * time limit, output trimmed

Note: tests are code. They run with your user account's permissions, so only give
this skill to agents whose work you're happy to run.
"""

import os
import shlex
import subprocess
import sys

import atlas_files

TIMEOUT = int(os.getenv("JARVIS_TEST_TIMEOUT", "300"))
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
    if argv[0] == "python":  # use the same Python the assistant runs on
        argv[0] = sys.executable
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", CI="1", NO_COLOR="1")
    try:
        r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=TIMEOUT, env=env)
    except FileNotFoundError:
        return f"'{argv[0]}' isn't installed on this computer."
    except subprocess.TimeoutExpired:
        return f"Stopped: the tests took longer than {TIMEOUT} seconds."
    out = (r.stdout + ("\n" + r.stderr if r.stderr else "")).strip()
    if len(out) > 5000:
        out = "…(start trimmed)…\n" + out[-5000:]
    if "No module named pytest" in out:
        out += "\n\nHint: pytest isn't installed. Use 'python -m unittest' or ask the user to pip install pytest."
    return f"Exit code {r.returncode} ({'passed' if r.returncode == 0 else 'FAILED'})\n{out}"


TOOLS_IMPL = {"run_tests": tool_run_tests}
TOOLS_SCHEMA = [{"type": "function", "function": {
    "name": "run_tests",
    "description": ("Run the project's automated tests and see the results. Only standard test "
                    "commands are allowed, e.g. 'python -m pytest tests', 'python -m unittest "
                    "discover -s tests', 'npm test', 'node --test', 'go test ./...'. "
                    "folder: the project folder (must be shared read & write)."),
    "parameters": {"type": "object", "properties": {
        "command": {"type": "string"}, "folder": {"type": "string"}},
        "required": ["command", "folder"]}}}]
