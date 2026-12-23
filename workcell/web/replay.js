// Plays saved jobs from plain files, without a server (share.py makes them).
"use strict";
const $ = id => document.getElementById(id);
const esc = text => String(text ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const cap = text => text ? text[0].toUpperCase() + text.slice(1) : "";
const BEST = {inspect: "wrist", pick: "follow", place: "bins", home: "front", report: "front"};
const {views, jobs} = DATA;
let job = jobs[0], main = "front", small = ["overhead", "wrist"], auto = true, thoughts = true;
let playing = false, speed = 1, time = 0, last = 0, key = "", opened = new Set(), dragging = false;

$("cams").innerHTML = views.map(({view, wide}) => `<button class="cam off ${wide ? "wide" : ""}" data-view="${view}">` +
  `<video muted playsinline preload="auto" tabindex="-1"></video><span></span></button>`).join("");
const camera = view => document.querySelector(`.cam[data-view="${view}"]`);
const video = view => camera(view).querySelector("video");
const label = view => views.find(v => v.view === view).label;
const shown = () => [main, ...small.filter(view => view !== main)];

function open(number) {
  job = jobs[number]; time = 0; key = ""; opened.clear();
  for (const {view} of views) if (video(view).getAttribute("src")) { video(view).removeAttribute("src"); video(view).load(); }
  $("seek").max = job.seconds;
  const marks = job.steps.filter(s => ["inspect", "place", "change"].includes(s.kind));
  $("ticks").innerHTML = marks.map(s => `<i class="${s.damaged ? "dmg" : ""}" style="left:${100 * (s.time - job.started) / job.seconds}%"></i>`).join("");
  choose();
}

function load(view) {
  if (!video(view).getAttribute("src")) video(view).src = `${job.folder}/${view}.mp4`;
}

function choose() { // lay out the views, and load only those
  const row = shown().slice(1);
  for (const {view} of views) {
    const element = camera(view), place = row.indexOf(view), isMain = view === main;
    element.classList.toggle("main", isMain);
    element.classList.toggle("pip", place >= 0);
    element.classList.toggle("off", !isMain && place < 0);
    element.style.setProperty("--i", place);
    element.querySelector("span").textContent = isMain && auto ? `Auto: ${label(view)}` : label(view);
    element.setAttribute("aria-label", isMain ? `${label(view)} camera` : `Switch to the ${label(view)} camera`);
    if (!isMain && place < 0) video(view).pause();
    else load(view);
  }
  $("picker").innerHTML = `<div class="opt"><label><input type="checkbox" id="opt-auto" ${auto ? "checked" : ""}>Choose the best angle for me</label>` +
    `<label><input type="checkbox" id="opt-thoughts" ${thoughts ? "checked" : ""}>Draw what it is thinking</label></div><ul>` +
    views.map(({view, label}) => `<li><button data-main="${view}" aria-pressed="${view === main}"><b>${label}</b></button></li>`).join("") + "</ul>";
  line();
}

function line() { // keep the videos at the same moment as the clock
  for (const view of shown()) {
    const v = video(view);
    if (!v.readyState) continue;
    v.playbackRate = speed;
    const goal = Math.min(time, (v.duration || time) - 0.03);
    if (Math.abs(v.currentTime - goal) > (playing ? 0.2 : 0.03) && !v.seeking) v.currentTime = Math.max(goal, 0);
    if (playing && v.paused) v.play().catch(() => {});
    if (!playing && !v.paused) v.pause();
  }
}

function tick(at) {
  const passed = Math.min((at - last) / 1000, 0.25); last = at;
  if (playing && !dragging && video(main).readyState >= 2) time += passed * speed; // waits while it loads
  if (time >= job.seconds) { time = job.seconds; if (playing) set(false); }
  line(); show();
  requestAnimationFrame(tick);
}

function set(on) {
  if (on && time >= job.seconds) time = 0;
  playing = on;
  if (on && auto) new Set(Object.values(BEST)).forEach(load); // ready before they are needed
}

function show() {
  let moment = job.moments[0];
  for (const m of job.moments) if (m.time <= time + 0.001) moment = m;
  const step = job.running.find(r => r.from <= time && time < r.to), {board} = moment;
  const best = auto && step && BEST[step.tool];
  if (best && best !== main) {
    load(best);
    if (video(best).readyState >= 2) { main = best; choose(); } // until then, the old view goes on
  }
  $("play").textContent = playing ? "Pause" : time >= job.seconds ? "Again" : "Play";
  $("speed").textContent = `${speed}×`;
  if (!dragging) $("seek").value = time;
  $("clock").textContent = `${time.toFixed(0)} of ${job.seconds.toFixed(0)} s`;
  draw();
  const now = JSON.stringify([job.folder, job.moments.indexOf(moment), step?.from, playing, [...opened]]);
  if (now === key) return;
  key = now;
  const over = time >= job.seconds;
  document.body.dataset.s = over ? "done" : step ? "working" : "ready";
  $("says").innerHTML = over ? `<b>Done</b> · ${board.placed} ${board.placed === 1 ? "part" : "parts"} sorted` :
    `<b>${playing ? "Working" : "Paused"}</b>` + (step ? ` · ${esc(step.text)}` : "");
  const minutes = board.seconds / 60;
  $("score").innerHTML = [["Sorted", board.placed], ["Per minute", board.placed && minutes ? (board.placed / minutes).toFixed(1) : 0],
    ["Damaged found", board.damaged, "warn"], ["Recovered", board.recovered], ["Blocked by safety", board.blocked, "warn"]].map(([name, value, look]) =>
    `<div class="${+value ? look ?? "" : "zero"}"><dt>${name}</dt><dd>${value}</dd></div>`).join("");
  const rows = moment.steps.map(i => {
    const s = job.steps[i], isOpen = opened.has(i), at = Math.max(s.time - job.started, 0);
    const look = ["failed", "blocked"].includes(s.mark) ? "bad" : s.damaged || s.mark === "fault" ? "dmg" : ["look", "home", "skip", "thinking"].includes(s.kind) ? "quiet" : "";
    return `<li class="${look}"><button class="row" data-step="${i}" aria-expanded="${isOpen}"><time>${at.toFixed(1)}</time><i></i><span>${esc(s.text)}` +
      `${s.detail ? `<small>${esc(s.detail)}</small>` : ""}</span>${s.image ? `<img src="${job.folder}/${esc(s.image)}" alt="Close-up">` : ""}</button>` +
      (isOpen ? `<div class="more"><p>${esc(s.why || "No reason was given for this step.")}</p><button data-go="${at}">Play from here</button></div>` : "") + "</li>";
  });
  if (step && !["look", "wait"].includes(step.tool)) rows.push(`<li class="now"><div class="row"><time>now</time><i></i><span>${esc(step.text)}</span></div></li>`);
  const asked = `<li class="note">Asked to: ${esc(job.instruction)}</li>`;
  $("steps").innerHTML = rows.reverse().join("") + asked;
  const parts = Object.values(board.parts);
  $("parts").innerHTML = parts.length ? "<table><thead><tr><th>Part</th><th>Condition</th><th>Where</th></tr></thead><tbody>" + parts.map(p => {
    const [mood, damage] = p.damage === "not checked" ? ["q", "Not checked"] : p.damage === "none" ? ["g", "Good"] : ["w", cap(p.damage)];
    return `<tr><td>${esc(`${p.part}, ${p.color} ${p.shape}`)}</td><td class="${mood}">${damage}</td><td>${esc(cap(p.now))}</td></tr>`;
  }).join("") + "</tbody></table>" : '<p class="note">The robot has not looked yet.</p>';
}

function draw() { // positions come in picture heights from the center
  const list = job.thoughts[main] ?? [], svg = $("draw");
  let d = null;
  if (thoughts && video(main).readyState >= 2) for (const [at, drawn] of list) { if (at > time) break; d = drawn; }
  if (!d) { if (svg.innerHTML) svg.innerHTML = ""; return; }
  const width = svg.clientWidth, height = svg.clientHeight, wide = camera(main).classList.contains("wide");
  const shape = wide ? 16 / 9 : 4 / 3, scale = (wide ? Math.max : Math.min)(height, width / shape);
  const place = ([x, y]) => [(width / 2 + x * scale).toFixed(1), (height / 2 + y * scale).toFixed(1)];
  const points = many => many.map(p => place(p).join()).join(" ");
  let html = d.bin ? `<polygon class="bin" points="${points(d.bin)}"/>` : "";
  if (d.path) { const [x, y] = place(d.path.at(-1)); html += `<polyline class="path" points="${points(d.path)}"/><circle cx="${x}" cy="${y}" r="5"/>`; }
  if (d.box) {
    const [x, y] = place(d.box).map(v => v - 6), [right, bottom] = place(d.box.slice(2)).map(v => +v + 6);
    html += `<rect class="box" rx="4" x="${x}" y="${y}" width="${right - x}" height="${bottom - y}"/><text x="${x}" y="${y - 7}">${esc(d.label)}</text>`;
  }
  svg.innerHTML = html;
}

function about() {
  $("card").hidden = false;
  $("card").innerHTML = `<section><h2>Watch a robot follow plain instructions</h2><p>You are looking at recordings of a simulated robot arm. ` +
    `It was told, in plain English: <b>“${esc(job.instruction)}”</b>.</p><p>It finds the parts with its cameras, checks them for damage, and sorts them. ` +
    `A safety check approves every motion first. Click any step to see why the robot did it.</p><div class="do"><button class="go">Play</button></div></section>`;
  set(false); $("card").querySelector(".go").focus();
}
$("card").onclick = ({target}) => { if (target.closest(".go")) { $("card").hidden = true; set(true); } };
$("about").onclick = about;
$("play").onclick = () => set(!playing);
$("speed").onclick = () => { speed = {1: 2, 2: 4, 4: 1}[speed]; };
$("angles").onclick = () => { $("picker").hidden = !$("picker").hidden; $("angles").setAttribute("aria-expanded", !$("picker").hidden); };
function pick(view) { auto = false; if (small.includes(view)) small = small.map(v => v === view ? main : v); main = view; choose(); }
$("cams").onclick = ({target}) => { const pip = target.closest(".pip"); if (pip) pick(pip.dataset.view); };
$("picker").onclick = ({target}) => { const button = target.closest("[data-main]"); if (button) pick(button.dataset.main); };
$("picker").onchange = ({target}) => { if (target.id === "opt-auto") auto = target.checked; else thoughts = target.checked; choose(); };
$("seek").oninput = () => { dragging = true; time = +$("seek").value; };
$("seek").onchange = () => { dragging = false; };
$("steps").onclick = ({target}) => {
  const button = target.closest("button");
  if (!button) return;
  if (button.dataset.go) { time = +button.dataset.go; return set(true); }
  const step = +button.dataset.step;
  if (!opened.delete(step)) opened.add(step);
};
$("tabs").onclick = ({target}) => {
  const tab = target.dataset.t;
  if (!tab) return;
  for (const b of $("tabs").children) b.setAttribute("aria-pressed", b.dataset.t === tab);
  $("steps").hidden = tab !== "steps"; $("parts").hidden = tab !== "parts";
};
addEventListener("keydown", event => {
  if (/INPUT|SELECT|BUTTON|A/.test(event.target.tagName) || event.metaKey || event.ctrlKey) return;
  if (event.key === " ") { event.preventDefault(); set(!playing); }
  if (views[event.key - 1]) pick(views[event.key - 1].view);
});
$("job").innerHTML = jobs.map((j, i) => `<option value="${i}">${esc(j.instruction)}${j.changes.length ? `, then “${esc(j.changes[0])}”` : ""}</option>`).join("");
$("job").onchange = () => { open(+$("job").value); set(true); };
open(0); about(); requestAnimationFrame(tick);
