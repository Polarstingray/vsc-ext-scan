#!/usr/bin/env bash
# Larger targeted scan: about 200 mid-popularity, unbundled extensions picked by
# attack surface (search terms), followed by build and query.
#
# Same approach as targeted-scan.sh, scaled up. Extensions often match several
# search terms, so a fixed count per term gives fewer unique extensions than
# terms x count. This script scrapes COUNT per term, then raises the count in
# rounds of STEP_COUNT until TARGET unique extensions are kept or the searches
# stop finding new ones.
#
# Expect about 2 days on a 4-core machine (roughly 14 minutes per extension,
# with each extension's queries capped at DB_BUDGET seconds). Use tmux or nohup:
#   tmux new -s scan 'bash examples/large-scan.sh 2>&1 | tee large-scan.log'
#
# Usage: bash examples/large-scan.sh [scrape|build|query]   (no argument: all steps)
# Every step resumes: re-running skips finished work.
#
# Settings (environment variables, all optional):
#   WORK_DIR        output directory                         (default: work-large)
#   QUERIES         search terms, separated by ';'            (default: see below)
#   TARGET          unique extensions to keep                 (default: 200)
#   COUNT           extensions kept per search term, 1st pass (default: 20)
#   STEP_COUNT      added to the per-term count each top-up   (default: 10)
#   MAX_ROUNDS      top-up rounds at most                     (default: 5)
#   MAX_INSTALLS    skip extensions with more installs        (default: 500000)
#   RAM             MB of memory for CodeQL                   (default: 4000)
#   DB_BUDGET       max seconds of query time per extension   (default: 3600)
#   CANARY_DB       a CodeQL database of a known-bad extension to include as a
#                   sanity check (see targeted-scan.sh)       (default: none)
#   CODEQL, UNTRUSTIDE_DIR   where to find CodeQL and UntrustIDE (see README)

set -euo pipefail

W=${WORK_DIR:-work-large}
# The six terms of targeted-scan.sh plus four more attack surfaces: process
# spawning (git, docker, ssh) and code that runs during debugging.
QUERIES=${QUERIES:-"terminal;run code;linter;formatter;clipboard;server;git;docker;ssh;debug"}
TARGET=${TARGET:-200}
COUNT=${COUNT:-20}
STEP_COUNT=${STEP_COUNT:-10}
MAX_ROUNDS=${MAX_ROUNDS:-5}
MAX_INSTALLS=${MAX_INSTALLS:-500000}
RAM=${RAM:-4000}
DB_BUDGET=${DB_BUDGET:-3600}
STEP=${1:-all}

case "$STEP" in all|scrape|build|query) ;; *)
  echo "usage: $0 [scrape|build|query]" >&2; exit 2 ;;
esac

# Unique Marketplace extensions in the manifest that will get (or got) a database.
kept() {
  python3 -I - "$W/results/manifest.csv" <<'EOF'
import csv, sys, os
path = sys.argv[1]
if not os.path.isfile(path):
    print(0); sys.exit()
with open(path, newline="") as f:
    print(sum(1 for r in csv.DictReader(f)
              if r["status"] in ("ok", "db_ok", "db_failed") and r["publisher"] != "local"))
EOF
}

# scrape_all N [stop]: scrape N per term; with "stop", end early once TARGET is kept.
scrape_all() {
  local n=$1 stop=${2:-}
  IFS=';' read -ra terms <<< "$QUERIES"
  for q in "${terms[@]}"; do
    if [ -n "$stop" ] && [ "$(kept)" -ge "$TARGET" ]; then
      return
    fi
    python3 -m untrustide_scan scrape --work-dir "$W" --query "$q" --count "$n" \
        --max-installs "$MAX_INSTALLS" --skip-bundled
  done
}

if [ "$STEP" = all ] || [ "$STEP" = scrape ]; then
  n=$COUNT
  scrape_all "$n"
  have=$(kept)
  echo "== $have of $TARGET unique extensions kept (count $n per term)"
  round=0
  while [ "$have" -lt "$TARGET" ] && [ "$round" -lt "$MAX_ROUNDS" ]; do
    round=$((round + 1))
    n=$((n + STEP_COUNT))
    echo "== top-up round $round: count $n per term"
    scrape_all "$n" stop
    before=$have
    have=$(kept)
    echo "== $have of $TARGET unique extensions kept"
    if [ "$have" -le "$before" ]; then
      echo "== no new extensions found; stopping at $have" >&2
      break
    fi
  done
  if [ -n "${CANARY_DB:-}" ]; then
    python3 -m untrustide_scan local --work-dir "$W" --db "$CANARY_DB"
  fi
fi

if [ "$STEP" = all ] || [ "$STEP" = build ]; then
  python3 -m untrustide_scan build --work-dir "$W" --ram "$RAM" --retry-failed
fi

if [ "$STEP" = all ] || [ "$STEP" = query ]; then
  python3 -m untrustide_scan query --work-dir "$W" --ram "$RAM" --db-query-budget "$DB_BUDGET"
fi

echo "Done. Reports: $W/results/ (see docs/reading-results.md)"
