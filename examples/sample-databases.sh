#!/usr/bin/env bash
# Example run: query the CodeQL databases that ship with UntrustIDE in
# sample-data/. No download or build is needed, so this is the simplest way to
# check that CodeQL, UntrustIDE and this tool all work together.
#
# Run from the repo root. All queries on all five databases take roughly
# 1-3 hours (about 30 seconds per query per database):
#   bash examples/sample-databases.sh 2>&1 | tee samples.log
#
# Usage: bash examples/sample-databases.sh [add|query]   (no argument: both)
# Every step resumes: re-running skips finished work.
#
# Settings (environment variables, all optional):
#   WORK_DIR        output directory                       (default: work-samples)
#   RAM             MB of memory for CodeQL                 (default: 4000)
#   UNTRUSTIDE_DIR  the UntrustIDE repo                     (default: ../UntrustIDE)
#   CODEQL          the codeql CLI (see README)
#
# Reports end up in $WORK_DIR/results/; see docs/reading-results.md.

set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
UNTRUSTIDE=${UNTRUSTIDE_DIR:-$REPO/../UntrustIDE}
W=${WORK_DIR:-work-samples}
RAM=${RAM:-4000}
STEP=${1:-all}

case "$STEP" in all|add|query) ;; *)
  echo "usage: $0 [add|query]" >&2; exit 2 ;;
esac

SAMPLES="$UNTRUSTIDE/sample-data"
if [ ! -d "$SAMPLES" ]; then
  echo "no sample-data folder in $UNTRUSTIDE; set UNTRUSTIDE_DIR" >&2
  exit 1
fi

if [ "$STEP" = all ] || [ "$STEP" = add ]; then
  for db in "$SAMPLES"/*/; do
    [ -f "$db/codeql-database.yml" ] || continue
    dir=$(basename "$db")              # e.g. jebbs.plantuml-2.17.4
    name=${dir%-*}                     # jebbs.plantuml
    version=${dir##*-}                 # 2.17.4
    python3 -m untrustide_scan local --work-dir "$W" --db "$db" \
        --name "$name" --version "$version"
  done
fi

if [ "$STEP" = all ] || [ "$STEP" = query ]; then
  UNTRUSTIDE_DIR="$UNTRUSTIDE" python3 -m untrustide_scan query --work-dir "$W" --ram "$RAM"
fi

echo "Done. Reports: $W/results/ (see docs/reading-results.md)"
