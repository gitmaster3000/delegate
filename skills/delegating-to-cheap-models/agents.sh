#!/bin/bash
# agents.sh — one entry point for delegated agents. Every run is a session on opencode's shared background service, so the
# opencode web UI shows it live: transcript, stop, message, tokens and cost.
#
#   agents.sh run   [-m model] [-t tier|"Tools"] [-a agent] [-d dir] [-s session] [-T title] [-b] brief.md|"prompt"
#   agents.sh team  [-d dir] [-r rounds] [-w writer] [-v reviewer] [-o outdir] [-b] brief.md   writer + reviewer loop
#   agents.sh image [-m model] [-o outdir] [-n count] [-r ref.png] [-l] "prompt"                 image generation
#   agents.sh ensure            point the service at the generated config and (re)start it if safe
#   agents.sh ui [-o]            ensure the service is up and print the UI url (-o: open it in the browser)
#   agents.sh report [-o]        local dashboard: recent runs, costs, analysis (-o: open it in the browser)
#   agents.sh ls [-n count]      recent sessions: id, state, model, cost, title
#   agents.sh stop <session>     interrupt a running session
#   agents.sh msg <session> "text"   send a message to a session (answered if it is idle, queued if it is running)
#   agents.sh models             model shorthands
#
# Model: haiku|sonnet|opus|fable (Claude, subscription login), flash|pro (DeepSeek), gemini, any opencode "provider/model", or a
# claude-* id. Default sonnet. Engine (-E): opencode (default: today's route, every model, a light start) or claude-code (Claude
# natively through the engine command DELEGATE_ENGINE_BIN, default qove-daemon: mcp/native.py, docs/adr/0012; Claude models only,
# loads your own Claude setup). Nothing goes native unless -E claude-code says so; a wrong choice is refused, never switched.
# Tier (-t) sets which tools the agent may call, for every model alike:
#   ro  read, search, web fetch. No edits, no shell (default)
#   sh  ro plus shell. No file edits
#   rw  everything: edits, writes, shell
# -t also accepts a tool list ("Read Grep Bash"): Edit/Write -> rw, Bash -> sh, else ro.
# -b runs detached (survives the 10-minute cap on Claude Code background commands); the log ends with "[agents] exit=N".
# The default -d is the calling chat's folder ($PWD, or $DELEGATE_PROJECT_DIR): opencode groups sessions by repo.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd -P)"
# This script is usually started from inside a Claude Code session. Neither the service it starts nor an agent may
# inherit that session's variables (ids, effort, model overrides): docs/adr/0002. A login kept on purpose stays.
for v in $(compgen -e | grep -E '^(ANTHROPIC_|CLAUDE_|CLAUDECODE$)' | grep -vE '^(CLAUDE_CONFIG_DIR|CLAUDE_CODE_OAUTH_TOKEN)$' || true); do unset "$v"; done
DB="$HOME/.local/share/opencode/opencode.db"
# OpenRouter key: the OPENROUTER_API_KEY env var (the plugin setting in Claude), else <state>/.env (saved from the
# dashboard), else <plugin>/.env (older installs), else the old ~/.config/qove/openrouter.env
case "${OPENROUTER_API_KEY:-}" in '${'*) unset OPENROUTER_API_KEY;; esac   # a plugin setting that was never filled in
for f in "${DELEGATE_STATE:-$HOME/.local/state/delegate}/.env" "$HERE/../../.env" "$HOME/.config/qove/openrouter.env"; do
  [ -n "${OPENROUTER_API_KEY:-}" ] || [ ! -f "$f" ] || { set -a; . "$f"; set +a; }
done

# Through a file, not a pipe: `opencode api` exits before a pipe has drained, which cuts a large reply (a long session's
# messages) at a 64 KB boundary and breaks the JSON.
api() { local f rc=0; f="$(mktemp "${TMPDIR:-/tmp}/oc-api.XXXXXX")"; opencode api "$@" >"$f" || rc=$?; cat "$f"; rm -f "$f"; return $rc; }

