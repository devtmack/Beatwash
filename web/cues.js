/* SPDX-License-Identifier: GPL-3.0-or-later */
"use strict";

// Manual cues: playback strips (GO, back, pause, release, fader), the cue list, recording,
// the selected playback's stack, each group's Auto / Manual / Blend mode, and the timeline
// of the track playing now (playback actions on its beat grid, against its phrases).
const $ = sel => document.querySelector(sel);
const status = $("#c-status"), kill = $("#c-kill");
const TAG_NAMES = {pink: "Pink", red: "Red", orange: "Orange", yellow: "Yellow", green: "Green",
  aqua: "Aqua", blue: "Blue", purple: "Purple"};
let S = null;              // last state from /api/cues
let pbSel = 1;             // selected playback
let cueSel = "";           // selected cue
let newTag = "blue", editTag = "blue";
const newGroups = new Set();   // empty = all fixtures
const strips = [];
let dragging = 0;              // playback number whose fader is being moved

async function call(method, path, body) {
  const opts = {method, headers: {}};
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `That didn't work (${r.status}).`);
  return data;
}

function say(text, tone = "green") {
  status.hidden = !text;
  status.textContent = text;
  status.classList.toggle("green", tone === "green");
  status.classList.toggle("red", tone === "red");
}

async function run(fn, okText) {
  try {
    render(await fn());
    if (okText) say(okText);
  } catch (err) {
    say(err.message, "red");
  }
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

function key(text, cls, sub) {
  const b = el("button", "bw-key" + (cls ? " " + cls : ""), text);
  b.type = "button";
  if (sub) b.append(el("small", "", sub));
  return b;
}

const cueName = id => (S && S.cues.find(c => c.id === id) || {}).name || "";
const pbPath = (n, what) => `/api/playbacks/${n}/${what}`;
const pbLabel = p => p.name || `Playback ${p.number}`;

// ------------------------------------------------------------------ playback strips
function buildStrips(n) {
  const box = $("#c-pbs");
  for (let i = 1; i <= n; i++) {
    const s = el("div", "bw-panel c-pb");
    const name = key("", "small c-name");
    name.append(el("span", "", `${i}`));
    name.addEventListener("click", () => { pbSel = i; render(S); });
    const read = el("div", "bw-readout");
    const now = el("small", "", "Off");
    const cue = el("b", "", "–");
    read.append(now, cue);
    const next = el("span", "bw-caption c-next", "");
    const meter = el("div", "bw-meter green");
    const fill = el("i");
    fill.style.width = "0";
    meter.append(fill);
    const level = el("div", "c-level");
    const lv = el("b", "", "100");
    level.append(el("span", "bw-caption", "Fader"), lv);
    const fader = el("input", "bw-fader v");
    Object.assign(fader, {type: "range", min: 0, max: 100, step: 1, value: 100});
    fader.setAttribute("aria-label", `Playback ${i} fader`);
    let pending = null, sending = false;
    const send = async () => {
      if (sending || pending === null) return;
      sending = true;
      const v = pending;
      pending = null;
      try { await call("POST", pbPath(i, "fader"), {value: v}); } catch (err) { say(err.message, "red"); }
      sending = false;
      send();
    };
    fader.addEventListener("input", () => { lv.textContent = fader.value; pending = fader.value / 100; send(); });
    fader.addEventListener("pointerdown", () => { dragging = i; });
    addEventListener("pointerup", () => { if (dragging === i) dragging = 0; });
    const go = key("Go", "c-go");
    go.addEventListener("click", () => { pbSel = i; run(() => call("POST", pbPath(i, "go"))); });
    const row = el("div", "c-row");
    const back = key("Back", "small lo"), pause = key("Pause", "small"), rel = key("Release", "small lo");
    back.addEventListener("click", () => run(() => call("POST", pbPath(i, "back"))));
    pause.addEventListener("click", () => run(() => call("POST", pbPath(i, "pause"))));
    rel.addEventListener("click", () => run(() => call("POST", pbPath(i, "release"))));
    row.append(back, pause, rel);
    s.append(name, read, next, meter, level, fader, go, row);
    box.append(s);
    strips.push({name, now, cue, next, fill, lv, fader, go, back, pause, rel});
  }
}

function renderStrips() {
  S.playbacks.forEach((p, idx) => {
    const s = strips[idx];
    if (!s) return;
    s.name.firstChild.textContent = `${p.number} ${p.name || ""}`.trim();
    s.name.setAttribute("aria-pressed", String(p.number === pbSel));
    s.now.textContent = p.releasing ? "Releasing" : p.paused ? "Paused" : p.active ? `Cue ${p.index + 1} of ${p.cues.length}` : "Off";
    s.now.classList.toggle("warn", p.paused);
    s.cue.textContent = p.active ? p.cue_name : "–";
    s.next.textContent = p.next ? `Next: ${cueName(p.next)}` : (p.cues.length ? "" : "No cues");
    s.fill.style.width = `${Math.round((p.active ? p.progress : 0) * 100)}%`;
    if (dragging !== p.number && document.activeElement !== s.fader) {
      s.fader.value = Math.round(p.fader * 100);
      s.lv.textContent = s.fader.value;
    }
    s.go.classList.toggle("is-live", p.active && !p.releasing);
    s.go.disabled = !p.cues.length;
    s.back.disabled = !p.cues.length;
    s.pause.disabled = !p.active;
    s.pause.classList.toggle("is-armed", p.paused);
    s.rel.disabled = !p.active;
  });
}

// ------------------------------------------------------------------ cue list
function tagPill(tag) {
  const pill = el("span", "bw-pill", TAG_NAMES[tag] ? TAG_NAMES[tag].slice(0, 1) : "");
  pill.style.background = `var(--bw-cue-${tag})`;
  pill.title = TAG_NAMES[tag] || tag;
  return pill;
}

let cuesKey = "";
function renderCues() {
  const body = $("#c-cues");
  const p = S.playbacks[pbSel - 1];
  // rebuilt only when something in it changes, so a tap is never lost to a redraw
  const k = JSON.stringify([S.cues, cueSel, pbSel, p.cue, p.name]);
  if (k !== cuesKey) {
  cuesKey = k;
  body.replaceChildren(...S.cues.map(c => {
    const tr = el("tr");
    tr.dataset.id = c.id;
    if (c.id === cueSel) tr.className = "is-sel";
    if (p && p.cue === c.id) tr.setAttribute("aria-current", "true");
    const tag = el("td");
    tag.append(tagPill(c.tag));
    const recall = key("Recall", "small");
    recall.title = `Play on ${pbLabel(p)}`;
    recall.addEventListener("click", e => {
      e.stopPropagation();
      run(() => call("POST", pbPath(pbSel, "goto"), {cue: c.id}), `${c.name} on ${pbLabel(p)}.`);
    });
    const go = el("td");
    go.append(recall);
    tr.append(tag, el("td", "", c.name), el("td", "", String(c.fixtures.length)),
      el("td", "", `${c.fade}s`), el("td", "", `${c.delay}s`), go);
    tr.addEventListener("click", () => { cueSel = c.id; fillCue(); render(S); });
    return tr;
  }));
  }
  $("#c-empty").hidden = S.cues.length > 0;
  const cue = S.cues.find(c => c.id === cueSel);
  $("#c-cue-edit").hidden = !cue;
  if (cue) {
    $("#c-cue-add").textContent = `Add to ${pbLabel(p)}`;
    paintTags($("#c-cue-tags"), editTag);
  }
}

function fillCue() {
  const cue = S && S.cues.find(c => c.id === cueSel);
  if (!cue) return;
  $("#c-cue-name").value = cue.name;
  $("#c-cue-fade").value = cue.fade;
  $("#c-cue-delay").value = cue.delay;
  editTag = cue.tag;
}

function buildTags(box, pick) {
  for (const t of Object.keys(TAG_NAMES)) {
    const b = el("button", "bw-pad");
    b.type = "button";
    b.dataset.tag = t;
    b.setAttribute("role", "radio");
    b.append(el("span", "", TAG_NAMES[t]));
    const bar = el("span", "bar"), i = el("i");
    i.style.background = `var(--bw-cue-${t})`;
    bar.append(i);
    b.append(bar);
    b.addEventListener("click", () => { pick(t); paintTags(box, t); });
    box.append(b);
  }
}
function paintTags(box, tag) {
  for (const b of box.children) {
    b.setAttribute("aria-pressed", String(b.dataset.tag === tag));
    b.setAttribute("aria-checked", String(b.dataset.tag === tag));
  }
}

// ------------------------------------------------------------------ record, playback editor, modes
function renderGroups() {
  const box = $("#c-new-groups");
  const want = ["", ...S.groups];
  if (box.dataset.k !== want.join("|")) {
    box.dataset.k = want.join("|");
    box.replaceChildren(...want.map(g => {
      const b = key(g || "All", "small");
      b.dataset.group = g;
      b.addEventListener("click", () => {
        if (!g) newGroups.clear();
        else if (newGroups.has(g)) newGroups.delete(g);
        else newGroups.add(g);
        renderGroups();
      });
      return b;
    }));
  }
  for (const b of box.children) {
    const g = b.dataset.group;
    b.setAttribute("aria-pressed", String(g ? newGroups.has(g) : newGroups.size === 0));
  }
}

function renderPlayback() {
  const p = S.playbacks[pbSel - 1];
  if (document.activeElement !== $("#c-pb-name")) $("#c-pb-name").value = p.name;
  $("#c-pb-name").placeholder = `Playback ${p.number}`;
  $("#c-pb-htp").setAttribute("aria-pressed", String(p.merge === "htp"));
  $("#c-pb-ltp").setAttribute("aria-pressed", String(p.merge === "ltp"));
  const list = $("#c-pb-cues");
  const k = JSON.stringify([p.number, p.cues, p.active && p.index, S.cues.map(c => c.name)]);
  if (k === list.dataset.k) { $("#c-pb-empty").hidden = p.cues.length > 0; return; }
  list.dataset.k = k;
  list.replaceChildren(...p.cues.map((id, i) => {
    const li = el("li");
    if (p.active && p.index === i) li.className = "is-sel";
    li.append(el("span", "", `${i + 1}  ${cueName(id)}`));
    const move = (from, to) => {
      const cues = [...p.cues];
      const [c] = cues.splice(from, 1);
      cues.splice(to, 0, c);
      run(() => call("PUT", `/api/playbacks/${p.number}`, {cues}));
    };
    const up = key("Up", "small lo"), down = key("Down", "small lo"), out = key("Remove", "small lo");
    up.disabled = i === 0;
    down.disabled = i === p.cues.length - 1;
    up.addEventListener("click", () => move(i, i - 1));
    down.addEventListener("click", () => move(i, i + 1));
    out.addEventListener("click", () => {
      const cues = p.cues.filter((_, k) => k !== i);
      run(() => call("PUT", `/api/playbacks/${p.number}`, {cues}));
    });
    li.append(up, down, out);
    return li;
  }));
  $("#c-pb-empty").hidden = p.cues.length > 0;
}

function renderModes() {
  const box = $("#c-modes");
  const k = S.groups.join("|");
  if (box.dataset.k !== k) {
    box.dataset.k = k;
    box.replaceChildren(...S.groups.map(g => {
      const row = el("div", "c-mode");
      row.dataset.group = g;
      row.append(el("span", "", g));
      for (const [m, label] of [["auto", "Auto"], ["manual", "Manual"], ["blend", "Blend"]]) {
        const b = key(label, "small");
        b.dataset.mode = m;
        b.addEventListener("click", () => run(() => call("PUT", "/api/cues/modes", {group: g, mode: m}), `${g}: ${label}.`));
        row.append(b);
      }
      return row;
    }));
  }
  for (const row of box.children) {
    const mode = S.modes[row.dataset.group] || S.default_mode;
    for (const b of row.querySelectorAll("button")) b.setAttribute("aria-pressed", String(b.dataset.mode === mode));
  }
}

// ------------------------------------------------------------------ timeline
const SECTION_NAMES = {intro: "Intro", groove: "Groove", build: "Build", drop: "Drop", "break": "Break", outro: "Outro"};
const ACTION_NAMES = {go: "GO", back: "Back", goto: "Go to", release: "Release"};
const barBeat = b => `${Math.floor(b / 4) + 1}.${Math.floor(b) % 4 + 1}`;
const phraseAt = (t, b) => (t.phrases || []).find(p => p.start_beat <= b && b < p.start_beat + p.beats);
let tlKey = "", optKey = "";

function setOptions(sel, items) {
  const keep = sel.value;
  sel.replaceChildren(...items.map(([v, text]) => { const o = el("option", "", text); o.value = v; return o; }));
  if (items.some(([v]) => v === keep)) sel.value = keep;
}

let tlOpened = false;
function renderTimeline() {
  const t = S.timeline || {};
  // The timeline sits closed until a track has one, then opens once by itself.
  if (!tlOpened && t.saved) { $("#c-tl-more").open = true; tlOpened = true; }
  const playing = !!t.playing, beat = t.beat || 0, track = t.track || {};
  $("#c-tl-title").textContent = track.title || (playing ? "Unknown track" : "Waiting for a track");
  $("#c-tl-artist").textContent = [track.artist, track.deck ? `deck ${track.deck}` : ""].filter(Boolean).join(" · ");
  $("#c-tl-pos").textContent = t.available ? barBeat(beat) : "–";
  const ph = t.available ? phraseAt(t, beat) : null;
  $("#c-tl-sec").textContent = ph ? (SECTION_NAMES[ph.section] || ph.section) : "–";
  const on = $("#c-tl-on");
  on.setAttribute("aria-pressed", String(!!t.on));
  on.lastChild.textContent = t.on ? "Fires on the beat" : "Off, nothing fires";
  const n = (t.entries || []).length;
  $("#c-tl-note").textContent = !t.available ?
    "The timeline needs a track with rekordbox phrases, playing on the XDJ-XZ. Cues stay manual until then." :
    `${n} entr${n === 1 ? "y" : "ies"} on this track. ${t.saved} track${t.saved === 1 ? " has" : "s have"} a timeline.`;
  for (const f of $("#c-tl-form").elements) f.disabled = !t.available;

  const opts = JSON.stringify([S.playbacks.map(pbLabel), S.cues.map(c => [c.id, c.name])]);
  if (opts !== optKey) {
    optKey = opts;
    setOptions($("#c-tl-pb"), S.playbacks.map(p => [String(p.number), `${p.number} ${p.name || ""}`.trim()]));
    setOptions($("#c-tl-cue"), S.cues.map(c => [c.id, c.name]));
  }

  const strip = $("#c-tl-strip"), ticks = $("#c-tl-ticks"), head = $("#c-tl-head");
  const phrases = t.available ? t.phrases : [];
  const last = phrases[phrases.length - 1], total = last ? last.start_beat + last.beats : 0;
  const k = JSON.stringify([phrases, t.entries, S.playbacks.map(pbLabel), S.cues.map(c => c.name)]);
  if (k !== tlKey) {
    tlKey = k;
    strip.querySelectorAll("button,.c-mark").forEach(e => e.remove());
    ticks.textContent = "";
    if (!phrases.length) {
      const d = el("button", "c-s-idle", "No song structure yet");
      d.type = "button"; d.disabled = true; d.style.flex = "1";
      strip.insertBefore(d, head);
    }
    for (const p of phrases) {
      const d = el("button", `c-s-${p.section}`, SECTION_NAMES[p.section] || p.section);
      d.type = "button";
      d.style.flex = String(p.beats);
      d.dataset.end = String(p.start_beat + p.beats);
      d.title = `${SECTION_NAMES[p.section] || p.section} from bar ${barBeat(p.start_beat)}`;
      d.addEventListener("click", () => {
        $("#c-tl-bar").value = String(Math.floor(p.start_beat / 4) + 1);
        $("#c-tl-beat").value = String(Math.floor(p.start_beat) % 4 + 1);
      });
      strip.insertBefore(d, head);
    }
    if (total) {
      const starts = new Set(phrases.map(p => Math.round(p.start_beat)));
      const bars = Math.floor(total / 4), every = bars > 240 ? 4 : bars > 120 ? 2 : 1;
      for (let b = 0; b <= bars; b++) {
        const phrase = starts.has(b * 4);
        if (!phrase && b % every) continue;
        const i = el("i", phrase ? "p" : "");
        i.style.left = `${100 * b * 4 / total}%`;
        ticks.append(i);
      }
      for (const e of t.entries) {
        const m = el("span", "c-mark", String(e.pb));
        m.style.left = `${100 * e.beat / total}%`;
        strip.append(m);
      }
    }
    $("#c-tl-rows").replaceChildren(...(t.entries || []).map((e, i) => {
      const tr = el("tr");
      const p = S.playbacks[e.pb - 1];
      const at = phraseAt(t, e.beat);
      const del = key("Delete", "small lo");
      del.addEventListener("click", () => run(() => call("DELETE", `/api/timeline/${i}`), "Entry deleted."));
      const cell = el("td");
      cell.append(del);
      tr.append(el("td", "", barBeat(e.beat)), el("td", "", at ? (SECTION_NAMES[at.section] || at.section) : "–"),
        el("td", "", p ? pbLabel(p) : String(e.pb)),
        el("td", "", e.do === "goto" ? `Go to ${cueName(e.cue) || e.cue}` : ACTION_NAMES[e.do]), cell);
      return tr;
    }));
  }
  head.hidden = !total;
  if (total) {
    head.style.left = `${100 * beat / total}%`;
    for (const d of strip.querySelectorAll("button[data-end]")) d.classList.toggle("done", +d.dataset.end <= beat);
  }
}

function render(data) {
  if (!data || !data.playbacks) return;
  S = data;
  if (!strips.length) buildStrips(S.playbacks.length);
  if (cueSel && !S.cues.some(c => c.id === cueSel)) cueSel = "";
  const on = S.playbacks.filter(p => p.active).length;
  $("#c-summary").textContent = S.killed ? "Output is killed. Restore it from Live." :
    S.source !== "live" ? "Cues play over the live engine. Switch Live back to the engine to use them." :
    `${S.cues.length} cue${S.cues.length === 1 ? "" : "s"}, ${on} playback${on === 1 ? "" : "s"} running`;
  kill.classList.toggle("is-danger", S.killed);
  kill.classList.toggle("is-blink", S.killed);
  renderStrips();
  renderCues();
  renderGroups();
  renderPlayback();
  renderModes();
  renderTimeline();
}

// ------------------------------------------------------------------ actions
buildTags($("#c-new-tags"), t => { newTag = t; });
paintTags($("#c-new-tags"), newTag);
buildTags($("#c-cue-tags"), t => { editTag = t; });

$("#c-record").addEventListener("submit", e => {
  e.preventDefault();
  const name = $("#c-new-name").value.trim();
  if (!name) return;
  run(async () => {
    const data = await call("POST", "/api/cues", {name, tag: newTag, fade: +$("#c-new-fade").value || 0,
      delay: +$("#c-new-delay").value || 0, groups: [...newGroups]});
    $("#c-new-name").value = "";
    const made = data.cues[data.cues.length - 1];
    if (made) { cueSel = made.id; S = data; fillCue(); }
    return data;
  }, `Recorded ${name}.`);
});

$("#c-cue-save").addEventListener("click", () => {
  if (!cueSel) return;
  run(() => call("PUT", `/api/cues/${encodeURIComponent(cueSel)}`, {name: $("#c-cue-name").value,
    tag: editTag, fade: +$("#c-cue-fade").value || 0, delay: +$("#c-cue-delay").value || 0}), "Saved.");
});
$("#c-cue-update").addEventListener("click", () => {
  if (cueSel) run(() => call("POST", `/api/cues/${encodeURIComponent(cueSel)}/update`, {}), `${cueName(cueSel)} recorded over.`);
});
$("#c-cue-add").addEventListener("click", () => {
  const p = S && S.playbacks[pbSel - 1];
  if (p && cueSel) run(() => call("PUT", `/api/playbacks/${p.number}`, {cues: [...p.cues, cueSel]}), `Added to ${pbLabel(p)}.`);
});
$("#c-cue-delete").addEventListener("click", () => {
  if (!cueSel) return;
  const name = cueName(cueSel);
  const id = cueSel;
  const dialog = $("#c-confirm");
  $("#c-confirm-t").textContent = `Delete ${name}?`;
  dialog.showModal();
  const done = ok => () => {
    dialog.close();
    if (!ok) return;
    cueSel = "";
    run(() => call("DELETE", `/api/cues/${encodeURIComponent(id)}`), `${name} deleted.`);
  };
  $("#c-confirm-yes").onclick = done(true);
  $("#c-confirm-no").onclick = done(false);
  dialog.oncancel = done(false);
});

$("#c-pb-name").addEventListener("change", () => {
  run(() => call("PUT", `/api/playbacks/${pbSel}`, {name: $("#c-pb-name").value}));
});
$("#c-pb-htp").addEventListener("click", () => run(() => call("PUT", `/api/playbacks/${pbSel}`, {merge: "htp"})));
$("#c-pb-ltp").addEventListener("click", () => run(() => call("PUT", `/api/playbacks/${pbSel}`, {merge: "ltp"})));
$("#c-tl-on").addEventListener("click", () => {
  const on = !(S && S.timeline && S.timeline.on);
  run(() => call("PUT", "/api/timeline", {on}), on ? "Timeline on." : "Timeline off. Nothing fires from it.");
});
$("#c-tl-do").addEventListener("change", () => { $("#c-tl-cue-f").hidden = $("#c-tl-do").value !== "goto"; });
$("#c-tl-here").addEventListener("click", () => {
  const b = Math.ceil((S && S.timeline && S.timeline.beat) || 0);
  $("#c-tl-bar").value = String(Math.floor(b / 4) + 1);
  $("#c-tl-beat").value = String(b % 4 + 1);
});
$("#c-tl-form").addEventListener("submit", e => {
  e.preventDefault();
  const bar = Math.max(1, Math.round(+$("#c-tl-bar").value || 1));
  const entry = {beat: (bar - 1) * 4 + (+$("#c-tl-beat").value - 1), pb: +$("#c-tl-pb").value, do: $("#c-tl-do").value};
  if (entry.do === "goto") entry.cue = $("#c-tl-cue").value;
  run(() => call("POST", "/api/timeline", entry), `Added at bar ${barBeat(entry.beat)}.`);
});
$("#c-release-all").addEventListener("click", () => run(() => call("POST", "/api/cues/release-all"), "Every playback released."));

// Kill stays one press (or Esc) away on every page. Space is GO on the selected playback.
async function killOutput() {
  kill.classList.add("is-danger", "is-blink");
  try {
    await call("POST", "/api/kill", {on: true});
    say("Output killed. Restore output from Live.", "red");
  } catch (err) {
    say(err.message, "red");
  }
}
kill.addEventListener("click", killOutput);
addEventListener("keydown", e => {
  if (e.key === "Escape") { killOutput(); return; }
  const typing = /^(INPUT|SELECT|TEXTAREA|BUTTON)$/.test((e.target && e.target.tagName) || "");
  if (e.key === " " && !typing) {
    e.preventDefault();
    run(() => call("POST", pbPath(pbSel, "go")));
  }
});

async function poll() {
  try {
    render(await call("GET", "/api/cues"));
  } catch (err) {
    say(err.message, "red");
  }
  setTimeout(poll, 250);
}
poll();
