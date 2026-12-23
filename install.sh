#!/bin/bash
# One-line install of the delegate plugin for Claude Code on a Mac, Linux, or Windows through WSL (Ubuntu):
#   curl -fsSL https://raw.githubusercontent.com/gitmaster3000/delegate/main/install.sh | bash
# Installs what is missing (Claude Code, uv, opencode 2, browser-use), all in your home folder without admin rights,
# installs the plugin, prepares its Python, and asks once for your OpenRouter key, which goes into Claude's plugin
# settings (your keychain). Safe to run again: it skips what is there and updates the plugin.
set -uo pipefail

REPO="${DELEGATE_REPO:-gitmaster3000/delegate}"
PLUGIN="delegate@delegate-local"
OPENCODE_VERSION="2.2.6"
TTY="${DELEGATE_TTY:-/dev/tty}"
OS="$(uname -s)"
case "$OS" in
  Darwin) CHROME="${DELEGATE_CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}" ;;
  *) CHROME="${DELEGATE_CHROME:-$(command -v google-chrome || command -v google-chrome-stable || command -v chromium || echo /usr/bin/google-chrome)}" ;;
esac
WSL=""; grep -qi microsoft /proc/version 2>/dev/null && WSL=1
export PATH="${DELEGATE_SEARCH_PATH:-$HOME/.local/bin:$HOME/.opencode/bin:/opt/homebrew/bin:/usr/local/bin}:$PATH"

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  ok  %s\n' "$*"; }
warn() { printf '  !   %s\n' "$*"; }
die()  { printf '\n  x   %s\n' "$*"; exit 1; }

case "$OS" in
  Darwin|Linux) ;;
  *) die "This installer runs on macOS, Linux, or Windows inside WSL (Ubuntu). On Windows: open PowerShell, run 'wsl --install', restart, open Ubuntu and run this line there." ;;
esac

say "1/6  Checking the basics"
if ! git --version >/dev/null 2>&1; then
  [ "$OS" = Darwin ] && die "git is missing. Run: xcode-select --install   (Apple's command line tools), then run this installer again."
  die "git is missing. On Ubuntu or WSL install the git and curl packages with apt (it asks for your password), then run this installer again."
fi
ok "git"
if [ -x "$CHROME" ]; then ok "Google Chrome"
elif [ -n "$WSL" ]; then warn "no Chrome inside WSL: the browser agents need it (optional). Everything else works without it."
else warn "Google Chrome not found: install it from google.com/chrome for the browser agents. Everything else works without it."; fi

say "2/6  Claude Code"
if command -v claude >/dev/null 2>&1; then ok "claude $(claude --version 2>/dev/null | head -1)"
else
  curl -fsSL https://claude.ai/install.sh | bash || die "could not install Claude Code"
  command -v claude >/dev/null 2>&1 || die "Claude Code was installed but not found; open a new terminal and run this installer again."
  ok "Claude Code installed"
fi

say "3/6  Tools the agents use"
if command -v uv >/dev/null 2>&1; then ok "uv"
else curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh >/dev/null || die "could not install uv"; ok "uv installed"; fi
command -v uv >/dev/null 2>&1 || die "uv was installed but not found in ~/.local/bin"
oc="$(opencode --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1)"
if [ "${oc%%.*}" = "" ] || [ "${oc%%.*}" -lt 2 ] 2>/dev/null; then
  curl -fsSL https://opencode.ai/v2/install | bash -s -- --version "$OPENCODE_VERSION" --no-modify-path >/dev/null || die "could not install opencode"
  ok "opencode $OPENCODE_VERSION installed in ~/.opencode/bin"
else ok "opencode $oc"; fi
if command -v browser-use >/dev/null 2>&1; then ok "browser-use"
else uv tool install browser-use >/dev/null 2>&1 && ok "browser-use installed" || warn "could not install browser-use; the browser agents will not work until: uv tool install browser-use"; fi

say "4/6  The delegate plugin"
if [ -n "${DELEGATE_SRC:-}" ]; then   # web install: web/install.sh unpacked the plugin here; no GitHub access needed
  claude plugin marketplace add "$DELEGATE_SRC" --scope user >/dev/null 2>&1 || claude plugin marketplace update delegate-local >/dev/null 2>&1 \
    || die "could not add the plugin folder $DELEGATE_SRC to Claude"
  if claude plugin install "$PLUGIN" --scope user; then ok "installed"
  else claude plugin update "$PLUGIN" || die "could not install the plugin from $DELEGATE_SRC"; ok "updated"; fi
elif claude plugin install delegate --marketplace "$REPO" --scope user; then ok "installed"
else claude plugin update "$PLUGIN" || die "could not install the plugin from github.com/$REPO"; ok "updated"; fi

say "5/6  Its Python (once, about a minute)"
root="$(uv run --no-project --quiet --python 3.12 python - "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/plugins/installed_plugins.json" "$PLUGIN" <<'PY'
import json, sys
entries = (json.load(open(sys.argv[1])).get("plugins") or {}).get(sys.argv[2]) or []
print(next((e["installPath"] for e in entries if e.get("scope") == "user"), entries[0]["installPath"] if entries else ""))
PY
)"
[ -n "$root" ] && [ -x "$root/bin/delegate-mcp" ] || die "the plugin was installed but its folder was not found; run this installer again"
DELEGATE_UV="$(command -v uv)" "$root/bin/delegate-mcp" --setup || die "could not set up the plugin's Python"
ok "ready"

say "6/6  Your OpenRouter key"
echo "  The OpenRouter models (flash, pro, gemini) need a key: https://openrouter.ai/keys"
echo "  It is saved in Claude's plugin settings (your keychain) and never goes into a chat. opencode keeps a copy in its own settings file on this computer."
printf '  Paste it and press Enter (it stays hidden; just Enter keeps the current one): '
key=""; IFS= read -rs key < "$TTY" || true; echo
key="$(printf '%s' "$key" | tr -d '[:space:]')"
if [ -n "$key" ]; then
  case "$key" in sk-or-*) ;; *) warn "that does not look like an OpenRouter key (they start with sk-or-); saved anyway" ;; esac
  printf '%s' "$key" | uv run --no-project --quiet --python 3.12 python -c 'import json, sys; print(json.dumps({"openrouter_api_key": sys.stdin.read()}))' \
    | claude plugin configure "$PLUGIN" --values-stdin >/dev/null || die "could not save the key; add it in Claude: /plugin, then delegate, then Configure options"
  ok "key saved"
else ok "key left as it was"; fi
unset key

say "Done."
if [ "$OS" != Darwin ]; then
cat <<EOF
  1. In this terminal run:  claude   (sign in once if it asks)
     On Windows the plugin lives inside WSL, so use 'claude' in this Ubuntu window, not the Windows desktop app.
  2. Then try:  "Have 2 agents review README.md"   or run /delegate:delegate-setup for a short guided setup.
  Update later by running this same line again.
EOF
exit 0
fi
cat <<EOF
  1. Quit and reopen Claude (the desktop app, or start a new 'claude' in a terminal).
  2. In the Code tab ( </> ), try:  "Have 3 agents test https://example.com for 3 minutes"
     or run /delegate:delegate-setup for a short guided setup.
  Change the key any time in Claude: /plugin, then delegate, then Configure options.
  Update later by running this same line again.
EOF
