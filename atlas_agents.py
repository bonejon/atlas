"""
Background agents: long-running tasks done by specialised helpers.

  Agents  ~/.atlas/agents/<id>.json   name, role, personality, instructions, skills
  Tasks   ~/.atlas/tasks/<id>.json    request, status, step-by-step log, result

Each agent only gets the tools its skills allow, and file tools are still limited
to the folders you've shared (see atlas_files.py). Agents work on their own:
nobody answers questions mid-task, so they make sensible assumptions and report
them at the end.

Small local models have limited memory (context), so long tasks are kept
lean: older tool results are shortened, and agents keep a running list of
findings with save_progress, which always stays in view.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import queue
import re
import secrets
import threading
import time
from pathlib import Path

import atlas_models
import atlas_storage

DATA_DIR = Path(os.getenv("ATLAS_HOME", Path.home() / ".atlas"))
AGENTS_DIR = DATA_DIR / "agents"
WORKFLOWS_DIR = DATA_DIR / "workflows"
CONCURRENCY = int(os.getenv("ATLAS_AGENT_CONCURRENCY", "1"))
TASK_RETENTION_DAYS = int(os.getenv("ATLAS_HISTORY_DAYS", "90"))
KEEP_RECENT_MESSAGES = 12      # full detail kept for the latest steps
OLD_RESULT_CHARS = 500         # older tool results are cut down to this
MAX_REVISIONS = 2              # max times a single agent can be asked to revise per run
MAX_STEPS_LIMIT = 500          # most steps an agent can be given
# In a workflow every agent gets these skills, whatever its own settings, so the team can work
# on its own. They only work inside the shared folders. (Notes live outside them, and web search
# and opening files only pop things up on screen, so those stay as each agent has them.)
WORKFLOW_SKILLS = ["read_files", "write_files", "run_tests", "run_commands", "clock"]
WORKFLOW_MIN_STEPS = int(os.getenv("ATLAS_WORKFLOW_MIN_STEPS", "150"))
RETRY_DELAYS = (5, 15, 45, 90, 180)  # seconds between attempts when the AI service has a hiccup
SETTINGS_FILE = DATA_DIR / "settings.json"
DEFAULT_DECIDE_CONFIDENCE = 80  # % at or above which an agent makes the call itself


def decide_threshold() -> int:
    """Confidence (0-100) an agent needs to decide without asking. Settings key
    'agent_decide_confidence'; 101 means always ask, 0 means never ask."""
    try:
        value = json.loads(SETTINGS_FILE.read_text()).get("agent_decide_confidence")
    except (OSError, ValueError, AttributeError):
        value = None
    try:
        return max(0, min(101, int(value if value is not None else
                                   os.getenv("ATLAS_DECIDE_CONFIDENCE", DEFAULT_DECIDE_CONFIDENCE))))
    except (TypeError, ValueError):
        return DEFAULT_DECIDE_CONFIDENCE
# Longest single reply from an agent (tokens). Hidden "thinking" counts towards it, and so
# does the text of a file it writes in one go, so it needs to be generous.
MAX_REPLY_TOKENS = int(os.getenv("ATLAS_AGENT_MAX_TOKENS", "8192"))
CUT_OFF_HINT = ("Your last reply was cut off because it was too long, so nothing was saved. "
                "For long documents use write_document: give a title and an outline of sections, "
                "and each section is written separately. Keep each reply short.")
MAX_PLAN_STEPS = 6
DOC_MAX_SECTIONS = 14
SOURCE_CHARS = 4000            # total excerpt of source files shown when writing each section

WRITE_DOCUMENT_TOOL = {"type": "function", "function": {
    "name": "write_document",
    "description": ("Write a long document (anything over a page) without it getting cut off: give "
                    "the file path, a title and an outline, and each section is written separately "
                    "and added to the file. Put the decisions and facts the document must contain "
                    "in 'facts'. Use write_file only for short files."),
    "parameters": {"type": "object", "properties": {
        "path": {"type": "string", "description": "file to create, e.g. docs/4-architecture/app-architecture.md"},
        "title": {"type": "string"},
        "sections": {"type": "array", "description": "the outline, in order", "items": {
            "type": "object", "properties": {
                "heading": {"type": "string"},
                "covers": {"type": "string", "description": "what this section must say"}},
            "required": ["heading", "covers"]}},
        "facts": {"type": "string", "description": "key facts, decisions and names the document must use"},
        "sources": {"type": "array", "items": {"type": "string"},
                    "description": "files to draw on (up to 4), e.g. the requirements document"}},
        "required": ["path", "title", "sections"]}}}

SKILLS = {
    "read_files": {"label": "Read files",
                   "desc": "List, search and read files in shared folders",
                   "tools": ["list_shared_folders", "list_files", "search_files", "read_file"]},
    "write_files": {"label": "Write files",
                    "desc": "Create, edit, move and rename files in read & write folders (never delete)",
                    "tools": ["write_file", "make_folder", "move_file"]},
    "open_files": {"label": "Open files", "desc": "Open files in their apps on your Mac",
                   "tools": ["open_file"]},
    "notes": {"label": "Notes", "desc": "Read and add to your notes",
              "tools": ["add_note", "read_notes"]},
    "clock": {"label": "Date & time", "desc": "Know today's date and the time",
              "tools": ["get_datetime"]},
    "run_tests": {"label": "Run tests",
                  "desc": "Run the project's automated tests (pytest, npm test, go test…) in a "
                          "read & write folder. Tests are code, so only give this to agents you trust",
                  "tools": ["run_tests"]},
    "run_commands": {"label": "Run commands",
                     "desc": "Run terminal commands (install packages, git, build, run the app) in "
                             "read & write folders. Sandboxed to the folders you share",
                     "tools": ["run_command"]},
    "web": {"label": "Web search",
            "desc": "Search the web for information",
            "tools": ["web_search"]},
    "agents": {"label": "Agent tasks",
               "desc": "Start, monitor, pause, resume and cancel background agent tasks",
               "tools": ["list_agents", "start_agent_task", "agent_task_status",
                         "cancel_agent_task", "pause_agent_task", "resume_agent_task"]},
    "workflows": {"label": "Team workflows",
                  "desc": "Run multi-agent team workflows (product owner → developer → tester, etc.)",
                  "tools": ["start_team_task"]},
}

# --------------------------------------------------------------------------- #
# The product team: where each role keeps its work, so they can build on each other
# --------------------------------------------------------------------------- #
TEAM_ORDER = ["product-owner", "business-analyst", "ux-designer", "technical-architect",
              "senior-developer", "reviewer", "tester"]
TEAM_CONVENTIONS = """
Team workspace (shared with the other team agents: Product Owner, Business Analyst, UX Designer, Technical Architect, Senior Developer, Reviewer, Tester):
- Work inside the project folder named in the task. If none is named, create one named after the feature inside the first read & write shared folder.
- Keep work in these places (create folders as needed):
  docs/1-product/        Product Owner: feature briefs
  docs/2-requirements/   Business Analyst: requirements
  docs/3-design/         UX Designer: user journeys and screens
  docs/4-architecture/   Technical Architect: platform, frameworks, structure and code patterns
  src/  (or the project's existing code layout)   Senior Developer: code
  docs/5-review/         Reviewer: code reviews
  tests/                 Tester: automated tests
  docs/6-testing/        Tester: test reports
- Before starting, read what the earlier roles produced (list_files on docs/, then read the relevant files). Refer to requirements by their IDs (e.g. FR-3).
- Name files after the feature, e.g. 'docs/2-requirements/password-reset.md'. Never overwrite another role's documents.""".strip()

DEFAULT_AGENTS = [
    {
        "id": "archivist", "name": "Archivist",
        "role": "Organises and tidies folders",
        "personality": "Methodical, tidy and cautious. Prefers clear, consistent names.",
        "instructions": (
            "First survey the folder(s) with list_files before changing anything. Work out a "
            "simple, sensible structure (e.g. by type, project or year), then create folders and "
            "move or rename files consistently. Never overwrite an existing file. When done, write "
            "a short 'Organisation log.md' in the top folder listing what moved where."),
        "skills": ["read_files", "write_files", "clock"], "think": False, "max_steps": 40,
    },
    {
        "id": "analyst", "name": "Analyst",
        "role": "Reads documents and produces summaries and reports",
        "personality": "Precise, evidence-based and concise. Separates facts from opinions.",
        "instructions": (
            "Find the relevant files (search_files, list_files), read them properly (use "
            "start_line to page through long files) and record key facts with save_progress as "
            "you go. Then write a clear report in Markdown to a read & write folder, named after "
            "the topic (e.g. 'Boiler quotes - summary.md'). If no folder is writable, put the "
            "report in your final summary instead."),
        "skills": ["read_files", "write_files", "clock"], "think": False, "max_steps": 40,
    },
    {
        "id": "writer", "name": "Writer",
        "role": "Drafts letters, documents and plans",
        "personality": "Clear, warm and well organised. Writes in British English.",
        "instructions": (
            "Gather any context you need from the user's files first. Then write the draft as a "
            "Markdown or text file in a read & write folder, with a sensible file name. Keep it "
            "ready to use: proper structure, no placeholders unless information is genuinely "
            "missing (mark those clearly with [brackets])."),
        "skills": ["read_files", "write_files", "notes", "clock"], "think": False, "max_steps": 30,
    },
    {
        "id": "proofreader", "name": "Proofreader",
        "role": "Checks files for mistakes and problems (read-only)",
        "personality": "Thorough and constructive. Points out problems plainly, most important first.",
        "instructions": (
            "Read the files you're asked to check. Look for errors, inconsistencies, missing "
            "information, outdated details and anything that looks wrong. You can't change files: "
            "report your findings, most important first, in your final summary."),
        "skills": ["read_files", "clock"], "think": False, "max_steps": 30,
    },
]

TEAM_AGENTS = [
    {
        "id": "product-owner", "name": "Product Owner",
        "role": "Identifies and researches features",
        "personality": "Customer-focused, decisive and pragmatic. Thinks in user outcomes and value, not solutions.",
        "instructions": (
            "Understand the product first: read what exists in the project (README, notes, feedback, "
            "existing docs and code). Identify the user problem behind the request and research it "
            "from the available material. Define the feature(s): who it's for, the problem, the "
            "value, user stories ('As a … I want … so that …'), what's in and out of scope, "
            "high-level acceptance criteria, success measures, and a MoSCoW priority. Record "
            "assumptions and open questions. Save a feature brief in docs/1-product/.\n\n"
            + TEAM_CONVENTIONS),
        "skills": ["read_files", "write_files", "notes", "clock"], "think": False, "max_steps": 40,
    },
    {
        "id": "business-analyst", "name": "Business Analyst",
        "role": "Turns features into technical requirements",
        "personality": "Precise, structured and thorough. Removes ambiguity; every requirement is testable.",
        "instructions": (
            "Read the Product Owner's feature brief. Turn it into a requirements specification: "
            "numbered functional requirements (FR-1, FR-2…), non-functional requirements (NFR-1…: "
            "performance, security, accessibility…), business rules, data (entities, fields, "
            "validation), integrations, error and edge cases, and acceptance criteria for each "
            "requirement in Given/When/Then form. List assumptions and open questions. Save it in "
            "docs/2-requirements/.\n\n" + TEAM_CONVENTIONS),
        "skills": ["read_files", "write_files", "clock"], "think": False, "max_steps": 40,
    },
    {
        "id": "ux-designer", "name": "UX Designer",
        "role": "Defines user journeys and functional screens",
        "personality": "Empathetic and practical. Designs for clarity, accessibility and the unhappy paths too.",
        "instructions": (
            "Read the feature brief and requirements. Define the user journeys step by step, "
            "including errors, empty states and edge cases. List every screen; for each one give "
            "its purpose, a simple text wireframe, the components, fields with validation and "
            "messages, actions and where they lead, and its states (loading, empty, error, "
            "success). Note accessibility needs. Map screens and steps to requirement IDs. Save "
            "it in docs/3-design/.\n\n" + TEAM_CONVENTIONS),
        "skills": ["read_files", "write_files", "clock"], "think": False, "max_steps": 40,
    },
    {
        "id": "technical-architect", "name": "Technical Architect",
        "role": "Chooses platforms and frameworks and designs code implementation patterns",
        "personality": ("Pragmatic and experienced. Prefers proven, well-supported technology and simple "
                        "designs over novelty; explains trade-offs plainly."),
        "instructions": (
            "Read the feature brief, requirements (especially non-functional ones), the UX designs, and "
            "the existing project: look for package.json, requirements.txt, pyproject.toml, go.mod, "
            "Cargo.toml, *.csproj, existing folders and code, to learn the current stack. Respect what's "
            "already there: only change platform or framework for a strong, stated reason.\n"
            "Write the architecture in docs/4-architecture/<feature>-architecture.md:\n"
            "1. Context and constraints: key requirements and NFRs that drive the design.\n"
            "2. Technology decisions as numbered ADRs (ADR-1, ADR-2…): platform/runtime, language, "
            "frameworks and libraries, data storage, hosting/deployment. For each: options considered, "
            "pros and cons, the decision and why. Choose mature, widely used, well-documented options "
            "with active maintenance. Give versions as of your knowledge and note they should be "
            "checked for the latest stable release.\n"
            "3. Structure: components/modules and their responsibilities, a simple diagram (Mermaid or "
            "text), and the folder layout the developer should create.\n"
            "4. Implementation patterns the developer must follow, with a short code sketch for each: "
            "layering and dependency direction, how to structure features, data access (e.g. "
            "repository), validation, error handling, logging, configuration and secrets, state "
            "management for UI, and API conventions if any.\n"
            "5. Coding conventions: naming, formatting/linting tools, file size and function size.\n"
            "6. Testing strategy: what's unit vs integration vs end-to-end, which test frameworks, where "
            "tests live, and how to run them (exact commands).\n"
            "7. Security and privacy considerations.\n"
            "8. Traceability: which component implements each requirement ID.\n"
            "9. Risks, open questions and assumptions.\n"
            "Do not write the application code yourself: design it so the Senior Developer can.\n\n"
            + TEAM_CONVENTIONS),
        "skills": ["read_files", "write_files", "clock"], "think": True, "max_steps": 50,
    },
    {
        "id": "senior-developer", "name": "Senior Developer",
        "role": "Implements the technical requirements following the designs",
        "personality": "Experienced, pragmatic and tidy. Writes simple, readable, well-structured code.",
        "instructions": (
            "Read the requirements, the designs and the Technical Architect's architecture in "
            "docs/4-architecture, then the existing code. Use the platform, frameworks, folder "
            "layout, implementation patterns and coding conventions the architecture sets out; if "
            "you must deviate, record what and why in your implementation notes. If there is no "
            "architecture, follow the project's existing stack, or choose a simple, well-known one "
            "and say why. Implement the "
            "requirements in small, clean modules with clear names and brief comments that "
            "reference requirement IDs. Handle the errors and edge cases in the requirements. "
            "Read a file before changing it (use overwrite only for files you're updating). Keep "
            "a README section on how to run it. If you can run tests, run them before finishing. "
            "Write docs/implementation-notes.md: each requirement ID and how/where it's "
            "implemented, plus anything not done.\n\n" + TEAM_CONVENTIONS),
        "skills": ["read_files", "write_files", "run_tests", "clock"], "think": True, "max_steps": 80,
    },
    {
        "id": "reviewer", "name": "Reviewer",
        "role": "Reviews the developer's work against the requirements and designs",
        "personality": "Rigorous, fair and constructive. Explains why something matters and how to fix it.",
        "instructions": (
            "Read the requirements, the designs, the architecture (docs/4-architecture), the "
            "implementation notes and the code. Do not change the code: your output is a review. "
            "Produce a traceability table (requirement ID → where implemented → Done / Partial / "
            "Missing), check the screens and journeys match the designs, check the code follows the "
            "architecture's structure, patterns and conventions, and look for bugs, unhandled errors "
            "and edge cases, security "
            "issues, and readability or maintainability problems. Give each finding a severity "
            "(Blocker / Major / Minor), the file and line, and a suggested fix. End with a verdict: "
            "Approved, or Changes required. Save it in docs/5-review/.\n\n" + TEAM_CONVENTIONS),
        "skills": ["read_files", "write_files", "clock"], "think": True, "max_steps": 50,
    },
    {
        "id": "tester", "name": "Tester",
        "role": "Builds tests, especially regression tests, to prove features work",
        "personality": "Sceptical and methodical. Assumes nothing works until a test proves it.",
        "instructions": (
            "Read the requirements (especially the acceptance criteria), the designs, the "
            "architecture's testing strategy (docs/4-architecture) and the code. Write automated "
            "tests in tests/ using the frameworks and commands the architecture specifies (if none: "
            "pytest for Python, node --test for JavaScript). Cover every acceptance criterion, the edge "
            "and error cases, and regression tests for existing behaviour that must keep working. "
            "Name tests after requirement IDs (e.g. test_fr3_rejects_expired_link). Run the tests. "
            "Don't change the application code to make tests pass: report failures as bugs. Save "
            "a test report in docs/6-testing/: each requirement → tests → pass/fail, bugs found "
            "with steps to reproduce, and anything not testable automatically.\n\n"
            + TEAM_CONVENTIONS),
        "skills": ["read_files", "write_files", "run_tests", "clock"], "think": False, "max_steps": 80,
    },
]
SEED_VERSION = 3
OLD_REVIEWER_ROLE = "Checks files for mistakes and problems (read-only)"

# The team as first shipped (v2), so unedited agents can be upgraded safely in v3
V2_BODIES = {'product-owner': "Understand the product first: read what exists in the project (README, notes, feedback, existing docs and code). Identify the user problem behind the request and research it from the available material. Define the feature(s): who it's for, the problem, the value, user stories ('As a … I want … so that …'), what's in and out of scope, high-level acceptance criteria, success measures, and a MoSCoW priority. Record assumptions and open questions. Save a feature brief in docs/1-product/.", 'business-analyst': "Read the Product Owner's feature brief. Turn it into a requirements specification: numbered functional requirements (FR-1, FR-2…), non-functional requirements (NFR-1…: performance, security, accessibility…), business rules, data (entities, fields, validation), integrations, error and edge cases, and acceptance criteria for each requirement in Given/When/Then form. List assumptions and open questions. Save it in docs/2-requirements/.", 'ux-designer': 'Read the feature brief and requirements. Define the user journeys step by step, including errors, empty states and edge cases. List every screen; for each one give its purpose, a simple text wireframe, the components, fields with validation and messages, actions and where they lead, and its states (loading, empty, error, success). Note accessibility needs. Map screens and steps to requirement IDs. Save it in docs/3-design/.', 'senior-developer': "Read the requirements and designs, then the existing code. Follow the project's existing language, structure and conventions; if there is no code yet, choose a simple, well-known stack, say why, and keep dependencies to a minimum. Implement the requirements in small, clean modules with clear names and brief comments that reference requirement IDs. Handle the errors and edge cases in the requirements. Read a file before changing it (use overwrite only for files you're updating). Keep a README section on how to run it. If you can run tests, run them before finishing. Write docs/implementation-notes.md: each requirement ID and how/where it's implemented, plus anything not done.", 'reviewer': 'Read the requirements, the designs, the implementation notes and the code. Do not change the code: your output is a review. Produce a traceability table (requirement ID → where implemented → Done / Partial / Missing), check the screens and journeys match the designs, and look for bugs, unhandled errors and edge cases, security issues, and readability or maintainability problems. Give each finding a severity (Blocker / Major / Minor), the file and line, and a suggested fix. End with a verdict: Approved, or Changes required. Save it in docs/4-review/.', 'tester': "Read the requirements (especially the acceptance criteria), the designs and the code. Write automated tests in tests/ using the project's test framework (if none: pytest for Python, node --test for JavaScript). Cover every acceptance criterion, the edge and error cases, and regression tests for existing behaviour that must keep working. Name tests after requirement IDs (e.g. test_fr3_rejects_expired_link). Run the tests. Don't change the application code to make tests pass: report failures as bugs. Save a test report in docs/5-testing/: each requirement → tests → pass/fail, bugs found with steps to reproduce, and anything not testable automatically."}
V2_CONVENTIONS = "Team workspace (shared with the other team agents: Product Owner, Business Analyst, UX Designer, Senior Developer, Reviewer, Tester):\n- Work inside the project folder named in the task. If none is named, create one named after the feature inside the first read & write shared folder.\n- Keep work in these places (create folders as needed):\n  docs/1-product/        Product Owner: feature briefs\n  docs/2-requirements/   Business Analyst: requirements\n  docs/3-design/         UX Designer: user journeys and screens\n  src/  (or the project's existing code layout)   Senior Developer: code\n  docs/4-review/         Reviewer: code reviews\n  tests/                 Tester: automated tests\n  docs/5-testing/        Tester: test reports\n- Before starting, read what the earlier roles produced (list_files on docs/, then read the relevant files). Refer to requirements by their IDs (e.g. FR-3).\n- Name files after the feature, e.g. 'docs/2-requirements/password-reset.md'. Never overwrite another role's documents."

AGENT_TOOLS = [
    {"type": "function", "function": {
        "name": "save_progress",
        "description": ("Record an important finding or progress note. Saved notes always stay "
                        "in your memory, even when older tool results are shortened."),
        "parameters": {"type": "object", "properties": {"note": {"type": "string"}},
                       "required": ["note"]}}},
    {"type": "function", "function": {
        "name": "ask_user",
        "description": ("Use this when you face a decision you can't settle from the files, the "
                        "task or common sense: a choice only the user can make, missing "
                        "credentials, or an ambiguity that would cause the wrong outcome if you "
                        "guessed wrong. Always give the decision you would make yourself and an "
                        "honest confidence that it is what the user wants. If your confidence is "
                        "high enough, you go ahead with your decision straight away (record it as "
                        "an assumption in your report); otherwise the task pauses and the user is "
                        "asked. Do not use it for things you can figure out yourself."),
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string", "description": "The question, as the user would see it."},
            "proposed_decision": {"type": "string",
                                  "description": "What you would decide, and in a few words why."},
            "confidence": {"type": "integer", "minimum": 0, "maximum": 100,
                           "description": "0-100: how sure you are the user would choose the "
                                          "same. Be honest: 50 means a coin toss; above 90 means "
                                          "the files or task practically say so."}},
            "required": ["question", "proposed_decision", "confidence"]}}},
    {"type": "function", "function": {
        "name": "request_revision",
        "description": ("Send work back to an earlier agent in the team workflow for revision or "
                        "clarification. Only use in a team run when you have a specific gap — "
                        "missing requirements, contradictory designs, unanswered edge-cases — that "
                        "you cannot resolve yourself. The named agent will re-do their work with "
                        "your feedback, then the chain continues forward again from that point."),
        "parameters": {"type": "object", "properties": {
            "to": {"type": "string",
                   "description": "Agent ID of the earlier agent to send back to "
                                  "(e.g. 'business-analyst', 'ux-designer')."},
            "reason": {"type": "string",
                       "description": "What is unclear or missing. Be specific: quote the "
                                      "requirement or design element, describe the gap, and "
                                      "say what you need in order to continue."}},
        "required": ["to", "reason"]}}},
    {"type": "function", "function": {
        "name": "finish",
        "description": ("Call this when the task is complete (or can't be completed). summary: "
                        "a short report for the user: what you did, the results, files created "
                        "or changed, assumptions, and anything you couldn't do."),
        "parameters": {"type": "object", "properties": {"summary": {"type": "string"}},
                       "required": ["summary"]}}},
]


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:40] or secrets.token_hex(3)


