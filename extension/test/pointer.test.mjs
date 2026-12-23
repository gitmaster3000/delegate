// Tests for the agent pointer overlay's pure parts in banner.js. Run with `node --test extension/test`.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const banner = require("../banner.js");

test("the pointer overlay never captures pointer events", () => {
  assert.match(banner.POINTER_CSS, /:host\{[^}]*pointer-events:none/);
  assert.doesNotMatch(banner.POINTER_CSS, /pointer-events:(auto|all)/);
});

test("the pointer is drawn in the run's accent colour", () => {
  assert.ok(banner.POINTER_CSS.includes(banner.ACCENT));
  assert.equal(banner.ACCENT, "#a8431d");
});

test("pointerAt places the overlay on the event's viewport position", () => {
  assert.equal(banner.pointerAt({ clientX: 120.4, clientY: 48 }), "translate(120px,48px)");
});