# The service reads its config and the OpenRouter key from its own environment.
ensure_service() {
  # Once a generated config exists the service never points back at the static one.
  local changed=0 cfg="${DELEGATE_OPENCODE_CONFIG:-}"
  if [ -z "$cfg" ]; then
    local gen="${DELEGATE_STATE:-$HOME/.local/state/delegate}/opencode.generated.json"
    if [ -f "$gen" ]; then cfg="$gen"; else cfg="$HERE/opencode.json"; fi
  fi
  want() { opencode service get 2>/dev/null | grep -q "\"$1\": *\"$2\""; }
  want OPENCODE_CONFIG "$cfg" || { opencode service set env OPENCODE_CONFIG "$cfg" >/dev/null; changed=1; }
  if [ -n "${OPENROUTER_API_KEY:-}" ] && ! want OPENROUTER_API_KEY "$OPENROUTER_API_KEY"; then
    opencode service set env OPENROUTER_API_KEY "$OPENROUTER_API_KEY" >/dev/null; changed=1
  fi
  if [ "$changed" = 1 ]; then
    # a restart aborts every running session (it killed a team writer once): only restart when nothing is running
    if api GET /api/session/active 2>/dev/null | grep -q '"ses_'; then echo "[agents] env changed; restart deferred, sessions are running" >&2
    else opencode service restart >/dev/null 2>&1 || opencode service start >/dev/null 2>&1; fi
  else opencode service status 2>/dev/null | grep -qi running || opencode service start >/dev/null 2>&1; fi
}

tier_of() {
  case "$1" in
    ro|sh|rw) echo "$1";;
    *" Edit"*|*"Edit "*|*Write*|Edit) echo rw;;
    *Bash*) echo sh;;
    *) echo ro;;
  esac
}

# model alias -> opencode model id (the tier is the agent a run starts as, for Claude too: provider/launch.js)
model_of() {
  local m="$1"
  case "$m" in
    haiku|sonnet|opus|fable) echo "claude-code/$m";;
    claude-*haiku*) echo "claude-code/haiku";;
    claude-*opus*) echo "claude-code/opus";;
    claude-*) echo "claude-code/sonnet";;
    haiku-api) echo "openrouter/anthropic/claude-haiku-5.5";;
    sonnet-api|opus-api) echo "openrouter/anthropic/claude-${m%-api}-5.6";;
    flash) echo openrouter/deepseek/deepseek-v4.1-flash;;
    pro) echo openrouter/deepseek/deepseek-v4-pro;;
    gemini) echo openrouter/google/gemini-4-argon;;
    *) echo "$m";;
  esac
}

# A session whose chat is kept by the engine command (it has run a turn there; a refused turn leaves only lines in the chat).
native_of() { [ -f "${DELEGATE_STATE:-$HOME/.local/state/delegate}/native/$1/state.json" ]; }
nat() { python3 "$HERE/../../mcp/native.py" "$@"; }

# A session's own view of itself: "<updated> <outcome>" (updated 0, outcome empty before it exists). `opencode run`
# exits 1 when a tool call failed along the way even though the agent went on and finished, so the session is the
# authority on whether the turn is done.
sess_state() {  # sess_state <session id>
  api GET "/api/session/$1" 2>/dev/null | python3 -c 'import json,sys
try: s=json.load(sys.stdin).get("data") or {}
except Exception: s={}
print((s.get("time") or {}).get("updated") or 0, s.get("outcome") or "")' || true
}

