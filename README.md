<p align="center"><img src="atlas_512.png" alt="Atlas" width="112"></p>

<h1 align="center">Atlas</h1>

<p align="center"><b>A local AI assistant with a software team built in.</b><br>
Hand it a feature brief, and a team of AI agents writes the requirements, designs it, builds it, reviews it and tests it, in your own repo, while you get on with something else.</p>

<p align="center"><a href="SETUP.md">Setup guide</a> · <a href="#what-you-get">Features</a> · <a href="#safe-by-design">Safety</a> · <a href="#quick-start">Quick start</a></p>

---

Most AI coding tools are a chat box beside your editor: you ask, it answers, you copy, you check, you ask again. Atlas works the other way round. You describe the outcome, and a team of specialist agents does the work in the background, leaving the documents, code and tests a real team would. You step in only when a decision genuinely needs you.

It runs on your Mac, with local models through Ollama or cloud models (Claude, GPT, Gemini) if you choose, so your code can stay on your machine.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/conversation-dark.png">
  <img src="docs/screenshots/conversation-light.png" alt="The Atlas window: you ask what's left before a release, Atlas reads the release plan and starts the team, the Business Analyst reports back, and the Technical Architect asks for a decision with its suggestion and confidence" width="880">
</picture><br><sub>Ask in plain English. Atlas starts the team, reports progress, and brings you the decisions that need you.</sub>
</p>

## What you get

### 🧑‍💻 A full product team, on demand

Seven agents work in sequence on your project folder, each building on what the others produced:

```mermaid
flowchart LR
    B([Brief]) --> PO[Product Owner] --> BA[Business Analyst] --> UX[UX Designer]
    UX --> TA[Technical Architect] --> DEV[Senior Developer] --> REV[Reviewer] --> T[Tester] --> D([Done])
    REV -. changes required .-> DEV
    T -. bugs found .-> DEV
```

| Role | Produces | Saved to |
|---|---|---|
| **Product Owner** | Feature brief: the problem, user stories, scope, success measures, MoSCoW priority | `docs/1-product/` |
| **Business Analyst** | Numbered requirements (FR-1, NFR-1…) with Given/When/Then acceptance criteria | `docs/2-requirements/` |
| **UX Designer** | User journeys and every screen: text wireframes, states, validation, accessibility | `docs/3-design/` |
| **Technical Architect** | Decision records with trade-offs, structure, code patterns, conventions, testing strategy | `docs/4-architecture/` |
| **Senior Developer** | The implementation, following the architecture, with notes mapping each requirement to code | `src/`, `docs/implementation-notes.md` |
| **Reviewer** | A traceability table (requirement → code → done or missing), findings by severity, a verdict | `docs/5-review/` |
| **Tester** | Automated tests named after requirement IDs, run, with a pass/fail report per requirement | `tests/`, `docs/6-testing/` |

**Why it matters for teams:** everything is plain Markdown and code in your repository, so it goes through review, version control and handover like any other work. Requirement IDs connect the brief to the code to the tests, so you can see what was built against what was asked for.

### 🌳 Workflows you design

Build your own pipelines in a visual tree designer: pick the agents, put them in order, and choose for each step:
- **Which earlier steps it can send work back to.** A Reviewer that finds problems returns the work to the Developer with specific feedback, and the flow carries on from there. Loops are capped, so a run always ends.
- **How independent it is.** Each step has its own confidence threshold (below).

Use the full team, or a short loop like *Architect → Developer → Reviewer*, or your own agents with their own instructions, models and skills.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/workflow-designer-dark.png">
  <img src="docs/screenshots/workflow-designer-light.png" alt="The workflow designer: seven steps from Brief to Done, each with its confidence threshold, and lines showing which earlier steps each can send work back to" width="880">
</picture><br><sub>The workflow designer. Lines on the right show where each step can send work back; each step has its own confidence threshold.</sub>
</p>

### 🎯 Decides on its own, asks when it matters

When an agent hits a decision, it states the choice it would make and how confident it is that you'd agree.
- **Confident enough?** It carries on, and the decision is recorded as an assumption in its report for you to check.
- **Not sure?** It pauses, notifies you on your Mac or phone with its suggestion, and waits. Often you just reply "yes".

You set the bar: globally, or per workflow step. For example, let the developer decide naming at 70%, but have a sign-off step that always asks you.

### 🛠️ Real tools, inside a sandbox

Workflow agents can read and write files, **run terminal commands** (install packages, git, builds, scripts) and **run your test suite**, so the Developer and Tester can check their own work instead of guessing.

Every agent is yours to shape: its role, personality, instructions, model and skills.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/agent-setup-dark.png">
  <img src="docs/screenshots/agent-setup-light.png" alt="Editing the Senior Developer agent: its instructions and the skills it can use, including Run tests and Run commands" width="880">
