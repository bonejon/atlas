const $ = (id) => document.getElementById(id);
const S = { name: "Atlas", user: "", wake: "atlas", state: "loading", voice: false, speak: true, level: 0,
            wakeRequired: true, convoUntil: 0, convoSecs: 30 };
let convoTimer = null;
const inConvo = () => Date.now() < S.convoUntil;
const LABELS = {
  loading: ["Starting up", "Starting"], idle: ["Ready", "Ready"],
  listening: ["Listening", "Listening"], thinking: ["Thinking", "Thinking"],
  speaking: ["Speaking", "Speaking"], offline: ["Offline", "Offline"],
};

// ---------------------------------------------------------------- server I/O
// Each open window/phone has its own id, so replies are spoken where the question came from.
const CLIENT = (self.crypto && crypto.randomUUID) ? crypto.randomUUID()
  : "c" + Math.random().toString(36).slice(2) + Date.now().toString(36);
const post = (path, body = {}) =>
  fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

let current = null;     // assistant message being streamed
let heardTimer = null;

function setName(n) {
  S.name = n; document.title = n; $("name").textContent = n;
  $("input").placeholder = `Message ${n}…`;
}
function setState(s) {
  S.state = s;
  const [label, chip] = LABELS[s] || [s, s];
  $("stateLabel").textContent = label;
  $("chip").dataset.s = s; $("chipText").textContent = chip;
  const mk = $("mark"); if (mk) mk.dataset.state = s;
  const ob = $("orb");  if (ob) ob.dataset.state  = s;
  updateHint();
}
function updateHint(text) {
  const hint = $("hint"); hint.classList.remove("convo");
  if (text) { hint.textContent = text; return; }
  if (S.state === "offline" || S.state === "loading") return;
  if (S.remote) { hint.textContent = micAvailable() ? "Tap Talk to speak, or type below." : "Type below. (Talking needs the secure Tailscale link.)"; return; }
  if (!S.voice) { hint.textContent = "Press Space to talk, or type below."; return; }
  if (!S.wakeRequired) { hint.textContent = "Hands-free: I’ll respond to everything I hear."; return; }
  if (inConvo()) {
    hint.classList.add("convo");
    hint.textContent = `We’re talking: just reply. After ${S.convoSecs}s of quiet, start with “${cap(S.wake)}”.`;
    return;
  }
  hint.textContent = `Hands-free is on. Say “${cap(S.wake)}, …” to start.`;
}
function updateWakeToggle() {
  const t = $("wakeToggle");
  t.textContent = S.wakeRequired ? `“${cap(S.wake || "Atlas")}”` : "Off";
  t.setAttribute("aria-checked", S.wakeRequired ? "true" : "false");
  t.setAttribute("aria-label", `Wake word ${S.wakeRequired ? "on" : "off"}`);
  $("wakeRow").style.visibility = S.voice ? "visible" : "hidden";
}
const cap = (w) => w.charAt(0).toUpperCase() + w.slice(1);
function setToggle(id, on) { $(id).classList.toggle("on", !!on); $(id).setAttribute("aria-pressed", on ? "true" : "false"); }

if (typeof marked !== "undefined") {
  marked.use({ gfm: true, breaks: false,
    renderer: { link({ href, title, text }) { return `<a href="${href}"${title ? ` title="${title}"` : ""} target="_blank" rel="noopener">${text}</a>`; } } });
}
function renderMd(text) {
  if (!text) return "";
  if (typeof marked === "undefined") {
    return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/\n/g, "<br>");
  }
  return marked.parse(text);
}

function makeCopyBtn(bodyEl) {
  const btn = document.createElement("button");
  btn.type = "button"; btn.className = "copy-btn"; btn.textContent = "Copy";
  btn.setAttribute("aria-label", "Copy message");
  btn.addEventListener("click", e => {
    e.stopPropagation();
    navigator.clipboard.writeText(bodyEl.innerText || bodyEl.textContent || "").then(() => {
      btn.textContent = "Copied!"; btn.classList.add("copied");
      setTimeout(() => { btn.textContent = "Copy"; btn.classList.remove("copied"); }, 1500);
    });
  });
  return btn;
}

function add(cls, text, who) {
  $("empty")?.remove();
  const el = document.createElement("div");
  el.className = cls;
  if (who) { const w = document.createElement("div"); w.className = "who"; w.textContent = who; el.appendChild(w); }
  const b = document.createElement("div"); b.className = cls.startsWith("msg") ? "body" : "";
  if (cls === "msg ai") b.innerHTML = renderMd(text || ""); else b.textContent = text || "";
  if (cls.startsWith("msg")) {
    el.appendChild(b);
    if (cls === "msg user" || cls === "msg ai") {
      const footer = document.createElement("div"); footer.className = "msg-footer";
      footer.appendChild(makeCopyBtn(b));
      el.appendChild(footer);
    }
  } else { el.textContent = text; }
  $("log").appendChild(el);
  $("log").scrollTop = $("log").scrollHeight;
  return el;
}

// A readable card for each tool Atlas used: name, arguments, and the result
// (first few lines shown; click to expand the full text).
function prettyArgs(args) {
  try {
    const o = JSON.parse(args || "{}");
    return Object.entries(o).map(([k, v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v)}`).join("  ·  ");
  } catch { return args || ""; }
}
const TOOL_NAMES = {
  get_datetime: "Checked the date and time", web_search: "Searched the web", open_website: "Opened a website",
  open_app: "Opened an app", remember: "Remembered", forget: "Forgot", add_note: "Added a note", read_notes: "Read your notes",
  system_info: "Checked the Mac", set_timer: "Set a timer", search_history: "Searched past conversations",
  list_files: "Listed files", search_files: "Searched files", read_file: "Read a file", write_file: "Wrote a file",
  make_folder: "Made a folder", move_file: "Moved a file", open_file: "Opened a file", list_agents: "Listed agents",
  start_agent_task: "Started a background task", start_team_task: "Started the team", agent_task_status: "Checked background work",
  run_command: "Ran a command", run_tests: "Ran the tests",
  cancel_agent_task: "Stopped a background task", pause_agent_task: "Paused a background task", resume_agent_task: "Resumed a background task",
};
const TOOL_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>';
function addTool(name, args, result) {
  $("empty")?.remove();
  const el = document.createElement("div"); el.className = "tool";
  const head = document.createElement("div"); head.className = "th";
  const n = document.createElement("span"); n.textContent = TOOL_NAMES[name] || cap(name.replace(/_/g, " "));
  head.insertAdjacentHTML("afterbegin", TOOL_ICON);
  const a = document.createElement("span"); a.className = "ta"; a.textContent = prettyArgs(args); a.title = a.textContent;
  const x = document.createElement("span"); x.className = "tx";
  head.append(n, a, x);
  const r = document.createElement("div"); r.className = "tr"; r.textContent = result || "(no output)";
  el.append(head, r);
  $("log").appendChild(el);
  // only offer expand when the text is actually cut off
  requestAnimationFrame(() => {
    if (r.scrollHeight > r.clientHeight + 2) {
      x.textContent = "Show all";
      el.tabIndex = 0; el.setAttribute("role", "button"); el.setAttribute("aria-expanded", "false");
      const toggle = () => { const open = el.classList.toggle("open"); x.textContent = open ? "Show less" : "Show all"; el.setAttribute("aria-expanded", String(open)); };
      el.onclick = toggle; el.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); } };
    } else { el.style.cursor = "default"; }
  });
  $("log").scrollTop = $("log").scrollHeight;
  return el;
}

let _ws = null, _reconnDelay = 1000, _reconnTimer = null;
let lastSeen = { boot: "", n: 0 };   // never show or speak the same event twice

function connectEvents() {
  if (_ws && _ws.readyState < 2) return;
  clearTimeout(_reconnTimer); _reconnTimer = null;
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws?boot=${encodeURIComponent(lastSeen.boot)}&n=${lastSeen.n}`);
  _ws = ws;
  ws.addEventListener("open", () => {
    _reconnDelay = 1000;
  });
  ws.addEventListener("message", e => {
    try { onEsMessage(JSON.parse(e.data)); } catch (_) {}
  });
  ws.addEventListener("close", () => {
    _ws = null;
    setState("offline"); updateHint("Lost connection — reconnecting…");
    _reconnTimer = setTimeout(() => { _reconnDelay = Math.min(_reconnDelay * 2, 30000); connectEvents(); }, _reconnDelay);
  });
  ws.addEventListener("error", () => ws.close());
}
connectEvents();

function onEsMessage(m) {
  if (m.boot && m.n !== undefined) {
    if (m.boot === lastSeen.boot && m.n <= lastSeen.n) return;
    lastSeen = { boot: m.boot, n: m.n };
  }
  switch (m.kind || m.type) {
    case "hello":
      setRemote(m.client_local === false);
      initPush();
    // falls through
    case "ready":
      setName(m.name); S.user = m.user; S.wake = m.wake; S.voice = m.voice; S.speak = m.speak;
      if (m.wake_required !== undefined) S.wakeRequired = m.wake_required;
      updateWakeToggle();
      setModelLabel(m.model, m.model_ref);
      refreshRecent(0);
      setTimeout(homeScreenTip, 800);
      setToggle("handsBtn", m.voice); setToggle("speakBtn", S.remote ? phoneSpeak : m.speak);
      if (m.error) { add("notice err", m.error); updateHint("Couldn’t reach the language model."); }
      setState(m.state);
      break;
    case "state": setState(m.state); break;
    case "model": setModelLabel(m.label, m.ref); break;
    case "ollama": refreshModelsTab(); break;   // a model was loaded/unloaded/downloaded
    case "pull":
      if (MD?.ollama) { MD.ollama.pulls[m.model] = { ...m, doneAt: m.status === "done" ? Date.now() : 0 }; drawPulls(); }
      if (m.status === "done") { add("notice", `Downloaded ${m.model}. It's now in Settings → Models.`); refreshModelsTab(); }
      if (m.status === "failed") add("notice err", `Couldn't download ${m.model}: ${m.error}`);
      break;
    case "status":
      updateHint(m.text);
      if (m.ttl) setTimeout(() => updateHint(), m.ttl * 1000);
      break;
    case "error": add("notice err", m.text); updateHint(m.text.split("\n")[0]); break;
    case "notice": add("notice", m.text); break;
    case "voice": S.voice = m.on; setToggle("handsBtn", m.on); updateWakeToggle(); updateHint(); break;
    case "wake": S.wakeRequired = m.required; updateWakeToggle(); updateHint(); break;
    case "convo":
      S.convoSecs = m.secs; S.convoUntil = Date.now() + m.secs * 1000; updateHint();
      clearTimeout(convoTimer); convoTimer = setTimeout(() => updateHint(), m.secs * 1000 + 100);
      break;
    case "speak": S.speak = m.on; if (!S.remote) setToggle("speakBtn", m.on); break;
    case "level": S.level = m.v; { const lv = document.getElementById("vidLevel"); if (lv) lv.style.width = Math.round(m.v * 100) + "%"; } break;
    case "voiceid":
      // something was said, but not by you: say so quietly under the orb
      $("heardText").textContent = `Ignored a voice that isn't yours (match ${Math.round(m.score * 100)}%)`;
      $("heard").classList.add("show", "ignored");
      clearTimeout(heardTimer); heardTimer = setTimeout(() => $("heard").classList.remove("show", "ignored"), 4000);
      if (VID) { VID.last = m; if ($("myVoiceDrawer").classList.contains("open") && !ENR) renderMyVoice(); }
      break;
    case "heard":
      // speech that didn't include the wake word: show it, with a button to send it anyway
      $("heardText").textContent = m.text; $("heard").classList.remove("ignored"); $("heard").classList.add("show");
      clearTimeout(heardTimer); heardTimer = setTimeout(() => $("heard").classList.remove("show"), 9000);
      break;
    case "user": add("msg user", m.text, m.source === "voice" ? "You · voice" : m.source === "phone" ? "You · phone" : "You"); break;
    case "assistant": add("msg ai", m.text, S.name); break;
    case "start": current = add("msg ai streaming", "", S.name); break;
    case "say":
      if (!current) current = add("msg ai streaming", "", S.name);
      const body = current.querySelector(".body");
      body.textContent += (body.textContent ? " " : "") + m.text;
      if (S.remote && phoneSpeak && m.origin === CLIENT) speakOnPhone(m.text);
      $("log").scrollTop = $("log").scrollHeight;
      break;
    case "tool": {
      const el = addTool(m.name, m.args, m.result);
      if (current) $("log").appendChild(current);   // keep the reply below its tool calls
      break;
    }
    case "done":
      if (current) {
        current.classList.remove("streaming");
        const body = current.querySelector(".body");
        body.innerHTML = renderMd(body.textContent || m.text || "");
        const footer = document.createElement("div"); footer.className = "msg-footer";
        const meta = document.createElement("div"); meta.className = "meta"; meta.textContent = m.timing;
        footer.append(meta, makeCopyBtn(body));
        current.appendChild(footer);
      }
      current = null;
      $("log").scrollTop = $("log").scrollHeight;
      refreshRecent();
      break;
    case "task": onTaskEvent(m); break;
    case "agentdone": {
      // one line per team run, updated in place as it hands over; one line per solo task
      const key = m.run ? "run-" + m.run : "task-" + m.id;
      let el = $("log").querySelector(`[data-work="${CSS.escape(key)}"]`);
      const final = !m.run || m.pos >= m.len || m.status !== "done";
      if (!el) { el = document.createElement("button"); el.className = "notice agent"; el.dataset.work = key; $("empty")?.remove(); $("log").appendChild(el); }
      else $("log").appendChild(el);   // move it down to where the conversation is now
      el.classList.toggle("live", !final); el.classList.toggle("failed", m.status === "failed" || m.status === "cancelled");
      const text = m.text.replace(/^🤖\s*/, "");
      el.innerHTML = `<span class="ad" style="background:${m.run ? `var(--a${((m.pos - 1) % 7) + 1})` : hueOf(m.agent)}"></span><span>${esc(text)}</span><span class="nv">View</span>`;
      el.onclick = () => openAgents("tasks").then(() => openTask(m.id));
      $("log").scrollTop = $("log").scrollHeight;
      break;
    }
    case "question":
      addQuestion(m.id, m.agent, m.question); break;
    case "cleared":
      $("log").innerHTML = ""; current = null; refreshRecent(); break;
  }
}

function addQuestion(taskId, agentName, question) {
  $("empty")?.remove();
  const wrap = document.createElement("div");
  wrap.className = "msg question";
  wrap.dataset.questionId = taskId;
  wrap.innerHTML = `<div class="who">${esc(agentName || "Agent")} · needs your input</div>
    <div class="body">
      <div class="qtext">${esc(question)}</div>
      <div class="qrow">
        <input class="qinput" type="text" placeholder="Your reply…" autocomplete="off">
        <button class="qsend">Reply</button>
      </div>
    </div>`;
  const inp = wrap.querySelector(".qinput");
  const btn = wrap.querySelector(".qsend");
  function sendReply() {
    const text = inp.value.trim();
    if (!text) return;
    btn.disabled = true; inp.disabled = true;
    post("/api/tasks/reply", { id: taskId, text }).then(() => {
      wrap.querySelector(".qrow").innerHTML = `<span class="qdone">You replied: ${esc(text)}</span>`;
    }).catch(() => { btn.disabled = false; inp.disabled = false; });
  }
  btn.addEventListener("click", sendReply);
  inp.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); sendReply(); } });
  $("log").appendChild(wrap);
  $("log").scrollTop = $("log").scrollHeight;
  inp.focus();
}

// ---------------------------------------------------------------- controls
$("form").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = $("input").value.trim();
  if (!text) return;
  unlockSpeech(); post("/api/ask", { text, client: CLIENT }); $("input").value = ""; autosize();
});
$("input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("form").requestSubmit(); }
});
function autosize() { const t = $("input"); t.style.height = "46px"; t.style.height = Math.min(t.scrollHeight, 140) + "px"; }
$("input").addEventListener("input", autosize);

