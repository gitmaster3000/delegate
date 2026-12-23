#!/bin/bash
# Shim -> agents.sh image
exec "$(dirname "$0")/agents.sh" image "$@"
