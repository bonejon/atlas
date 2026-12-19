# Atlas: a local assistant

Everything runs on your machine: the LLM (via Ollama or cloud APIs), speech-to-text (Whisper) and text-to-speech (your OS voices). The interface is a web app served locally over WebSockets by FastAPI — open it in your browser or in its own native window.

## 1. Set up Ollama
1. Install Ollama from https://ollama.com and open it. It runs in the background on `http://localhost:11434`.
2. Pull a model that is good at **tool calling**:
   ```bash
   ollama pull qwen3:8b        # good all-rounder, ~5 GB
   # lighter:  ollama pull llama3.2:3b
   ```
3. If you have more than one model installed, choose which one Atlas uses:
   ```bash
   # macOS/Linux
   export ATLAS_MODEL=qwen3:8b
   # Windows (PowerShell)
   $env:ATLAS_MODEL="qwen3:8b"
   ```
   If you don't set it, Atlas uses the first model Ollama lists.

## 2. Install

**Requires Python 3.12.** Python 3.13+ is not yet supported by all voice dependencies.

```bash
cd atlas
python3.12 -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

**macOS voice dependencies** also need `pkg-config` to build (install once):
```bash
brew install pkg-config
```

Linux voice output also needs `sudo apt install espeak-ng`. On macOS, allow microphone access for your terminal.

## 3. Run
```bash
source .venv/bin/activate
python atlas.py --gui      # the graphical interface (recommended)
python atlas.py            # chat by typing in the terminal
python atlas.py --speak    # type, Atlas talks back
python atlas.py --voice    # hands-free in the terminal: "Atlas, what time is it?"
```
In terminal voice mode, after Atlas answers you can ask a follow-up within about 8 seconds without saying "Atlas" again.

The interface is served at **http://127.0.0.1:8765** by uvicorn. It opens in its own native window if `pywebview` is installed, otherwise in your browser.

### The interface
- **Talk** (or Space, or clicking the orb): Atlas listens for one request. No wake word is needed.
- **Hands-free** (on automatically at start): Atlas keeps listening. Start with his name ("Atlas, …" or "…, Atlas?"). Once you're talking, you don't need the name: just reply. After **30 seconds of quiet** he waits for his name again (change this with `ATLAS_CONVERSATION_TIMEOUT`).
- Speech without the name appears faintly under the orb with a **Send** button, in case it was meant for Atlas.
- **Hands-free wake word: on/off** (under the buttons): switch it off and Atlas responds to everything he hears.
- Atlas copes with common mishearings of his name (e.g. "at last", "Atlus").
- **Voice**: turns spoken replies on or off.
- **Stop** (or Esc): stops Atlas talking.
- The orb is blue when Atlas is ready or listening (it reacts to your voice), amber while thinking and green while speaking.

## Make it a proper Mac app (recommended)
Started from Terminal, Atlas runs inside Python, so the Dock shows "Python". To give it its own app, run once with the environment active:
```bash
source .venv/bin/activate
python make_app.py
```
This creates `~/Applications/Atlas.app` with its own name and icon. Open it from Spotlight (⌘ Space → "Atlas"), then right-click its Dock icon → Options → **Keep in Dock**. No Terminal needed.
- macOS asks once for microphone access, and again the first time Atlas opens Documents, Desktop or Downloads.
- What used to appear in Terminal is now in `~/.atlas/atlas.log`.
- Run `python make_app.py` again if you rename the assistant, move this folder or recreate `.venv`.
- Environment variables you `export` in Terminal don't reach the app. Use the in-app settings panels instead.

## Personality
Open **Settings → Personality** to set:
- **What it calls you**: your first name, or leave it blank and it won't use "sir" or any title.
- **The assistant's name**: also the hands-free wake word. It changes straight away.
- **Style**: Witty butler, Friendly, Professional, Calm & minimal, or Playful.
- **Humour** (none, a little, plenty) and **reply length** (short, normal, detailed).
- **Anything else**: your own instructions in plain English, e.g. "I live in London, use metric units".

This is saved in `~/.atlas/profile.json` and applies from the next reply. Tip: start a **New** conversation after changing it, because old replies in the current chat can nudge the model back to its old habits.

## Voice
Open **Settings → Voice** to choose how Atlas sounds. Press ▶ to hear a sample, select a voice, then click **Use this voice**. The choice is saved in `~/.atlas/settings.json`.

- **Apple voices** (the default). Atlas picks the best British voice installed. For Siri-like quality, download a free **Premium** voice: System Settings → Accessibility → Spoken Content → System voice → Manage Voices… → English. **Jamie** and **Serena** are British. Then click **Refresh list**.
- **Kokoro**: an open-source AI voice (`pip install kokoro-onnx`, Python 3.10–3.13). British options include George, Fable, Lewis and Emma. Heart (American) sounds the most natural.
- **Speed**: the slider in the same panel.

**No pops:** Atlas keeps one speaker stream and one microphone stream open at your Mac's native sample rate, instead of reopening them for every sentence. If you ever hear clicks anyway, set `ATLAS_SAY_DIRECT=1` so macOS plays Apple voices itself.

## Settings

The header has three buttons: **Agents**, **History** and **Settings**. Settings has tabs for Models, Personality, Voice, Recognise my voice, Folders and Phone. Press Esc to close it.

## Choose the model (Ollama, Gemini, OpenAI, Claude)

Open **Settings → Models** (or click the model name under **ATLAS**, top left).

- **Chat**: the model that answers you. Switch at any time; the conversation carries on.
- **Background agents**: the default for agents and the team. Give any agent its own model in **Agents → Agents → Edit → Model** (e.g. a cheap fast model for the Archivist, a stronger one for the Technical Architect).
- **Providers and models**: add an API key for Google Gemini, OpenAI or Anthropic Claude (**Get a key ↗** opens the right page). Tick the models you want in the pickers (untick the rest), or add one by its ID if it isn't listed. For Ollama you can also change the address, e.g. to use another computer on your network that runs Ollama. Atlas checks the key works before saving it in your Mac's Keychain. You can also set `GEMINI_API_KEY`, `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` instead.
- **Claude via `ant` CLI**: instead of an API key, install the `ant` CLI (`brew install ant`) and sign in once (`ant auth login`). Atlas will use your account automatically.

Good to know:
- Cloud models receive your messages and whatever their tools read for them (files in shared folders, history searches), and are charged per use by the provider. Ollama keeps everything on the Mac.
- Local agents pause while Atlas answers you (they share the Mac); cloud agents don't.
- Model lists come live from each provider (**Refresh lists** to update).
- Ollama doesn't have to be running if you only use cloud models.

### Local models: download, load and unload

In **Settings → Models → Ollama**:

- **Download a model**: type its name from ollama.com/library (e.g. `qwen2.5-coder:14b`) and click **Download**. Progress shows on the card; when it's done it appears under **Installed**. (Same as `ollama pull` in Terminal.)
- **Load and unload models automatically** (on by default). Atlas loads a local model when chat or an agent needs it. If it won't fit in the memory you've allowed for models, idle ones are unloaded first, oldest first and the chat model last. Models that sit unused for 10 minutes (adjustable) are unloaded, and the chat model is brought back when there's room. A model that's in the middle of a reply is never unloaded. Models you load yourself outside Atlas (e.g. `ollama run`) are left alone.
- **Memory for models**: how much of the Mac's memory local models may use together (default: about two thirds).
- Each installed model shows whether it's loaded and how much memory it's using, with **Load** / **Unload** buttons.


## Recognise my voice

Atlas can learn your voice and ignore everyone else: other people in the room, the TV, videos on your phone, even its own voice coming back through the speakers.

1. Install the extra package once (then restart Atlas):
   `pip install sherpa-onnx`
2. Open **Settings → Recognise my voice → Start** and read the six sentences aloud (about a minute). The first time, a 26 MB recognition model is downloaded.
3. Use **Test** to see the match score. Adjust **How strict** if it ignores you (towards Relaxed) or still reacts to others (towards Strict).

Speech that doesn't match is dropped before it's transcribed, and a small note shows under the orb. Atlas keeps refining the voiceprint from clear, confident matches (switch this off in the panel). Everything stays on the Mac in `~/.atlas/voiceid`. Things typed or sent from your paired phone aren't checked.

Limits: a recording of *your own* voice (a video of you) will still match; a heavy cold or shouting from across the room can lower your score.

## Background agents
Hand long jobs to specialist agents that work in the background while you carry on. Just ask: "Atlas, get the Analyst to summarise the boiler quotes in my Documents folder", or use the **Agents** button.

Agents set up to start with (edit them or add your own in **Agents → Agents**):
| Agent | Does | Skills |
|---|---|---|
| **Archivist** | Organises and tidies folders, then writes an "Organisation log.md" | read, write |
| **Analyst** | Reads documents and writes summaries and reports | read, write |
| **Writer** | Drafts letters, documents and plans | read, write, notes |
| **Proofreader** | Checks files for mistakes and reports back. It can't change anything | read |

**Product team.** These seven work as a team on a project folder, each reading the earlier roles' work:
| Agent | Does | Saves to |
|---|---|---|
| **Product Owner** | Identifies and researches features: problem, value, user stories, scope, priority | `docs/1-product/` |
| **Business Analyst** | Turns features into numbered technical requirements with acceptance criteria | `docs/2-requirements/` |
| **UX Designer** | Defines user journeys and functional screens (text wireframes, states, validation) | `docs/3-design/` |
| **Technical Architect** | Chooses the platform and well-established frameworks (as numbered decision records with trade-offs), and designs the structure, code patterns, conventions and testing strategy | `docs/4-architecture/` |
| **Senior Developer** | Implements the requirements following the designs and architecture, runs the tests | `src/` + `docs/implementation-notes.md` |
| **Reviewer** | Reviews the code against the requirements, designs and architecture, with a traceability table and verdict | `docs/5-review/` |
| **Tester** | Writes automated tests (especially regression tests), runs them, reports pass/fail per requirement | `tests/`, `docs/6-testing/` |

Run the **whole team** on a feature with "Atlas, get the team to add CSV export to my reports app in Projects/reports", or pick **Whole product team** in Agents → Tasks. Each role hands over to the next automatically. The chat gets a quiet note at each stage, and Atlas tells you when the Tester has finished. You can also use any team member on their own.

**Run tests skill** (Senior Developer and Tester): runs only standard test commands (`python -m pytest`, `python -m unittest`, `npm test`, `node --test`, `go test`, `cargo test` and similar), with no shell chaining, only inside a read & write shared folder, with a 5-minute limit. Tests are code that runs on your Mac, so only give this skill to agents you trust. For Python projects, `pip install pytest` in Atlas's environment.

- Each agent has a **name, role, personality, instructions and skills**. Skills decide which tools it gets: Read files, Write files, Open files, Notes, Date & time.
- Agents only work in folders you've shared (Folders), follow each folder's read or read & write setting, and **can't delete anything**.
- **Tasks** shows what's queued, running and done, with a live work log. You can stop a running task.
- When a task finishes, Atlas tells you out loud, and you can ask him about the result ("what did the Analyst find?").
- Your conversation comes first: agents pause between steps while Atlas is answering you.
- **Pause and resume.** Pause any task (or **Pause all**) from the mission board, its work log, or by asking "Atlas, pause the team". It stops after its current action, keeping its plan, notes and progress. **Resume** carries on from exactly where it got to. A paused stage in a team run holds up the rest of the team until it resumes.
- **Survives restarts.** Each task's progress is saved after every action to `~/.atlas/atlas.db`. If Atlas is closed or crashes mid-task, the task is marked *interrupted*; resume it to carry on. Tasks are kept for 90 days. Agent definitions are JSON files in `~/.atlas/agents/`.
- One task runs at a time by default. Set `ATLAS_AGENT_CONCURRENCY=2` to run two at once, which is slower for each.
- **Context length** (how much text the model can handle at once) is raised automatically. On start, Atlas makes a copy of your model's settings with a bigger context, e.g. `atlas-qwen3-8b:ctx32k`. It shares the same model files, so it uses no extra disk space. The size follows your Mac's memory: 32k tokens with 32 GB or more, 16k with 16 GB or more, otherwise 8k. Set `ATLAS_CONTEXT=16384` to choose it yourself, or `0` to leave Ollama's default. To remove the copy: `ollama rm atlas-qwen3-8b:ctx32k`.
- **Small pieces, automatically.** Agents work in small chunks, so they cope with small models and limited context:
  - **Break tasks into small steps** (on by default, per agent): the agent first plans 2–6 steps, then does each in a fresh, short conversation, carrying forward only the plan, its notes and each step's result.
  - **write_document**: for anything longer than a page, the agent gives an outline and key facts, and Atlas writes the document one section at a time, adding each to the file. No single reply has to hold the whole document.
  - If a reply still gets cut off, the agent is asked for something shorter. Every task ends with a report. The per-reply limit is `ATLAS_AGENT_MAX_TOKENS` (default 8192).

### Feedback loops and human checkpoints in team runs

Any team agent can ask the user a question mid-task (`ask_user` tool) or send work back to an earlier agent (`request_revision` tool). The built-in **Gate** agent (`~/.atlas/agents/gate.json`) is a human checkpoint: add it anywhere in a workflow and it will pause and ask you before work continues. A revision loop is limited to `MAX_REVISIONS = 2` per agent per run to prevent infinite cycles.

## Use it from your phone
Your Mac does all the work; your phone shows the same app. Open **Settings → Phone** on the Mac.

**Anywhere (recommended): Tailscale**, a free private network between your own devices.
1. Install Tailscale on the Mac and the phone (tailscale.com/download) and sign in to the same account on both.
2. In **Settings → Phone**, click **Create private link**. This runs `tailscale serve --bg 8765`. If Tailscale asks you to enable HTTPS, open its link, approve, and click again.
3. Scan the QR code with your phone's camera. On an iPhone, tap Share → **Add to Home Screen** so it opens like an app.

It works wherever your phone has internet, over a secure https link (so the phone's microphone works), and nothing is exposed to the public internet. To turn it off: `tailscale serve reset`.

**At home: same Wi-Fi.** Tick **Allow phones on this Wi-Fi network** and scan the code. Phones only allow the microphone on https, so this is typing only. If macOS asks whether to accept incoming connections, choose Allow.

On the phone:
- **Talk** records with the phone's microphone; tap again to send. The Mac transcribes it, and the reply is spoken **on the phone** in its own voice, not on the Mac. **Voice** turns phone speech on or off.
- Everything else works too: history, agents, personality, folders. Picking folders with Browse… and the Phone panel itself are Mac-only.
- Switching apps or backgrounding the browser disconnects and reconnects automatically via WebSocket — no events are missed on reconnect.

Security: phones must be paired with the secret key in the QR code (kept in `~/.atlas/remote_key`). Without it they see a "Not paired" page. **Unpair all phones** creates a new key. Your Mac must be awake with Atlas running.


### Put it on your phone's home screen

After pairing, open Atlas on the phone once, then:

- **iPhone (Safari):** tap Share, then **Add to Home Screen**.
- **Android (Chrome):** open the menu ⋮, then **Add to Home screen** or **Install app**.

It opens full-screen with its own icon. A home-screen app keeps its own cookies, separate from the browser's, so Atlas gives each paired phone a start address that pairs the app again the first time it opens. If you **Unpair all phones**, remove the icon and add it again after re-pairing.

## Notifications

Atlas tells you when something happens while you aren't looking at it. Choose what in **Settings → Notifications**: replies to something you typed, background work finishing or failing, reminders and timers, and model downloads. You never get one for something you just watched happen on screen.

**On the Mac.** A normal macOS notification appears when the Atlas window is minimised, hidden (⌘H) or behind other windows, and the Dock icon shows a count until you come back. Clicking a notification brings Atlas forward. The first time, macOS asks whether Atlas may send notifications: choose **Allow**.
- For Atlas's own name and icon, start it from Atlas.app (see *Make it a proper Mac app*) and run `pip install pyobjc-framework-UserNotifications`. Without these, notifications still work but appear under the name "Script Editor".
- Nothing appearing? **Open Notification settings** (in the same tab), find Atlas (or Python) and turn on Allow notifications. Also check Focus / Do Not Disturb.

**On your phone (iPhone and Android).** Alerts arrive even when Atlas is closed on the phone: the Mac sends them through Apple's or Google's push service.
1. On the Mac: `pip install pywebpush`, then restart Atlas.
2. Open Atlas on the phone with the **Tailscale** address (https://…ts.net). Phones only allow notifications over a secure link, so the Wi-Fi address can't do this.
3. **iPhone (iOS 16.4 or later):** add Atlas to the Home Screen and open it from there. **Android:** Chrome is fine, in a tab or installed.
4. Settings → Notifications → turn on **Notify this phone** and allow notifications when asked. **Send a test** to check, then switch to another app before it arrives.

Phones only get alerts when you're away from the Mac and Atlas isn't open on the phone. A reply goes only to the phone that asked. The Mac must be awake with Atlas running and online. **Unpair all phones** also stops their notifications. Push keys are kept in `~/.atlas/push.json`.

## Conversation history
Every conversation is stored in `~/.atlas/atlas.db` (SQLite). Conversations not used for **90 days** are deleted automatically. Change this with `ATLAS_HISTORY_DAYS`.

- **History** (top right): browse past conversations by day, search them, click one to reopen it and carry on, or delete one with ×.
- **New** (above the chat): starts a fresh conversation. The old one stays in History.
- Atlas can look things up in past conversations himself, so you can ask things like "what did we talk about yesterday?" or "what did I say about the dentist?"
- The terminal versions save history in the same place.

## File access
Atlas can only use folders you share with it. Open **Settings → Folders**, then **Browse…** to pick a folder. Set each one to **Read** (list, search, read, open) or **Read & write** (also create, edit, move and rename), then click **Save**. Changes take effect on the next request.

- Nothing outside shared folders can be reached, including through shortcut links or `../` paths.
- Atlas can't delete files. If it overwrites a file, the old version is saved in `~/.atlas/backups` first.
- It can read plain text, code and Markdown files. For PDFs run `pip install pypdf`, and for Word files `pip install python-docx`.
- The list is stored in `~/.atlas/folders.json` if you'd rather edit it by hand.
- **macOS permission:** the first time Atlas opens Documents, Desktop or Downloads, macOS asks whether Terminal (or Python) may access it. Click Allow. If you missed that prompt, go to System Settings → Privacy & Security → Files and Folders.
- Small models only see part of a long file at a time. Atlas reads big files in sections, about 8,000 characters each.

## What it can do
Read, search and write files in folders you share, tell you the date and time, open apps and websites, search the web, remember facts about you ("remember my favourite team is Arsenal"), take and read notes, report CPU, RAM and battery, and set timers.
Memory and notes are saved in `~/.atlas/`.

## Settings (environment variables)
| Variable | Default | Purpose |
|---|---|---|
| `ATLAS_MODEL` | first installed model | Ollama model name, e.g. `qwen3:8b` |
| `ATLAS_WAKE_WORD` | the assistant's name (set in Personality) | wake word |
| `ATLAS_WHISPER` | `base.en` | `tiny.en` is faster, `small.en` is more accurate |
| `ATLAS_WHISPER_DEVICE` | `auto` | `auto` tries the Apple GPU (`mps`) first, then CPU. Set `cpu` to force CPU |
| `ATLAS_TTS` | `say` on Mac | `say` (Apple voices), `kokoro` or `pyttsx3`. Settings → Voice overrides this |
| `ATLAS_KOKORO_VOICE` | `bm_george` | Kokoro voice (see Voice above) |
| `ATLAS_VOICE_SPEED` | `1.0` | speaking speed |
| `ATLAS_VOICE` | `auto` | Apple voice name, e.g. `Jamie`. Premium/Enhanced versions are used if installed |
| `ATLAS_MIC_THRESHOLD` | auto | raise it (e.g. `0.03`) if background noise triggers Atlas |
| `ATLAS_THINK` | `0` | `1` lets reasoning models think before answering (smarter, much slower) |
| `ATLAS_KEEP_ALIVE` | `1h` | how long Ollama keeps the model loaded |
| `ATLAS_SILENCE` | `0.6` | seconds of silence that end your sentence |
| `ATLAS_CONVERSATION_TIMEOUT` | `30` | seconds of quiet before the wake word is needed again |
| `ATLAS_CONTEXT` | `auto` | context length in tokens (`auto` = by memory, `0` = Ollama's default) |
| `ATLAS_AGENT_CONCURRENCY` | `1` | background tasks that run at the same time |
| `ATLAS_AGENT_MAX_TOKENS` | `8192` | max tokens per agent reply |
| `ATLAS_HISTORY_DAYS` | `90` | how long conversations and tasks are kept |
| `ATLAS_GUI_PORT` | `8765` | port the web interface listens on |
| `ATLAS_HOME` | `~/.atlas` | data directory (tasks, history, agents, settings) |
| `ATLAS_BASE_URL` | `http://localhost:11434/v1` | point at another machine, or at LM Studio (`http://localhost:1234/v1`) |

## Add your own skills
Write a Python function, add it to `TOOLS_IMPL`, and describe it in `TOOLS_SCHEMA`. The model will start calling it.

## Technology

| Layer | Choice | Why |
|---|---|---|
| LLM runtime | Ollama (local) + OpenAI-compatible API | Runs on-device, also works with Gemini / OpenAI / Claude |
| Web server | FastAPI + uvicorn | Async, low overhead, easy WebSocket support |
| Real-time events | WebSockets | Reliable reconnection on mobile (replaces SSE) |
| Storage | SQLite (`~/.atlas/atlas.db`) | ACID writes, concurrent agent safety (replaces JSON/JSONL files) |
| Speech-to-text | faster-whisper | Runs locally on CPU or Apple GPU |
| Text-to-speech | macOS `say` / Kokoro / pyttsx3 | Apple voices free, Kokoro for open-source AI voice |
| Voice ID | sherpa-onnx | On-device speaker recognition |
| Frontend | Vanilla JS + CSS (no framework) | No build step; `static/gui.js` + `static/gui.css` |
| Native window | pywebview (optional) | Falls back to the system browser gracefully |
| Phone access | Tailscale (recommended) or LAN | End-to-end encrypted, works anywhere |