// ---- on a phone: record with the phone's mic, send to the Mac; speak replies here
S.remote = false;
let phoneSpeak = (() => { try { return localStorage.getItem("phoneSpeak") !== "0"; } catch { return true; } })();
let speechUnlocked = false, rec = null, recChunks = [], recTimer = null, meterStop = null;
function setRemote(on) {
  S.remote = on; document.body.classList.toggle("remote", on);
  if (on) { setToggle("speakBtn", phoneSpeak); $("talkBtn").title = "Tap to talk, tap again to send"; }
}
function unlockSpeech() {             // iPhones only allow speech after the user has tapped something
  if (speechUnlocked || !S.remote || !window.speechSynthesis) return;
  speechSynthesis.speak(new SpeechSynthesisUtterance("")); speechUnlocked = true;
}
function phoneVoice() {
  const vs = speechSynthesis.getVoices();
  return vs.find((v) => v.lang === "en-GB" && /premium|enhanced/i.test(v.name)) || vs.find((v) => v.lang === "en-GB") || vs.find((v) => v.lang.startsWith("en"));
}
// leaving the app stops the phone speaking, so it doesn't pick up a half-read reply later
document.addEventListener("visibilitychange", () => { if (document.hidden && S.remote) speechSynthesis?.cancel(); });
function stripEmoji(t) { return t.replace(/\p{Emoji}/gu, "").trim(); }
function speakOnPhone(text) {
  if (!window.speechSynthesis) return;
  const u = new SpeechSynthesisUtterance(stripEmoji(text)); const v = phoneVoice(); if (v) u.voice = v;
  speechSynthesis.speak(u);
}
const micAvailable = () => !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder && window.isSecureContext);
async function phoneTalk() {
  unlockSpeech();
  if (rec) { rec.stop(); return; }                 // second tap: send
  if (!micAvailable()) {
    updateHint("The microphone needs the secure Tailscale link (https). You can type below.");
    return;
  }
  if (window.speechSynthesis) speechSynthesis.cancel();
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } }); }
  catch { updateHint("Microphone access was blocked. Allow it in your browser settings."); return; }
  const type = ["audio/mp4", "audio/webm;codecs=opus", "audio/webm", "audio/ogg"].find((t) => MediaRecorder.isTypeSupported?.(t)) || "";
  rec = new MediaRecorder(stream, type ? { mimeType: type } : undefined); recChunks = [];
  rec.ondataavailable = (e) => { if (e.data.size) recChunks.push(e.data); };
  rec.onstop = async () => {
    clearTimeout(recTimer); stream.getTracks().forEach((t) => t.stop()); meterStop?.(); S.level = 0;
    $("talkBtn").classList.remove("rec"); const blob = new Blob(recChunks, { type: rec.mimeType || type || "audio/webm" }); rec = null;
    setState("thinking"); updateHint("Sending to your Mac…");
    try {
      const r = await fetch("/api/voice_clip?client=" + encodeURIComponent(CLIENT), { method: "POST", headers: { "Content-Type": blob.type }, body: blob });
      const d = await r.json();
      if (!r.ok) updateHint(d.error || "Something went wrong.");
      else if (!d.text) { updateHint("I didn’t catch that. Tap Talk and try again."); setState("idle"); }
      else updateHint();
    } catch { updateHint("Couldn’t reach your Mac."); setState("idle"); }
  };
  rec.start(); $("talkBtn").classList.add("rec"); setState("listening");
  updateHint("Listening… tap Talk again to send.");
  recTimer = setTimeout(() => rec && rec.stop(), 30000);
  try {                                            // make the orb react to your voice
    const ctx = new (window.AudioContext || window.webkitAudioContext)(); const an = ctx.createAnalyser();
    ctx.createMediaStreamSource(stream).connect(an); const buf = new Float32Array(an.fftSize); let live = true;
    const tick = () => { if (!live) return; an.getFloatTimeDomainData(buf);
      S.level = Math.min(1, Math.sqrt(buf.reduce((a, x) => a + x * x, 0) / buf.length) * 12); requestAnimationFrame(tick); };
    tick(); meterStop = () => { live = false; ctx.close(); };
  } catch { meterStop = null; }
}
const talk = () => (S.remote ? phoneTalk() : post("/api/listen"));
$("heardSend").onclick = () => {
  post("/api/ask", { text: $("heardText").textContent, client: CLIENT });
  $("heard").classList.remove("show");
};
$("wakeToggle").onclick = () => post("/api/wake", { required: !S.wakeRequired });
$("talkBtn").onclick = talk;
$("orb").onclick = talk;
$("handsBtn").onclick = () => post("/api/voice", { on: !S.voice });
$("speakBtn").onclick = () => {
  if (!S.remote) return post("/api/speak", { on: !S.speak });
  phoneSpeak = !phoneSpeak; try { localStorage.setItem("phoneSpeak", phoneSpeak ? "1" : "0"); } catch {}
  setToggle("speakBtn", phoneSpeak); if (!phoneSpeak) speechSynthesis?.cancel(); else unlockSpeech();
};
$("stopBtn").onclick = () => { if (S.remote) { window.speechSynthesis?.cancel(); if (rec) { recChunks = []; rec.stop(); } } post("/api/stop"); };
$("clearBtn").onclick = () => post("/api/clear");
$("allHist").onclick = () => $("historyBtn").click();
// ---- the last five conversations, under "New conversation"
let recentTimer = null;
function refreshRecent(delay = 300) { clearTimeout(recentTimer); recentTimer = setTimeout(loadRecent, delay); }
const BIN_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6M10 11v6M14 11v6"/></svg>';
function binButton(it, after) {      // two-step delete, no pop-up
  const b = document.createElement("button");
  b.type = "button"; b.className = "bin"; b.innerHTML = BIN_SVG;
  const name = it.title || "this conversation";
  b.title = "Delete this conversation"; b.setAttribute("aria-label", `Delete “${name}”`);
  let timer = null;
  const reset = () => { clearTimeout(timer); b.classList.remove("ask"); b.innerHTML = BIN_SVG; b.setAttribute("aria-label", `Delete “${name}”`); };
  b.onclick = async (e) => {
    e.stopPropagation();
    if (!b.classList.contains("ask")) {
      b.classList.add("ask"); b.innerHTML = BIN_SVG + "<span>Delete</span>";
      b.setAttribute("aria-label", `Confirm: delete “${name}”. This can't be undone.`);
      timer = setTimeout(reset, 4000); return;
    }
    clearTimeout(timer); b.disabled = true;
    await post("/api/history/delete", { id: it.id });
    after();
  };
  b.addEventListener("blur", () => setTimeout(() => { if (document.activeElement !== b) reset(); }, 150));
  return b;
}
async function loadRecent() {
  if (getComputedStyle($("recent")).display === "none") return;   // hidden on narrow screens
  let items = [];
  try { items = (await (await fetch("/api/history")).json()).items || []; } catch { return; }
  const list = $("recent"); list.innerHTML = "";
  if (!items.length) { list.innerHTML = '<li class="none">No past conversations yet.</li>'; return; }
  for (const it of items.slice(0, 5)) {
    const li = document.createElement("li"), b = document.createElement("button");
    b.className = "ritem";
    b.innerHTML = `<span class="rt2">${esc(it.title || "Conversation")}</span><span class="rm">${esc(ago(it.updated))}</span>`;
    b.setAttribute("aria-label", `${it.title || "Conversation"}, ${ago(it.updated)}, ${it.count} messages${it.current ? ", open now" : ""}`);
    b.title = it.title || ""; if (it.current) b.setAttribute("aria-current", "true");
    b.onclick = async () => { if (it.current) return; await post("/api/history/open", { id: it.id }); refreshRecent(150); };
    li.append(b, binButton(it, () => { refreshRecent(0); if ($("histDrawer").classList.contains("open")) loadHistory(); }));
    list.appendChild(li);
  }
}
matchMedia("(max-width: 960px)").addEventListener("change", () => refreshRecent(0));
matchMedia("(max-width: 1119px)").addEventListener("change", () => refreshRecent(0));
new MutationObserver(() => refreshRecent(0)).observe($("main"), { attributes: true, attributeFilter: ["class"] });
// ---- on a phone: suggest adding Atlas to the home screen (once)
let tipShown = false;
function homeScreenTip() {
  if (tipShown) return;
  const standalone = matchMedia("(display-mode: standalone)").matches || navigator.standalone;
  let seen = false; try { seen = localStorage.getItem("atlas.homeTip") === "1"; } catch {}
  if (!S.remote || standalone || seen || !matchMedia("(pointer: coarse)").matches) return;
  const ios = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const how = ios ? "tap Share, then Add to Home Screen" : "open the browser menu ⋮, then Add to Home screen (or Install app)";
  const el = document.createElement("div"); el.className = "notice hometip";
  el.innerHTML = `<span>Put ${esc(S.name || "Atlas")} on your home screen: ${how}.</span><button class="btn quiet" aria-label="Dismiss tip">Got it</button>`;
  el.querySelector("button").onclick = () => { el.remove(); try { localStorage.setItem("atlas.homeTip", "1"); } catch {} };
  tipShown = true; $("empty")?.remove(); $("log").prepend(el);
}
setInterval(() => refreshRecent(0), 60000);   // keep "5 min ago" honest
document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "r") { e.preventDefault(); location.reload(); return; }
  if (document.querySelector(".drawer.open")) { if (e.key === "Escape") closeDrawers(); return; }
  if (e.target.tagName === "TEXTAREA" || e.target.tagName === "INPUT") { if (e.key === "Escape") e.target.blur(); return; }
  if (e.code === "Space") { e.preventDefault(); talk(); }
  if (e.key === "Escape") post("/api/stop");
  if (e.key === "/" ) { e.preventDefault(); $("input").focus(); }
});

// ---------------------------------------------------------------- settings
const STABS = { models: "modelDrawer", persona: "personaDrawer", voice: "voiceDrawer", myvoice: "myVoiceDrawer",
                folders: "drawer", phone: "phoneDrawer", notify: "notifDrawer" };
