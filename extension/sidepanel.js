// Side panel: follows the run the banner opened, shows opencode's own chat in an
// iframe when it can, falls back to the rendered message list, and sends typed
// text back through the background service worker's bridge port.
(function () {
  "use strict";

  const Chat = globalThis.DelegateChat || {
    renderMessages: function () { return ""; },
    esc: function (s) { return String(s == null ? "" : s); },
  };

  const DEFAULT_UI = "http://localhost:49377";   // until the host's "hello" reply says otherwise
  const EMPTY_NO_AGENT = "No agent is working in this tab.";
  const UNREACHABLE = "Cannot reach the delegate plugin yet. It retries every few seconds.";
  const FRAME_TIMEOUT_MS = 3000;
  const POLL_ACTIVE_MS = 1000;
  const POLL_IDLE_MS = 5000;
  const ACTIVE = { running: true, starting: true, queued: true, pending: true };

  const el = {
    title: document.getElementById("title"),
    status: document.getElementById("status"),
    model: document.getElementById("model"),
    canUse: document.getElementById("can_use"),
    messages: document.getElementById("messages"),
    frameWrap: document.getElementById("frame-wrap"),
    frame: document.getElementById("frame"),
    composer: document.getElementById("composer"),
    text: document.getElementById("text"),
    send: document.getElementById("send"),
  };

  let runId = null;
  let baseUrl = DEFAULT_UI;
  let lastCtx = null;
  let lastData = null;
  let frameUrl = null;        // url currently loaded in the iframe, null when it is not shown
  let frameTimer = null;
  let frameBlocked = false;   // the frame failed once: stay on the message list for this panel
  let timer = null;

  function context(cb) {
    try {
      chrome.runtime.sendMessage({ type: "session-context" }, function (ctx) {
        if (chrome.runtime.lastError) return cb(null);
        cb(ctx || null);
      });
    } catch (e) { cb(null); }
  }

  function setHeader(ctx, data) {
    const run = (ctx && ctx.run) || {};
    el.title.textContent = (data && data.title) || run.workflow || run.agent || "Delegate agent";
    const status = data && data.status;
    if (status) {
      el.status.textContent = status;
      el.status.dataset.state = status;
      el.status.hidden = false;
    } else {
      el.status.hidden = true;
    }
    if (data && data.model) {
      el.model.textContent = data.model;
      el.model.hidden = false;
    } else {
      el.model.hidden = true;
    }
    el.canUse.replaceChildren();
    ((data && data.can_use) || []).forEach(function (label) {
      const li = document.createElement("li");
      li.textContent = label;
      el.canUse.appendChild(li);
    });
  }

  function showNoAgent() {
    runId = null;
    frameBlocked = false;
    frameUrl = null;
    lastData = null;
    el.title.textContent = EMPTY_NO_AGENT;
    el.status.hidden = true;
    el.model.hidden = true;
    el.canUse.replaceChildren();
    el.frameWrap.hidden = true;
    el.frame.removeAttribute("src");
    el.messages.hidden = false;
    el.messages.innerHTML = "<p class=\"empty\">" + Chat.esc(EMPTY_NO_AGENT) + "</p>";
    el.composer.hidden = false;
    el.send.disabled = true;
  }

  function showUnreachable() {
    el.frameWrap.hidden = true;
    el.messages.hidden = false;
    el.messages.innerHTML = "<p class=\"empty\">" + Chat.esc(UNREACHABLE) + "</p>";
  }

  // Give up on the embedded opencode chat and use the rendered message list.
  function fallback() {
    clearTimeout(frameTimer);
    frameTimer = null;
    frameBlocked = true;
    frameUrl = null;
    el.frame.removeAttribute("src");
    if (lastCtx && lastData) render(lastCtx, lastData);
  }

  function showFrame(url) {
    el.messages.hidden = true;
    el.composer.hidden = true;
    el.frameWrap.hidden = false;
    if (frameUrl === url) return;               // already loading this url; do not restart the clock
    frameUrl = url;
    el.frame.setAttribute("src", url);
    clearTimeout(frameTimer);
    frameTimer = setTimeout(fallback, FRAME_TIMEOUT_MS);   // blocked frames may never fire load
  }

  // A real opencode page is cross-origin (chrome-extension:// panel vs http://localhost), so
  // reading its location throws. If it does not throw, the frame is about:blank or an error
  // page: the host refused to be framed, so treat it as blocked.
  function frameBlockedByHeaders() {
    try {
      void el.frame.contentWindow.location.href;
      return true;
    } catch (e) {
      return false;
    }
  }

  function showMessages(messages) {
    clearTimeout(frameTimer);
    frameTimer = null;
    if (frameBlocked) el.frame.removeAttribute("src");
    el.frameWrap.hidden = true;
    el.messages.hidden = false;
    el.composer.hidden = false;
    el.messages.innerHTML = Chat.renderMessages(messages || []);
  }

  function render(ctx, data) {
    setHeader(ctx, data);
    el.send.disabled = false;
    const url = data && data.opencode_url;
    const safeUrl = typeof url === "string" && /^https?:\/\//.test(url) ? url : null;
    if (safeUrl && !frameBlocked) showFrame(safeUrl);
    else showMessages(data && data.messages);
  }

  function schedule(ms) {
    clearTimeout(timer);
    timer = setTimeout(tick, ms);
  }

  async function tick() {
    const ctx = await new Promise(context);
    if (!ctx || !ctx.run || !ctx.run.run_id) { showNoAgent(); schedule(POLL_IDLE_MS); return; }
    if (ctx.run.run_id !== runId) { frameBlocked = false; frameUrl = null; lastData = null; }
    runId = ctx.run.run_id;
    baseUrl = ctx.ui || DEFAULT_UI;
    lastCtx = ctx;

    let data;
    try {
      const res = await fetch(baseUrl + "/bridge/session?run_id=" + encodeURIComponent(runId), { cache: "no-store" });
      if (!res.ok) throw new Error("HTTP " + res.status);
      data = await res.json();
    } catch (e) {
      showUnreachable();
      schedule(POLL_IDLE_MS);
      return;
    }
    lastData = data;
    render(ctx, data);
    schedule(ACTIVE[data && data.status] ? POLL_ACTIVE_MS : POLL_IDLE_MS);
  }

  el.frame.addEventListener("load", function () {
    if (!frameUrl) return;                       // an src-less frame (after the fallback) is not a success
    if (frameBlockedByHeaders()) { fallback(); return; }
    clearTimeout(frameTimer);
    frameTimer = null;
  });
  el.frame.addEventListener("error", fallback);

  el.composer.addEventListener("submit", function (e) {
    e.preventDefault();
    const text = el.text.value.trim();
    if (!text || !runId) return;
    try {
      chrome.runtime.sendMessage({ type: "chat", run_id: runId, text: text }, function () {
        void chrome.runtime.lastError;
      });
    } catch (err) { /* the service worker will reconnect on the next message */ }
    el.text.value = "";
    schedule(200);                               // show the new message promptly
  });

  showNoAgent();
  tick();
})();
