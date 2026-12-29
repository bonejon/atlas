# Contributing to Atlas

Thanks for your interest in improving Atlas. Bug reports, ideas, documentation fixes and code are all welcome.

## Ways to help

- **Report a bug.** Open an issue with what you did, what you expected, what happened, your macOS version and the model you used (e.g. `ollama/qwen3:8b` or `anthropic/claude-opus-5-5`). The end of `~/.atlas/atlas.log` usually shows the error. Remove anything private from it first.
- **Suggest a feature.** Open an issue describing the problem it solves before writing a lot of code, so we can agree on the approach.
- **Improve the docs.** [README.md](README.md) is the product overview; [SETUP.md](SETUP.md) is the setup and reference guide. Keep SETUP.md in step with the code.
- **Pick up an issue.** Issues labelled `good first issue` are a gentle start.

**Security problems** (for example a way round the folder restrictions or the command sandbox): please don't open a public issue. Contact the maintainer privately through GitHub first.

## Getting set up

Follow [SETUP.md](SETUP.md): Python 3.12, a virtual environment, `pip install -r requirements.txt`, and Ollama (or a cloud API key). Then:

```bash
source .venv/bin/activate
python atlas.py --gui
```

**Keep your own data separate while developing.** Atlas stores everything in `~/.atlas`. Point it somewhere else so experiments don't touch your conversations, agents or settings:

```bash
ATLAS_HOME=/tmp/atlas-dev ATLAS_GUI_PORT=8790 python atlas.py --gui
```

## How the code is organised

| File | What it does |
|---|---|
| `atlas.py` | The assistant: chat loop, the assistant's own tools (`TOOLS_IMPL` / `TOOLS_SCHEMA`), terminal modes |
| `gui.py` | FastAPI server: the HTTP API, the WebSocket event hub, the mic loop |
| `gui.html`, `static/gui.js`, `static/gui.css` | The interface: plain HTML, JavaScript and CSS, with no build step |
| `atlas_agents.py` | Background agents: skills, the built-in team, the agent loop, workflows, decisions and send-back |
| `atlas_exec.py` | Run tests and Run commands, and the macOS sandbox they run in |
| `atlas_files.py` | Shared folders and every file tool (read, write, move; never delete) |
| `atlas_models.py` | Providers (Ollama, Gemini, OpenAI, Claude), API keys, loading and unloading local models |
| `atlas_audio.py`, `atlas_wake.py`, `atlas_voiceid.py` | Speech in and out, the wake word, recognising your voice |
| `atlas_history.py`, `atlas_storage.py` | Conversations and tasks in SQLite (`~/.atlas/atlas.db`) |
| `atlas_notify.py`, `atlas_remote.py` | Mac and phone notifications; phone pairing, Wi-Fi and Tailscale access |
| `atlas_profile.py` | Personality: names, style, humour, reply length |
| `make_app.py`, `atlas_launch.py` | Build `Atlas.app` for your own Mac |

[DESIGN.md](DESIGN.md) describes the interface's design system. Use its colour and size tokens rather than hard-coded values.

## Guidelines

- **Keep the safety rules.** Agents work only in folders the user has shared; the file tools never delete; overwrites are backed up; commands and tests run in the sandbox with secrets removed from their environment. Changes that loosen any of these need a clear reason and a note in SETUP.md.
- **Small models matter.** Atlas is meant to work with local 8B-class models: keep prompts and tool results short, and split long work into steps.
- **Plain language in the interface.** Write labels and messages for someone who isn't a developer.
- **Update the docs** in the same pull request when you change behaviour, a setting or an environment variable.
- **Match the existing style:** standard library first, few new dependencies, short functions with a docstring saying why.

## Testing your change

There's no automated test suite yet (adding one is a welcome contribution). Before opening a pull request:

1. Check it compiles: `python -m py_compile *.py` and `node --check static/gui.js`.
2. Run Atlas with a separate `ATLAS_HOME` (above) and try the feature end to end, in both light and dark mode if you changed the interface.
3. If you touched agents, run a short task or workflow and read its work log.
4. If you touched the sandbox, confirm a command still can't write outside a read & write folder or read `~/.ssh`.

## Pull requests

- One change per pull request, with a description of what changed, why, and how you tested it.
- Screenshots for interface changes.
- By contributing, you agree that your contribution is licensed under the [MIT License](LICENSE).