for (const id of Object.values(STABS)) $("spanes").appendChild($(id));   // the old panels become tabs
function showPane(id) {
  if (typeof ENR !== "undefined" && ENR && id !== "myVoiceDrawer") { ENR = null; post("/api/voiceid/cancel"); }
  document.querySelectorAll(".drawer.open").forEach((d) => d.classList.remove("open"));
  $(id).classList.add("open"); $("scrim").classList.add("open");
  const inSettings = !!$(id).closest("#settings");
  $("settings").classList.toggle("open", inSettings);
  if (inSettings) {
    const tab = Object.keys(STABS).find((k) => STABS[k] === id);
    document.querySelectorAll("#stabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
    document.querySelector("#stabs button.on")?.scrollIntoView({ block: "nearest", inline: "nearest" });
    try { localStorage.setItem("atlas.settingsTab", tab); } catch {}
  }
}
const OPENERS = {
  models: () => openModels(), persona: () => openPersona(), folders: () => openFolders(), phone: () => openPhone(),
  notify: () => openNotify(),
  voice: () => { openVoices(false); if (!S.remote) loadVid(); },
  myvoice: async () => { showPane("myVoiceDrawer"); $("mvBody").innerHTML = '<div class="femp">Loading…</div>'; await loadVid(); renderMyVoice(); },
};
function openSettings(tab) {
  if (!tab) { try { tab = localStorage.getItem("atlas.settingsTab"); } catch {} }
  if (!OPENERS[tab] || (S.remote && (tab === "myvoice" || tab === "phone"))) tab = "models";
  showPane(STABS[tab]);   // show straight away; each tab then loads its content
  OPENERS[tab]();
}
document.querySelectorAll("#stabs button").forEach((b) => { b.onclick = () => openSettings(b.dataset.tab); });
$("settingsBtn").onclick = () => openSettings();
$("sClose").onclick = () => closeDrawers();
$("settings").addEventListener("mousedown", (e) => { if (e.target === $("settings")) closeDrawers(); });
function flashSaved(btn, text = "Saved ✓") {
  const was = btn.dataset.label || btn.textContent; btn.dataset.label = was;
  btn.textContent = text; btn.classList.add("saved");
  clearTimeout(btn._t); btn._t = setTimeout(() => { btn.textContent = was; btn.classList.remove("saved"); }, 1600);
}

// ---------------------------------------------------------------- folders
let folders = [];
async function openFolders() {
  const r = await fetch("/api/folders"); folders = (await r.json()).folders || [];
  $("drawerSub").textContent = `${S.name} can only see and change files inside these folders. Nothing is ever deleted, and overwritten files are backed up first.`;
  renderFolders(); showPane("drawer");
}
function closeFolders() { closeDrawers(); }
function closeDrawers() {
  if (typeof ENR !== "undefined" && ENR) { ENR = null; post("/api/voiceid/cancel"); }
  document.querySelectorAll(".drawer").forEach((d) => d.classList.remove("open"));
  $("settings").classList.remove("open");
  $("scrim").classList.remove("open");
}
function renderFolders() {
  const list = $("folderList"); list.innerHTML = "";
  if (!folders.length) { list.innerHTML = '<div class="femp">No folders shared yet.<br>Use Browse… to pick one.</div>'; return; }
  folders.forEach((f, i) => {
    const row = document.createElement("div"); row.className = "frow";
    const p = document.createElement("div"); p.className = "fp"; p.textContent = f.path.length > 46 ? "…" + f.path.slice(-45) : f.path; p.title = f.path;
    const seg = document.createElement("div"); seg.className = "seg";
    for (const [val, label] of [["read", "Read"], ["readwrite", "Read & write"]]) {
      const b = document.createElement("button"); b.textContent = label;
      b.className = (f.access === val ? "on " : "") + (val === "readwrite" ? "rw" : "");
      b.onclick = () => { f.access = val; renderFolders(); };
      seg.appendChild(b);
    }
    const x = document.createElement("button"); x.className = "x"; x.textContent = "×"; x.title = "Stop sharing";
    x.onclick = () => { folders.splice(i, 1); renderFolders(); };
    row.append(p, seg, x); list.appendChild(row);
  });
}
function addFolder(path) {
  path = (path || "").trim(); if (!path) return;
  if (!folders.some((f) => f.path === path)) folders.push({ path, access: "read" });
  renderFolders();
}
$("scrim").onclick = closeDrawers;
$("cancelFolders").onclick = closeFolders;
$("addPathBtn").onclick = () => { addFolder($("pathInput").value); $("pathInput").value = ""; };
$("pathInput").addEventListener("keydown", (e) => { if (e.key === "Enter") $("addPathBtn").click(); });
$("browseBtn").onclick = async () => {
  $("browseBtn").disabled = true;
  try { const r = await post("/api/pick_folder"); const { path } = await r.json(); addFolder(path); }
  finally { $("browseBtn").disabled = false; }
};
$("saveFolders").onclick = async () => {
  const r = await post("/api/folders", { folders }); const saved = (await r.json()).folders;
  const dropped = folders.length - saved.length;
  if (dropped > 0) add("notice err", `${dropped} folder(s) weren't added: the path doesn't exist or isn't a folder.`);
  folders = saved; renderFolders(); flashSaved($("saveFolders"));
};

// ---------------------------------------------------------------- phone
async function openPhone() {
  showPane("phoneDrawer");
  $("phoneBody").innerHTML = '<div class="femp">Checking…</div>';
  renderPhone(await (await fetch("/api/phone")).json());
}
function qrBlock(svg, url, note) {
  return `<div class="qrwrap">${svg ? `<div class="qr">${svg}</div>` : ""}<div>
    <p>${note}</p><div class="purl">${esc(url)}</div>
    ${svg ? "" : '<p class="warn">Install QR codes with <code>pip install qrcode</code>, or type this address on your phone.</p>'}</div></div>`;
}
function renderPhone(d) {
  const ts = d.tailscale || {}, body = $("phoneBody");
  let tsHtml;
  if (!ts.installed) {
    tsHtml = `<p>A free private network between your own devices: works from anywhere, uses a secure https link (so you can talk, not just type), and nothing is exposed to the internet.</p>
      <ol><li>Install <b>Tailscale</b> on this Mac and on your phone from <code>tailscale.com/download</code>, and sign in to the same account on both.</li>
      <li>Come back here and press <b>Check again</b>.</li></ol><button class="btn" id="tsCheck">Check again</button>`;
  } else if (!ts.running) {
    tsHtml = `<p class="warn">Tailscale is installed but not connected. Open Tailscale on this Mac and sign in, then press Check again.</p><button class="btn" id="tsCheck">Check again</button>`;
  } else if (!ts.serving) {
    tsHtml = `<p>Tailscale is connected. Create your private https link for ${esc(S.name)} (one-off; it stays on until you turn it off with <code>tailscale serve reset</code>).</p>
      <button class="btn primary" id="tsServe">Create private link</button>${d.output ? `<pre class="out">${esc(d.output)}</pre>` : ""}
      <p>If it asks you to enable HTTPS, open the link it shows, approve it, then press the button again.</p>`;
  } else {
    tsHtml = `<p class="ok">✓ Ready. Works from anywhere your phone has internet, including talking.</p>` +
      qrBlock(d.ts_qr, ts.pair_url, "Scan with your phone’s camera to pair it, then tap <b>Share → Add to Home Screen</b> to keep it like an app.");
  }
  let lanHtml = `<label class="switch"><input type="checkbox" id="lanToggle" ${d.lan ? "checked" : ""}> Allow phones on this Wi-Fi network</label>`;
  if (d.lan && d.lan_url) lanHtml += qrBlock(d.lan_qr, d.lan_url, "Scan to pair. Typing only: phones only allow the microphone over a secure (https) link. If your Mac asks whether to accept incoming connections, choose Allow.");
  else if (d.lan && !d.lan_url) lanHtml += `<p class="warn">This Mac doesn’t seem to be on a Wi-Fi network.</p>`;
  body.innerHTML = `<div class="psec"><h3>Anywhere: Tailscale <span class="chip2">recommended</span></h3>${tsHtml}</div>
    <div class="psec"><h3>At home: same Wi-Fi</h3><p>Quick to set up, but typing only.</p>${lanHtml}</div>
    <div class="psec"><h3>Put it on your home screen</h3><p>After pairing, open ${esc(S.name)} on the phone once, then:
      <b>iPhone</b>: tap Share, then <b>Add to Home Screen</b>. <b>Android</b>: open the browser menu ⋮, then <b>Add to Home screen</b> or <b>Install app</b>.
      It opens full-screen with its own icon and stays paired. If you unpair all phones, remove the icon and add it again after re-pairing.</p></div>
    <div class="psec"><h3>Good to know</h3><p>Phones need the pairing code: without it they see nothing. Replies to questions asked on the phone are spoken on the phone (using its own voice), not on the Mac. Your Mac needs to be awake with ${esc(S.name)} running.</p></div>`;
  $("tsCheck") && ($("tsCheck").onclick = openPhone);
  $("tsServe") && ($("tsServe").onclick = async () => {
    $("tsServe").disabled = true; $("tsServe").textContent = "Setting up…";
    renderPhone(await (await post("/api/phone/tailscale")).json());
  });
  $("lanToggle").onchange = async (e) => {
    await post("/api/phone/lan", { on: e.target.checked });
    setTimeout(async () => renderPhone(await (await fetch("/api/phone")).json()), 900);
  };
}
$("phoneClose").onclick = closeDrawers;

// ---------------------------------------------------------------- notifications
// The Mac shows its own notifications when this window isn't in front; phones get Web Push
// (sent by the Mac through Apple's/Google's push service, so they arrive with the app asleep).
let PUSH_EP = null;                       // this phone's push address, if it has turned them on
const NKINDS = [
  ["replies", "Replies", "An answer to something you typed, finished while you were away"],
  ["agents", "Background work", "An agent or team finished, or something went wrong"],
  ["reminders", "Reminders and timers", ""],
  ["downloads", "Model downloads", "A model finished downloading"],
];
function phoneKind() { return /iPhone|iPad|iPod/.test(navigator.userAgent) ? "iPhone"
  : /Android/.test(navigator.userAgent) ? "Android phone" : "Phone"; }
function isStandalone() { return matchMedia("(display-mode: standalone)").matches || navigator.standalone === true; }
function pushBlocker(d) {      // why this phone can't get notifications (or "" if it can)
  const ios = /iPhone|iPad|iPod/.test(navigator.userAgent);
  if (!window.isSecureContext)
    return "Open Atlas on this phone with the secure Tailscale address (https://…ts.net, from Settings → Phone on the Mac). Phones only allow notifications over a secure link, so the Wi-Fi address can’t do it.";
  if (ios && !isStandalone())
    return "On iPhone, add Atlas to your Home Screen first (Share → Add to Home Screen), then open it from there and come back here. Needs iOS 16.4 or later.";
  if (!("serviceWorker" in navigator && "PushManager" in window && "Notification" in window))
    return "This browser can’t show notifications. On Android use Chrome; on iPhone, open Atlas from your Home Screen.";
  if (!d.push) return "Your Mac needs one more package. In Terminal, in your Atlas folder, run <code>pip install pywebpush</code>, then restart Atlas.";
  if (Notification.permission === "denied")
    return ios ? "Notifications are blocked for Atlas. Turn them on in the iPhone’s Settings → Notifications → Atlas."
               : "Notifications are blocked for this site. In Chrome tap the ⋮ menu → Settings → Site settings → Notifications and allow it.";
  return "";
}
function b64u(s) { const p = "=".repeat((4 - s.length % 4) % 4), b = atob((s + p).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(b, (c) => c.charCodeAt(0)); }
async function currentPushSub() {
  if (!("serviceWorker" in navigator) || !window.isSecureContext) return null;
  try { const reg = await navigator.serviceWorker.getRegistration("/"); return reg ? await reg.pushManager.getSubscription() : null; }
  catch { return null; }
}
async function openNotify() {
  showPane("notifDrawer");
  $("notifBody").innerHTML = '<div class="femp">Loading…</div>';
  const d = await (await fetch("/api/notify")).json();
  if (S.remote) { const sub = await currentPushSub(); PUSH_EP = sub ? sub.endpoint : null; }
  renderNotify(d);
}
function renderNotify(d) {
  const st = d.settings, body = $("notifBody");
  const sw = (k, label, sub = "", cls = "") => `<label class="switch ${cls}"><input type="checkbox" data-n="${k}" ${st[k] ? "checked" : ""}>
    <span>${label}${sub ? `<small>${sub}</small>` : ""}</span></label>`;
  let html = `<div class="psec"><h3>What to tell you about</h3><div class="nlist ${st.on ? "" : "off"}">
    ${sw("on", "Notifications", "Only when Atlas isn’t on screen, so you never get one for something you just watched happen", "master")}
    ${NKINDS.map(([k, l, s]) => sw(k, l, s)).join("")}
    ${S.remote ? "" : sw("sound", "Play a sound on the Mac")}
    ${sw("phones", "Send to phones", "Only when you aren’t at the Mac. Replies go only to the phone that asked")}
  </div></div>`;
  if (!S.remote && d.mac) {
    const m = d.mac;
    let msg = `<p class="ok">✓ On. You’ll see them in the top-right corner, and a count on the Atlas Dock icon.</p>`;
    if (m.allowed === false) msg = `<p class="warn">macOS isn’t letting Atlas show notifications. Open Notification settings, find Atlas (or Python), and turn on Allow notifications.</p>`;
    else if (m.method === "applescript") msg = `<p>They’ll appear under the name “Script Editor”. For Atlas’s own name and icon, start Atlas from Atlas.app and run <code>pip install pyobjc-framework-UserNotifications</code>.</p>`;
    html += `<div class="psec"><h3>This Mac</h3>${msg}<div class="nbtns">
      <button class="btn" id="nTestMac">Send a test</button>
      <button class="btn quiet" id="nMacSettings">Open Notification settings</button></div>
      <p style="margin-top:8px">The test shows even with this window open.</p></div>`;
    const phones = d.phones || [];
    html += `<div class="psec"><h3>Phones</h3>${!d.push
      ? `<p class="warn">Phone notifications need one more package on this Mac. In Terminal, in your Atlas folder, run <code>pip install pywebpush</code>, then restart Atlas.</p>`
      : phones.length ? phones.map((p, i) => `<div class="nphone"><span>${esc(p.name)}<br><small>Added ${new Date(p.added * 1000).toLocaleDateString()}</small></span>
          <button class="btn quiet" data-ntest="${i}">Test</button><button class="btn quiet" data-nrm="${i}">Remove</button></div>`).join("")
      : `<p>No phones yet. On your phone, open Atlas with the Tailscale address, go to Settings → Notifications and turn on <b>Notify this phone</b>. Works on iPhone (added to the Home Screen) and Android (Chrome).</p>`}</div>`;
  }
  if (S.remote) {
    const why = pushBlocker(d);
    html = `<div class="psec"><h3>This phone</h3>${why ? `<p class="warn">${why}</p>` : `
      <label class="switch"><input type="checkbox" id="nThisPhone" ${PUSH_EP ? "checked" : ""}> <span>Notify this phone<small>Alerts arrive even when Atlas is closed</small></span></label>
      ${PUSH_EP ? `<div class="nbtns"><button class="btn" id="nTestPhone">Send a test</button></div>
        <p style="margin-top:8px">Switch to another app before the test arrives: you won’t get one while Atlas is open.</p>` : ""}`}
      <p class="mvmsg" id="nMsg" aria-live="polite"></p></div>` + html;   // first on a phone
  }
  body.innerHTML = html;
  body.querySelectorAll("input[data-n]").forEach((i) => i.onchange = async () => {
    const r = await (await post("/api/notify/settings", { [i.dataset.n]: i.checked })).json(); renderNotify(r);
  });
  if ($("nTestMac")) $("nTestMac").onclick = () => post("/api/notify/test", { where: "mac" });
  if ($("nMacSettings")) $("nMacSettings").onclick = () => post("/api/notify/open_settings");
  body.querySelectorAll("[data-nrm]").forEach((b) => b.onclick = async () =>
    renderNotify(await (await post("/api/push/unsubscribe", { endpoint: d.phones[+b.dataset.nrm].endpoint })).json()));
  body.querySelectorAll("[data-ntest]").forEach((b) => b.onclick = () =>
    post("/api/notify/test", { where: "phone", endpoint: d.phones[+b.dataset.ntest].endpoint }));
  if ($("nTestPhone")) $("nTestPhone").onclick = async () => {
    const r = await (await post("/api/notify/test", { where: "phone", endpoint: PUSH_EP })).json();
    $("nMsg").textContent = r.ok ? "Sent. It should arrive in a few seconds." : (r.error || "Couldn’t send.");
  };
  if ($("nThisPhone")) $("nThisPhone").onchange = (e) => e.target.checked ? turnOnPhone(d) : turnOffPhone();
}
async function turnOnPhone(d) {
  const msg = (t, cls = "") => { const m = $("nMsg"); if (m) { m.textContent = t; m.className = "mvmsg " + cls; } };
  try {
    const perm = await Notification.requestPermission();   // must come straight from the tap
    if (perm !== "granted") { msg("Notifications weren’t allowed.", "err"); return openNotify(); }
    msg("Turning on…");
    const reg = await navigator.serviceWorker.register("/sw.js", { scope: "/" });
    await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64u(d.public_key) });
    const r = await post("/api/push/subscribe", { subscription: sub.toJSON(), name: phoneKind(), client: CLIENT });
    const j = await r.json();
    if (!r.ok) { msg(j.error || "Couldn’t turn on.", "err"); return; }
    PUSH_EP = sub.endpoint; reportFocus(); renderNotify(j);
    msg("On. You’ll get alerts while Atlas is in the background.", "ok");
  } catch (e) { msg("Couldn’t turn on: " + e.message, "err"); }
}
async function turnOffPhone() {
  const sub = await currentPushSub();
  if (sub) { await post("/api/push/unsubscribe", { endpoint: sub.endpoint }); try { await sub.unsubscribe(); } catch {} }
  PUSH_EP = null; openNotify();
}
$("notifClose").onclick = closeDrawers;
// tell the Mac whether you're looking, so it only notifies when you aren't
function reportFocus() {
  if (S.remote) {
    if (!PUSH_EP) return;
    post("/api/focus", { endpoint: PUSH_EP, client: CLIENT, visible: document.visibilityState === "visible" });
  } else {
    post("/api/focus", { visible: document.visibilityState === "visible" && document.hasFocus() });
  }
}
["focus", "blur"].forEach((ev) => addEventListener(ev, reportFocus));
document.addEventListener("visibilitychange", reportFocus);
setInterval(() => { if (document.visibilityState === "visible") reportFocus(); }, 30000);
async function initPush() {        // on a phone: pick up an existing subscription after a reload
  if (!S.remote) return;
  const sub = await currentPushSub();
  if (sub) { PUSH_EP = sub.endpoint; reportFocus(); }
}
$("phoneReset").onclick = async () => {
  if (!confirm("Unpair every phone? They'll need to scan the new code.")) return;
  renderPhone(await (await post("/api/phone/reset")).json());
};

