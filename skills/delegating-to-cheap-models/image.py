#!/usr/bin/env python3
"""Image generation through OpenRouter. Called by `agents.sh image` (run by an agent so it shows in the UI).
Usage: image.py -m model -o outdir -n count [-r ref.png] -f promptfile
Prints saved PNG paths to stdout and one "[image] model=... cost_usd=..." line."""
import argparse, base64, json, os, sys, time, urllib.error, urllib.request

ap = argparse.ArgumentParser()
ap.add_argument("-m", default="google/gemini-nano-banana-2.1")
ap.add_argument("-o", default=".")
ap.add_argument("-n", type=int, default=1)
ap.add_argument("-r", default="")
ap.add_argument("-f", required=True)
a = ap.parse_args()

key = os.environ.get("OPENROUTER_API_KEY")
if key and key.startswith("${"): key = None   # a plugin setting that was never filled in
here = os.path.dirname(os.path.abspath(__file__))
state = os.environ.get("DELEGATE_STATE") or os.path.expanduser("~/.local/state/delegate")
for envf in (os.path.join(state, ".env"), os.path.join(here, "..", "..", ".env"), os.path.expanduser("~/.config/qove/openrouter.env")):
  if not key and os.path.exists(envf):
    for line in open(envf):
        line = line.strip()
        if line.startswith("export "): line = line[7:]
        if line.startswith("OPENROUTER_API_KEY="): key = line.split("=", 1)[1].strip().strip("'\"")
if not key: sys.exit("[image] OPENROUTER_API_KEY not set")
os.makedirs(a.o, exist_ok=True)
prompt = open(a.f).read()
content = [{"type": "text", "text": prompt}]
if a.r:
    mime = "image/png" if a.r.lower().endswith(".png") else "image/jpeg"
    content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64," + base64.b64encode(open(a.r, "rb").read()).decode()}})
total = 0.0
for i in range(1, a.n + 1):
    body = {"model": a.m, "modalities": ["image", "text"], "messages": [{"role": "user", "content": content}]}
    req = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions", json.dumps(body).encode(),
                                 {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        d = json.load(urllib.request.urlopen(req, timeout=300))
    except urllib.error.HTTPError as e:
        sys.exit(f"[image] HTTP {e.code}: {e.read().decode()[:400]}")
    msg = d["choices"][0]["message"]
    imgs = msg.get("images") or []
    if not imgs: sys.exit("[image] no image returned: " + (msg.get("content") or "")[:400])
    for k, im in enumerate(imgs):
        path = os.path.abspath(os.path.join(a.o, f"img-{int(time.time())}-{i}-{k}.png"))
        open(path, "wb").write(base64.b64decode(im["image_url"]["url"].split(",", 1)[1]))
        print(path)
    total += (d.get("usage") or {}).get("cost") or 0
print(f"[image] model={a.m} images={a.n} cost_usd={total:.4f}")
