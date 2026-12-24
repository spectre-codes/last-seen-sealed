#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="/home/war-daddy/Projects/GenHacks/last-seen-sealed"
PY="$REPO_DIR/.venv/bin/python3"
if [ ! -x "$PY" ]; then
  PY="python3"
fi

cd "$REPO_DIR"
"$PY" scripts/score.py
"$PY" scripts/timestamp_round.py --upgrade-only || true

if [ -n "$(git status --porcelain data/)" ]; then
  git add data/
  git commit -m "Score sealed rounds locally ($(date -u +%Y-%m-%dT%H:%MZ))"
fi