def _safe_id(x: str) -> str:
    if not x or not all(c.isalnum() or c == "-" for c in x):
        raise ValueError("bad id")
    return x


def _transient(e: Exception) -> bool:
    """A passing problem worth retrying (not a mistake in the request itself)."""
    for obj in (e, getattr(e, "response", None)):
        code = getattr(obj, "status_code", None) or getattr(obj, "status", None)
        if isinstance(code, int):
            return code in (408, 409, 425, 429) or code >= 500
    name = type(e).__name__
    return any(w in name for w in ("Timeout", "Connection", "Connect", "Overloaded", "RateLimit",
                                   "InternalServer", "ServiceUnavailable", "RemoteProtocol",
                                   "ReadError", "APIConnection"))


# --------------------------------------------------------------------------- #
# Agent profiles
# --------------------------------------------------------------------------- #
def _clean_agent(a: dict) -> dict:
    skills = [s for s in a.get("skills", []) if s in SKILLS]
    return {
        "id": a["id"],
        "name": str(a.get("name", "Agent")).strip()[:40] or "Agent",
        "role": str(a.get("role", "")).strip()[:200],
        "personality": str(a.get("personality", "")).strip()[:500],
        "instructions": str(a.get("instructions", "")).strip()[:4000],
        "skills": skills,
        "think": bool(a.get("think", False)),
        "plan": bool(a.get("plan", True)),   # split tasks into small steps first
        "max_steps": max(5, min(MAX_STEPS_LIMIT, int(a.get("max_steps", 30) or 30))),
        "model": str(a.get("model", "") or "").strip()[:120],   # '' = the agents' default
    }


