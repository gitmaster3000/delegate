"""Read run folders and provide statistics, scorecard, and attention list."""
import json
import os
import re
import sys
import time
from collections import defaultdict

import yaml

import engine
import questions


def _read_json(path):
    """Safely read JSON file, return None if it can't be read."""
    try:
        with open(path) as f:
            return json.load(f)
    except:
        return None


def _read_events(path):
    """Safely read events.jsonl, return list of events."""
    try:
        events = []
        with open(path) as f:
            for line in f:
                try:
                    events.append(json.loads(line))
                except:
                    pass
        return events
    except:
        return []


def _parse_tokens_from_stderr(msg):
    """Parse token count from agent.stderr message."""
    if not msg:
        return 0
    # Match: input=67909 ... output=9602
    m = re.search(r'input=(\d+)', msg)
    input_tokens = int(m.group(1)) if m else 0
    m = re.search(r'output=(\d+)', msg)
    output_tokens = int(m.group(1)) if m else 0
    return input_tokens + output_tokens


def _normalize_error(msg):
    """Normalize error message by replacing digits with #."""
    if not msg:
        return ""
    return re.sub(r'\d+', '#', msg)[:160]  # Limit to 160 chars


def _walk_steps(steps):
    """Recursively walk all steps, including nested ones in loops."""
    for step in steps:
        yield step
        # Recurse into nested steps if present (e.g., inside loops)
        for nested in _walk_steps(step.get("steps", [])):
            yield nested


def _step_durations_from_events(events):
    """Sum each step's duration across all rounds, using step.start/step.end
    timestamp pairs keyed by (step id, run number). A looped step is run
    multiple times with the same id but a fresh `run` counter each time, so
    state.json's single `duration_s` only ever holds the last round's time;
    this sums every round instead."""
    starts = {}
    durations = defaultdict(float)
    for e in events:
        sid = e.get("step")
        if not sid:
            continue
        key = (sid, e.get("run"))
        if e.get("event") == "step.start":
            starts[key] = e.get("ts", 0)
        elif e.get("event") == "step.end" and key in starts:
            durations[sid] += e.get("ts", 0) - starts.pop(key)
    return durations


def _until_step_ids(request):
    """Step ids that some loop's `until` names. state.json drops `until` at
    runtime (see engine.Run._plan), so the only source is the run's original
    workflow YAML in request.json."""
    if not request:
        return set()
    try:
        doc = yaml.safe_load(request.get("yaml", "")) or {}
    except Exception:
        return set()
    ids = set()

    def walk(steps):
        for st in steps or []:
            if isinstance(st, dict):
                u = st.get("until")
                if isinstance(u, dict) and u.get("step"):
                    ids.add(u["step"])
                walk(st.get("steps"))

    walk(doc.get("steps"))
    return ids


def _until_matches(steps, until_ids):
    """Map an until-named step's id to whether its loop matched this run
    (only the last turn of a matched loop matched; the rest did not)."""
    out = {}
    for s in steps:
        if s.get("type") == "loop":
            matched = "matched" in s.get("stopped_on", "")
            for inner in s.get("steps", []):
                if inner.get("id") in until_ids:
                    out[inner["id"]] = matched
            out.update(_until_matches(s.get("steps", []), until_ids))
    return out


