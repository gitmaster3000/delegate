#!/bin/bash
# Shim -> agents.sh team
exec "$(dirname "$0")/agents.sh" team "$@"