</picture><br><sub>Setting up an agent: instructions and skills, from reading files to running commands.</sub>
</p>

### 🔁 Built for long-running work

- **Picks up where it left off.** Progress is saved after every action. Pause a task, or quit Atlas or restart your Mac mid-task, and **Resume** carries on from exactly where it stopped.
- **Rides out outages.** Timeouts, rate limits and overloaded servers are retried automatically with backoff.
- **Designed for small models too.** Big tasks are split into short planned steps, and long documents are written a section at a time, so no single reply has to hold a whole spec. That keeps local models with limited context useful.
- **Always ends with a report** covering what was done, files changed, assumptions made and anything left.

### 🧠 Your models, your choice

Run fully local with **Ollama**, or plug in **Anthropic Claude**, **OpenAI** or **Google Gemini**, and mix them: a strong model for the Architect, a fast cheap one for routine work. Atlas loads and unloads local models to fit your Mac's memory, and API keys are kept in the macOS Keychain.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/model-settings-dark.png">
  <img src="docs/screenshots/model-settings-light.png" alt="Model settings: a chat model and a default model for background agents, with Ollama, Google Gemini, OpenAI and Anthropic Claude as providers" width="880">
</picture><br><sub>Choose a model for chat and a default for agents, from any connected provider.</sub>
</p>

### 🎙️ An assistant you can talk to

Atlas is also a hands-free voice assistant: "Atlas, get the team to add CSV export to the reports app", then "how's the team getting on?" It speaks results when agents finish, works from your phone over Tailscale (including voice), sends Mac and phone notifications, and keeps searchable conversation history. Beyond development, it handles files, notes, reminders, timers and everyday questions.

## Safe by design

Autonomous agents are only useful if you can trust what they can touch.

- **Opt-in folders.** Agents can't see anything until you share a folder, and you choose read-only or read & write for each.
- **Sandboxed commands.** Commands and tests run inside the macOS sandbox. They can only change files in read & write folders, can't read the rest of your home folder (`~/.ssh`, your documents and Atlas's own data are out of reach), and run with API keys and tokens removed from their environment.
- **No deleting through file tools.** Atlas's file tools can't delete anything, and every overwrite is backed up first.
- **You stay in the loop** on decisions below the confidence bar you choose.

Be aware that commands *can* change or delete files inside a read & write folder, and they have network access so they can install packages. Share projects that are under version control.

## Who it's for

- **Solo developers and indie makers** who want a team's process (specs, design, review, tests) without the team.
- **Tech leads** who want a first pass at the requirements, architecture and tests for a feature before the team picks it up.
- **Small teams** who want structured, reviewable output rather than chat transcripts: every artifact lands in the repo, in a predictable place.
- **Privacy-conscious developers** who need their code to stay on their machine: use local models only, and nothing leaves the Mac.

## Quick start

**Download:** get `Atlas-…-macos-arm64.zip` from the [latest release](https://github.com/bonejon/atlas/releases/latest) (Apple Silicon Macs), unzip it and move Atlas to Applications. The first time, right-click it and choose **Open**, as it isn't notarised by Apple yet. You'll also need [Ollama](https://ollama.com) with a model (`ollama pull qwen3:8b`), or a cloud API key.

**Or run it from source:**

```bash
# 1. Install Ollama (https://ollama.com), then pull a model that's good at tool calling
ollama pull qwen3:8b

# 2. Install Atlas (Python 3.12)
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 3. Run it
python atlas.py --gui
```

Then open **Settings → Folders** and share a project folder as read & write. Start the built-in team from **Agents → Tasks → Whole product team**, or design your own in **Agents → Workflows**. For the Mac app, voice set-up, cloud models, phone access and every setting, see the **[setup guide](SETUP.md)**.

## Good to know

- **Built for macOS.** Sandboxed commands, Keychain storage and notifications need a Mac. The chat and voice assistant also run on Windows and Linux.
- **Single user.** Atlas runs on one Mac for one person. Teams share what it produces through their repo.
- **Quality follows the model.** Larger and cloud models produce noticeably better specs and code than small local ones. Agents' confidence is their own estimate, so check their recorded decisions early on and adjust the threshold.
- **Cloud models see what their tools read.** With a cloud model, the files an agent reads are sent to that provider. Local models keep everything on the Mac.

## Under the hood

Python · FastAPI + WebSockets · SQLite · Ollama and OpenAI-compatible APIs · Anthropic SDK · faster-whisper · macOS `sandbox-exec` · plain JavaScript and CSS, with no build step. Details in [SETUP.md](SETUP.md#technology).

## Licence and contributing

Atlas is open source under the [MIT License](LICENSE). Bug reports, ideas and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).
