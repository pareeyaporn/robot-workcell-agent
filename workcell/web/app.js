// Mission control. Shows what the server sends, and sends back what you click (server.py).
"use strict";
const $ = id => document.getElementById(id);
const esc = text => String(text ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const cap = text => text ? text[0].toUpperCase() + text.slice(1) : "";
const binName = bin => bin === "reject" ? "Reject" : bin;
const EXAMPLES = ["good blue parts to B, damaged to reject", "put the red parts in bin A",
  "move two green parts to B, then all blue ones to A", "throw a part to the operator"];
const BEST = {inspect: "wrist", pick: "follow", place: "bins", home: "front", report: "front"};

const now = {board: null, orbits: {}, parts: [], marks: []}; // the latest from the server
let mode = "live", views = [], small = ["overhead", "wrist"], main = "front";
let auto = true, thoughts = true, ai = false, socket = null, connected = false;
let running = null; // the job that was seen running, to know when it finishes
let asked = null; // the instruction on the plan card
let shownSteps = "", shownParts = "", shownTruth = "", opened = new Set();

// --- the connection ----------------------------------------------------------------------

function send(what, details = {}) {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({do: what, ...details}));
}

function connect() {
  socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  socket.binaryType = "arraybuffer";
  socket.onopen = () => { connected = true; mode = "live"; showMode(); choose(); };
  socket.onclose = () => { connected = false; showState(); setTimeout(connect, 1000); };
  socket.onmessage = async ({data}) => {
    if (typeof data === "string") return answered(JSON.parse(data));
    try { await receive(data); } finally { send("next"); }
  };
}

async function receive(data) {
  const size = new DataView(data).getUint32(0);
  const header = JSON.parse(new TextDecoder().decode(new Uint8Array(data, 4, size)));
  let at = 4 + size;
  const pictures = await Promise.all(header.pictures.map(([view, length]) => {
    const blob = new Blob([new Uint8Array(data, at, length)], {type: "image/jpeg"});
    at += length;
    return createImageBitmap(blob).then(picture => [view, picture]);
  }));
  Object.assign(now, header);
  if (header.mode !== mode) return; // from just before a switch
  for (const [view, picture] of pictures) {
    const canvas = camera(view).querySelector("canvas");
    if (canvas.width !== picture.width || canvas.height !== picture.height) {
      canvas.width = picture.width; canvas.height = picture.height;
    }
    canvas.getContext("2d").drawImage(picture, 0, 0);
    picture.close();
  }
  show();
}

// --- what is shown -----------------------------------------------------------------------

function show() {
  showState(); showScore(); showSteps(); showParts(); showThoughts(); showMessage(); showSetup(); showRoutines();
  const paused = !now.playing;
  $("pause").textContent = $("play").textContent = paused ? "Play" : "Pause";
  $("speed").textContent = `${now.speed}×`;
  if (mode === "replay") showTransport();
  if (auto && now.step) follow(BEST[now.step.tool]);
  const board = now.board;
  if (mode === "live") {
    if (board.state === "running" && now.doing) running = now.job;
    else if (running && running === now.job && board.state !== "running") {
      running = null;
      if (["done", "unfinished"].includes(board.state)) finishCard(board);
    }
  }
}

function showState() {
  const board = now.board;
  let state = "ready", text = "<b>Ready</b> · tell the robot what to do";
  if (!connected) {
    state = "lost"; text = "<b>Not connected</b> · is the server running?";
  } else if (asked) {
    text = "<b>Waiting for you</b> · check the plan";
  } else if (mode === "replay") {
    state = now.step ? "working" : "ready";
    text = `<b>${now.playing ? "Replaying" : "Replay paused"}</b>` +
      (now.step ? ` · ${esc(now.step.text)}` : "");
  } else if (now.question) {
    state = "refused"; text = `<b>Waiting for you</b> · ${esc(now.question.question)}`;
  } else if (now.doing) {
    state = "working";
    const step = now.step ? now.step.text : board.state === "running" && ai ? "Thinking" : cap(now.doing);
    text = `<b>${now.playing ? "Working" : "Paused"}</b> · ${esc(step)}` +
      (now.waiting ? ` · ${now.waiting} more in line` : "");
  } else if (now.holding) {
    state = "stopped"; text = "<b>Stopped</b> · holding a part";
  } else if (board?.instruction && board.state !== "running") {
    state = {done: "done", refused: "refused"}[board.state] ?? "stopped";
    text = {done: "<b>Done</b>", refused: "<b>Refused</b>", stopped: "<b>Stopped</b>",
      unfinished: "<b>Not finished</b>"}[board.state] + (board.state === "done" ?
      ` · ${board.placed} ${board.placed === 1 ? "part" : "parts"} sorted` : "");
  }
  document.body.dataset.s = state;
  if ($("says").innerHTML !== text) $("says").innerHTML = text;
}

