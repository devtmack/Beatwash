/* SPDX-License-Identifier: GPL-3.0-or-later */
"use strict";

const $ = sel => document.querySelector(sel);
const list = $("#v-list"), empty = $("#v-empty"), detail = $("#v-detail");
const status = $("#v-status"), loaded = $("#v-loaded"), kill = $("#v-kill");
const dialog = $("#v-confirm");
let venues = [], current = "", selected = "";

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

function render(data) {
  venues = data.venues;
  current = data.current;
  if (data.id) selected = data.id;
  if (!venues.some(v => v.id === selected)) selected = current || (venues[0] && venues[0].id) || "";
  const cur = venues.find(v => v.id === current);
  loaded.textContent = cur ? `Loaded: ${cur.name}` : "No venue loaded";

  list.replaceChildren(...venues.map(v => {
    const li = document.createElement("li");
    li.setAttribute("role", "option");
    li.tabIndex = 0;
    li.setAttribute("aria-selected", String(v.id === selected));
    li.dataset.id = v.id;
    li.append(v.name);
    if (v.id === current) {
      const pill = document.createElement("span");
      pill.className = "bw-pill green";
      pill.textContent = "Loaded";
      li.append(pill);
    }
    const n = document.createElement("small");
    n.textContent = `${v.fixtures} fixtures`;
    li.append(n);
    return li;
  }));
  empty.hidden = venues.length > 0;
  showDetail();
}

function showDetail() {
  const v = venues.find(x => x.id === selected);
  detail.hidden = !v;
  if (!v) return;
  $("#v-name").value = v.name;
  $("#v-fixtures").textContent = v.fixtures;
  $("#v-groups").textContent = v.groups.length;
  $("#v-saved").textContent = (v.groups.length ? `Groups: ${v.groups.join(", ")}. ` : "") +
    (v.saved ? `Saved ${v.saved.replace("T", " ")}` : "");
  $("#v-export").href = `/api/venues/${encodeURIComponent(v.id)}/export`;
  $("#v-export").setAttribute("download", `${v.id}.beatwash-venue.json`);
}

function pick(id) {
  selected = id;
  for (const li of list.children) li.setAttribute("aria-selected", String(li.dataset.id === id));
  showDetail();
}

list.addEventListener("click", e => {
  const li = e.target.closest("li");
  if (li) pick(li.dataset.id);
});
list.addEventListener("keydown", e => {
  const li = e.target.closest("li");
  if (!li) return;
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(li.dataset.id); }
  if (e.key === "ArrowDown" && li.nextElementSibling) { li.nextElementSibling.focus(); pick(li.nextElementSibling.dataset.id); }
  if (e.key === "ArrowUp" && li.previousElementSibling) { li.previousElementSibling.focus(); pick(li.previousElementSibling.dataset.id); }
});

function confirmStep(title, text, yes) {
  $("#v-confirm-t").textContent = title;
  $("#v-confirm-d").textContent = text;
  $("#v-confirm-yes").textContent = yes;
  dialog.showModal();
  return new Promise(resolve => {
    const done = ok => () => { dialog.close(); resolve(ok); };
    $("#v-confirm-yes").onclick = done(true);
    $("#v-confirm-no").onclick = done(false);
    dialog.oncancel = done(false);
  });
}

async function run(fn, okText) {
  try {
    render(await fn());
    if (okText) say(okText);
  } catch (err) {
    say(err.message, "red");
  }
}

const sel = () => venues.find(v => v.id === selected);
const path = id => `/api/venues/${encodeURIComponent(id)}`;

$("#v-load").addEventListener("click", async () => {
  const v = sel();
  if (!v || !await confirmStep(`Load ${v.name}?`,
    "The patch, stage, group levels, look and MIDI presets switch to this venue right away. Save the current rig first if you want to keep it.",
    "Load venue")) return;
  run(() => call("POST", `${path(v.id)}/load`), `${v.name} loaded.`);
});

$("#v-overwrite").addEventListener("click", async () => {
  const v = sel();
  if (!v || !await confirmStep(`Save over ${v.name}?`,
    "This venue gets the rig as it is now. Its old contents are replaced.", "Save over it")) return;
  run(() => call("POST", "/api/venues", {name: v.name, id: v.id}), `${v.name} saved.`);
});

// Renaming is just editing the name: it saves on Enter or when the field loses focus.
function rename() {
  const v = sel(), name = $("#v-name").value.trim();
  if (v && name && name !== v.name) run(() => call("PUT", path(v.id), {name}), "Renamed.");
}
$("#v-name").addEventListener("change", rename);
$("#v-name").addEventListener("keydown", e => {
  if (e.key === "Enter") { e.preventDefault(); $("#v-name").blur(); }
});

$("#v-dup").addEventListener("click", () => {
  const v = sel();
  if (v) run(() => call("POST", `${path(v.id)}/duplicate`, {}), `Copied ${v.name}.`);
});

$("#v-delete").addEventListener("click", async () => {
  const v = sel();
  if (!v || !await confirmStep(`Delete ${v.name}?`,
    "The venue file is removed. The rig that's running now doesn't change.", "Delete")) return;
  selected = "";
  run(() => call("DELETE", path(v.id)), `${v.name} deleted.`);
});

$("#v-new").addEventListener("submit", e => {
  e.preventDefault();
  const name = $("#v-new-name").value.trim();
  if (!name) return;
  run(async () => {
    const data = await call("POST", "/api/venues", {name});
    $("#v-new-name").value = "";
    return data;
  }, `${name} saved.`);
});

$("#v-file").addEventListener("change", async e => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  let data;
  try {
    data = JSON.parse(await file.text());
  } catch {
    say("That file isn't a Beatwash venue.", "red");
    return;
  }
  run(() => call("POST", "/api/venues/import", data), `Imported ${data.name || "the venue"}. Load it when you're ready.`);
});

// Kill stays one press (or Esc) away on every page.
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
  if (e.key === "Escape") killOutput();
});

run(() => call("GET", "/api/venues"));