# final answer of a session: the assistant text since the last user message; then the cost line on stderr
session_report() {
  api GET "/api/session/$1/message" 2>/dev/null | python3 -c '
import json,sys
msgs=json.load(sys.stdin).get("data",[])  # newest first
out=[]
for m in msgs:
    if m.get("type")=="user": break
    if m.get("type")=="assistant":
        # each stretch of text on a line of its own: text before a tool call must not run into the text after it
        # (a review ending "…let me check:VERDICT: PASS" hid the verdict from a rule that wants it at the start of a line)
        out.append("\n".join(t for t in (p.get("text","").strip() for p in m.get("content",[]) if p.get("type")=="text") if t))
print("\n".join(t for t in reversed(out) if t.strip()))'
  api GET "/api/session/$1" 2>/dev/null | python3 -c '
import json,sys
s=json.load(sys.stdin)["data"]; t=s["tokens"]; c=t["cache"]
tot=t["input"]+c["read"]+c["write"]
oc=s.get("outcome") or ""
print("[agents] session=%s model=%s/%s cost_usd=%.4f cache_hit=%d%% input=%d cache_read=%d cache_write=%d output=%d"%(
  s["id"],s["model"]["providerID"],s["model"]["id"],s["cost"],100*c["read"]//tot if tot else 0,t["input"],c["read"],c["write"],t["output"])+(" outcome=%s"%oc if oc else ""),file=sys.stderr)'
}

detach() { # detach <logfile> args...: rerun this script detached with the same arguments
  local log="$1"; shift
  nohup bash -c '"$0" "$@"; echo "[agents] exit=$?"' "$0" "$@" >"$log" 2>&1 </dev/null &
  local pid=$!; disown "$pid" 2>/dev/null || true
  echo "[agents] background pid=$pid log=$log"
}

cmd_run() {
  local MODEL=sonnet ENGINE="" TOOLS=ro WORKDIR="${DELEGATE_PROJECT_DIR:-$(pwd)}" SESSION="ses_a$(date +%s)$$" TITLE="" AGENT="" BG=0 opt
  while getopts "m:E:t:d:s:T:a:b" opt; do
    case $opt in m) MODEL="$OPTARG";; E) ENGINE="$OPTARG";; t) TOOLS="$OPTARG";; d) WORKDIR="$OPTARG";; s) SESSION="$OPTARG";; T) TITLE="$OPTARG";; a) AGENT="$OPTARG";; b) BG=1;; *) exit 2;; esac
  done
  shift $((OPTIND-1))
  local SRC="${1:?usage: agents.sh run [-m model] [-t tier] [-a agent] [-d dir] [-s session] [-T title] [-b] brief.md|\"prompt\"}" PROMPT
  if [ -f "$SRC" ]; then PROMPT="$(cat "$SRC")"; else PROMPT="$SRC"; fi
  [ -n "${PROMPT//[[:space:]]/}" ] || { echo "[agents] empty brief: $SRC" >&2; exit 2; }  # opencode would say "You must provide a message"
  if [ "$BG" = 1 ]; then
    detach "${DELEGATE_LOG:-$(mktemp "${TMPDIR:-/tmp}/agents.XXXXXX")}" run -m "$MODEL" ${ENGINE:+-E "$ENGINE"} -t "$TOOLS" -d "$WORKDIR" -s "$SESSION" ${TITLE:+-T "$TITLE"} ${AGENT:+-a "$AGENT"} "$PROMPT"
    return
  fi
  local tier; tier="$(tier_of "$TOOLS")"
  local agent=build; [ "$tier" = rw ] || agent="$tier"
  [ -n "$AGENT" ] && agent="$AGENT"   # engine passes the capability variant, which allows exactly the enabled servers
  [ -n "$TITLE" ] || TITLE="$(printf '%s' "$PROMPT" | tr '\n' ' ' | cut -c1-70)"
  local bucket=openrouter nat=""; case "$(model_of "$MODEL")" in claude-code*) bucket=claude;; esac
  case "$ENGINE" in ""|opencode) local nd="${DELEGATE_STATE:-$HOME/.local/state/delegate}/native/$SESSION"; if [ -f "$nd/state.json" ]; then nat=1; else rm -f "$nd/events.jsonl"; fi;;   # a refusal is only lines in the chat: an opencode turn replaces them; a chat kept by the engine command is not moved to opencode: native.py refuses it in words
    *) nat=1; bucket=claude;; esac   # any other name goes to native.py, which runs it or refuses it in words
  if [ -n "$nat" ]; then cd "$WORKDIR"; exec python3 "$HERE/../../mcp/native.py" run -E "${ENGINE:-opencode}" -m "$MODEL" -t "$tier" -d "$PWD" -s "$SESSION" -T "$TITLE" ${AGENT:+-a "$AGENT"} - <<<"$PROMPT"; fi   # native.py asks the budget itself, after its refusals
  python3 "$HERE/budget.py" check "$bucket" >&2 || return 1  # day/month/5-hour/week limits set on the Budgets tab
  if [ "$bucket" = claude ]; then  # Claude Code runs its own tools: provider/mcp.js reads here which agent the session runs as
    local noted="${DELEGATE_STATE:-$HOME/.local/state/delegate}/claude-sessions"
    mkdir -p "$noted" && printf '%s\n' "$agent" > "$noted/$SESSION"
  fi
  ensure_service
  cd "$WORKDIR"
  local log; log="$(mktemp "${TMPDIR:-/tmp}/agents-run.XXXXXX")" status=0
  # What the session knew before this call: a call that never reached the agent must not pass on an earlier turn's outcome.
  local before after prompt="$PROMPT"; before="$(sess_state "$SESSION")"
  # stdin closed: opencode run otherwise waits on an inherited stdin and hangs before creating the session
  local try net='ECONNRESET|ENOTFOUND|Connection lost|socket connection was closed|Can.t reach the API server'
  for try in 1 2; do  # one retry at most, shared by model routing and a dropped connection
    status=0
    opencode run --auto -m "$(model_of "$MODEL")" --agent "$agent" --session "$SESSION" --title "$TITLE" "$prompt" </dev/null >"$log" 2>&1 || status=$?
    [ "$status" = 0 ] && break
    # The agent finished its turn in spite of the exit code (a tool call failed along the way): nothing to retry.
    after="$(sess_state "$SESSION")"
    if [ "${after%% *}" -gt "${before%% *}" ] && [ "${after##* }" = succeeded ]; then break; fi
    [ "$try" = 2 ] && break
    # OpenRouter routing and the model catalog fetch fail transiently ("Model unavailable", "No endpoints found"): retry once
    if grep -qiE "model unavailable|no endpoints found" "$log"; then
      echo "[agents] model routing failed, retrying once" >&2; sleep 5; continue
    fi
    # A lost connection is an interruption, not a failure of the work: try once more in the same session, asking it to
    # go on when it already did some of the work (its time.updated moved on).
    if grep -qiE "$net" "$log"; then
      [ "${after%% *}" -gt "${before%% *}" ] && prompt="The connection dropped while you were working. Continue from where you stopped."
      echo "[agents] connection lost, retrying once in the same session" >&2; sleep "${AGENTS_RETRY_WAIT:-20}"; continue
    fi
    break
  done
  session_report "$SESSION"
  # A finished turn is a passed turn whatever opencode exited with, but only when this call moved the session on.
  after="$(sess_state "$SESSION")"
  if [ "$status" != 0 ] && [ "${after%% *}" -gt "${before%% *}" ] && [ "${after##* }" = succeeded ]; then
    echo "[agents] opencode exit=$status, but the session finished: counted as done" >&2; status=0
  fi
  if [ "$status" != 0 ]; then
    if grep -qiE "$net" "$log" && [ "${after##* }" != succeeded ]; then
      echo "[agents] interrupted: the connection was lost; resume the run to continue" >&2; return "$status"
    fi
    echo "[agents] opencode exit=$status, log: $log" >&2; tail -5 "$log" >&2
  else rm -f "$log"; fi
  return "$status"
}