// ---------------------------------------------------------------- agents
const A = { tab: "tasks", view: null, agents: [], skills: {}, tasks: [], detail: null, refreshTimer: null };
const esc = (t) => { const d = document.createElement("div"); d.textContent = t ?? ""; return d.innerHTML; };
const ago = (iso) => {
  if (!iso) return ""; const s = (Date.now() - new Date(iso)) / 1000;
  return s < 60 ? "just now" : s < 3600 ? `${Math.floor(s / 60)} min ago` : s < 86400 ? `${Math.floor(s / 3600)} h ago`
    : new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });
};
async function loadAgents() {
  const [a, t, w] = await Promise.all([fetch("/api/agents").then((r) => r.json()), fetch("/api/tasks").then((r) => r.json()), fetch("/api/workflows").then((r) => r.json()).catch(() => ({ workflows: [] }))]);
  A.agents = a.agents; A.skills = a.skills; A.team = a.team || []; A.tasks = t.tasks || []; A.workflows = w.workflows || []; A.decideDefault = a.decide_default; updateAgentCount(); renderMission();
}
function updateAgentCount() {
  const n = A.tasks.filter((t) => t.status === "running" || t.status === "queued").length;
  $("agentCount").textContent = n; $("agentCount").classList.toggle("show", n > 0);
}
async function openAgents(tab) {
  if (tab) A.tab = tab; A.view = null; await loadAgents(); renderAgents();
  showPane("agentsDrawer");
}
function setFoot(text, buttons) {
  $("afootText").textContent = text; const box = $("afootBtns"); box.innerHTML = "";
  for (const [label, fn, primary] of buttons) {
    const b = document.createElement("button"); b.className = "btn" + (primary ? " primary" : ""); b.textContent = label; b.onclick = fn; box.appendChild(b);
  }
}
function renderAgents() {
  $("tabTasks").className = A.tab === "tasks" ? "on" : ""; $("tabAgents").className = A.tab === "agents" ? "on" : ""; $("tabWorkflows").className = A.tab === "workflows" ? "on" : "";
  if (A.view?.type === "task") return renderTaskDetail();
  if (A.view?.type === "agent") return renderAgentForm();
  if (A.view?.type === "workflow") return renderWorkflowForm();
  if (A.view?.type === "workflow-start") return renderWorkflowStart();
  const body = $("abody");
  if (A.tab === "tasks") {
    const teamReady = (A.team || []).every((id) => A.agents.some((a) => a.id === id));
    const opts = (teamReady ? `<option value="__team__">Whole product team: Product Owner → BA → UX → Architect → Developer → Reviewer → Tester</option>` : "")
      + A.agents.map((a) => `<option value="${esc(a.id)}">${esc(a.name)}: ${esc(a.role)}</option>`).join("");
    const formOpen = A.newOpen || !A.tasks.length;
    body.innerHTML = `${formOpen ? `<div class="newtask">
        <label class="sr-only" for="ntAgent">Who should do it</label><select id="ntAgent">${opts}</select>
        <label class="sr-only" for="ntReq">What should it do</label>
        <textarea id="ntReq" placeholder="What should it do? Be specific: which folder or project, what to produce, where to save it."></textarea>
        <div class="row"><small>Runs in the background. You’ll be told when it’s done.</small>
          ${A.tasks.length ? `<button class="btn" id="ntCancel">Cancel</button>` : ""}<button class="btn primary" id="ntStart">Start task</button></div>
      </div>` : `<button class="btn newtaskbtn" id="ntOpen"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>New background task</button>`}
      <div id="tlist"></div>`;
    if (formOpen) {
      $("ntStart").onclick = async () => {
        const req = $("ntReq").value.trim(); if (!req) { $("ntReq").focus(); return; }
        const r = await post("/api/tasks/start", { agent_id: $("ntAgent").value, request: req });
        if (!r.ok) { add("notice err", (await r.json()).error || "Couldn't start the task"); return; }
        $("ntReq").value = ""; A.newOpen = false; await loadAgents(); renderAgents();
      };
      if ($("ntCancel")) $("ntCancel").onclick = () => { A.newOpen = false; renderAgents(); };
      if (A.newOpen) setTimeout(() => $("ntReq")?.focus(), 50);
    } else $("ntOpen").onclick = () => { A.newOpen = true; renderAgents(); };
    const list = $("tlist");
    if (!A.tasks.length) list.innerHTML = '<div class="femp">No tasks yet. Describe one above, or just ask Atlas: “get the Analyst to summarise my quotes”.</div>';
    // a team run is one card with a row per stage; solo tasks are a card each
    const seen = new Set();
    for (const t of A.tasks) {
      if (t.chain) {
        if (seen.has(t.chain.run)) continue; seen.add(t.chain.run);
        const ts = A.tasks.filter((x) => x.chain?.run === t.chain.run).sort((x, y) => x.chain.pos - y.chain.pos);
        const done = ts.filter((x) => x.status === "done").length, cur = ts.find((x) => ACTIVE.has(x.status) || ON_HOLD.has(x.status));
        const g = document.createElement("div"); g.className = "tcard run";
        g.innerHTML = `<div class="thead"><b>Team</b><span class="pill ${cur?.status || (done === t.chain.len ? "done" : ts[ts.length - 1].status)}">${done} of ${t.chain.len} done</span>
            <span class="tmeta">${ago(ts[ts.length - 1].finished || ts[ts.length - 1].started || ts[0].created)}</span></div>
          <div class="treq">${esc(t.chain.brief)}</div>
          <div class="trun">${ts.map((x) => `<button class="tstage ${x.status}" data-id="${x.id}"><span class="ad" style="background:var(--a${((x.chain.pos - 1) % 7) + 1})"></span>
            <span class="tn">${esc(x.agent_name)}</span><span class="pill ${x.status}">${esc(x.status === "running" ? stepText(x) : x.status)}</span></button>`).join("")}</div>`;
        g.querySelectorAll(".tstage").forEach((b2) => b2.onclick = () => openTask(b2.dataset.id));
        list.appendChild(g);
        continue;
      }
      const c = document.createElement("button"); c.className = "tcard";
      c.innerHTML = `<div class="thead"><span class="ad" style="background:${hueOf(t.agent_id)}"></span><b>${esc(t.agent_name)}</b><span class="pill ${t.status}">${esc(t.status === "running" ? stepText(t) : t.status)}</span>
          <span class="tmeta">${ago(t.finished || t.started || t.created)}</span></div>
        <div class="treq">${esc(t.request)}</div>
        ${t.status === "running" && t.latest ? `<div class="tlatest">${esc(t.latest)}</div>` : ""}
        ${t.result ? `<div class="tresult">${esc(t.result)}</div>` : ""}
        ${t.error ? `<div class="tlatest" style="color:var(--danger)">${esc(t.error)}</div>` : ""}`;
      c.onclick = () => openTask(t.id); list.appendChild(c);
    }
    setFoot("Agents can’t delete files and only see folders you share.", [["Close", closeDrawers]]);
  } else if (A.tab === "workflows") {
    body.innerHTML = "";
    if (!(A.workflows || []).length) {
      body.innerHTML = `<div class="femp">No workflows yet. Create one to define a strict agent sequence for a team run.</div>`;
    } else {
      for (const wf of A.workflows) {
        const wsteps = (wf.steps || []).map(wfStep), names = wsteps.map((s, i) => wfAgentName(s.agent) + (wfBackTargets(wsteps, i).length ? " ↩" : ""));
        const el = document.createElement("div"); el.className = "wfcard";
        el.innerHTML = `<div class="wfhead"><b>${esc(wf.name)}</b><div style="display:flex;gap:6px">
            <button class="btn wf-start-btn">Start</button><button class="btn wf-edit-btn">Edit</button></div></div>
          ${wf.description ? `<div class="wfdesc">${esc(wf.description)}</div>` : ""}
          <div class="wfchain">${names.map((n) => `<span class="wfstep">${esc(n)}</span>`).join('<span class="wfarr">→</span>')}</div>`;
        el.querySelector(".wf-start-btn").onclick = () => { A.view = { type: "workflow-start", workflow: wf }; renderAgents(); };
        el.querySelector(".wf-edit-btn").onclick = () => { A.view = { type: "workflow", workflow: structuredClone(wf) }; renderAgents(); };
        body.appendChild(el);
      }
    }
    setFoot("Run the same agent sequence for different briefs.", [["Close", closeDrawers],
      ["New workflow", () => { A.view = { type: "workflow", workflow: { id: "", name: "", description: "", steps: [] } }; renderAgents(); }, true]]);
  } else {
    body.innerHTML = "";
    for (const a of A.agents) {
      const r = document.createElement("button"); r.className = "arow";
      r.innerHTML = `<div class="an"><b>${esc(a.name)}</b><small>${esc(a.role)}</small>
        <div class="chips">${a.model ? `<span class="chip2 mdl">${esc(modelName(a.model))}</span>` : ""}${a.skills.map((s) => `<span class="chip2">${esc(A.skills[s]?.label || s)}</span>`).join("")}</div></div>
        <span class="tmeta">Edit</span>`;
      r.onclick = () => { A.view = { type: "agent", agent: structuredClone(a) }; renderAgents(); };
      body.appendChild(r);
    }
    setFoot("Each agent only gets the tools its skills allow.", [["Close", closeDrawers],
      ["New agent", () => { A.view = { type: "agent", agent: { id: "", name: "", role: "", personality: "", instructions: "", skills: ["read_files", "clock"], think: false, plan: true, max_steps: 30, model: "" } }; renderAgents(); }, true]]);
  }
}
async function openTask(id) {
  const r = await fetch("/api/tasks/" + id); if (!r.ok) return;
  A.view = { type: "task", id }; A.detail = await r.json(); renderAgents();
}
function renderTaskDetail() {
  const t = A.detail, body = $("abody");
  const steps = (t.steps || []).filter((s) => s.text || s.name).map((s) => {
    const when = `<span class="when">${(s.t || "").slice(11, 16)}</span>`;
    if (s.type === "tool") return `<div class="st tl">${when}${esc(TOOL_NAMES[s.name] || s.name)} ${esc(s.args)}\n→ ${esc(s.text)}</div>`;
    if (s.type === "progress") return `<div class="st progress">${when}✎ ${esc(s.text)}</div>`;
    if (s.type === "decision") return `<div class="st progress">${when}✓ ${esc(s.text)}</div>`;
    if (s.type === "plan") return `<div class="st progress">${when}📋 Plan\n${esc(s.text)}</div>`;
    return `<div class="st thought">${when}${esc(s.text)}</div>`;
  }).join("");
  body.innerHTML = `<div class="detail">
      <div class="thead"><h3>${esc(t.agent_name)}</h3><span class="pill ${t.status}">${esc(t.status)}</span><span class="tmeta">${t.model ? esc(modelName(t.model)) + " · " : ""}${ago(t.created)}</span></div>
      <div class="treq" style="-webkit-line-clamp:unset">${esc(t.request)}</div>
      ${t.result ? `<div class="result">${esc(t.result)}</div>` : ""}
      ${t.error ? `<div class="result" style="border-color:rgba(255,107,122,.4);background:rgba(255,107,122,.06)">${esc(t.error)}</div>` : ""}
      <div class="hday" style="padding-left:0">Work log</div><div class="steplog">${steps || '<div class="femp">Nothing yet.</div>'}</div></div>`;
  const active = t.status === "running" || t.status === "queued", held = t.status === "paused" || t.status === "interrupted";
  const btns = [["Back", () => { A.view = null; renderAgents(); }]];
  if (active) {
    btns.push(["Stop", async () => { if (confirm("Stop this task for good? (Pause keeps its progress.)")) await post("/api/tasks/cancel", { id: t.id }); }]);
    btns.push(["Pause", async () => { await post("/api/tasks/pause", { id: t.id }); }, true]);
  } else if (held) {
    btns.push(["Stop", async () => { if (confirm("Stop this task for good?")) await post("/api/tasks/cancel", { id: t.id }); }]);
    btns.push(["Resume", async () => { await post("/api/tasks/resume", { id: t.id }); }, true]);
  } else {
    btns.push(["Delete", async () => { if (!confirm("Delete this task and its log?")) return; await post("/api/tasks/delete", { id: t.id }); A.view = null; await loadAgents(); renderAgents(); }]);
  }
  setFoot(active ? (t.status === "running" ? "Pause stops after the current action, keeping its progress." : "Waiting to start.")
               : held ? "Resume carries on from where it got to." : "", btns);
}
function renderAgentForm() {
  const a = A.view.agent, body = $("abody");
  body.innerHTML = `<div class="aform">
    <div class="field"><label>Name</label><input id="afName" maxlength="40" placeholder="e.g. Researcher"></div>
    <div class="field"><label>Role</label><input id="afRole" maxlength="200" placeholder="One line: what it's for"></div>
    <div class="field"><label>Personality</label><input id="afPers" maxlength="500" placeholder="e.g. Thorough and sceptical. Plain English."></div>
    <div class="field"><label>Instructions</label><textarea id="afInstr" placeholder="How it should approach its work, step by step, and what it should produce."></textarea></div>
    <div class="field"><label>Skills</label><div id="afSkills"></div></div>
    <div class="field"><label class="skillrow" style="font-weight:400"><input type="checkbox" id="afPlan">
      <span>Break tasks into small steps<small>Plans first, then does each step in a fresh, small conversation. Keeps output short so nothing gets cut off.</small></span></label></div>
    <div class="field"><label class="skillrow" style="font-weight:400"><input type="checkbox" id="afThink">
      <span>Think before each step<small>Slower but more careful. Useful for tricky tasks.</small></span></label></div>
    <div class="field"><label>Model</label><select id="afModel"></select>
      <small style="display:block;color:var(--muted);font-size:12px;margin-top:4px">Which AI this agent uses. Add cloud models in Settings → Models.</small></div>
    <div class="field"><label>Maximum steps</label><input id="afSteps" type="number" min="5" max="500" style="width:120px"></div>
  </div>`;
  fillModelSelect($("afModel"), a.model || "", "agent-default");
  $("afName").value = a.name; $("afRole").value = a.role; $("afPers").value = a.personality; $("afInstr").value = a.instructions;
  $("afThink").checked = a.think; $("afPlan").checked = a.plan !== false; $("afSteps").value = a.max_steps;
  for (const [id, sk] of Object.entries(A.skills)) {
    const row = document.createElement("label"); row.className = "skillrow";
    row.innerHTML = `<input type="checkbox" value="${id}" ${a.skills.includes(id) ? "checked" : ""}><span>${esc(sk.label)}<small>${esc(sk.desc)}</small></span>`;
    $("afSkills").appendChild(row);
  }
  const btns = [["Back", () => { A.view = null; renderAgents(); }]];
  if (a.id) btns.push(["Delete", async () => {
    if (!confirm(`Delete the ${a.name} agent?`)) return;
    await post("/api/agents/delete", { id: a.id }); A.view = null; await loadAgents(); renderAgents(); }]);
  btns.push(["Save", async () => {
    const agent = { id: a.id, name: $("afName").value.trim() || "Agent", role: $("afRole").value, personality: $("afPers").value,
      instructions: $("afInstr").value, think: $("afThink").checked, plan: $("afPlan").checked, max_steps: +$("afSteps").value || 30,
      model: $("afModel").value,
      skills: [...$("afSkills").querySelectorAll("input:checked")].map((i) => i.value) };
    await post("/api/agents/save", { agent }); A.view = null; await loadAgents(); renderAgents(); }, true]);
  setFoot(a.id ? "" : "New agent", btns);
}
$("agentsBtn").onclick = () => openAgents();
$("tabTasks").onclick = () => { A.tab = "tasks"; A.view = null; renderAgents(); };
$("tabAgents").onclick = () => { A.tab = "agents"; A.view = null; renderAgents(); };
$("tabWorkflows").onclick = () => { A.tab = "workflows"; A.view = null; renderAgents(); };

// A workflow step: { agent, confidence (null = default, 101 = always ask), send_back (null = any earlier step) }
function wfStep(s) { return typeof s === "string" ? { agent: s, confidence: null, send_back: null } : { confidence: null, send_back: null, ...s }; }
function wfAgentName(id) { return (A.agents.find((a) => a.id === id) || {}).name || id; }
const WF_CONF = [[null, "Default"], [0, "Never ask"], [60, "60%"], [70, "70%"], [80, "80%"], [90, "90%"], [95, "95%"], [101, "Always ask"]];
function wfConfLabel(c) {
  if (c === null || c === undefined) return `Default (${A.decideDefault ?? 80}%)`;
  return c >= 101 ? "Always asks" : c <= 0 ? "Never asks" : `Decides at ${c}%+`;
}
// Steps it can send work back to: indexes of the first earlier step of each allowed agent.
function wfBackTargets(steps, i) {
  const seen = new Map();
  steps.slice(0, i).forEach((s, k) => { if (!seen.has(s.agent)) seen.set(s.agent, k); });
  const allowed = steps[i].send_back;
  return [...seen].filter(([id]) => allowed === null || allowed.includes(id)).map(([, k]) => k);
}

