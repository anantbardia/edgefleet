#!/usr/bin/env bash
# Wrapper so both `starttunnel.sh` and `start-tunnel.sh` work identically.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "$SCRIPT_DIR/start-tunnel.sh" "$@"
