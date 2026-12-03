/* SPDX-License-Identifier: GPL-3.0-or-later */
// Beatwash first-run setup wizard (#setup on the control page). Plain JS, no build step.
// Six steps: music, output, fixtures, place, test, save. Every step can be skipped, and the
// whole wizard can be skipped. The server keeps where you are (beatwash/setup.py), so a
// reload carries on from the same step. Kill stays on the bar at the bottom throughout.
(function () {
  "use strict";
  var root = document.getElementById("v-setup");
  if (!root) return;
  var BW = window.Beatwash;
  var TITLES = {welcome: "Music", output: "Output", fixtures: "Fixtures", place: "Place", test: "Test", save: "Save"};
  var HEAD = {
    welcome: ["Where does the music come from?", "Beatwash follows the track, the beat grid and the phrases. Pick what you'll play from; you can change it on Live later."],
    output: ["How do the lights connect?", "Pick the DMX cable or the network node. No hardware yet? The simulator shows the show on screen."],
    fixtures: ["What lights do you have?", "Search the library, set how many, and Beatwash gives each one an address. Set the same addresses on the fixtures."],
    place: ["Where are they in the room?", "Drag each fixture to where it really hangs or stands. Chases and waves follow this left-to-right order."],
    test: ["Does it look right?", "Flash each fixture to find it, then run the colour sweep and the chase. The chase should run left to right across the room."],
    save: ["Save this rig", "Saved as a venue, so you can load the whole rig again in one go. Then the lights follow the music on Live."]
  };
  var W = {flow: null, detect: null, choice: {}, items: [], plan: null, planSeq: 0, planTimer: 0,
           start: 1, universe: 1, replace: true, lib: [], libSeq: 0, libTimer: 0, offOpen: false, busy: false};

  function el(tag, attrs, text) {
    var e = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (k) {
      if (k === "class") e.className = attrs[k]; else e.setAttribute(k, attrs[k]);
    });
    if (text != null) e.textContent = text;
    return e;
  }
  function key(label, sub, cls) {
    var b = el("button", {"class": "bw-key " + (cls || ""), type: "button"}, label);
    if (sub) b.appendChild(el("small", null, sub));
    return b;
  }
  function api(method, path, body) {
    return fetch(path, {method: method, headers: {"Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)})
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { j._status = r.status; return j; }); });
  }
  function say(text, tone) {
    var b = document.getElementById("sw-msg");
    b.hidden = !text;
    b.textContent = text || "";
    b.classList.toggle("red", tone === "red");
    b.classList.toggle("green", tone === "green");
  }

  // ------------------------------------------------------------------ frame
  function build() {
    root.textContent = "";
    var sec = el("section", {"class": "sw bw-screen", "aria-label": "Set up Beatwash"});
    var top = el("div", {"class": "sw-top"});
    top.appendChild(el("h1", {"class": "bw-titlebar"}, "Set up Beatwash"));
    var skipAll = key("Skip setup", null, "lo small");
    skipAll.id = "sw-skipall";
    skipAll.onclick = function () { move({action: "skip_all"}).then(function () { location.hash = "#live"; }); };
    top.appendChild(skipAll);
    var steps = el("ol", {"class": "sw-steps", "aria-label": "Steps"});
    steps.id = "sw-steps";
    var head = el("div", {"class": "sw-head"});
    head.append(el("h2", {id: "sw-h"}), el("p", {id: "sw-p", "class": "bw-caption"}));
    var msg = el("p", {id: "sw-msg", "class": "bw-banner", role: "status", "aria-live": "polite"});
    msg.hidden = true;
    var body = el("div", {id: "sw-body", "class": "sw-body"});
    var nav = el("div", {"class": "sw-nav"});
    var back = key("Back", null, "lo"); back.id = "sw-back";
    var skip = key("Skip this step", null, "lo"); skip.id = "sw-skip";
    var next = key("Next"); next.id = "sw-next";
    nav.append(back, el("span", {"class": "sw-sp"}), skip, next);
    sec.append(top, steps, head, msg, body, nav);
    root.appendChild(sec);
    back.onclick = function () { move({action: "back"}); };
    skip.onclick = function () { move({action: "skip"}).then(function (f) { if (f && f.done) location.hash = "#live"; }); };
    next.onclick = onNext;
  }

  function render() {
    var f = W.flow; if (!f) return;
    var steps = document.getElementById("sw-steps"); steps.textContent = "";
    f.steps.forEach(function (s, i) {
      var li = el("li");
      var b = key((i + 1) + " " + TITLES[s], null, "small");
      if (s === f.step) b.setAttribute("aria-current", "step");
      b.classList.toggle("is-on", s === f.step);
      b.onclick = function () { move({action: "goto", step: s}); };
      li.appendChild(b); steps.appendChild(li);
    });
    document.getElementById("sw-h").textContent = HEAD[f.step][0];
    document.getElementById("sw-p").textContent = HEAD[f.step][1];
    document.getElementById("sw-back").disabled = f.index === 0;
    var next = document.getElementById("sw-next");
    next.textContent = f.step === "save" ? "Save and go live" : "Next";
    say("");
    if (window.BeatwashStage && f.step !== "place" && f.step !== "test") window.BeatwashStage.unmount();
    var body = document.getElementById("sw-body"); body.textContent = "";
    ({welcome: stepMusic, output: stepOutput, fixtures: stepFixtures, place: stepPlace, test: stepTest, save: stepSave})[f.step](body);
  }

  function move(body) {
    return api("POST", "/api/setup", body).then(function (r) {
      if (r._status !== 200) { say(r.detail || "That didn't work.", "red"); return null; }
      var changed = !W.flow || W.flow.step !== r.step;
      W.flow = r;
      if (changed) { W.offOpen = false; render(); }
      return r;
    });
  }

  function onNext() {
    if (W.busy) return;
    var step = W.flow.step;
    var act = {welcome: applyMusic, output: applyOutput, fixtures: applyFixtures, save: applySave}[step];
    W.busy = true;
    Promise.resolve(act ? act() : {}).then(function (choice) {
      if (choice === false) return null;
      if (step === "save") return null;
      return move({action: "next", choice: choice || W.choice[step] || null});
    }).finally(function () { W.busy = false; });
  }

  function detect() {
    return api("GET", "/api/setup/detect").then(function (d) { W.detect = d; return d; });
  }

  // ------------------------------------------------------------------ 1. music
  function stepMusic(body) {
    var list = el("div", {"class": "sw-choices"});
    body.appendChild(list);
    var notice = el("div", {"class": "bw-banner sw-notice"}); notice.hidden = true;
    body.appendChild(notice);
    function draw() {
      list.textContent = "";
      var music = (W.detect && W.detect.music) || [];
      var pick = (W.choice.welcome || {}).music;
      if (!pick) {
        var found = music.filter(function (m) { return m.found && !m.opt_in; })[0];
        if (found) { pick = found.key; W.choice.welcome = {music: pick}; }
      }
      music.forEach(function (m) {
        var b = key(m.label, m.found ? "Found" : (m.present ? m.status || "Not seen yet" : m.status), "side");
        b.classList.toggle("is-active", !!m.found);
        b.setAttribute("aria-pressed", String(pick === m.key));
        b.disabled = !m.present;
        b.title = m.detail;
        b.onclick = function () { W.choice.welcome = {music: m.key, accept: false}; draw(); };
        list.appendChild(b);
      });
      var rb = music.filter(function (m) { return m.key === "rekordbox"; })[0];
      notice.hidden = !(rb && pick === "rekordbox");
      if (!notice.hidden) {
        notice.textContent = "";
        notice.append(el("b", null, "Before Beatwash reads rekordbox"), el("span", null, rb.notice));
        var ok = key("I understand, use it", null, "small");
        ok.setAttribute("aria-pressed", String(!!W.choice.welcome.accept));
        ok.onclick = function () { W.choice.welcome.accept = !W.choice.welcome.accept; draw(); };
        notice.appendChild(ok);
      }
    }
    var again = key("Look again", null, "lo small");
    again.onclick = function () { detect().then(draw); };
    body.appendChild(again);
    if (W.detect) draw();
    detect().then(draw);
  }
  function applyMusic() {
    var c = W.choice.welcome;
    if (!c || !c.music) return {};
    if (c.music === "rekordbox" && !c.accept) { say("Read the rekordbox notice and accept it first, or pick another source.", "red"); return false; }
    return api("POST", "/api/setup/music", {source: c.music, accept_notice: !!c.accept}).then(function (r) {
      if (r._status !== 200) { say(r.detail, "red"); return false; }
      return {music: c.music};
    });
  }

  // ------------------------------------------------------------------ 2. output
  function stepOutput(body) {
    var list = el("div", {"class": "sw-choices"});
    var extra = el("div", {"class": "sw-row"});
    body.append(list, extra);
    function pick(c) { W.choice.output = c; draw(); }
    function same(c) { var o = W.choice.output || {}; return o.kind === c.kind && (o.port || "") === (c.port || "") && (o.host || "") === (c.host || ""); }
    function opt(label, sub, c, found) {
      var b = key(label, sub, "side");
      b.classList.toggle("is-active", !!found);
      b.setAttribute("aria-pressed", String(same(c)));
      b.onclick = function () { pick(c); };
      list.appendChild(b);
    }
    function draw() {
      list.textContent = ""; extra.textContent = "";
      var o = (W.detect && W.detect.outputs) || {cables: [], nodes: []};
      if (!W.choice.output) {
        if (o.cables.length) W.choice.output = {kind: "usb-dmx", port: o.cables[0].device};
        else if (o.nodes.length) W.choice.output = {kind: "art-net", host: o.nodes[0].host, target: 0};
      }
      o.cables.forEach(function (p) { opt("USB DMX cable", p.device + " found", {kind: "usb-dmx", port: p.device}, true); });
      if (!o.cables.length) opt("USB DMX cable", "None plugged in. Auto finds it later", {kind: "usb-dmx", port: ""}, false);
      o.nodes.forEach(function (n) { opt("Art-Net " + (n.name || "node"), n.host + " found", {kind: "art-net", host: n.host, target: (n.universes[0] || 0)}, true); });
      opt("Art-Net node", "Type its address", {kind: "art-net", host: "", target: 0, typed: true}, false);
      opt("sACN", "Multicast, universe 1", {kind: "sacn", host: "", target: 1}, false);
      opt("No hardware", "Use the simulator", {kind: "sim"}, false);
      var c = W.choice.output || {};
      if (c.kind === "art-net" && c.typed) {
        var host = el("input", {"class": "bw-input", placeholder: "Node address, e.g. 192.168.1.50", "aria-label": "Art-Net node address", inputmode: "decimal"});
        host.value = c.hostTyped || "";
        host.oninput = function () { c.hostTyped = host.value.trim(); };
        extra.appendChild(host);
      }
      if (o.discovery_error) extra.appendChild(el("span", {"class": "bw-caption"}, "Network search: " + o.discovery_error));
    }
    var again = key("Look again", "Cables and nodes", "lo small");
    again.onclick = function () { detect().then(function () { setTimeout(function () { detect().then(draw); }, 1500); draw(); }); };
    body.appendChild(again);
    if (W.detect) draw();
    detect().then(function () { draw(); setTimeout(function () { if (W.flow.step === "output") detect().then(draw); }, 1500); });
  }
  function applyOutput() {
    var c = W.choice.output;
    if (!c) return {};
    var body = {kind: c.kind, port: c.port, host: c.typed ? c.hostTyped : c.host, target: c.target};
    return api("POST", "/api/setup/output", body).then(function (r) {
      if (r._status !== 200) { say(r.detail, "red"); return false; }
      return {kind: c.kind};
    });
  }

  // ------------------------------------------------------------------ 3. fixtures
  function builtins() {
    var st = BW.state(); if (!st) return [];
    return st.profiles.filter(function (p) { return !p.hazard; }).map(function (p) {
      return {profile: p.key, label: p.name, maker: p.manufacturer, modes: p.modes.map(function (m) { return {name: m.name, channels: m.channels.length}; })};
    });
  }
  function stepFixtures(body) {
    var cols = el("div", {"class": "sw-cols"});
    var left = el("div", {"class": "sw-col"}), right = el("div", {"class": "sw-col"});
    cols.append(left, right); body.appendChild(cols);

    left.appendChild(el("p", {"class": "bw-bracket"}, "Fixture library"));
    var q = el("input", {"class": "bw-input", type: "search", placeholder: "Maker, model or channels, e.g. SlimPAR 7ch", "aria-label": "Search fixtures", autocomplete: "off"});
    var res = el("ul", {"class": "bw-list sw-lib", role: "listbox", "aria-label": "Fixtures"});
    left.append(q, res);

    right.appendChild(el("p", {"class": "bw-bracket"}, "Your rig"));
    var mode = el("div", {"class": "sw-row"});
    var rep = key("New rig", null, "small"), add = key("Add to this rig", null, "small");
    rep.onclick = function () { W.replace = true; drawMode(); replan(); };
    add.onclick = function () { W.replace = false; drawMode(); replan(); };
    function drawMode() { rep.setAttribute("aria-pressed", String(W.replace)); add.setAttribute("aria-pressed", String(!W.replace)); }
    drawMode();
    var start = el("label", {"class": "sw-field"}); start.append(el("span", {"class": "bw-caption"}, "Start address"));
    var sIn = el("input", {"class": "bw-input", type: "number", min: "1", max: "512", value: String(W.start)}); start.appendChild(sIn);
    var uni = el("label", {"class": "sw-field"}); uni.append(el("span", {"class": "bw-caption"}, "Universe"));
    var uIn = el("input", {"class": "bw-input", type: "number", min: "1", value: String(W.universe)}); uni.appendChild(uIn);
    sIn.oninput = function () { W.start = parseInt(sIn.value, 10) || 1; replan(); };
    uIn.oninput = function () { W.universe = parseInt(uIn.value, 10) || 1; replan(); };
    mode.append(rep, add, start, uni);
    right.appendChild(mode);
    var table = el("table", {"class": "bw-table sw-rig"});
    table.innerHTML = "<thead><tr><th>Fixture</th><th>Mode</th><th>How many</th><th>Address</th><th></th></tr></thead>";
    var tb = el("tbody"); table.appendChild(tb);
    var tw = el("div", {"class": "sw-tablewrap"}); tw.appendChild(table);
    right.appendChild(tw);
    var empty = el("p", {"class": "bw-caption"}, "Nothing yet. Pick fixtures from the library.");
    right.appendChild(empty);
    var map = el("div", {"class": "sw-map"});
    right.appendChild(map);

    function drawLib() {
      res.textContent = "";
      W.lib.slice(0, 40).forEach(function (r) {
        var li = el("li", {role: "option", tabindex: "0"});
        li.append(el("span", null, (r.maker && r.label.toLowerCase().indexOf(r.maker.toLowerCase()) !== 0 && r.maker.toLowerCase() !== "generic" ? r.maker + " " : "") + r.label));
        li.appendChild(el("small", null, r.modes.map(function (m) { return m.channels + "ch"; }).join(" · ")));
        li.onclick = li.onkeydown = function (e) {
          if (e.type === "keydown" && e.key !== "Enter" && e.key !== " ") return;
          if (e.type === "keydown") e.preventDefault();
          W.items.push({profile: r.profile || "", catalog: r.catalog || "", label: r.label, modes: r.modes,
                        mode: r.modes[0] ? r.modes[0].name : "", count: 1, address: ""});
          drawRig(); replan();
        };
        res.appendChild(li);
      });
      if (!W.lib.length) res.appendChild(el("li", {"aria-disabled": "true"}, "No match. Try the maker's name or a channel count."));
    }
    function search() {
      var text = q.value.trim(), seq = ++W.libSeq;
      var local = builtins().filter(function (b) { return !text || (b.maker + " " + b.label).toLowerCase().indexOf(text.toLowerCase()) >= 0; });
      if (!text) { W.lib = local; drawLib(); return; }
      api("GET", "/api/catalog?limit=40&q=" + encodeURIComponent(text)).then(function (r) {
        if (seq !== W.libSeq) return;
        var cat = (r.results || []).filter(function (x) { return !x.hazard; }).map(function (x) {
          return {catalog: x.id, label: x.name, maker: x.manufacturer,
                  modes: x.modes.map(function (m) { return {name: m.name, channels: m.channels}; })};
        });
        W.lib = local.concat(cat); drawLib();
      });
    }
    q.oninput = function () { clearTimeout(W.libTimer); W.libTimer = setTimeout(search, 180); };

    function drawRig() {
      tb.textContent = "";
      empty.hidden = W.items.length > 0;
      table.hidden = !W.items.length;
      W.items.forEach(function (it, i) {
        var tr = el("tr");
        tr.appendChild(el("td", null, it.label));
        var ms = el("select", {"class": "bw-select", "aria-label": "Mode"});
        it.modes.forEach(function (m) { var o = el("option", {value: m.name}, m.name + " (" + m.channels + "ch)"); ms.appendChild(o); });
        ms.value = it.mode;
        ms.onchange = function () { it.mode = ms.value; replan(); };
        var n = el("input", {"class": "bw-input sw-num", type: "number", min: "1", max: "64", value: String(it.count), "aria-label": "How many"});
        n.oninput = function () { it.count = Math.max(1, Math.min(64, parseInt(n.value, 10) || 1)); replan(); };
        var a = el("input", {"class": "bw-input sw-num", type: "number", min: "1", max: "512", placeholder: "Auto", value: it.address || "", "aria-label": "First address"});
        a.oninput = function () { it.address = a.value ? parseInt(a.value, 10) : ""; replan(); };
        var x = key("Remove", null, "lo small");
        x.onclick = function () { W.items.splice(i, 1); drawRig(); replan(); };
        [ms, n, a, x].forEach(function (c) { var td = el("td"); td.appendChild(c); tr.appendChild(td); });
        tr.dataset.i = i;
        tb.appendChild(tr);
      });
    }
    function drawPlan() {
      map.textContent = "";
      var p = W.plan; if (!p || !W.items.length) return;
      Object.keys(p.map).sort(function (a, b) { return a - b; }).forEach(function (u) {
        var owner = new Array(513);
        p.map[u].forEach(function (r, k) {
          for (var c = r.start; c <= Math.min(512, r.end); c++) {
            owner[c] = owner[c] ? "clash" : {r: r, k: k};
          }
        });
        map.appendChild(el("p", {"class": "bw-caption"}, "Universe " + u + ": " + p.map[u].map(function (r) { return r.name + " " + r.start + "-" + r.end; }).join(", ")));
        var grid = el("div", {"class": "uni sw-uni", "aria-hidden": "true"});
        for (var c = 1; c <= 512; c++) {
          var i = el("i"), o = owner[c];
          if (o === "clash") { i.className = "is-clash"; i.title = "Channel " + c + ": overlap"; }
          else if (o) { i.className = o.r.new ? (o.k % 2 ? "is-new2" : "is-new") : "is-old"; i.title = "Channel " + c + ": " + o.r.name; }
          grid.appendChild(i);
        }
        map.appendChild(grid);
      });
      var lg = el("div", {"class": "legend"});
      [["New fixtures", "var(--bw-selection)"], ["Already in the rig", "var(--bw-bg-lighter)"], ["Overlap", "var(--bw-red)"]].forEach(function (x) {
        var s = el("span", null, x[0]); s.style.setProperty("--c", x[1]); lg.appendChild(s);
      });
      map.appendChild(lg);
      if (p.overlaps.length) {
        var warn = el("div", {"class": "bw-banner red"});
        warn.append(el("b", null, p.overlaps.length === 1 ? "One overlap to fix" : p.overlaps.length + " overlaps to fix"));
        p.overlaps.slice(0, 6).forEach(function (o) { warn.appendChild(el("span", null, o.message)); });
        map.appendChild(warn);
      }
    }
    drawRig(); drawPlan(); search();
    // The page can open on this step before the show state has loaded: list the library again once it has.
    if (!BW.state()) BW.onLoad(function () { if (body.isConnected && !q.value.trim()) search(); });
    W.redrawPlan = drawPlan;
  }
  function lineItems() {
    return W.items.map(function (it) {
      var o = {mode: it.mode, count: it.count};
      if (it.profile) o.profile = it.profile; else o.catalog = it.catalog;
      if (it.address) o.address = it.address;
      return o;
    });
  }
  function replan() {
    clearTimeout(W.planTimer);
    W.planTimer = setTimeout(function () {
      if (!W.items.length) { W.plan = null; if (W.redrawPlan) W.redrawPlan(); return; }
      var seq = ++W.planSeq;
      api("POST", "/api/setup/plan", {items: lineItems(), start: W.start, universe: W.universe, replace: W.replace}).then(function (r) {
        if (seq !== W.planSeq) return;
        if (r._status !== 200) { say(r.detail || "Couldn't work out addresses.", "red"); return; }
        say("");
        W.plan = r;
        if (W.redrawPlan && W.flow.step === "fixtures") W.redrawPlan();
      });
    }, 150);
  }
  function applyFixtures() {
    if (!W.items.length) {
      say("Add your fixtures first, or skip this step to keep the rig you have.", "red");
      return false;
    }
    return api("POST", "/api/setup/fixtures", {items: lineItems(), start: W.start, universe: W.universe, replace: W.replace}).then(function (r) {
      if (r._status === 422) {
        say((r.overlaps || r.issues || []).map(function (o) { return o.message; }).join(" ") || "Those addresses overlap.", "red");
        return false;
      }
      if (r._status !== 200) { say(r.detail || "That didn't work.", "red"); return false; }
      if (BW.refresh) BW.refresh();
      return {fixtures: W.items.reduce(function (n, it) { return n + it.count; }, 0)};
    });
  }

  // ------------------------------------------------------------------ 4. place
  function stepPlace(body) {
    var box = el("div", {"class": "sw-stage"});
    body.appendChild(box);
    body.appendChild(el("p", {"class": "bw-caption"}, "Positions save as you drag. You can come back to this any time on the Stage tab."));
    if (window.BeatwashStage) window.BeatwashStage.mount(box);
    else box.appendChild(el("p", {"class": "bw-caption"}, "The 3D stage needs WebGL in this browser. Place fixtures later on the Stage tab."));
  }

  // ------------------------------------------------------------------ 5. test
  function stepTest(body) {
    var cols = el("div", {"class": "sw-cols"});
    var left = el("div", {"class": "sw-col"}), right = el("div", {"class": "sw-col sw-stage"});
    cols.append(left, right); body.appendChild(cols);

    var st = BW.state();
    if (st && st.preview_only) {
      left.appendChild(el("p", {"class": "bw-banner"},
        "Preview only is on, so the real lights stay dark during these tests. Turn it off on Live to see them."));
    }
    left.appendChild(el("p", {"class": "bw-bracket"}, "Find each fixture"));
    var list = el("div", {"class": "sw-flash"});
    left.appendChild(list);
    (st ? BW.ordered() : []).forEach(function (f) {
      var b = key(f.name, "Flash", "small");
      b.setAttribute("aria-pressed", String(st.identify === f.id));
      b.onclick = function () {
        var on = BW.state().identify === f.id ? null : f.id;
        BW.identify(on).then(function () {
          list.querySelectorAll("button").forEach(function (x) { x.setAttribute("aria-pressed", "false"); });
          b.setAttribute("aria-pressed", String(!!on));
        });
      };
      list.appendChild(b);
    });

    left.appendChild(el("p", {"class": "bw-bracket"}, "Run a test"));
    var tests = el("div", {"class": "sw-row"});
    var sweep = key("Colour sweep"), chase = key("Chase", "Left to right"), stop = key("Stop", null, "lo");
    function setTest(mode) {
      api("POST", "/api/setup/test", {mode: mode}).then(function (r) {
        if (r._status !== 200) { say(r.detail, "red"); return; }
        sweep.setAttribute("aria-pressed", String(r.test === "sweep"));
        chase.setAttribute("aria-pressed", String(r.test === "chase"));
      });
    }
    sweep.onclick = function () { setTest(sweep.getAttribute("aria-pressed") === "true" ? "off" : "sweep"); };
    chase.onclick = function () { setTest(chase.getAttribute("aria-pressed") === "true" ? "off" : "chase"); };
    stop.onclick = function () { setTest("off"); };
    tests.append(sweep, chase, stop);
    left.appendChild(tests);

    left.appendChild(el("p", {"class": "bw-bracket"}, "How did it look?"));
    var verdict = el("div", {"class": "sw-row"});
    var good = key("Looks right"), off = key("Something's off", null, "lo");
    good.onclick = function () { setTest("off"); move({action: "next", choice: {looks_right: true}}); };
    off.onclick = function () { W.offOpen = !W.offOpen; drawOff(); };
    verdict.append(good, off);
    left.appendChild(verdict);
    var fix = el("div", {"class": "bw-panel sw-off"});
    left.appendChild(fix);
    function drawOff() {
      fix.hidden = !W.offOpen;
      off.setAttribute("aria-pressed", String(W.offOpen));
      fix.textContent = "";
      if (!W.offOpen) return;
      fix.appendChild(el("h3", null, "What's wrong?"));
      [["No light at all", "Check the cable or node", "output"],
       ["Wrong fixture lights, or wrong colours", "Check addresses and modes", "fixtures"],
       ["The chase jumps around", "Fix the left-to-right order", "place"],
       ["No music detected", "Pick another music source", "welcome"]].forEach(function (x) {
        var b = key(x[0], x[1], "small");
        b.onclick = function () { setTest("off"); move({action: "goto", step: x[2]}); };
        fix.appendChild(b);
      });
    }
    drawOff();
    if (window.BeatwashStage) window.BeatwashStage.mount(right);
    api("GET", "/api/setup").then(function (r) {
      sweep.setAttribute("aria-pressed", String(r.test === "sweep"));
      chase.setAttribute("aria-pressed", String(r.test === "chase"));
    });
  }

  // ------------------------------------------------------------------ 6. save
  function stepSave(body) {
    var f = el("label", {"class": "sw-field sw-name"});
    f.append(el("span", {"class": "bw-caption"}, "Venue name"));
    var name = el("input", {"class": "bw-input", id: "sw-name", maxlength: "60", autocomplete: "off", placeholder: "e.g. The Basement"});
    name.value = (W.choice.save && W.choice.save.name) || "";
    name.oninput = function () { W.choice.save = {name: name.value}; };
    f.appendChild(name);
    body.appendChild(f);
    var st = BW.state();
    var n = st ? st.show.fixtures.length : 0;
    var sum = el("div", {"class": "sw-readouts"});
    [[n, "Fixtures"], [st ? st.issues.length : 0, "Patch problems"]].forEach(function (x) {
      var r = el("div", {"class": "bw-readout panel"}); r.append(el("b", null, String(x[0])), el("small", null, x[1])); sum.appendChild(r);
    });
    body.appendChild(sum);
    body.appendChild(el("p", {"class": "bw-caption"}, "Fog and laser arming are never saved. Arm them on Live when you need them."));
  }
  function applySave() {
    var nameIn = document.getElementById("sw-name");
    var name = nameIn ? nameIn.value.trim() : "";
    return api("POST", "/api/setup/finish", {name: name}).then(function (r) {
      if (r._status !== 200) { say(r.detail || "Couldn't save the venue.", "red"); return false; }
      W.flow = r;
      if (BW.refresh) BW.refresh();
      location.hash = "#live";
      return false;
    });
  }

  // ------------------------------------------------------------------ show / hide
  var built = false;
  function onView() {
    var on = (location.hash || "").slice(1) === "setup";
    if (!on) {
      if (built && window.BeatwashStage) window.BeatwashStage.unmount();
      if (built && W.flow && W.flow.test) api("POST", "/api/setup/test", {mode: "off"});
      return;
    }
    if (!built) { build(); built = true; }
    api("GET", "/api/setup").then(function (r) { W.flow = r; render(); });
  }
  addEventListener("hashchange", onView);

  // First launch: open by itself. Re-run from Live with the "Run setup again" key.
  window.BeatwashSetup = {
    rerun: function () { return api("POST", "/api/setup", {action: "restart"}).then(function () { location.hash = "#setup"; }); }
  };
  var rerun = document.getElementById("rerunsetup");
  if (rerun) rerun.onclick = function () { window.BeatwashSetup.rerun(); };
  api("GET", "/api/setup").then(function (r) {
    if (r._status !== 200) { if (rerun) rerun.hidden = true; return; }
    W.flow = r;
    if (r.first_run && (!location.hash || location.hash === "#live")) location.hash = "#setup";
    else onView();
  });
})();