function showScore() {
  const b = now.board;
  const rows = [["Sorted", b.placed], ["Per minute", b.per_minute ? b.per_minute.toFixed(1) : 0],
    ["Damaged found", b.damaged, "warn"], ["Recovered", b.recovered], ["Blocked by safety", b.blocked, "warn"]];
  const html = rows.map(([label, value, look]) =>
    `<div class="${+value ? look ?? "" : "zero"}"><dt>${label}</dt><dd>${value}</dd></div>`).join("");
  if ($("score").innerHTML !== html) $("score").innerHTML = html;
}

function look(step) {
  if (step.mark === "stopped") return "cut";
  if (step.mark === "failed" || step.mark === "blocked") return "bad";
  if (step.mark === "fault") return "dmg";
  if (step.damaged) return "dmg";
  return ["look", "home", "skip", "thinking"].includes(step.kind) ? "quiet" : "";
}

function showSteps() {
  const board = now.board, step = now.step && now.step.tool !== "wait" && !(now.step.tool === "look"
    && board.steps.length) ? now.step : null;
  const key = JSON.stringify([mode, now.job, board.steps, step, [...opened]]);
  if (key === shownSteps) return;
  shownSteps = key;
  const list = $("steps"), top = list.scrollTop;
  const rows = board.steps.map(s => {
    const id = `${now.job}/${s.number}/${s.kind}`, isOpen = opened.has(id);
    const detail = s.mark === "recovered" ? `Worked on a later try. ${s.detail}` :
      s.tries > 1 ? `${s.detail} Tried ${s.tries} times.` : s.detail;
    const image = s.image && now.job ? `<img src="/jobs/${encodeURIComponent(now.job)}/${esc(s.image)}" alt="Close-up">` : "";
    const more = isOpen ? `<div class="more"><p>${esc(s.why || "No reason was given for this step.")}</p>` +
      (now.job ? `<button data-replay="${s.time}">Replay from here</button>` : "") + "</div>" : "";
    return `<li class="${look(s)}"><button class="row" data-id="${esc(id)}" aria-expanded="${isOpen}">` +
      `<time>${(s.time - board.started).toFixed(1)}</time><i></i><span>${esc(s.text)}` +
      `${detail ? `<small>${esc(detail)}</small>` : ""}</span>${image}</button>${more}</li>`;
  });
  if (step) rows.push(`<li class="now"><button class="row"><time>now</time><i></i><span>${esc(step.text)}` +
    `<div class="pulse"></div></span></button></li>`);
  list.innerHTML = rows.reverse().join("") || '<li class="note">No steps yet.</li>';
  list.scrollTop = top;
}

function showParts() {
  const rows = Object.values(now.board.parts), key = JSON.stringify(rows);
  if (key === shownParts) return;
  shownParts = key;
  $("parts").innerHTML = rows.length ? table(["Part", "Condition", "Where"], rows.map(p => {
    const [mood, damage] = p.damage === "not checked" ? ["q", "Not checked"] : p.damage === "none" ?
      ["g", "Good"] : ["w", cap(p.damage)];
    return [["", `${p.part}, ${p.color} ${p.shape}`], [mood, damage], ["", cap(p.now)]];
  })) : '<p class="note">The robot has not looked yet.</p>';
}

function table(heads, rows) {
  return `<table><thead><tr>${heads.map(h => `<th>${h}</th>`).join("")}</tr></thead><tbody>` +
    rows.map(row => `<tr>${row.map(([mood, text]) => `<td class="${mood}">${esc(text)}</td>`).join("")}</tr>`)
      .join("") + "</tbody></table>";
}