function renderWorkflowForm() {
  const wf = A.view.workflow, body = $("abody"), isNew = !wf.id;
  const steps = (wf.steps || []).map(wfStep);
  let open = A.view.open ?? null;   // index of the step whose settings are shown
  body.innerHTML = `<div class="aform">
    <div class="field"><label>Name</label><input id="wfName" maxlength="60" placeholder="e.g. Product Development" value="${esc(wf.name || "")}"></div>
    <div class="field"><label>Description <small style="font-weight:400;color:var(--muted)">(optional)</small></label>
      <input id="wfDesc" maxlength="300" placeholder="What this workflow does" value="${esc(wf.description || "")}"></div>
    <div class="field"><label>Flow</label>
      <div id="wfTree" class="wft"></div>
      <div class="wf-add-row">
        <select id="wfAddSel"><option value="">Add a step…</option>${A.agents.map((a) => `<option value="${esc(a.id)}">${esc(a.name)}</option>`).join("")}</select>
        <button class="btn" id="wfAddBtn">Add</button></div></div></div>`;

  function renderTree() {
    const tree = $("wfTree");
    const lanes = steps.map((_, i) => wfBackTargets(steps, i).length > 0);
    const laneCount = lanes.filter(Boolean).length;
    tree.style.setProperty("--lanes", laneCount);
    tree.innerHTML = `<div class="wft-end">Brief</div>` + (steps.length ? "" :
      `<div class="femp" style="padding:10px 0;font-size:var(--t-sm)">No steps yet — add agents below.</div>`);
    steps.forEach((s, i) => {
      const ag = A.agents.find((a) => a.id === s.agent);
      const back = wfBackTargets(steps, i);
      const earlier = [...new Set(steps.slice(0, i).map((x) => x.agent))];
      const node = document.createElement("div");
      node.className = "wfn" + (open === i ? " open" : ""); node.dataset.idx = i;
      node.innerHTML = `
        <div class="wfn-head">
          <span class="wfn-num" style="background:${hueOf(s.agent)}">${i + 1}</span>
          <div class="wfn-main"><div class="wfn-name">${esc(ag?.name || s.agent)}${ag ? "" : ` <span class="wfn-warn">missing agent</span>`}</div>
            <div class="wfn-chips"><span class="wfc${s.confidence === null ? "" : " set"}">${esc(wfConfLabel(s.confidence))}</span>
              ${back.length ? `<span class="wfc back">↩ ${esc(back.map((k) => wfAgentName(steps[k].agent)).join(", "))}</span>` : ""}</div></div>
          <div class="wf-step-btns">
            <button class="btn wf-up" title="Move up"${i === 0 ? " disabled" : ""}>↑</button>
            <button class="btn wf-dn" title="Move down"${i === steps.length - 1 ? " disabled" : ""}>↓</button>
            <button class="btn wf-rm" title="Remove">✕</button></div></div>
        ${open === i ? `<div class="wfn-edit">
          <label>Agent<select class="wfe-agent">${A.agents.map((a) => `<option value="${esc(a.id)}"${a.id === s.agent ? " selected" : ""}>${esc(a.name)}</option>`).join("")}</select></label>
          <label>Decides by itself when at least
            <select class="wfe-conf">${WF_CONF.map(([v, l]) => `<option value="${v ?? ""}"${(s.confidence ?? null) === v ? " selected" : ""}>${esc(v === null ? `Default (${A.decideDefault ?? 80}%)` : l)}</option>`).join("")}</select>
            <small>sure; below that it notifies you and waits.</small></label>
          <div class="wfe-back"><span>Can send work back to</span>${earlier.length ? earlier.map((id) =>
            `<label class="tick"><input type="checkbox" value="${esc(id)}"${s.send_back === null || s.send_back.includes(id) ? " checked" : ""}> ${esc(wfAgentName(id))}</label>`).join("")
            : `<small>Nothing: it's the first step.</small>`}</div></div>` : ""}`;
      node.querySelector(".wfn-head").onclick = (e) => { if (e.target.closest("button")) return; open = open === i ? null : i; renderTree(); };
      const move = (to) => { [steps[i], steps[to]] = [steps[to], steps[i]]; if (open === i) open = to; else if (open === to) open = i; renderTree(); };
      node.querySelector(".wf-up").onclick = () => move(i - 1);
      node.querySelector(".wf-dn").onclick = () => move(i + 1);
      node.querySelector(".wf-rm").onclick = () => { steps.splice(i, 1); open = null; renderTree(); };
      if (open === i) {
        node.querySelector(".wfe-agent").onchange = (e) => { s.agent = e.target.value; renderTree(); };
        node.querySelector(".wfe-conf").onchange = (e) => { s.confidence = e.target.value === "" ? null : Number(e.target.value); renderTree(); };
        node.querySelectorAll(".wfe-back input").forEach((cb) => cb.onchange = () => {
          const ticked = [...node.querySelectorAll(".wfe-back input:checked")].map((x) => x.value);
          s.send_back = ticked.length === earlier.length ? null : ticked; renderTree();
        });
      }
      tree.appendChild(node);
    });
    if (steps.length) tree.insertAdjacentHTML("beforeend", `<div class="wft-end">Done</div>`);
    requestAnimationFrame(() => drawBranches(tree, lanes));
  }

  // Send-back branches: one lane per step that can send work back, drawn to the right of the
  // nodes, with an arrow into each step it can return work to.
  function drawBranches(tree, lanes) {
    tree.querySelector("svg")?.remove();
    const nodes = [...tree.querySelectorAll(".wfn")];
    if (!nodes.length || !lanes.some(Boolean)) return;
    const W = tree.clientWidth, H = tree.scrollHeight, LANE = 12;
    const right = nodes[0].offsetLeft + nodes[0].offsetWidth;
    const mid = (n) => n.offsetTop + Math.min(n.offsetHeight, 52) / 2;
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", "wft-branches"); svg.setAttribute("width", W); svg.setAttribute("height", H);
    svg.innerHTML = `<defs><marker id="wfArrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0 8 4 0 8z" fill="currentColor"/></marker></defs>`;
    let lane = 0;
    steps.forEach((_, i) => {
      if (!lanes[i]) return;
      const x = right + 10 + LANE * lane++, from = mid(nodes[i]);
      const g = document.createElementNS(ns, "g");
      g.setAttribute("class", "br" + (open === i ? " hot" : ""));
      g.style.color = hueOf(steps[i].agent);
      const targets = wfBackTargets(steps, i);
      const top = Math.min(...targets.map((k) => mid(nodes[k])));
      let d = `M${right} ${from} H${x} V${top}`;
      g.innerHTML = `<title>${esc(wfAgentName(steps[i].agent))} can send work back (up to 2× each)</title><path d="${d}" fill="none"/>`;
      for (const k of targets) {
        const p = document.createElementNS(ns, "path");
        p.setAttribute("d", `M${x} ${mid(nodes[k])} H${right + 2}`); p.setAttribute("fill", "none");
        p.setAttribute("marker-end", "url(#wfArrow)"); g.appendChild(p);
      }
      svg.appendChild(g);
    });
    tree.appendChild(svg);
  }

  renderTree();
  const addStep = () => { const v = $("wfAddSel").value; if (!v) return; steps.push(wfStep(v)); $("wfAddSel").value = ""; open = steps.length - 1; renderTree(); };
  $("wfAddSel").onchange = addStep; $("wfAddBtn").onclick = addStep;
  const btns = [["Back", () => { A.view = null; renderAgents(); }]];
  if (!isNew) btns.push(["Delete", async () => {
    if (!confirm(`Delete "${wf.name}"?`)) return;
    await post("/api/workflows/delete", { id: wf.id }); A.view = null; await loadAgents(); renderAgents();
  }]);
  btns.push(["Save", async () => {
    const name = $("wfName").value.trim(); if (!name) { $("wfName").focus(); return; }
    if (!steps.length) { alert("Add at least one step."); return; }
    const r = await post("/api/workflows/save", { workflow: { id: wf.id || "", name, description: $("wfDesc").value.trim(), steps } });
    if (!r.ok) return; A.view = null; await loadAgents(); renderAgents();
  }, true]);
  setFoot("Click a step to set its confidence and where it can send work back. ↩ lines show those branches.", btns);
}

function renderWorkflowStart() {
  const wf = A.view.workflow, body = $("abody");
  const wsteps = (wf.steps || []).map(wfStep), names = wsteps.map((s, i) => wfAgentName(s.agent) + (wfBackTargets(wsteps, i).length ? " ↩" : ""));
  body.innerHTML = `<div class="aform">
    <div style="margin-bottom:4px"><b style="font-size:var(--t-base)">${esc(wf.name)}</b></div>
    ${wf.description ? `<div style="color:var(--muted);font-size:var(--t-sm);margin-bottom:8px">${esc(wf.description)}</div>` : ""}
    <div class="wfchain" style="margin-bottom:16px">${names.map((n) => `<span class="wfstep">${esc(n)}</span>`).join('<span class="wfarr">→</span>')}</div>
    <div class="field"><label for="wfrBrief">Brief</label>
      <textarea id="wfrBrief" placeholder="What should the team do? Be specific about the feature, product, or task." style="min-height:100px"></textarea></div>
    <div class="field"><label for="wfrFolder">Project folder <small style="font-weight:400;color:var(--muted)">(optional)</small></label>
      <input id="wfrFolder" placeholder="e.g. ~/projects/myapp"></div></div>`;
  setTimeout(() => $("wfrBrief")?.focus(), 50);
  setFoot("", [["Back", () => { A.view = null; renderAgents(); }],
    ["Start team run", async () => {
      const brief = $("wfrBrief").value.trim(); if (!brief) { $("wfrBrief").focus(); return; }
      const r = await post("/api/tasks/start", { agent_id: "__team__", request: brief, folder: $("wfrFolder").value.trim(), roles: wf.steps });
      if (!r.ok) { add("notice err", (await r.json().catch(() => ({}))).error || "Couldn't start"); return; }
      A.view = null; A.tab = "tasks"; await loadAgents(); renderAgents();
    }, true]]);
}
function onTaskEvent(m) {
  const i = A.tasks.findIndex((t) => t.id === m.task.id);
  if (i >= 0) A.tasks[i] = m.task; else A.tasks.unshift(m.task);
  updateAgentCount();
  clearTimeout(A.missionTimer); A.missionTimer = setTimeout(renderMission, 150);
  if (!$("agentsDrawer").classList.contains("open")) return;
  clearTimeout(A.refreshTimer);
  A.refreshTimer = setTimeout(async () => {
    if (A.view?.type === "task" && A.view.id === m.task.id) { await openTask(m.task.id); }
    else if (!A.view && A.tab === "tasks") {
      const typing = document.activeElement?.id === "ntReq";   // don't wipe a half-typed task
      if (!typing) renderAgents();
    }
  }, 250);
}
Promise.all([fetch("/api/tasks").then((r) => r.json()), fetch("/api/agents").then((r) => r.json()), fetch("/api/workflows").then((r) => r.json()).catch(() => ({ workflows: [] }))])
  .then(([d, a, w]) => { A.tasks = d.tasks || []; A.agents = a.agents || []; A.skills = a.skills || {}; A.team = a.team || []; A.workflows = w.workflows || [];
                         updateAgentCount(); renderMission(); }).catch(() => {});

// ---------------------------------------------------------------- background work
// One card per job, newest and active first. A team run shows its stops, each agent in its own
// colour; on a narrow screen it all folds into a one-line bar above the conversation.
const RECENT_MS = 8 * 60 * 1000;
const ACTIVE = new Set(["running", "queued"]);
const ON_HOLD = new Set(["paused", "interrupted"]);
function progressOf(t) {
  if (t.status === "done") return 1;
  if (t.status !== "running") return 0;
  if (t.plan_len) return Math.min(.97, (t.plan_done + .35) / t.plan_len);
  return Math.min(.9, .06 + (t.steps || 0) / Math.max(8, (t.max_steps || 30) * .6));
}
function hueOf(key) {   // a steady natural colour per agent
  let h = 0; for (const ch of String(key || "")) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return `var(--a${(h % 7) + 1})`;
}
const recent = (t) => t.status !== "cancelled" &&   // cancelled work leaves the panel straight away
  (ACTIVE.has(t.status) || ON_HOLD.has(t.status) || (Date.now() - new Date(t.finished || t.created) < RECENT_MS));
const stepText = (t) => t.status === "running" && t.plan_len ? `step ${Math.min(t.plan_done + 1, t.plan_len)} of ${t.plan_len}` : t.status;
function workItems() {
  const runs = new Map(), solos = [], items = [];
  for (const t of A.tasks) {
    if (t.chain) { if (!runs.has(t.chain.run)) runs.set(t.chain.run, []); runs.get(t.chain.run).push(t); }
    else if (recent(t)) solos.push(t);
  }
  const nameOf = (id) => (A.agents.find((a) => a.id === id) || {}).name;
  for (const ts of runs.values()) {
    ts.sort((a, b) => a.chain.pos - b.chain.pos);
    const last = ts[ts.length - 1];
    const live = ts.some((t) => ACTIVE.has(t.status) || ON_HOLD.has(t.status));
    // a run that stopped part-way (a stage cancelled, or removed) has ended: leave the panel
    const endedEarly = !live && (last.status === "cancelled" || (last.status === "done" && last.chain.pos < last.chain.len));
    if (!ts.some(recent) || endedEarly) continue;
    const c = last.chain, byPos = new Map(ts.map((t) => [t.chain.pos, t]));
    const roles = c.roles?.length ? c.roles : (A.team?.length === c.len && A.team.every(nameOf)) ? A.team.map(nameOf)
      : Array.from({ length: c.len }, (_, k) => (byPos.get(k + 1) || {}).agent_name || "Next");
    const current = ts.find((t) => ACTIVE.has(t.status) || ON_HOLD.has(t.status)) || ts.find((t) => ["failed", "cancelled"].includes(t.status));
    const state = current ? (ON_HOLD.has(current.status) ? "held" : current.status) : "finished";
    const done = ts.filter((t) => t.status === "done").length;
    const pct = Math.round(((done + (current?.status === "running" ? progressOf(current) : 0)) / roles.length) * 100);
    items.push({ key: "run:" + c.run, state, task: current || last, roles, byPos, done, pct, team: true,
                 title: "Team", brief: c.brief || ts[0].request, current, last });
  }
  for (const t of solos) {
    const state = ON_HOLD.has(t.status) ? "held" : ACTIVE.has(t.status) ? t.status : t.status === "failed" ? "failed" : "finished";
    items.push({ key: "task:" + t.id, state, task: t, title: t.agent_name, brief: t.request, pct: Math.round(progressOf(t) * 100) });
  }
  const order = { running: 0, queued: 1, held: 2, failed: 3 };
  items.sort((a, b) => (order[a.state] ?? 4) - (order[b.state] ?? 4));
  return items;
}
function cardHtml(x) {
  const t = x.task;
  if (x.team) {
    const stops = x.roles.map((role, k) => {
      const st = x.byPos.get(k + 1)?.status || "pending";
      const tag = st === "done" ? "done" : st === "running" ? stepText(x.byPos.get(k + 1)) : ON_HOLD.has(st) ? st : st === "queued" ? "next" : st === "pending" ? "" : st;
      return `<li class="${st}" style="--hue:var(--a${(k % 7) + 1})"><span class="dt"></span>${esc(role)}<em>${esc(tag)}</em></li>`;
    }).join("");
    const now = x.current ? (x.current.status === "queued" ? "Waiting for a free slot" : ON_HOLD.has(x.current.status)
      ? `${x.current.agent_name} is ${x.current.status}; the rest of the team waits` : x.current.latest || "Starting…")
      : (x.last.result || "").split("\n")[0];
    return `<button class="wcard team ${x.state}" data-task="${x.task.id}">
      <div class="wtop"><span class="wn">Team</span><span class="pill ${x.current?.status || "done"}">${x.done} of ${x.roles.length}</span></div>
      <div class="wbrief">${esc(x.brief)}</div>
      ${x.state === "finished" ? "" : `<ol class="stops">${stops}</ol>`}
      <div class="wbar" style="--p:${x.pct}%"><u></u></div>
      <div class="wnow">${x.current ? `<b>${esc(x.current.agent_name)}</b>` : ""}<span>${esc(now)}</span></div>
    </button>`;
  }
  const line = ON_HOLD.has(t.status) ? `${t.status === "paused" ? "Paused" : "Interrupted"}: open to resume`
    : t.status === "queued" ? "Waiting to start" : t.status === "running" ? (t.latest || "Working…")
    : t.status === "done" ? (t.result || "Done").split("\n")[0] : t.error || t.status;
  return `<button class="wcard ${x.state}" data-task="${t.id}">
    <div class="wtop"><span class="ad" style="background:${hueOf(t.agent_id)}"></span><span class="wn">${esc(t.agent_name)}</span><span class="pill ${t.status}">${esc(t.status === "running" ? stepText(t) : t.status)}</span></div>
    <div class="wbrief">${esc(t.request)}</div>
    <div class="wbar" style="--p:${x.pct}%"><u></u></div>
    <div class="wnow"><span>${esc(line)}</span></div>
  </button>`;
}
function renderMission() {
  const main = $("main"), list = $("rlist"); if (!list) return;
  const items = workItems();
  const running = A.tasks.filter((t) => t.status === "running"), queued = A.tasks.filter((t) => t.status === "queued");
  const held = A.tasks.filter((t) => ON_HOLD.has(t.status)), busy = running.length + queued.length > 0;
  main.classList.toggle("has-rail", items.length > 0);
  // narrow screens: one line
  const bar = $("workbar");
  if (!items.length) { bar.hidden = true; list.innerHTML = ""; $("railHead").innerHTML = ""; return; }
  const lead = items[0];
  const leadText = lead.team ? (lead.current ? `${lead.current.agent_name} · ${lead.done} of ${lead.roles.length}` : "finished")
    : `${lead.task.agent_name} · ${lead.task.status === "running" ? stepText(lead.task) : lead.task.status}`;
  bar.hidden = false; bar.className = "workbar" + (held.length && !busy ? " held" : "");
  bar.innerHTML = `<span class="ad"></span><b>${busy ? `${running.length || queued.length} ${running.length ? "working" : "waiting"}` : held.length ? `${held.length} paused` : "All done"}</b>
    <span>${esc(lead.team ? "Team: " : "")}${esc(leadText)}${items.length > 1 ? ` · +${items.length - 1} more` : ""}</span>
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>`;
  bar.onclick = () => openAgents("tasks");
  bar.setAttribute("aria-label", "Background work: open Agents");
  $("railHead").innerHTML = `<div class="rt">Background work</div>
    <div class="rc">${running.length ? `<b>${running.length} working</b>` : ""}${queued.length ? `<span>${queued.length} waiting</span>` : ""}
      ${held.length ? `<i>${held.length} paused</i>` : ""}${!busy && !held.length ? `<span>All done</span>` : ""}</div>
    ${busy || held.length ? `<div class="rbtns">${busy ? `<button class="btn" data-all="pause">Pause all</button>` : ""}${held.length ? `<button class="btn" data-all="resume">Resume all</button>` : ""}</div>` : ""}`;
  $("railHead").querySelectorAll("[data-all]").forEach((el) => el.onclick = () => post("/api/tasks/all", { action: el.dataset.all }));
  list.innerHTML = items.map(cardHtml).join("");
  list.querySelectorAll("[data-task]").forEach((el) => el.onclick = () => openAgents("tasks").then(() => openTask(el.dataset.task)));
}
setInterval(renderMission, 30000);   // let finished work fade out   // let finished work fade out

