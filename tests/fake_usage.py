"""Fake codex and claude programs for the quota tests (tests/test_daemon.py): made-up replies, no network, steered by FAKE_* variables."""

from __future__ import annotations

import stat
import sys
from pathlib import Path


_CODEX_CONTENT = """#!{PYTHON}
import json, os, sys, time

mode = os.environ.get("FAKE_MODE", "ok")

# Log argv and env
argv_log = os.environ.get("FAKE_ARGV_LOG")
if argv_log:
    with open(argv_log, "a", encoding="utf-8") as f:
        f.write(json.dumps(sys.argv) + "\\n")
env_log = os.environ.get("FAKE_ENV_LOG")
if env_log:
    with open(env_log, "w") as f:
        f.write("\\n".join(sorted(os.environ)))

if mode == "hang":
    time.sleep(300)
    sys.exit(0)

if mode == "fail":
    sys.exit(1)

_bad_call = 0

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except json.JSONDecodeError:
        continue

    rid = msg.get("id")
    if rid is not None:  # the real server sends notifications between replies
        print(json.dumps({"jsonrpc": "2.0", "method": "remoteControl/status/changed", "params": {}}), flush=True)
    method = msg.get("method", "")

    if method == "initialize":
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1, "serverInfo": {"name": "codex-app-server", "version": "0.178.0"}}}), flush=True)

    elif method == "account/read":
        if mode == "out":
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"account": None, "session": None}}), flush=True)
        elif mode == "unsupported":
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"account": None, "session": {"authStatus": "account_credentials_required"}}}), flush=True)
        elif mode == "api_key":
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"account": None, "session": {"authStatus": "api_key"}}}), flush=True)
        elif mode == "bad_account":
            _bad_call += 1
            if _bad_call == 1:
                # Real shape: userId at result level, account has no accountId, workspaceRouting at result level
                print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                    "account": {"type": "chatgpt", "email": "a@example.test", "planType": "plus", "workspaceName": None},
                    "userId": "user-aaaa",
                    "requiresOpenaiAuth": True,
                    "workspaceRouting": {"chatgptAccountId": "acct-1", "backendOrigin": "https://example.com", "accountRoutingOverride": "https://example.com"}
                }}), flush=True)
            else:
                print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                    "account": {"type": "chatgpt", "email": "b@example.test", "planType": "free", "workspaceName": None},
                    "userId": "user-bbbb",
                    "requiresOpenaiAuth": True,
                    "workspaceRouting": {"chatgptAccountId": "acct-bbbb", "backendOrigin": "https://example.com", "accountRoutingOverride": "https://example.com"}
                }}), flush=True)
        elif mode == "no_plan":
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                "account": {"type": "chatgpt", "email": "a@example.test", "planType": None, "workspaceName": None},
                "userId": "user-1",
                "requiresOpenaiAuth": True,
                "workspaceRouting": {"chatgptAccountId": "acct-1", "backendOrigin": "https://example.com", "accountRoutingOverride": "https://example.com"}
            }}), flush=True)
        elif mode == "missing_account_key":
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                "account": None,
                "session": {"authStatus": "authenticated"}
            }}), flush=True)
        elif mode == "workspace_mismatch":
            # workspaceRouting.chatgptAccountId differs from rate limit accountId
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                "account": {"type": "chatgpt", "email": "a@example.test", "planType": "plus", "workspaceName": None},
                "userId": "user-1",
                "requiresOpenaiAuth": True,
                "workspaceRouting": {"chatgptAccountId": "acct-WS-DIFF", "backendOrigin": "https://example.com", "accountRoutingOverride": "https://example.com"}
            }}), flush=True)
        else:
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                "account": {"type": "chatgpt", "email": "a@example.test", "planType": "plus", "workspaceName": None},
                "userId": "user-1",
                "requiresOpenaiAuth": True,
                "workspaceRouting": {"chatgptAccountId": "acct-1", "backendOrigin": "https://example.com", "accountRoutingOverride": "https://example.com"}
            }}), flush=True)

    elif method == "account/rateLimits/read":
        if mode == "no_windows":
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                "ordinaryUsageAllowed": True,
                "accountId": "acct-1",
                "rateLimits": {"limitId": "codex", "primary": {"usedPercent": 0, "windowDurationMins": 300, "resetsAt": 1798113600}, "secondary": {"usedPercent": 0, "windowDurationMins": 10080, "resetsAt": 1798718400}, "planType": "plus"},
                "rateLimitsByLimitId": {}
            }}), flush=True)
        elif mode == "cached":
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                "ordinaryUsageAllowed": True,
                "accountId": "acct-1",
                "rateLimits": {"limitId": "codex", "primary": {"usedPercent": 32, "windowDurationMins": 300, "resetsAt": 1798113600}, "secondary": {"usedPercent": 61, "windowDurationMins": 10080, "resetsAt": 1798718400}, "planType": "plus"},
                "rateLimitsByLimitId": {
                    "codex": {"limitId": "codex", "primary": {"usedPercent": 32, "windowDurationMins": 300, "resetsAt": 1798113600}, "secondary": {"usedPercent": 61, "windowDurationMins": 10080, "resetsAt": 1798718400}, "planType": "plus"}
                }
            }}), flush=True)
        elif mode == "malformed_dates":
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                "ordinaryUsageAllowed": True,
                "accountId": "acct-1",
                "rateLimits": {"limitId": "codex", "primary": {"usedPercent": 32, "windowDurationMins": 300, "resetsAt": "not-a-date"}, "secondary": {"usedPercent": 61, "windowDurationMins": 10080, "resetsAt": "also-garbage"}, "planType": "plus"},
                "rateLimitsByLimitId": {
                    "codex": {"limitId": "codex", "primary": {"usedPercent": 32, "windowDurationMins": 300, "resetsAt": "not-a-date"}, "secondary": {"usedPercent": 61, "windowDurationMins": 10080, "resetsAt": "also-garbage"}, "planType": "plus"}
                }
            }}), flush=True)
        elif mode == "model_only_weeks":
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                "ordinaryUsageAllowed": True,
                "accountId": "acct-1",
                "rateLimits": {"limitId": "haiku", "primary": {"usedPercent": 45, "windowDurationMins": 10080, "resetsAt": 1798718400}, "secondary": {"usedPercent": 0, "windowDurationMins": 300, "resetsAt": 1798113600}, "planType": "plus"},
                "rateLimitsByLimitId": {
                    "haiku": {"limitId": "haiku", "primary": {"usedPercent": 45, "windowDurationMins": 10080, "resetsAt": 1798718400}, "secondary": {"usedPercent": 0, "windowDurationMins": 300, "resetsAt": 1798113600}, "planType": "plus"}
                }
            }}), flush=True)
        else:
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                "ordinaryUsageAllowed": True,
                "accountId": "acct-1",
                "rateLimits": {"limitId": "codex", "primary": {"usedPercent": 32, "windowDurationMins": 300, "resetsAt": 1798113600}, "secondary": {"usedPercent": 61, "windowDurationMins": 10080, "resetsAt": 1798718400}, "planType": "plus"},
                "rateLimitsByLimitId": {
                    "codex": {"limitId": "codex", "primary": {"usedPercent": 32, "windowDurationMins": 300, "resetsAt": 1798113600}, "secondary": {"usedPercent": 61, "windowDurationMins": 10080, "resetsAt": 1798718400}, "planType": "plus"}
                }
            }}), flush=True)
"""

