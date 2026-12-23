# Delegate Chrome extension

MV3 extension that draws the agent banner and tab-title marker and, later, the
side-panel chat. Plain JavaScript, no build step, no npm dependencies.

## Files

| File | What it is |
| --- | --- |
| `manifest.json` | MV3 manifest: fixed `key`, permissions, content script, side panel. |
| `banner.js` | Pure helpers, no chrome APIs: `bannerText`, `markTitle`, and the run bar's `elapsed`, `barParts`, `statusLabel`. |
| `runbar.js` | The run bar: on every page of a Chrome window a run launched, a 28px bar with the run's details and links. Draws nothing anywhere else. |
| `content.js` | Mounts the banner and title marker on agent tabs; sends `open-chat` / `stop`. |
| `background.js` | Service worker: `setAgentTab(tabId, info)`, `clearRun(run_id)`, answers `whoami`. |
| `sidepanel.html` | Placeholder side panel (filled in by Task 7). |
| `test/banner.test.mjs`, `test/runbar.test.mjs` | `node --test` tests for `banner.js`. |

## How `banner.js` is shared with the tests

`banner.js` is a classic script, because Chrome content scripts cannot be ES
modules. It publishes its functions on **`globalThis.DelegateBanner`** when it
runs in a page, and on **`module.exports`** when it is loaded by Node. The test
file is ESM (`.mjs`) and loads it with `createRequire(import.meta.url)`. This is
the one clean way both sides use it: `manifest.json` lists `banner.js` before
`content.js` so `content.js` reads `globalThis.DelegateBanner`, and the test
requires the same file as CommonJS.

Run the tests:

```
node --test extension/test
```

## Extension id

The stable extension id is:

```
pjagaehlcpjghbcjhiaebakkpcojagfh
```

It is derived from the `key` field in `manifest.json`, exactly as Chrome does:
take the manifest `key` (the base64 SPKI DER of the RSA public key), SHA-256 it,
keep the first 16 bytes, and map each hex digit `0`–`f` to a letter `a`–`p`.

How the key was generated (the private key was deleted and is never committed):

```
openssl genrsa -out private.pem 2048
openssl rsa -in private.pem -pubout -outform DER -out pub.der
base64 -i pub.der            # -> the "key" field (line-wrapped here, keep it one line)
rm private.pem pub.der
```

The fixed `key` keeps the id stable across loads, so the native-messaging host
(Task 5) can whitelist this id.

## The run bar

Every run with `browser_use` on the Delegate profile starts its own Chrome (`mcp/browser.py`). The plugin copies this
folder into the run's profile (`<profile>/delegate-extension`), adds a `run.json` (`{"run_id", "ui"}`: the run and the
dashboard address from `config.json`) and loads it over Chrome's DevTools pipe (`Extensions.loadUnpacked`; branded
Chrome ignores `--load-extension`). `background.js` reads `run.json`; `runbar.js` asks it every 3 seconds for
`<ui>/bridge/bar?run_id=<id>` and draws workflow, run, step, model, elapsed time, cost and status. **Open run** and
**Chat** post to `<ui>/bridge/open`, and the dashboard opens the page in the user's default browser, so the agent's
window gets no new tab. This folder itself has no `run.json`, so a copy loaded into your own Chrome never shows the bar.

`runbar.js` also draws the **agent pointer** in those windows: a cursor in the accent colour that follows the real
pointer events the agent's input causes and ripples on each press. Its host has `pointer-events: none` and it only
listens, so it can never take a click from the page. (`mcp/browser_helpers.py` is what makes the agent's clicks, hovers
and drags real pointer input.)

The page is pushed down by the bar's height (`margin-top` on `<html>`), so nothing in the normal flow is covered. A
page header that is `position: fixed` at the very top still sits under the bar.

## Load unpacked (for development)

1. Open `chrome://extensions`.
2. Turn on **Developer mode**.
3. **Load unpacked** and pick this `extension/` folder.
4. Name a tab by hand from the service-worker console:
   `setAgentTab(123, {agent: "thread-7", workflow: "quick-task", model: "flash", run_id: "r1"})`.
