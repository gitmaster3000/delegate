// Tests for the pure banner helpers. Run with `node --test extension/test`.
// banner.js is a classic script (content scripts cannot be ES modules), so it
// exports through CommonJS when required here and through globalThis in the page.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const banner = require("../banner.js");

test("bannerText uses exactly the spec wording", () => {
  assert.equal(
    banner.bannerText({ agent: "thread-7", workflow: "quick-task", model: "openrouter/deepseek/deepseek-v4.1-flash" }),
    "Running via delegate plugin \u00b7 agent: thread-7 \u00b7 workflow: quick-task \u00b7 model: openrouter/deepseek/deepseek-v4.1-flash",
  );
});

test("markTitle adds the prefix once", () => {
  assert.equal(banner.markTitle("Example"), "[delegate] Example");
  assert.equal(banner.markTitle("[delegate] Example"), "[delegate] Example");
});

test("markTitle of an empty title returns [delegate]", () => {
  assert.equal(banner.markTitle(""), "[delegate]");
  assert.equal(banner.markTitle("[delegate]"), "[delegate]");
});