cmd_team() {
  local WORKDIR="${DELEGATE_PROJECT_DIR:-$(pwd)}" ROUNDS=3 WRITER=flash REVIEWER=gemini OUT="" BG=0 opt
  while getopts "d:r:w:v:o:b" opt; do
    case $opt in d) WORKDIR="$OPTARG";; r) ROUNDS="$OPTARG";; w) WRITER="$OPTARG";; v) REVIEWER="$OPTARG";; o) OUT="$OPTARG";; b) BG=1;; *) exit 2;; esac
  done
  shift $((OPTIND-1))
  local BRIEF; BRIEF="$(cd "$(dirname "${1:?usage: agents.sh team [-d repo] [-r rounds] [-o outdir] [-b] brief.md}")" && pwd)/$(basename "$1")"
  [ -s "$BRIEF" ] || { echo "[team] brief missing or empty: $BRIEF" >&2; exit 2; }
  WORKDIR="$(cd "$WORKDIR" && pwd)"
  OUT="${OUT:-$(mktemp -d "${TMPDIR:-/tmp}/team.XXXXXX")}"; mkdir -p "$OUT"; OUT="$(cd "$OUT" && pwd)"
  if [ "$BG" = 1 ]; then detach "$OUT/team.log" team -d "$WORKDIR" -r "$ROUNDS" -w "$WRITER" -v "$REVIEWER" -o "$OUT" "$BRIEF"; return; fi

  cd "$WORKDIR"
  # the whole working tree (tracked, changed, untracked) as a git tree, without touching the real index
  snap() { local idx; idx="$(mktemp)"; cp "$(git rev-parse --git-dir)/index" "$idx" 2>/dev/null || rm -f "$idx"
    GIT_INDEX_FILE="$idx" git add -A >/dev/null 2>&1; GIT_INDEX_FILE="$idx" git write-tree; rm -f "$idx"; }
  local BASE; BASE="$(snap)"
  local SESSION="ses_team$(date +%s)$$" VERDICT=FAIL PROMPT_FILE="$BRIEF" round ASK
  local NAME; NAME="$(basename "$BRIEF" .md)"
  for ((round = 1; round <= ROUNDS; round++)); do
    "$0" run -m "$WRITER" -t rw -d "$WORKDIR" -s "$SESSION" -T "team writer $round: $NAME" "$PROMPT_FILE" >"$OUT/writer-$round.log" 2>&1 || true
    git diff "$BASE" "$(snap)" >"$OUT/diff.patch"
    if [ ! -s "$OUT/diff.patch" ]; then
      printf 'VERDICT: FAIL\nThe writer changed nothing. See %s\n' "$OUT/writer-$round.log" >"$OUT/review-$round.md"; break
    fi
    # Round 1 sets out the review; later rounds are a short follow-up in the same reviewer session (cached prefix).
    if [ "$round" = 1 ]; then
      ASK="You review a change another model just made in $WORKDIR. Do NOT edit any file.