// ---------------------------------------------------------------- personality
let P = null, POPT = null;
async function openPersona() {
  const r = await fetch("/api/profile"); const d = await r.json();
  P = d.profile; POPT = d.options;
  $("pUser").value = P.user_name; $("pName").value = P.assistant_name; $("pCustom").value = P.custom;
  renderPersona();
  showPane("personaDrawer");
}
function renderPersona() {
  const st = $("pStyles"); st.innerHTML = "";
  for (const o of POPT.styles) {
    const b = document.createElement("button"); b.className = "style" + (P.style === o.id ? " on" : "");
    b.textContent = o.label; const sm = document.createElement("small"); sm.textContent = o.hint; b.appendChild(sm);
    b.onclick = () => { P.style = o.id; renderPersona(); }; st.appendChild(b);
  }
  for (const [key, el] of [["humour", "pHumour"], ["length", "pLength"]]) {
    const seg = $(el); seg.innerHTML = "";
    for (const o of POPT[key]) {
      const b = document.createElement("button"); b.textContent = o.label; b.className = P[key] === o.id ? "on" : "";
      b.onclick = () => { P[key] = o.id; renderPersona(); }; seg.appendChild(b);
    }
  }
}
$("pCancel").onclick = closeDrawers;
$("pSave").onclick = async () => {
  P.user_name = $("pUser").value.trim(); P.assistant_name = $("pName").value.trim() || P.assistant_name;
  P.custom = $("pCustom").value.trim();
  await post("/api/profile", { profile: P }); flashSaved($("pSave"));
};

// ---------------------------------------------------------------- voices
let V = null, vSel = { engine: "say", mac_voice: "", kokoro_voice: "", speed: 1 };
const PLAY_ICON = '<svg viewBox="0 0 12 12" fill="currentColor"><path d="M2 1l9 5-9 5z"/></svg>';
async function openVoices(refresh) {
  const r = await fetch("/api/voices");
  if (!r.ok) { add("notice err", "Voice output isn't available."); return; }
  V = await r.json();
  if (!refresh) vSel = { engine: V.engine, mac_voice: V.mac_voice, kokoro_voice: V.kokoro_voice, speed: V.speed };
  $("tabSay").disabled = !V.say_available; $("tabKokoro").disabled = !V.kokoro_available;
  $("tabKokoro").title = V.kokoro_available ? "" : "Install with: pip install kokoro-onnx";
  $("vspeed").value = vSel.speed; $("vspeedOut").textContent = (+vSel.speed).toFixed(2) + "×";
  renderVoices();
  showPane("voiceDrawer");
}
function renderVoices() {
  $("tabSay").className = vSel.engine === "say" ? "on" : "";
  $("tabKokoro").className = vSel.engine === "kokoro" ? "on" : "";
  const list = $("vlist"), tip = $("vtip"); list.innerHTML = ""; tip.innerHTML = "";
  let items = [];
  if (vSel.engine === "say") {
    if (!V.mac_voices.some((v) => v.quality === "Premium")) {
      tip.innerHTML = `<div class="tip"><b>Get Siri-quality voices (free):</b> open System Settings → Accessibility → Spoken Content → System voice → <i>Manage Voices…</i> → English, and download one marked <b>Premium</b>, e.g. <b>Jamie</b> or <b>Serena</b> (British). Then click <i>Refresh list</i>.<br><button class="btn" id="openVs">Open Accessibility settings</button></div>`;
      $("openVs").onclick = () => post("/api/open_voice_settings");
    }
    items = V.mac_voices.map((v) => ({ id: v.name, title: v.name.replace(/ \((Premium|Enhanced)\)$/, ""), sub: v.accent, badge: v.quality }));
  } else {
    items = V.kokoro_voices.map((v) => ({ id: v.id, title: v.name, sub: v.accent, badge: "" }));
  }
  const selected = vSel.engine === "say" ? vSel.mac_voice : vSel.kokoro_voice;
  for (const it of items) {
    const row = document.createElement("div"); row.className = "vrow" + (it.id === selected ? " sel" : "");
    const play = document.createElement("button"); play.className = "play"; play.innerHTML = PLAY_ICON; play.title = "Hear a sample";
    play.onclick = (e) => { e.stopPropagation(); post("/api/voice/preview", { engine: vSel.engine, voice: it.id, speed: +$("vspeed").value }); };
    const n = document.createElement("div"); n.className = "vn"; n.textContent = it.title;
    const sm = document.createElement("small"); sm.textContent = it.sub; n.appendChild(sm);
    row.append(play, n);
    if (it.badge) { const b = document.createElement("span"); b.className = "badge " + it.badge; b.textContent = it.badge; row.appendChild(b); }
    row.onclick = () => { if (vSel.engine === "say") vSel.mac_voice = it.id; else vSel.kokoro_voice = it.id; renderVoices(); };
    list.appendChild(row);
  }
  if (!items.length) list.innerHTML = '<div class="femp">No voices found.</div>';
}
$("tabSay").onclick = () => { vSel.engine = "say"; renderVoices(); };
$("tabKokoro").onclick = () => { vSel.engine = "kokoro"; renderVoices(); };
$("vspeed").oninput = () => { vSel.speed = +$("vspeed").value; $("vspeedOut").textContent = vSel.speed.toFixed(2) + "×"; };
$("vRefresh").onclick = () => openVoices(true);
$("vCancel").onclick = () => { post("/api/stop"); closeDrawers(); };
$("vSave").onclick = async () => { await post("/api/voice/set", vSel); post("/api/stop"); flashSaved($("vSave"), "In use ✓"); };

// ---------------------------------------------------------------- model
let MD = null;   // {providers, chat, agent, can_edit_keys}
const PNAME = { ollama: "Ollama", gemini: "Gemini", openai: "OpenAI", anthropic: "Claude" };
function splitRef(ref) { const i = (ref || "").indexOf("/"); const p = ref.slice(0, i); return i > 0 && PNAME[p] ? [p, ref.slice(i + 1)] : ["ollama", ref || ""]; }
function modelName(ref) { const [p, m] = splitRef(ref); return p === "ollama" ? m : `${m} · ${PNAME[p]}`; }
function setModelLabel(label, ref) {
  if (!label) { $("model").textContent = "starting up…"; return; }
  const [p, m] = splitRef(ref || "");
  $("model").textContent = ref ? (p === "ollama" ? `local · ${m}` : `${PNAME[p]} · ${m}`) : `local · ${label}`;
  $("modelDot").className = ref && p !== "ollama" ? "cloud" : "";
}
let MD_STATUS = 0;
async function loadModels(refresh) {
  const r = await fetch("/api/models" + (refresh ? "?refresh=1" : "")); MD_STATUS = r.status;
  MD = r.ok ? await r.json() : null; return MD;
}
// mode: "chat" | "agents" (first option = same as chat) | "agent-default" (first option = agents' default)
function fillModelSelect(sel, value, mode) {
  const build = () => {
    sel.innerHTML = "";
    if (mode !== "chat") {
      const o = document.createElement("option"); o.value = "";
      const agentDefault = MD?.agent || MD?.chat || "";
      o.textContent = mode === "agents" ? `Same as chat (${modelName(MD?.chat || "")})` : `Default (${modelName(agentDefault)})`;
      sel.appendChild(o);
    }
    let found = value === "" && mode !== "chat";
    for (const p of MD?.providers || []) {
      const g = document.createElement("optgroup");
      g.label = p.configured ? (p.error ? `${p.name}: ${p.error}` : p.name) : `${p.name}: add an API key in Settings → Models`;
      for (const m of p.models) {
        const o = document.createElement("option"); o.value = `${p.id}/${m}`; o.textContent = m;
        if (o.value === value || (p.id === "ollama" && m === value)) { o.selected = true; found = true; }
        g.appendChild(o);
      }
      if (!p.models.length) { const o = document.createElement("option"); o.disabled = true; o.textContent = p.configured ? "(no models found)" : "(not set up)"; g.appendChild(o); }
      sel.appendChild(g);
    }
    if (!found && value) {   // e.g. a model whose key was removed: keep showing it
      const o = document.createElement("option"); o.value = value; o.textContent = modelName(value) + " (unavailable)"; o.selected = true; sel.prepend(o);
    }
    if (value === "" && mode !== "chat") sel.value = "";
  };
  if (MD) build(); else { sel.innerHTML = "<option>Loading…</option>"; loadModels().then(build); }
}
// ---- Models tab: Overview + one child tab per provider, each with collapsible sections
let MSUB = (() => { try { return localStorage.getItem("atlas.modelsSub") || "overview"; } catch { return "overview"; } })();
const MOPEN = new Set((() => { try { return JSON.parse(localStorage.getItem("atlas.modelsOpen") || "null"); } catch { return null; } })()
  || ["ollama:installed", "ollama:download", "gemini:models", "openai:models", "anthropic:models"]);
const saveOpen = () => { try { localStorage.setItem("atlas.modelsOpen", JSON.stringify([...MOPEN])); } catch {} };
const GB = (b) => (b / 2 ** 30).toFixed(1);
const SHORT = { ollama: "Ollama", gemini: "Gemini", openai: "OpenAI", anthropic: "Claude" };

function provState(p) {   // ok | err | off
  if (p.error) return "err";
  return p.configured ? "ok" : "off";
}
function provSummary(p) {
  const shown = p.all.filter((m) => m.shown).length;
  if (p.local) return p.error ? p.error : `${shown} of ${p.all.length} models shown` +
    (MD.ollama ? ` · ${Object.keys(MD.ollama.loaded).length} loaded` : "");
  if (!p.configured) return "No API key";
  if (p.error) return p.error;
  if (p.key_source === "ant") return `ant login · ${shown} of ${p.all.length} models shown`;
  return `Key ${p.key_hint}${p.key_source === "environment" ? " (environment)" : ""} · ${shown} of ${p.all.length} models shown`;
}
function renderModels() {
  const b = $("mdBody");
  if (!MD) {
    b.innerHTML = MD_STATUS === 404
      ? `<div class="femp"><b>Atlas needs a restart to finish updating.</b><br>The running copy is older than this screen.<br>Quit Atlas (⌘Q, or Ctrl+C in Terminal) and open it again.</div>`
      : '<div class="femp">Atlas is still starting up. Try again in a moment.</div>';
    return;
  }
  if (MSUB !== "overview" && !MD.providers.some((p) => p.id === MSUB)) MSUB = "overview";
  const tabs = [{ id: "overview", label: "Overview" }, ...MD.providers.map((p) => ({ id: p.id, label: SHORT[p.id] || p.name, st: provState(p) }))];
  b.innerHTML = `<div class="subtabs">${tabs.map((t) =>
      `<button data-sub="${t.id}" class="${t.id === MSUB ? "on" : ""}">${t.st ? `<i class="sd ${t.st}"></i>` : ""}${esc(t.label)}</button>`).join("")}</div>
    <div id="mdSub"></div>`;
  b.querySelectorAll(".subtabs button").forEach((x) => x.onclick = () => {
    MSUB = x.dataset.sub; try { localStorage.setItem("atlas.modelsSub", MSUB); } catch {}
    renderModels(); $("mdBody").scrollTop = 0;
  });
  const sub = $("mdSub");
  if (MSUB === "overview") return renderOverview(sub);
  const p = MD.providers.find((q) => q.id === MSUB);
  if (p.local) renderOllama(sub, p); else renderCloud(sub, p);
}

// a collapsible section; remembers whether you left it open
function section(parent, id, title, right, build) {
  const d = document.createElement("details"); d.className = "msec"; d.open = MOPEN.has(id);
  d.innerHTML = `<summary><b>${esc(title)}</b><span class="sumr">${right || ""}</span></summary><div class="msecb"></div>`;
  d.addEventListener("toggle", () => { d.open ? MOPEN.add(id) : MOPEN.delete(id); saveOpen(); });
  build(d.querySelector(".msecb"));
  parent.appendChild(d);
  return d;
}

// ---- Overview: which model for chat and agents, and the providers at a glance
function renderOverview(el) {
  el.innerHTML = `
    <div class="mdsec mdgrid">
      <div><h3>Chat</h3><p>Answers you when you talk or type.</p><select class="mdsel" id="mdChat"></select></div>
      <div><h3>Background agents</h3><p>Default for agents and the team. Override per agent in Agents → Edit.</p><select class="mdsel" id="mdAgent"></select></div>
    </div>
    <div class="mdsec"><h3>Providers</h3><p>Open one to add an API key or choose which of its models appear in the lists above.</p><div class="plist" id="plist"></div></div>
    <div class="mnote">Cloud models get your messages, plus anything their tools read for them (files in shared folders, history searches), and
      each provider charges per use. Ollama keeps everything on this Mac. Local agents wait while Atlas is answering you; cloud ones keep going.</div>`;
  fillModelSelect($("mdChat"), MD.chat, "chat");
  fillModelSelect($("mdAgent"), MD.agent || "", "agents");
  $("mdChat").onchange = async (e) => {
    const r = await post("/api/models/select", { chat: e.target.value }); const j = await r.json();
    if (!r.ok) { alert(j.error); e.target.value = MD.chat; return; }
    MD.chat = j.chat; setModelLabel(j.chat_label, j.chat); fillModelSelect($("mdAgent"), MD.agent || "", "agents");
  };
  $("mdAgent").onchange = async (e) => { await post("/api/models/select", { agent: e.target.value }); MD.agent = e.target.value; };
  for (const p of MD.providers) {
    const r = document.createElement("button"); r.className = "prow";
    r.innerHTML = `<i class="sd ${provState(p)}"></i><b>${esc(p.name)}</b><span>${esc(provSummary(p))}</span><em>›</em>`;
    r.onclick = () => { MSUB = p.id; try { localStorage.setItem("atlas.modelsSub", MSUB); } catch {} renderModels(); };
    $("plist").appendChild(r);
  }
}

// ---- the tick-box list of a provider's models (shown in pickers or not)
function modelList(box, p, { extra, wide } = {}) {
  const head = document.createElement("div"); head.className = "mtools";
  head.innerHTML = `<span>Tick the ones you want in the model lists.</span><span class="sp"></span><span>Show:</span><button class="lk" data-a="all">all</button><button class="lk" data-a="none">none</button>`;
  const list = document.createElement("div"); list.className = "mlist" + (wide ? " wide" : "");
  const setShown = async (models, on) => {
    await post("/api/models/show", { refs: models.map((m) => `${p.id}/${m.name}`), shown: on });
    models.forEach((m) => { m.shown = on; }); draw();
    p.models = p.all.filter((m) => m.shown).map((m) => m.name);
    const s = box.closest(".msec")?.querySelector(".sumr"); if (s) s.textContent = `${p.models.length} of ${p.all.length} shown`;
  };
  const draw = () => {
    list.innerHTML = "";
    if (!p.all.length) { list.innerHTML = `<div class="pmsg">${p.local ? "No models installed yet. Download one below." : "No models found."}</div>`; return; }
    for (const m of p.all) {
      const row = document.createElement("label"); row.className = m.shown ? "" : "off"; row.title = m.name;
      row.innerHTML = `<input type="checkbox" ${m.shown ? "checked" : ""}><span>${esc(m.name)}</span>` +
        (m.custom ? '<em class="ctag">added</em><button class="x" title="Remove">×</button>' : "") + (extra ? extra(m) : "");
      row.querySelector("input").onchange = (e) => setShown([m], e.target.checked);
      const x = row.querySelector(".x");
      if (x) x.onclick = async (e) => { e.preventDefault(); await post("/api/models/custom_remove", { ref: `${p.id}/${m.name}` });
        p.all = p.all.filter((o) => o !== m); draw(); };
      const mini = row.querySelector(".mini");
      if (mini) mini.onclick = async (e) => {
        e.preventDefault(); const L = mini.dataset.loaded === "1";
        mini.textContent = L ? "Unloading…" : "Loading…"; mini.disabled = true;
        await post(`/api/models/${L ? "unload" : "load"}`, { model: m.name });
        if (L) setTimeout(refreshModelsTab, 300);   // loading reports back when it's done
      };
      list.appendChild(row);
    }
  };
  draw();
  head.querySelector('[data-a="all"]').onclick = () => setShown(p.all, true);
  head.querySelector('[data-a="none"]').onclick = () => setShown(p.all, false);
  box.append(head, list);
}