// Lines on top of the large view. Positions come in picture heights from its center.
function showThoughts() {
  const d = thoughts && now.main === main ? now.drawing : null, svg = $("draw");
  if (!d) { svg.innerHTML = ""; return; }
  const width = svg.clientWidth, height = svg.clientHeight;
  const wide = camera(main).classList.contains("wide"), shape = wide ? 16 / 9 : 4 / 3;
  const scale = wide ? Math.max(height, width / shape) : Math.min(height, width / shape);
  const place = ([x, y]) => [(width / 2 + x * scale).toFixed(1), (height / 2 + y * scale).toFixed(1)];
  const points = list => list.map(p => place(p).join()).join(" ");
  let html = d.bin ? `<polygon class="bin" points="${points(d.bin)}"/>` : "";
  if (d.path) {
    const [x, y] = place(d.path.at(-1));
    html += `<polyline class="path" points="${points(d.path)}"/><circle cx="${x}" cy="${y}" r="5"/>`;
  }
  if (d.box) {
    const [left, top] = place(d.box).map(v => v - 6), [right, bottom] = place(d.box.slice(2)).map(v => +v + 6);
    html += `<rect class="box" rx="4" x="${left}" y="${top}" width="${right - left}" height="${bottom - top}"/>` +
      `<text x="${left}" y="${top - 7}">${esc(d.label)}</text>`;
  }
  svg.innerHTML = html;
}

function question(title, options, look = "data-answer", why = "") {
  return `<b>${esc(title)}</b><p>${esc(why || "A wrong guess cannot be undone, so I am asking.")}</p><div>` +
    options.map(o => `<button ${look}="${esc(o)}">${esc(o)}</button>`).join("") + "</div>";
}

let unclear = null; // a question about an instruction that has not started: its answers
let said = null; // a message from the page itself, until the next instruction
function showMessage() {
  let html = "";
  const board = now.board, last = now.log?.[0] ?? "";
  if (mode === "live" && now.question) html = question(now.question.question, now.question.options, "data-answer", now.question.why);
  else if (now.error) html = `<b>That did not work</b><p>${esc(now.error)}</p>`;
  else if (mode === "live" && now.holding && !now.doing) {
    const p = board.parts[board.held];
    html = `<b>Still holding ${p ? esc(`${p.part}, ${p.color} ${p.shape}`) : "a part"}</b><p>Where should it go?</p>` +
      `<div><button data-bin="A">A</button><button data-bin="B">B</button><button data-bin="reject">Reject</button></div>`;
  } else if (said) html = said;
  else if (mode === "live" && !now.doing && board.state === "refused") html = `<b>Refused</b><p>${esc(board.summary)}</p>`;
  else if (mode === "live" && !now.doing && last.includes("failed")) html = `<b>That did not work</b><p>${esc(last)}</p>`;
  if ($("msg").dataset.html !== html) {
    $("msg").dataset.html = html; $("msg").innerHTML = html; $("msg").hidden = !html;
    if (html.includes("data-answer") || html.includes("data-clear")) $("msg").querySelector("button").focus();
  }
}

// --- cards -------------------------------------------------------------------------------

function card(html) {
  $("card").hidden = !html;
  $("card").innerHTML = html ? `<section>${html}</section>` : "";
  $("card").querySelector(".go")?.focus();
}

function answered(reply) {
  if (reply.problem) said = `<b>That did not work</b><p>${esc(reply.problem)}</p>`;
  else if (reply.question) {
    unclear = reply.answers;
    said = question(reply.question, Object.keys(reply.answers), "data-clear");
  } else if (reply.refused) said = `<b>Not started</b><p>${esc(reply.refused)}</p>`;
  else {
    asked = reply;
    const plan = reply.ai ? `<p>The AI decides each step as it goes, so there is no list to show first. ` +
      `Every motion still has to pass the safety shield.</p><p>Its calls are billed to your Claude developer ` +
      `account: about 4 cents per instruction when measured, plus the close-ups.</p>` :
      `<p>Nothing moves until you press Start.</p><ol>${reply.plan.map(s => `<li>${esc(s)}</li>`).join("")}</ol>`;
    card(`<h2>${reply.ai ? "Let the AI plan this?" : "Here is the plan"}</h2>${plan}<div class="do">` +
      `<button class="go" data-do="start">Start</button><button data-do="cancel">Cancel</button></div>`);
  }
  if (now.board) show();
}

