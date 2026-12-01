/* SPDX-License-Identifier: GPL-3.0-or-later */
"use strict";

const input = document.querySelector("#midi-input");
const preset = document.querySelector("#midi-preset");
const apply = document.querySelector("#midi-apply");
const status = document.querySelector("#midi-status");
const help = document.querySelector("#preset-help");
const kill = document.querySelector("#midi-kill");
let state;
let saving = false;

async function midiRequest(path, options) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "Couldn't read MIDI settings.");
  return data;
}

function updateHelp() {
  const selected = state?.presets.find(item => item.id === preset.value);
  help.textContent = selected?.help || "";
  help.hidden = !selected;
  apply.disabled = saving || input.disabled || preset.value === (state.selected_presets[input.value] || "");
}

function render(data, message = "") {
  const port = data.ports.includes(input.value) ? input.value : (data.ports[0] || "");
  const previous = input.value === port ? preset.value : "";
  const dirty = state && input.value === port && previous !== (state.selected_presets[port] || "");
  state = data;
  const ports = data.ports.map(name => new Option(name, name));
  input.replaceChildren(...(ports.length ? ports : [new Option("No MIDI input", "")]));
  input.value = port;
  input.disabled = !port;
  preset.replaceChildren(new Option("Learned mappings only", ""),
    ...data.presets.map(item => new Option(item.label, item.id)));
  preset.value = dirty && !message ? previous : (data.selected_presets[port] || "");
  preset.disabled = !port;
  status.classList.toggle("red", !data.available);
  status.classList.toggle("green", Boolean(port));
  status.textContent = message || data.error || (port
    ? "Learned mappings take priority. Preset Kill and Shift controls are reserved."
    : "Plug in a USB MIDI controller to apply a preset.");
  updateHelp();
}

input.addEventListener("change", () => {
  preset.value = state.selected_presets[input.value] || "";
  updateHelp();
});
preset.addEventListener("change", updateHelp);

async function killOutput() {
  kill.classList.add("is-danger", "is-blink");
  try {
    const data = await midiRequest("/api/kill", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({on: true}),
    });
    kill.classList.toggle("is-danger", data.killed);
    kill.classList.toggle("is-blink", data.killed);
    status.classList.add("red");
    status.textContent = "Output killed. Restore output from Live.";
  } catch (error) {
    status.textContent = error.message;
  }
}

kill.addEventListener("click", killOutput);
addEventListener("keydown", event => {
  if (event.key === "Escape") killOutput();
});

document.querySelector("#preset-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (apply.disabled) return;
  saving = true;
  updateHelp();
  try {
    const data = await midiRequest("/api/midi/preset", {
      method: "PUT",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({port: input.value, preset: preset.value}),
    });
    render(data, preset.value ? "Preset applied." : "Preset removed.");
  } catch (error) {
    status.textContent = error.message;
  } finally {
    saving = false;
    updateHelp();
  }
});

async function refresh() {
  if (saving) return;
  try {
    const data = await midiRequest("/api/midi");
    if (!saving && (!state || data.error !== state.error ||
        JSON.stringify(data.ports) !== JSON.stringify(state.ports) ||
        JSON.stringify(data.selected_presets) !== JSON.stringify(state.selected_presets))) render(data);
  } catch (error) {
    status.textContent = error.message;
  }
}

refresh();
setInterval(refresh, 2000);