The task it was given: $BRIEF
The change (only this change; the repo may hold other uncommitted work, ignore that): $OUT/diff.patch
Read both. Check the change does what the task asks, nothing broken, no unrelated edits, style matches the code around it. Run the verify/test commands the task names (skip anything needing Docker or real torrents/network).
Reply in exactly this format, under 200 words, nothing else:
VERDICT: PASS or VERDICT: FAIL
then, only for FAIL or real problems, one line each: path:line: problem. fix.
then a line: TESTS: <command> -> <result line>
PASS means it can ship as is."
    else
      ASK="The writer has fixed your findings. $OUT/diff.patch now holds the whole change again; read it fresh. Review it the same way, rerun the checks, reply in the same format."
    fi
    "$0" run -m "$REVIEWER" -t sh -d "$WORKDIR" -s "${SESSION}r" -T "team review $round: $NAME" "$ASK" >"$OUT/reviewer-$round.log" 2>"$OUT/review-$round.cost" || true
    sed -n '/^VERDICT:/,$p' "$OUT/reviewer-$round.log" >"$OUT/review-$round.md"
    [ -s "$OUT/review-$round.md" ] || printf 'VERDICT: FAIL\nThe reviewer gave no verdict. See %s\n' "$OUT/reviewer-$round.log" >"$OUT/review-$round.md"
    if grep -q '^VERDICT: PASS' "$OUT/review-$round.md"; then VERDICT=PASS; break; fi
    [ "$round" -lt "$ROUNDS" ] || break
    { echo "A reviewer checked your change and found the problems below. Fix them. Same rules as before: surgical edits, no unrelated changes, do not commit. Rerun the checks and summarise."; echo; cat "$OUT/review-$round.md"; } >"$OUT/fix-$round.md"
    PROMPT_FILE="$OUT/fix-$round.md"
  done
  echo "[team] verdict=$VERDICT rounds=$round out=$OUT"
  echo "[team] diff=$OUT/diff.patch $(git diff --shortstat "$BASE" "$(snap)")"
  cat "$OUT/review-$round.md"
  tail -1 "$OUT/review-$round.cost" 2>/dev/null || true
  # the writer's cost line is on the stderr part of its log
  grep -h '^\[agents\]' "$OUT/writer-$round.log" 2>/dev/null | tail -1 | sed 's/^\[agents\]/[team] writer/' || true
}

cmd_image() {
  local MODEL=google/gemini-nano-banana-2.1 OUT="$(pwd)" N=1 REF="" opt
  while getopts "m:o:n:r:l" opt; do
    case $opt in
      m) MODEL="$OPTARG";; o) OUT="$OPTARG";; n) N="$OPTARG";; r) REF="$OPTARG";;
      l) curl -s https://openrouter.ai/api/v1/models | python3 -c 'import json,sys
for m in json.load(sys.stdin)["data"]:
  if "image" in (m.get("architecture",{}).get("output_modalities") or []): print(m["id"])'; return;;
      *) exit 2;;
    esac
  done
  shift $((OPTIND-1))
  local PROMPT="${1:?usage: agents.sh image [-m model] [-o outdir] [-n count] [-r ref.png] [-l] \"prompt\"}"
  mkdir -p "$OUT"; OUT="$(cd "$OUT" && pwd)"
  # The prompt goes through a file so no quoting survives into the agent's command line.
  local pf; pf="$(mktemp "${TMPDIR:-/tmp}/image-prompt.XXXXXX")"; printf '%s' "$PROMPT" >"$pf"
  local cmd="python3 $HERE/image.py -m $MODEL -o $OUT -n $N ${REF:+-r $REF }-f $pf"
  # A cheap agent runs the generator through its shell tool: the run, its output paths and cost show up in the UI.
  "$0" run -m flash -t sh -T "image: $(printf '%s' "$PROMPT" | tr '\n' ' ' | cut -c1-60)" \
    "Run exactly this command with your shell tool, do not change it, then reply with only the saved file paths (lines starting with /) and the line starting with [image]: $cmd"
}

