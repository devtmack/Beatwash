/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Beatwash iPad console.
 *
 * Talks to the laptop over one WebSocket (/ws/console): it sends intents (a look, a group
 * level, a held flash) and draws what the engine reports back 20 times a second. A key's
 * face darkens the moment it's touched, but its LED lights only when the engine confirms,
 * so the LED is always the truth. Momentary keys are holds: let go, lose the Wi-Fi or
 * switch apps, and the laptop lets them go too.
 */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  function el(tag, attrs, text) {
    var e = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    if (text != null) e.textContent = text;
    return e;
  }

  var H = null;          // hello: looks, colours, energy modes, speeds
  var S = null;          // last state
  var sock = null, seq = 0, built = false;

  // ------------------------------------------------------------------ link
  var lastPong = 0, rtt = null, retryMs = 400;
  function connect() {
    if (sock && sock.readyState <= 1) return;
    var ws = sock = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws/console");
    ws.onopen = function () { retryMs = 400; lastPong = Date.now(); ping(); };
    ws.onmessage = function (ev) {
      var m = JSON.parse(ev.data);
      if (m.t === "hello") { H = m; build(); }
      else if (m.t === "state") { S = m; render(); }
      else if (m.t === "pong") { lastPong = Date.now(); rtt = Date.now() - m.c; renderLink(); }
      else if (m.t === "ack" && !m.ok) toast(m.error || "Beatwash didn't take that.");
    };
    ws.onclose = function (ev) {
      if (sock !== ws) return;
      if (ev.code === 4401) { location.replace("/pair"); return; }     // this device isn't paired (any more)
      sock = null; rtt = null; releaseAll(false);
      $("nolink").hidden = false; renderLink();
      setTimeout(connect, retryMs);
      retryMs = Math.min(3000, retryMs * 2);
    };
  }
  function ping() { send({t: "ping", c: Date.now()}, true); }
  setInterval(function () {
    if (!sock || sock.readyState !== 1) return;
    if (Date.now() - lastPong > 3500) { sock.close(); return; }      // Wi-Fi gone quiet
    ping();
  }, 1000);
  function send(msg, noSeq) {
    if (!sock || sock.readyState !== 1) return false;                // never queue: a late flash is worse than none
    if (!noSeq) msg.seq = ++seq;
    sock.send(JSON.stringify(msg));
    return true;
  }
  function set(data) { return send({t: "set", data: data}); }
  function renderLink() {
    var ok = sock && sock.readyState === 1 && rtt != null;
    $("rtt").className = "bw-pill " + (!ok ? "red" : rtt < 150 ? "green" : rtt < 1000 ? "orange" : "red");
    $("rtt").textContent = ok ? rtt + " ms" : "None";
    var n = S && S.clients ? S.clients.count : 0;
    $("who").textContent = n > 1 ? n + " consoles" : "";
  }
  var toastT = 0;
  function toast(text) {
    var t = $("toast"); $("toastmsg").textContent = text; t.hidden = false;
    clearTimeout(toastT); toastT = setTimeout(function () { t.hidden = true; }, 3500);
  }

  // ------------------------------------------------------------------ touch
  // Keys act on press, like hardware. Holds keep their pointer so a second finger can work
  // a fader at the same time, and every way a touch can end lets the hold go.
  var holds = {};       // key -> element
  function press(btn, fn) {
    btn.addEventListener("pointerdown", function (e) {
      if (btn.disabled || frozen() && btn.id !== "kill" && btn.id !== "lock") return;
      e.preventDefault();
      btn.classList.add("is-down");
      fn(e);
    });
    ["pointerup", "pointercancel", "pointerleave"].forEach(function (t) {
      btn.addEventListener(t, function () { btn.classList.remove("is-down"); });
    });
  }
  function holdKey(btn, key) {
    function on(e) {
      if (btn.disabled || frozen()) return;
      e.preventDefault();
      try { btn.setPointerCapture(e.pointerId); } catch (_) {}
      btn.classList.add("is-down");
      holds[key] = btn;
      send({t: "hold", key: key, on: true});
    }
    function off() {
      if (!holds[key]) return;
      delete holds[key];
      btn.classList.remove("is-down");
      send({t: "hold", key: key, on: false});
    }
    btn.addEventListener("pointerdown", on);
    ["pointerup", "pointercancel", "lostpointercapture"].forEach(function (t) { btn.addEventListener(t, off); });
  }
  // XY pad: while a finger is on it every moving head points where it is (up from the tilt
  // floor); lifting it hands them back to the music. Sent at most every 40 ms, like a fader.
  var xyPad = $("xy"), xyDot = $("xydot"), xyHeld = false, xyAt = 0, xyTimer = 0, xyPos = [0.5, 0.5];
  function xyFrom(e) {
    var r = xyPad.getBoundingClientRect();
    return [Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)), Math.max(0, Math.min(1, 1 - (e.clientY - r.top) / r.height))];
  }
  function xyShow(p, mine) {
    xyDot.style.left = (p[0] * 100) + "%"; xyDot.style.top = ((1 - p[1]) * 100) + "%";
    xyDot.classList.add("is-on"); xyDot.classList.toggle("is-mine", !!mine);
  }
  function xyPush() { xyAt = Date.now(); send({t: "xy", x: Math.round(xyPos[0] * 1000) / 1000, y: Math.round(xyPos[1] * 1000) / 1000}); }
  function xySend() {
    var wait = 40 - (Date.now() - xyAt);
    clearTimeout(xyTimer);
    if (wait <= 0) xyPush(); else xyTimer = setTimeout(xyPush, wait);
  }
  function xyLetGo(tell) {
    if (!xyHeld) return;
    xyHeld = false; clearTimeout(xyTimer);
    if (tell) send({t: "xy", on: false});
  }
  xyPad.addEventListener("pointerdown", function (e) {
    if (frozen() || (S && S.killed)) return;
    e.preventDefault();
    try { xyPad.setPointerCapture(e.pointerId); } catch (_) {}
    xyHeld = true; xyPos = xyFrom(e); xyShow(xyPos, true); xyPush();
  });
  xyPad.addEventListener("pointermove", function (e) {
    if (!xyHeld) return;
    xyPos = xyFrom(e); xyShow(xyPos, true); xySend();
  });
  ["pointerup", "pointercancel", "lostpointercapture"].forEach(function (t) { xyPad.addEventListener(t, function () { xyLetGo(true); }); });
  function renderXY(st) {
    var show = !!S.movers;
    $("xyhead").hidden = xyPad.hidden = $("xycap").hidden = !show;
    if (S.killed) xyLetGo(false);           // Kill let go of the pad on the laptop too
    xyPad.classList.toggle("is-off", !!S.killed || !S.engine);
    if (xyHeld) return;
    if (st.xy) xyShow(st.xy, false); else xyDot.classList.remove("is-on", "is-mine");
  }
  function releaseAll(tell) {
    xyLetGo(tell);
    Object.keys(holds).forEach(function (k) {
      holds[k].classList.remove("is-down");
      if (tell) send({t: "hold", key: k, on: false});
      delete holds[k];
    });
  }
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState !== "visible") releaseAll(true);
    else { connect(); keepScreenOn(); }
  });
  window.addEventListener("pagehide", function () { releaseAll(true); });
  document.addEventListener("contextmenu", function (e) { e.preventDefault(); });
  document.addEventListener("gesturestart", function (e) { e.preventDefault(); });

  // Hold-to-confirm, for unlocking the screen and bringing the lights back after a kill.
  function holdToConfirm(btn, meter, ms, enabled, done) {
    var t0 = 0, raf = 0, fill = meter.firstElementChild;
    function tick() {
      var p = Math.min(1, (Date.now() - t0) / ms);
      fill.style.width = (p * 100) + "%";
      meter.classList.add("is-holding");
      if (p >= 1) { stop(); done(); return; }
      raf = requestAnimationFrame(tick);
    }
    function stop() { t0 = 0; cancelAnimationFrame(raf); fill.style.width = "0"; meter.classList.remove("is-holding"); btn.classList.remove("is-down"); }
    btn.addEventListener("pointerdown", function (e) {
      if (!enabled()) return;
      e.preventDefault();
      try { btn.setPointerCapture(e.pointerId); } catch (_) {}
      btn.classList.add("is-down"); t0 = Date.now(); tick();
    });
    ["pointerup", "pointercancel", "lostpointercapture"].forEach(function (t) { btn.addEventListener(t, stop); });
  }

  // ------------------------------------------------------------------ build (once per hello)
  function build() {
    $("nolink").hidden = true;
    if (built) return;
    built = true;
    var looks = $("looks");
    var names = Object.keys(H.looks || {});
    if (H.key_look) names.push(H.key_look);
    names.forEach(function (k) {
      var b = el("button", {"class": "bw-pad", "data-look": k});
      b.appendChild(el("span", null, k));
      var pal = el("span", {"class": "bar"});
      (H.looks[k] || []).forEach(function (c) { var i = el("i"); i.style.background = c; pal.appendChild(i); });
      b.appendChild(pal);
      press(b, function () { set({look: k}); });
      looks.appendChild(b);
    });
    var cols = $("colours");
    var auto = el("button", {"class": "bw-pad", "data-hex": ""});
    auto.appendChild(el("span", null, "Auto"));
    var ab = el("span", {"class": "bar"}); ab.appendChild(el("i")); ab.firstChild.style.background = "var(--bw-faint)"; auto.appendChild(ab);
    press(auto, function () { set({color: ""}); });
    cols.appendChild(auto);
    (H.colours || []).forEach(function (c) {
      var b = el("button", {"class": "bw-pad", "data-hex": c.hex});
      b.appendChild(el("span", null, c.name));
      var bar = el("span", {"class": "bar"}), i = el("i"); i.style.background = c.hex; bar.appendChild(i); b.appendChild(bar);
      press(b, function () { set({color: S && S.engine && S.engine.settings.color === c.hex ? "" : c.hex}); });
      cols.appendChild(b);
    });
    (H.energy_modes || []).forEach(function (m) {
      var b = el("button", {"class": "bw-key", "data-energy": m}, m);
      press(b, function () { set({energy: m}); });
      $("energy").appendChild(b);
    });
    (H.speeds || []).forEach(function (s) {
      var b = el("button", {"class": "bw-key", "data-speed": String(s)}, s === 0.5 ? "Half" : s === 2 ? "Double" : "Normal");
      press(b, function () { set({speed: s}); });
      $("speed").appendChild(b);
    });
  }

  // Tap tempo: the middle gap of the last few taps (a gap over 2 s starts again).
  var taps = [];
  press($("tap"), function () {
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
    set({tap_bpm: Math.round(bpm * 10) / 10});
  });
  press($("tapclear"), function () { taps = []; set({tap_bpm: 0}); });

  // fader strips are rebuilt when the patch's groups change
  var stripKey = "", faders = {};
  function buildFaders(groups) {
    var key = groups.map(function (g) { return g.name; }).join("|");
    if (key === stripKey) return;
    stripKey = key;
    var box = $("faders"); box.textContent = ""; faders = {};
    groups.forEach(function (g) { box.appendChild(strip(g.name, g.name, "group")); });
    box.appendChild(strip("__gm", "Master", "gm"));
  }
  function strip(id, label, kind) {
    var s = el("div", {"class": "strip" + (kind === "gm" ? " gm" : "")});
    s.appendChild(el("span", {"class": "bw-caption name"}, label));
    var val = el("div", {"class": "val"}, "100");
    s.appendChild(val);
    var tr = el("div", {"class": "track"});
    tr.appendChild(el("div", {"class": "ticks"}));
    tr.appendChild(el("div", {"class": "slot"}));
    var meter = el("div", {"class": "meter"}); var mi = el("i"); meter.appendChild(mi); tr.appendChild(meter);
    var cap = el("div", {"class": "cap"}); tr.appendChild(cap);
    s.appendChild(tr);
    var f = {id: id, kind: kind, track: tr, cap: cap, val: val, meter: mi, value: 1, dragging: false, sentAt: 0, timer: 0};
    faders[id] = f;
    // Relative drag: the cap never jumps to the finger, so brushing a strip can't slam a level.
    var y0 = 0, v0 = 0;
    tr.addEventListener("pointerdown", function (e) {
      if (frozen()) return;
      e.preventDefault();
      try { tr.setPointerCapture(e.pointerId); } catch (_) {}
      f.dragging = true; tr.classList.add("drag"); y0 = e.clientY; v0 = f.value;
    });
    tr.addEventListener("pointermove", function (e) {
      if (!f.dragging) return;
      var h = tr.clientHeight - 40;
      setFader(f, Math.max(0, Math.min(1, v0 + (y0 - e.clientY) / h)));
      sendFader(f);
    });
    function end() {
      if (!f.dragging) return;
      f.dragging = false; tr.classList.remove("drag");
      clearTimeout(f.timer); pushFader(f);
    }
    ["pointerup", "pointercancel", "lostpointercapture"].forEach(function (t) { tr.addEventListener(t, end); });
    if (kind === "gm") {
      var bo = el("button", {"class": "bw-key small", id: "blackout"}, "Black");
      press(bo, function () { set({blackout: !(S && S.engine && S.engine.settings.blackout)}); });
      s.appendChild(bo);
    } else {
      var fl = el("button", {"class": "bw-key small"}, "Flash");
      holdKey(fl, "group:" + id);
      f.flash = fl;
      s.appendChild(fl);
    }
    return s;
  }
  function setFader(f, v) {
    f.value = v;
    var h = f.track.clientHeight - 40;
    f.cap.style.bottom = (v * h) + "px";
    var pct = Math.round(v * 100);
    f.val.textContent = pct;
    f.val.classList.toggle("park", pct < 100);
  }
  // Send at most every 40 ms while dragging, and always the final value.
  function sendFader(f) {
    var wait = 40 - (Date.now() - f.sentAt);
    clearTimeout(f.timer);
    if (wait <= 0) pushFader(f); else f.timer = setTimeout(function () { pushFader(f); }, wait);
  }
  function pushFader(f) {
    f.sentAt = Date.now();
    var v = Math.round(f.value * 1000) / 1000;
    if (f.kind === "gm") send({t: "master", value: v});
    else { var g = {}; g[f.id] = v; set({groups: g}); }
  }

  // ------------------------------------------------------------------ static keys
  holdKey($("flash"), "flash");
  holdKey($("strobe"), "strobe");
  press($("holdlook"), function () { set({hold: !(S && S.engine && S.engine.settings.hold)}); });
  press($("next"), function () { set({next_scene: true}); });
  press($("fogarm"), function () { set({fog: !(S && S.engine && S.engine.settings.fog)}); });
  press($("fognow"), function () { set({fog_now: true}); });
  press($("hazeon"), function () { set({haze: !(S && S.engine && S.engine.settings.haze)}); });
  function hazeStep(d) { var l = (S && S.engine && S.engine.settings.haze_level) || 0; set({haze_level: Math.max(0, Math.min(1, Math.round((l + d) * 100) / 100))}); }
  press($("hazedn"), function () { hazeStep(-0.1); });
  press($("hazeup"), function () { hazeStep(0.1); });
  press($("laserarm"), function () {
    if (S && S.engine && S.engine.settings.laser) { set({laser: false}); return; }
    $("laserconfirm").hidden = false;
  });
  press($("laseryes"), function () { $("laserconfirm").hidden = true; set({laser: true, confirm_above_heads: true}); });
  press($("laserno"), function () { $("laserconfirm").hidden = true; });

  // Kill: one touch kills. Bringing the lights back needs a one-second hold.
  var killBtn = $("kill");
  killBtn.addEventListener("pointerdown", function (e) {
    if (S && S.killed) return;
    e.preventDefault();
    send({t: "kill", on: true});
  });
  holdToConfirm(killBtn, $("killhold"), 1000, function () { return S && S.killed; }, function () { send({t: "kill", on: false}); });

  // Lock: one touch locks; a one-second hold unlocks. Kill keeps working while locked.
  // The laptop can also lock every tablet ("Lock remote control"); then only Kill works.
  var locked = false, remoteLocked = false;
  function frozen() { return locked || remoteLocked; }
  function showLock() {
    $("lock").classList.toggle("is-on", locked);
    $("lockcover").hidden = !frozen();
    $("desk").classList.toggle("locked", frozen());
    $("lockwhy").textContent = locked ? "Hold Lock for a second to unlock. Kill still works."
      : "Locked on the laptop. Kill still works.";
  }
  function setLocked(on) {
    locked = on;
    if (on) releaseAll(true);
    showLock();
  }
  function setRemoteLocked(on) {
    if (on === remoteLocked) return;
    remoteLocked = on;
    if (on) releaseAll(true);
    showLock();
  }
  $("lock").addEventListener("pointerdown", function (e) { if (!locked) { e.preventDefault(); setLocked(true); } });
  holdToConfirm($("lock"), $("lockhold"), 1000, function () { return locked; }, function () { setLocked(false); });

  // ------------------------------------------------------------------ render
  function on(elm, yes, cls) { if (elm) elm.classList.toggle(cls || "is-on", !!yes); }
  function fmtTime(s) {
    if (s == null) return "–";
    if (s < 1) return "Now";
    s = Math.round(s);
    return Math.floor(s / 60) + ":" + ("0" + (s % 60)).slice(-2);
  }
  var phrKey = "";
  var SECTION_SHADE = {build: "var(--bw-wave-blue)", drop: "var(--bw-wave-orange)", groove: "var(--bw-bg-lighter)", intro: "var(--bw-bg-light)", outro: "var(--bw-bg-light)", break: "var(--bw-bg-control)"};
  // GO keys for the first four cue playbacks that have cues (set them up on /cues)
  var pbKey = "";
  function renderPlaybacks(list) {
    list = (list || []).slice(0, 4);
    var box = $("pbkeys");
    var key = list.map(function (p) { return p.n + ":" + p.name; }).join("|");
    if (key !== pbKey) {
      pbKey = key;
      box.textContent = "";
      list.forEach(function (p) {
        var b = el("button", {"class": "bw-key", "data-pb": String(p.n)}, p.name);
        b.appendChild(el("small", null, "Go"));
        press(b, function () { send({t: "pb", n: p.n, do: "go"}); });
        box.appendChild(b);
      });
    }
    $("pbhead").hidden = box.hidden = !list.length;
    list.forEach(function (p, i) {
      var b = box.children[i];
      b.classList.toggle("is-live", p.active);
      b.lastChild.textContent = p.active ? (p.cue || "Go") : "Go";
    });
  }
  function render() {
    if (!built) return;
    renderLink();
    renderPlaybacks(S.playbacks);
    buildFaders(S.groups || []);
    var E = S.engine, st = E ? E.settings : {};
    var m = E ? E.music : null;

    // header
    var playing = m && m.playing;
    $("ttl").textContent = playing ? (m.track.title || "Untitled track") : "Waiting for music";
    $("art").textContent = playing ? [m.track.artist, m.track.deck ? "deck " + m.track.deck : "", E.intensity ? E.intensity.label : ""].filter(Boolean).join(" · ") : (E ? "Source: " + (E.music_source || "none") : "Live engine isn't running");
    $("sec").textContent = playing ? m.section : "–";
    $("bar").textContent = playing ? (m.bar + 1) + "." + (m.beat_in_bar + 1) : "–";
    var lit = playing ? m.beat_in_bar : -1;
    Array.prototype.forEach.call($("beats").children, function (b, i) {
      b.classList.toggle("is-on", i === lit); b.classList.toggle("one", i === 0);
    });
    var toDrop = playing ? m.seconds_to_drop : null;
    $("droplbl").textContent = playing && m.section === "drop" ? "Drop" : "Drop in";
    $("drop").textContent = playing && m.section === "drop" ? "Now" : fmtTime(toDrop);
    $("drop").parentNode.classList.toggle("soon", !!playing && (m.section === "drop" || toDrop != null && toDrop < 16));
    $("bpm").textContent = playing && m.bpm ? m.bpm.toFixed(1) : "–";
    $("key").textContent = playing && m.track.key ? m.track.key : "–";
    renderPhrases(m);

    // output row
    var fx = $("fixtures");
    if (fx.children.length !== S.fixtures.length) {
      fx.textContent = "";
      S.fixtures.forEach(function (f) { var d = el("div", {"class": "bw-fixture bar"}); d.appendChild(el("i", {"class": "lamp"})); d.appendChild(el("span", null, f.name)); fx.appendChild(d); });
    }
    S.fixtures.forEach(function (f, i) {
      var c = fx.children[i].firstChild, k = Math.max(0, Math.min(1, f.level));
      c.style.background = k > 0.02 ? "color-mix(in srgb, " + f.rgb + " " + Math.round(k * 100) + "%, var(--bw-screen))" : "";
    });
    var sc = E && E.scene;
    $("scene").textContent = sc ? (sc.section.charAt(0).toUpperCase() + sc.section.slice(1)) + " · " + sc.layers.map(function (l) { return l.name; }).join(", ") + (st.hold ? " · held" : "") : "–";

    // looks, colour, energy, speed
    Array.prototype.forEach.call($("looks").children, function (b) {
      on(b, st.look === b.getAttribute("data-look"));
      b.disabled = !E;
    });
    Array.prototype.forEach.call($("colours").children, function (b) { on(b, (st.color || "") === b.getAttribute("data-hex")); });
    Array.prototype.forEach.call($("energy").children, function (b) { on(b, st.energy === b.getAttribute("data-energy")); });
    Array.prototype.forEach.call($("speed").children, function (b) { on(b, String(st.speed) === b.getAttribute("data-speed") || st.speed === 1 && b.getAttribute("data-speed") === "1"); });

    $("tap").textContent = st.tap_bpm ? "Tap · " + Math.round(st.tap_bpm) : "Tap";
    on($("tap"), !!st.tap_bpm);
    $("tapclear").disabled = !st.tap_bpm;

    // faders
    (S.groups || []).forEach(function (g) {
      var f = faders[g.name]; if (!f) return;
      if (!f.dragging && Date.now() - f.sentAt > 300) setFader(f, st.groups && st.groups[g.name] != null ? st.groups[g.name] : 1);
      f.meter.style.height = Math.round(g.level * 100) + "%";
      on(f.flash, (st.flash_groups || []).indexOf(g.name) >= 0);
    });
    var gm = faders.__gm;
    if (gm) {
      if (!gm.dragging && Date.now() - gm.sentAt > 300) setFader(gm, S.master);
      var all = S.fixtures.reduce(function (a, f) { return Math.max(a, f.level); }, 0);
      gm.meter.style.height = Math.round(all * 100) + "%";
    }
    on($("blackout"), st.blackout, "is-danger");
    renderXY(st);

    // perform
    on($("flash"), st.flash); on($("strobe"), st.strobe); on($("holdlook"), st.hold);
    ["flash", "strobe", "holdlook", "next"].forEach(function (id) { $(id).disabled = !E; });
    var safety = E && E.safety;
    $("strobesub").textContent = safety && safety.resting ? "Resting" : "Hold";

    // fog and lasers
    var fog = E && E.fog, hasFog = S.hazards && S.hazards.fog;
    $("fogarm").disabled = !hasFog || !E;
    on($("fogarm"), st.fog, "is-armed");
    $("fognow").disabled = !hasFog || !st.fog;
    on($("fognow"), fog && fog.on, "is-live");
    $("fogmeter").hidden = !hasFog || !st.fog;
    if (fog) $("fogmeter").firstChild.style.width = Math.min(100, fog.used_s / fog.hour_cap_s * 100) + "%";
    $("fogstat").textContent = !hasFog ? "No fogger patched" : !st.fog ? "Off" :
      fog.on ? "Fogging" : fog.cooldown_s > 0 ? "Cooling " + Math.ceil(fog.cooldown_s) + " s" :
      "Armed · bursts on drops · " + Math.round(fog.used_s) + " of " + Math.round(fog.hour_cap_s) + " s this hour";
    $("fogstat").classList.toggle("armed", !!st.fog);
    var hasHaze = S.hazards && S.hazards.haze;
    ["hazeon", "hazedn", "hazeup"].forEach(function (id) { $(id).disabled = !hasHaze || !E; });
    on($("hazeon"), st.haze, "is-armed");
    $("hazestat").textContent = !hasHaze ? "No hazer patched" : !st.haze ? "Off · level " + Math.round(st.haze_level * 100) + "%" :
      "Steady haze · level " + Math.round(st.haze_level * 100) + "%";
    $("hazestat").classList.toggle("armed", !!st.haze);
    var las = E && E.laser, hasLaser = S.hazards && S.hazards.laser;
    $("laserarm").disabled = !hasLaser || !E;
    on($("laserarm"), st.laser, "is-armed");
    $("laserarm").textContent = st.laser ? "Disarm" : "Arm";
    $("laserstat").textContent = !hasLaser ? "No laser patched" : !st.laser ? "Off" :
      (las.on ? "Running now · " : "Armed · drops only · ") + Math.round(las.left_s / 60) + " min left";
    $("laserstat").classList.toggle("armed", !!st.laser);
    if (!hasLaser || st.laser) $("laserconfirm").hidden = true;

    setRemoteLocked(!!S.remote_locked);

    // kill
    on(killBtn, S.killed, "is-danger"); on(killBtn, S.killed, "is-blink");
    $("killlg").textContent = S.killed ? "Killed" : "Kill";
    $("killbanner").hidden = !S.killed;
  }
  function renderPhrases(m) {
    var box = $("phr"), head = $("playhead");
    var ph = m && m.playing && m.phrases ? m.phrases : [];
    var key = ph.map(function (p) { return p[0] + p[1]; }).join(",");
    if (key !== phrKey) {
      phrKey = key;
      Array.prototype.slice.call(box.querySelectorAll("span")).forEach(function (s) { s.remove(); });
      var total = ph.length ? ph[ph.length - 1][1] + ph[ph.length - 1][2] - ph[0][1] : 0;
      ph.forEach(function (p) {
        var s = el("span"); s.style.flex = "0 0 " + (p[2] / total * 100) + "%"; s.style.background = SECTION_SHADE[p[0]] || "var(--bw-bg-light)";
        box.insertBefore(s, head);
      });
    }
    if (!ph.length) { head.style.display = "none"; return; }
    var t0 = ph[0][1], t1 = ph[ph.length - 1][1] + ph[ph.length - 1][2];
    head.style.display = "";
    head.style.left = Math.max(0, Math.min(100, (m.beat - t0) / (t1 - t0) * 100)) + "%";
  }

  // keep the iPad awake while the console is open
  var wakeLock = null;
  function keepScreenOn() {
    if (!navigator.wakeLock || document.visibilityState !== "visible" || wakeLock) return;
    navigator.wakeLock.request("screen").then(function (l) { wakeLock = l; l.addEventListener("release", function () { wakeLock = null; }); }).catch(function () {});
  }
  document.addEventListener("pointerdown", keepScreenOn, {passive: true});
  window.addEventListener("resize", function () { Object.keys(faders).forEach(function (k) { setFader(faders[k], faders[k].value); }); });

  connect();
})();