_CLAUDE_CONTENT = """#!{PYTHON}
import json, os, subprocess, sys, time

mode = os.environ.get("FAKE_MODE", "ok")
args = sys.argv[1:]

# Log argv and env
argv_log = os.environ.get("FAKE_ARGV_LOG")
if argv_log:
    with open(argv_log, "a", encoding="utf-8") as f:
        f.write(json.dumps(args) + "\\n")
env_log = os.environ.get("FAKE_ENV_LOG")
if env_log:
    with open(env_log, "w") as f:
        f.write("\\n".join(sorted(os.environ)))

if mode == "hang":
    child = subprocess.Popen(["sleep", "300"])
    pid_file = os.environ.get("FAKE_PID_FILE")
    if pid_file:
        with open(pid_file, "w") as f:
            f.write(f"{os.getpid()} {child.pid}")
    time.sleep(300)
    sys.exit(0)

# Route: auth status (flat JSON, no "account" key in real output)
if "--json" in args and "auth" in args and "status" in args:
    cfg_dir = os.environ.get("CLAUDE_CONFIG_DIR", os.path.expanduser("~/.claude"))
    if mode == "out":
        # Real: loggedIn false means "signed out"
        print(json.dumps({"loggedIn": False, "authMethod": None, "apiProvider": None, "configDirectory": cfg_dir, "email": None, "orgId": None, "subscriptionType": None, "planTier": None, "projectsDirectory": None}))
        sys.exit(0)
    elif mode == "fail":
        print("connection refused")
        sys.exit(1)
    elif mode == "unsupported_version":
        # Flat shape, version gate applies
        print(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "configDirectory": cfg_dir, "email": "test@example.com", "orgId": "org-1", "subscriptionType": "pro", "planTier": "pro", "projectsDirectory": "/does/not/matter", "version": "2.1.300"}))
        sys.exit(0)
    elif mode == "missing_account_key":
        # No email or orgId
        print(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "configDirectory": cfg_dir, "email": None, "orgId": None, "subscriptionType": "pro", "planTier": "pro", "projectsDirectory": "/does/not/matter"}))
        sys.exit(0)
    elif mode == "config_mismatch":
        # configDirectory different from CLAUDE_CONFIG_DIR
        print(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "configDirectory": "/Users/otheruser/.claude", "email": "test@example.com", "orgId": "org-1", "subscriptionType": "pro", "planTier": "pro", "projectsDirectory": "/does/not/matter"}))
        sys.exit(0)
    else:
        # Normal case: flat shape matching real output
        print(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "configDirectory": cfg_dir, "email": "test@example.com", "orgId": "org-1", "subscriptionType": "max", "planTier": "default", "projectsDirectory": "/does/not/matter"}))
        sys.exit(0)

# Route: stream-json (get_usage)
if "--input-format" in args and "stream-json" in args:
    if mode == "fail":
        sys.exit(1)
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if msg.get("type") == "control_request":
            sub = (msg.get("request") or {}).get("subtype", "")
            usage_mode = os.environ.get("FAKE_USAGE_MODE", mode)
            if sub == "get_usage":
                if usage_mode == "fail":
                    sys.exit(1)
                if usage_mode == "no_windows":
                    resp = {"type": "control_response", "response": {"subtype": "success", "request_id": msg.get("request_id", ""), "response": {"subscription_type": "max", "rate_limits_available": True, "rate_limits": {"limits": []}}}}
                elif mode == "cached":
                    resp = {"type": "control_response", "response": {"subtype": "success", "request_id": msg.get("request_id", ""), "response": {"subscription_type": "max", "rate_limits_available": True, "rate_limits": {"limits": [
                        {"kind": "session", "percent": 35, "resets_at": "2025-01-01T00:00:00Z"},
                        {"kind": "weekly_all", "percent": 70, "resets_at": "2025-01-01T00:00:00Z"}
                    ]}}}}
                elif mode == "malformed_dates":
                    resp = {"type": "control_response", "response": {"subtype": "success", "request_id": msg.get("request_id", ""), "response": {"subscription_type": "max", "rate_limits_available": True, "rate_limits": {"limits": [
                        {"kind": "session", "percent": 35, "resets_at": "garbage"}
                    ]}}}}
                elif mode == "model_only_weeks":
                    # weekly_scoped rows should become week_model windows with label
                    resp = {"type": "control_response", "response": {"subtype": "success", "request_id": msg.get("request_id", ""), "response": {"subscription_type": "max", "rate_limits_available": True, "rate_limits": {"limits": [
                        {"kind": "weekly_scoped", "percent": 45, "resets_at": "2026-12-31T12:00:00Z", "group": "weekly", "scope": {"model": {"display_name": "Fable", "id": None}, "surface": None}}
                    ]}}}}
                elif mode == "totals_only":
                    resp = {"type": "control_response", "response": {"subtype": "success", "request_id": msg.get("request_id", ""), "response": {"rate_limits_available": True, "rate_limits": {
                        "five_hour": None, "seven_day": {"utilization": 68, "resets_at": "2026-12-20T09:00:00+00:00"}}}}}
                else:
                    # Normal: session + weekly_all + weekly_scoped
                    resp = {"type": "control_response", "response": {"subtype": "success", "request_id": msg.get("request_id", ""), "response": {"subscription_type": "max", "rate_limits_available": True, "rate_limits": {"limits": [
                        {"kind": "session", "group": "session", "percent": 35, "resets_at": "2026-12-24T12:00:00Z", "scope": None},
                        {"kind": "weekly_all", "group": "weekly", "percent": 68, "resets_at": "2026-12-20T09:00:00+00:00", "scope": None},
                        {"kind": "weekly_scoped", "group": "weekly", "percent": 80, "resets_at": "2026-12-20T09:00:00+00:00", "scope": {"model": {"display_name": "Fable", "id": None}, "surface": None}}
                    ]}}}}
                print(json.dumps(resp), flush=True)
                break
            elif sub == "initialize":
                # Real initialize response: response.response.account is an object
                print(json.dumps({"type": "control_response", "response": {"subtype": "success", "request_id": msg.get("request_id", ""), "response": {"models": [], "account": {"apiProvider": "firstParty", "email": "test@example.com", "organization": "org-1", "subscriptionType": "max"}}}}), flush=True)
    sys.exit(0)

sys.exit(1)
"""


def write_fake_codex(path) -> str:
    p = Path(path)
    p.write_text(_CODEX_CONTENT.replace("{PYTHON}", sys.executable), encoding="utf-8")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)


def write_fake_claude(path) -> str:
    p = Path(path)
    p.write_text(_CLAUDE_CONTENT.replace("{PYTHON}", sys.executable), encoding="utf-8")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)
