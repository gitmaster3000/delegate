#!/bin/bash
# Shim: delegate.sh [-m model] [-d dir] [-t "Tools"] [-b] [-H] "prompt"  ->  agents.sh run (-H is ignored: every run is visible)
a=(); while getopts "m:d:t:bH" o; do case $o in m) a+=(-m "$OPTARG");; d) a+=(-d "$OPTARG");; t) a+=(-t "$OPTARG");; b) a+=(-b);; H) ;; *) exit 2;; esac; done
shift $((OPTIND-1)); exec "$(dirname "$0")/agents.sh" run "${a[@]}" "$@"
