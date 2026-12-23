#!/usr/bin/env python3
"""Guided setup: the facts and actions the setup guide (Claude Sonnet on the user's own subscription) needs.

The dashboard's Setup page and the `delegate-setup` skill both call these functions. Nothing here installs anything or
starts Chrome; it reads and writes settings through capabilities/recommend and, for the guide, runs engine.AGENTS_SH.
The OpenRouter key is never read, returned or logged here: status() only says whether one is set. `home` is only passed
in tests, so reading recent chats never touches the real home folder in a test.
CLI: setup.py status | guide | save-profile <json> | use-git yes|no | choose-models <json> | recent-chats [--consent] | suggest | create <name>..."""
import json, os, re, shutil, subprocess, sys

import capabilities, engine, recommend

SESSION = "ses_delegatesetup"
TITLE = "Delegate setup"
TEMPLATES = os.path.join(engine.PLUGIN, "workflows", "templates")
SKILL = os.path.join(engine.PLUGIN, "skills", "delegate-setup", "SKILL.md")
TEMPLATE_FOR = {"code": "write-review", "writing": "draft-feedback", "browsing": "research-browse"}
WHY = {
    "code": "Writes a change and has a second model review it, up to 3 rounds.",
    "writing": "One model drafts and another critiques it, until the draft is good enough.",
    "browsing": "Looks something up on the web in its own browser tab and brings back the answer.",
}
SECRET = re.compile(r"(?i)(sk-[a-z0-9-]{8,}|api[_-]?key|token|password|secret)")


class SetupError(Exception):
    pass


def _have_claude():
    """True when the Claude Code CLI is on PATH. Small and patchable so tests never look at the real PATH."""
    return bool(shutil.which("claude"))


def _prefs():
    return capabilities.load().get("preferences") or {}


def _save_prefs(update):
    caps = capabilities.load()
    prefs = caps.setdefault("preferences", {})
    prefs.update(update)
    capabilities.save(caps)
    return prefs


def _user_workflows():
    d = engine.USER_WORKFLOWS
    if not os.path.isdir(d): return []
    return sorted(f[:-5] for f in os.listdir(d) if f.endswith(".yaml"))


def _key_set():
    try: return bool(engine._openrouter_key()[1])
    except Exception: return False


def _selftest_ok():
    try: return bool(json.load(open(os.path.join(engine.STATE, "selftest.json"))).get("ok"))
    except (OSError, ValueError): return False


def status():
    """Where setup stands, for the page's step list and for the guide to resume. Never returns the key."""
    prefs = _prefs()
    defaults = prefs.get("defaults") or {}
    claude = _have_claude()
    profile = bool(prefs.get("name") or prefs.get("role"))
    models = bool(defaults.get("task_model") and defaults.get("reviewer"))
    workflows = len(_user_workflows())
    key, browser = _key_set(), _selftest_ok()
    if not profile: nxt = "claude" if claude else "about"
    elif not models: nxt = "models"
    elif not workflows: nxt = "workflows"
    elif not key: nxt = "key"
    elif not browser: nxt = "check"
    else: nxt = "finished"
    return {"claude": claude, "profile": profile, "models": models, "workflows": workflows,
            "key": key, "browser": browser, "done": nxt == "finished", "next": nxt}


def start_guide():
    """Start (or restart) the guide session with the skill text as its brief. Without the Claude CLI, ok is false and
    the page offers the plain form instead; `fix` says how to get the guide."""
    if not _have_claude():
        return {"session": SESSION, "ok": False,
                "fix": "install Claude Code (claude.ai/code) and sign in, then press Start again, or use the form below"}
    try: brief = open(SKILL).read()
    except OSError:
        brief = "Run the delegate setup: ask what the person does, pick a model, suggest workflows, point to the key field, run the checks."
    os.makedirs(engine.STATE, exist_ok=True)
    brief_path = os.path.join(engine.STATE, "setup-brief.md")
    open(brief_path, "w").write(brief)
    try:
        subprocess.run([engine.AGENTS_SH, "run", "-b", "-m", "sonnet", "-t", "sh", "-d", engine.STATE,
                        "-s", SESSION, "-T", TITLE, brief_path], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        return {"session": SESSION, "ok": False, "fix": f"the guide could not start ({e}); use the form below"}
    return {"session": SESSION, "ok": True, "fix": ""}


def save_profile(answers):
    """Store what the person does and what they want help with, then return one recommendation per chosen job."""
    a = answers if isinstance(answers, dict) else {}
    name = a.get("name")
    if not isinstance(name, str) or not name.strip(): raise SetupError("please tell me how you would like to be called")
    role = a.get("role") or ""
    if not isinstance(role, str): raise SetupError("`role` must be text")
    work = a.get("work")
    if work is None: work = list(recommend.JOBS)
    if not isinstance(work, list) or any(w not in recommend.JOBS for w in work):
        raise SetupError("`work` must be a list of: " + ", ".join(recommend.JOBS))
    prio = a.get("priority")
    if prio is not None and prio not in recommend.PRIORITIES: raise SetupError("priority must be cheap, balanced or best")
    try: budget = float(a.get("daily_budget_usd") or 0)
    except (TypeError, ValueError): raise SetupError("daily_budget_usd must be a number")
    update = {"name": name.strip(), "role": role, "work": work, "jobs": work, "priority": prio,
              "daily_budget_usd": budget, "private": bool(a.get("private"))}
    if "use_git" in a:   # left out: keep what is stored (git stays on by default)
        if not isinstance(a["use_git"], bool): raise SetupError("use_git must be true or false")
        update["use_git"] = a["use_git"]
    stored = _save_prefs(update)
    return recommend.recommend(stored, stored.get("overrides") or {})


def choose_models(task_model, reviewer, overrides=None):
    """Store the default task model and reviewer the New task box and the templates use, plus any per-job overrides."""
    for label, v in (("task_model", task_model), ("reviewer", reviewer)):
        if not isinstance(v, str) or not v.strip(): raise SetupError(f"{label} must be a model name")
    if overrides is not None and not isinstance(overrides, dict): raise SetupError("overrides must be a mapping")
    return _save_prefs({"defaults": {"task_model": task_model.strip(), "reviewer": reviewer.strip()},
                        "overrides": overrides or {}})["defaults"]


def _clean(text):
    """Drop anything that looks like a secret; never return key-looking text."""
    return "" if (not isinstance(text, str) or SECRET.search(text)) else text.strip()


def _user_text(content):
    """The text of a user turn: a plain string, or a list of text blocks (tool results give nothing)."""
    if isinstance(content, str): return content
    if isinstance(content, list):
        return "\n".join(b["text"] for b in content
                         if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)).strip()
    return ""