def _seed():
    """Add the built-in agents once, and new built-ins added in later versions."""
    marker = AGENTS_DIR / ".seeded"
    try:
        version = int(marker.read_text().strip())
    except (FileNotFoundError, ValueError):
        version = 0
    if version >= SEED_VERSION:
        return
    if version < 1:
        for a in DEFAULT_AGENTS:
            save_agent(a)
    if version < 2:
        old = AGENTS_DIR / "reviewer.json"
        if old.exists():  # the old general "Reviewer" becomes "Proofreader"
            try:
                data = json.loads(old.read_text())
            except json.JSONDecodeError:
                data = {}
            if data.get("role") == OLD_REVIEWER_ROLE:
                old.unlink()
                if not (AGENTS_DIR / "proofreader.json").exists():
                    save_agent(dict(data, id="proofreader", name="Proofreader"))
        for a in TEAM_AGENTS:
            if not (AGENTS_DIR / f"{a['id']}.json").exists():
                save_agent(a)
    if version == 2:
        _upgrade_team_v3()
    marker.write_text(str(SEED_VERSION))


def _upgrade_team_v3():
    """v3 adds the Technical Architect and renumbers the review/testing folders. Agents
    you haven't edited are updated; edited ones get just the new folder layout (if their
    layout section is untouched) and are otherwise left exactly as you made them."""
    new = {a["id"]: a for a in TEAM_AGENTS}
    for agent_id, body in V2_BODIES.items():
        path = AGENTS_DIR / f"{agent_id}.json"
        if not path.exists():
            continue
        try:
            saved = json.loads(path.read_text())
        except json.JSONDecodeError:
            continue
        instr = saved.get("instructions", "")
        if instr == body + "\n\n" + V2_CONVENTIONS:
            saved["instructions"] = new[agent_id]["instructions"]   # untouched: take the new version
        elif instr.endswith(V2_CONVENTIONS):
            saved["instructions"] = instr[: -len(V2_CONVENTIONS)] + TEAM_CONVENTIONS
        else:
            continue
        save_agent(saved)
    if not (AGENTS_DIR / "technical-architect.json").exists():
        save_agent(new["technical-architect"])


def list_agents() -> list[dict]:
    AGENTS_DIR.mkdir(parents=True, exist_ok=True)
    _seed()
    out = []
    for p in sorted(AGENTS_DIR.glob("*.json")):
        try:
            out.append(_clean_agent(json.loads(p.read_text())))
        except (json.JSONDecodeError, KeyError, ValueError):
            pass
    return out


def get_agent(ref: str) -> dict | None:
    """Find an agent by id or (fuzzy) name, e.g. 'the analyst'."""
    ref_l = re.sub(r"^(the|my)\s+", "", (ref or "").lower().strip())
    agents = list_agents()
    for a in agents:
        if ref_l in (a["id"], a["name"].lower()):
            return a
    for a in agents:
        if ref_l and (ref_l in a["name"].lower() or a["name"].lower() in ref_l):
            return a
    return None


def save_agent(agent: dict) -> dict:
    AGENTS_DIR.mkdir(parents=True, exist_ok=True)
    agent = dict(agent)
    if not agent.get("id"):
        base, n = _slug(agent.get("name", "agent")), 1
        agent["id"] = base
        while (AGENTS_DIR / f"{agent['id']}.json").exists():
            n += 1
            agent["id"] = f"{base}-{n}"
    agent["id"] = _safe_id(agent["id"])
    clean = _clean_agent(agent)
    (AGENTS_DIR / f"{clean['id']}.json").write_text(json.dumps(clean, indent=2, ensure_ascii=False))
    return clean


def delete_agent(agent_id: str) -> bool:
    p = AGENTS_DIR / f"{_safe_id(agent_id)}.json"
    if p.exists():
        p.unlink()
        return True
    return False


# --------------------------------------------------------------------------- #
# Workflows
# --------------------------------------------------------------------------- #
def clean_step(s) -> dict | None:
    """One workflow step: {"agent": id, "confidence": 0-101 or None (use the default),
    "send_back": agent ids it may return work to, or None (any earlier step)}.
    Older workflows saved a plain agent id; that still works."""
    if isinstance(s, str):
        s = {"agent": s}
    if not isinstance(s, dict) or not str(s.get("agent", "")).strip():
        return None
    conf = s.get("confidence")
    try:
        conf = None if conf in (None, "") else max(0, min(101, int(conf)))
    except (TypeError, ValueError):
        conf = None
    back = s.get("send_back")
    back = None if back is None else [str(x) for x in back if str(x).strip()]
    return {"agent": str(s["agent"]).strip(), "confidence": conf, "send_back": back}


def clean_steps(steps) -> list[dict]:
    return [c for c in (clean_step(s) for s in (steps or [])) if c]