def scorecard(run_id):
    """Return scorecard dict for a single run.

    Returns: {run_id, workflow, title, dir, status, outcome, time, models, tokens, cost_usd,
              quota_pct, rounds, errors, work}
    """
    try:
        d = engine.run_dir(run_id)
    except:
        return {"ok": False, "error": f"Run {run_id} not found"}
    if not d:
        return {"ok": False, "error": f"Run {run_id} not found"}

    state = _read_json(os.path.join(d, "state.json"))
    request = _read_json(os.path.join(d, "request.json"))
    events = _read_events(os.path.join(d, "events.jsonl"))

    if not state:
        return {"ok": False, "error": f"Cannot read state for {run_id}"}

    # Basic info
    result = {
        "run_id": run_id,
        "workflow": state.get("name", ""),
        "title": (request.get("title") or "") if request else "",
        "dir": state.get("dir", ""),
        "status": state.get("status", ""),
    }

    # Determine outcome
    outcome = state.get("status", "running")
    if state.get("status") == "passed":
        # Check if any loop was accepted by controller
        has_accepted = any(e.get("event") == "loop.accepted" for e in events)
        if has_accepted:
            outcome = "accepted"
        else:
            # approved: every loop ended on its match, whichever round
            all_matched = all(
                "matched" in step.get("stopped_on", "")
                for step in state.get("steps", [])
                if step.get("type") == "loop"
            )
            outcome = "approved" if all_matched else "not_approved"
    elif state.get("status") == "failed":
        if any(e.get("event") == "loop.exhausted" for e in events):
            outcome = "not_approved"
        elif "time limit" in (state.get("error") or ""):
            outcome = "over_budget"
        else:
            outcome = "failed"
    elif state.get("status") == "stopped":
        outcome = "stopped"

    result["outcome"] = outcome

    # Time
    started = state.get("started", 0)
    ended = state.get("ended")
    wall_s = (ended - started) if ended else 0

    time_data = {
        "wall_s": round(wall_s, 1),
        "agent_s": 0,
        "shell_s": 0,
        "by_step": {}
    }

    # Parse times from steps (walk all steps including nested ones), summing
    # each step's duration across every round it ran (see
    # _step_durations_from_events) instead of just the last round's duration_s.
    # Build step_id -> model and step_id -> duration maps in the same walk,
    # for the models section below.
    step_durations = _step_durations_from_events(events)
    step_to_model = {}
    step_duration_by_id = {}
    for step in _walk_steps(state.get("steps", [])):
        if step.get("type") in ("agent", "shell"):
            sid = step.get("id", "")
            duration = round(step_durations.get(sid, step.get("duration_s", 0)), 1)
            time_data["by_step"][sid] = duration
            step_duration_by_id[sid] = duration
            if step.get("type") == "agent":
                time_data["agent_s"] += duration
                step_to_model[sid] = step.get("model", "")
            elif step.get("type") == "shell":
                time_data["shell_s"] += duration

    result["time"] = time_data

    # Models: turns/tokens/cost_usd from each agent turn's agent.stderr
    # event; seconds/quota_pct from the steps (seconds already summed over
    # rounds above; quota_pct is cumulative on the step itself).
    models = {}
    for event in events:
        if event.get("event") == "agent.stderr":
            step_id = event.get("step", "")
            model = step_to_model.get(step_id)

            if model:
                if model not in models:
                    models[model] = {"turns": 0, "seconds": 0, "tokens": 0, "cost_usd": 0, "quota_pct": 0}
                msg = event.get("msg", "")
                models[model]["turns"] += 1
                models[model]["tokens"] += _parse_tokens_from_stderr(msg)


    for step in _walk_steps(state.get("steps", [])):
        if step.get("type") == "agent":
            model = step.get("model", "")
            if model in models:
                models[model]["seconds"] += step_duration_by_id.get(step.get("id", ""), 0)
                models[model]["quota_pct"] = round(models[model]["quota_pct"] + (step.get("quota_pct") or 0), 2)
                models[model]["cost_usd"] = round(models[model]["cost_usd"] + (step.get("cost_usd") or 0), 4)   # paid models only; a plan's share is quota_pct
                models[model]["seconds"] = round(models[model]["seconds"], 1)

    result["models"] = models

    # Totals
    result["tokens"] = sum(m["tokens"] for m in models.values())
    result["cost_usd"] = state.get("cost_usd", 0)
    result["quota_pct"] = state.get("quota_pct", 0)

    # Rounds
    rounds = {}
    for step in state.get("steps", []):
        if step.get("type") == "loop":
            loop_id = step.get("id", "")
            stopped = step.get("stopped_on", "")
            ended = "matched" if "matched" in stopped else ("exhausted" if "exhausted" in stopped else ("accepted" if "accepted" in stopped else "stopped"))
            rounds[loop_id] = {
                "used": step.get("iteration") or 1,
                "max": step.get("max", 1),
                "ended": ended
            }
    result["rounds"] = rounds

    # Errors
    errors = {
        "failed_steps": len([s for s in _walk_steps(state.get("steps", [])) if s.get("status") == "failed"]),
        "timeouts": len([e for e in events if e.get("exit") == 124]),
        "nudges": len([e for e in events if e.get("event") == "step.nudge"]),
        "exhausted_loops": len([e for e in events if e.get("event") == "loop.exhausted"]),
        "last": []
    }

    # Collect error messages, raw (stats() normalizes digits/run ids later
    # when it groups the same error across many runs; a single run's own
    # scorecard should show the real message).
    error_msgs = []
    for event in events:
        if event.get("event") == "run.failed":
            msg = event.get("msg", "")
            if msg:
                error_msgs.append(msg[:160])
        elif event.get("event") == "step.end" and event.get("exit", 0) != 0:
            msg = event.get("msg", "")
            if msg:
                error_msgs.append(msg[:160])

    errors["last"] = error_msgs[-5:]  # Up to 5 errors
    result["errors"] = errors

    # Work (git diff)
    work = None
    if state.get("base_tree") and state.get("branch"):
        try:
            import subprocess
            result_diff = subprocess.run(
                ["git", "diff", "--shortstat", state.get("base_tree"), state.get("branch")],
                cwd=state.get("dir", ""),
                capture_output=True,
                text=True,
                timeout=5
            )
            if result_diff.returncode == 0:
                output = result_diff.stdout.strip()
                if output:
                    # Parse: " 2 files changed, 355 insertions(+), 2 deletions(-)"
                    m = re.search(r'(\d+) files? changed', output)
                    files = int(m.group(1)) if m else 0
                    m = re.search(r'(\d+) insertions?', output)
                    insertions = int(m.group(1)) if m else 0
                    m = re.search(r'(\d+) deletions?', output)
                    deletions = int(m.group(1)) if m else 0
                    work = {"files": files, "insertions": insertions, "deletions": deletions}
        except:
            pass

    result["work"] = work

    return result


