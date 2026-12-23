#!/bin/bash
# Shim: code.sh [-m model] [-d dir] [-s session] [-a agent] [-T title] brief  ->  agents.sh run (writer: -t rw; -a plan -> ro)
a=(-t rw); m=""; while getopts "m:d:s:a:T:" o; do case $o in
  m) m="${OPTARG#openrouter/deepseek/deepseek-v4.1-}"; a+=(-m "$OPTARG");; d) a+=(-d "$OPTARG");; s) a+=(-s "$OPTARG");;
  a) [ "$OPTARG" = plan ] && a+=(-t ro);; T) a+=(-T "$OPTARG");; *) exit 2;; esac; done
shift $((OPTIND-1)); exec "$(dirname "$0")/agents.sh" run "${a[@]}" "$@"
