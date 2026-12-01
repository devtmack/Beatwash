/* SPDX-License-Identifier: GPL-3.0-or-later */
// Fixture icons: one drawn body per kind of fixture (PAR, LED bar, moving head, laser, ...),
// used by the Live stage strip, the Patch list and the fixture library. The lit part of each
// icon has class "lens" and takes its color from the CSS variable --lens, so the Live page
// can paint the real output color into the drawing.
(function () {
  "use strict";
  var B = 'class="body"', L = 'class="lens"', D = 'class="dot"', K = 'class="line"';

  function circ(cx, cy, r, a) { return '<circle cx="' + cx + '" cy="' + cy + '" r="' + r + '" ' + (a || "") + "/>"; }
  function rect(x, y, w, h, rx, a) { return '<rect x="' + x + '" y="' + y + '" width="' + w + '" height="' + h + '" rx="' + (rx || 0) + '" ' + (a || "") + "/>"; }
  function path(d, a) { return '<path d="' + d + '" ' + (a || "") + "/>"; }

  function hexDots(cx, cy, r, d) {      // 7 LEDs in a hex pattern, the way a flat PAR's face looks
    var s = circ(cx, cy, d, D);
    for (var i = 0; i < 6; i++) {
      var a = Math.PI / 3 * i + Math.PI / 6;
      s += circ((cx + r * Math.cos(a)).toFixed(2), (cy + r * Math.sin(a)).toFixed(2), d, D);
    }
    return s;
  }

  var DRAW = {
    par: function () {
      return path("M9 23V41h30V23", K) + circ(9, 23, 1.6, B) + circ(39, 23, 1.6, B) + rect(20, 41, 8, 3, 1, B) +
        circ(24, 22, 14, B) + circ(24, 22, 10.5, L) + hexDots(24, 22, 6, 2.4);
    },
    bar: function () {
      var s = rect(2, 17, 44, 13, 2, B);
      for (var i = 0; i < 9; i++) s += rect((4.6 + i * 4.42).toFixed(2), 19.5, 3.4, 8, 1, L);
      return s + path("M7 30v6h-3M41 30v6h3", K);
    },
    wash: function () {
      var s = path("M7 22V42h34V22", K) + rect(17, 42, 14, 3, 1, B) + rect(10, 6, 28, 30, 7, B) + rect(13, 9, 22, 24, 5, L);
      for (var r = 0; r < 3; r++) for (var c = 0; c < 3; c++) s += circ(17.3 + c * 6.7, 13.5 + r * 7.5, 2.4, D);
      return s;
    },
    moving_head: function () {
      return rect(11, 36, 26, 9, 2, B) + path("M12 36V18a3 3 0 0 1 3-3h2M36 36V18a3 3 0 0 0-3-3h-2", K) +
        circ(24, 20, 11, B) + circ(24, 20, 7, L) + circ(24, 20, 2.6, D) + circ(13, 20, 1.6, B) + circ(35, 20, 1.6, B);
    },
    scanner: function () {
      return rect(4, 17, 28, 14, 2, B) + path("M8 20v8M11 20v8M14 20v8", K) + path("M32 15L44 11V36L32 32Z", L) +
        path("M32 15L44 11V36L32 32Z", K) + rect(10, 31, 4, 6, 0, B) + rect(22, 31, 4, 6, 0, B);
    },
    strobe: function () {
      return rect(3, 13, 42, 22, 3, B) + rect(7, 18, 34, 12, 6, L) + path("M11 24h26", 'class="dot"');
    },
    blinder: function () {
      return rect(5, 7, 38, 34, 3, B) + circ(15, 17, 6.5, L) + circ(33, 17, 6.5, L) + circ(15, 31, 6.5, L) + circ(33, 31, 6.5, L) +
        circ(15, 17, 2, D) + circ(33, 17, 2, D) + circ(15, 31, 2, D) + circ(33, 31, 2, D);
    },
    laser: function () {
      return path("M31 26L46 9M31 26L46 17M31 26L46 26M31 26L46 35", 'class="ray"') + rect(3, 18, 28, 16, 2, B) +
        path("M7 22v8M10 22v8M13 22v8", K) + circ(28, 26, 2.2, L) + rect(6, 34, 4, 4, 0, B) + rect(24, 34, 4, 4, 0, B);
    },
    fog: function () {
      return circ(41, 18, 4.5, 'class="puff"') + circ(36, 12, 3.6, 'class="puff"') + circ(44, 10, 3, 'class="puff"') +
        rect(3, 24, 30, 15, 2, B) + rect(33, 28, 6, 6, 1, B) + path("M8 28v7M11 28v7M14 28v7", K) + rect(20, 28, 9, 5, 1, L) +
        path("M8 39v3M28 39v3", K);
    },
    hazer: function () {
      return circ(40, 9, 3.4, 'class="puff"') + circ(33, 7, 2.6, 'class="puff"') +
        rect(7, 14, 34, 28, 3, B) + circ(24, 28, 9, L) + path("M24 19.5v17M15.5 28h17M18 22l12 12M30 22L18 34", 'class="dot line"') +
        circ(24, 28, 2, B);
    },
    effect: function () {
      return path("M6 36a18 18 0 0 1 36 0Z", B) + path("M10 32a14 14 0 0 1 28 0Z", L) +
        path("M24 18v14M14 24l10 8M34 24l-10 8M17 20l7 12M31 20l-7 12", 'class="dot line"') + rect(4, 36, 40, 6, 1, B);
    },
    matrix: function () {
      var s = rect(5, 5, 38, 38, 3, B);
      for (var r = 0; r < 5; r++) for (var c = 0; c < 5; c++) s += rect(8.5 + c * 6.4, 8.5 + r * 6.4, 5, 5, 1, L);
      return s;
    },
    dimmer: function () {
      return path("M9 24V41h30V24", K) + circ(24, 22, 14, B) + circ(24, 22, 10, L) + circ(24, 22, 6.5, 'class="dot ring"') +
        circ(24, 22, 3, 'class="dot ring"') + path("M10 8l6 4M38 8l-6 4", K);
    },
    generic: function () {
      return rect(8, 8, 32, 30, 4, B) + circ(24, 23, 9, L) + rect(18, 38, 12, 4, 1, B);
    }
  };

  var LABEL = {par: "PAR", bar: "LED bar", wash: "Wash", moving_head: "Moving head", scanner: "Scanner",
    strobe: "Strobe", blinder: "Blinder", laser: "Laser", fog: "Fog machine", hazer: "Hazer",
    effect: "Effect light", matrix: "Matrix", dimmer: "Spotlight", generic: "Fixture"};

  // Mirrors fixture_kind() in beatwash/fixtures.py, for entries that arrive without a kind.
  function kindOf(p) {
    if (!p) return "generic";
    if (p.kind && DRAW[p.kind]) return p.kind;
    var c = p.categories || [], n = (p.name || "").toLowerCase();
    function has(x) { return c.indexOf(x) >= 0; }
    if (p.hazard === "laser" || has("Laser")) return "laser";
    if (has("Hazer") || /\bhaze/.test(n)) return "hazer";
    if (has("Smoke") || p.hazard === "fog") return "fog";
    if (has("Moving Head")) return "moving_head";
    if (has("Scanner") || has("Barrel Scanner")) return "scanner";
    if (has("Pixel Bar") || /\bbar\b|batten|strip|\blinear/.test(n)) return "bar";
    if (has("Blinder")) return "blinder";
    if (has("Strobe")) return "strobe";
    if (has("Matrix")) return "matrix";
    if (has("Flower") || has("Effect")) return "effect";
    if (/\bpar\b|par ?\d|\bpar[- ]?can/.test(n)) return "par";
    if (/\bwash\b/.test(n)) return "wash";
    if (has("Color Changer")) return "par";
    if (has("Dimmer")) return "dimmer";
    return "generic";
  }

  function svg(kind, cls) {
    var k = DRAW[kind] ? kind : "generic";
    return '<svg class="ico ' + (cls || "") + '" data-kind="' + k + '" viewBox="0 0 48 48" aria-hidden="true" focusable="false">' +
      DRAW[k]() + "</svg>";
  }
  function node(kind, cls) {
    var t = document.createElement("span");
    t.className = "icowrap";
    t.innerHTML = svg(kind, cls);
    t.title = LABEL[kind] || LABEL.generic;
    return t;
  }

  window.BeatwashIcons = {svg: svg, node: node, kindOf: kindOf, label: function (k) { return LABEL[k] || LABEL.generic; },
    kinds: Object.keys(DRAW)};
})();