cmd_ensure() { ensure_service; }

open_url() {   # the person's own browser: macOS open, WSL wslview / explorer.exe, Linux xdg-open
  if [ "$(uname -s)" = Darwin ]; then open "$1"
  elif command -v wslview >/dev/null 2>&1; then wslview "$1"
  elif grep -qi microsoft /proc/version 2>/dev/null; then explorer.exe "$1" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$1" >/dev/null 2>&1
  else echo "[agents] open $1 in your browser"; fi
}

cmd_ui() {
  ensure_service
  local url; url="$(api GET /api/info 2>/dev/null | python3 -c 'import json,sys;print(json.load(sys.stdin)["urls"][0])')"
  echo "[agents] $url"
  if [ "${1:-}" = "-o" ]; then
    local link; link="$(opencode pair 2>/dev/null | grep -o 'http[^ ]*auth/connect/[^ ]*' | head -1)"
    open_url "${link:-$url}"
  fi
}

cmd_report() {
  local port; port="$(python3 "$HERE/../../mcp/engine.py" ui-port 2>/dev/null || echo 49377)"; local host; host="$(python3 "$HERE/../../mcp/engine.py" ui-host 2>/dev/null || echo localhost)"; local url="http://$host:$port/"
  curl -s -o /dev/null --max-time 2 "$url" || { nohup python3 "$HERE/report.py" --port "$port" >/dev/null 2>&1 </dev/null & disown; sleep 1; }
  echo "[agents] $url"
  [ "${1:-}" = "-o" ] && open_url "$url" || true
}

cmd_ls() {
  local n=15; [ "${1:-}" = "-n" ] && n="${2:?}"
  ensure_service
  api GET "/api/session?limit=$n" 2>/dev/null | python3 -c '
import json,sys
for s in json.load(sys.stdin)["data"]:
    m=s.get("model") or {}
    print("%-24s %-9s %-34s $%.4f  %s"%(s["id"],s.get("outcome","running"),(m.get("providerID","?")+"/"+m.get("id","?"))[:34],s["cost"],(s.get("title") or "")[:50]))'
  api GET /api/session/active 2>/dev/null | python3 -c 'import json,sys;d=json.load(sys.stdin)["data"];print("active:",", ".join(d) if d else "none")' || true
}

cmd_stop() { local s="${1:?usage: agents.sh stop <session>}"; if native_of "$s"; then nat stop "$s"; else api POST "/api/session/$s/interrupt" >/dev/null; fi && echo "[agents] interrupted $s"; }

cmd_msg() {
  local s="${1:?usage: agents.sh msg <session> \"text\"}" t="${2:?text}"
  if native_of "$s"; then nat msg "$s" "$t"; else api POST "/api/session/$s/prompt" -d "$(python3 -c 'import json,sys;print(json.dumps({"text":sys.argv[1],"resume":True}))' "$t")" >/dev/null; fi && echo "[agents] sent to $s"
}

cmd_models() {
  cat <<'E'
haiku sonnet opus fable   Claude, subscription login (claude-code/<name>; the tier is the agent: build, sh or ro)
haiku-api sonnet-api opus-api   same Claude models through OpenRouter (API, billed in dollars)
flash               openrouter/deepseek/deepseek-v4.1-flash (default writer)
pro                 openrouter/deepseek/deepseek-v4-pro
gemini              openrouter/google/gemini-4-argon (default reviewer)
provider/model      any opencode model id, e.g. openrouter/openai/gpt-5
E
}

sub="${1:-}"; [ $# -gt 0 ] && shift
case "$sub" in
  run) cmd_run "$@";; ensure) cmd_ensure;; team) cmd_team "$@";; image) cmd_image "$@";; ui) cmd_ui "$@";; report) cmd_report "$@";;
  ls) cmd_ls "$@";; stop) cmd_stop "$@";; msg) cmd_msg "$@";; models) cmd_models;;
  *) sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; exit 2;;
esac
