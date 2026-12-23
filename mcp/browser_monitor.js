// Page event monitor for delegate browser agents. wait_for_event (browser_helpers.py) puts this in the page and in every
// later page of the tab. It records only what a visitor would notice going wrong, each thing once, in
// window.__delegateMon; drain() hands over what is new. Nothing here changes what the page does.
// Kinds: console_error, page_error, unhandled_rejection, request_failed, http_error, error_page, stall, layout_shift,
// and for audio/video (unless config.media is false): media_stall, media_resumed, media_error, media_ended.
(() => {
  if (window.__delegateMon) return "already";
  const config = window.__delegateMonConfig || {};
  const m = (window.__delegateMon = { events: [], seen: {} });
  const short = (v) => String(v).replace(/\s+/g, " ").slice(0, 300);
  const add = (kind, detail) => {
    detail = short(detail);
    const key = kind + "|" + detail;
    if (m.seen[key]) { m.seen[key].repeats += 1; return; }   // the same thing again is counted, not reported again
    m.events.push((m.seen[key] = { time: new Date().toTimeString().slice(0, 8), kind, detail, repeats: 0 }));
  };
  m.drain = () => m.events.splice(0);
  const quietly = (fn) => { try { fn(); } catch (e) { /* this browser lacks it: skip that check */ } };

  const consoleError = console.error;
  console.error = function (...args) { add("console_error", args.map(String).join(" ")); return consoleError.apply(this, args); };

  window.addEventListener("error", (ev) => {
    const t = ev && ev.target;
    if (t && t !== window && (t.src || t.href)) add("request_failed", String(t.tagName || "resource").toLowerCase() + " " + (t.src || t.href));
    else add("page_error", (ev && ev.message) || "script error");
  }, true);
  window.addEventListener("unhandledrejection", (ev) => add("unhandled_rejection", (ev.reason && ev.reason.message) || ev.reason));

  if (typeof window.fetch === "function") {
    const fetch = window.fetch;
    window.fetch = function (input, init) {
      const url = (input && input.url) || String(input), method = (init && init.method) || (input && input.method) || "GET";
      return fetch.apply(this, arguments).then(
        (res) => { if (res.status >= 400) add("http_error", res.status + " " + method + " " + url); return res; },
        (err) => { add("request_failed", method + " " + url + ": " + ((err && err.message) || err)); throw err; });
    };
  }
  if (typeof XMLHttpRequest !== "undefined") {
    const open = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function (method, url) {
      this.addEventListener("loadend", () => {
        if (this.status >= 400) add("http_error", this.status + " " + method + " " + url);
        else if (this.status === 0) add("request_failed", method + " " + url);
      });
      return open.apply(this, arguments);
    };
  }

  quietly(() => { const nav = performance.getEntriesByType("navigation")[0];
    if (nav && nav.responseStatus >= 400) add("error_page", nav.responseStatus + " " + window.location.href); });
  quietly(() => new PerformanceObserver((list) => { for (const e of list.getEntries())
    if (e.duration >= (config.stall_ms || 1000)) add("stall", "the page froze for over " + Math.floor(e.duration / 1000) + "s"); }).observe({ type: "longtask" }));
  quietly(() => new PerformanceObserver((list) => { for (const e of list.getEntries())
    if (!e.hadRecentInput && e.value >= (config.shift || 0.1)) add("layout_shift", "content jumped on " + window.location.href); }).observe({ type: "layout-shift", buffered: true }));

  if (config.media !== false) {
    const known = new Map();   // element -> {last, still}
    setInterval(() => {
      for (const el of document.querySelectorAll("video, audio")) {
        const name = String(el.tagName).toLowerCase();
        let s = known.get(el);
        if (!s) {
          known.set(el, (s = { last: null, still: 0 }));
          el.addEventListener("error", () => add("media_error", name + " error code " + (el.error && el.error.code)));
          el.addEventListener("ended", () => add("media_ended", name + " reached its end"));
        }
        if (!el.paused && !el.ended && !el.seeking && s.last !== null) {
          if (Math.abs(el.currentTime - s.last) < 0.05) { s.still += 1; if (s.still === 4) add("media_stall", name + " is playing but not moving"); }
          else { if (s.still >= 4) add("media_resumed", name + " moved again after " + s.still + "s"); s.still = 0; }
        }
        s.last = el.currentTime;
      }
    }, 1000);
  }
  return "started";
})()