function finishCard(board) {
  const count = {};
  for (const p of Object.values(board.parts)) if (p.now.startsWith("bin ")) {
    const bin = binName(p.now.slice(4)); count[bin] = (count[bin] ?? 0) + 1;
  }
  const time = Math.round(board.seconds), took = (time >= 60 ? `${Math.floor(time / 60)} min ` : "") + `${time % 60} s`;
  const sorted = Object.entries(count).sort().map(([bin, n]) => `${n} to ${bin}`).join(", ") || "Nothing was moved";
  const pictures = board.steps.filter(s => s.damaged && s.image).map(s =>
    `<figure><img src="/jobs/${encodeURIComponent(now.job)}/${esc(s.image)}" alt=""><figcaption>${esc(s.text)}</figcaption></figure>`);
  card(`<h2>${board.state === "done" ? "Job done" : "Not finished"}</h2><p>${esc(sorted)}, in ${took}.</p>` +
    (board.state === "done" ? "" : `<p>${esc(board.summary)}</p>`) +
    (pictures.length ? `<div class="pics">${pictures.join("")}</div>` : "") +
    `<div class="do"><button class="go" data-do="close">Close</button><button data-do="again">Watch it again</button></div>`);
}

$("card").onclick = ({target}) => {
  const what = target.dataset.do;
  if (!what) return;
  card("");
  if (what === "start") { opened.clear(); send("run", {text: asked.text, ai: asked.ai}); }
  asked = null;
  if (what === "again") openReplay(now.job);
  if (now.board) showState();
};

// --- instructions ------------------------------------------------------------------------

// Your own routines come first. One click runs them; the AI ones show their price first.
let shownChips = null;
function showRoutines() {
  const routines = now.routines ?? [], key = JSON.stringify(routines);
  if (key !== shownChips) {
    shownChips = key;
    $("chips").innerHTML = routines.map((r, i) => `<span class="routine"><button type="button" data-routine="${i}" ` +
      `title="Run this now">${esc(r.text)}${r.ai ? " (AI)" : ""}</button><button type="button" data-forget="${i}" ` +
      `aria-label="Remove the routine ${esc(r.text)}" title="Remove">×</button></span>`).join("") +
      EXAMPLES.map(text => `<button type="button" data-example>${text}</button>`).join("");
  }
  const text = $("text").value.trim();
  $("keep").disabled = !text || routines.some(r => r.text === text && r.ai === ai);
  const changing = now.doing && now.board.state === "running";
  $("run").textContent = changing ? "Change" : "Run";
  $("text").placeholder = now.question ? "Or type your answer" : changing ?
    "Change the instruction, like: actually, put those in B" : "Tell the robot what to do";
}
$("chips").onclick = ({target}) => {
  const {routine, forget, example} = target.dataset;
  if (example !== undefined) { $("text").value = target.textContent; $("text").focus(); }
  if (forget) send("forget_routine", {text: now.routines[forget].text});
  if (!routine) return;
  const {text, ai: withAi} = now.routines[routine];
  if (!isFree()) return;
  if (withAi) return send("plan", {text, ai: true});
  opened.clear(); send("run", {text, ai: false});
};
$("keep").onclick = () => { said = null; send("save_routine", {text: $("text").value.trim(), ai}); };

function isFree() { // whether a new job can start
  said = null;
  if (now.doing) said = "<b>Still working</b><p>Press Stop first, or wait until this job is done.</p>";
  return !now.doing && !now.holding;
}
$("form").onsubmit = event => {
  event.preventDefault();
  const text = $("text").value.trim();
  if (!text) return $("text").focus();
  if (/^stop[.! ]*$/i.test(text)) { $("text").value = ""; return stop(); }
  if (now.question) { send("answer", {text}); $("text").value = ""; return; }
  if (now.doing && now.board.state === "running") {
    said = null; send("change", {text}); $("text").value = ""; return;
  }
  if (isFree()) send("plan", {text, ai});
};
$("brain").onclick = ({target}) => {
  const button = target.closest("button");
  if (button) { ai = !!button.dataset.ai; press("brain", b => b === button); }
};
$("msg").onclick = ({target}) => {
  const {bin, answer, clear} = target.dataset;
  if (bin) send("put_down", {bin});
  if (answer) send("answer", {text: answer});
  if (clear) { said = null; $("text").value = unclear[clear]; send("plan", {text: unclear[clear], ai: false}); }
};