def recent_chats(limit=15, consent=False, home=None):
    """Titles and first user messages of the newest Claude Code chats, for suggesting workflows. Opt-in: without
    consent it returns [] and reads nothing. Only the project, title and first message (<=200 chars) are returned;
    anything that looks like a secret is dropped."""
    if not consent: return []
    home = home or os.path.expanduser("~")
    root = os.path.join(home, ".claude", "projects")
    files = []
    for project in os.listdir(root) if os.path.isdir(root) else []:
        d = os.path.join(root, project)
        if not os.path.isdir(d): continue
        for f in os.listdir(d):
            if not f.endswith(".jsonl"): continue
            try: files.append((os.path.getmtime(os.path.join(d, f)), project, os.path.join(d, f)))
            except OSError: continue
    files.sort(reverse=True)
    out = []
    for _, project, p in files:
        if len(out) >= max(0, int(limit)): break
        title, first = "", ""
        try:
            for line in open(p):
                try: obj = json.loads(line)
                except ValueError: continue
                if not isinstance(obj, dict): continue
                if not title and obj.get("type") == "summary" and isinstance(obj.get("summary"), str):
                    title = _clean(obj["summary"])
                if not first and obj.get("type") == "user":
                    text = _user_text((obj.get("message") or {}).get("content"))
                    if text: first = _clean(text)[:200]
                if title and first: break
        except OSError:
            continue
        out.append({"project": project, "title": title, "first_message": first})
    return out


def fill_template(name, task_model, reviewer):
    """Put plain model names into a template before the YAML is ever validated; `{{vars.x}}` stays as it is."""
    with open(os.path.join(TEMPLATES, name + ".yaml.tmpl")) as f: text = f.read()
    return text.replace("{{task_model}}", task_model).replace("{{reviewer}}", reviewer)


def suggest_workflows(prefs):
    """Fill the templates with the chosen task model and reviewer. Every result passes engine.validate."""
    prefs = prefs if isinstance(prefs, dict) else {}
    defaults = prefs.get("defaults") or {}
    task_model, reviewer = str(defaults.get("task_model") or "flash"), str(defaults.get("reviewer") or "gemini")
    out = []
    for job in prefs.get("work") or prefs.get("jobs") or list(recommend.JOBS):
        name = TEMPLATE_FOR.get(job)
        if not name or any(s["name"] == name for s in out): continue
        text = fill_template(name, task_model, reviewer)
        engine.validate(engine.parse(text))
        out.append({"name": name, "why": WHY.get(job, ""), "yaml": text})
    return out


def create_workflows(names):
    """Write the chosen workflows into the user's folder. Never overwrites; returns the ones it wrote."""
    by_name = {s["name"]: s for s in suggest_workflows(_prefs())}
    os.makedirs(engine.USER_WORKFLOWS, exist_ok=True)
    written = []
    for name in names or []:
        if name not in by_name: continue
        path = os.path.join(engine.USER_WORKFLOWS, name + ".yaml")
        if os.path.exists(path): continue
        with open(path, "w") as f: f.write(by_name[name]["yaml"])
        written.append(name)
    return written


def main(argv=None):
    argv = list(argv if argv is not None else sys.argv[1:])
    cmd = argv[0] if argv else "status"
    try:
        if cmd == "status": out = status()
        elif cmd == "guide": out = start_guide()
        elif cmd == "save-profile": out = save_profile(json.loads(argv[1]))
        elif cmd == "use-git": out = {"use_git": capabilities.set_use_git({"yes": True, "no": False}[argv[1]])}
        elif cmd == "choose-models": out = choose_models(**json.loads(argv[1]))
        elif cmd == "recent-chats": out = recent_chats(consent="--consent" in argv)
        elif cmd == "suggest": out = suggest_workflows(_prefs())
        elif cmd == "create": out = create_workflows(argv[1:])
        else:
            print(json.dumps({"ok": False, "errors": [f"unknown command '{cmd}'"]})); return 2
    except (SetupError, capabilities.CapsError, ValueError, IndexError, KeyError) as e:
        print(json.dumps({"ok": False, "errors": [str(e)]})); return 1
    print(json.dumps(out, indent=1)); return 0


if __name__ == "__main__":
    sys.exit(main())
