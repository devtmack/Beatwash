// SPDX-License-Identifier: GPL-3.0-or-later
// Keeps each fader's fill (--p, 0% to 100%) in step with its value, for the QLC+ fader
// styles in tokens.css. CSS can't read a range input's value, so this sets it whenever the
// value changes: by hand, by script (the value setter) or when a fader is added.
(function () {
  "use strict";
  function fill(r) {
    var min = r.min === "" ? 0 : +r.min, max = r.max === "" ? 100 : +r.max;
    var p = max > min ? (Number(r.value) - min) / (max - min) * 100 : 0;
    r.style.setProperty("--p", Math.max(0, Math.min(100, p)) + "%");
  }
  function isRange(n) { return n && n.nodeType === 1 && n.tagName === "INPUT" && n.type === "range"; }
  function scan(root) {
    if (isRange(root)) fill(root);
    if (root.querySelectorAll) root.querySelectorAll("input[type=range]").forEach(fill);
  }
  var d = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
  if (d && d.set) {
    Object.defineProperty(HTMLInputElement.prototype, "value", {
      configurable: true, enumerable: d.enumerable, get: d.get,
      set: function (v) { d.set.call(this, v); if (this.type === "range") fill(this); }
    });
  }
  document.addEventListener("input", function (e) { if (isRange(e.target)) fill(e.target); }, true);
  document.addEventListener("change", function (e) { if (isRange(e.target)) fill(e.target); }, true);
  new MutationObserver(function (list) {
    list.forEach(function (m) {
      if (m.type === "attributes") { if (isRange(m.target)) fill(m.target); return; }
      m.addedNodes.forEach(scan);
    });
  }).observe(document.documentElement, {childList: true, subtree: true, attributes: true, attributeFilter: ["value", "min", "max"]});
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { scan(document); });
  else scan(document);
})();
