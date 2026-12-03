/* SPDX-License-Identifier: GPL-3.0-or-later */
// Beatwash control page. Plain JS, no build step.
(function () {
  "use strict";
  var S = null;              // last /api/state
  var profiles = {};         // key -> summary
  var lastFrames = {};       // universe -> Uint8Array
  var curUni = 1;

  function $(id) { return document.getElementById(id); }
  function el(tag, attrs, text) {
    var e = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (k) {
      if (k === "class") e.className = attrs[k]; else e.setAttribute(k, attrs[k]);
    });
    if (text != null) e.textContent = text;
    return e;
  }
  function api(method, path, body) {
    return fetch(path, {method: method, headers: {"Content-Type": "application/json"},
      body: body ? JSON.stringify(body) : undefined})
      .then(function (r) { return r.json().then(function (j) { j._status = r.status; return j; }); });
  }

  // ------------------------------------------------------------------ views
  function show() {
    var v = (location.hash || "#live").slice(1);
    if (["live", "stage", "patch", "effects", "setup"].indexOf(v) < 0) v = "live";
    ["live", "stage", "patch", "effects", "setup"].forEach(function (n) { $("v-" + n).hidden = n !== v; });
    document.querySelectorAll(".tabs a").forEach(function (a) {
      if (a.dataset.view === v) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    });
  }
  addEventListener("hashchange", show); show();

  // ------------------------------------------------------------------ state
  function load(st) {
    S = st;
    profiles = {};
    st.profiles.forEach(function (p) { profiles[p.key] = p; });
    loadListeners.forEach(function (cb) { try { cb(); } catch (e) { console.error(e); } });
    renderStage(); renderSources(); renderPatch(); renderUni(); renderAdd(); renderEngine(); loadRecordings();
    $("master").value = Math.round(st.master * 100); $("mval").textContent = $("master").value;
    setKill(st.killed);
    setPreview(st.preview_only);
  }
  function refresh() { return api("GET", "/api/state").then(load); }

  function modeOf(f) {
    var p = profiles[f.profile]; if (!p) return null;
    for (var i = 0; i < p.modes.length; i++) if (p.modes[i].name === f.mode) return p.modes[i];
    return null;
  }
  function orderedFixtures() {
    var byId = {}; S.show.fixtures.forEach(function (f) { byId[f.id] = f; });
    return S.order.map(function (id) { return byId[id]; });
  }

  // ------------------------------------------------------------------ stage
  function renderStage() {
    var st = $("stage"); st.textContent = "";
    orderedFixtures().forEach(function (f) {
      var m = modeOf(f);
      var kind = window.BeatwashIcons ? BeatwashIcons.kindOf(profiles[f.profile]) : "generic";
      var d = el("div", {"class": "fx k-" + kind + (kind === "bar" ? " bar" : ""), "data-id": f.id, "title": "Click to flash " + f.name});
      d.appendChild(el("div", {"class": "beam"}));
      var lamp = el("div", {"class": "lamp icon"});
      lamp.innerHTML = window.BeatwashIcons ? BeatwashIcons.svg(kind) : "";
      d.appendChild(lamp);
      d.appendChild(el("label", null, f.name));
      d.appendChild(el("span", {"class": "addr"}, f.universe + "." + String(f.address).padStart(3, "0") + (m ? "" : " ?")));
      d.appendChild(el("span", {"class": "prog"}, ""));
      d.onclick = function () {
        var on = S.identify === f.id ? null : f.id;
        api("POST", "/api/identify", {id: on}).then(function (r) { S.identify = r.identify; markIdent(); });
      };
      st.appendChild(d);
    });
    markIdent();
  }
  function markIdent() {
    document.querySelectorAll(".fx").forEach(function (d) { d.classList.toggle("ident", d.dataset.id === S.identify); });
  }

  // Decode one fixture's channels into a display color. Mirrors render.py.
  function decode(f, frame) {
    var m = modeOf(f); if (!m || !frame) return null;
    var p = profiles[f.profile];
    if (p && p.hazard) return {r: 0, g: 0, b: 0, a: 0, prog: 0, strobe: 0, m: m};   // lasers and fog stay off
    var base = f.address - 1, v = {}, prog = 0, strobe = 0, wheel = null, additive = false;
    m.channels.forEach(function (c, i) {
      var raw = frame[base + i], x = raw / 255;
      if (c.role === "program") prog = raw;
      if (c.role === "strobe" && raw !== c.default) strobe = raw;   // the default is "shutter open"
      if (["red", "green", "blue", "white", "amber", "uv", "lime"].indexOf(c.role) >= 0) additive = true;
      if (c.role === "color_wheel" && c.slots) c.slots.forEach(function (sl) { if (raw >= sl[0] && raw <= sl[1]) wheel = sl[2]; });
      v[c.role] = Math.max(v[c.role] || 0, x);
    });
    var level = ("intensity" in v) ? v.intensity : 1;
    var r = (v.red || 0) + (v.white || 0) + (v.amber || 0) + (v.uv || 0) * 0.45;
    var g = (v.green || 0) + (v.white || 0) + (v.amber || 0) * 0.62;
    var b = (v.blue || 0) + (v.white || 0) + (v.uv || 0);
    var emits = additive || "intensity" in v || "cyan" in v || "color_wheel" in v;
    if (!emits) return {r: 0, g: 0, b: 0, a: 0, prog: prog, strobe: strobe, m: m};
    if (!additive) {            // white source shaped by CMY flags and/or a color wheel (movers)
      r = 1 - (v.cyan || 0); g = 1 - (v.magenta || 0); b = 1 - (v.yellow || 0);
      if (wheel) {
        var h = parseInt(wheel.slice(1), 16);
        r *= ((h >> 16) & 255) / 255; g *= ((h >> 8) & 255) / 255; b *= (h & 255) / 255;
      }
    }
    var mx = Math.max(r, g, b, 1);
    var strength = Math.min(1, Math.max(r, g, b)) * level;
    return {r: r / mx, g: g / mx, b: b / mx, a: strength, prog: prog, strobe: strobe, m: m};
  }
  function paint() {
    if (!S) return;
    var byId = {}; S.show.fixtures.forEach(function (f) { byId[f.id] = f; });
    document.querySelectorAll(".fx").forEach(function (d) {
      var f = byId[d.dataset.id]; if (!f) return;
      var c = decode(f, lastFrames[f.universe]);
      var lamp = d.querySelector(".lamp"), beam = d.querySelector(".beam");
      if (!c) { lamp.style.setProperty("--lens", "#141518"); lamp.style.setProperty("--glow", "transparent"); beam.style.background = "none"; return; }
      var rgb = Math.round(c.r * 255) + "," + Math.round(c.g * 255) + "," + Math.round(c.b * 255);
      // the lit part of the fixture drawing takes the real output color
      var lit = "rgb(" + [c.r, c.g, c.b].map(function (x) { return Math.round(20 + (x * 255 - 20) * c.a); }).join(",") + ")";
      lamp.style.setProperty("--lens", lit);
      lamp.style.setProperty("--glow", c.a > 0.05 ? "rgba(" + rgb + "," + (c.a * 0.8).toFixed(2) + ")" : "transparent");
      lamp.style.setProperty("--glow-r", Math.round(4 + 12 * c.a) + "px");
      beam.style.background = c.a > 0.05 ? "linear-gradient(rgba(" + rgb + "," + (c.a * 0.5).toFixed(2) + "),transparent)" : "none";
      var notes = [];
      if (c.prog && isProgramActive(c.m, c.prog)) notes.push("built-in program " + c.prog);
      if (c.strobe) notes.push("strobe " + c.strobe);
      d.querySelector(".prog").textContent = notes.join(", ");
    });
  }
  // A non-zero program value is only "active" outside a direct-control range.
  function isProgramActive(m, val) { return !(m && m.channels.some(function (c) { return c.role === "program"; }) && val <= 0); }

  // ------------------------------------------------------------------ sources, master, kill
  var SOURCE_LABELS = {idle: "Off", test: "Test pattern", live: "Live engine"};
  function renderSources() {
    var box = $("sources"); box.textContent = "";
    S.sources.forEach(function (name) {
      var b = el("button", {"class": "btn", "aria-pressed": String(S.source.name === (sourceName(name) || name))},
        SOURCE_LABELS[name] || name);
      b.onclick = function () { api("POST", "/api/source", {name: name}).then(load); };
      box.appendChild(b);
    });
    renderMoreNote();
  }
  function sourceName(key) { return {idle: "idle", test: "test pattern", live: "live"}[key]; }
  // "More settings" on Live stays closed unless the DJ opened it last time, and says so when
  // the lights aren't on the live engine, so a closed panel never hides why nothing moves.
  (function () {
    var more = $("livemore");
    try { more.open = localStorage.getItem("bw-live-more") === "1"; } catch (e) { /* private mode */ }
    more.addEventListener("toggle", function () {
      try { localStorage.setItem("bw-live-more", more.open ? "1" : "0"); } catch (e) { /* private mode */ }
    });
  })();
  function renderMoreNote() {
    var off = S && S.source.name !== "live" ? {idle: "Output is off", "test pattern": "Test pattern is running"}[S.source.name] : "";
    $("livemorenote").textContent = off ? " · " + off : "";
  }
  $("master").oninput = function () {
    $("mval").textContent = this.value;
    api("POST", "/api/master", {value: this.value / 100});
  };
  function setKill(on) {
    var k = $("kill");
    k.classList.toggle("on", on);
    $("killbar").classList.toggle("on", on);
    k.setAttribute("aria-pressed", on ? "true" : "false");
    k.querySelector("b").textContent = on ? "Killed" : "Kill";
    k.querySelector("small").textContent = on ? "Press to restore" : "All output";
    $("killnote").innerHTML = on ? "Output killed" : S && S.preview_only ? "Preview only, lights get nothing <kbd>Esc</kbd> kills" : "Output live <kbd>Esc</kbd> kills";
  }
  function setPreview(on) {
    $("previewonly").checked = !!on;
    $("killbar").classList.toggle("preview", !!on);
    setKill($("kill").classList.contains("on"));
  }
  $("previewonly").onchange = function () {
    var on = this.checked;
    if (S) S.preview_only = on;
    setPreview(on);
    api("POST", "/api/preview", {on: on});
  };
  $("kill").onclick = function () {
    var on = !$("kill").classList.contains("on");
    setKill(on);
    api("POST", "/api/kill", {on: on});
  };
  addEventListener("keydown", function (e) {
    if (e.key === "Escape") { setKill(true); api("POST", "/api/kill", {on: true}); }
  });

  // ------------------------------------------------------------------ status line
  function renderStatus(msg) {
    var st = $("status"); st.textContent = "";
    var hasCable = msg.outputs.some(function (o) { return o.kind !== "simulated"; });
    msg.outputs.forEach(function (o) {
      if (hasCable && o.kind === "simulated") return;   // the preview always runs; only show it when it's all there is
      var s = el("span");
      var cls = o.kind === "simulated" ? "ok" : (o.connected ? "ok" : "bad");
      s.appendChild(el("i", {"class": "led " + cls}));
      var label = o.kind === "simulated" ? "Simulator" : o.kind === "usb-dmx" ? "USB-DMX" : "Art-Net";
      s.appendChild(document.createTextNode(label + " "));
      var detail = o.kind === "usb-dmx" ? (o.connected ? (o.port + ", " + o.fps + " fps") : (o.last_error || "not connected")) : (o.fps + " fps");
      s.appendChild(el("b", null, detail));
      st.appendChild(s);
    });
    var safety = msg.source.safety;
    if (safety && safety.resting) {
      var r = el("span"); r.appendChild(el("i", {"class": "led warn"}));
      r.appendChild(el("b", {"class": "chip"}, "Strobes resting"));
      r.title = "Strobes ran " + safety.used_s + " s in the last " + Math.round(safety.window_s / 60) + " min. They come back by themselves.";
      st.appendChild(r);
    }
    var strobeBtnEl = $("strobe");
    if (strobeBtnEl) {
      var resting = !!(safety && safety.resting);
      strobeBtnEl.disabled = resting;
      strobeBtnEl.innerHTML = resting ? "Strobe<small> resting</small>" : "Strobe<small> hold</small>";
    }
    renderAlert(msg);
    $("sourcenote").textContent = msg.source.step ? "Now: " + msg.source.step : "";
    var xs = msg.source.music_sources && msg.source.music_sources.xdj;
    if (xs) {
      var x = el("span");
      x.appendChild(el("i", {"class": "led " + (xs.connected ? "ok" : "warn")}));
      x.appendChild(document.createTextNode("XDJ-XZ "));
      x.appendChild(el("b", null, xs.connected ? (xs.simulated ? "simulated" : "linked") : "not found"));
      x.title = xs.status || "";
      st.insertBefore(x, st.firstChild);
    }
  }

  // ------------------------------------------------------------------ alert banner
  var errSeen = {count: null, at: 0};
  function setAlert(level, title, detail) {
    var a = $("alert");
    if (!level) { a.hidden = true; return; }
    a.hidden = false; a.className = "alert" + (level === "warn" || level === "calm" ? " " + level : "");
    $("alert-t").textContent = title; $("alert-d").textContent = detail || "";
  }
  function renderAlert(msg) {
    var now = Date.now(), h = msg.health || {errors: 0};
    if (errSeen.count !== null && h.errors > errSeen.count) errSeen.at = now;
    errSeen.count = h.errors;
    var cable = msg.outputs.filter(function (o) { return o.kind === "usb-dmx"; })[0];
    if (msg.preview_only && !msg.killed) {
      setAlert("calm", "Preview only: the lights get nothing.",
        "The show runs from the music on this screen and the stage view. Untick Preview only in Inputs and mode to send it to the lights.");
    } else if (cable && !cable.connected) {
      setAlert("bad", "The lights aren't getting anything: no USB-DMX cable.",
        "Plug the cable into the laptop. Beatwash finds it again within a few seconds.");
    } else if (now - errSeen.at < 10000) {
      setAlert("warn", "Something went wrong, so the lights are holding a warm wash.",
        "Beatwash keeps trying and goes back to the show when it can. " + (h.last_error || ""));
    } else if (msg.killed) {
      setAlert("warn", "Every light is off (Kill).", "Press the Kill key again to bring the show back.");
    } else setAlert(null);
    document.title = msg.killed ? "Killed · Beatwash" : "Beatwash";
  }

  // ------------------------------------------------------------------ websocket
  // Tablets drop sockets quietly (screen lock, Wi-Fi roaming), so watch for silence too.
  var sock = null, lastMsg = 0, lostOnce = false, retryMs = 500;
  function connect() {
    if (sock && (sock.readyState === 0 || sock.readyState === 1)) return;
    var ws = sock = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
    lastMsg = Date.now();
    ws.onopen = function () {
      retryMs = 500;
      if (lostOnce) { lostOnce = false; refresh(); loadRemote(); loadMidi(); }   // pick up anything changed meanwhile
    };
    ws.onmessage = function (ev) {
      lastMsg = Date.now();
      var msg = JSON.parse(ev.data);
      if (msg.t !== "frame") return;
      Object.keys(msg.frames).forEach(function (u) {
        var bin = atob(msg.frames[u]), arr = new Uint8Array(bin.length);
        for (var i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
        lastFrames[u] = arr;
      });
      renderStatus(msg);
      renderAgent(msg.agent);
      renderLive(msg.source);
      if (msg.source.music_sources && msg.source.music_sources.rekordbox) renderRekordbox(msg.source.music_sources.rekordbox);
      if (msg.midi) renderMidiLive(msg.midi);
      if (S && msg.killed !== S.killed) { S.killed = msg.killed; setKill(msg.killed); }
      if (S && msg.preview_only !== S.preview_only) { S.preview_only = msg.preview_only; setPreview(msg.preview_only); }
      paint();
    };
    ws.onclose = function (ev) {
      if (sock !== ws) return;
      if (ev.code === 4401) { location.replace("/pair"); return; }     // this device isn't paired (any more)
      sock = null; lostOnce = true;
      $("status").textContent = "Lost connection to Beatwash. Reconnecting…";
      setAlert("bad", "This page lost Beatwash.", "Check this device is on the same Wi-Fi as the laptop, and that Beatwash is running there. The page reconnects by itself.");
      setTimeout(connect, retryMs);
      retryMs = Math.min(4000, retryMs * 2);
    };
  }
  setInterval(function () {
    if (sock && sock.readyState === 1 && Date.now() - lastMsg > 4000) sock.close();   // silent socket
  }, 1000);
  var wakeLock = null;
  function keepScreenOn() {
    if (!navigator.wakeLock || document.visibilityState !== "visible" || wakeLock) return;
    navigator.wakeLock.request("screen").then(function (l) { wakeLock = l; l.addEventListener("release", function () { wakeLock = null; }); }).catch(function () {});
  }
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") { connect(); keepScreenOn(); }
  });
  document.addEventListener("pointerdown", keepScreenOn, {passive: true});

  // ------------------------------------------------------------------ MIDI controllers
  var M = null, wasLearning = null, midiLoading = false;
  function loadMidi() {
    if (midiLoading) return;
    midiLoading = true;
    return api("GET", "/api/midi").then(renderMidi).catch(function () {}).then(function () { midiLoading = false; });
  }
  function renderMidi(r) {
    if (!r || r.actions === undefined) { $("midipanel").hidden = true; return; }
    M = r; $("midipanel").hidden = false;
    var sel = $("midiaction");
    if (!sel.options.length) r.actions.forEach(function (a) { sel.appendChild(el("option", {value: a.id}, a.label)); });
    $("midiports").textContent = !r.available ? r.error : (r.ports.length ? "Connected: " + r.ports.join(", ") : "No controller plugged in. Plug one in any time.");
    var ul = $("midimaps"); ul.textContent = "";
    r.mapping.forEach(function (m) {
      var li = el("li"); li.appendChild(el("b", null, m.label)); li.appendChild(el("small", null, m.name));
      var x = el("button", {"class": "btn small"}, "Remove");
      x.onclick = function () { api("POST", "/api/midi/unmap", {key: m.key}).then(renderMidi); };
      li.appendChild(x); ul.appendChild(li);
    });
    $("midiclear").hidden = !r.mapping.length;
    renderMidiLive({learning: r.learning, last: r.last, ports: r.ports.length});
  }
  function renderMidiLive(m) {
    if (!m || !M) return;
    var b = $("midilearn"), learning = !!m.learning;
    b.setAttribute("aria-pressed", String(learning));
    b.textContent = learning ? "Cancel" : "Learn";
    b.disabled = !M.available;
    var label = function (id) { var a = M.actions.filter(function (x) { return x.id === id; })[0]; return a ? a.label : id; };
    $("midinote").textContent = learning ? "Touch a pad or move a fader for " + label(m.learning) + "…" :
      (M.available ? "Pick an action, press Learn, then touch a pad or move a fader." : "");
    $("midilast").textContent = m.last ? "Last: " + m.last.name + " at " + Math.round(m.last.value * 127) + (m.last.action ? " → " + label(m.last.action) : " (not mapped)") : "";
    if (wasLearning && !learning) loadMidi();          // a learn just finished
    if (M.ports.length !== m.ports && !learning) loadMidi();   // plugged or pulled
    wasLearning = m.learning;
  }
  $("midilearn").onclick = function () {
    var on = $("midilearn").getAttribute("aria-pressed") !== "true";
    api("POST", "/api/midi/learn", {action: on ? $("midiaction").value : null}).then(renderMidi);
  };
  $("midiclear").onclick = function () { api("POST", "/api/midi/clear").then(renderMidi); };

  // ------------------------------------------------------------------ tablets and phones
  // Devices pair once (QR code or PIN), then stay paired until revoked here.
  var remoteTimer = 0;
  function loadRemote() {
    return api("GET", "/api/remote").then(renderRemote).catch(function () {});
  }
  function ago(t) {
    var s = Math.max(0, Date.now() / 1000 - t);
    return s < 90 ? "seen just now" : s < 5400 ? "seen " + Math.round(s / 60) + " min ago" : "seen " + Math.round(s / 3600) + " h ago";
  }
  function renderRemote(r) {
    if (!r || r.locked === undefined) return;
    var box = $("remotepanel");
    box.hidden = r.devices === undefined;                // only the laptop pairs and revokes
    if (box.hidden) return;
    var p = r.pairing, note, ul = $("remoteurls"), devs = $("remotedevices");
    ul.textContent = ""; devs.textContent = "";
    $("remotelock").checked = r.locked;
    $("pairbtn").textContent = p ? "Stop pairing" : "Pair a device";
    $("pairbtn").disabled = !r.network || !r.urls.length;
    if (!r.network) note = "Beatwash was started for this laptop only (--host 127.0.0.1). Start it normally to use a tablet.";
    else if (!r.urls.length) note = "This laptop isn't on a network yet. Connect it to the travel router, then reopen this page.";
    else if (p) note = "Scan the code with the iPad's camera, or open " + p.url + " on it and type the PIN. The code works once, for " + Math.ceil(p.seconds / 60) + " min.";
    else if (!r.devices.length) note = "Only this laptop can run the show. Press Pair a device, then scan the code with the iPad's camera.";
    else note = r.locked ? "Locked. Paired devices can watch and hit Kill, nothing else."
      : "Paired devices can run the show at these addresses. On the iPad, Share > Add to Home Screen makes it a full-screen app.";
    $("remotenote").textContent = note;
    $("pairpin").hidden = !p;
    $("pairpin").textContent = p ? "PIN " + p.pin.slice(0, 3) + " " + p.pin.slice(3) : "";
    if (r.network && r.devices.length && !p) {
      (r.local_name ? [{url: r.local_name, iface: "name on the network"}] : []).concat(r.urls).forEach(function (u) {
        var li = el("li"); li.appendChild(el("b", null, u.url)); li.appendChild(el("small", null, " " + u.iface)); ul.appendChild(li);
      });
    }
    r.devices.forEach(function (d) {
      var li = el("li");
      var txt = el("span"); txt.appendChild(el("b", null, d.name));
      txt.appendChild(el("small", null, " paired " + d.paired + (d.seen ? ", " + ago(d.seen) : "")));
      var rv = el("button", {"class": "btn small"}, "Revoke");
      rv.onclick = function () {
        if (!confirm("Revoke " + d.name + "? It stops working at once and has to pair again.")) return;
        api("POST", "/api/remote/revoke", {id: d.id}).then(renderRemote);
      };
      li.appendChild(txt); li.appendChild(rv); devs.appendChild(li);
    });
    devs.hidden = !r.devices.length;
    $("remoteqr").innerHTML = p && p.qr ? p.qr : "";
    $("remoteqr").hidden = !(p && p.qr);
    box.dataset.on = String(r.devices.length > 0);
    clearTimeout(remoteTimer);
    if (p) remoteTimer = setTimeout(loadRemote, 2000);       // notice when the device has paired
  }
  $("pairbtn").onclick = function () {
    var on = $("pairbtn").textContent === "Pair a device";
    api("POST", "/api/remote/pairing", {on: on}).then(renderRemote);
  };
  $("remotelock").onchange = function () {
    api("POST", "/api/remote", {locked: $("remotelock").checked}).then(renderRemote);
  };

  // ------------------------------------------------------------------ patch table
  function savePatch(fixtures) {
    var body = {name: S.show.name, fixtures: fixtures};
    return api("PUT", "/api/patch", body).then(function (r) {
      if (r._status === 422) {
        $("patchmsg").textContent = "Not saved: " + r.issues.map(function (i) { return i.message; }).join("; ");
        $("patchmsg").className = "pb note err";
        refresh();
        return;
      }
      $("patchmsg").textContent = "Saved.";
      $("patchmsg").className = "pb note";
      load(r);
    });
  }
  function clone() { return JSON.parse(JSON.stringify(S.show.fixtures)); }

  function renderPatch() {
    var tb = $("patchrows"); tb.textContent = "";
    var bad = {}; S.issues.forEach(function (i) { bad[i.fixture_id] = i.message; });
    var ord = orderedFixtures();
    ord.forEach(function (f) {
      var m = modeOf(f), p = profiles[f.profile];
      var tr = el("tr", bad[f.id] ? {"class": "bad", "title": bad[f.id]} : null);
      var name = el("input", {type: "text", value: f.name, "aria-label": "Name"});
      name.onchange = function () { edit(f.id, {name: name.value.trim() || f.name}); };
      var nameBox = el("span", {"class": "namecell"});
      if (window.BeatwashIcons) nameBox.appendChild(BeatwashIcons.node(BeatwashIcons.kindOf(p)));
      nameBox.appendChild(name);
      tr.appendChild(wrap(nameBox));
      tr.appendChild(el("td", null, p ? p.name : f.profile + " (missing)"));

      var modeSel = el("select", {"aria-label": f.name + " mode"});
      (p ? p.modes : []).forEach(function (md) {
        var o = el("option", {value: md.name}, md.name + " (" + md.channels.length + ")");
        if (md.name === f.mode) o.selected = true;
        modeSel.appendChild(o);
      });
      modeSel.onchange = function () { edit(f.id, {mode: modeSel.value}); };
      tr.appendChild(wrap(modeSel));

      var uni = el("input", {type: "number", min: "1", max: "64", value: f.universe, "aria-label": f.name + " universe"});
      uni.onchange = function () { edit(f.id, {universe: parseInt(uni.value, 10) || 1}); };
      tr.appendChild(wrap(uni));
      var addr = el("input", {type: "number", min: "1", max: "512", value: f.address, "aria-label": f.name + " address"});
      addr.onchange = function () { edit(f.id, {address: parseInt(addr.value, 10) || 1}); };
      tr.appendChild(wrap(addr));
      var n = m ? m.channels.length : 0;
      tr.appendChild(el("td", null, n ? f.address + "–" + (f.address + n - 1) + "  (menu: A" + String(f.address).padStart(3, "0") + ")" : "–"));
      var groups = el("input", {type: "text", value: f.groups.join(", "), "aria-label": f.name + " groups"});
      groups.onchange = function () {
        edit(f.id, {groups: groups.value.split(",").map(function (s) { return s.trim(); }).filter(Boolean)});
      };
      tr.appendChild(wrap(groups));
      var curve = el("select", {"aria-label": f.name + " brightness curve", "title": "Soft, Medium and Deep keep low levels dimmer, for fixtures that look too bright when turned down"});
      [["linear", "Linear"], ["soft", "Soft"], ["medium", "Medium"], ["deep", "Deep"]].forEach(function (c) {
        var o = el("option", {value: c[0]}, c[1]);
        if ((f.curve || "linear") === c[0]) o.selected = true;
        curve.appendChild(o);
      });
      curve.onchange = function () { edit(f.id, {curve: curve.value}); };
      tr.appendChild(wrap(curve));
      var tdA = el("td");
      var flash = el("button", {"class": "btn small"}, "Flash");
      flash.onclick = function () { api("POST", "/api/identify", {id: S.identify === f.id ? null : f.id}).then(function (r) { S.identify = r.identify; markIdent(); }); };
      var rm = el("button", {"class": "btn small"}, "Remove");
      rm.onclick = function () {
        if (rm.dataset.confirm) { api("DELETE", "/api/fixtures/" + encodeURIComponent(f.id)).then(load); }
        else { rm.dataset.confirm = "1"; rm.textContent = "Confirm remove"; setTimeout(function () { rm.dataset.confirm = ""; rm.textContent = "Remove"; }, 3000); }
      };
      var sw = el("button", {"class": "btn small", "title": "Put another model or mode in its place"}, "Swap");
      sw.onclick = function () { startSwap(f); };
      tdA.appendChild(flash); tdA.appendChild(document.createTextNode(" ")); tdA.appendChild(sw);
      tdA.appendChild(document.createTextNode(" ")); tdA.appendChild(rm);
      tr.appendChild(tdA);
      tb.appendChild(tr);
    });
    if (!ord.length) {
      var tr = el("tr"); var td = el("td", {colspan: "9", "class": "note"}, "No fixtures yet. Add some below.");
      tr.appendChild(td); tb.appendChild(tr);
    }
  }
  function wrap(x) { var td = el("td"); td.appendChild(x); return td; }
  function edit(id, changes) {
    var fs = clone();
    fs.forEach(function (f) { if (f.id === id) Object.assign(f, changes); });
    savePatch(fs);
  }
  // ------------------------------------------------------------------ universe map
  var GROUP_COLORS = ["#8f8a80", "#5f6f7d", "#7d6a5f", "#5f7d68", "#7a5f7d", "#7d7a5f"];
  function renderUni() {
    var unis = {}; S.show.fixtures.forEach(function (f) { unis[f.universe] = true; });
    var list = Object.keys(unis).map(Number).sort(function (a, b) { return a - b; });
    if (!list.length) list = [1];
    if (list.indexOf(curUni) < 0) curUni = list[0];
    var tabs = $("unitabs"); tabs.textContent = "";
    if (list.length > 1) list.forEach(function (u) {
      var b = el("button", {"class": "btn small", "aria-pressed": String(u === curUni)}, "Universe " + u);
      b.onclick = function () { curUni = u; renderUni(); };
      tabs.appendChild(b);
    });
    var owner = new Array(513), color = {}, ci = 0, used = 0;
    S.show.fixtures.forEach(function (f) {
      if (f.universe !== curUni) return;
      var m = modeOf(f); if (!m) return;
      var key = f.groups[0] || f.profile;
      if (!(key in color)) color[key] = GROUP_COLORS[ci++ % GROUP_COLORS.length];
      for (var c = f.address; c < f.address + m.channels.length && c <= 512; c++) {
        owner[c] = owner[c] ? "clash" : {f: f, key: key}; used++;
      }
    });
    var uni = $("uni"); uni.textContent = "";
    for (var c = 1; c <= 512; c++) {
      var i = el("i"); var o = owner[c];
      if (o === "clash") { i.style.background = "var(--bw-red)"; i.title = "Channel " + c + ": overlap"; }
      else if (o) { i.style.background = color[o.key]; i.title = "Channel " + c + ": " + o.f.name; }
      else i.title = "Channel " + c + ": free";
      uni.appendChild(i);
    }
    if (owner.indexOf("clash") >= 0) $("unimore").open = true;
    $("unititle").textContent = "Universe " + curUni;
    $("unisub").textContent = used + " of 512 channels used";
    var lg = $("legend"); lg.textContent = "";
    Object.keys(color).forEach(function (k) { var s = el("span", null, k); s.style.setProperty("--c", color[k]); lg.appendChild(s); });
    var fr = el("span", null, "Free"); fr.style.setProperty("--c", "var(--bw-bg-medium)"); lg.appendChild(fr);
    var ov = el("span", null, "Overlap"); ov.style.setProperty("--c", "var(--bw-red)"); lg.appendChild(ov);
  }

  // ------------------------------------------------------------------ fixture library
  // Search runs on the server over the bundled library (Open Fixture Library + QLC+).
  // Fixture types already in Beatwash (built in, imported, custom) are matched here too.
  var LIB = {q: null, cat: "", results: [], total: 0, sel: null, detail: null, mode: null, seq: 0, timer: null, swap: null};
  // Swap: the next model picked in the library replaces this fixture, keeping its address,
  // name, place on the stage, groups and cues.
  function startSwap(f) {
    LIB.swap = f.id;
    $("swapwhat").textContent = "Swapping " + f.name + ": pick its new model and mode below. It keeps its address, name, place on the stage, groups and cues.";
    $("swapbar").hidden = false;
    renderLibDetail();
    $("libq").focus();
    $("swapbar").scrollIntoView({block: "nearest"});
  }
  function endSwap() { LIB.swap = null; $("swapbar").hidden = true; renderLibDetail(); }
  $("swapcancel").onclick = endSwap;
  var CAT_LABEL = {"Color Changer": "PARs and washes", "Pixel Bar": "Bars", "Moving Head": "Moving heads",
    "Smoke": "Fog", "Hazer": "Haze", "Laser": "Lasers"};

  function localMatches(q) {
    var toks = q.toLowerCase().split(/\s+/).filter(Boolean);
    return S.profiles.filter(function (p) {
      if (p.source && p.source.library) return false;          // came from the library: shown there
      if (LIB.cat && p.categories.indexOf(LIB.cat) < 0) return false;
      var hay = ((p.manufacturer || "") + " " + p.name + " " + p.categories.join(" ") + " " +
        p.modes.map(function (m) { return m.channels.length + "ch " + m.name; }).join(" ")).toLowerCase();
      var flat = hay.replace(/[^a-z0-9]/g, "");
      return toks.every(function (t) { return hay.indexOf(t) >= 0 || flat.indexOf(t.replace(/[^a-z0-9]/g, "")) >= 0; });
    }).map(function (p) {
      return {id: "local:" + p.key, key: p.key, manufacturer: p.manufacturer, name: p.name, categories: p.categories,
        hazard: p.hazard || "", source: "local", features: [],
        modes: p.modes.map(function (m) { return {name: m.name, channels: m.channels.length}; })};
    });
  }

  function renderAdd() {          // called on every state load
    if (LIB.q === null) { LIB.q = ""; searchLib(); loadLibInfo(); }
    else renderLibResults();
    if (LIB.sel && LIB.sel.source === "local" && profiles[LIB.sel.key]) renderLibDetail();
  }
  function loadLibInfo() {
    api("GET", "/api/catalog/info").then(function (info) {
      if (!info.total) { $("libsub").textContent = "Fixture library not installed. Fixture types below still work."; return; }
      $("libsub").textContent = info.total.toLocaleString() + " fixtures from Open Fixture Library and QLC+";
      var sel = $("libcat");
      info.categories.forEach(function (c) {
        sel.appendChild(el("option", {value: c[0]}, (CAT_LABEL[c[0]] || c[0]) + " (" + c[1] + ")"));
      });
    });
  }
  function searchLib() {
    var my = ++LIB.seq;
    var qs = "?limit=60&q=" + encodeURIComponent(LIB.q) + "&category=" + encodeURIComponent(LIB.cat);
    api("GET", "/api/catalog" + qs).then(function (r) {
      if (my !== LIB.seq) return;              // a newer search is on its way
      LIB.results = r.results || []; LIB.total = r.total || 0;
      renderLibResults();
    });
  }
  $("libq").oninput = function () {
    LIB.q = $("libq").value.trim();
    clearTimeout(LIB.timer); LIB.timer = setTimeout(searchLib, 140);
  };
  $("libcat").onchange = function () { LIB.cat = $("libcat").value; searchLib(); };

  function modeCounts(e) {
    var seen = [];
    e.modes.forEach(function (m) { if (seen.indexOf(m.channels) < 0) seen.push(m.channels); });
    return seen.sort(function (a, b) { return a - b; }).join(" · ") + " ch";
  }
  function libRow(e) {
    var b = el("button", {"class": "lr", role: "option", "aria-selected": String(!!(LIB.sel && LIB.sel.id === e.id))});
    var t = el("span", {"class": "lrt"});
    t.appendChild(el("small", null, e.manufacturer || "Custom"));
    t.appendChild(el("b", null, e.name));
    b.appendChild(t);
    var m = el("span", {"class": "lrm"});
    if (e.source === "local") m.appendChild(el("span", {"class": "tag mine"}, "In your show list"));
    else if (e.installed) m.appendChild(el("span", {"class": "tag"}, "Used before"));
    if (e.hazard === "laser") m.appendChild(el("span", {"class": "tag warn"}, "Laser"));
    if (e.hazard === "fog") m.appendChild(el("span", {"class": "tag warn"}, "Fog"));
    if (e.hazard === "haze") m.appendChild(el("span", {"class": "tag"}, "Haze"));
    m.appendChild(el("span", {"class": "chn"}, modeCounts(e)));
    b.appendChild(m);
    b.onclick = function () { pickLib(e); };
    return b;
  }
  function renderLibResults() {
    var box = $("libres"); box.textContent = "";
    var mine = localMatches(LIB.q);
    if (mine.length) {
      box.appendChild(el("p", {"class": "lh"}, "Your fixture types"));
      mine.forEach(function (e) { box.appendChild(libRow(e)); });
    }
    if (LIB.results.length) {
      box.appendChild(el("p", {"class": "lh"}, LIB.q || LIB.cat ?
        LIB.total.toLocaleString() + " in the library" + (LIB.total > LIB.results.length ? ", showing the best " + LIB.results.length : "") :
        "Library (type to search all " + LIB.total.toLocaleString() + ")"));
      LIB.results.forEach(function (e) { box.appendChild(libRow(e)); });
    }
    if (!mine.length && !LIB.results.length) {
      box.appendChild(el("p", {"class": "note lh"}, "Nothing matches. Try just the maker, or the LED count like 7x18. " +
        "Still missing? Build it under New fixture type."));
    }
  }

  function pickLib(e) {
    LIB.sel = e; LIB.detail = null; LIB.mode = null;
    renderLibResults();
    if (e.source === "local") { renderLibDetail(); return; }
    $("libdet").textContent = ""; $("libdet").appendChild(el("p", {"class": "note"}, "Loading…"));
    api("GET", "/api/catalog/fixture?id=" + encodeURIComponent(e.id)).then(function (d) {
      if (LIB.sel !== e) return;
      LIB.detail = d; renderLibDetail();
    });
  }
  var ROLE_NAME = {intensity: "Dimmer", intensity_fine: "Dimmer fine", red: "Red", green: "Green", blue: "Blue",
    white: "White", amber: "Amber", uv: "UV", cyan: "Cyan", magenta: "Magenta", yellow: "Yellow", lime: "Lime",
    strobe: "Strobe / shutter", program: "Built-in programs (held off)", program_speed: "Program speed",
    pan: "Pan", pan_fine: "Pan fine", tilt: "Tilt", tilt_fine: "Tilt fine", fog: "Fog output (armed on Live)", haze: "Haze output (switched on Live)",
    color_wheel: "Color wheel", gobo: "Gobo wheel", gobo_rotation: "Gobo rotation", prism: "Prism", focus: "Focus"};
  function renderLibDetail() {
    var e = LIB.sel, box = $("libdet"); box.textContent = "";
    if (!e) return;
    var prof = e.source === "local" ? profiles[e.key] : (LIB.detail && LIB.detail.profile);
    if (!prof) return;
    if (!LIB.mode || !prof.modes.some(function (m) { return m.name === LIB.mode; })) {
      // default to the fullest mode: it gives the engine the most to work with
      LIB.mode = prof.modes.slice().sort(function (a, b) { return b.channels.length - a.channels.length; })[0].name;
    }
    var head = el("div", {"class": "dh"});
    head.appendChild(el("small", null, (e.manufacturer || "Custom") + " · " + e.categories.map(function (c) { return CAT_LABEL[c] || c; }).join(", ")));
    head.appendChild(el("h3", null, e.name));
    box.appendChild(head);
    if (e.hazard === "laser") box.appendChild(el("p", {"class": "warnbox"},
      "Beatwash never aims a laser. Once you arm lasers on the Live page (confirming they're above head height), it switches this one into its own sound-active show during drops and off otherwise. Every other channel stays at 0. A laser without off and sound modes in its profile always stays off."));
    if (e.hazard === "haze") box.appendChild(el("p", {"class": "warnbox"},
      "A hazer runs a thin, steady haze at a low level. Switch it on and set its level on the Live page. It never bursts, and it starts off every launch."));
    if (e.hazard === "fog") box.appendChild(el("p", {"class": "warnbox"},
      "Fog only runs after you arm it on the Live page. Then it puffs for a few seconds at the start of drops on harder tracks, at most once every 90 seconds and 2 minutes in any hour. Arming never survives a restart."));

    var seg = el("div", {"class": "modes", role: "radiogroup", "aria-label": "DMX mode"});
    prof.modes.forEach(function (m) {
      var b = el("button", {"class": "md", role: "radio", "aria-checked": String(m.name === LIB.mode)});
      b.appendChild(el("b", null, m.channels.length + " ch"));
      b.appendChild(el("small", null, m.name));
      b.onclick = function () { LIB.mode = m.name; renderLibDetail(); };
      seg.appendChild(b);
    });
    box.appendChild(el("p", {"class": "lh"}, "Mode (set the same one on the fixture's menu)"));
    box.appendChild(seg);

    var mode = prof.modes.filter(function (m) { return m.name === LIB.mode; })[0];
    var ol = el("ol", {"class": "chs"});
    mode.channels.forEach(function (c) {
      var li = el("li");
      li.appendChild(el("span", null, c.key));
      li.appendChild(el("small", null, e.hazard === "laser" ? "Held at 0" : ROLE_NAME[c.role] || "Held at " + c.default));
      ol.appendChild(li);
    });
    box.appendChild(ol);

    var swapping = LIB.swap && S.show.fixtures.filter(function (f) { return f.id === LIB.swap; })[0];
    if (LIB.swap && !swapping) { LIB.swap = null; $("swapbar").hidden = true; }
    if (swapping) {
      var srow = el("div", {"class": "row addrow"});
      var sgo = el("button", {"class": "btn primary"}, "Swap " + swapping.name + " to this");
      srow.appendChild(sgo);
      box.appendChild(srow);
      var smsg = el("p", {"class": "note"});
      box.appendChild(smsg);
      sgo.onclick = function () {
        var body = {mode: LIB.mode};
        if (e.source === "local") body.profile = e.key; else body.catalog = e.id;
        sgo.disabled = true;
        api("POST", "/api/fixtures/" + encodeURIComponent(swapping.id) + "/swap", body).then(function (r) {
          sgo.disabled = false;
          if (r.ok) {
            var name = swapping.name;
            load(r); endSwap();
            $("patchmsg").textContent = name + " is now " + e.name + ", " + LIB.mode + ".";
            $("patchmsg").className = "pb note";
          } else {
            smsg.className = "warnbox";
            smsg.textContent = r.detail || (r.issues || []).map(function (i) { return i.message; }).join("; ");
          }
        });
      };
    }
    var form = el("div", {"class": "row addrow"});
    if (swapping) form.hidden = true;
    function field(label, input) { var l = el("label", {"class": "f"}, label); l.appendChild(input); form.appendChild(l); return input; }
    var cnt = field("How many", el("input", {type: "number", min: "1", max: "32", value: "1"}));
    var uni = field("Universe", el("input", {type: "number", min: "1", max: "64", value: String(curUni || 1)}));
    var addr = field("Start address", el("input", {type: "number", min: "1", max: "512", placeholder: "auto"}));
    var grp = field("Group", el("input", {type: "text", placeholder: "e.g. PARs", value: defaultGroup(e)}));
    var go = el("button", {"class": "btn primary"}, "Add to show");
    form.appendChild(go);
    box.appendChild(form);
    var msg = el("p", {"class": "note"});
    box.appendChild(msg);
    go.onclick = function () {
      var body = {mode: LIB.mode, count: parseInt(cnt.value, 10) || 1, universe: parseInt(uni.value, 10) || 1,
        groups: grp.value.trim() ? [grp.value.trim()] : []};
      if (addr.value) body.address = parseInt(addr.value, 10);
      if (e.source === "local") body.profile = e.key; else body.catalog = e.id;
      go.disabled = true;
      api("POST", "/api/fixtures", body).then(function (r) {
        go.disabled = false;
        if (r.ok) {
          var first = r.show.fixtures.filter(function (f) { return f.id === r.added[0]; })[0];
          load(r);
          msg.className = "note";
          msg.textContent = "Added " + r.added.length + (first ? ", starting at address " + first.address + " in universe " + first.universe : "") + ".";
        } else {
          msg.className = "note err";
          msg.textContent = r.detail || (r.issues || []).map(function (i) { return i.message; }).join("; ");
        }
      });
    };

    var bits = [];
    var ph = (LIB.detail && LIB.detail.physical) || {};
    if (ph.power) bits.push(ph.power + " W");
    if (ph.weight) bits.push(ph.weight + " kg");
    if (ph.lens && ph.lens.degreesMinMax && ph.lens.degreesMinMax[1]) bits.push(ph.lens.degreesMinMax.join("–") + "° beam");
    var foot = el("p", {"class": "note"});
    var src = e.source === "ofl" ? "Open Fixture Library" : e.source === "qlc" ? "QLC+ fixture library" :
      e.source === "beatwash" ? "Beatwash (from the maker's manual)" : "";
    foot.textContent = bits.concat(src ? ["Profile from " + src] : []).join(" · ");
    var links = LIB.detail && LIB.detail.links;
    if (links && links.manual) {
      foot.appendChild(document.createTextNode(" · "));
      foot.appendChild(el("a", {href: links.manual, target: "_blank", rel: "noopener"}, "Manual"));
    }
    box.appendChild(foot);
  }
  function defaultGroup(e) {
    var c = e.categories || [];
    if (e.hazard === "laser") return "Lasers";
    if (e.hazard === "fog") return "Fog";
    if (e.hazard === "haze") return "Haze";
    if (c.indexOf("Moving Head") >= 0) return "Movers";
    if (c.indexOf("Pixel Bar") >= 0) return "Bars";
    if (c.indexOf("Strobe") >= 0 || c.indexOf("Blinder") >= 0) return "Strobes";
    if (/par/i.test(e.name)) return "PARs";
    if (c.indexOf("Color Changer") >= 0) return "Washes";
    return "";
  }

  // ------------------------------------------------------------------ custom fixture type
  var ROLE_OPTIONS = [
    ["Dimmer", "Intensity", null], ["Red", "ColorIntensity", "Red"], ["Green", "ColorIntensity", "Green"],
    ["Blue", "ColorIntensity", "Blue"], ["White", "ColorIntensity", "White"], ["Amber", "ColorIntensity", "Amber"],
    ["UV", "ColorIntensity", "UV"], ["Strobe", "ShutterStrobe", null], ["Built-in program", "Effect", null],
    ["Program speed", "EffectSpeed", null], ["Pan", "Pan", null], ["Tilt", "Tilt", null],
    ["Fog output", "Fog", null], ["Other (held at 0)", "Generic", null]
  ];
  var channels = ["Dimmer", "Red", "Green", "Blue"];
  function renderCh() {
    var box = $("chlist"); box.textContent = "";
    channels.forEach(function (role, i) {
      var row = el("div", {"class": "ch"});
      row.appendChild(el("span", null, String(i + 1)));
      var s = el("select", {"aria-label": "Channel " + (i + 1)});
      ROLE_OPTIONS.forEach(function (o) { var op = el("option", {value: o[0]}, o[0]); if (o[0] === role) op.selected = true; s.appendChild(op); });
      s.onchange = function () { channels[i] = s.value; };
      row.appendChild(s);
      var x = el("button", {"class": "btn small", "aria-label": "Remove channel " + (i + 1)}, "Remove");
      x.onclick = function () { channels.splice(i, 1); renderCh(); };
      row.appendChild(x);
      box.appendChild(row);
    });
  }
  renderCh();
  $("chadd").onclick = function () { channels.push("Other (held at 0)"); renderCh(); };
  $("csave").onclick = function () {
    var name = $("cname").value.trim();
    if (!name) { $("cmsg").textContent = "Give it a name first."; return; }
    if (!channels.length) { $("cmsg").textContent = "Add at least one channel."; return; }
    var avail = {}, list = [], seen = {};
    channels.forEach(function (role) {
      var o = ROLE_OPTIONS.filter(function (r) { return r[0] === role; })[0];
      var key = role; seen[role] = (seen[role] || 0) + 1; if (seen[role] > 1) key = role + " " + seen[role];
      var cap = {type: o[1]}; if (o[2]) cap.color = o[2];
      if (o[1] === "ShutterStrobe") avail[key] = {capabilities: [{dmxRange: [0, 0], type: "ShutterStrobe", shutterEffect: "Open"},
        {dmxRange: [1, 255], type: "ShutterStrobe", shutterEffect: "Strobe", comment: "slow to fast"}]};
      else avail[key] = {capability: cap};
      list.push(key);
    });
    var data = {name: name, manufacturer: $("cmaker").value.trim(), categories: ["Other"], availableChannels: avail,
      modes: [{name: list.length + "-channel", shortName: list.length + "ch", channels: list}]};
    api("POST", "/api/profiles", {key: ($("cmaker").value.trim() + "-" + name), profile: data}).then(function (r) {
      if (r.ok) { $("cmsg").textContent = "Saved. It's in the fixture list now."; load(r); }
      else $("cmsg").textContent = r.detail || "Didn't save.";
    });
  };
  $("oflbtn").onclick = function () {
    var data;
    try { data = JSON.parse($("ofl").value); } catch (e) { $("oflmsg").textContent = "That isn't valid JSON."; return; }
    var key = ((data.manufacturer || "") + "-" + (data.name || "fixture")).toLowerCase().replace(/[^a-z0-9]+/g, "-");
    api("POST", "/api/profiles", {key: key, profile: data}).then(function (r) {
      if (r.ok) { $("oflmsg").textContent = "Imported " + (data.name || key) + "."; load(r); }
      else $("oflmsg").textContent = r.detail || "Didn't import.";
    });
  };

  // ------------------------------------------------------------------ live engine
  function postEngine(body) {
    return api("POST", "/api/engine", body).then(function (r) {
      if (r.ok && S && S.engine) { S.engine.settings = r.settings; renderEngineSettings(); }
    });
  }
  function renderEngine() {
    var E = S.engine;
    if (!E) return;
    var lk = $("looks"); lk.textContent = "";
    Object.keys(E.looks).forEach(function (k) {
      var b = el("button", {"class": "look", "data-look": k});
      var chips = el("span", {"class": "chips"});
      E.looks[k].forEach(function (c) { var i = el("i"); i.style.background = c; chips.appendChild(i); });
      b.appendChild(chips); b.appendChild(el("span", null, k));
      b.onclick = function () { postEngine({look: k}); };
      lk.appendChild(b);
    });
    var kb = el("button", {"class": "look", "data-look": E.key_look, id: "keylook", title: "Colors follow the playing track's key, so harmonic mixes drift to neighbouring colors"});
    var kchips = el("span", {"class": "chips"});
    for (var q = 0; q < 3; q++) kchips.appendChild(el("i"));
    kb.appendChild(kchips); kb.appendChild(el("span", null, E.key_look));
    kb.onclick = function () { postEngine({look: E.key_look}); };
    lk.appendChild(kb);
    var sp = $("speed"); sp.textContent = "";
    E.speeds.forEach(function (v) {
      var b = el("button", {"data-speed": String(v)}, {0.5: "Half time", 1: "Normal", 2: "Double time"}[v] || v + "x");
      b.onclick = function () { postEngine({speed: v}); };
      sp.appendChild(b);
    });
    var en = $("energy"); en.textContent = "";
    E.energy_modes.forEach(function (k) {
      var b = el("button", {"data-energy": k}, k);
      b.onclick = function () { postEngine({energy: k}); };
      en.appendChild(b);
    });
    var ms = $("musicsel"); ms.textContent = "";
    var labels = {auto: "Automatic (best available)", xdj: "XDJ-XZ (Pro DJ Link)", rekordbox: "rekordbox on this laptop", audio: "Sound input", file: "Music file", sim: "Simulated track", recording: "Recording"};
    ["auto"].concat(Object.keys(E.music_sources)).forEach(function (k) { ms.appendChild(el("option", {value: k}, labels[k] || k)); });
    ms.onchange = function () { postEngine({music: ms.value}).then(loadRecordings); };
    renderRekordbox(E.music_sources.rekordbox);
    var as = $("audiosel"); as.textContent = "";
    as.appendChild(el("option", {value: ""}, "System default"));
    E.audio_devices.forEach(function (d) { as.appendChild(el("option", {value: String(d.index)}, d.name)); });
    if (!E.audio_devices.length) as.appendChild(el("option", {value: "", disabled: "disabled"}, "No inputs found"));
    var cur = E.music_sources.audio; if (cur && cur.device != null) as.value = String(cur.device);
    as.onchange = function () { api("POST", "/api/audio", {device: as.value === "" ? null : parseInt(as.value, 10)}); };
    renderEngineSettings();
    renderEffects();
  }
  // rekordbox desktop is opt-in: reading another program's memory stays off until turned on here.
  function renderRekordbox(rb) {
    $("rbctl").hidden = !rb;
    if (!rb) return;
    $("rbon").checked = !!rb.enabled;
    $("rbnote").textContent = rb.notice || "";
  }
  $("rbon").onchange = function () {
    api("POST", "/api/rekordbox", {enabled: this.checked}).then(renderRekordbox);
  };
  // Recorder: the music data and scene choices of a set, replayed with Music from: Recording.
  function renderRecordings(r) {
    if (!r || !r.recording) return;
    $("recon").checked = !!r.recording.on;
    var rs = $("recsel"), keep = r.replay.file;
    rs.textContent = "";
    r.files.forEach(function (f) { rs.appendChild(el("option", {value: f.name}, f.name.replace(/\.jsonl$/, ""))); });
    if (!r.files.length) rs.appendChild(el("option", {value: "", disabled: "disabled"}, "No recordings yet"));
    if (keep) rs.value = keep;
    $("recpick").hidden = !(S && S.engine && S.engine.settings.music === "recording");
  }
  function loadRecordings() {
    return api("GET", "/api/recordings").then(function (r) { if (r._status === 200) renderRecordings(r); });
  }
  $("recon").onchange = function () { api("POST", "/api/recordings", {record: this.checked}).then(renderRecordings); };
  $("recsel").onchange = function () { api("POST", "/api/recordings", {play: this.value}).then(renderRecordings); };

  // Tap tempo: the middle gap of the last few taps (a gap over 2 s starts again). Held by the engine, never saved.
  var taps = [];
  $("tap").onclick = function () {
    var t = performance.now();
    if (taps.length && t - taps[taps.length - 1] > 2000) taps = [];
    taps.push(t); taps = taps.slice(-8);
    if (taps.length < 2) return;
    // The middle interval, not the average, so one stray or double tap can't drag the tempo; then
    // fold into 60 to 200 (tapping every other beat, or double time, still lands in range).
    var gaps = []; for (var i = 1; i < taps.length; i++) gaps.push(taps[i] - taps[i - 1]);
    gaps.sort(function (a, b) { return a - b; });
    var mid = gaps.length >> 1, gap = gaps.length % 2 ? gaps[mid] : (gaps[mid - 1] + gaps[mid]) / 2;
    var bpm = 60000 / Math.max(gap, 1);
    while (bpm < 60) bpm *= 2;
    while (bpm > 200) bpm /= 2;
    postEngine({tap_bpm: Math.round(bpm * 10) / 10});
  };
  $("tapclear").onclick = function () { taps = []; postEngine({tap_bpm: 0}); };

  function renderEngineSettings() {
    var st = S.engine.settings;
    document.querySelectorAll(".look").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.look === st.look)); });
    document.querySelectorAll("#energy button").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.energy === st.energy)); });
    document.querySelectorAll("#speed button").forEach(function (b) { b.setAttribute("aria-pressed", String(parseFloat(b.dataset.speed) === st.speed)); });
    $("tap").textContent = st.tap_bpm ? "Tap · " + Math.round(st.tap_bpm) : "Tap";
    $("tap").setAttribute("aria-pressed", String(!!st.tap_bpm));
    $("tapclear").disabled = !st.tap_bpm;
    $("hold").setAttribute("aria-pressed", String(st.hold));
    $("black").setAttribute("aria-pressed", String(st.blackout));
    $("musicsel").value = st.music;
    $("fogarm").setAttribute("aria-pressed", String(!!st.fog));
    $("fogarm").textContent = st.fog ? "Fog armed" : "Arm fog";
    $("fognow").disabled = !st.fog;
  }
  function hasFog() {
    return !!(S && S.show && S.show.fixtures.some(function (f) { var p = profiles[f.profile]; return p && p.hazard === "fog"; }));
  }
  function hasHaze() {
    return !!(S && S.show && S.show.fixtures.some(function (f) { var p = profiles[f.profile]; return p && p.hazard === "haze"; }));
  }
  function renderHaze() {
    var row = $("hazerow"); row.hidden = !hasHaze();
    if (row.hidden || !S.engine) return;
    var st = S.engine.settings, pct = Math.round(st.haze_level * 100);
    $("hazeon").setAttribute("aria-pressed", String(!!st.haze));
    $("hazeon").textContent = st.haze ? "Haze on" : "Haze off";
    if (document.activeElement !== $("hazelvl")) $("hazelvl").value = pct;
    $("hazeval").textContent = pct;
    $("hazenote").textContent = st.haze ? "Steady haze at " + pct + "%. Kill and blackout stop it."
                                        : "Off. Switch on for a thin steady haze. It doesn't survive a restart.";
  }
  function renderLaser(src) {
    var ls = (S && S.lasers) || [], row = $("laserrow");
    row.hidden = !ls.length;
    var L = src && src.laser; if (!L || row.hidden) return;
    $("laserarm").setAttribute("aria-pressed", String(L.armed));
    $("laserarm").textContent = L.armed ? (L.on ? "Lasers on" : "Lasers armed") : "Arm lasers";
    $("laseroff").disabled = !L.armed;
    var bad = ls.filter(function (l) { return !l.ok; }).map(function (l) { return l.name; });
    var t = L.armed ? "Armed for " + Math.floor(L.left_s / 3600) + " h " + Math.floor((L.left_s % 3600) / 60) + " min more. On during drops of harder tracks, off otherwise."
                    : "Off. Armed lasers run during drops: their own sound show, or a steady colour on a GigBAR. Arming doesn't survive a restart.";
    if (bad.length) t += " Can't switch " + bad.join(", ") + " (no off and sound modes in its profile), so it stays off.";
    $("lasernote").textContent = t;
  }
  function renderFog(src) {
    var row = $("fogrow"); row.hidden = !hasFog();
    var f = src && src.fog; if (!f || row.hidden) return;
    var mins = Math.round(f.hour_cap_s / 60), used = Math.round(f.used_s);
    var t;
    if (!f.armed) t = "Off. Arm it to get short bursts on drops. Arming doesn't survive a restart.";
    else if (f.on) t = "Fogging now. " + used + " of " + f.hour_cap_s + " s used this hour.";
    else if (f.used_s >= f.hour_cap_s - 0.5) t = "Hourly limit reached (" + mins + " min). Fog comes back by itself.";
    else if (f.cooldown_s > 0) t = "Armed. Next automatic burst after " + Math.ceil(f.cooldown_s) + " s. " + used + " of " + f.hour_cap_s + " s used this hour.";
    else t = "Armed. A " + f.burst_s + " s burst on the next drop. " + used + " of " + f.hour_cap_s + " s used this hour.";
    $("fognote").textContent = t;
    $("fognow").textContent = f.on ? "Fogging" : "Fog now";
  }
  $("hold").onclick = function () { postEngine({hold: !S.engine.settings.hold}); };
  $("black").onclick = function () { postEngine({blackout: !S.engine.settings.blackout}); };
  $("fogarm").onclick = function () { postEngine({fog: !S.engine.settings.fog}); };
  $("fognow").onclick = function () { postEngine({fog_now: true}); };
  $("hazeon").onclick = function () { postEngine({haze: !S.engine.settings.haze}); };
  $("hazelvl").oninput = function () { $("hazeval").textContent = this.value; postEngine({haze_level: this.value / 100}); };
  $("laserarm").onclick = function () { if (!S.engine.settings.laser) { $("laserconfirm").hidden = false; $("laseryes").focus(); } };
  $("laserno").onclick = function () { $("laserconfirm").hidden = true; };
  $("laseryes").onclick = function () { $("laserconfirm").hidden = true; postEngine({laser: true, confirm_above_heads: true}); };
  $("laseroff").onclick = function () { postEngine({laser: false}); };
  $("newscene").onclick = function () { postEngine({next_scene: true}); };
  // Momentary buttons: on while pressed (mouse, touch or keyboard).
  function momentary(btn, key) {
    function on(e) { if (e) e.preventDefault(); btn.setAttribute("aria-pressed", "true"); var d = {}; d[key] = true; postEngine(d); }
    function off() { if (btn.getAttribute("aria-pressed") === "true") { btn.setAttribute("aria-pressed", "false"); var d = {}; d[key] = false; postEngine(d); } }
    btn.addEventListener("pointerdown", on);
    ["pointerup", "pointerleave", "pointercancel"].forEach(function (ev) { btn.addEventListener(ev, off); });
    btn.addEventListener("keydown", function (e) { if ((e.key === " " || e.key === "Enter") && !e.repeat) on(e); });
    btn.addEventListener("keyup", off);
  }
  momentary($("flash"), "flash");
  var strobeBtn = $("strobe");
  function strobeOn(e) { if (e) e.preventDefault(); strobeBtn.setAttribute("aria-pressed", "true"); postEngine({strobe: true}); }
  function strobeOff() { if (strobeBtn.getAttribute("aria-pressed") === "true") { strobeBtn.setAttribute("aria-pressed", "false"); postEngine({strobe: false}); } }
  strobeBtn.addEventListener("pointerdown", strobeOn);
  ["pointerup", "pointerleave", "pointercancel"].forEach(function (ev) { strobeBtn.addEventListener(ev, strobeOff); });
  strobeBtn.addEventListener("keydown", function (e) { if ((e.key === " " || e.key === "Enter") && !e.repeat) strobeOn(e); });
  strobeBtn.addEventListener("keyup", strobeOff);

  var SECTION_NAMES = {intro: "Intro", groove: "Groove", build: "Build", drop: "Drop", "break": "Break", outro: "Outro", idle: "Idle"};
  var timelineKey = "";
  function fmt(sec) { if (sec == null) return "–"; sec = Math.max(0, Math.round(sec)); return Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0"); }
  // Beat grid above the structure (a tick per bar, red where a phrase starts) and a time
  // ruler below it, like the grid and ruler around a player's waveform.
  function drawGrid(m) {
    var ticks = $("ticks"), ruler = $("ruler");
    ticks.textContent = ""; ruler.textContent = "";
    if (!m.phrases.length) return;
    var last = m.phrases[m.phrases.length - 1], total = last.start_beat + last.beats;
    var starts = {}; m.phrases.forEach(function (p) { starts[Math.round(p.start_beat)] = true; });
    var bars = Math.floor(total / 4), every = bars > 240 ? 4 : (bars > 120 ? 2 : 1);
    for (var b = 0; b <= bars; b++) {
      var beat = b * 4, phrase = starts[beat];
      if (!phrase && b % every) continue;
      var i = el("i", phrase ? {"class": "p"} : null); i.style.left = (100 * beat / total) + "%"; ticks.appendChild(i);
    }
    if (m.bpm > 0) {
      var secs = total * 60 / m.bpm, step = secs > 600 ? 120 : (secs > 240 ? 60 : 30);
      for (var t = 0; t < secs - step * 0.4; t += step) {
        var sp = el("span", null, fmt(t)); sp.style.left = (100 * t / secs) + "%"; ruler.appendChild(sp);
      }
    }
  }
  function renderLive(src) {
    if (!src || src.name !== "live" || !src.music) {
      $("t-title").textContent = src && src.name === "test pattern" ? "Test pattern" : "Engine off";
      $("t-artist").textContent = src && src.step ? src.step : "";
      return;
    }
    var m = src.music, playing = m.playing;
    renderFog(src);
    renderHaze();
    renderLaser(src);
    $("t-title").textContent = playing ? (m.track.title || "Unknown track") : "Waiting for music";
    $("t-artist").textContent = playing ? [m.track.artist, m.track.deck ? "deck " + m.track.deck : "", m.track.mood ? m.track.mood + " mood" : ""].filter(Boolean).join(" · ") : "Playing a slow idle look until music starts";
    var bpmTxt = m.bpm ? m.bpm.toFixed(1).split(".") : null;
    $("t-bpm").innerHTML = bpmTxt ? bpmTxt[0] + "<span>." + bpmTxt[1] + "</span>" : "–";
    var tile = $("srctile"), sname = {xdj: "XDJ", rekordbox: "RB", audio: "Audio", file: "File", sim: "Sim"}[src.music_source];
    $("srcname").textContent = sname || "None";
    tile.classList.toggle("off", !playing);
    $("t-key").textContent = m.track.key || "–";
    var it = src.intensity, fb = $("t-feelbox");
    if (it && playing) {
      $("t-feel").textContent = it.label;
      fb.dataset.l = it.label;
      fb.title = "Lighting intensity " + Math.round(it.score * 100) + "/100" + (it.why.length ? " from " + it.why.join(", ") : "") + ". The Energy setting overrides it.";
    } else { $("t-feel").textContent = "–"; fb.title = ""; delete fb.dataset.l; }
    var st = $("t-strobetag");
    st.hidden = !(it && playing && it.strobes);
    st.textContent = it && it.drop_strobe ? "Strobes · drops" : "Strobes · builds";
    $("t-filltag").hidden = !(m.in_fill && playing);
    $("t-sec").textContent = playing ? (SECTION_NAMES[m.section] || m.section) : "Idle";
    var dropNow = m.section === "drop" && playing;
    $("t-drop").parentNode.classList.toggle("now", dropNow);
    if (dropNow) { $("t-droplabel").textContent = "Drop"; $("t-drop").textContent = "Now"; }
    else { $("t-droplabel").textContent = "Drop in"; $("t-drop").textContent = fmt(m.seconds_to_drop); }
    document.querySelectorAll(".beatrow i").forEach(function (e, i) { e.classList.toggle("on", playing && i === m.beat_in_bar); });
    $("t-pos").textContent = playing ? (m.bar + 1) + "." + (m.beat_in_bar + 1) : "–";
    var srcName = {xdj: "XDJ-XZ", rekordbox: "rekordbox", audio: "sound input", file: "music file", sim: "simulated track", none: "nothing"}[src.music_source] || src.music_source;
    var srcInfo = (src.music_sources || {})[src.music_source] || {};
    $("t-src").textContent = "Following " + srcName + (m.live_audio ? " + sound input" : "") + (m.source === "audio" || m.source === "file" ? (m.confidence > 0.6 ? ", locked" : ", finding the beat") : "") +
      (srcInfo.status ? ". " + srcInfo.status : "");
    if (src.palette) {
      var kc = document.querySelectorAll("#keylook .chips i");
      src.palette.forEach(function (c, i) { if (kc[i]) kc[i].style.background = c; });
    }
    // timeline
    var tl = $("timeline"), key = m.phrases.map(function (p) { return p.section + p.start_beat; }).join(",") + "|" + Math.round(m.bpm || 0);
    if (key !== timelineKey) {
      timelineKey = key;
      tl.querySelectorAll("div").forEach(function (d) { d.remove(); });
      var head = $("head");
      m.phrases.forEach(function (p) {
        var d = el("div", {"class": "s-" + p.section}, SECTION_NAMES[p.section] || p.section);
        d.style.flex = String(p.beats);
        d.dataset.end = String(p.start_beat + p.beats);
        tl.insertBefore(d, head);
      });
      drawGrid(m);
      if (!m.phrases.length) {
        var d = el("div", {"class": "s-" + (playing ? m.section : "idle")}, playing ? "Sections from audio: " + (SECTION_NAMES[m.section] || m.section) : "No song structure yet");
        d.style.flex = "1"; tl.insertBefore(d, head);
      }
    } else if (!m.phrases.length) {
      var only = tl.querySelector("div");
      if (only) { only.className = "s-" + (playing ? m.section : "idle"); only.textContent = playing ? "Sections from audio: " + (SECTION_NAMES[m.section] || m.section) : "No song structure yet"; }
    }
    if (m.phrases.length) {
      var last = m.phrases[m.phrases.length - 1], total = last.start_beat + last.beats;
      $("head").style.left = (100 * m.beat / total) + "%"; $("head").hidden = false;
      tl.querySelectorAll("div").forEach(function (d) { d.classList.toggle("done", +d.dataset.end <= m.beat); });
    } else $("head").hidden = true;
    // layers
    var sc = src.scene, box = $("layers"), sig = sc ? sc.since_beat + sc.section : "";
    if (box.dataset.sig !== sig) {
      box.dataset.sig = sig; box.textContent = "";
      (sc ? sc.layers : []).forEach(function (ly) {
        var row = el("div", {"class": "layer"});
        row.appendChild(el("b", null, ly.name));
        row.appendChild(el("small", null, ly.summary));
        row.appendChild(el("em", null, {color: "Color", level: "Level", gate: "Gate"}[ly.kind]));
        box.appendChild(row);
      });
      if (sc && sc.accent) {
        var row = el("div", {"class": "layer"});
        row.appendChild(el("b", null, sc.accent === "uv" ? "UV accent" : "Amber accent"));
        row.appendChild(el("small", null, "On fixtures that have it"));
        row.appendChild(el("em", null, "Color"));
        box.appendChild(row);
      }
    }
    // Pick up changes made from another screen (phone and laptop both open).
    if (S && S.engine) {
      var mine = S.engine.settings, theirs = src.settings, changed = false;
      ["look", "energy", "hold", "blackout", "music", "speed", "tap_bpm", "fog", "haze", "haze_level", "laser"].forEach(function (k) { if (mine[k] !== theirs[k]) { mine[k] = theirs[k]; changed = true; } });
      if (changed) renderEngineSettings();
    }
    $("scenesub").textContent = src.settings.hold ? "Held" : (sc ? (SECTION_NAMES[sc.section] || sc.section) + " scene, picked by the engine" : "");
    $("next").textContent = m.next_section && m.seconds_to_next != null ? "Next: " + (SECTION_NAMES[m.next_section] || m.next_section) + " in " + fmt(m.seconds_to_next) : (playing ? "New scene every 8 bars" : "");
  }

  // ------------------------------------------------------------------ effects library
  function renderEffects() {
    var groups = {color: "Color", level: "Level and movement", gate: "Strobes and gates", pixel: "Pixel effects"};
    var box = $("fxlib"); box.textContent = "";
    Object.keys(groups).forEach(function (kind) {
      box.appendChild(el("h3", {"class": "group"}, groups[kind]));
      var g = el("div", {"class": "fxgrid"});
      S.engine.effects.filter(function (e) { return e.kind === kind; }).forEach(function (e) {
        var d = el("div", {"class": "fxi"});
        d.appendChild(el("b", null, e.name)); d.appendChild(el("small", null, e.description));
        g.appendChild(d);
      });
      box.appendChild(g);
    });
  }

  // Bridge for the Stage view (web/stage3d.js), which is an ES module.
  var loadListeners = [];
  window.Beatwash = {
    state: function () { return S; },
    profiles: function () { return profiles; },
    frames: function () { return lastFrames; },
    modeOf: modeOf,
    ordered: function () { return S ? orderedFixtures() : []; },
    refresh: function () { return refresh(); },
    onLoad: function (cb) { loadListeners.push(cb); },
    identify: function (id) {
      return api("POST", "/api/identify", {id: id}).then(function (r) { S.identify = r.identify; markIdent(); return r; });
    },
    saveLayout: function (fixtures, stage, positions) {
      var body = {name: S.show.name, stage: stage, fixtures: fixtures};
      if (positions) body.positions = positions;     // saved mover positions (beatwash/aim.py)
      return api("PUT", "/api/patch", body).then(function (r) {
        if (r._status === 422) { refresh(); return r; }
        load(r); return r;
      });
    }
  };

  // ------------------------------------------------------------------ agent hold (beatwash/agent.py)
  // An AI agent or script driving the lights through /api/agent: say so, say what it last
  // did, and let the DJ hand the lights back with one press.
  function renderAgent(a) {
    var on = !!(a && a.holding);
    $("agent").hidden = !on;
    if (!on) return;
    var mins = Math.max(1, Math.round(a.expires_in_s / 60));
    $("agent-t").textContent = (a.agent || "An AI agent") + " is controlling the lights. The music show is paused.";
    $("agent-d").textContent = (a.last ? "Last: " + a.last + ". " : "") +
      "Lights it hasn't set stay dark. It hands back by itself after " + mins + " min without a command.";
  }
  $("agent-release").onclick = function () {
    api("POST", "/api/agent", {do: "release", agent: "Live page"});
  };

  // ------------------------------------------------------------------ updates (beatwash/updater.py)
  var upd = {info: null, dismissed: null, timer: null, installing: false};
  function renderUpdate(u) {
    if (!u || u._status >= 400) return;
    upd.info = u;
    $("updatecheck").checked = u.check_on_launch;
    var show = u.available && upd.dismissed !== u.version;
    $("update").hidden = !show;
    if (!show) return;
    $("update-t").textContent = "Beatwash " + u.version + " available";
    var busy = u.state === "downloading";
    $("update-go").hidden = !u.can_install;
    $("update-go").disabled = busy;
    $("update-go").textContent = busy ? "Downloading " + Math.round(u.progress * 100) + "%" :
      u.state === "downloaded" ? "Close and install" : "Download and install";
    $("update-link").hidden = u.can_install;
    if (u.download_url) $("update-link").href = u.download_url;
    $("update-d").textContent = u.state === "error" ? "The download didn't work: " + u.error :
      u.can_install ? "It installs once Beatwash closes. Your show and settings stay." :
      "You have " + u.current + ". Download it and install it like the last one.";
    clearTimeout(upd.timer);
    if (busy) upd.timer = setTimeout(loadUpdate, 1000);
  }
  function loadUpdate() {
    return api("GET", "/api/updates").then(renderUpdate).catch(function () {
      if (!upd.installing) return;
      // Beatwash has closed for the installer: say so instead of leaving a stale page.
      $("update-go").hidden = true; $("update-later").hidden = true;
      $("update-d").textContent = "Beatwash closed to install the update. Open it again once the installer finishes.";
    });
  }
  function installUpdate(confirm) {
    $("update-confirm").hidden = true;
    api("POST", "/api/updates/install", {confirm: confirm}).then(function (r) {
      if (r.needs_confirm) { $("update-confirm").hidden = false; $("update-yes").focus(); return; }
      upd.installing = r._status < 400;
      renderUpdate(r);
      setTimeout(loadUpdate, 500);
    });
  }
  $("update-go").onclick = function () { installUpdate(false); };
  $("update-yes").onclick = function () { installUpdate(true); };
  $("update-no").onclick = function () { $("update-confirm").hidden = true; };
  $("update-later").onclick = function () { if (upd.info) upd.dismissed = upd.info.version; $("update").hidden = true; };
  $("updatecheck").onchange = function () {
    api("POST", "/api/updates", {check_on_launch: $("updatecheck").checked}).then(renderUpdate);
  };
  // The check runs in the background just after launch, so look again a little later.
  [3000, 15000].forEach(function (ms) { setTimeout(loadUpdate, ms); });

  refresh().then(connect);
  loadRemote();
  loadMidi();
  loadUpdate();
})();
