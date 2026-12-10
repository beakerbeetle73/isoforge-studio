#!/usr/bin/env bash
cd "$HOME/Projects/isoforge" || exit 1
export PYTHONPATH="$HOME/Projects/isoforge:${PYTHONPATH}"
exec python3 "$HOME/Projects/isoforge/app.py" "$@"