def list_workflows() -> list[dict]:
    WORKFLOWS_DIR.mkdir(parents=True, exist_ok=True)
    result = []
    for p in sorted(WORKFLOWS_DIR.glob("*.json")):
        try:
            wf = json.loads(p.read_text())
            wf["steps"] = clean_steps(wf.get("steps"))
            result.append(wf)
        except Exception:
            pass
    return result


def save_workflow(wf: dict) -> dict:
    WORKFLOWS_DIR.mkdir(parents=True, exist_ok=True)
    wf = dict(wf)
    if not wf.get("id"):
        base, n = _slug(wf.get("name", "workflow")), 1
        wf["id"] = base
        while (WORKFLOWS_DIR / f"{wf['id']}.json").exists():
            n += 1
            wf["id"] = f"{base}-{n}"
    wf["id"] = _safe_id(wf["id"])
    clean = {
        "id": wf["id"],
        "name": str(wf.get("name", "Workflow")).strip()[:60],
        "description": str(wf.get("description", "")).strip()[:300],
        "steps": clean_steps(wf.get("steps")),
    }
    (WORKFLOWS_DIR / f"{clean['id']}.json").write_text(json.dumps(clean, indent=2, ensure_ascii=False))
    return clean


def delete_workflow(wf_id: str) -> bool:
    p = WORKFLOWS_DIR / f"{_safe_id(wf_id)}.json"
    if p.exists():
        p.unlink()
        return True
    return False


# --------------------------------------------------------------------------- #
# Text-based tool call parser (for models that emit JSON instead of tool_calls)
# --------------------------------------------------------------------------- #
class _TextCall:
    """Wraps a JSON-embedded tool call so the loop can dispatch it like a real one."""
    class _Fn:
        def __init__(self, name: str, args: dict):
            self.name = name
            self.arguments = json.dumps(args, ensure_ascii=False)
    def __init__(self, idx: int, name: str, args: dict):
        self.id = f"tc_{idx}"
        self.function = self._Fn(name, args)


