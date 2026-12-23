// Pure chat renderer, no chrome APIs. Loaded two ways (see README.md):
//  - in sidepanel.html, listed before sidepanel.js, where it publishes
//    globalThis.DelegateChat;
//  - under `node --test`, where the test requires it as CommonJS (module.exports).
(function (root) {
  "use strict";

  // Escape every piece of text that reaches the panel. Nothing from the session
  // is ever treated as markup.
  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  // Tool calls collapse to one summary line so the conversation stays readable.
  function toolsBlock(tools) {
    if (!Array.isArray(tools) || !tools.length) return "";
    const label = tools.length === 1 ? "1 tool call" : tools.length + " tool calls";
    const items = tools
      .map(function (t) {
        const name = esc(t && t.name);
        const summary = esc(t && t.summary);
        return (
          "<li><span class=\"tool-name\">" + name + "</span>" +
          (summary ? " <span class=\"tool-summary\">" + summary + "</span>" : "") +
          "</li>"
        );
      })
      .join("");
    return "<details class=\"tools\"><summary>" + label + "</summary><ul>" + items + "</ul></details>";
  }

  function timeHtml(at) {
    if (typeof at !== "number" || !isFinite(at)) return "";
    const ms = at < 1e12 ? at * 1000 : at; // seconds when it looks like seconds, else already ms
    const d = new Date(ms);
    if (isNaN(d.getTime())) return "";
    return "<time class=\"at\" datetime=\"" + esc(d.toISOString()) + "\">" + esc(d.toLocaleTimeString()) + "</time>";
  }

  function messageHtml(m) {
    const user = m && m.role === "user";
    const role = user ? "user" : "assistant";
    const who = user ? "You" : "Agent";
    const text = esc(m && m.text);
    return (
      "<article class=\"msg " + role + "\">" +
      "<div class=\"who\">" + who + timeHtml(m && m.at) + "</div>" +
      (text ? "<div class=\"text\">" + text + "</div>" : "") +
      toolsBlock(m && m.tools) +
      "</article>"
    );
  }

  function renderMessages(messages) {
    const list = Array.isArray(messages) ? messages : [];
    if (!list.length) return "<p class=\"empty\">No messages yet.</p>";
    return list.map(messageHtml).join("");
  }

  const api = { renderMessages: renderMessages, esc: esc };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.DelegateChat = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
