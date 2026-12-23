// Run bar and agent pointer: in a Chrome window a delegate run launched, a slim bar on top of every page with that
// run's details and links to its dashboard page and its chat, and a drawn cursor that shows where the agent's real
// pointer is and ripples when it presses. The background answers "run-bar" with null everywhere else (the user's
// own Chrome has no run.json), and then nothing is drawn. banner.js is listed before this file in manifest.json.
(function () {
  "use strict";
  const B = globalThis.DelegateBanner;
  if (!B) return;

  const HEIGHT = 28;   // fixed; the page is pushed down by the same amount, so nothing is covered
  const REFRESH_MS = 3000;
  const CSS =
    ":host{all:initial}" +
    ".bar{position:fixed;top:0;left:0;right:0;height:" + HEIGHT + "px;z-index:2147483647;" +
    "display:flex;align-items:center;gap:10px;padding:0 10px;box-sizing:border-box;overflow:hidden;" +
    "background:#a8431d;color:#ffffff;white-space:nowrap;" +
    'font:600 12px/' + HEIGHT + 'px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}' +
    ".status{flex:0 0 auto;padding:0 8px;height:18px;line-height:18px;border-radius:9px;background:#ffffff;color:#7a2f12}" +
    ".text{flex:1 1 auto;overflow:hidden;text-overflow:ellipsis}" +
    "a{flex:0 0 auto;color:#ffffff;text-decoration:underline;cursor:pointer}" +
    "a:focus-visible{outline:2px solid #ffffff;outline-offset:2px}";

  let host = null, status = null, text = null, links = {}, timer = null;

  function link(label, view) {
    const a = document.createElement("a");
    a.textContent = label;
    a.target = "_blank";
    a.rel = "noopener";
    a.addEventListener("click", function (ev) {
      ev.preventDefault();
      chrome.runtime.sendMessage({ type: "run-open", view: view, url: a.href });
    });
    links[view] = a;
    return a;
  }

  function build() {
    host = document.createElement("div");
    host.id = "delegate-run-bar-host";
    const shadow = host.attachShadow({ mode: "closed" });
    const style = document.createElement("style");
    style.textContent = CSS;
    const bar = document.createElement("div");
    bar.className = "bar";
    bar.setAttribute("role", "status");
    status = document.createElement("span");
    status.className = "status";
    text = document.createElement("span");
    text.className = "text";
    bar.append(status, text, link("Open run", "run"), link("Chat", "chat"));
    shadow.append(style, bar);
  }

  // Keep the bar in the page and the page below it, also after the page rewrites itself.
  function place() {
    const root = document.documentElement;
    if (!root) return;
    if (!host.isConnected) root.appendChild(host);
    if (root.style.getPropertyValue("margin-top") !== HEIGHT + "px") root.style.setProperty("margin-top", HEIGHT + "px", "important");
  }

  function draw(d) {
    if (!host) build();
    status.textContent = B.statusLabel(d);
    text.textContent = B.barParts(d).join(" \u00b7 ");
    if (d.run_url) links.run.href = d.run_url;
    if (d.chat_url) links.chat.href = d.chat_url;
    place();
  }

  // The agent pointer. The agent's input is real (trusted) pointer events, so the page tells us where the pointer is:
  // the drawn cursor glides to each pointermove and ripples on each pointerdown. It only listens (passive, never
  // preventDefault) and its host has pointer-events:none, so it cannot take a click from the page.
  let pointer = null;

  function watchPointer() {
    if (pointer) return;
    pointer = document.createElement("div");
    pointer.id = "delegate-pointer-host";
    const shadow = pointer.attachShadow({ mode: "closed" });
    const style = document.createElement("style");
    style.textContent = B.POINTER_CSS;
    const cursor = document.createElement("div");
    cursor.className = "cursor";
    cursor.hidden = true;
    cursor.innerHTML = '<svg width="22" height="22" viewBox="0 0 22 22"><path d="M2 1.5 L2 17 L6.2 13.2 L9 19.5 L11.8 18.3 L9 12.2 L14.8 12.2 Z"/></svg>';
    shadow.append(style, cursor);
    const follow = function (ev) {
      if (!pointer.isConnected && document.documentElement) document.documentElement.appendChild(pointer);
      cursor.hidden = false;
      cursor.style.transform = B.pointerAt(ev);
    };
    addEventListener("pointermove", follow, { capture: true, passive: true });
    addEventListener("pointerdown", function (ev) {
      follow(ev);
      const ripple = document.createElement("div");
      ripple.className = "ripple";
      ripple.style.transform = B.pointerAt(ev);
      ripple.addEventListener("animationend", function () { ripple.remove(); });
      shadow.append(ripple);
    }, { capture: true, passive: true });
  }

  function refresh() {
    try {
      chrome.runtime.sendMessage({ type: "run-bar" }, function (d) {
        if (chrome.runtime.lastError || !d) return;   // not a run's window: draw nothing
        draw(d);
        watchPointer();
        if (!timer && d.live) timer = setInterval(refresh, REFRESH_MS);
        if (timer && !d.live) { clearInterval(timer); timer = null; }   // the run is over: the last state stays
      });
    } catch (e) {
      if (timer) { clearInterval(timer); timer = null; }   // the extension was reloaded under this page
    }
  }

  refresh();
})();
