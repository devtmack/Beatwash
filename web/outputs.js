/* SPDX-License-Identifier: GPL-3.0-or-later */
"use strict";

const $ = id => document.getElementById(id);
const forms = $("route-list");
const message = $("output-message");
const kill = $("output-kill");
let state;
let saving = false;
let requestNumber = 0;

async function request(path, options) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "Couldn't reach Beatwash.");
  return data;
}

function json(method, data) {
  return {method, headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)};
}

function announce(text, error = false) {
  message.textContent = text;
  message.classList.toggle("red", error);
}

function updateFields(row) {
  const kind = row.querySelector('[name="kind"]').value;
  for (const label of row.querySelectorAll("[data-kind]")) {
    label.hidden = !label.dataset.kind.split(" ").includes(kind);
    label.querySelector("input").disabled = label.hidden;
  }
  const target = row.querySelector('[name="target"]');
  const host = row.querySelector('[name="host"]');
  target.min = kind === "art-net" ? 0 : 1;
  target.max = kind === "art-net" ? 32767 : 63999;
  target.required = kind !== "usb-dmx";
  host.required = kind === "art-net";
  row.querySelector('[data-label="target"]').textContent = kind === "art-net" ? "Art-Net universe (counts from 0)" : "sACN universe";
  row.querySelector('[data-label="host"]').textContent = kind === "art-net" ? "Node IP address" : "IP address (blank to send to every node)";
}

function addRoute(route) {
  const row = $("route-template").content.firstElementChild.cloneNode(true);
  for (const input of row.querySelectorAll("input, select")) {
    input.value = route[input.name] ?? ({target: route.universe, priority: 100, source_name: "Beatwash"}[input.name] ?? "");
  }
  row.querySelector('[name="kind"]').addEventListener("change", () => updateFields(row));
  row.querySelector("[data-remove]").addEventListener("click", () => row.remove());
  updateFields(row);
  forms.append(row);
}

function renderEditor(data) {
  forms.replaceChildren();
  for (const route of data.routes) addRoute(route);
  $("route-mode").textContent = data.routing === null
    ? "Automatic USB is selected. Saving routes replaces automatic routing."
    : "Universes without a route have no physical output. Add a second route to mirror a universe.";
  for (const id of ["add-route", "save-routes", "automatic-routes"]) $(id).disabled = saving;
}

function renderStatus(data) {
  const nodeStatus = $("node-status");
  nodeStatus.textContent = data.discovery_error || (data.nodes.length ? "" : "No Art-Net nodes found yet.");
  $("node-list").replaceChildren(...data.nodes.map(node => {
    const row = document.createElement("li");
    row.textContent = node.name + " · " + node.host + (node.universes.length ? " · " + node.universes.join(", ") : "");
    return row;
  }));
  $("node-addresses").replaceChildren(...data.nodes.map(node => new Option(node.name, node.host)));
  $("show-universes").replaceChildren(...data.universes.map(number => new Option(String(number))));
  $("serial-ports").replaceChildren(...data.serial_ports.map(port => new Option(port.description, port.device)));

  const outputs = data.legacy_artnet ? [...data.routes, {...data.legacy_artnet, active: true}] : data.routes;
  $("route-status").replaceChildren(...outputs.map(route => {
    const name = {"usb-dmx": "USB DMX", "art-net": "Art-Net", sacn: "sACN"}[route.kind];
    const address = route.kind === "usb-dmx" ? route.port || "Auto"
      : [route.host || "Multicast", route.target].filter(value => value !== undefined).join(" / ");
    const status = route.last_error || (!route.active ? "Simulated"
      : route.frames ? "Sending" : "Waiting for frames");
    const row = document.createElement("tr");
    for (const value of [route.universe ?? "All", name + " · " + address, route.fps, status]) {
      row.insertCell().textContent = value;
    }
    return row;
  }));
  kill.classList.toggle("is-danger", data.killed);
  kill.classList.toggle("is-blink", data.killed);
}

async function refresh() {
  if (saving) return;
  const number = ++requestNumber;
  try {
    const data = await request("/api/outputs");
    if (number !== requestNumber || saving) return;
    if (!state) {
      renderEditor(data);
      announce(data.sim ? "Simulation. Saved routes are used when Beatwash runs live." : "Routes are saved with this show.");
    }
    state = data;
    renderStatus(data);
  } catch (error) {
    if (number === requestNumber && !saving) announce(error.message, true);
  }
}

async function save(routing) {
  saving = true;
  ++requestNumber;
  for (const id of ["add-route", "save-routes", "automatic-routes"]) $(id).disabled = true;
  try {
    state = await request("/api/outputs", json("PUT", {routing}));
    renderEditor(state);
    renderStatus(state);
    announce(state.sim ? "Routes saved for live mode." : "Routes saved.");
  } catch (error) {
    announce(error.message, true);
  } finally {
    saving = false;
    for (const id of ["add-route", "save-routes", "automatic-routes"]) $(id).disabled = false;
  }
}

$("add-route").addEventListener("click", () => addRoute({kind: "art-net", universe: state.universes[0]}));
$("automatic-routes").addEventListener("click", () => save(null));
$("route-form").addEventListener("submit", event => {
  event.preventDefault();
  if (saving) return;
  const routes = Array.from(forms.children, row => Object.fromEntries(
    Array.from(row.querySelectorAll("input:enabled, select:enabled"), input => [
      input.name, input.type === "number" ? input.valueAsNumber : input.value.trim(),
    ])
  ));
  save({routes});
});

$("discover-nodes").addEventListener("click", async () => {
  try {
    await request("/api/outputs/discover", {method: "POST"});
    $("node-status").textContent = "Looking for Art-Net nodes…";
  } catch (error) {
    announce(error.message, true);
  }
});

async function killOutputs() {
  try {
    await request("/api/kill", json("POST", {on: true}));
    kill.classList.add("is-danger", "is-blink");
    announce("Output killed. Restore output from Live.");
  } catch (error) {
    announce(error.message, true);
  }
}

kill.addEventListener("click", killOutputs);
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !event.repeat) killOutputs();
});

refresh();
setInterval(refresh, 1000);
