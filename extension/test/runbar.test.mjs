// Tests for the pure run-bar helpers in banner.js. Run with `node --test extension/test`.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const banner = require("../banner.js");

test("elapsed reads as seconds, minutes, then hours", () => {
  assert.equal(banner.elapsed(7), "7s");
  assert.equal(banner.elapsed(125), "2m 05s");
  assert.equal(banner.elapsed(3725), "1h 02m");
  assert.equal(banner.elapsed(undefined), "0s");
});

test("barParts lists workflow, run, step, model, time and cost", () => {
  assert.deepEqual(
    banner.barParts({ workflow: "quick-task", short: "024a", step: "do", model: "flash", elapsed_s: 125, cost_usd: 0.0123 }),
    ["quick-task", "run 024a", "step do", "flash", "2m 05s", "$0.0123"],
  );
});

test("barParts leaves out what is not known yet", () => {
  assert.deepEqual(banner.barParts({ workflow: "quick-task", short: "024a", step: "", model: "", elapsed_s: 0, cost_usd: 0 }),
    ["quick-task", "run 024a", "0s", "$0.0000"]);
});

test("statusLabel is a plain word, and says when the dashboard does not answer", () => {
  assert.equal(banner.statusLabel({ status: "running" }), "Running");
  assert.equal(banner.statusLabel({ status: "passed" }), "Passed");
  assert.equal(banner.statusLabel({ offline: true }), "Dashboard not reachable");
});
