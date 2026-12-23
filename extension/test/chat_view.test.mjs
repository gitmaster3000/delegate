// Tests for the pure chat renderer. Run with `node --test extension/test`.
// chat_view.js is a classic script (side panel scripts cannot be ES modules),
// so it exports through CommonJS when required here and through globalThis in
// the side panel. Same sharing trick as banner.js / banner.test.mjs.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const chat = require("../chat_view.js");

test("renderMessages escapes HTML in message text", () => {
  const html = chat.renderMessages([
    { role: "user", text: '<script>alert("x")</script> a & b', tools: [], at: 1 },
  ]);
  assert.doesNotMatch(html, /<script/i);
  assert.match(html, /&lt;script&gt;/);
  assert.match(html, /a &amp; b/);
});

test("renderMessages escapes tool names and summaries", () => {
  const html = chat.renderMessages([
    { role: "assistant", text: "done", tools: [{ name: "<img>", summary: "a & b" }], at: 2 },
  ]);
  assert.doesNotMatch(html, /<img>/);
  assert.match(html, /&lt;img&gt;/);
  assert.match(html, /a &amp; b/);
});

test("renderMessages renders tool calls as a collapsed summary", () => {
  const html = chat.renderMessages([
    { role: "assistant", text: "looked", at: 2, tools: [
      { name: "browser_exec", summary: "opened wikipedia" },
      { name: "browser_screenshot", summary: "captured the page" },
    ] },
  ]);
  assert.match(html, /<details/);
  assert.match(html, /<summary/);
  assert.match(html, /2 tool calls/i);
  assert.match(html, /browser_exec/);
});

test("renderMessages uses the singular for one tool call", () => {
  const html = chat.renderMessages([
    { role: "assistant", text: "", tools: [{ name: "browser_exec", summary: "opened a page" }], at: 1 },
  ]);
  assert.match(html, /1 tool call\b/i);
});

test("renderMessages shows an empty state for no messages", () => {
  assert.match(chat.renderMessages([]), /No messages yet\./);
});

test("renderMessages labels both roles", () => {
  const html = chat.renderMessages([
    { role: "user", text: "hi", tools: [], at: 1 },
    { role: "assistant", text: "hello", tools: [], at: 2 },
  ]);
  assert.match(html, /You/);
  assert.match(html, /Agent/);
});