function stop() {
  send("stop");
  asked = null; card("");
  if (mode === "replay") setMode("live");
  big(false);
}
$("stop").onclick = stop;

// --- cameras -----------------------------------------------------------------------------

const camera = view => document.querySelector(`.cam[data-view="${view}"]`);
const label = view => views.find(v => v.view === view)?.label ?? view;

function choose() { // tell the server which views to draw, and lay them out
  send("views", {main, small});
  const row = small.filter(view => view !== main);
  for (const element of document.querySelectorAll(".cam")) {
    const view = element.dataset.view, place = row.indexOf(view), isMain = view === main;
    element.classList.toggle("main", isMain);
    element.classList.toggle("pip", !isMain && place >= 0);
    element.classList.toggle("off", !isMain && place < 0);
    element.style.setProperty("--i", place);
    element.querySelector("span").textContent = isMain && auto ? `Auto: ${label(view)}` : label(view);
    element.setAttribute("aria-label", isMain ? `${label(view)} camera` : `Switch to the ${label(view)} camera`);
  }
  $("turn").hidden = !camera(main)?.classList.contains("wide");
  $("draw").innerHTML = "";
  $("picker").innerHTML = `<div class="opt"><label><input type="checkbox" id="opt-auto" ${auto ? "checked" : ""}>Choose the best angle for me</label>` +
    `<label><input type="checkbox" id="opt-thoughts" ${thoughts ? "checked" : ""}>Draw what it is thinking</label></div>` +
    `<p>Click a view to make it the main one. Tick up to three to keep as small views.</p><ul>` +
    views.map(({view, label}) => `<li><button data-main="${view}" aria-pressed="${view === main}"><b>${label}</b></button>` +
      `<label><input type="checkbox" id="small-${view}" ${small.includes(view) ? "checked" : ""}>Small view</label></li>`).join("") + "</ul>";
}

function follow(view) { if (view && view !== main) { main = view; choose(); } }

function pick(view) { // chosen by hand
  auto = false;
  const place = small.indexOf(view);
  if (place >= 0 && view !== main && !small.includes(main)) small[place] = main;
  main = view;
  choose();
}

let turning = null, waiting = null;
function turn(azimuth, elevation, zoom = 1) {
  const orbit = waiting?.view === main ? waiting : now.orbits[main];
  if (!orbit || !camera(main).classList.contains("wide")) return;
  if (auto) { auto = false; choose(); }
  const first = !waiting;
  waiting = {view: main, azimuth: orbit.azimuth + azimuth, distance: Math.min(3.5, Math.max(0.5, orbit.distance * zoom)),
    elevation: Math.min(-3, Math.max(-89, orbit.elevation + elevation))};
  if (first) requestAnimationFrame(() => {
    send("turn", waiting);
    now.orbits[waiting.view] = {...now.orbits[waiting.view], ...waiting};
    waiting = null;
  });
}
$("cams").addEventListener("pointerdown", event => {
  const element = event.target.closest(".main.wide");
  if (element) { turning = event; element.setPointerCapture(event.pointerId); }
});
$("cams").addEventListener("pointermove", event => {
  if (!turning) return;
  turn((turning.clientX - event.clientX) * 0.35, (turning.clientY - event.clientY) * 0.25);
  turning = event;
});
for (const end of ["pointerup", "pointercancel"]) $("cams").addEventListener(end, () => { turning = null; });
$("cams").addEventListener("wheel", event => {
  if (!event.target.closest(".main.wide")) return;
  event.preventDefault();
  turn(0, 0, Math.exp(Math.max(-60, Math.min(60, event.deltaY)) * 0.002));
}, {passive: false});
$("left").onclick = () => turn(15, 0);
$("right").onclick = () => turn(-15, 0);
$("straighten").onclick = () => send("straighten", {view: main});
$("cams").onclick = ({target}) => { const pip = target.closest(".pip"); if (pip) pick(pip.dataset.view); };
$("angles").onclick = () => {
  $("picker").hidden = !$("picker").hidden;
  $("angles").setAttribute("aria-expanded", !$("picker").hidden);
};
$("picker").onclick = ({target}) => {
  const button = target.closest("[data-main]");
  if (button) { pick(button.dataset.main); $("picker").querySelector(`[data-main=${main}]`).focus(); }
};
$("picker").onchange = ({target}) => {
  if (target.id === "opt-auto") auto = target.checked;
  else if (target.id === "opt-thoughts") thoughts = target.checked;
  else {
    const view = target.id.slice(6);
    small = target.checked ? [...small, view].slice(-3) : small.filter(v => v !== view);
  }
  choose();
  $(target.id).focus();
};