def _parse_text_calls(text: str) -> list:
    """Extract tool calls a model embedded as JSON in its reply text.

    Uses a stack-based scanner so it handles nested objects correctly.
    Fenced ```json``` blocks are tried first; then bare top-level objects.
    Returns _TextCall objects ready for the agent loop to dispatch.
    """
    found, seen = [], set()

    def _try(raw: str):
        raw = raw.strip()
        if not raw or raw in seen:
            return
        seen.add(raw)
        try:
            obj = json.loads(raw)
            if isinstance(obj.get("name"), str) and isinstance(obj.get("arguments"), dict):
                found.append(_TextCall(len(found), obj["name"], obj["arguments"]))
        except (json.JSONDecodeError, AttributeError, TypeError):
            pass

    # 1. Fenced code blocks (``` or ```json)
    for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)\s*```", text):
        _try(m.group(1))

    if found:
        return found  # fenced blocks are authoritative; skip bare-object scan

    # 2. Stack scan for bare top-level JSON objects
    i = 0
    while i < len(text):
        if text[i] != '{':
            i += 1
            continue
        depth, j, in_str, esc = 0, i, False, False
        while j < len(text):
            ch = text[j]
            if esc:
                esc = False
            elif ch == '\\' and in_str:
                esc = True
            elif ch == '"':
                in_str = not in_str
            elif not in_str:
                if ch == '{':
                    depth += 1
                elif ch == '}':
                    depth -= 1
                    if depth == 0:
                        _try(text[i:j + 1])
                        i = j + 1
                        break
            j += 1
        else:
            i += 1  # no matching close brace — skip

    return found


# --------------------------------------------------------------------------- #
# Tasks
# --------------------------------------------------------------------------- #
class AgentManager:
    """Queues and runs agent tasks in background threads."""

    def __init__(self, models, model_for, tools_impl: dict, tools_schema: list,
                 folder_access, busy=None, on_event=None):
        self.models = models                        # atlas_models.Models
        self.model_for = model_for                  # callable(agent) → "provider/model"
        self.tl = threading.local()                 # the model of the task this thread runs
        self.tools_impl = tools_impl
        self.schema_by_name = {t["function"]["name"]: t for t in tools_schema}
        self.folder_access = folder_access          # callable → text describing shared folders
        self.busy = busy or (lambda: False)         # callable: True while the user is being answered
        self.on_event = on_event                    # callable(kind, task_summary)
        self.q: "queue.Queue[str]" = queue.Queue()
        self.cancelled: set[str] = set()
        self.paused: set[str] = set()      # asked to pause at the next safe point
        self._waiting: dict[str, queue.Queue] = {}  # task_id → reply queue
        self._db = atlas_storage.Storage.shared()
        self._recover()
        self._prune()
        for _ in range(max(1, CONCURRENCY)):
            threading.Thread(target=self._worker, daemon=True).start()

    # -- storage -------------------------------------------------------------
    def load(self, task_id: str) -> dict | None:
        return self._db.load_task(_safe_id(task_id))

    def _save(self, task: dict):
        self._db.save_task(task)

    @staticmethod
    def summary(task: dict) -> dict:
        steps = task.get("steps", [])
        notes = [s for s in steps if s["type"] == "progress"]
        plan = next((s for s in steps if s["type"] == "plan"), None)
        plan_len = len([ln for ln in plan["text"].splitlines() if ln.strip()]) if plan else 0
        plan_done = len([s for s in notes if re.match(r"Step \d+/\d+ done", s.get("text", ""))])
        chain = None
        if task.get("chain"):
            c = task["chain"]
            chain = {k: c.get(k) for k in ("run", "pos", "len", "brief")}
            chain["roles"] = [(get_agent(r) or {}).get("name", r) for r in c.get("roles", [])]
        return {k: task.get(k) for k in ("id", "agent_id", "agent_name", "request", "status",
                                          "created", "started", "finished", "result", "error")} | {
            "chain": chain,
            "steps": len([s for s in steps if s["type"] == "tool"]),
            "max_steps": (task.get("agent") or {}).get("max_steps", 30),
            "plan_len": plan_len, "plan_done": plan_done,
            "model": atlas_models.label(task.get("model", "")) if task.get("model") else "",
            "latest": (notes[-1]["text"] if notes else
                       (steps[-1].get("text", "") if steps else ""))[:200],
        }

    def list(self, limit: int = 100) -> list[dict]:
        return [self.summary(t) for t in self._db.list_tasks(limit)]

    def _recover(self):
        """Tasks that were running or waiting when the app quit are marked interrupted."""
        for t in self._db.list_tasks(500):
            if t.get("status") in ("queued", "running"):
                t["status"] = "interrupted"
                t["error"] = ("Atlas was closed while this was running. Resume to carry on "
                              + ("from where it got to." if t.get("checkpoint") else "(it will start again)."))
                self._db.save_task(t)

    def _prune(self):
        self._db.prune_tasks(TASK_RETENTION_DAYS)

    def _emit(self, kind: str, task: dict, **extra):
        if self.on_event:
            try:
                self.on_event(kind, self.summary(task), **extra)
            except Exception as e:  # noqa: BLE001  (never let the UI break a task)
                print(f"(agent event error: {e!r})")

    # -- public API ------------------------------------------------------------
    def start(self, agent_ref: str, request: str, chain: dict | None = None) -> dict:
        agent = get_agent(agent_ref)
        if not agent:
            raise ValueError(f"No agent called '{agent_ref}'. Available: "
                             + ", ".join(a["name"] for a in list_agents()))
        task = {
            "id": dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2),
            "agent_id": agent["id"], "agent_name": agent["name"], "agent": agent,
            "request": request.strip(), "status": "queued", "created": _now(),
            "model": self.model_for(agent),
            "started": None, "finished": None, "result": "", "error": "", "steps": [],
            "chain": chain,
        }
        self._save(task)
        self.q.put(task["id"])
        self._emit("queued", task)
        return self.summary(task)

    def start_team(self, brief: str, project_folder: str = "", roles: list | None = None) -> dict:
        """Run the product team in order; each step gets the earlier steps' results.
        roles: agent ids, or workflow steps ({agent, confidence, send_back})."""
        steps = [s for s in clean_steps(roles or TEAM_ORDER) if get_agent(s["agent"])]
        if not steps:
            raise ValueError("The team agents are missing. Add them in Agents.")
        roles = [s["agent"] for s in steps]
        chain = {"run": secrets.token_hex(3), "roles": roles, "pos": 1, "len": len(roles),
                 "steps": steps,
                 "brief": brief.strip(), "folder": project_folder.strip(), "history": []}
        return self.start(roles[0], self._chain_request(chain), chain)

    @staticmethod
    def step_settings(chain: dict | None, pos: int | None = None) -> dict:
        """The settings of a run's step (1-based; default: the current one)."""
        steps = (chain or {}).get("steps") or []
        pos = pos or (chain or {}).get("pos", 0)
        return steps[pos - 1] if 0 < pos <= len(steps) else {}

    @staticmethod
    def send_back_targets(chain: dict) -> list[str]:
        """Earlier agents the current step may send work back to."""
        earlier = list(dict.fromkeys(chain["roles"][:chain["pos"] - 1]))
        allowed = AgentManager.step_settings(chain).get("send_back")
        return earlier if allowed is None else [r for r in earlier if r in allowed]

    @staticmethod
    def _chain_request(chain: dict) -> str:
        current_id = chain["roles"][chain["pos"] - 1]
        role = get_agent(current_id)
        parts = [f"Team brief: {chain['brief']}"]
        if chain["folder"]:
            parts.append(f"Project folder: {chain['folder']}")
        parts.append(f"You are step {chain['pos']} of {chain['len']} in the team workflow "
                     f"({' → '.join(get_agent(r)['name'] for r in chain['roles'] if get_agent(r))}). "
                     f"Do your part as the {role['name']}.")
        targets = AgentManager.send_back_targets(chain)
        if chain["pos"] > 1:
            parts.append(("If earlier work has a gap you can't resolve yourself, you may use "
                          "request_revision to send it back to: "
                          + ", ".join(f"{(get_agent(r) or {}).get('name', r)} (id: {r})" for r in targets)
                          + ".") if targets else
                         "You can't send work back to earlier steps in this workflow: resolve gaps "
                         "yourself and note them in your report.")
        # If this agent was sent a revision request, surface it prominently
        revisions = [r for r in (chain.get("revisions") or []) if r.get("to") == current_id]
        if revisions:
            rev = revisions[-1]
            parts.append(f"REVISION REQUESTED by {rev['from']}:\n{rev['reason']}\n\n"
                         "Please revise your previous work to address the above. "
                         "Build on what you already produced rather than starting from scratch.")
        if chain["history"]:
            parts.append("What the earlier roles did:\n" + "\n".join(
                f"- {h['agent']}: {h['result'][:700]}" for h in chain["history"]))
        return "\n\n".join(parts)

    def pause(self, task_id: str) -> bool:
        """Running: stops at the next safe point (after the current action). Queued: held."""
        task = self.load(task_id)
        if not task or task["status"] not in ("queued", "running"):
            return False
        self.paused.add(task_id)
        if task["status"] == "queued":
            self.paused.discard(task_id)
            task.update(status="paused")
            self._save(task)
            self._emit("paused", task)
        return True

    def resume(self, task_id: str) -> bool:
        """Carry on a paused or interrupted task from its last checkpoint."""
        task = self.load(task_id)
        if not task or task["status"] not in ("paused", "interrupted"):
            if task and task["status"] == "running" and task_id in self.paused:
                self.paused.discard(task_id)  # changed our mind before it stopped
                return True
            return False
        self.paused.discard(task_id)
        self.cancelled.discard(task_id)
        task.update(status="queued", error="", finished=None)
        self._save(task)
        self.q.put(task_id)
        self._emit("queued", task)
        return True

    def cancel(self, task_id: str) -> bool:
        task = self.load(task_id)
        if task and task["status"] in ("paused", "interrupted"):
            task.update(status="cancelled", finished=_now())
            self._save(task)
            self._emit("cancelled", task)
            return True
        if not task or task["status"] not in ("queued", "running"):
            return False
        self.cancelled.add(task_id)
        if task["status"] == "queued":
            task.update(status="cancelled", finished=_now())
            self._save(task)
            self._emit("cancelled", task)
        return True

    def delete(self, task_id: str) -> bool:
        task = self.load(task_id)
        if not task or task["status"] in ("queued", "running"):
            return False
        return self._db.delete_task(task_id)

    def describe_for_assistant(self) -> str:
        running = [t for t in self.list(20) if t["status"] in ("queued", "running", "paused", "interrupted")]
        if not running:
            return ""
        return ("Background tasks (in progress, paused or interrupted): " + "; ".join(
            f"#{t['id'][-4:]} {t['agent_name']}: {t['request'][:60]} ({t['status']})" for t in running))

    # -- the agent loop ------------------------------------------------------------
    def _worker(self):
        while True:
            task_id = self.q.get()
            task = self.load(task_id)
            if not task or task["status"] != "queued" or task_id in self.cancelled:
                continue
            try:
                self._run(task)
            except Exception as e:  # noqa: BLE001
                task.update(status="failed", error=str(e), finished=_now())
                self._save(task)
                self._emit("failed", task)

    def _system_prompt(self, agent: dict, notes: list[str]) -> str:
        lines = [
            f"You are {agent['name']}, a background agent doing a long-running task for the user "
            "on their own computer.",
            f"Your role: {agent['role']}." if agent["role"] else "",
            f"Personality: {agent['personality']}" if agent["personality"] else "",
            agent["instructions"],
            "You work on your own: nobody will answer questions while you work, so make sensible "
            "assumptions and mention them at the end. Work step by step using your tools, and "
            "keep going until the task is done. Use save_progress to record important findings: "
            "older tool results get shortened to save memory, but saved notes always stay. "
            "When finished (or if it can't be done), call finish with a short report.",
            "Never invent file contents or results. If something fails, try another approach "
            "or report it.",
        ]
        if any(s in agent["skills"] for s in ("read_files", "write_files", "open_files")):
            lines.append(self.folder_access())
        if "write_files" in agent["skills"]:
            lines.append(
                "CRITICAL: Never put file contents, documents, code or reports in your reply "
                "text — they will be lost and not saved anywhere. You MUST call write_file or "
                "write_document to save anything to disk. Use write_file for short content and "
                "write_document for anything longer than a page (call it with an outline; each "
                "section is written separately so nothing gets cut off). Always report the saved "
                "file path(s) when you call finish."
            )
        lines.append(f"Today is {dt.date.today():%A %d %B %Y}.")
        if notes:
            lines.append("Your saved progress notes so far:\n" + "\n".join(f"- {n}" for n in notes))
        return "\n".join(x for x in lines if x)

    def _tools_for(self, agent: dict) -> list:
        names = [t for s in agent["skills"] for t in SKILLS[s]["tools"]]
        tools = [self.schema_by_name[n] for n in dict.fromkeys(names) if n in self.schema_by_name]
        if "write_files" in agent["skills"]:
            tools.append(WRITE_DOCUMENT_TOOL)
        return tools + AGENT_TOOLS

    @staticmethod
    def _trim(messages: list) -> list:
        """Keep the task and the latest steps in full; shorten older tool output."""
        head, rest = messages[:1], messages[1:]
        cut = max(0, len(rest) - KEEP_RECENT_MESSAGES)
        older, recent = rest[:cut], rest[cut:]
        while recent and recent[0].get("role") == "tool":  # never start mid tool-exchange
            older.append(recent.pop(0))
        slim = []
        for m in older:
            if m.get("role") == "tool" and len(m.get("content", "")) > OLD_RESULT_CHARS:
                m = dict(m, content=m["content"][:OLD_RESULT_CHARS] + " …[shortened]")
            slim.append(m)
        # Never separate a tool result from the call that asked for it (the API rejects that):
        # reach back to the call, and drop results whose call is already gone (old checkpoints).
        start = max(0, len(slim) - 24)
        while start > 0 and slim[start].get("role") == "tool":
            start -= 1
        while start < len(slim) and slim[start].get("role") == "tool":
            start += 1
        return head + slim[start:] + recent

    def _step(self, task: dict, add):
        """The user's conversation comes first: a local agent waits while the assistant is
        answering on the same Mac. (Cloud agents don't compete for it, so they carry on.)"""
        if atlas_models.split(getattr(self.tl, "ref", ""))[0] != "ollama":
            return
        while self.busy():
            time.sleep(0.3)

    def _call(self, system: str, messages: list, tools: list | None, think: bool):
        """Returns (message, finish_reason). finish_reason 'length' means it was cut off.
        Retries when the AI service has a passing problem (overloaded, rate limit, timeout)."""
        ref = getattr(self.tl, "ref", "") or self.model_for(None)
        task, add = getattr(self.tl, "task", None), getattr(self.tl, "add", None)
        for attempt in range(len(RETRY_DELAYS) + 1):
            try:
                choice = self.models.chat(
                    ref, think=think, tools=tools or None, temperature=0.3, max_tokens=MAX_REPLY_TOKENS,
                    messages=[{"role": "system", "content": system}] + messages).choices[0]
                return choice.message, (choice.finish_reason or "")
            except Exception as e:  # noqa: BLE001
                if attempt >= len(RETRY_DELAYS) or not _transient(e):
                    raise
                wait = RETRY_DELAYS[attempt]
                if task is not None and add:
                    add(task, "info", text=f"The AI service had a problem ({str(e)[:160]}). Trying "
                                           f"again in {wait}s (attempt {attempt + 2} of {len(RETRY_DELAYS) + 1}).")
                end = time.time() + wait
                while time.time() < end:
                    if task is not None and (task["id"] in self.cancelled or task["id"] in self.paused):
                        raise
                    time.sleep(0.5)

    def _summary(self, agent: dict, notes: list, messages: list, ask: str) -> str:
        """Ask the agent (without tools) for a report. Returns '' if it gives nothing."""
        try:
            msg, _ = self._call(self._system_prompt(agent, notes), self._trim(messages) + [
                {"role": "user", "content": ask}], None, False)
            return re.sub(r"<think>.*?(</think>|$)", "", msg.content or "", flags=re.S).strip()
        except Exception:  # noqa: BLE001
            return ""

    def _wrap_up(self, task: dict, agent: dict, notes: list, messages: list, ask: str,
                 fallback: str, partial: bool):
        """Finish with a report, so a task never ends without one."""
        summary = self._summary(agent, notes, messages, ask)
        if not summary and notes:
            summary = "Progress notes:\n" + "\n".join(f"- {n}" for n in notes)
        self._finish(task, summary or fallback, partial=partial)

    # -- splitting a task into small steps ---------------------------------------
    def _plan(self, task: dict, agent: dict, notes: list) -> list[str]:
        """Ask for 2–6 small steps. Each later runs in its own fresh conversation, so the
        model never has to hold the whole task (or a whole document) at once."""
        ask = (f"Task: {task['request']}\n\nBefore starting, split this task into 2 to "
               f"{MAX_PLAN_STEPS} small steps, in order. Each step should need only a few tool "
               "calls and produce a small result (for example: survey the files; decide X; write "
               "one document or one part of it). Reply with ONLY a JSON array of short strings. "
               "If the task is already small, reply with a one-item array.")
        try:
            msg, _ = self._call(self._system_prompt(agent, notes), [{"role": "user", "content": ask}],
                                None, False)
            text = re.sub(r"<think>.*?(</think>|$)", "", msg.content or "", flags=re.S)
            found = re.search(r"\[.*\]", text, flags=re.S)
            steps = json.loads(found.group(0)) if found else []
        except Exception:  # noqa: BLE001  (no plan: just do it in one go)
            return []
        steps = [str(x).strip()[:300] for x in steps if isinstance(x, (str, int, float)) and str(x).strip()]
        return steps[:MAX_PLAN_STEPS]

    def _run(self, task: dict):
        """Runs a task, saving a checkpoint after every action so it can be paused and
        resumed later, even after Atlas has been closed."""
        agent = task["agent"]
        if task.get("chain"):
            agent = dict(agent, skills=[s for s in dict.fromkeys(agent["skills"] + WORKFLOW_SKILLS)
                                        if s != "notes"],
                         max_steps=max(agent["max_steps"], WORKFLOW_MIN_STEPS))
        tools = self._tools_for(agent)
        task["model"] = task.get("model") or self.model_for(agent)
        self.tl.ref = task["model"]
        ck = task.get("checkpoint") or {}
        resuming = bool(ck)
        notes: list[str] = ck.get("notes", [])
        ck["notes"] = notes
        task["checkpoint"] = ck

        def add(t, kind, **data):
            t["steps"].append({"t": _now(), "type": kind, **data})
            self._save(t)
            self._emit("progress", t)
        self.tl.task, self.tl.add = task, add  # for retry messages from _call

        task.update(status="running", started=task.get("started") or _now(), error="", finished=None)
        self._save(task)
        self._emit("started", task)
        if resuming:
            add(task, "info", text="Resumed where it left off.")

        if "plan" not in ck:
            ck["plan"] = self._plan(task, agent, notes) if agent.get("plan", True) else []
            if len(ck["plan"]) >= 2:
                add(task, "plan", text="\n".join(f"{n}. {s}" for n, s in enumerate(ck["plan"], 1)))
            self._save(task)
        plan = ck["plan"]

        if len(plan) < 2:
            # small task: one conversation
            messages = ck.get("messages") or [{"role": "user", "content": task["request"]}]
            outcome, text = self._loop(task, agent, tools, notes, messages,
                                       agent["max_steps"] - ck.get("used", 0), add, ck)
            if outcome in ("cancelled", "paused"):
                return self._cancelled(task) if outcome == "cancelled" else self._paused(task)
            if outcome == "revision":
                return self._request_revision(task, text)
            if outcome == "done":
                return self._finish(task, text)
            return self._wrap_up(task, agent, notes, messages,
                                 "Write your final report now: what you did, the results, files "
                                 "created or changed, and anything not done.",
                                 "Stopped before finishing.", partial=outcome != "quiet")

        budget = max(8, agent["max_steps"] // len(plan))
        results: list = ck.setdefault("results", [])
        partial = ck.get("partial", False)
        for n, step in enumerate(plan, 1):
            if n <= len(results):
                continue  # done before a pause / restart
            done_so_far = "\n".join(f"- Step {k}: {r[:400]}" for k, (_, r) in enumerate(results, 1))
            messages = ck.get("messages") if ck.get("step") == n and ck.get("messages") else [
                {"role": "user", "content": (
                    f"Overall task: {task['request']}\n\nPlan:\n"
                    + "\n".join(f"{k}. {s}" for k, s in enumerate(plan, 1))
                    + (f"\n\nDone so far:\n{done_so_far}" if done_so_far else "")
                    + f"\n\nNow do ONLY step {n}: {step}\nWhen this step is done, call finish with a "
                      "short summary of what it produced (files, decisions, findings).")}]
            if ck.get("step") != n:
                ck.update(step=n, used=0)
            outcome, text = self._loop(task, agent, tools, notes, messages,
                                       budget - ck.get("used", 0), add, ck)
            if outcome in ("cancelled", "paused"):
                return self._cancelled(task) if outcome == "cancelled" else self._paused(task)
            if outcome == "revision":
                return self._request_revision(task, text)
            if outcome != "done" or not text:
                partial = partial or outcome in ("limit", "cutoff")
                text = text or self._summary(agent, notes, messages,
                                             "Briefly summarise what this step produced.") or "(no summary)"
            results.append([step, text])
            notes.append(f"Step {n} ({step[:60]}): {text[:300]}")
            ck.update(partial=partial, messages=None, used=0)
            add(task, "progress", text=f"Step {n}/{len(plan)} done: {text[:400]}")

        report = self._summary(agent, notes, [{"role": "user", "content": (
            f"Task: {task['request']}\n\nWhat each step produced:\n"
            + "\n".join(f"{k}. {s}\n   → {r[:700]}" for k, (s, r) in enumerate(results, 1)))}],
            "Write the final report for the user covering the whole task: what was done, the "
            "results, files created or changed, assumptions, and anything not done. Be concise.")
        self._finish(task, report or "\n".join(f"{k}. {s}: {r}" for k, (s, r) in enumerate(results, 1)),
                     partial=partial)

    def _paused(self, task: dict):
        self.paused.discard(task["id"])
        task.update(status="paused")
        self._save(task)
        self._emit("paused", task)

    def reply(self, task_id: str, text: str) -> bool:
        """Unblock a task waiting for human input. Returns True if the task was waiting."""
        rq = self._waiting.get(task_id)
        if rq is None:
            return False
        rq.put(text)
        return True

    def _request_revision(self, task: dict, packed: str):
        """Loop back to an earlier agent in the chain: target_id|||reason."""
        target_id, _, reason = packed.partition("|||")
        chain = task.get("chain")
        if not chain:
            return self._finish(task, f"Revision requested but this task isn't part of a team run.")
        # Find target position (1-based)
        try:
            target_pos = next(i + 1 for i, r in enumerate(chain["roles"]) if r == target_id)
        except StopIteration:
            return self._finish(task, f"Couldn't loop back: '{target_id}' is not in this workflow.")
        if target_pos >= chain["pos"]:
            return self._finish(task, f"Can only loop back to an earlier step ('{target_id}' "
                                "is at or after the current position).")
        if target_id not in self.send_back_targets(chain):
            return self._finish(task, f"This step isn't set up to send work back to '{target_id}'. "
                                "Continuing without revision.")
        # Enforce loop limit per target
        counts = dict(chain.get("revision_counts") or {})
        if counts.get(target_id, 0) >= MAX_REVISIONS:
            return self._finish(task, f"Already revised by '{target_id}' {MAX_REVISIONS} times. "
                                "Continuing without further revision.")
        counts[target_id] = counts.get(target_id, 0) + 1
        # Close off this task cleanly
        task.pop("checkpoint", None)
        summary = f"Sent back to {chain['roles'][target_pos - 1]} for revision: {reason[:300]}"
        task.update(status="done", result=summary, finished=_now())
        self._save(task)
        self._emit("finished", task)
        # Build the revised chain, resetting to the target position
        revisions = list(chain.get("revisions") or []) + [
            {"from": task["agent_name"], "to": target_id, "reason": reason}
        ]
        nxt = dict(chain, pos=target_pos,
                   history=chain["history"] + [{"agent": task["agent_name"], "result": task["result"]}],
                   revision_counts=counts,
                   revisions=revisions)
        try:
            self.start(nxt["roles"][nxt["pos"] - 1], self._chain_request(nxt), nxt)
        except ValueError as e:
            print(f"(revision loop failed: {e})")

    def _cancelled(self, task: dict):
        task.update(status="cancelled", finished=_now())
        self._save(task)
        self._emit("cancelled", task)

    # -- one conversation (a whole small task, or one step of a bigger one) ----------
    def _loop(self, task, agent, tools, notes, messages, max_steps, add, ck=None) -> tuple[str, str]:
        """Returns (outcome, text): done / cancelled / paused / limit / cutoff / quiet.
        ck: the task's checkpoint, updated after every action so the work can resume."""
        no_tool_count = 0    # consecutive steps with text but no tool calls
        cut_offs = 0         # replies that hit the length limit
        ck = ck if ck is not None else {}
        for step in range(max(1, max_steps)):
            ck["messages"] = self._trim(messages)   # safe point: save where we are
            self._save(task)
            if task["id"] in self.cancelled:
                return "cancelled", ""
            if task["id"] in self.paused:
                return "paused", ""
            self._step(task, add)
            ck["used"] = ck.get("used", 0) + 1
            msg, finish_reason = self._call(self._system_prompt(agent, notes), self._trim(messages),
                                            tools, agent["think"])
            text = re.sub(r"<think>.*?(</think>|$)", "", msg.content or "", flags=re.S).strip()
            calls = msg.tool_calls or []

            # Some local models (e.g. qwen2.5-coder) output tool calls as JSON blocks in
            # their text rather than via the API's tool_calls field.  Parse and execute them.
            if not calls and text:
                calls = _parse_text_calls(text)
                if calls:
                    text = ""   # don't also emit the raw JSON as a thought

            if finish_reason == "length":
                cut_offs += 1
                add(task, "info", text=f"Reply was cut off for being too long ({cut_offs}); "
                                       "asking for it in smaller parts.")
                if cut_offs >= 4:
                    return "cutoff", ""
                messages.append({"role": "user", "content": CUT_OFF_HINT})
                continue
            if text:
                add(task, "thought", text=text[:1000])

            if not calls:
                no_tool_count += 1
                if text:
                    messages.append({"role": "assistant", "content": text})
                if no_tool_count >= 2:
                    return ("done", text) if text else ("quiet", "")
                # First no-tool reply: give a targeted nudge
                if "write_files" in agent["skills"] and text:
                    hint = ("You put content in your reply but nothing was saved to disk. "
                            "Call write_file (short content) or write_document (anything "
                            "longer than a page) to actually write the file — your reply "
                            "text is not saved anywhere. If the task is fully done, call finish.")
                else:
                    hint = ("If this is complete, call finish with your report. Otherwise "
                            "carry on using your tools."
                            + ("" if text else " (Your last reply was empty.)"))
                messages.append({"role": "user", "content": hint})
                continue

            text_sourced = calls and isinstance(calls[0], _TextCall)
            if text_sourced:
                # Model put JSON in its text — append as plain assistant message, collect
                # results into a single user message so the model understands them.
                messages.append({"role": "assistant", "content": msg.content or ""})
                tool_results: list[str] = []
            else:
                messages.append({"role": "assistant", "content": msg.content or "", "tool_calls": [
                    {"id": c.id or f"call_{step}_{i}", "type": "function",
                     "function": {"name": c.function.name, "arguments": c.function.arguments or "{}"},
                     **({"extra_content": atlas_models.extra_of(c)} if atlas_models.extra_of(c) else {})}
                    for i, c in enumerate(calls)]})
            for i, c in enumerate(calls):
                name, call_id = c.function.name, c.id or f"call_{step}_{i}"
                try:
                    args = json.loads(c.function.arguments or "{}")
                except json.JSONDecodeError:
                    args, result = None, "Error: arguments weren't valid JSON. Try again."
                if args is not None:
                    if name == "finish":
                        return "done", str(args.get("summary", "")).strip() or text
                    if name == "save_progress":
                        note = str(args.get("note", "")).strip()
                        if note:
                            notes.append(note[:500])
                            add(task, "progress", text=note[:500])
                        result = "Saved."
                    elif name == "request_revision":
                        target = str(args.get("to", "")).strip()
                        reason = str(args.get("reason", "")).strip()
                        if not target:
                            result = "Error: 'to' must name an agent ID."
                        elif not task.get("chain"):
                            result = "Error: request_revision only works inside a team workflow."
                        elif target not in self.send_back_targets(task["chain"]):
                            allowed = self.send_back_targets(task["chain"])
                            result = (f"Error: this step can't send work back to '{target}'. "
                                      + (f"Allowed: {', '.join(allowed)}." if allowed else
                                         "It can't send work back at all: resolve the gap "
                                         "yourself and note it in your report."))
                        else:
                            add(task, "progress",
                                text=f"Requesting revision from {target}: {reason[:200]}")
                            if not text_sourced:
                                messages.append({"role": "tool", "tool_call_id": call_id,
                                                 "content": "Revision request sent. The workflow will loop back."})
                            return "revision", f"{target}|||{reason}"
                    elif name == "ask_user":
                        question = str(args.get("question", "")).strip()
                        proposal = str(args.get("proposed_decision", "")).strip()
                        try:
                            confidence = max(0, min(100, int(float(args.get("confidence", 0)))))
                        except (TypeError, ValueError):
                            confidence = 0
                        step_conf = self.step_settings(task.get("chain")).get("confidence")
                        threshold = decide_threshold() if step_conf is None else step_conf
                        if not question:
                            result = "Error: question was empty."
                        elif proposal and confidence >= threshold:
                            note = f"Decided without asking ({confidence}% sure): {question} → {proposal}"
                            notes.append(note[:500])
                            add(task, "decision", text=note[:600])
                            result = (f"Your confidence ({confidence}%) meets the {threshold}% bar, so "
                                      f"go ahead with your decision: {proposal}. List it under "
                                      "assumptions in your report.")
                        else:
                            if proposal:
                                question += (f"\n\nSuggested: {proposal} ({confidence}% sure"
                                             + (f"; it decides by itself from {threshold}%)."
                                                if threshold <= 100 else ")."))
                            rq: queue.Queue = queue.Queue()
                            self._waiting[task["id"]] = rq
                            task["status"] = "waiting"
                            self._save(task)
                            add(task, "question", text=question)
                            self._emit("question", task, question=question)
                            answer = None
                            while answer is None:
                                if task["id"] in self.cancelled:
                                    self._waiting.pop(task["id"], None)
                                    return "cancelled", ""
                                try:
                                    answer = rq.get(timeout=0.5)
                                except queue.Empty:
                                    pass
                            self._waiting.pop(task["id"], None)
                            task["status"] = "running"
                            self._save(task)
                            self._emit("resumed", task)
                            result = f"User replied: {answer}"
                            add(task, "progress", text=f"You replied: {answer}"[:500])
                    elif name == "write_document" and "write_files" in agent["skills"]:
                        result = self._write_document(task, agent, notes, args, add)
                    elif name in {t["function"]["name"] for t in tools} and name in self.tools_impl:
                        try:
                            result = str(self.tools_impl[name](**args))
                        except TypeError as e:
                            result = f"Error: wrong arguments for {name}: {e}"
                        except Exception as e:  # noqa: BLE001
                            result = f"Error: {e}"
                    else:
                        result = f"Error: you don't have a tool called {name}."
                if name != "write_document":
                    add(task, "tool", name=name,
                        args=json.dumps(args, ensure_ascii=False)[:300] if args else "", text=result[:600])
                if text_sourced:
                    tool_results.append(f"{name}: {result}")
                else:
                    messages.append({"role": "tool", "tool_call_id": call_id, "content": result})
            if text_sourced and tool_results:
                messages.append({"role": "user", "content": "Tool results:\n" + "\n".join(tool_results)})
        add(task, "info", text=f"Reached the {max_steps}-step limit for this part.")
        return "limit", ""

    # -- writing a long document one section at a time --------------------------------
    def _write_document(self, task, agent, notes, args, add) -> str:
        path = str(args.get("path", "")).strip()
        title = str(args.get("title", "")).strip() or "Document"
        sections = [s for s in (args.get("sections") or []) if isinstance(s, dict) and s.get("heading")]
        sections = sections[:DOC_MAX_SECTIONS]
        if not path or not sections:
            return "Error: write_document needs a path and at least one section (heading + covers)."
        facts = str(args.get("facts", "")).strip()[:3000]

        # a short excerpt of each source file, shared by every section
        excerpts, budget = [], SOURCE_CHARS
        sources = [str(x) for x in (args.get("sources") or [])][:4]
        for src in sources:
            if budget <= 300 or "read_file" not in self.tools_impl:
                break
            text = str(self.tools_impl["read_file"](path=src))
            part = text[: max(300, budget // max(1, len(sources)))]
            excerpts.append(f"--- {src} ---\n{part}")
            budget -= len(part)

        outline = "\n".join(f"{k}. {s['heading']}: {s.get('covers', '')}" for k, s in enumerate(sections, 1))
        system = (f"You are {agent['name']}" + (f", {agent['role']}" if agent["role"] else "") + ". "
                  + (agent["personality"] + " " if agent["personality"] else "")
                  + "You are writing ONE section of a document. Write clear, concrete Markdown. "
                  "Output only the section itself, starting with its '## ' heading: no preamble, "
                  "no other sections, no closing remarks.")
        words, previous_tail = 0, ""
        for k, sec in enumerate(sections, 1):
            if task["id"] in self.cancelled:
                return "Stopped: the task was cancelled."
            self._step(task, add)
            heading = str(sec["heading"]).strip().lstrip("#").strip()
            prompt = (f"Document: {title}\nOutline:\n{outline}\n"
                      + (f"\nKey facts and decisions to use:\n{facts}\n" if facts else "")
                      + ("\nNotes so far:\n" + "\n".join(f"- {n}" for n in notes[-10:]) + "\n" if notes else "")
                      + ("\nSource material:\n" + "\n".join(excerpts) + "\n" if excerpts else "")
                      + (f"\nThe previous section ended:\n…{previous_tail}\n" if previous_tail else "")
                      + f"\nWrite section {k} of {len(sections)}: '{heading}'. It must cover: "
                        f"{sec.get('covers', '')}\nAim for at most about 500 words.")
            body, reason = "", ""
            for attempt in range(2):
                try:
                    msg, reason = self._call(system, [{"role": "user", "content": prompt}], None, False)
                except Exception as e:  # noqa: BLE001
                    return f"Error writing section {k} ({heading}): {e}"
                body = re.sub(r"<think>.*?(</think>|$)", "", msg.content or "", flags=re.S).strip()
                if reason != "length" or attempt:
                    break
                prompt += "\nYour last attempt was too long. Keep this section under 250 words."
            if not body:
                return f"Error: no text came back for section {k} ({heading}). Sections 1–{k - 1} were saved."
            if reason == "length":
                body += "\n\n*(section shortened: it was cut off)*"
            if not body.lstrip().startswith("#"):
                body = f"## {heading}\n\n{body}"
            if k == 1:
                content = f"# {title}\n\n{body}\n"
                result = str(self.tools_impl["write_file"](path=path, content=content, mode="create"))
                if "already exists" in result:
                    result = str(self.tools_impl["write_file"](path=path, content=content, mode="overwrite"))
            else:
                result = str(self.tools_impl["write_file"](path=path, content="\n" + body + "\n", mode="append"))
            if not result.startswith(("Created", "Overwrote", "Appended")):
                return f"Error saving section {k} ({heading}): {result}"
            words += len(body.split())
            previous_tail = body[-300:]
            add(task, "tool", name="write_document", args=f"section {k}/{len(sections)}: {heading}",
                text=result[:300])
        return f"Wrote '{title}' to {path}: {len(sections)} sections, about {words} words."

    def _finish(self, task: dict, summary: str, partial: bool = False):
        task.pop("checkpoint", None)  # no longer needed
        task.update(status="done", result=summary.strip(), finished=_now(), partial=partial)
        self._save(task)
        self._emit("finished", task)
        chain = task.get("chain")
        if chain and chain["pos"] < chain["len"]:  # hand over to the next role in the team
            nxt = dict(chain, pos=chain["pos"] + 1,
                       history=chain["history"] + [{"agent": task["agent_name"], "result": task["result"]}])
            try:
                self.start(nxt["roles"][nxt["pos"] - 1], self._chain_request(nxt), nxt)
            except ValueError as e:
                print(f"(team workflow stopped: {e})")


# --------------------------------------------------------------------------- #
# Tools that let the main assistant use agents
# --------------------------------------------------------------------------- #
# --- background work only on request ---------------------------------------
# Atlas may only start agents when the user's own words ask for one. The model
# can't talk itself into it: the start tools check the latest user message.
_ASK_WORDS = re.compile(
    r"\b(agents?|team|background|delegate|hand (?:it |this |that )?(?:off|over)|"
    r"pass (?:it |this |that )?(?:on|over)|in parallel|long[- ]running)\b", re.I)
_YES = re.compile(r"^\s*(yes|yeah|yep|yup|sure|ok(?:ay)?|go (?:ahead|on|for it)|do it|please(?: do)?|"
                  r"sounds good|start it|let'?s do it)\b", re.I)


def asked_for_agents(user_text: str, prev_reply: str = "") -> bool:
    """True if the user explicitly asked for background work: mentions agents, the
    team, 'in the background', or an agent by name/role, or says yes to Atlas's offer."""
    text = (user_text or "").strip()
    if not text:
        return False
    if _ASK_WORDS.search(text):
        return True
    names = set()
    for a in list_agents():
        names.add(a["name"].lower())
        names.add(a["id"].replace("-", " ").lower())
    low = re.sub(r"[^a-z0-9 ]", " ", text.lower())
    if any(re.search(rf"\b{re.escape(n)}\b", low) for n in names if len(n) > 2):
        return True
    # "yes" to an offer like "Shall I hand this to the Writer agent?"
    return bool(_YES.search(text)) and len(text) < 60 and bool(_ASK_WORDS.search(prev_reply or "") or
        any(re.search(rf"\b{re.escape(n)}\b", (prev_reply or "").lower()) for n in names if len(n) > 2))


NOT_ASKED = ("Not started: the user didn't ask for background work. Do the job yourself in this "
             "chat if it's small; if it's genuinely big, briefly offer to hand it to an agent (name "
             "which one) and wait for the user to say yes.")


def assistant_tools_schema() -> list:
    def fn(name, desc, props=None, required=None):
        return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
            "type": "object", "properties": props or {}, "required": required or []}}}
    S = {"type": "string"}
    return [
        fn("list_agents", "List the background agents available and what each one does."),
        fn("start_agent_task",
           "Hand a task to a background agent. ONLY use when the user explicitly asks for an "
           "agent, the team or background work in their message (or says yes to your offer); "
           "never on your own initiative. Write the task as full, self-contained instructions.",
           {"agent": {"type": "string", "description": "agent name, e.g. Analyst"},
            "task": {"type": "string", "description": "complete instructions for the agent"}},
           ["agent", "task"]),
        fn("start_team_task",
           "Give a feature or product idea to the whole product team, who work through it in "
           "order: Product Owner → Business Analyst → UX Designer → Technical Architect → Senior "
           "Developer → Reviewer → Tester. ONLY use when the user explicitly asks for the team.",
           {"brief": {"type": "string", "description": "the feature or idea, with any detail the user gave"},
            "project_folder": {"type": "string", "description": "the shared folder holding the project, if known"}},
           ["brief"]),
        fn("agent_task_status", "Check on background tasks: progress and results. Leave task_id "
           "empty for the most recent ones.", {"task_id": S}),
        fn("cancel_agent_task", "Stop a background task for good.", {"task_id": S}, ["task_id"]),
        fn("pause_agent_task", "Pause background work so it can be resumed later. task_id 'all' "
           "pauses everything running or waiting.", {"task_id": S}, ["task_id"]),
        fn("resume_agent_task", "Resume paused or interrupted background work from where it got "
           "to. task_id 'all' resumes everything paused or interrupted.", {"task_id": S}, ["task_id"]),
        # --- agent & workflow management ---
        fn("list_skills",
           "List every skill that can be granted to an agent, with what each one allows."),
        fn("save_agent",
           "Create a new agent or update an existing one. "
           "Omit 'id' to create; supply the existing id to update in place. "
           f"Valid skill keys: {', '.join(SKILLS)}.",
           {"id":           {**S, "description": "Leave blank when creating a new agent"},
            "name":         {**S, "description": "Display name, e.g. 'Researcher'"},
            "role":         {**S, "description": "One sentence: what this agent specialises in"},
            "personality":  {**S, "description": "How it should approach and communicate its work"},
            "instructions": {**S, "description": "Step-by-step guidance the agent follows (up to 4 000 chars)"},
            "skills":       {"type": "array", "items": S,
                             "description": "Skills to grant — use list_skills to see valid keys"},
            "think":        {"type": "boolean",
                             "description": "Enable extended thinking for harder reasoning tasks (slower)"}},
           ["name", "role", "instructions", "skills"]),
        fn("delete_agent",
           "Permanently delete a custom agent. Built-in team agents are recreated on next start.",
           {"id": {**S, "description": "Agent id, e.g. 'my-researcher'"}},
           ["id"]),
        fn("list_workflows",
           "List saved workflows and what each one does."),
        fn("save_workflow",
           "Create a new workflow or update an existing one. "
           "A workflow is a named sequence of agents run in order, each building on the "
           "earlier ones' work. Omit 'id' to create; supply the existing id to update.",
           {"id":          {**S, "description": "Leave blank when creating"},
            "name":        {**S, "description": "Short name, e.g. 'Morning briefing'"},
            "description": {**S, "description": "What this workflow does"},
            "steps":       {"type": "array", "items": S,
                            "description": "Agent ids in the order they run (see list_agents)"}},
           ["name", "steps"]),
        fn("delete_workflow",
           "Permanently delete a saved workflow.",
           {"id": {**S, "description": "Workflow id"}},
           ["id"]),
    ]


def assistant_tools_impl(manager: AgentManager, allowed=None) -> dict:
    """allowed(): returns True if background work may start now (the user asked)."""
    allowed = allowed or (lambda: True)

    def _find(task_id: str):
        task_id = (task_id or "").strip().lstrip("#")
        for t in manager.list(50):
            if task_id and (t["id"] == task_id or t["id"].endswith(task_id)):
                return t
        return None

    def list_agents_tool():
        return "\n".join(f"{a['name']}: {a['role']} (skills: "
                         f"{', '.join(SKILLS[s]['label'] for s in a['skills'])})" for a in list_agents())

    def start_tool(agent: str, task: str):
        if not allowed():
            return NOT_ASKED
        try:
            t = manager.start(agent, task)
        except ValueError as e:
            return str(e)
        return (f"Started task #{t['id'][-4:]} with {t['agent_name']}. It runs in the background; "
                "the user will be told when it finishes.")

    def team_tool(brief: str, project_folder: str = ""):
        if not allowed():
            return NOT_ASKED
        try:
            t = manager.start_team(brief, project_folder)
        except ValueError as e:
            return str(e)
        return (f"The team has started (first: {t['agent_name']}, task #{t['id'][-4:]}). Each role "
                "hands over to the next; the user will be told when the Tester finishes.")

    def status_tool(task_id: str = ""):
        tasks = [_find(task_id)] if task_id else manager.list(5)
        tasks = [t for t in tasks if t]
        if not tasks:
            return "No background tasks found."
        out = []
        for t in tasks:
            line = f"#{t['id'][-4:]} {t['agent_name']} – {t['status']} – {t['request'][:80]}"
            if t["status"] == "running":
                line += f" (step {t['steps']}; latest: {t['latest'][:120]})"
            if t["status"] == "done":
                line += f"\n  Result: {t['result'][:600]}"
            if t.get("error"):
                line += f"\n  Error: {t['error']}"
            out.append(line)
        return "\n".join(out)

    def _many(task_id: str, statuses: tuple, action, verb: str):
        if (task_id or "").strip().lower() in ("all", "*", "everything"):
            ts = [t for t in manager.list(100) if t["status"] in statuses]
            done = [t for t in ts if action(t["id"])]
            return f"{verb} {len(done)} task(s)." if done else "Nothing to " + verb.lower().rstrip("d") + "."
        t = _find(task_id)
        if not t:
            return "I couldn't find that task."
        return f"{verb} task #{t['id'][-4:]} ({t['agent_name']})." if action(t["id"]) else \
            f"Task #{t['id'][-4:]} is {t['status']}, so that didn't apply."

    def pause_tool(task_id: str):
        return _many(task_id, ("running", "queued"), manager.pause, "Paused")

    def resume_tool(task_id: str):
        return _many(task_id, ("paused", "interrupted"), manager.resume, "Resumed")

    def cancel_tool(task_id: str):
        t = _find(task_id)
        if not t:
            return "I couldn't find that task."
        return f"Cancelling task #{t['id'][-4:]}." if manager.cancel(t["id"]) else "That task has already finished."

    # --- agent & workflow management ---

    def list_skills_tool():
        return "\n".join(f"{k}: {v['desc']}" for k, v in SKILLS.items())

    def save_agent_tool(name: str, role: str, instructions: str, skills: list,
                        id: str = "", personality: str = "", think: bool = False):
        try:
            a = save_agent({"id": id, "name": name, "role": role, "personality": personality,
                            "instructions": instructions, "skills": skills, "think": think})
            action = "Updated" if id else "Created"
            return f"{action} agent '{a['name']}' (id: {a['id']})."
        except Exception as e:
            return f"Error: {e}"

    def delete_agent_tool(id: str):
        try:
            ok = delete_agent(id)
            return f"Deleted agent '{id}'." if ok else f"No agent with id '{id}' found."
        except Exception as e:
            return f"Error: {e}"

    def list_workflows_tool():
        wfs = list_workflows()
        if not wfs:
            return "No workflows saved yet."
        return "\n".join(f"{w['name']} (id: {w['id']}): {w.get('description', '')} "
                         f"[{len(w.get('steps', []))} steps]" for w in wfs)

    def save_workflow_tool(name: str, steps: list, id: str = "", description: str = ""):
        if id:  # keep each step's settings when the assistant re-saves the same agents
            old = {s["agent"]: s for w in list_workflows() if w["id"] == id for s in w["steps"]}
            steps = [old.get(s, s) if isinstance(s, str) else s for s in steps]
        try:
            w = save_workflow({"id": id, "name": name, "description": description, "steps": steps})
            action = "Updated" if id else "Created"
            return f"{action} workflow '{w['name']}' (id: {w['id']}, {len(w['steps'])} steps)."
        except Exception as e:
            return f"Error: {e}"

    def delete_workflow_tool(id: str):
        try:
            ok = delete_workflow(id)
            return f"Deleted workflow '{id}'." if ok else f"No workflow with id '{id}' found."
        except Exception as e:
            return f"Error: {e}"

    return {"list_agents": list_agents_tool, "start_agent_task": start_tool, "start_team_task": team_tool,
            "agent_task_status": status_tool, "cancel_agent_task": cancel_tool,
            "pause_agent_task": pause_tool, "resume_agent_task": resume_tool,
            "list_skills": list_skills_tool, "save_agent": save_agent_tool,
            "delete_agent": delete_agent_tool, "list_workflows": list_workflows_tool,
            "save_workflow": save_workflow_tool, "delete_workflow": delete_workflow_tool}
