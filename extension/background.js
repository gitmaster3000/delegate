// Delegate background service worker: remembers which tabs an agent run owns, answers the content script,
// and talks to the plugin through the native-messaging host "com.delegate.bridge". The host pushes
// {type:"agent_tab"} when a run starts a browser step and {type:"run_ended"} when it finishes; the banner's
// Stop button is forwarded back to the host, which calls engine.stop_run.
const HOST_NAME = "com.delegate.bridge";
const DEFAULT_UI = "http://localhost:49377";
const agentTabs = new Map();   // tabId -> {agent, workflow, model, run_id}
const pendingRuns = new Map(); // run_id -> info, when agent_tab arrived before its tab was known

let port = null;
let bridgeUi = DEFAULT_UI;     // the dashboard address from the host's hello reply
let currentRun = null;         // the run the side panel should follow

function connect() {
  try {
    port = chrome.runtime.connectNative(HOST_NAME);
    port.onMessage.addListener(onHostMessage);
    port.onDisconnect.addListener(function () {
      void chrome.runtime.lastError;   // the host stopped or Chrome rejected it; connect again on the next send
      port = null;
    });
    port.postMessage({ type: "hello" });   // the host answers with its dashboard address
  } catch (e) {
    port = null;
  }
}

function toHost(msg) {
  if (!port) connect();
  try {
    port.postMessage(msg);
  } catch (e) {
    port = null;   // the port died; the next call reconnects
  }
}

function notify(tabId) {
  chrome.tabs.sendMessage(tabId, { type: "agent-tab", info: agentTabs.get(tabId) || null },
    function () { void chrome.runtime.lastError; });
}

function setAgentTab(tabId, info) {
  agentTabs.set(tabId, info);
  currentRun = info;
  notify(tabId);
}

function clearRun(run_id) {
  pendingRuns.delete(run_id);
  if (currentRun && currentRun.run_id === run_id) currentRun = null;
  for (const tabId of [...agentTabs.keys()]) {
    const info = agentTabs.get(tabId);
    if (info && info.run_id === run_id) { agentTabs.delete(tabId); notify(tabId); }
  }
}

// A host -> extension message: start marking the agent's tab, or unmark the run's tabs.
function onHostMessage(msg) {
  if (!msg) return;
  if (msg.type === "hello") bridgeUi = msg.ui || bridgeUi;
  else if (msg.type === "agent_tab") registerAgentTab(msg);
  else if (msg.type === "run_ended") clearRun(msg.run_id);
}

function registerAgentTab(msg) {
  const info = { agent: msg.agent, workflow: msg.workflow, model: msg.model, run_id: msg.run_id };
  if (msg.tab_id != null) { setAgentTab(msg.tab_id, info); return; }
  pendingRuns.set(msg.run_id, info);
  // The extension runs in the profile the agent drives; browser-use opens and focuses its tab, so mark the
  // active tab now and any tab created while the run is still pending.
  chrome.tabs.query({ active: true, lastFocusedWindow: true }, function (tabs) {
    if (tabs && tabs[0] && tabs[0].id != null) { setAgentTab(tabs[0].id, info); pendingRuns.delete(msg.run_id); }
  });
}

chrome.tabs.onCreated.addListener(function (tab) {
  if (tab.id == null) return;
  for (const run_id of [...pendingRuns.keys()]) {
    setAgentTab(tab.id, pendingRuns.get(run_id));
    pendingRuns.delete(run_id);
  }
});

chrome.runtime.onMessage.addListener(function (msg, sender, sendResponse) {
  if (!msg) return;
  const tabId = sender.tab && sender.tab.id;
  const info = tabId != null ? agentTabs.get(tabId) : null;
  if (msg.type === "whoami") {
    sendResponse(info || null); // answered synchronously
  } else if (msg.type === "open-chat") {
    if (info) currentRun = info;
    if (tabId != null && chrome.sidePanel && chrome.sidePanel.open) {
      chrome.sidePanel.open({ tabId }).catch(function () {});
    }
  } else if (msg.type === "stop") {
    if (info && info.run_id) toHost({ type: "stop", run_id: info.run_id });
  } else if (msg.type === "chat") {
    // Typed in the side panel: forward through the same bridge port the host already listens on.
    if (msg.run_id) toHost({ type: "chat", run_id: msg.run_id, text: msg.text });
  } else if (msg.type === "session-context") {
    sendResponse({ run: currentRun, ui: bridgeUi });
  }
});

// The banner and title marker are re-marked after each page commit.
chrome.webNavigation.onCommitted.addListener(function (d) {
  if (d.frameId === 0 && agentTabs.has(d.tabId)) notify(d.tabId);
});

// A run's own Chrome window: the plugin copies this extension into the run's profile with a run.json naming the run
// and the dashboard address, and every page there shows that run's bar (runbar.js). The shipped folder has no
// run.json, so the user's own Chrome never shows it.
const ownRun = fetch(chrome.runtime.getURL("run.json")).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; });

async function runBar() {
  const run = await ownRun;
  if (!run || !run.run_id) return null;
  try {
    const res = await fetch(run.ui + "/bridge/bar?run_id=" + encodeURIComponent(run.run_id), { cache: "no-store" });
    if (res.ok) return await res.json();
  } catch (e) { /* the dashboard is down: say so on the bar */ }
  return { run_id: run.run_id, short: run.run_id.slice(-4), offline: true, live: true };
}

// "Open run" / "Chat": the dashboard opens the page in the user's own browser, so the agent's window gets no new tab.
// Only when the dashboard does not answer is the link opened here.
async function runOpen(view, url) {
  const run = await ownRun;
  if (!run) return;
  try {
    const res = await fetch(run.ui + "/bridge/open", { method: "POST", body: JSON.stringify({ run_id: run.run_id, view: view }) });
    if (res.ok) return;
  } catch (e) { /* fall through */ }
  if (url) chrome.tabs.create({ url: url });
}

chrome.runtime.onMessage.addListener(function (msg, sender, sendResponse) {
  if (!msg) return;
  if (msg.type === "run-bar") { runBar().then(sendResponse); return true; }   // answered later
  if (msg.type === "run-open") runOpen(msg.view, msg.url);
});

connect();
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);

// Exposed so a developer can mark a tab by hand from the service-worker console.
globalThis.setAgentTab = setAgentTab;
globalThis.clearRun = clearRun;