def stats(workflow=None, days=None, dir=None):
    """Return statistics over top-level runs, filtered by workflow, days, and dir.

    Returns: {workflows, steps, failures, runs}
    """
    result = {
        "workflows": [],
        "steps": defaultdict(lambda: {"turns": 0, "seconds": [], "pass": 0, "total": 0}),
        "failures": [],
        "runs": {"count": 0, "from": None, "to": None}
    }

    if not os.path.isdir(engine.RUNS):
        return result

    # Collect all run ids
    run_ids = sorted(os.listdir(engine.RUNS), reverse=True)

    # Process each run
    workflow_stats = defaultdict(lambda: {
        "runs": 0, "passed": 0, "failed": 0, "stopped": 0,
        "times": [], "times_not_passed": [], "costs": [], "tokens_list": [], "round1_passes": 0,
        "total_runs_with_loops": 0, "wasted_time": 0
    })

    error_counter = defaultdict(int)
    # Step-level stats: "step_id:model" -> {turns, seconds[], until_turns, until_matched}
    step_stats = defaultdict(lambda: {"turns": 0, "seconds": [], "until_turns": 0, "until_matched": 0})

    processed_count = 0

    now = time.time()
    cutoff_time = now - (days * 86400) if days else 0

    for run_id in run_ids:
        try:
            card = scorecard(run_id)
        except:
            continue
        if "ok" in card:
            continue

        processed_count += 1
        if processed_count == 1:
            result["runs"]["to"] = run_id
        result["runs"]["from"] = run_id

        # Filter by time
        state = _read_json(os.path.join(engine.RUNS, run_id, "state.json"))
        if not state:
            continue
        request = _read_json(os.path.join(engine.RUNS, run_id, "request.json"))

        started = state.get("started", 0)
        if days and started < cutoff_time:
            continue

        # Filter by dir
        if dir and not (state.get("dir", "").startswith(dir) or state.get("dir", "") == dir):
            continue

        # Filter by workflow
        workflow_name = state.get("name", "")
        if workflow and workflow_name != workflow:
            continue

        # Check if it has parent (skip child runs)
        if state.get("parent"):
            continue

        result["runs"]["count"] += 1

        ws = workflow_stats[workflow_name]
        ws["runs"] += 1
        wall_s = card.get("time", {}).get("wall_s", 0)
        ws["times"].append(wall_s)
        ws["costs"].append(card.get("cost_usd", 0))
        ws["tokens_list"].append(card.get("tokens", 0))

        status = card.get("status", "")
        if status == "passed":
            ws["passed"] += 1
        else:
            ws["times_not_passed"].append(wall_s)
        if status == "failed":
            ws["failed"] += 1
        elif status == "stopped":
            ws["stopped"] += 1

        # Loops: count the run once (not once per loop step) toward
        # total_runs_with_loops, and toward round1_passes only if every loop
        # in it matched without needing a second round.
        loop_steps = [s for s in state.get("steps", []) if s.get("type") == "loop"]
        if loop_steps:
            ws["total_runs_with_loops"] += 1
            if all("matched" in s.get("stopped_on", "") and (s.get("iteration") or 1) == 1 for s in loop_steps):
                ws["round1_passes"] += 1
            for s in loop_steps:
                runs = s.get("runs", 1)
                if runs > 1:
                    ws["wasted_time"] += wall_s * (runs - 1) / runs

        # Collect step-level stats (walk all steps including nested ones).
        # `turns` counts actual invocations (a looped step's `runs`), not
        # just how many historical runs it shows up in; `seconds` reuses
        # the per-run total already summed over rounds in `card["time"]`.
        # A step a loop's `until` names also gets its match share tracked
        # (`until`: a loop's until.step is dropped from state.json at
        # runtime, so it's read from the run's own workflow YAML).
        until_ids = _until_step_ids(request)
        until_matches = _until_matches(state.get("steps", []), until_ids) if until_ids else {}
        by_step = card.get("time", {}).get("by_step", {})
        for step in _walk_steps(state.get("steps", [])):
            if step.get("type") in ("agent", "shell"):
                step_id = step.get("id", "")
                model = step.get("model", "")
                agent = step.get("agent", "") or ""
                if step_id and model:
                    key = (step_id, agent, model)
                    turns = step.get("runs", 1)
                    step_stats[key]["turns"] += turns
                    step_stats[key]["seconds"].append(by_step.get(step_id, step.get("duration_s", 0)))
                    step_stats[key].setdefault("per_turn", []).append(step_stats[key]["seconds"][-1] / max(turns, 1))
                    if step_id in until_matches:
                        step_stats[key]["until_turns"] += turns
                        step_stats[key]["until_matched"] += 1 if until_matches[step_id] else 0

        # Collect errors
        for err in card.get("errors", {}).get("last", []):
            normalized = _normalize_error(err)
            if normalized:
                error_counter[normalized] += 1

    # Format workflow stats
    for workflow_name, ws in sorted(workflow_stats.items(), key=lambda x: sum(x[1]["times"]), reverse=True):
        times = ws["times"]
        costs = ws["costs"]
        tokens_list = ws["tokens_list"]

        median_min = 0
        p90_min = 0
        if times:
            sorted_times = sorted(times)
            median_min = sorted_times[len(sorted_times) // 2] / 60
            p90_idx = int(len(sorted_times) * 0.9)
            p90_min = sorted_times[p90_idx] / 60 if p90_idx < len(sorted_times) else 0

        total_time_h = sum(times) / 3600
        wasted_pct = sum(ws["times_not_passed"]) / sum(times) * 100 if sum(times) > 0 else 0

        pass_pct = ws["passed"] / ws["runs"] * 100 if ws["runs"] > 0 else 0
        round1_pass_pct = ws["round1_passes"] / ws["total_runs_with_loops"] * 100 if ws["total_runs_with_loops"] > 0 else 0

        min_per_passed = None
        if ws["passed"] > 0:
            min_per_passed = sum(times) / ws["passed"] / 60

        usd_per_passed = None
        if ws["passed"] > 0:
            usd_per_passed = sum(costs) / ws["passed"]

        tokens_per_passed = None
        if ws["passed"] > 0:
            tokens_per_passed = sum(tokens_list) // ws["passed"]

        result["workflows"].append({
            "workflow": workflow_name,
            "runs": ws["runs"],
            "passed": ws["passed"],
            "failed": ws["failed"],
            "stopped": ws["stopped"],
            "pass_pct": round(pass_pct, 1),
            "round1_pass_pct": round(round1_pass_pct, 1),
            "median_min": round(median_min, 1),
            "p90_min": round(p90_min, 1),
            "hours": round(total_time_h, 1),
            "hours_not_passed": round(sum(ws["times_not_passed"]) / 3600, 1) if ws["runs"] > ws["passed"] else 0,
            "wasted_pct": round(wasted_pct, 1),
            "cost_usd": round(sum(costs), 4),
            "tokens": sum(tokens_list),
            "min_per_passed": round(min_per_passed, 1) if min_per_passed else None,
            "usd_per_passed": round(usd_per_passed, 4) if usd_per_passed else None,
            "tokens_per_passed": tokens_per_passed,
        })

    # Format step stats
    step_rows = []
    for key, s in sorted(step_stats.items()):
        # Filter: only include steps with at least 3 turns
        if s["turns"] < 3:
            continue

        seconds = s["seconds"]
        per_turn = sorted(s.get("per_turn") or [])
        median_s = per_turn[len(per_turn) // 2] if per_turn else 0   # seconds of one turn, not of a whole run
        hours = sum(seconds) / 3600 if seconds else 0

        step_id, agent, model = key
        row = {
            "step": step_id, "agent": agent, "model": model,
            "turns": s["turns"],
            "median_s": round(median_s, 1),
            "hours": round(hours, 2),
        }
        # pass_pct only for a step a loop's `until` names: the share of its
        # turns that matched (not its own exit status).
        if s["until_turns"] > 0:
            row["pass_pct"] = round(s["until_matched"] / s["until_turns"] * 100, 1)
        step_rows.append(row)

    result["steps"] = sorted(step_rows, key=lambda r: -r["hours"])

    # Format failures
    for err, count in sorted(error_counter.items(), key=lambda x: x[1], reverse=True)[:8]:
        result["failures"].append({"error": err, "count": count})

    return result


def attention(hours=24, quiet_s=600):
    """Return list of runs needing controller attention.

    Returns: [run_id, workflow, title, why, do]
    """
    result = []

    if not os.path.isdir(engine.RUNS):
        return result

    now = time.time()
    cutoff_time = now - (hours * 3600)

    run_ids = sorted(os.listdir(engine.RUNS), reverse=True)

    for run_id in run_ids:
        try:
            card = scorecard(run_id)
        except:
            continue
        if "ok" in card:
            continue

        state = _read_json(os.path.join(engine.RUNS, run_id, "state.json"))
        if not state or state.get("parent"):
            continue

        status = state.get("status", "")
        ended = state.get("ended", 0)

        # An agent of this run, or of one it started, waits for an answer
        asked = [q for q in questions.open_questions(run_id) if q["kind"] == "agent"] if status == "running" else []
        if asked:
            result += [{"run_id": run_id, "workflow": state.get("name", ""), "title": card.get("title", ""), "why": f"an agent asks: {q['question']}", "do": q["do"]} for q in asked]
            continue

        # Running and quiet
        if status == "running":
            events_file = os.path.join(engine.RUNS, run_id, "events.jsonl")
            events_mtime = os.path.getmtime(events_file) if os.path.exists(events_file) else 0
            time_since_event = now - events_mtime
            if time_since_event > quiet_s:
                step_id = state.get("current", "")
                result.append({
                    "run_id": run_id,
                    "workflow": state.get("name", ""),
                    "title": card.get("title", ""),
                    "why": f"step {step_id} has been running {int(time_since_event // 60)} min with no engine event",
                    "do": f"workflow_transcript({run_id}), then workflow_message or workflow_restart"
                })
            continue

        # Waiting for a person
        if status == "waiting":
            w = state.get("waiting") or {}
            signals = w.get("signals") or []
            result.append({
                "run_id": run_id,
                "workflow": state.get("name", ""),
                "title": card.get("title", ""),
                "why": f"waits for a person: {w.get('question', '')}",
                "do": f"workflow_answer({run_id}, <one of: {', '.join(signals)}>)"
            })
            continue

        # Ended and failed
        if ended < cutoff_time:
            continue

        if status == "failed":
            outcome = card.get("outcome", "")
            error = state.get("error") or ""

            if outcome == "not_approved":
                result.append({
                    "run_id": run_id,
                    "workflow": state.get("name", ""),
                    "title": card.get("title", ""),
                    "why": "loop used all rounds",
                    "do": f"workflow_accept({run_id}) or workflow_restart with stronger model"
                })
            elif "time limit" in error or "timeout" in error.lower():
                result.append({
                    "run_id": run_id,
                    "workflow": state.get("name", ""),
                    "title": card.get("title", ""),
                    "why": "failed on time limit",
                    "do": f"workflow_resume({run_id})"
                })
            elif any(k in error.lower() for k in ["402", "429", "limit", "quota", "budget", "balance"]):
                result.append({
                    "run_id": run_id,
                    "workflow": state.get("name", ""),
                    "title": card.get("title", ""),
                    "why": f"limit exceeded: {error}",
                    "do": "raise the limit, then workflow_resume"
                })
            else:
                result.append({
                    "run_id": run_id,
                    "workflow": state.get("name", ""),
                    "title": card.get("title", ""),
                    "why": error,
                    "do": f"workflow_logs({run_id})"
                })

        elif status == "stopped":
            if state.get("paused"):
                result.append({
                    "run_id": run_id,
                    "workflow": state.get("name", ""),
                    "title": card.get("title", ""),
                    "why": "paused",
                    "do": f"workflow_resume({run_id})"
                })

    return result


def changes(seen):
    """What happened to the runs since the last call with this `seen` dict, one line each: ended, waiting for a person,
    a step tried again, started again after a crash. The first call only takes note. `engine.py watch` prints them."""
    first, lines = not seen, []
    needs = None
    for rid in sorted(os.listdir(engine.RUNS)) if os.path.isdir(engine.RUNS) else []:
        try: stamp = os.path.getmtime(os.path.join(engine.RUNS, rid, "state.json"))
        except OSError: continue
        old = seen.get(rid)
        if old and old["stamp"] == stamp and old["status"] not in ("running", "starting"): continue
        st = engine.run_state(rid)
        if st.get("parent"): continue
        now = {"stamp": stamp, "status": st.get("status"), "retries": sum(s.get("retries", 0) for s in _walk_steps(st.get("steps") or [])), "again": engine.auto_resumed(rid),
               "asks": [q["id"] for q in questions.open_questions(rid, st) if q["kind"] == "agent"] if st.get("status") == "running" else []}
        seen[rid] = now
        if first: continue
        was, name = old or {"status": None, "retries": 0, "again": 0, "asks": []}, f"{st.get('title') or st.get('name') or 'run'} ({rid})"
        if now["again"] > was["again"]: lines.append(f"started again after a crash: {name}")
        if now["retries"] > was["retries"]: lines.append(f"tried again after a technical failure: {name}, step {st.get('current')}")
        lines += [f"an agent asks: {name}, step {q['step']}: {q['question']}; {q['do']}" for q in questions.open_questions(rid, st) if q["id"] in now["asks"] and q["id"] not in was["asks"]]
        if now["status"] == was["status"] or now["status"] in ("running", "starting"): continue
        if needs is None: needs = {a["run_id"]: a for a in attention()}
        why = needs.get(rid)
        lines.append(f"{now['status']}: {name}" + (f"; {why['why']}; {why['do']}" if why else f"; {st['error']}" if st.get("error") else ""))
    seen.setdefault("", {"stamp": 0, "status": "", "retries": 0, "again": 0})   # a first look at no runs still counts as one
    return lines


def _in_step_s(state):
    """Seconds since the run's current step started, or 0 if there is none."""
    current = state.get("current") if state else None
    if not current:
        return 0
    for step in _walk_steps(state.get("steps", [])):
        if step.get("id") == current and step.get("started"):
            return round(time.time() - step["started"], 1)
    return 0


def wait(run_id, timeout_s=120):
    """Wait for run to change, return status and events.

    Returns: {changed, status, current, events, in_step_s}
    """
    try:
        d = engine.run_dir(run_id)
    except:
        return {"changed": False, "status": "unknown", "current": None, "events": [], "in_step_s": 0}
    if not d:
        return {"changed": False, "status": "unknown", "current": None, "events": [], "in_step_s": 0}

    events_file = os.path.join(d, "events.jsonl")

    # Get initial file size
    initial_size = os.path.getsize(events_file) if os.path.exists(events_file) else 0
    current_pos = initial_size  # Track read position to avoid re-reading

    start_time = time.time()
    poll_interval = 0.5  # Poll every 500ms

    while True:
        state = _read_json(os.path.join(d, "state.json"))
        asked = questions.open_questions(run_id, state) if state else []
        if asked:   # nothing else happens before it is answered: say so at once, also when it was asked before this call
            return {"changed": True, "status": state.get("status", ""), "current": state.get("current"), "events": [], "in_step_s": _in_step_s(state), "questions": asked}
        elapsed = time.time() - start_time
        if elapsed >= timeout_s:
            break

        # Check file size
        current_size = os.path.getsize(events_file) if os.path.exists(events_file) else 0

        # If file grew, read only new events
        if current_size > current_pos:
            try:
                with open(events_file) as f:
                    f.seek(current_pos)  # Seek to last read position
                    new_lines = f.readlines()
                    current_pos = f.tell()  # Update position for next read

                    # Parse new events
                    new_events = []
                    for line in new_lines:
                        try:
                            new_events.append(json.loads(line))
                        except:
                            pass

                    # Look for relevant events
                    relevant_events = []
                    for event in new_events:
                        event_type = event.get("event", "")
                        if event_type in ("step.end", "loop.iter", "run.end", "run.paused", "run.failed"):
                            relevant_events.append({
                                "event": event_type,
                                "step": event.get("step"),
                                "msg": event.get("msg", ""),
                            })

                    if relevant_events:
                        state = _read_json(os.path.join(d, "state.json"))
                        return {
                            "changed": True,
                            "status": state.get("status", "") if state else "unknown",
                            "current": state.get("current") if state else None,
                            "events": relevant_events[-5:],  # Up to 5 events
                            "in_step_s": _in_step_s(state)
                        }
            except:
                pass

        # Check if run status changed
        state = _read_json(os.path.join(d, "state.json"))
        if state and state.get("status") != "running":
            return {
                "changed": True,
                "status": state.get("status", ""),
                "current": None,
                "events": [],
                "in_step_s": 0
            }

        # Sleep and poll
        time.sleep(poll_interval)

    # Timeout
    state = _read_json(os.path.join(d, "state.json"))
    return {
        "changed": False,
        "status": state.get("status", "") if state else "unknown",
        "current": state.get("current") if state else None,
        "events": [],
        "in_step_s": _in_step_s(state)
    }


def main():
    """Command line interface."""
    if len(sys.argv) < 2:
        print("Usage: python3 mcp/stats.py {stats|scorecard|attention|wait} [args...]")
        sys.exit(1)

    cmd = sys.argv[1]

    if cmd == "stats":
        workflow = None
        days = None
        dir_arg = None
        json_mode = False

        for i in range(2, len(sys.argv)):
            if sys.argv[i] == "--workflow" and i + 1 < len(sys.argv):
                workflow = sys.argv[i + 1]
            elif sys.argv[i] == "--days" and i + 1 < len(sys.argv):
                days = int(sys.argv[i + 1])
            elif sys.argv[i] == "--dir" and i + 1 < len(sys.argv):
                dir_arg = sys.argv[i + 1]
            elif sys.argv[i] == "--json":
                json_mode = True

        result = stats(workflow=workflow, days=days, dir=dir_arg)

        if json_mode:
            print(json.dumps(result, indent=2))
        else:
            # Print as table
            cols = [("workflow", 20), ("runs", 5), ("pass_pct", 8), ("round1_pass_pct", 15), ("median_min", 10), ("p90_min", 8),
                    ("hours", 6), ("wasted_pct", 10), ("min_per_passed", 14), ("usd_per_passed", 14)]
            print("  ".join(name.ljust(width) for name, width in cols))
            for row in result["workflows"]:
                print("  ".join(str("" if row.get(name) is None else row.get(name))[:width].ljust(width) for name, width in cols))

    elif cmd == "scorecard" and len(sys.argv) > 2:
        run_id = sys.argv[2]
        result = scorecard(run_id)
        print(json.dumps(result, indent=2))

    elif cmd == "attention":
        result = attention()
        print(json.dumps(result, indent=2))

    elif cmd == "wait" and len(sys.argv) > 2:
        run_id = sys.argv[2]
        timeout_s = 120
        if len(sys.argv) > 4 and sys.argv[3] == "--timeout":
            timeout_s = int(sys.argv[4])
        result = wait(run_id, timeout_s=timeout_s)
        print(json.dumps(result, indent=2))

    else:
        print("Unknown command or missing arguments")
        sys.exit(1)


if __name__ == "__main__":
    main()
