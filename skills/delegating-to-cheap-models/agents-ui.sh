#!/bin/bash
# Shim -> agents.sh ui
exec "$(dirname "$0")/agents.sh" ui "$@"