// ---- a cloud provider: API key (or ant login for Anthropic), then its models
function renderCloud(el, p) {
  el.innerHTML = `<div class="phead"><i class="sd ${provState(p)}"></i><div><h3>${esc(p.name)}</h3><p>${esc(provSummary(p))}</p></div></div>`;
  const authTitle = p.id === "anthropic" ? "Authentication" : "API key";
  const authHint = p.key_source === "ant" ? "ant login" : (p.configured ? esc(p.key_hint) : "not set");
  section(el, `${p.id}:key`, authTitle, authHint, (box) => {
    if (!MD.can_edit_keys) { box.innerHTML = `<div class="pmsg">Authentication can only be changed on the Mac itself.</div>`; return; }
    if (p.key_source === "environment") { box.innerHTML = `<div class="pmsg">Set by the ${esc(p.id.toUpperCase())}_API_KEY environment variable. Change it there.</div>`; return; }
    const mk = (label, fn, primary) => {
      const x = document.createElement("button"); x.className = "btn" + (primary ? " primary" : "");
      x.textContent = label; x.onclick = fn; box.querySelector(".pa").appendChild(x); };

    // ant login path (Anthropic only)
    if (p.id === "anthropic" && p.key_source === "ant") {
      box.innerHTML = `<div class="pmsg" style="margin-top:0">Signed in via <b>ant</b>. Models are available.</div><div class="pa"></div>`;
      mk("Sign out", async () => {
        if (!confirm("Sign out of ant? You'll need to sign in again or add an API key to use Claude.")) return;
        await post("/api/models/ant_logout"); await loadModels(true); renderModels(); });
      mk("Switch to API key", () => { box.innerHTML = `<div class="pa"></div>`; showKeyInput(box, p); });
      return;
    }

    // Anthropic not yet configured — offer both options
    if (p.id === "anthropic" && !p.configured) {
      box.innerHTML = `<div class="pmsg" style="margin-top:0">Sign in with your Anthropic account (<b>ant login</b>), or paste an API key.</div><div class="pa"></div>`;
      mk("Sign in with ant", async () => {
        const r = await post("/api/models/ant_login"); const j = await r.json();
        if (!r.ok) { alert(j.error); return; }
        box.innerHTML = `<div class="pmsg">Browser opening for sign-in… Complete it, then click <b>Refresh</b>.</div><div class="pa"></div>`;
        mk("Refresh", async () => { await loadModels(true); renderModels(); }, true);
      }, true);
      mk("Add API key", () => { box.innerHTML = `<div class="pa"></div>`; showKeyInput(box, p); });
      mk("Get a key ↗", () => post("/api/models/open_keys_page", { provider: p.id }));
      return;
    }

    // Standard API key path (all providers, or Anthropic already using a key)
    box.innerHTML = `<div class="pmsg" style="margin-top:0">${p.configured ? "A key is saved in your Mac's Keychain." :
      `Atlas needs an API key from ${esc(p.name)} to use its models. You pay ${esc(p.name.split(" ")[0])} per use.`}</div><div class="pa"></div>`;
    mk(p.configured ? "Replace key" : "Add API key", () => showKeyInput(box, p), !p.configured);
    if (p.configured) mk("Remove key", async () => {
      if (!confirm(`Remove your ${p.name} key? Agents set to use ${p.name} will stop until you add it again.`)) return;
      await post("/api/models/key_delete", { provider: p.id }); await loadModels(true); renderModels(); });
    mk("Get a key ↗", () => post("/api/models/open_keys_page", { provider: p.id }));
    if (p.id === "anthropic") mk("Switch to ant login", async () => {
      const r = await post("/api/models/ant_login"); const j = await r.json();
      if (!r.ok) { alert(j.error); return; }
      box.innerHTML = `<div class="pmsg">Browser opening for sign-in… Complete it, then click <b>Refresh</b>.</div><div class="pa"></div>`;
      mk("Refresh", async () => { await loadModels(true); renderModels(); }, true);
    });
  });
  if (!p.configured) { MOPEN.add(`${p.id}:key`); el.querySelector(".msec").open = true; return; }
  section(el, `${p.id}:models`, "Models", `${p.all.filter((m) => m.shown).length} of ${p.all.length} shown`, (box) => {
    if (p.error) box.innerHTML = `<div class="pmsg err" style="margin-top:0">${esc(p.error)}</div>`;
    modelList(box, p);
  });
  section(el, `${p.id}:custom`, "Add a model that isn't listed", "", (box) => {
    box.innerHTML = `<div class="pmsg" style="margin-top:0">For a new or preview model, type its exact ID as ${esc(p.name)} writes it.</div>
      <div class="minput"><input placeholder="e.g. ${esc(p.all[0]?.name || "model-id")}" spellcheck="false"><button class="btn">Add</button></div><div class="pmsg"></div>`;
    const inp = box.querySelector("input"), msg = box.querySelectorAll(".pmsg")[1];
    const add = async () => {
      const v = inp.value.trim(); if (!v) return;
      const r = await post("/api/models/custom_add", { ref: `${p.id}/${v}` }); const j = await r.json();
      if (!r.ok) { msg.className = "pmsg err"; msg.textContent = j.error; return; }
      MOPEN.add(`${p.id}:models`); saveOpen(); await loadModels(); renderModels();
    };
    box.querySelector("button").onclick = add; inp.onkeydown = (e) => { if (e.key === "Enter") add(); };
  });
}

// ---- Ollama: installed models (load/unload), downloads, memory rules, address
function renderOllama(el, p) {
  const O = MD.ollama || { loaded: {}, installed: {}, used: 0, config: null, events: [], pulls: {} }, cfg = O.config;
  el.innerHTML = `<div class="phead"><i class="sd ${provState(p)}"></i><div><h3>${esc(p.name)}</h3><p>${esc(provSummary(p))}</p></div></div>`;
  if (p.error) el.insertAdjacentHTML("beforeend", `<div class="pmsg err">Can't reach Ollama: ${esc(p.error)}. Is it running? Check the address below.</div>`);
  section(el, "ollama:installed", "Installed models", `${p.all.filter((m) => m.shown).length} of ${p.all.length} shown`, (box) => {
    modelList(box, p, { wide: true, extra: (m) => {
      const L = O.loaded[m.name], size = O.installed[m.name];
      const st = L ? (L.busy ? `<span class="mem busy">● working · ${GB(L.bytes)} GB</span>`
                             : `<span class="mem on">● loaded · ${GB(L.bytes)} GB${L.chat ? " · chat" : ""}</span>`)
                   : `<span class="mem">${size ? GB(size) + " GB on disk" : ""}</span>`;
      return st + `<button class="mini" data-loaded="${L ? 1 : 0}">${L ? "Unload" : "Load"}</button>`;
    } });
  });
  section(el, "ollama:download", "Download a model", "", (box) => {
    box.innerHTML = `<div class="minput" style="margin-top:0"><input placeholder="Name from ollama.com/library, e.g. qwen2.5-coder:14b" spellcheck="false"><button class="btn primary">Download</button><button class="btn" title="Browse Ollama's library">Library ↗</button></div>
      <div id="pulls"></div>`;
    const [inp, go, lib] = [box.querySelector("input"), ...box.querySelectorAll("button")];
    const start = async () => {
      const name = inp.value.trim(); if (!name) return;
      const r = await post("/api/models/pull", { model: name }); const j = await r.json();
      if (!r.ok) { alert(j.error); return; }
      O.pulls[name] = { active: true, status: "starting", pct: 0 }; inp.value = ""; drawPulls();
    };
    go.onclick = start; inp.onkeydown = (e) => { if (e.key === "Enter") start(); };
    lib.onclick = () => post("/api/models/open_keys_page", { provider: "ollama" });
  });
  drawPulls();
  if (cfg) section(el, "ollama:memory", "Memory", `${GB(O.used)} of ${cfg.budget_gb} GB · ${cfg.auto ? "automatic" : "manual"}`, (box) => {
    const pct = Math.min(100, 100 * O.used / (cfg.budget_gb * 2 ** 30));
    const dim = cfg.auto ? "" : "opacity:.45;pointer-events:none";
    box.innerHTML = `<div class="membar" style="margin-top:0"><b style="width:${pct}%"></b></div>
      <div class="pmsg" style="margin:0">${GB(O.used)} GB of ${cfg.budget_gb} GB in use by models (this Mac has ${cfg.ram_gb} GB).</div>
      <div class="memrow"><label><input type="checkbox" class="oAuto" ${cfg.auto ? "checked" : ""}> Load and unload models automatically</label></div>
      <div class="memrow dimmable" style="${dim}">
        <label>Unload after <select class="oIdle">${[[5,"5 min"],[10,"10 min"],[30,"30 min"],[60,"1 hour"],[0,"never"]].map(([v,l]) => `<option value="${v}" ${cfg.idle_minutes == v ? "selected" : ""}>${l}</option>`).join("")}</select> unused</label>
        <label><input type="checkbox" class="oKeep" ${cfg.keep_chat ? "checked" : ""}> Keep the chat model loaded</label></div>
      <div class="memrow dimmable" style="${dim}">Memory for models
        <input type="range" class="oBudget" min="4" max="${Math.max(8, Math.floor(cfg.ram_gb - 4))}" step="0.5" value="${cfg.budget_gb}" style="flex:1;min-width:120px">
        <output style="font:12px var(--mono);width:56px;text-align:right">${cfg.budget_gb} GB</output></div>
      <div class="pmsg">When a model is needed and won't fit, idle ones are unloaded first (oldest first, the chat model last). A model that's answering is never unloaded.</div>
      ${O.events?.length ? `<div class="mlog">${O.events.slice(-4).map((e) => esc(e.text)).join("<br>")}</div>` : ""}`;
    const saveCfg = async (body) => { const r = await post("/api/models/memory", body); MD.ollama.config = (await r.json()).config; };
    box.querySelector(".oAuto").onchange = async (e) => { await saveCfg({ auto: e.target.checked });
      box.querySelectorAll(".dimmable").forEach((r) => r.style.cssText = e.target.checked ? "" : "opacity:.45;pointer-events:none"); };
    box.querySelector(".oIdle").onchange = (e) => saveCfg({ idle_minutes: +e.target.value });
    box.querySelector(".oKeep").onchange = (e) => saveCfg({ keep_chat: e.target.checked });
    const rng = box.querySelector(".oBudget");
    rng.oninput = () => { rng.nextElementSibling.textContent = rng.value + " GB"; };
    rng.onchange = () => saveCfg({ budget_gb: +rng.value });
  });
  section(el, "ollama:address", "Server address", esc(p.address), (box) => {
    if (!MD.can_edit_keys) { box.innerHTML = `<div class="pmsg">Can only be changed on the Mac itself.</div>`; return; }
    box.innerHTML = `<div class="pmsg" style="margin-top:0">Where Ollama runs: this Mac, or another computer on your network running Ollama.</div>
      <div class="minput"><input value="${esc(p.address)}" spellcheck="false"><button class="btn">Connect</button></div><div class="pmsg"></div>`;
    const msg = box.querySelectorAll(".pmsg")[1];
    box.querySelector("button").onclick = async () => {
      msg.className = "pmsg"; msg.textContent = "Connecting…";
      const r = await post("/api/models/ollama_url", { url: box.querySelector("input").value }); const j = await r.json();
      if (!r.ok) { msg.className = "pmsg err"; msg.textContent = j.error; return; }
      await loadModels(true); renderModels();
    };
  });
}
function drawPulls() {
  const box = document.getElementById("pulls"); if (!box || !MD?.ollama) return;
  box.innerHTML = "";
  for (const [name, p] of Object.entries(MD.ollama.pulls || {})) {
    if (p.status === "done" && !p.warning && p.doneAt && Date.now() - p.doneAt > 8000) continue;
    const el = document.createElement("div"); el.className = "pull" + (p.error ? " err" : "");
    el.innerHTML = p.error ? `${esc(name)}: ${esc(p.error)}`
      : p.status === "done" ? `<span style="color:var(--mint)">${esc(name)} downloaded ✓</span>${p.warning ? `<br><span style="color:var(--amber)">${esc(p.warning)}</span>` : ""}`
      : `${esc(name)}: ${esc(p.status)}${p.total ? ` · ${p.pct}% of ${GB(p.total)} GB` : ""}<div class="membar"><b style="width:${p.pct || 0}%"></b></div>`;
    box.appendChild(el);
  }
}
let modelsTabTimer = null;
function refreshModelsTab() {
  clearTimeout(modelsTabTimer);
  modelsTabTimer = setTimeout(async () => {
    if (!$("modelDrawer").classList.contains("open")) return;
    const y = $("mdBody").scrollTop; await loadModels(true); renderModels(); $("mdBody").scrollTop = y;
  }, 400);
}
function showKeyInput(box, p) {
  if (box.querySelector(".pk")) return;
  const k = document.createElement("div"); k.className = "pk";
  k.innerHTML = `<input type="password" placeholder="Paste your ${esc(p.name)} API key" autocomplete="off" spellcheck="false"><button class="btn primary">Save</button>`;
  const msg = document.createElement("div"); msg.className = "pmsg";
  msg.textContent = "Stored in your Mac's Keychain. Atlas checks it works before saving.";
  box.append(k, msg);
  const input = k.querySelector("input"), btn = k.querySelector("button"); input.focus();
  const save = async () => {
    btn.disabled = true; msg.className = "pmsg"; msg.textContent = "Checking…";
    const r = await post("/api/models/key", { provider: p.id, key: input.value }); const j = await r.json();
    btn.disabled = false;
    if (!r.ok) { msg.className = "pmsg err"; msg.textContent = j.error; return; }
    MOPEN.add(`${p.id}:models`); MOPEN.delete(`${p.id}:key`); saveOpen(); await loadModels(true); renderModels();
  };
  btn.onclick = save; input.onkeydown = (e) => { if (e.key === "Enter") save(); };
}
async function openModels() {
  showPane("modelDrawer");
  $("mdBody").innerHTML = '<div class="femp">Loading models…</div>';
  await loadModels(); renderModels();
}
let _popOff = null;
async function openModelPop() {
  const pop = $("modelPop");
  if (pop.style.display === "block") { pop.style.display = "none"; return; }
  if (!MD) await loadModels();
  const providers = MD?.providers?.filter((p) => p.configured && p.models.length) || [];
  if (!providers.length) { openSettings("models"); return; }
  pop.innerHTML = "";
  for (const p of providers) {
    const grp = document.createElement("div"); grp.className = "mp-group"; grp.textContent = p.name;
    pop.appendChild(grp);
    for (const m of p.models) {
      const ref = `${p.id}/${m}`;
      const btn = document.createElement("button");
      btn.className = "mp-item" + (ref === MD.chat ? " on" : "");
      btn.textContent = m; btn.setAttribute("role", "option"); btn.setAttribute("aria-selected", String(ref === MD.chat));
      btn.onclick = async () => {
        pop.style.display = "none";
        const r = await post("/api/models/select", { chat: ref }); const j = await r.json();
        if (!r.ok) { alert(j.error); return; }
        MD.chat = j.chat; setModelLabel(j.chat_label, j.chat);
      };
      pop.appendChild(btn);
    }
  }
  const sep = document.createElement("div"); sep.className = "mp-sep"; pop.appendChild(sep);
  const mgr = document.createElement("button"); mgr.className = "mp-item mp-mgr"; mgr.textContent = "Manage models & providers ›";
  mgr.onclick = () => { pop.style.display = "none"; openSettings("models"); };
  pop.appendChild(mgr);
  const rect = $("modelBtn").getBoundingClientRect();
  pop.style.display = "block";
  const w = pop.offsetWidth;
  pop.style.left = Math.min(rect.left, window.innerWidth - w - 10) + "px";
  pop.style.top = (rect.bottom + 6) + "px";
  if (_popOff) document.removeEventListener("click", _popOff);
  _popOff = (e) => { if (!pop.contains(e.target) && e.target !== $("modelBtn")) { pop.style.display = "none"; document.removeEventListener("click", _popOff); _popOff = null; } };
  setTimeout(() => document.addEventListener("click", _popOff), 50);
}
$("modelBtn").onclick = openModelPop;
$("mdClose").onclick = closeDrawers;
$("mdRefresh").onclick = async () => { $("mdBody").innerHTML = '<div class="femp">Refreshing…</div>'; await loadModels(true); renderModels(); };

