#!/usr/bin/env bash
# Example run: a targeted scan of mid-popularity, unbundled extensions picked by
# attack surface (search terms), followed by build and query.
#
# Run from the repo root. A full run can take many hours (about 12 minutes per
# small extension, much longer for large ones), so use tmux or nohup:
#   tmux new -s scan 'bash examples/targeted-scan.sh 2>&1 | tee scan.log'
#
# Usage: bash examples/targeted-scan.sh [scrape|build|query]   (no argument: all steps)
# Every step resumes: re-running skips finished work.
#
# Settings (environment variables, all optional):
#   WORK_DIR        output directory                       (default: work-targeted)
#   QUERIES         search terms, separated by ';'          (default: see below)
#   COUNT           extensions kept per search term         (default: 8)
#   MAX_INSTALLS    skip extensions with more installs      (default: 500000)
#   RAM             MB of memory for CodeQL                 (default: 4000)
#   DB_BUDGET       max seconds of query time per extension (default: 3600)
#   CANARY_DB       a CodeQL database of a known-bad extension to include as a
#                   sanity check, e.g. one built from formulahendry.code-runner
#                   0.12.2, which should give 2 terminal-sendText hits (default: none)
#   CODEQL, UNTRUSTIDE_DIR   where to find CodeQL and UntrustIDE (see README)

set -euo pipefail

W=${WORK_DIR:-work-targeted}
QUERIES=${QUERIES:-"terminal;run code;linter;formatter;clipboard;server"}
COUNT=${COUNT:-8}
MAX_INSTALLS=${MAX_INSTALLS:-500000}
RAM=${RAM:-4000}
DB_BUDGET=${DB_BUDGET:-3600}
STEP=${1:-all}

case "$STEP" in all|scrape|build|query) ;; *)
  echo "usage: $0 [scrape|build|query]" >&2; exit 2 ;;
esac

if [ "$STEP" = all ] || [ "$STEP" = scrape ]; then
  IFS=';' read -ra terms <<< "$QUERIES"
  for q in "${terms[@]}"; do
    python3 -m untrustide_scan scrape --work-dir "$W" --query "$q" --count "$COUNT" \
        --max-installs "$MAX_INSTALLS" --skip-bundled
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
