#!/usr/bin/env python3
"""Model recommendation: a small hand-written table that maps the dashboard preference form to one model per job.

The preference form gives a daily budget, a priority (cheap/balanced/best), the job kinds and a privacy switch.
`recommend` returns one `{model, why, tested}` entry per selected job; a per-job override (from the dashboard)
wins. Only flash is tested for browsing (the spike); anything else picked for browsing is labelled untested.
Pure functions; the dashboard endpoint stores overrides in capabilities.json under `preferences.overrides`."""

JOBS = ("code", "writing", "browsing", "images")
PRIORITIES = ("cheap", "balanced", "best")
PREFS_FIELDS = {"daily_budget_usd": float, "priority": PRIORITIES, "jobs": JOBS, "private": bool}

# model, why -- one plain sentence each; flash is the only browsing pick proven in the spike.
TABLE = {
    "code": {
        "cheap":    ("flash", "Flash is the cheapest model that still writes and fixes code well."),
        "balanced": ("pro", "Pro costs a little more and writes noticeably better code."),
        "best":     ("opus", "Claude Opus is the strongest coder available here."),
    },
    "writing": {
        "cheap":    ("flash", "Flash is cheap and writes clear short prose."),
        "balanced": ("gemini", "Gemini handles long documents and drafts at a low price."),
        "best":     ("opus", "Claude Opus gives the best long-form writing when quality matters most."),
    },
    "browsing": {
        "cheap":    ("flash", "Flash is the only model tested for browsing; it drove Chrome in the spike."),
        "balanced": ("flash", "Flash is the only model tested for browsing; it drove Chrome in the spike."),
        "best":     ("pro", "Pro reasons better on hard pages and may handle more of them"),
    },
    "images": {
        "cheap":    ("google/gemini-nano-banana-2.1", "Gemini Nano Banana is the cheap image model here."),
        "balanced": ("google/gemini-nano-banana-2.1", "Gemini Nano Banana is the image model here."),
        "best":     ("google/gemini-nano-banana-2.1", "Gemini Nano Banana is the best image model available here."),
    },
}

# Models that only run through OpenRouter (the whole cost leaves your machine) and the Claude-subscription
# model that replaces each job when the privacy switch is on. Images have no Claude alternative.
OPENROUTER_ONLY = {"flash", "pro", "gemini", "openrouter/z-ai/glm-5.3-flash", "openrouter/z-ai/glm-5.3"}
CLAUDE_ALT = {"code": {"cheap": "haiku", "balanced": "sonnet", "best": "opus"},
              "writing": {"cheap": "haiku", "balanced": "sonnet", "best": "opus"},
              "browsing": {"cheap": "haiku", "balanced": "sonnet", "best": "opus"}}
PRIVATE_WHY = "Private mode keeps this work on your Claude subscription, off OpenRouter."
OWN_WHY = "You set this model yourself in the preferences form."
UNTESTED = "not tested for browsing yet"


def _priority(prefs):
    """A valid priority, else guessed from a small daily budget, else balanced."""
    if prefs.get("priority") in PRIORITIES:
        return prefs["priority"]
    try:
        b = float(prefs.get("daily_budget_usd") or 0)
    except (TypeError, ValueError):
        b = 0
    return "cheap" if 0 < b < 1 else "balanced"


def _jobs(prefs):
    """The selected job kinds, in the table's order; a missing or unusable list means every job."""
    if "jobs" not in prefs or not isinstance(prefs["jobs"], (list, tuple)):
        return list(JOBS)
    return [j for j in JOBS if j in prefs["jobs"]]


def _choose(job, prio, private):
    """The (model, why) for one job, before the browsing and override rules."""
    model, why = TABLE[job][prio]
    if private and job in CLAUDE_ALT and model in OPENROUTER_ONLY:
        return CLAUDE_ALT[job][prio], PRIVATE_WHY
    return model, why


def _override(entry, over):
    """The user's own model for this job wins; a bare alias keeps the recommended reason."""
    if isinstance(over, str) and over:
        return over, OWN_WHY
    if isinstance(over, dict) and over.get("model"):
        return over["model"], over.get("why") or OWN_WHY
    return entry


def _entry(job, model, why):
    """Add the `tested` flag; browsing may only claim tested for flash."""
    if job == "browsing":
        if model == "flash":
            return {"model": model, "why": why, "tested": True}
        return {"model": model, "why": why.rstrip(". ") + "; " + UNTESTED, "tested": False}
    return {"model": model, "why": why, "tested": False}


def recommend(prefs, overrides=None):
    """One `{"model", "why", "tested"}` per selected job. Never raises; junk prefs give the defaults."""
    prefs = prefs if isinstance(prefs, dict) else {}
    overrides = overrides if isinstance(overrides, dict) else {}
    prio, private = _priority(prefs), bool(prefs.get("private"))
    out = {}
    for job in _jobs(prefs):
        model, why = _choose(job, prio, private)
        if job in overrides:
            model, why = _override((model, why), overrides[job])
        out[job] = _entry(job, model, why)
    return out
