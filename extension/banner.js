// Pure banner helpers, no chrome APIs. Loaded two ways (see README.md):
//  - as a content script, listed before content.js in manifest.json, where it
//    publishes globalThis.DelegateBanner;
//  - under `node --test`, where the test requires it as CommonJS (module.exports).
(function (root) {
  "use strict";
  const PREFIX = "[delegate]";

  // Exactly: Running via delegate plugin · agent: <agent> · workflow: <workflow> · model: <model>
  function bannerText(info) {
    const { agent, workflow, model } = info || {};
    return "Running via delegate plugin \u00b7 agent: " + agent + " \u00b7 workflow: " + workflow + " \u00b7 model: " + model;
  }

  // Prefix once and stay idempotent; an empty title becomes just the prefix.
  function markTitle(title) {
    const t = title == null ? "" : String(title);
    if (t === PREFIX || t.startsWith(PREFIX + " ")) return t;
    return t ? PREFIX + " " + t : PREFIX;
  }

  // Run bar (runbar.js): the bar on top of every page of a run's own Chrome window.
  function elapsed(seconds) {
    const s = Math.max(0, Math.floor(Number(seconds) || 0));
    const two = function (n) { return (n < 10 ? "0" : "") + n; };
    if (s < 60) return s + "s";
    if (s < 3600) return Math.floor(s / 60) + "m " + two(s % 60) + "s";
    return Math.floor(s / 3600) + "h " + two(Math.floor((s % 3600) / 60)) + "m";
  }

  // workflow, run, step, model, time, cost; what is not known yet is left out.
  function barParts(d) {
    d = d || {};
    return [d.workflow, d.short ? "run " + d.short : "", d.step ? "step " + d.step : "", d.model,
            elapsed(d.elapsed_s), "$" + (Number(d.cost_usd) || 0).toFixed(4)].filter(Boolean);
  }

  function statusLabel(d) {
    if (!d || d.offline) return "Dashboard not reachable";
    const s = String(d.status || "starting");
    return s.charAt(0).toUpperCase() + s.slice(1);
  }

  // Agent pointer (runbar.js): a drawn cursor that follows the real pointer events the agent's input causes.
  // It is a picture only: nothing in it may ever receive pointer events.
  const ACCENT = "#a8431d";
  const POINTER_CSS =
    ":host{all:initial;position:fixed;top:0;left:0;width:0;height:0;z-index:2147483647;pointer-events:none}" +
    ".cursor{position:fixed;top:0;left:0;width:22px;height:22px;will-change:transform;transition:transform 90ms linear}" +
    ".cursor svg{display:block;filter:drop-shadow(0 1px 2px rgba(0,0,0,.45))}" +
    ".cursor path{fill:" + ACCENT + ";stroke:#ffffff;stroke-width:1.5;stroke-linejoin:round}" +
    ".ripple{position:fixed;top:-14px;left:-14px;width:28px;height:28px;border-radius:50%;box-sizing:border-box;" +
    "border:2px solid " + ACCENT + ";background:" + ACCENT + "33;animation:delegate-ripple 450ms ease-out forwards}" +
    "@keyframes delegate-ripple{from{opacity:.9;scale:.3}to{opacity:0;scale:1.6}}" +
    "@media (prefers-reduced-motion:reduce){.cursor{transition:none}.ripple{animation-duration:1ms}}";

  function pointerAt(ev) {
    return "translate(" + Math.round(ev.clientX) + "px," + Math.round(ev.clientY) + "px)";
  }

  const api = { bannerText: bannerText, markTitle: markTitle, elapsed: elapsed, barParts: barParts, statusLabel: statusLabel,
                ACCENT: ACCENT, POINTER_CSS: POINTER_CSS, pointerAt: pointerAt };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.DelegateBanner = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