// ---------------------------------------------------------------- my voice
let VID = null, ENR = null;   // ENR: set-up in progress {i, done: [], busy, msg, cls}
const pct = (x) => Math.round(x * 100) + "%";
async function loadVid() {
  try { const r = await fetch("/api/voiceid"); VID = r.ok ? await r.json() : null; } catch { VID = null; }
  renderVidCard(); return VID;
}
function renderVidCard() {
  const card = $("vidCard"); if (!card) return;
  if (!VID) { card.style.display = "none"; return; }
  card.style.display = "";
  const on = VID.trained && VID.enabled;
  $("vidIcon").className = "vi" + (on ? " on" : "");
  $("vidSub").textContent = !VID.available ? "Needs one package: pip install sherpa-onnx"
    : !VID.trained ? "Off: Atlas responds to anyone. Takes about a minute to set up."
    : on ? "On: only your voice gets a response." : "Paused: Atlas responds to anyone.";
  $("vidOpen").textContent = VID.trained ? "Settings" : "Set up";
}
$("vidOpen").onclick = () => openSettings("myvoice");
$("mvClose").onclick = () => { closeDrawers(); };

function renderMyVoice() {
  const b = $("mvBody");
  if (!VID || !VID.available) {
    b.innerHTML = `<p>Voice recognition needs one extra package. In Terminal, run:</p>
      <pre class="out">cd ~/atlas && source .venv/bin/activate && pip install sherpa-onnx</pre>
      <p class="muted">Then quit and reopen Atlas.</p>`;
    return;
  }
  if (ENR) return renderEnrol(b);
  if (!VID.trained) {
    b.innerHTML = `<p>You'll read <b>${VID.phrases.length} short sentences</b> aloud. Atlas uses them to make a voiceprint of how you sound.
      After that, anything the microphone hears that doesn't sound like you is ignored before Atlas even works out the words.</p>
      <p class="muted">For best results, sit where you normally talk to Atlas, speak normally, and keep the room fairly quiet.
      The first time, Atlas downloads a small recognition model (26 MB).</p>
      <div class="mvrow"><button class="btn primary" id="mvStart">Start</button></div>
      <div class="mvmsg" id="mvMsg"></div>`;
    $("mvStart").onclick = startEnrol;
    return;
  }
  const last = VID.last;
  b.innerHTML = `
    <label class="chk"><input type="checkbox" id="mvOn" ${VID.enabled ? "checked" : ""}>
      <span><b>Only respond to my voice</b><br><span class="muted">Other voices, the TV and videos are ignored.</span></span></label>
    <div class="mvsec"><h3>How strict</h3>
      <div class="strict">Relaxed <input type="range" id="mvStrict" min="0.35" max="0.65" step="0.01" value="${VID.threshold}"> Strict
        <output id="mvStrictOut" style="font:12px var(--mono); color:var(--text); width:38px; text-align:right">${pct(VID.threshold)}</output></div>
      <p class="muted" style="margin-top:8px">If Atlas sometimes ignores <i>you</i>, slide towards Relaxed. If it still reacts to other people or videos, slide towards Strict.</p>
      <label class="chk"><input type="checkbox" id="mvLearn" ${VID.learn ? "checked" : ""}>
        <span>Keep learning my voice as I use Atlas <span class="muted">(${VID.learned} clips learned so far)</span></span></label>
    </div>
    <div class="mvsec"><h3>Try it</h3>
      <p class="muted">Press Test and say anything. Then try it with someone else talking, or a video playing.</p>
      <div class="mvrow"><button class="btn" id="mvTest">Test</button></div>
      <div class="vlevel" id="mvTestLvl" style="display:none"><b id="vidLevel"></b></div>
      <div id="mvTestOut"></div>
      ${last && last.score !== undefined ? `<p class="muted" style="margin-top:10px">Last thing heard: match ${pct(last.score)}, needed ${pct(last.needed)}: ${last.ok ? "accepted" : "ignored"}.</p>` : ""}
    </div>
    <div class="mvsec"><h3>Voiceprint</h3>
      <p class="muted">Made from ${VID.samples} recordings${VID.learned ? ` plus ${VID.learned} learned in use` : ""}.</p>
      <div class="mvrow"><button class="btn" id="mvRedo">Record again</button><button class="btn" id="mvDel">Delete voiceprint</button></div>
    </div>`;
  const save = async (body) => { const r = await post("/api/voiceid/settings", body); VID = await r.json(); renderVidCard(); };
  $("mvOn").onchange = (e) => save({ enabled: e.target.checked });
  $("mvLearn").onchange = (e) => save({ learn: e.target.checked });
  $("mvStrict").oninput = (e) => { $("mvStrictOut").textContent = pct(+e.target.value); };
  $("mvStrict").onchange = (e) => save({ threshold: +e.target.value });
  $("mvRedo").onclick = startEnrol;
  $("mvDel").onclick = async () => {
    if (!confirm("Delete your voiceprint? Atlas will respond to any voice until you set it up again.")) return;
    const r = await post("/api/voiceid/reset"); VID = await r.json(); renderVidCard(); renderMyVoice();
  };
  $("mvTest").onclick = runTest;
}

async function runTest() {
  const out = $("mvTestOut"), btn = $("mvTest");
  btn.disabled = true; $("mvTestLvl").style.display = "";
  out.innerHTML = `<div class="mvmsg">Listening… say a sentence.</div>`;
  let r = await post("/api/voiceid/start"); let j = await r.json();
  if (!r.ok) { out.innerHTML = `<div class="mvmsg err">${j.error}</div>`; btn.disabled = false; return; }
  r = await post("/api/voiceid/test"); j = await r.json();
  await post("/api/voiceid/done");
  btn.disabled = false; $("mvTestLvl").style.display = "none";
  if (!j.ok) { out.innerHTML = `<div class="mvmsg err">${j.error || "Didn't catch that."}</div>`; return; }
  out.innerHTML = `<div class="meter"><b class="${j.match ? "" : "no"}" style="width:${Math.max(2, j.score * 100)}%"></b><u style="left:${j.needed * 100}%"></u></div>
    <div class="mvmsg ${j.match ? "ok" : "err"}">Match ${pct(j.score)} (needs ${pct(j.needed)}): ${j.match ? "that's you ✓" : "Atlas would ignore this"}</div>`;
}

async function startEnrol() {
  ENR = { i: 0, done: [], busy: true, msg: "Getting ready… (the first time this downloads a small model)", cls: "" };
  renderMyVoice();
  const r = await post("/api/voiceid/start"); const j = await r.json();
  if (!r.ok) { ENR = null; renderMyVoice(); const m = $("mvMsg"); if (m) { m.className = "mvmsg err"; m.textContent = j.error; } return; }
  ENR.busy = false; ENR.msg = ""; renderMyVoice();
  recordPhrase();
}
function renderEnrol(b) {
  const n = VID.phrases.length, e = ENR;
  b.innerHTML = `
    <div class="pdots">${VID.phrases.map((_, k) => `<i class="${e.done[k] ? "done" : k === e.i ? "now" : ""}"></i>`).join("")}</div>
    <p class="muted">Sentence ${Math.min(e.i + 1, n)} of ${n}. ${e.rec ? "Read it aloud now, at your normal volume." : ""}</p>
    <div class="phrase ${e.rec ? "rec" : ""}">${VID.phrases[Math.min(e.i, n - 1)]}</div>
    <div class="vlevel"><b id="vidLevel"></b></div>
    <div class="mvmsg ${e.cls}">${e.msg || (e.rec ? "Listening… I'll move on when you pause." : "")}</div>
    <div class="mvrow">
      <button class="btn" id="mvAgain" ${e.rec || e.busy ? "disabled" : ""}>${e.rec ? "Recording…" : "Record this one"}</button>
      <button class="btn primary" id="mvFinish" ${e.done.filter(Boolean).length >= 4 && !e.rec && !e.busy ? "" : "disabled"}>Finish</button>
      <button class="btn" id="mvCancel">Cancel</button>
    </div>`;
  $("mvAgain").onclick = recordPhrase;
  $("mvFinish").onclick = finishEnrol;
  $("mvCancel").onclick = async () => { ENR = null; await post("/api/voiceid/cancel"); renderMyVoice(); };
}
async function recordPhrase() {
  if (!ENR) return;
  ENR.rec = true; ENR.msg = ""; ENR.cls = ""; renderMyVoice();
  const r = await post("/api/voiceid/record", { i: ENR.i }); const j = await r.json();
  if (!ENR) return;   // cancelled meanwhile
  ENR.rec = false;
  if (!j.ok) { ENR.msg = j.error || "Something went wrong. Try again."; ENR.cls = "err"; renderMyVoice(); return; }
  ENR.done[ENR.i] = j.secs;
  const next = VID.phrases.findIndex((_, k) => !ENR.done[k]);
  if (next === -1) return finishEnrol();
  ENR.i = next; ENR.msg = `Got it (${j.secs}s).`; ENR.cls = "ok"; renderMyVoice();
  setTimeout(() => { if (ENR && !ENR.rec) recordPhrase(); }, 900);   // straight on to the next one
}
async function finishEnrol() {
  ENR.busy = true; ENR.msg = "Making your voiceprint…"; ENR.cls = ""; renderMyVoice();
  const r = await post("/api/voiceid/finish"); const j = await r.json();
  if (!r.ok) { ENR.busy = false; ENR.msg = j.error; ENR.cls = "err"; renderMyVoice(); return; }
  ENR = null; VID = j; renderVidCard(); renderMyVoice();
  const out = $("mvTestOut");
  if (out) out.innerHTML = `<div class="mvmsg ok">Done: voiceprint made from ${j.samples} recordings. Press Test to try it.</div>`;
}

// ---------------------------------------------------------------- history
let histTimer = null;
async function loadHistory() {
  const q = $("histSearch").value.trim();
  const r = await fetch("/api/history?q=" + encodeURIComponent(q));
  const { items, days } = await r.json();
  $("histSub").textContent = `Saved on your Mac in ~/.atlas/history and deleted automatically after ${days} days.`;
  const list = $("histList"); list.innerHTML = "";
  if (!items.length) {
    list.innerHTML = `<div class="femp">${q ? "No conversations mention that." : "No saved conversations yet."}</div>`;
    return;
  }
  const today = new Date(); today.setHours(0, 0, 0, 0);
  let lastLabel = "";
  for (const it of items) {
    const d = new Date(it.updated), day = new Date(d); day.setHours(0, 0, 0, 0);
    const diff = Math.round((today - day) / 86400000);
    const label = diff === 0 ? "Today" : diff === 1 ? "Yesterday" : diff < 7 ? d.toLocaleDateString(undefined, { weekday: "long" })
      : d.toLocaleDateString(undefined, { day: "numeric", month: "long", year: d.getFullYear() === today.getFullYear() ? undefined : "numeric" });
    if (label !== lastLabel) {
      const h = document.createElement("div"); h.className = "hday"; h.textContent = label; list.appendChild(h); lastLabel = label;
    }
    const row = document.createElement("div"); row.className = "hitem" + (it.current ? " current" : "");
    const main = document.createElement("div"); main.className = "hmain";
    const t = document.createElement("div"); t.className = "ht"; t.textContent = it.title;
    const m = document.createElement("div"); m.className = "hm";
    m.textContent = `${d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })} · ${it.count} messages${it.current ? " · open now" : ""}`;
    main.append(t, m);
    if (it.snippet) { const s = document.createElement("div"); s.className = "hs"; s.textContent = it.snippet; main.appendChild(s); }
    const x = binButton(it, () => { loadHistory(); refreshRecent(0); });
    row.onclick = async () => { await post("/api/history/open", { id: it.id }); closeDrawers(); };
    row.append(main, x); list.appendChild(row);
  }
}
$("historyBtn").onclick = () => {
  loadHistory(); showPane("histDrawer");
  setTimeout(() => $("histSearch").focus(), 250);
};
$("histSearch").addEventListener("input", () => { clearTimeout(histTimer); histTimer = setTimeout(loadHistory, 200); });
$("histClose").onclick = closeDrawers;
$("histNew").onclick = async () => { await post("/api/clear"); closeDrawers(); };

// ---------------------------------------------------------------- the ripple (status)
// Slow rings of light in water: they breathe when idle, open outward when listening,
// follow the voice when speaking and drift when thinking. Colours come from the theme.
const cv = $("orb");
const ctx = (cv && typeof cv.getContext === "function") ? cv.getContext("2d") : null;
const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)");
const STATE_VAR = { loading: "--muted", idle: "--accent", listening: "--accent", thinking: "--info", speaking: "--accent", offline: "--danger" };
const RING = {   // seconds between rings, ring life
  loading: [2.6, 3.6], idle: [3.4, 4.6], listening: [1.0, 2.2], thinking: [1.5, 3.2], speaking: [0.7, 1.7], offline: [0, 0] };
let THEME = {};
function readTheme() {
  const cs = getComputedStyle(document.documentElement);
  for (const v of new Set(Object.values(STATE_VAR))) {
    const hex = cs.getPropertyValue(v).trim().replace("#", "");
    THEME[v] = hex.length === 6 ? [0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16)) : [111, 211, 154];
  }
  THEME.light = matchMedia("(prefers-color-scheme: light)").matches;
}
readTheme();
matchMedia("(prefers-color-scheme: light)").addEventListener("change", readTheme);
let col = null, lvl = 0, last = performance.now(), sinceRing = 9, rings = [];
function resize() {
  const r = cv.getBoundingClientRect(), d = window.devicePixelRatio || 1;
  cv.width = Math.round(r.width * d); cv.height = Math.round(r.height * d);
}
new ResizeObserver(resize).observe(cv);

function frame(now) {
  if (!ctx) return;   // canvas replaced by SVG orb — nothing to draw
  const dt = Math.min(0.05, (now - last) / 1000); last = now;
  const t = now / 1000, st = S.state || "loading";
  const target = THEME[STATE_VAR[st] || "--accent"];
  col = col ? col.map((c, i) => c + (target[i] - c) * Math.min(1, dt * 4)) : [...target];
  lvl += ((st === "speaking" || st === "listening" ? S.level : 0) - lvl) * Math.min(1, dt * 10);
  const W = cv.width, H = cv.height, cx = W / 2, cy = H / 2, R = Math.min(W, H) / 2;
  const rgb = (a) => `rgba(${col.map(Math.round).join(",")},${a})`;
  ctx.clearRect(0, 0, W, H);
  const still = reduceMotion.matches;
  // rings: born near the centre, open outward and fade, like light rippling on water
  const [every, life] = RING[st] || RING.idle;
  if (!still && every) {
    sinceRing += dt;
    const gap = st === "speaking" ? every * (1.15 - lvl * .6) : every;
    if (sinceRing > gap) { sinceRing = 0; rings.push({ born: t, life, drift: st === "thinking" ? Math.random() * Math.PI * 2 : null }); }
  }
  rings = rings.filter((r) => t - r.born < r.life);
  const lw = Math.max(1, R * .018);
  const drawRing = (f, drift) => {
    const rad = R * (.26 + .7 * (1 - Math.pow(1 - f, 2.2)));
    const a = Math.pow(1 - f, 1.6) * (THEME.light ? .65 : .55);
    ctx.lineWidth = lw * (1.6 - f);
    ctx.strokeStyle = rgb(a);
    ctx.beginPath();
    if (drift !== null && drift !== undefined) {   // thinking: rings wander a little off-centre
      const ox = Math.cos(drift + t * .6) * R * .05, oy = Math.sin(drift + t * .6) * R * .05;
      ctx.ellipse(cx + ox * f, cy + oy * f, rad, rad * .94, drift, 0, Math.PI * 2);
    } else ctx.arc(cx, cy, rad, 0, Math.PI * 2);
    ctx.stroke();
  };
  if (still) { drawRing(.35, null); drawRing(.7, null); }
  else rings.forEach((r) => drawRing((t - r.born) / r.life, r.drift));
  // the light at the centre: breathes slowly, swells with the voice
  const breathe = still ? 0 : Math.sin(t * (st === "thinking" ? 2.2 : .9)) * .035;
  const core = R * (.24 + breathe + lvl * .12 + (st === "listening" ? .02 : 0));
  const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, core * 1.9);
  g.addColorStop(0, rgb(THEME.light ? .55 : .75));
  g.addColorStop(.45, rgb(THEME.light ? .22 : .28));
  g.addColorStop(1, rgb(0));
  ctx.fillStyle = g; ctx.beginPath(); ctx.arc(cx, cy, core * 1.9, 0, Math.PI * 2); ctx.fill();
  ctx.fillStyle = rgb(THEME.light ? .9 : .95);
  ctx.beginPath(); ctx.arc(cx, cy, Math.max(2, core * .32), 0, Math.PI * 2); ctx.fill();
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);
setState("loading");
