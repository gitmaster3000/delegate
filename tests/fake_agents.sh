#!/bin/bash
# Stand-in for agents.sh in tests. `run` echoes; a review step answers FAIL until FAKE_PASS_ON (default 2) calls, then PASS.
# FAKE_DIR holds counters. FAKE_FAIL_STEP=<substring of title> makes that call exit 1. FAKE_SLEEP delays a call.
# FAKE_REPLY=<text>, when set, is the reply verbatim instead of the title-based logic above.
# FAKE_REPLY_DIR=<folder>, when set: a file there named by a word contained in the call's title is the reply (before the
# cost line); first match in alphabetical order. `<word>.2`, `<word>.3` … reply to that word's 2nd, 3rd call (counted per
# word in FAKE_DIR); with no numbered file the plain `<word>` file answers again.
set -u
cmd="$1"; shift
[ "$cmd" = ensure ] && { echo "${DELEGATE_OPENCODE_CONFIG:-}" >> "$FAKE_DIR/ensures"; exit 0; }
[ "$cmd" = msg ] && { echo "$1|$2" >> "$FAKE_DIR/msgs"; exit 0; }
[ "$cmd" = stop ] && { echo "stopped $1" >> "$FAKE_DIR/stops"; exit 0; }

reply_from_dir() {
  local title="$1" f base suffix n file
  [ -n "${FAKE_REPLY_DIR:-}" ] && [ -d "${FAKE_REPLY_DIR}" ] || return 1
  for f in $(ls -A "$FAKE_REPLY_DIR" 2>/dev/null | LC_ALL=C sort); do
    base="$f"; suffix="${f##*.}"
    if [ "$suffix" != "$f" ] && [ -n "$suffix" ] && [ -z "${suffix//[0-9]/}" ]; then base="${f%.*}"; fi   # `<word>.2` counts as the word
    case "$title" in *"$base"*) ;; *) continue ;; esac
    n=1
    [ -f "$FAKE_DIR/reply.$base" ] && n=$(( $(cat "$FAKE_DIR/reply.$base") + 1 ))
    echo "$n" > "$FAKE_DIR/reply.$base"
    file="$FAKE_REPLY_DIR/$base.$n"
    [ -f "$file" ] || file="$FAKE_REPLY_DIR/$base"
    [ -f "$file" ] || continue
    cat "$file"
    return 0
  done
  return 1
}

title=""; model=""; session=""; agent=""; engine=""
while getopts "m:t:d:s:T:a:E:" o; do case $o in m) model="$OPTARG";; E) engine="$OPTARG";; T) title="$OPTARG";; s) session="$OPTARG";; a) agent="$OPTARG";; esac; done
shift $((OPTIND-1)); prompt="$(cat "$1")"
echo "$model|$session|$title|$agent|${DELEGATE_OPENCODE_CONFIG:-}|$engine" >> "$FAKE_DIR/calls"
[ -n "${FAKE_SLEEP:-}" ] && sleep "$FAKE_SLEEP"
if [ -n "${FAKE_FAIL_STEP:-}" ] && [[ "$title" == *"$FAKE_FAIL_STEP"* ]]; then echo "[budget] not started: test limit" >&2; exit 1; fi
if reply_from_dir "$title"; then
  :
elif [ -n "${FAKE_REPLY:-}" ]; then
  printf '%s\n' "$FAKE_REPLY"
else
case "$title" in
  *review*|*critique*|*check*) n=$(grep -cE "review|critique|check" "$FAKE_DIR/calls"); if [ "$n" -ge "${FAKE_PASS_ON:-2}" ]; then echo "VERDICT: PASS"; else echo "VERDICT: FAIL"; echo "a.py:1: bad. fix."; fi;;
  *write*) echo "wrote [$prompt]" | head -c 4000; echo "changed" >> "${FAKE_WORK:-/dev/null}";;
  *) echo "out of $title";;
esac
fi
echo "[agents] session=$session model=$model cost_usd=0.0100 cache_hit=50% input=1 cache_read=1 cache_write=0 output=1 outcome=succeeded" >&2
