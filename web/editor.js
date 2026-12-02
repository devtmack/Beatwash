/* SPDX-License-Identifier: GPL-3.0-or-later */
// Beatwash effect editor ("Your effects" on the Effects tab). Plain JS, no build step.
// An effect is a stack of layers: a base type (chase, wave, pulse, strobe...) with speed in
// beats, a direction along the stage, colours, a fixture group and a few shaping settings.
// Tags tell the engine which sections and track intensities it suits. Preview runs it on
// the 3D stage and the real output through the engine (beatwash/engine/user_effects.py),
// so the strobe budget, flash cap, Kill, blackout and master all apply.
(function () {
  "use strict";
  var host = document.getElementById("v-effects");
  if (!host) return;

  var SPEEDS = [0.25, 0.5, 1, 2, 4, 8, 16, 32];
  var STROBE_SPEEDS = [0.125, 0.25, 0.5, 1, 2];
  var DIR_NAMES = {left_to_right: "Left to right", right_to_left: "Right to left", center_out: "Centre out",
                   outside_in: "Outside in", ping_pong: "Ping-pong", random: "Random"};
  var SECTION_NAMES = {intro: "Intro", groove: "Groove", build: "Build", drop: "Drop", "break": "Break", outro: "Outro"};
  var CURVE_NAMES = {linear: "Linear", smooth: "Smooth", sharp: "Sharp"};
  var SOURCE_NAMES = {look: "From the look", white: "White", custom: "My colours"};
  var MODE_NAMES = {solid: "Solid", cycle: "Cycle", spread: "Spread", gradient: "Gradient"};
  var RENEW_MS = 15000;
  var E = {meta: null, effects: [], sel: null, draft: null, dirty: false, previewing: false,
           renew: 0, pushTimer: 0, mounted: false};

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
  function clone(x) { return JSON.parse(JSON.stringify(x)); }
  function beats(b) {
    if (b >= 4 && b % 4 === 0) return (b / 4) + (b > 4 ? " bars" : " bar");
    if (b === 1) return "1 beat";
    return b > 1 ? b + " beats" : "1/" + Math.round(1 / b) + " beat";
  }
  function strobeSpeed(b) { return b <= 1 ? Math.round(1 / b) + " per beat" : "Every " + b + " beats"; }
  function say(text, tone) {
    var b = document.getElementById("fxe-msg");
    if (!b) return;
    b.hidden = !text;
    b.textContent = text || "";
    b.classList.toggle("red", tone === "red");
    b.classList.toggle("green", tone === "green");
  }
  function detail(r) {
    var d = r && r.detail;
    return typeof d === "string" ? d : "That didn't work";
  }

  // ------------------------------------------------------------------ frame
  var sec = el("section", {"class": "fxe bw-screen", "aria-label": "Your effects", id: "myfx"});
  host.insertBefore(sec, host.firstChild);

  function newEffect() {
    var ly = clone(E.meta.default_layer);
    return {id: "", name: "New effect", scope: "global", auto: true, layers: [ly],
            tags: {sections: ["groove"], intensity: [0, 1]}};
  }

  function build() {
    sec.textContent = "";
    var top = el("div", {"class": "fxe-top"});
    top.appendChild(el("h2", {"class": "bw-titlebar"}, "Your effects"));
    var add = key("New effect", null, "small");
    add.onclick = function () { pick(null, newEffect()); };
    var imp = key("Import", null, "small lo");
    var file = el("input", {type: "file", accept: ".json,application/json", hidden: ""});
    imp.onclick = function () { file.click(); };
    file.onchange = function () { importFile(file.files[0]); file.value = ""; };
    var exp = key("Export all", null, "small lo");
    exp.onclick = function () { download("/api/my-effects/export", "beatwash-effects.json"); };
    top.append(add, imp, exp, file);
    sec.appendChild(top);
    var msg = el("p", {id: "fxe-msg", "class": "bw-banner", role: "status", "aria-live": "polite"});
    msg.hidden = true;
    sec.appendChild(msg);
    var cols = el("div", {"class": "fxe-cols"});
    var list = el("ul", {"class": "bw-list fxe-list", role: "listbox", "aria-label": "Your effects", id: "fxe-list"});
    var edit = el("div", {"class": "fxe-edit", id: "fxe-edit"});
    cols.append(list, edit);
    sec.appendChild(cols);
    var stage = el("div", {"class": "fxe-stage", id: "fxe-stage"});
    sec.appendChild(stage);
    renderList();
    renderEditor();
  }

  function renderList() {
    var list = document.getElementById("fxe-list");
    list.textContent = "";
    if (!E.effects.length) {
      list.appendChild(el("li", {"class": "fxe-empty"}, "Nothing yet. Press New effect, or import one."));
      return;
    }
    E.effects.forEach(function (fx) {
      var li = el("li", {role: "option", "aria-selected": String(E.sel === fx.id), tabindex: "0"});
      li.appendChild(el("span", {"class": "fxe-name"}, fx.name));
      var tags = fx.tags.sections.map(function (s) { return SECTION_NAMES[s] || s; }).join(", ");
      li.appendChild(el("small", null, (fx.scope === "venue" ? "Venue · " : "") + (fx.auto && tags ? tags : "Not picked by the engine")));
      li.onclick = function () { pick(fx.id, clone(fx)); };
      li.onkeydown = function (ev) { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); li.click(); } };
      list.appendChild(li);
    });
  }

  function pick(id, draft) {
    E.sel = id;
    E.draft = draft;
    E.dirty = !id;
    say("");
    renderList();
    renderEditor();
    if (E.previewing) pushPreview();
  }

  // ------------------------------------------------------------------ editor
  function field(label, input) {
    var f = el("label", {"class": "fxe-field"});
    f.appendChild(el("span", {"class": "bw-caption"}, label));
    f.appendChild(input);
    return f;
  }
  function select(options, value, onchange) {
    var s = el("select", {"class": "bw-select"});
    options.forEach(function (o) {
      var opt = el("option", {value: String(o[0])}, o[1]);
      if (String(o[0]) === String(value)) opt.selected = true;
      s.appendChild(opt);
    });
    s.onchange = function () { onchange(s.value); };
    return s;
  }
  function fader(value, onchange) {
    var r = el("input", {type: "range", "class": "bw-fader", min: "0", max: "100", value: String(Math.round(value * 100))});
    r.oninput = function () { onchange(r.value / 100); };
    return r;
  }
  // The places a moving head can point at, when the show has moving heads: the built-in
  // ones and the positions saved on the Stage view.
  function moverPlaces() {
    var BW = window.Beatwash, st = BW && BW.state(), profs = BW && BW.profiles();
    if (!st || !profs) return [];
    var heads = st.show.fixtures.some(function (f) { var p = profs[f.profile]; return p && p.kind === "moving_head"; });
    if (!heads) return [];
    return ["DJ", "Dance floor", "Crowd", "Ceiling"].concat((st.show.positions || []).map(function (q) { return q.name; }));
  }
  // Whether the show has any fixture that pans (moving heads, and the GigBAR's heads too).
  function anyMovers() {
    var BW = window.Beatwash, st = BW && BW.state();
    return !!st && st.show.fixtures.some(function (f) {
      var m = BW.modeOf(f);
      return m && m.channels.some(function (c) { return c.role === "pan"; });
    });
  }
  // Gobo, spin and prism settings, for the ones the patched fixtures can do.
  var BEAM = [["gobo", "Gobo", "gobo", [["open", "Open"], ["change", "New one each phrase"]]],
              ["gobo_spin", "Gobo spin", "gobo_rotation", [["still", "Still"], ["slow", "Slow"], ["fast", "Fast"]]],
              ["prism", "Prism", "prism", [["on", "In"], ["off", "Out"]]]];
  function beamRoles() {
    var BW = window.Beatwash, st = BW && BW.state(), roles = {};
    if (!st) return roles;
    st.show.fixtures.forEach(function (f) {
      var m = BW.modeOf(f);
      if (m) m.channels.forEach(function (c) { roles[c.role] = true; });
    });
    return roles;
  }
  function changed() {
    E.dirty = true;
    var d = document.getElementById("fxe-dirty");
    if (d) d.hidden = false;
    if (E.previewing) {
      clearTimeout(E.pushTimer);
      E.pushTimer = setTimeout(pushPreview, 200);
    }
  }

  function renderEditor() {
    var box = document.getElementById("fxe-edit");
    box.textContent = "";
    var d = E.draft;
    // The stage preview only shows while an effect is open: with nothing to preview it
    // would just repeat the Stage tab.
    var stage = document.getElementById("fxe-stage");
    if (stage) stage.hidden = !d;
    if (!d) {
      box.appendChild(el("p", {"class": "bw-caption"}, "Pick an effect, or make a new one."));
      return;
    }
    var bases = E.meta.bases;
    var groups = E.meta.groups || [];

    // Name, scope, engine
    var head = el("div", {"class": "fxe-row"});
    var name = el("input", {"class": "bw-input fxe-nameinput", type: "text", maxlength: "40", value: d.name, "aria-label": "Effect name"});
    name.oninput = function () { d.name = name.value; changed(); };
    head.appendChild(field("Name", name));
    var scope = el("div", {"class": "fxe-pair", role: "group", "aria-label": "Saved with"});
    [["global", "Everywhere"], ["venue", "This venue"]].forEach(function (o) {
      var b = key(o[1], null, "small");
      b.setAttribute("aria-pressed", String(d.scope === o[0]));
      b.onclick = function () {
        d.scope = o[0];
        scope.querySelectorAll("button").forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
        changed();
      };
      scope.appendChild(b);
    });
    head.appendChild(field("Saved with", scope));
    box.appendChild(head);

    // Layers
    box.appendChild(el("p", {"class": "bw-bracket"}, "Layers"));
    d.layers.forEach(function (ly, i) { box.appendChild(layerPanel(ly, i, bases, groups)); });
    var addLayer = key("Add layer", null, "small lo");
    addLayer.disabled = d.layers.length >= E.meta.max_layers;
    addLayer.onclick = function () {
      var ly = clone(E.meta.default_layer);
      ly.base = "pulse";
      d.layers.push(ly);
      changed();
      renderEditor();
    };
    box.appendChild(addLayer);

    // Moving heads: follow the music, or point at a place while this effect runs (beatwash/aim.py)
    var places = moverPlaces();
    var shapes = anyMovers() ? (E.meta.shapes || []) : [];
    if (places.length || shapes.length || d.movers) {
      var mv = el("div", {"class": "fxe-grid"});
      var opts = [["", "Follow the music"]].concat(shapes.map(function (s) { return [s.key, "Shape: " + s.name]; }),
                                                   places.map(function (n) { return [n, "Point at " + n]; }));
      if (d.movers && !opts.some(function (o) { return o[0] === d.movers; })) opts.push([d.movers, d.movers + " (not in this show)"]);
      mv.appendChild(field("Moving heads", select(opts, d.movers || "", function (v) {
        if (v) d.movers = v; else delete d.movers;
        changed();
      })));
      box.appendChild(mv);
      box.appendChild(el("p", {"class": "bw-caption"}, "A shape moves every head through it, fanned out across the row. Heads you pointed somewhere on the Stage view stay there. A saved position with two spots sweeps slowly between them."));
    }
    var roles = beamRoles();
    var beam = BEAM.filter(function (b) { return roles[b[2]] || d[b[0]]; });
    if (beam.length) {
      var bg = el("div", {"class": "fxe-grid"});
      beam.forEach(function (b) {
        bg.appendChild(field(b[1], select([["", "Follow the music"]].concat(b[3]), d[b[0]] || "", function (v) {
          if (v) d[b[0]] = v; else delete d[b[0]];
          changed();
        })));
      });
      box.appendChild(bg);
    }

    // Tags
    box.appendChild(el("p", {"class": "bw-bracket"}, "When the engine may pick it"));
    var auto = key("Engine picks it", "On Auto", "small");
    auto.setAttribute("aria-pressed", String(!!d.auto));
    auto.onclick = function () { d.auto = !d.auto; auto.setAttribute("aria-pressed", String(d.auto)); changed(); };
    var secs = el("div", {"class": "fxe-secs", role: "group", "aria-label": "Sections"});
    E.meta.sections.forEach(function (s) {
      var b = key(SECTION_NAMES[s] || s, null, "small");
      b.setAttribute("aria-pressed", String(d.tags.sections.indexOf(s) >= 0));
      b.onclick = function () {
        var at = d.tags.sections.indexOf(s);
        if (at >= 0) d.tags.sections.splice(at, 1); else d.tags.sections.push(s);
        b.setAttribute("aria-pressed", String(at < 0));
        changed();
      };
      secs.appendChild(b);
    });
    var tagrow = el("div", {"class": "fxe-row"});
    tagrow.append(auto, secs);
    box.appendChild(tagrow);
    var range = el("div", {"class": "fxe-grid"});
    var lo = fader(d.tags.intensity[0], function (v) { d.tags.intensity[0] = Math.min(v, d.tags.intensity[1]); changed(); });
    var hi = fader(d.tags.intensity[1], function (v) { d.tags.intensity[1] = Math.max(v, d.tags.intensity[0]); changed(); });
    range.append(field("Softest track", lo), field("Hardest track", hi));
    box.appendChild(range);
    box.appendChild(el("p", {"class": "bw-caption"}, "Track intensity runs from soft (left) to hard (right). Strobe layers still drop out on tracks too soft for strobes."));

    // Actions
    var acts = el("div", {"class": "fxe-row fxe-acts"});
    var pv = key("Preview", "Stage and lights", "fxe-pv");
    pv.id = "fxe-preview";
    pv.setAttribute("aria-pressed", String(E.previewing));
    pv.classList.toggle("is-live", E.previewing);
    pv.onclick = function () { setPreview(!E.previewing); };
    var save = key("Save", null, "");
    save.onclick = saveDraft;
    var dup = key("Duplicate", null, "lo small");
    dup.disabled = !E.sel;
    dup.onclick = function () { act("POST", "/api/my-effects/" + E.sel + "/duplicate", "Duplicated"); };
    var exp = key("Export", null, "lo small");
    exp.disabled = !E.sel;
    exp.onclick = function () { download("/api/my-effects/" + E.sel + "/export", E.sel + ".beatwash-effect.json"); };
    var del = key("Delete", null, "lo small is-danger");
    del.disabled = !E.sel;
    del.onclick = function () {
      if (del.dataset.sure !== "1") { del.dataset.sure = "1"; del.firstChild.textContent = "Delete for good"; return; }
      api("DELETE", "/api/my-effects/" + E.sel).then(function (r) {
        if (r._status !== 200) { say(detail(r), "red"); return; }
        E.effects = r.effects; pick(null, null); say("Deleted", "green");
      });
    };
    var dirty = el("span", {"class": "bw-caption", id: "fxe-dirty"}, "Not saved");
    dirty.hidden = !E.dirty;
    acts.append(pv, save, dup, exp, del, dirty);
    box.appendChild(acts);
  }

  function layerPanel(ly, i, bases, groups) {
    var d = E.draft;
    var meta = bases.filter(function (b) { return b.key === ly.base; })[0] || bases[0];
    var uses = meta.uses;
    var p = el("div", {"class": "bw-panel fxe-layer"});
    var h = el("div", {"class": "fxe-row fxe-layerhead"});
    h.appendChild(el("h3", null, "Layer " + (i + 1)));
    var up = key("Up", null, "lo small"), down = key("Down", null, "lo small"), rm = key("Remove", null, "lo small");
    up.disabled = i === 0;
    down.disabled = i === d.layers.length - 1;
    rm.disabled = d.layers.length === 1;
    up.onclick = function () { d.layers.splice(i - 1, 0, d.layers.splice(i, 1)[0]); changed(); renderEditor(); };
    down.onclick = function () { d.layers.splice(i + 1, 0, d.layers.splice(i, 1)[0]); changed(); renderEditor(); };
    rm.onclick = function () { d.layers.splice(i, 1); changed(); renderEditor(); };
    h.append(up, down, rm);
    p.appendChild(h);
    p.appendChild(el("p", {"class": "bw-caption"}, meta.description));

    var g = el("div", {"class": "fxe-grid"});
    g.appendChild(field("Type", select(bases.map(function (b) { return [b.key, b.name]; }), ly.base, function (v) {
      ly.base = v;
      if (v === "strobe") {
        if (STROBE_SPEEDS.indexOf(ly.speed) < 0) ly.speed = 0.25;
        if (ly.colors.source === "look") ly.colors.source = "white";
      } else if (SPEEDS.indexOf(ly.speed) < 0) ly.speed = 1;
      if (v !== "chase" && (ly.direction === "ping_pong" || ly.direction === "random")) ly.direction = "left_to_right";
      changed();
      renderEditor();
    })));
    g.appendChild(field("Fixtures", select([["", "Whole rig"]].concat(groups.map(function (x) { return [x, x]; })), ly.group, function (v) {
      ly.group = v; changed();
    })));
    if (uses.indexOf("speed") >= 0) {
      var opts = ly.base === "strobe" ? STROBE_SPEEDS.map(function (b) { return [b, strobeSpeed(b)]; })
                                     : SPEEDS.map(function (b) { return [b, beats(b)]; });
      g.appendChild(field("Speed", select(opts, ly.speed, function (v) { ly.speed = parseFloat(v); changed(); })));
    }
    if (uses.indexOf("direction") >= 0) {
      var dirs = ly.base === "chase" ? E.meta.chase_directions : E.meta.directions;
      g.appendChild(field("Direction", select(dirs.map(function (x) { return [x, DIR_NAMES[x] || x]; }), ly.direction, function (v) {
        ly.direction = v; changed();
      })));
    }
    // Shape settings most effects never need sit behind "Fine-tune", so a layer reads simply.
    var more = el("details", {"class": "bw-more"});
    more.open = !!E.fineTune;
    more.ontoggle = function () { E.fineTune = more.open; };
    more.appendChild(el("summary", null, "Fine-tune"));
    if (uses.indexOf("curve") >= 0) {
      more.appendChild(field("Curve", select(E.meta.curves.map(function (x) { return [x, CURVE_NAMES[x] || x]; }), ly.curve, function (v) {
        ly.curve = v; changed();
      })));
    }
    p.appendChild(g);

    var f = el("div", {"class": "fxe-grid"});
    [["width", "Width"], ["fade", "Fade"], ["level", "Level"], ["floor", "Floor"]].forEach(function (x) {
      if (uses.indexOf(x[0]) < 0) return;
      f.appendChild(field(x[1], fader(ly[x[0]], function (v) {
        ly[x[0]] = v;
        if (x[0] === "floor" && ly.floor > ly.level) ly.level = ly.floor;
        if (x[0] === "level" && ly.floor > ly.level) ly.floor = ly.level;
        changed();
      })));
    });
    if (f.childNodes.length) more.appendChild(f);
    if (more.childNodes.length > 1) p.appendChild(more);

    // Colours
    var c = el("div", {"class": "fxe-grid"});
    c.appendChild(field("Colours", select(E.meta.color_sources.map(function (x) { return [x, SOURCE_NAMES[x] || x]; }), ly.colors.source, function (v) {
      ly.colors.source = v;
      if (v === "custom" && !ly.colors.list.length) ly.colors.list = ["#ff2bd6", "#2bffea"];
      changed();
      renderEditor();
    })));
    if (meta.own_colors) {
      c.appendChild(el("p", {"class": "bw-caption"}, meta.own_colors));
    } else if (ly.colors.source !== "white") {
      c.appendChild(field("Colour mode", select(E.meta.color_modes.map(function (x) { return [x, MODE_NAMES[x] || x]; }), ly.colors.mode, function (v) {
        ly.colors.mode = v; changed();
      })));
    }
    p.appendChild(c);
    if (ly.colors.source === "custom") {
      var sw = el("div", {"class": "fxe-swatches", role: "group", "aria-label": "Colours"});
      ly.colors.list.forEach(function (hex, k) {
        var inp = el("input", {type: "color", "class": "bw-input fxe-swatch", value: hex, "aria-label": "Colour " + (k + 1)});
        inp.oninput = function () { ly.colors.list[k] = inp.value; changed(); };
        sw.appendChild(inp);
      });
      var plus = key("Add colour", null, "lo small");
      plus.disabled = ly.colors.list.length >= 8;
      plus.onclick = function () { ly.colors.list.push("#ffffff"); changed(); renderEditor(); };
      var minus = key("Remove last", null, "lo small");
      minus.disabled = ly.colors.list.length <= 1;
      minus.onclick = function () { ly.colors.list.pop(); changed(); renderEditor(); };
      sw.append(plus, minus);
      p.appendChild(sw);
    }
    return p;
  }

  // ------------------------------------------------------------------ actions
  function saveDraft() {
    var body = clone(E.draft);
    body.id = E.sel || "";
    api("POST", "/api/my-effects", body).then(function (r) {
      if (r._status !== 200) { say(detail(r), "red"); return; }
      E.effects = r.effects;
      E.sel = r.effect.id;
      E.draft = clone(r.effect);
      E.dirty = false;
      renderList();
      renderEditor();
      say("Saved " + r.effect.name, "green");
    });
  }
  function act(method, path, done) {
    api(method, path).then(function (r) {
      if (r._status !== 200) { say(detail(r), "red"); return; }
      E.effects = r.effects;
      if (r.effect) pick(r.effect.id, clone(r.effect));
      say(done, "green");
    });
  }
  function download(path, name) {
    fetch(path).then(function (r) { return r.blob(); }).then(function (b) {
      var a = el("a", {href: URL.createObjectURL(b), download: name});
      document.body.appendChild(a);
      a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    });
  }
  function importFile(f) {
    if (!f) return;
    f.text().then(function (t) {
      var doc;
      try { doc = JSON.parse(t); } catch (e) { say("That file isn't JSON", "red"); return; }
      api("POST", "/api/my-effects/import", doc).then(function (r) {
        if (r._status !== 200) { say(detail(r), "red"); return; }
        E.effects = r.effects;
        renderList();
        say("Imported " + r.imported.length + (r.imported.length === 1 ? " effect" : " effects"), "green");
      });
    });
  }

  // ------------------------------------------------------------------ preview
  function pushPreview() {
    if (!E.previewing || !E.draft) return;
    api("POST", "/api/my-effects/preview", {effect: E.draft}).then(function (r) {
      if (r._status !== 200) say(detail(r), "red");
    });
  }
  function setPreview(on) {
    E.previewing = on;
    clearInterval(E.renew);
    var b = document.getElementById("fxe-preview");
    if (b) { b.setAttribute("aria-pressed", String(on)); b.classList.toggle("is-live", on); }
    if (on) {
      pushPreview();
      E.renew = setInterval(pushPreview, RENEW_MS);
      say("Previewing on the stage and the lights. Kill still works.", "green");
    } else {
      api("POST", "/api/my-effects/preview", {off: true});
      say("");
    }
  }

  // ------------------------------------------------------------------ view
  function visible() { return location.hash === "#effects"; }
  function onView() {
    var stage = document.getElementById("fxe-stage");
    if (visible()) {
      if (!E.meta) load();
      if (stage && window.BeatwashStage && !E.mounted) {
        E.mounted = true;
        // After every other view has handled this hash change (and given the stage back).
        setTimeout(function () { if (visible() && E.mounted) window.BeatwashStage.mount(stage); }, 0);
      }
    } else {
      if (E.previewing) setPreview(false);
      if (E.mounted && window.BeatwashStage) { window.BeatwashStage.unmount(); }
      E.mounted = false;
    }
  }
  function load() {
    api("GET", "/api/my-effects").then(function (r) {
      if (r._status !== 200) { sec.hidden = true; return; }   // no live engine: nothing to edit
      E.meta = r;
      E.effects = r.effects;
      build();
      if (visible() && window.BeatwashStage && !E.mounted) onView();
    });
  }
  addEventListener("hashchange", onView);
  addEventListener("pagehide", function () { if (E.previewing) navigator.sendBeacon && navigator.sendBeacon("/api/my-effects/preview", new Blob([JSON.stringify({off: true})], {type: "application/json"})); });
  onView();
  // The Stage module loads after this script; mount the stage once it's there.
  var tries = 0;
  (function wait() {
    if (window.BeatwashStage) { onView(); return; }
    if (tries++ < 100) setTimeout(wait, 100);
  })();
  window.BeatwashEditor = {state: function () { return E; }};
})();
