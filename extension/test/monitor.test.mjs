// Tests for the page event monitor (mcp/browser_monitor.js): the script wait_for_event puts in the page.
// It is run here in a fake page; each kind of event must be reported once, and nothing when nothing happens.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const SOURCE = fs.readFileSync(new URL("../../mcp/browser_monitor.js", import.meta.url), "utf8");

function page(config = {}, { status = 200, media = [] } = {}) {
  const listeners = {}, observers = {}, ticks = [];
  const window = {
    __delegateMonConfig: config,
    addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); },
    fetch: async (url) => { if (String(url).includes("down")) throw new TypeError("Failed to fetch"); return { status: String(url).includes("missing") ? 404 : 200 }; },
    location: { href: "https://example.test/page" },
  };
  const ctx = {
    window, console: { error() {} },
    document: { querySelectorAll: () => media },
    performance: { getEntriesByType: () => [{ responseStatus: status }] },
    PerformanceObserver: class { constructor(cb) { this.cb = cb; } observe({ type }) { observers[type] = this.cb; } },
    setInterval: (fn) => { ticks.push(fn); return ticks.length; },
    Date,
  };
  const result = vm.runInNewContext(SOURCE, ctx);
  const fire = (type, ev) => (listeners[type] || []).forEach((fn) => fn(ev));
  const observe = (type, entries) => observers[type] && observers[type]({ getEntries: () => entries });
  const tick = (n = 1) => { for (let i = 0; i < n; i++) ticks.forEach((fn) => fn()); };
  const drain = () => JSON.parse(JSON.stringify(window.__delegateMon.drain()));   // plain objects of this realm
  return { window, ctx, result, fire, observe, tick, drain };
}
const kinds = (events) => events.map((e) => e.kind);

test("a quiet page reports nothing", () => {
  const p = page();
  assert.equal(p.result, "started");
  p.tick(10);
  p.observe("longtask", [{ duration: 120 }]);                    // short tasks are normal
  p.observe("layout-shift", [{ value: 0.01, hadRecentInput: false }]);
  assert.deepEqual(p.drain(), []);
});

test("installing twice keeps one monitor", () => {
  const p = page();
  assert.equal(vm.runInNewContext(SOURCE, p.ctx), "already");
});

test("each kind of event is reported once, then drained", async () => {
  const p = page();
  p.ctx.console.error("render failed", 42);
  p.ctx.console.error("render failed", 42);                       // the same thing again is not a new event
  p.fire("error", { message: "x is not defined", target: p.window });
  p.fire("error", { target: { tagName: "IMG", src: "https://example.test/logo.png" } });
  p.fire("unhandledrejection", { reason: new Error("save failed") });
  await p.window.fetch("https://example.test/api/missing");
  await p.window.fetch("https://example.test/api/down").catch(() => {});
  await p.window.fetch("https://example.test/api/ok");
  p.observe("longtask", [{ duration: 2300 }]);
  p.observe("layout-shift", [{ value: 0.3, hadRecentInput: false }, { value: 0.5, hadRecentInput: true }]);
  const events = p.drain();
  assert.deepEqual(kinds(events), ["console_error", "page_error", "request_failed", "unhandled_rejection", "http_error", "request_failed", "stall", "layout_shift"]);
  assert.equal(events[0].detail, "render failed 42");
  assert.match(events[2].detail, /img .*logo\.png/);
  assert.match(events[4].detail, /404 .*api\/missing/);
  assert.equal(events.find((e) => e.kind === "console_error").repeats, 1);
  assert.deepEqual(p.drain(), []);                                 // nothing is reported twice
  for (const e of events) assert.match(e.time, /^\d\d:\d\d:\d\d$/);
});

test("a page that loaded with an error status is an error page", () => {
  const p = page({}, { status: 500 });
  assert.deepEqual(kinds(p.drain()), ["error_page"]);
});

test("media: a stall, its recovery, an error and the end", () => {
  const handlers = {};
  const video = { tagName: "VIDEO", paused: false, ended: false, seeking: false, currentTime: 10, error: null,
                  addEventListener: (type, fn) => { handlers[type] = fn; } };
  const p = page({}, { media: [video] });
  p.tick(1);                                    // first look
  video.currentTime = 11; p.tick(1);            // moving
  p.tick(5);                                    // not moving for 5 seconds
  video.currentTime = 12; p.tick(1);            // moving again
  video.error = { code: 3 }; handlers.error();
  handlers.ended();
  assert.deepEqual(kinds(p.drain()), ["media_stall", "media_resumed", "media_error", "media_ended"]);
});

test("media checks are optional", () => {
  const video = { tagName: "VIDEO", paused: false, ended: false, seeking: false, currentTime: 10, addEventListener() {} };
  const p = page({ media: false }, { media: [video] });
  p.tick(10);
  assert.deepEqual(p.drain(), []);
});
