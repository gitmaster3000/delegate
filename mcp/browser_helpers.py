"""Real pointer input for delegate browser agents. browser-use loads this file as <workspace>/agent_helpers.py and puts
its public names over its own helpers, so agent code in browser_exec gets these (mcp/browser.py installs it).

browser-use's own click_at_xy sends a trusted press and release but no pointer move, and it has no hover or drag. A
script click (`js("el.click()")`) is not input at all: the page gets a lone `click` event, so a control that listens
to pointer events (a slider, a video seek bar) does the wrong thing. Here every click, hover and drag moves the real
pointer to the target first (CDP Input.dispatchMouseEvent), and js() refuses the obvious ways of acting by script."""
import json, os, re, sys, time

from browser_harness import helpers as _h

_cdp, _js, _sleep, _now = _h.cdp, _h.js, time.sleep, time.monotonic
_at = []   # where the pointer is now: [x, y]
_STEP_PX, _STEP_S = 20, 0.012

_SYNTHETIC = (
    (r"\.click\s*\(", "click_at_xy(x, y)"),
    (r"dispatchEvent\s*\(", "click_at_xy(x, y), drag(x1, y1, x2, y2) or press_key(key)"),
    (r"\.(requestSubmit|submit)\s*\(", "click_at_xy on the submit button, or press_key('Enter')"),
    (r"\.(play|pause)\s*\(", "click_at_xy on the player's own button"),
)


def _synthetic(expression):
    """Why this script is refused, or None when it only reads."""
    for pattern, tool in _SYNTHETIC:
        if re.search(pattern, str(expression)):
            return ("refused: js() is only for reading the page. Use real input instead: " + tool + ". Read the element's position "
                    "with getBoundingClientRect() and act on its centre. If real input does not work, report that; do not use script.")
    return None


def js(expression, target_id=None):
    """Read the page: evaluate JavaScript and return its value. Not for acting on the page."""
    if sys._getframe(1).f_globals.get("__name__") != "browser_harness.helpers":   # browser-use's own helpers may fire events
        why = _synthetic(expression)
        if why:
            raise RuntimeError(why)
    return _js(expression, target_id)


MAX_WAIT_S = 120   # one call never blocks longer: the tool call itself has a time limit
_MONITOR = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "browser_monitor.js")).read()
_mon = {"added": False, "events": []}


def _poll(media):
    """What the page monitor recorded since the last look; puts the monitor in the page when it is not there."""
    try:
        got = _js("window.__delegateMon ? JSON.stringify(window.__delegateMon.drain()) : null")
        if got is None:
            source = "window.__delegateMonConfig = " + json.dumps({"media": bool(media)}) + ";\n" + _MONITOR
            if not _mon["added"]:   # for every later page of this tab too
                _cdp("Page.addScriptToEvaluateOnNewDocument", source=source)
                _mon["added"] = True
            _js(source)
            return []
        return json.loads(got)
    except Exception:   # the page is in the middle of loading: look again next second
        return []


def wait_for_event(timeout=60, media=True):
    """Wait up to `timeout` seconds and return early only when something a visitor would notice goes wrong: an error in
    the page, a failed or 4xx/5xx request, an error page, the page freezing, content jumping, and (media=True) audio or
    video stalling, failing or ending. Returns {"quiet": True, "events": []} when nothing happened. Use this instead of
    looking at the page again and again."""
    end = _now() + min(float(timeout), MAX_WAIT_S)
    while True:
        events = _poll(media)
        if events:
            _sleep(1)   # what goes wrong together arrives together: an error and the failed request behind it
            events += _poll(media)
            break
        if _now() >= end:
            break
        _sleep(1)
    _mon["events"] += events
    try:
        url = _js("location.href")
    except Exception:
        url = None
    return {"quiet": not events, "events": events, "url": url}


def monitor_events():
    """Every event wait_for_event has returned so far, for the report."""
    return list(_mon["events"])


_new_tab, _switch_tab = _h.new_tab, _h.switch_tab


def _own_chrome():
    """True in a Chrome the plugin started for this run (the MCP entry sets BU_CDP_URL); False in the user's own Chrome."""
    return bool(os.environ.get("BU_CDP_URL"))


def switch_tab(target, activate=None):
    """Attach to a tab. In the run's own Chrome it also becomes the visible tab: Chrome draws no frames for a hidden
    tab, so pointer moves would hang there and nobody could watch. In the user's own Chrome the visible tab is left alone."""
    return _switch_tab(target, activate=_own_chrome() if activate is None else activate)


def new_tab(url="about:blank"):
    """Open `url` in a tab and attach to it (shown on screen in the run's own Chrome)."""
    target = _new_tab(url)
    if _own_chrome():
        try:
            _cdp("Target.activateTarget", targetId=target)
        except Exception:
            pass
    return target


def _move(x, y, **held):
    """Glide the real pointer in a straight line to (x, y); the page sees every pointermove on the way."""
    x0, y0 = _at or (x, y)
    steps = max(1, min(25, int(max(abs(x - x0), abs(y - y0)) // _STEP_PX)))
    for i in range(1, steps + 1):
        px, py = (x, y) if i == steps else (round(x0 + (x - x0) * i / steps, 1), round(y0 + (y - y0) * i / steps, 1))
        _cdp("Input.dispatchMouseEvent", type="mouseMoved", x=px, y=py, **held)
        _sleep(_STEP_S)
    _at[:] = [x, y]


def hover_at_xy(x, y):
    """Move the real pointer over (x, y) and leave it there (menus, tooltips, hover states)."""
    _move(x, y)


def click_at_xy(x, y, button="left", clicks=1):
    """Move the real pointer to (x, y), then press and release there. clicks=2 is a double click."""
    _move(x, y)
    _sleep(0.05)
    for n in range(1, clicks + 1):
        _cdp("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button=button, clickCount=n)
        _cdp("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button=button, clickCount=n)


def drag_path(points):
    """Press at the first (x, y), move through the others with the button held, release at the last."""
    (x, y), rest = points[0], points[1:]
    _move(x, y)
    _sleep(0.05)
    _cdp("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1)
    for x, y in rest:
        _move(x, y, button="left", buttons=1)
    _cdp("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", clickCount=1)


def drag(x1, y1, x2, y2):
    """Drag with the real pointer from (x1, y1) to (x2, y2): sliders, seek bars, drag and drop."""
    drag_path([(x1, y1), (x2, y2)])
