#!/bin/bash
# Backwards-compatible wrapper — start_standalone.sh is the canonical standalone launcher.
exec bash "$(dirname "$0")/start_standalone.sh" "$@"