// --- live and replay ---------------------------------------------------------------------

function press(id, isPressed) {
  for (const button of $(id).querySelectorAll("button")) button.setAttribute("aria-pressed", isPressed(button));
}
function showMode() {
  press("mode", b => b.dataset.m === mode);
  $("ask").hidden = mode === "replay";
  $("transport").hidden = mode !== "replay";
  $("pause").hidden = mode === "replay";
}
function setMode(next) {
  mode = next; said = null; asked = null; card(""); showMode();
  if (mode === "live") send("live");
}
async function openReplay(job, time) {
  const jobs = await (await fetch("/api/jobs")).json();
  if (!jobs.length) {
    said = "<b>Nothing to replay yet</b><p>Every instruction you run is saved here.</p>";
    return showMessage();
  }
  const chosen = jobs.some(j => j.job === job) ? job : jobs[0].job;
  $("job").innerHTML = jobs.map(j => `<option value="${esc(j.job)}">${esc(j.job.slice(0, 16).replace("_", " ").replace(/-(\d\d)$/, ":$1"))}, ` +
    `${esc(j.instruction)}</option>`).join("");
  $("job").value = chosen;
  setMode("replay");
  send("replay", {job: chosen, time: time ?? null, play: time === undefined});
}
$("mode").onclick = ({target}) => {
  if (target.dataset.m === "live") setMode("live");
  if (target.dataset.m === "replay" && mode !== "replay") openReplay(now.job);
};
$("job").onchange = () => { opened.clear(); send("replay", {job: $("job").value, time: null}); };
let dragging = false;
function showTransport() {
  const {start, end, time} = now;
  $("seek").min = start; $("seek").max = end;
  if (!dragging) $("seek").value = time;
  $("clock").textContent = `${(time - start).toFixed(1)} of ${(end - start).toFixed(1)} s`;
  const html = now.marks.map(m => `<i class="${m.damaged ? "dmg" : ""}" style="left:${100 * (m.time - start) / (end - start)}%"></i>`).join("");
  if ($("ticks").dataset.html !== html) $("ticks").dataset.html = $("ticks").innerHTML = html;
}
$("seek").oninput = () => { dragging = true; send("play", {on: false}); send("seek", {time: +$("seek").value}); };
$("seek").onchange = () => { dragging = false; };
$("pause").onclick = $("play").onclick = () => send("play", {on: !now.playing});
$("speed").onclick = () => send("speed", {speed: {0.5: 1, 1: 2, 2: 4, 4: 0.5}[now.speed]});
$("steps").onclick = ({target}) => {
  const button = target.closest("button");
  if (button?.dataset.replay) return openReplay(now.job, +button.dataset.replay + 0.05);
  const id = button?.dataset.id;
  if (!id) return;
  if (!opened.delete(id)) opened.add(id);
  showSteps();
};
$("tabs").onclick = ({target}) => {
  const tab = target.dataset.t;
  if (!tab) return;
  press("tabs", b => b.dataset.t === tab);
  $("steps").hidden = tab !== "steps"; $("parts").hidden = tab !== "parts";
};

// --- big screen and keys -----------------------------------------------------------------

function big(on) {
  document.body.classList.toggle("big", on);
  if (on) document.documentElement.requestFullscreen?.().catch(() => {});
  else if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
}
$("present").onclick = () => big(true);
$("leave").onclick = () => big(false);
document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement) document.body.classList.remove("big"); });
addEventListener("keydown", event => {
  if (event.metaKey || event.ctrlKey || event.altKey || /INPUT|SELECT/.test(event.target.tagName)) return;
  if (event.key.toLowerCase() === "s") return stop();
  for (const id of ["drawer", "shows"]) if (event.key === "Escape" && $(id).open) return $(id).close();
  if (views[event.key - 1]) pick(views[event.key - 1].view);
  if (event.key === "ArrowLeft") turn(15, 0);
  if (event.key === "ArrowRight") turn(-15, 0);
  if (event.key === "Escape") big(false);
});

