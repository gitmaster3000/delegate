// Delegate content script: draws the agent banner and keeps the tab-title marker
// on pages the background marks as agent tabs. banner.js is listed before this
// file in manifest.json and publishes globalThis.DelegateBanner. The manifest
// runs this in the top frame only.
(function () {
  "use strict";
  const B = globalThis.DelegateBanner;
  if (!B) return;

  const HOST_ID = "delegate-banner-host";
  const PREFIX = "[delegate]";

  // Height 26px, system 12px/600, dashboard terracotta #a8431d with white text (6.0:1).
  const CSS =
    ":host{all:initial}" +
    ".bar{position:fixed;top:0;left:0;right:0;height:26px;z-index:2147483647;" +
    "display:flex;align-items:center;gap:12px;padding:0 10px;box-sizing:border-box;" +
    "pointer-events:none;background:#a8431d;color:#ffffff;" +
    'font:600 12px/26px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}' +
    ".text{flex:1 1 auto;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}" +
    "button{pointer-events:auto;height:20px;padding:0 8px;margin:0;cursor:pointer;" +
    "border:1px solid rgba(255,255,255,.7);border-radius:4px;background:transparent;color:#ffffff;" +
    'font:600 12px/1 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}' +
    "button:hover{background:rgba(255,255,255,.15)}" +
    "button:focus-visible{outline:2px solid #ffffff;outline-offset:2px}";

  let info = null;
  let host = null;
  let text = null;
  let titleObserver = null;

  function build() {
    host = document.createElement("div");
    host.id = HOST_ID;
    const shadow = host.attachShadow({ mode: "closed" });
    const style = document.createElement("style");
    style.textContent = CSS;
    const bar = document.createElement("div");
    bar.className = "bar";
    bar.setAttribute("role", "status");
    bar.setAttribute("aria-live", "polite");
    text = document.createElement("span");
    text.className = "text";
    const open = button("Open chat", "Open the delegate agent chat", "open-chat");
    const stop = button("Stop", "Stop the delegate agent run", "stop");
    bar.append(text, open, stop);
    shadow.append(style, bar);
  }

  function button(label, aria, type) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.setAttribute("aria-label", aria);
    b.addEventListener("click", function () { chrome.runtime.sendMessage({ type: type }); });
    return b;
  }

  function attach() {
    const root = document.documentElement;
    if (!root) { document.addEventListener("DOMContentLoaded", attach, { once: true }); return; }
    if (host && !host.isConnected) root.appendChild(host);
  }

  function applyTitle() {
    if (!info) return;
    const want = B.markTitle(document.title);
    if (document.title !== want) document.title = want;
  }

  function stripTitle() {
    const t = document.title;
    if (t.indexOf(PREFIX + " ") === 0) document.title = t.slice(PREFIX.length + 1);
    else if (t === PREFIX) document.title = "";
  }

  function watchTitle() {
    if (titleObserver) return;
    const target = document.head || document.documentElement;
    if (!target) { document.addEventListener("DOMContentLoaded", watchTitle, { once: true }); return; }
    titleObserver = new MutationObserver(applyTitle);
    titleObserver.observe(target, { subtree: true, childList: true, characterData: true });
  }

  function mount(next) {
    if (!next) { unmount(); return; }
    info = next;
    if (!host) build();
    text.textContent = B.bannerText(info);
    attach();
    applyTitle();
    watchTitle();
  }

  function unmount() {
    info = null;
    if (host && host.isConnected) host.remove();
    stripTitle();
  }

  // Keep the bar mounted if the page or the agent removes it.
  const rootObserver = new MutationObserver(function () {
    if (info && host && !host.isConnected) attach();
    if (info) applyTitle();
  });
  function watchRoot() {
    const root = document.documentElement;
    if (!root) { document.addEventListener("DOMContentLoaded", watchRoot, { once: true }); return; }
    rootObserver.observe(root, { childList: true, subtree: false });
  }

  chrome.runtime.onMessage.addListener(function (msg) {
    if (msg && msg.type === "agent-tab") mount(msg.info);
  });

  watchRoot();
  chrome.runtime.sendMessage({ type: "whoami" }, function (res) {
    if (chrome.runtime.lastError) return;
    if (res) mount(res);
  });
})();
