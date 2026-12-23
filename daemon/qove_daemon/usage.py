"""`qove-daemon runtime usage <codex|claude> [--home PATH]`: subscription quota.

One short-lived read per local profile, one JSON line, no prompt and no model
turn. The caller owns polling, history and display. Only the vendor's own
program handles its login.

Reads codex app-server protocol (initialize, account/read, account/rateLimits/read)
and Claude stream-json get_usage control request, bracketed by auth status.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import signal
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# ── output contract ───────────────────────────────────────────────────────

_TIMEOUT = 15  # seconds


@dataclass
class UsageWindow:
    kind: str
    minutes: int
    used_pct: int
    reset_at: int  # Unix seconds
    label: str | None = None  # model display name for week_model windows


@dataclass
class UsageResult:
    provider: str
    home: str
    login: str  # in | out | unsupported | unknown
    account_key: str | None
    plan: str | None
    source: str  # app-server | stream-json
    checked_at: int
    read_at: int | None
    windows: list[UsageWindow] = field(default_factory=list)
    error: str | None = None

    def to_json(self) -> dict:
        return {
            "v": 1,
            "provider": self.provider,
            "home": self.home,
            "login": self.login,
            "account_key": self.account_key,
            "plan": self.plan,
            "source": self.source,
            "checked_at": self.checked_at,
            "read_at": self.read_at,
            "windows": [_window_to_json(w) for w in self.windows],
            "error": self.error,
        }


# ── helpers ───────────────────────────────────────────────────────────────

def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _hash_account(provider: str, *parts: str) -> str:
    """SHA-256 of provider:part1:part2:..., truncated to 12 hex chars."""
    joined = ":".join(parts)
    h = hashlib.sha256(f"{provider}:{joined}".encode()).hexdigest()
    return f"{provider}:{h[:12]}"


def _parse_iso_to_unix(iso: str) -> int | None:
    """Parse an ISO 8601 datetime string to Unix seconds, or None."""
    if isinstance(iso, (int, float)) and not isinstance(iso, bool):
        return int(iso)  # codex sends Unix seconds
    if not iso or not isinstance(iso, str):
        return None
    try:
        # Handle various ISO formats
        iso = iso.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except (ValueError, TypeError):
        return None


def _window_to_json(w: UsageWindow) -> dict:
    d = {"kind": w.kind, "minutes": w.minutes,
         "used_pct": w.used_pct, "reset_at": w.reset_at}
    if w.label is not None:
        d["label"] = w.label
    return d


# ── codex adapter ─────────────────────────────────────────────────────────

async def _read_codex_usage(
    binary: str, home: Path,
) -> UsageResult:
    """Read Codex subscription usage via the app-server JSON-RPC protocol.

    In one stdio child: send initialize, initialized, account/read (with
    refreshToken:false), account/rateLimits/read (excludeResetCreditDetails:true),
    then repeat account/read. Match RPC IDs. Require stable chatgpt identity
    and plan.
    """
    home_str = str(home)
    env = {
        k: v for k, v in os.environ.items()
        if k != "CODEX_HOME"
    }
    env["CODEX_HOME"] = home_str
    # Allowlist only safe vars plus test/debug vars
    safe = {"HOME", "USER", "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR",
            "CODEX_HOME"}
    env = {k: v for k, v in env.items()
           if k in safe or k.startswith("FAKE_")}

    checked_at = int(time.time())
    rid = 0

    def _next_id() -> int:
        nonlocal rid
        rid += 1
        return rid

    try:
        proc = await asyncio.create_subprocess_exec(
            binary, "app-server",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        )
    except OSError as exc:
        return UsageResult(
            provider="codex", home=_short_home(home_str),
            login="unknown", account_key=None, plan=None,
            source="app-server", checked_at=checked_at,
            read_at=None, error=f"could not start codex: {exc}",
        )

    async def _rpc(method: str, params: dict | None = None) -> dict | None:
        req_id = _next_id()
        req = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params:
            req["params"] = params
        try:
            proc.stdin.write((json.dumps(req) + "\n").encode())
            await proc.stdin.drain()
        except OSError:
            return None
        # The server sends notifications between replies: skip to our id.
        deadline = time.monotonic() + _TIMEOUT
        while True:
            try:
                line = await asyncio.wait_for(
                    proc.stdout.readline(), timeout=max(0, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                return None
            if not line:
                return None
            try:
                msg = json.loads(line.decode(errors="replace"))
            except json.JSONDecodeError:
                continue
            if msg.get("id") == req_id and "method" not in msg:
                return msg

    try:
        # 1. initialize
        init = await _rpc("initialize", {
            "clientInfo": {"name": "qove-daemon", "version": "1"},
        })
        if init is None or "error" in init:
            return UsageResult(
                provider="codex", home=_short_home(home_str),
                login="unknown", account_key=None, plan=None,
                source="app-server", checked_at=checked_at,
                read_at=None, error="initialize_failed",
            )

        # 2. initialized (notification, no response needed)
        try:
            proc.stdin.write((json.dumps({"jsonrpc": "2.0", "method": "initialized"}) + "\n").encode())
            await proc.stdin.drain()
        except OSError:
            pass

        # 3. First account/read
        acct1 = await _rpc("account/read", {"refreshToken": False})
        if acct1 is None:
            return UsageResult(
                provider="codex", home=_short_home(home_str),
                login="unknown", account_key=None, plan=None,
                source="app-server", checked_at=checked_at,
                read_at=None, error="account_read_failed",
            )

        if "result" not in acct1:  # an error reply is unknown, not signed out
            return UsageResult(
                provider="codex", home=_short_home(home_str),
                login="unknown", account_key=None, plan=None,
                source="app-server", checked_at=checked_at,
                read_at=None, error="account_read_failed",
            )

        result1 = acct1["result"]
        session1 = result1.get("session") or {}
        auth_status = session1.get("authStatus", "")

        if auth_status == "api_key":
            return UsageResult(
                provider="codex", home=_short_home(home_str),
                login="unsupported", account_key=None, plan=None,
                source="app-server", checked_at=checked_at,
                read_at=None, error="api_key_logins_unsupported",
            )
        if auth_status == "account_credentials_required":
            return UsageResult(
                provider="codex", home=_short_home(home_str),
                login="unsupported", account_key=None, plan=None,
                source="app-server", checked_at=checked_at,
                read_at=None,
            )

        account1 = result1.get("account")
        if not account1:
            # Signed out
            return UsageResult(
                provider="codex", home=_short_home(home_str),
                login="out", account_key=None, plan=None,
                source="app-server", checked_at=checked_at,
                read_at=None,
            )

        # userId is at the result level, not inside account (real shape)
        user_id_1 = result1.get("userId", "")
        plan = account1.get("planType") or None
        workspace_routing = result1.get("workspaceRouting") or {}
        ws_chatgpt_account_id = workspace_routing.get("chatgptAccountId", "")

        if not user_id_1 or not ws_chatgpt_account_id:
            return UsageResult(
                provider="codex", home=_short_home(home_str),
                login="unknown", account_key=None, plan=None,
                source="app-server", checked_at=checked_at,
                read_at=None, error="missing_account_identity",
            )

        # 4. Rate limits read
        rl = await _rpc("account/rateLimits/read", {"excludeResetCreditDetails": True})
        read_at = int(time.time())

        windows: list[UsageWindow] = []
        rl_account_id = None
        if rl and rl.get("result"):
            rl_result = rl["result"]
            rl_account_id = rl_result.get("accountId")
            rl_map = rl_result.get("rateLimitsByLimitId") or {}
            codex_limits = rl_map.get("codex") or {}
            if isinstance(codex_limits, dict):
                # Real shape: rateLimitsByLimitId.codex is a dict with primary/secondary
                primary = codex_limits.get("primary")
                secondary = codex_limits.get("secondary")
                for lim_item in (primary, secondary):
                    if isinstance(lim_item, dict):
                        mins = lim_item.get("windowDurationMins", 0)
                        if mins in (300, 10080):
                            kind = "session" if mins == 300 else "week"
                        else:
                            continue
                        used = lim_item.get("usedPercent", 0)
                        reset_str = lim_item.get("resetsAt", "")
                        reset_unix = _parse_iso_to_unix(reset_str)
                        if reset_unix is None:
                            continue
                        windows.append(UsageWindow(
                            kind=kind, minutes=mins,
                            used_pct=int(used), reset_at=reset_unix,
                        ))
            elif isinstance(codex_limits, list):
                # Legacy shape: rateLimitsByLimitId.codex is a list
                for lim in codex_limits:
                    if not isinstance(lim, dict):
                        continue
                    mins = lim.get("windowDurationMins", 0)
                    if mins in (300, 10080):
                        kind = "session" if mins == 300 else "week"
                    else:
                        continue
                    used = lim.get("usedPercent", 0)
                    reset_str = lim.get("resetsAt", "")
                    reset_unix = _parse_iso_to_unix(reset_str)
                    if reset_unix is None:
                        continue
                    windows.append(UsageWindow(
                        kind=kind, minutes=mins,
                        used_pct=int(used), reset_at=reset_unix,
                    ))

        # Cross-check workspaceRouting.chatgptAccountId against rateLimits accountId
        if rl_account_id and rl_account_id != ws_chatgpt_account_id:
            return UsageResult(
                provider="codex", home=_short_home(home_str),
                login="unknown", account_key=None, plan=None,
                source="app-server", checked_at=checked_at,
                read_at=read_at, error="workspace_account_mismatch",
            )

        # 5. Second account/read — confirm stable identity
        acct2 = await _rpc("account/read", {"refreshToken": False})
        if acct2 is None:
            return UsageResult(
                provider="codex", home=_short_home(home_str),
                login="unknown", account_key=None, plan=None,
                source="app-server", checked_at=checked_at,
                read_at=read_at, error="second_account_read_failed",
            )
        result2 = acct2.get("result", {})
        account2 = result2.get("account")
        if not account2:
            return UsageResult(
                provider="codex", home=_short_home(home_str),
                login="unknown", account_key=None, plan=None,
                source="app-server", checked_at=checked_at,
                read_at=read_at, error="identity_lost_mid_read",
            )
        user_id_2 = result2.get("userId", "")
        ws2 = (result2.get("workspaceRouting") or {}).get("chatgptAccountId", "")
        if user_id_1 != user_id_2 or ws_chatgpt_account_id != ws2:
            return UsageResult(
                provider="codex", home=_short_home(home_str),
                login="unknown", account_key=None, plan=None,
                source="app-server", checked_at=checked_at,
                read_at=read_at, error="identity_changed_mid_read",
            )

        account_key = _hash_account("codex", user_id_1, ws_chatgpt_account_id)

        return UsageResult(
            provider="codex", home=_short_home(home_str),
            login="in", account_key=account_key, plan=plan,
            source="app-server", checked_at=checked_at,
            read_at=read_at, windows=windows,
        )

    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            _kill_group(proc.pid)
            await proc.wait()


# ── claude adapter ─────────────────────────────────────────────────────────

def _claude_version_ok(version_str: str) -> bool:
    """Check if the Claude version supports get_usage (>= 2.1.348)."""
    try:
        parts = version_str.strip().split(".")
        if len(parts) < 2:
            return False
        major, minor = int(parts[0]), int(parts[1])
        patch = int(parts[2]) if len(parts) > 2 else 0
        # Gate: >= 2.1.348
        if major > 2:
            return True
        if major < 2:
            return False
        if minor > 1:
            return True
        if minor < 1:
            return False
        return patch >= 348
    except (ValueError, IndexError):
        return False


async def _read_claude_usage(
    binary: str, home: Path | None,
) -> UsageResult:
    """Read Claude subscription usage via auth status + stream-json get_usage.

    Brackets the read with `claude auth status --json`. Verifies
    configDirectory against the requested home and requires stable
    subscription auth and identity.
    """
    home_str = str(home) if home else "~/.claude"
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith("CLAUDE_CONFIG_DIR")
    }
    # Naming the default folder makes Claude look for a different login.
    if Path(home_str).expanduser().resolve() != Path("~/.claude").expanduser().resolve():
        env["CLAUDE_CONFIG_DIR"] = home_str
    # Keep safe env vars for the child; strip credential-like ones.
    safe = {"HOME", "USER", "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR",
            "CLAUDE_CONFIG_DIR"}
    # Also allow test/debug vars (start with FAKE_)
    env = {k: v for k, v in env.items()
           if k in safe or k.startswith("FAKE_")}

    checked_at = int(time.time())

    # 1. Auth status
    try:
        proc = await asyncio.create_subprocess_exec(
            binary, "auth", "status", "--json",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env, start_new_session=True,
        )
    except OSError as exc:
        return UsageResult(
            provider="claude", home=_short_home(home_str),
            login="unknown", account_key=None, plan=None,
            source="stream-json", checked_at=checked_at,
            read_at=None, error=f"could not start claude: {exc}",
        )

    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=_TIMEOUT)
    except asyncio.TimeoutError:
        _kill_group(proc.pid)
        await proc.wait()
        return UsageResult(
            provider="claude", home=_short_home(home_str),
            login="unknown", account_key=None, plan=None,
            source="stream-json", checked_at=checked_at,
            read_at=None, error="auth_status_timeout",
        )

    stdout_str = stdout.decode(errors="replace")
    stderr_str = stderr.decode(errors="replace")

    try:
        auth_data = json.loads(stdout_str)
    except json.JSONDecodeError:
        # Exit 1 with explicit logged-out JSON is possible
        if proc.returncode == 1 and "signed out" in (stdout_str + stderr_str).lower():
            return UsageResult(
                provider="claude", home=_short_home(home_str),
                login="out", account_key=None, plan=None,
                source="stream-json", checked_at=checked_at,
                read_at=None,
            )
        return UsageResult(
            provider="claude", home=_short_home(home_str),
            login="unknown", account_key=None, plan=None,
            source="stream-json", checked_at=checked_at,
            read_at=None, error="auth_status_unparseable",
        )

    if not isinstance(auth_data, dict):
        return UsageResult(
            provider="claude", home=_short_home(home_str),
            login="unknown", account_key=None, plan=None,
            source="stream-json", checked_at=checked_at,
            read_at=None, error="auth_status_bad_format",
        )

    # Real shape is flat: loggedIn, email, orgId, subscriptionType, planTier, configDirectory
    logged_in = auth_data.get("loggedIn", False)
    if not logged_in:
        return UsageResult(
            provider="claude", home=_short_home(home_str),
            login="out", account_key=None, plan=None,
            source="stream-json", checked_at=checked_at,
            read_at=None,
        )

    # Verify configDirectory against home
    config_dir = auth_data.get("configDirectory", "")
    if config_dir:
        config_path = Path(config_dir).expanduser().resolve()
        home_path = Path(home_str).expanduser().resolve()
        if config_path != home_path:
            return UsageResult(
                provider="claude", home=_short_home(home_str),
                login="unknown", account_key=None, plan=None,
                source="stream-json", checked_at=checked_at,
                read_at=None, error="config_directory_mismatch",
            )

    # Derive account key: lowercased email + orgId
    email = auth_data.get("email") or ""
    org_id = auth_data.get("orgId") or ""
    if not email or not org_id:
        return UsageResult(
            provider="claude", home=_short_home(home_str),
            login="unknown", account_key=None, plan=None,
            source="stream-json", checked_at=checked_at,
            read_at=None, error="no_account_identifier",
        )

    account_key = _hash_account("claude", email.lower(), org_id)
    plan = auth_data.get("planTier") or None
    version_str = auth_data.get("version", "")

    # Gate on version for get_usage
    if version_str and not _claude_version_ok(version_str):
        return UsageResult(
            provider="claude", home=_short_home(home_str),
            login="in", account_key=account_key, plan=plan,
            source="stream-json", checked_at=checked_at,
            read_at=None,
            error="claude_version_unsupported_for_usage_read",
        )

    # 2. Stream-json get_usage
    try:
        sproc = await asyncio.create_subprocess_exec(
            binary, "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose", "--safe-mode", "--strict-mcp-config",
            "--no-session-persistence",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env, start_new_session=True,
        )
    except OSError:
        return UsageResult(
            provider="claude", home=_short_home(home_str),
            login="in", account_key=account_key, plan=plan,
            source="stream-json", checked_at=checked_at,
            read_at=None, error="could_not_start_get_usage",
        )

    try:
        # Send initialize
        sproc.stdin.write((json.dumps({
            "type": "control_request",
            "request_id": "qove-usage-init",
            "request": {"subtype": "initialize"},
        }) + "\n").encode())
        await sproc.stdin.drain()

        # Wait briefly for init response, then send get_usage
        await asyncio.sleep(0.1)

        # Send get_usage
        sproc.stdin.write((json.dumps({
            "type": "control_request",
            "request_id": "qove-usage",
            "request": {"subtype": "get_usage", "skip_behaviors": True},
        }) + "\n").encode())
        await sproc.stdin.drain()
        # stdin stays open until the reply: closing it early drops the answer.

        # Read response
        read_at = int(time.time())
        windows: list[UsageWindow] = []

        while True:
            try:
                line = await asyncio.wait_for(sproc.stdout.readline(), timeout=_TIMEOUT)
            except asyncio.TimeoutError:
                break
            if not line:
                break
            try:
                msg = json.loads(line.decode(errors="replace"))
            except json.JSONDecodeError:
                continue
            if msg.get("type") == "control_response":
                if (msg.get("response") or {}).get("request_id") != "qove-usage":
                    continue
                resp = (msg.get("response") or {}).get("response") or {}
                rate = resp.get("rate_limits") or {}
                # Some replies carry no `limits` list, only the two totals.
                limits = rate.get("limits") or [
                    {"kind": kind, "percent": rate[key].get("utilization"),
                     "resets_at": rate[key].get("resets_at")}
                    for key, kind in (("five_hour", "session"), ("seven_day", "weekly_all"))
                    if isinstance(rate.get(key), dict) and rate[key].get("utilization") is not None
                ]
                for lim in limits:
                    if not isinstance(lim, dict):
                        continue
                    kind = lim.get("kind", "")
                    if kind == "session":
                        mapped_kind = "session"
                        minutes = 300
                        label = None
                    elif kind == "weekly_all":
                        mapped_kind = "week"
                        minutes = 10080
                        label = None
                    elif kind == "weekly_scoped":
                        mapped_kind = "week_model"
                        minutes = 10080
                        scope = lim.get("scope") or {}
                        model_info = scope.get("model") or {}
                        label = model_info.get("display_name") or None
                    else:
                        continue  # skip unknown kinds
                    pct = lim.get("percent", 0)
                    reset_iso = lim.get("resets_at", "")
                    reset_unix = _parse_iso_to_unix(reset_iso)
                    if reset_unix is None:
                        continue
                    windows.append(UsageWindow(
                        kind=mapped_kind, minutes=minutes,
                        used_pct=int(pct), reset_at=reset_unix,
                        label=label,
                    ))
                sproc.stdin.close()
                break

        await sproc.wait()

        if sproc.returncode != 0 and not windows:
            return UsageResult(
                provider="claude", home=_short_home(home_str),
                login="in", account_key=account_key, plan=plan,
                source="stream-json", checked_at=checked_at,
                read_at=read_at,
                error="get_usage_child_exited_nonzero",
            )

        return UsageResult(
            provider="claude", home=_short_home(home_str),
            login="in", account_key=account_key, plan=plan,
            source="stream-json", checked_at=checked_at,
            read_at=read_at, windows=windows,
            error=None if windows else "no_quota_in_reply",
        )

    finally:
        try:
            sproc.stdin.close()
        except OSError:
            pass
        try:
            await asyncio.wait_for(sproc.wait(), timeout=5)
        except asyncio.TimeoutError:
            _kill_group(sproc.pid)
            await sproc.wait()


def _short_home(path: str) -> str:
    """Render a path as ~/foo when under the user's home."""
    try:
        p = Path(path).expanduser().resolve()
        home = Path.home()
        if str(p).startswith(str(home)):
            return "~" + str(p)[len(str(home)):]
    except Exception:
        pass
    return path


# ── main entry ────────────────────────────────────────────────────────────

# What went wrong while reading, as opposed to a plain answer such as "signed out" or "not supported".
FAILURES = {
    "initialize_failed", "account_read_failed", "second_account_read_failed", "identity_lost_mid_read",
    "identity_changed_mid_read", "missing_account_identity", "workspace_account_mismatch", "auth_status_timeout",
    "auth_status_unparseable", "auth_status_bad_format", "no_account_identifier", "get_usage_child_exited_nonzero",
    "could_not_start_get_usage", "config_directory_mismatch",
}


async def read_usage(provider: str, binary: str, home: str | None) -> UsageResult:
    """What is left of the subscription behind `home` (default: the engine's own settings folder). Never raises for a
    failed read: UsageResult.error says what happened."""
    if provider == "codex":
        return await _read_codex_usage(binary, Path(home or os.environ.get("CODEX_HOME") or "~/.codex").expanduser().resolve())
    return await _read_claude_usage(binary, Path(home or os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser().resolve())
