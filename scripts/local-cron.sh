#!/bin/bash
# Local worker until stopped (Ctrl-C or close the pane). Dry-run only: the pipeline never sends messages.
# - every 30 s: repositories queued by "Analyze repo" in the dashboard
# - every 3 h: the full pipeline run, in the background (it takes about an hour); never two at once.
#   The first one starts 3 h after the worker does, so a restart costs nothing.
# The full runs stand in for GitHub Actions (blocked for the account). If Actions comes back, drop them
# from here, but keep the worker: only it serves the repository queue.
cd "$(dirname "$0")/.." || exit 1
LOG=pipeline-loop.log
EVERY=10800
full=
next_full=$(( $(date +%s) + EVERY ))
trap '[ -n "$full" ] && kill "$full" 2>/dev/null' EXIT  # a background job ignores Ctrl-C on its own
trap exit INT TERM HUP

say() { echo "$* $(date)" | tee -a "$LOG"; }

say "worker started"
while true; do
  set -a; . ./.env; set +a
  export GH_TOKEN=$(gh auth token)
  .venv/bin/python pipeline/run.py --queue >> "$LOG" 2>&1 || say "queue failed"
  if [ -n "$full" ] && ! kill -0 "$full" 2>/dev/null; then
    wait "$full"; say "run end, exit $?,"
    full=
  fi
  if [ -z "$full" ] && [ "$(date +%s)" -ge "$next_full" ]; then
    next_full=$(( $(date +%s) + EVERY ))
    say "run start"
    .venv/bin/python pipeline/run.py --limit 30 --max-queries 40 >> "$LOG" 2>&1 &
    full=$!
  fi
  sleep 30
done
