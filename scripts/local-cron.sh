#!/bin/bash
# Pipeline every 3 hours until stopped (Ctrl-C or close pane). Dry-run only: the pipeline never sends messages.
cd /Users/nurma/vscode_projects/nace_test || exit 1
while true; do
  echo "next run at $(date -v+3H '+%H:%M')"; sleep 10800
  set -a; . ./.env; set +a
  echo "run start $(date)" | tee -a pipeline-loop.log
  GH_TOKEN=$(gh auth token) .venv/bin/python pipeline/run.py --limit 30 >> pipeline-loop.log 2>&1
  echo "run end $(date) exit $?" | tee -a pipeline-loop.log
done
