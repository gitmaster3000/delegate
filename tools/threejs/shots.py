#!/usr/bin/env python3
"""Render a three.js asset without opening a window: six views on one sheet, its measurements, and a GLB.

    shots.py <asset_dir> [--entry asset.js] [--out <asset_dir>/out] [--up z|y] [--timeout 90]

<asset_dir>/<entry> is an ES module that exports build(): it returns a THREE.Object3D (or a promise of one). It may
import "three" and "three/addons/...", and other modules of its own folder by relative path.
Written to --out: sheet.png (six labelled views), report.json (size of the whole and of every mesh), asset.glb.
Prints the measurements. Last line: `SHOTS: OK` or `SHOTS: FAIL <why>`; exit code 0 or 1.

three.js is installed once with npm into the delegate state folder. Chrome runs headless with a throwaway profile
and talks only to a server on 127.0.0.1 that this script starts and stops.
"""
import argparse, http.server, json, mimetypes, os, shutil, subprocess, sys, tempfile, threading

THREE_VERSION = "0.187.0"
HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.environ.get("DELEGATE_STATE") or os.path.expanduser("~/.local/state/delegate")
WRITES = ("sheet.png", "report.json", "asset.glb")
TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".html": "text/html", ".json": "application/json", ".wasm": "application/wasm"}


def find(names, places):
    for n in names:
        hit = shutil.which(n)
        if hit: return hit
    return next((p for p in map(os.path.expanduser, places) if os.access(p, os.X_OK)), None)


def three_dir():
    """The installed three.js package; installed on first use."""
    base = os.path.join(STATE, "tools", "three-" + THREE_VERSION)
    pkg = os.path.join(base, "node_modules", "three")
    if os.path.isfile(os.path.join(pkg, "build", "three.module.js")): return pkg
    npm = find(["npm"], ["~/.local/bin/npm", "/opt/homebrew/bin/npm", "/usr/local/bin/npm"])
    if not npm: raise RuntimeError("npm was not found; three.js cannot be installed")
    os.makedirs(base, exist_ok=True)
    env = {**os.environ, "PATH": os.path.dirname(npm) + os.pathsep + os.environ.get("PATH", "")}   # npm needs node beside it
    p = subprocess.run([npm, "install", "--prefix", base, "--no-audit", "--no-fund", "--silent", "three@" + THREE_VERSION], capture_output=True, text=True, timeout=300, env=env)
    if not os.path.isfile(os.path.join(pkg, "build", "three.module.js")):
        raise RuntimeError("npm could not install three.js: " + (p.stderr or p.stdout).strip()[-300:])
    return pkg


def chrome():
    hit = os.environ.get("CHROME") or find(["google-chrome", "chromium", "chromium-browser", "chrome"], [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"])
    if not hit: raise RuntimeError("no Chrome, Chromium, Edge or Brave was found (set CHROME to the program)")
    return hit


def serve(roots, out_dir, done):
    """A server for one render: GET from the three roots, POST of the results into out_dir. `done` gets the page's last word."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def do_GET(self):
            head, _, rest = self.path.split("?")[0].lstrip("/").partition("/")
            base = roots.get(head)
            path = os.path.realpath(os.path.join(base, rest)) if base else None
            if not path or not (path == base or path.startswith(base + os.sep)) or not os.path.isfile(path):
                self.send_error(404); return
            body = open(path, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", TYPES.get(os.path.splitext(path)[1]) or mimetypes.guess_type(path)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers(); self.wfile.write(body)

        def do_POST(self):
            name = self.path.split("?")[0].rsplit("/", 1)[-1]
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if name in WRITES: open(os.path.join(out_dir, name), "wb").write(body)
            elif name == "done": done.append(body.decode("utf-8", "replace")); done_event.set()
            else: self.send_error(404); return
            self.send_response(204); self.end_headers()

    done_event = threading.Event()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, done_event


def render(asset_dir, entry, out_dir, up, timeout):
    asset_dir = os.path.realpath(asset_dir)
    if not os.path.isfile(os.path.join(asset_dir, entry)): raise RuntimeError("%s has no %s" % (asset_dir, entry))
    os.makedirs(out_dir, exist_ok=True)
    for name in WRITES:                     # a failed render must not leave the last one's files behind as if they were new
        if os.path.exists(os.path.join(out_dir, name)): os.remove(os.path.join(out_dir, name))
    done = []
    server, done_event = serve({"viewer": os.path.realpath(HERE), "three": os.path.realpath(three_dir()), "asset": asset_dir}, out_dir, done)
    profile = tempfile.mkdtemp(prefix="shots-chrome-")
    url = "http://127.0.0.1:%d/viewer/viewer.html?entry=%s&up=%s" % (server.server_address[1], entry, up)
    browser = subprocess.Popen([chrome(), "--headless=new", "--user-data-dir=" + profile, "--no-first-run", "--no-default-browser-check", "--disable-extensions",
                                "--enable-unsafe-swiftshader", "--window-size=1280,900", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if not done_event.wait(timeout): raise RuntimeError("no result after %d s (build() never finished, or the page could not load)" % timeout)
    finally:
        browser.terminate()
        try: browser.wait(5)
        except subprocess.TimeoutExpired: browser.kill()
        server.shutdown(); shutil.rmtree(profile, ignore_errors=True)
    if not done[0].startswith("OK"): raise RuntimeError(done[0][:1500])
    missing = [n for n in WRITES if not os.path.isfile(os.path.join(out_dir, n))]
    if missing: raise RuntimeError("the page did not send " + ", ".join(missing))
    return json.load(open(os.path.join(out_dir, "report.json")))


def table(report, limit=80):
    xyz = lambda v: "%8.1f %8.1f %8.1f" % tuple(v)
    lines = ["Up axis %s. Whole asset: size %s | min %s | max %s" % (report["up"], xyz(report["size"]), xyz(report["min"]), xyz(report["max"])),
             "%d meshes, %d triangles" % (len(report["meshes"]), report["triangles"]),
             "%-34s %-26s %-26s %8s  %s" % ("mesh", "min x y z", "max x y z", "tris", "materials, userData")]
    for m in report["meshes"][:limit]:
        lines.append("%-34s %s %s %8d  %s" % ((m["name"] or "(no name)")[:34], xyz(m["min"]), xyz(m["max"]), m["triangles"], ", ".join(m.get("materials") or []) + ("  " + json.dumps(m["userData"]) if m["userData"] else "")))
    if len(report["meshes"]) > limit: lines.append("... and %d more (all of them are in report.json)" % (len(report["meshes"]) - limit))
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("asset_dir"); ap.add_argument("--entry", default="asset.js"); ap.add_argument("--out")
    ap.add_argument("--up", choices=("z", "y"), default="z"); ap.add_argument("--timeout", type=int, default=90)
    a = ap.parse_args()
    out = a.out or os.path.join(a.asset_dir, "out")
    try:
        report = render(a.asset_dir, a.entry, out, a.up, a.timeout)
    except Exception as e:
        print("SHOTS: FAIL " + str(e)); return 1
    print(table(report))
    print("Files: " + " ".join(os.path.join(out, n) for n in WRITES))
    print("SHOTS: OK"); return 0


if __name__ == "__main__":
    sys.exit(main())