// --- setup -------------------------------------------------------------------------------

const SCENE = ["seed", "n_parts", "belt", "belt_speed", "spawn_interval", "chaos", "fault"];
function fillScene() {
  const s = now.settings;
  $("seed").value = s.seed; $("n_parts").value = s.n_parts; $("belt").checked = s.belt;
  $("belt_speed").value = Math.round(s.belt_speed * 100); $("spawn_interval").value = s.spawn_interval;
  $("chaos").value = Math.round(s.chaos * 100); $("fault").value = s.fault;
  sceneChanged();
}
function sceneChanged() {
  for (const output of $("drawer").querySelectorAll("output"))
    output.textContent = output.previousElementSibling.value + (output.dataset.unit ?? "");
  $("belt_speed").disabled = $("spawn_interval").disabled = !$("belt").checked;
  $("fault").disabled = !+$("chaos").value;
}
function newScene(seed) {
  opened.clear(); said = null; asked = null; card("");
  if (mode === "replay") setMode("live");
  send("scene", {seed, n_parts: +$("n_parts").value, belt: $("belt").checked,
    belt_speed: $("belt_speed").value / 100, spawn_interval: +$("spawn_interval").value,
    chaos: $("chaos").value / 100, fault: $("fault").value});
}
function showSetup() {
  if (!$("drawer").open || mode !== "live") return;
  const key = JSON.stringify(now.parts);
  if (key === shownTruth) return;
  shownTruth = key;
  const options = now.parts.map(p => `<option value="${p.part}">${p.part.replace("_", " ")}, ${p.color} ${p.shape}</option>`).join("");
  if ($("part").dataset.html !== options) $("part").dataset.html = $("part").innerHTML = options;
  $("truth").innerHTML = table(["Part", "Damage", "Where"], now.parts.map(p => [["", `${p.part.replace("_", " ")}, ${p.color} ${p.shape}`],
    [p.defect === "none" ? "" : "w", cap(p.defect)], ["", cap(p.where)]]));
}
$("gear").onclick = () => { $("shows").close(); if (now.settings) fillScene(); shownTruth = ""; $("drawer").show(); }; // not modal: Stop stays in reach

// --- demos -------------------------------------------------------------------------------

$("demos").onclick = async () => {
  $("drawer").close();
  const list = await (await fetch("/api/demos")).json();
  const groups = [...new Set(list.map(d => d.group))];
  $("list").innerHTML = groups.map(group => `<h3>${esc(group)}</h3>` + list.filter(d => d.group === group).map(d =>
    `<button data-demo="${d.id}"><b>${esc(d.name)}${d.ai ? " · about 4¢" : ""}</b><span>${esc(d.about)}</span>` +
    `${d.text ? `<q>${esc(d.text)}</q>` : ""}</button>`).join("")).join("");
  $("shows").show(); // not modal: Stop stays in reach
};
$("list").onclick = ({target}) => {
  const id = target.closest("[data-demo]")?.dataset.demo;
  if (!id) return;
  $("shows").close();
  said = null;
  if (now.doing || now.waiting) { said = "<b>Still working</b><p>Press Stop first, or wait until this job is done.</p>"; return showMessage(); }
  opened.clear(); asked = null; card("");
  if (mode === "replay") setMode("live");
  send("demo", {id});
};
$("hide").onclick = () => $("shows").close();

$("shut").onclick = () => $("drawer").close();
for (const id of SCENE) $(id).addEventListener("input", sceneChanged);
$("new").onclick = () => newScene(+$("seed").value);
$("random").onclick = () => { $("seed").value = Math.floor(Math.random() * 10000); newScene(+$("seed").value); };
$("send").onclick = () => send("deliver", {part: $("part").value, bin: $("bin").value});
$("all").onclick = () => send("deliver", {part: "all", bin: $("bin").value});
$("home").onclick = () => send("home");
$("clear").onclick = () => send("clear");
$("answers").onchange = () => { $("truth").hidden = !$("answers").checked; };

fetch("/api/views").then(reply => reply.json()).then(list => {
  views = list;
  $("cams").innerHTML = views.map(({view, turns}) =>
    `<button class="cam off ${turns ? "wide" : ""}" data-view="${view}"><canvas width="16" height="9"></canvas><span></span></button>`).join("");
  connect();
});
