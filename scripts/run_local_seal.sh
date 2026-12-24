#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="/home/war-daddy/Projects/GenHacks/last-seen-sealed"
PY="$REPO_DIR/.venv/bin/python3"
if [ ! -x "$PY" ]; then
  PY="python3"
fi

cd "$REPO_DIR"
OUT_FILE="$(mktemp)"
trap 'rm -f "$OUT_FILE"' EXIT

GITHUB_OUTPUT="$OUT_FILE" "$PY" scripts/seal.py

if grep -q '^skipped=true$' "$OUT_FILE"; then
  echo "Slot already sealed; skipping timestamp and commit."
  exit 0
fi

ROUND_ID="$(grep '^round_id=' "$OUT_FILE" | cut -d= -f2-)"
ROUND_FILE="$(grep '^round_file=' "$OUT_FILE" | cut -d= -f2-)"
N_CASES="$(grep '^n_cases=' "$OUT_FILE" | cut -d= -f2-)"

"$PY" scripts/timestamp_round.py "$ROUND_FILE"

git add data/ certs/
git commit -m "Seal round ${ROUND_ID} locally (${N_CASES} buoys, RFC 3161 + OTS)"
