# How to read scan results

After a `query` run, the reports are in `<work-dir>/results/`. Start with the  
summary, find the extensions with hits that matter, and then check each hit in the source.

## 1\. Did the run work?

Check these before you trust the numbers:

- **The run log.** Lines starting with `!` are failures. The last line of each database  
    says `N ran, M failed`.
- **The canary.** If you added a known-bad extension (for example `formulahendry.code-runner`, which should  
    give 2 `terminal-sendText` hits), confirm it still finds what it should.
- **`query_totals.csv`.** Look at `extensions_run` next to the failure columns. A query  
    that failed everywhere with `compile_errors` never ran. The `dataflow/config-to-*.ql`  
    files are templates with a `${...}` placeholder and always fail like this.
- **`manifest.csv`, `status` column.** Only `db_ok` extensions were queried. `filtered`  
    (bundled or minified), `no_js` and `db_failed` ones were not. The `error` column says why.

## Spreadsheet-friendly files

Open these two in Sheets or Numbers first. `summary.csv` and `results.csv` hold the same
data in the full, wide form that the charts use.

- **`overview.csv`**: one row per extension, most severe first. `high`, `medium` and `low`
  are hit counts per tier (see section 3), `top_hits` lists the three most severe queries
  with counts, and `incomplete` = `yes` means timeouts or skipped queries.
- **`hits.csv`**: one row per hit, sorted by `severity`. `file`, `line` and `col` are
  relative to the extension folder (`abs_path` has the full path), and `source` /
  `source_file` / `source_line` say where untrusted data comes from.

To rebuild them (and all other reports) from `raw/` without running anything:
`python3 -m untrustide_scan report --work-dir DIR`.

## 2\. Find the interesting extensions: `summary.csv`

`summary.csv` has one row per extension and one column per query, and each cell is the number of distinct hits.

- **Blank** means the query failed or never ran. **`0`** means it ran and found nothing.
- `timeouts` or `skipped` > 0 means the row is incomplete. `skipped` counts queries
  that never ran because the database used up its time budget (`--max-timeouts`,
  `--db-query-budget`).
- `db_status` = `skipped` means the extension never got a database (filtered, no JS, etc.).

Quick view, sorted by total hits:

```bash
python3 - <<'EOF'
import csv
rows = list(csv.DictReader(open('work/results/summary.csv')))
qs = [c for c in rows[0] if c.endswith('.ql')]
for r in sorted(rows, key=lambda r: -int(r['total_results'] or 0)):
    hits = {q.split('/')[-1][:-3]: r[q] for q in qs if r[q] not in ('', '0')}
    if hits: print(r['extension_id'], r['total_results'], hits)
EOF
```

## 3\. Which queries matter

A high `total_results` does not by itself mean an extension is risky. Rank hits by query type:

| Signal | Queries | Meaning |
| --- | --- | --- |
| **High** | `terminal-addon/untrusted-to-terminal`, `child-process-addon/untrusted-to-child-process`, `cmdExec-addon/untrusted-to-execute-command`, `dataflow/*-to-shell`, `dataflow/*-to-eval`, `clipboard-addon/*`, `envVar-addons/envVar-to-network` | Source-to-sink **flow**: untrusted data (a setting, file, network response, env var) reaches a dangerous call. Check every one. |
| **Medium** | `dataflow/*-to-fileWrite`, `dataflow/filter-file-write/*`, `envVar-addons/envVar-to-fileWrite`, `terminal-addon/terminal-sendText`, `source-and-sink/eval`, `source-and-sink/shell`, `child-process-addon/child-process-sinks` | A dangerous call exists, or data flows into a file write. Worth a look, often harmless. |
| **Low** | `source-and-sink/workspace-setting-api`, `dataflow/vscode-getConfiguration-node`, `source-and-sink/file-read`, `filewrite`, `insecure-url`, `envVar` | Only says the extension *uses* an API. Useful for context, not a finding. |

## 4\. Look at a single hit: `results.csv`

`results.csv` has one row per distinct hit:

```
extension_id, version, query, query_category, result_index, message, location, details, path_count
```

- `location`: `/path/to/file.js:startLine:startCol:endLine:endCol`. The path points into  
    `<work-dir>/src/<ext>@<version>/extension/`, so you can open it directly.
- `message`: what the query found, e.g. *"Shell command (createTerminal shell) depends on a workspace setting."*
- `details`: the other columns of the query as `name=value; ...`. For flow queries this  
    includes `source=...` and `source__location=...`, which say **where the untrusted data comes from**.
- `path_count`: how many raw paths were merged into this row. A big number usually means  
    many routes to the same sink, not many separate bugs.

Pull the high-signal rows:

```bash
grep -E 'untrusted-to-terminal|-to-shell|-to-eval|clipboard-to' work/results/results.csv
```

## 5\. Check a hit by hand

For each high-signal hit:

1.  **Open the source** at `location` and at `source__location`. Confirm the data really  
    flows (the query can be wrong, e.g. a `source=require("path")` is not real input).
2.  **Can an attacker control the source?** For settings, open the extension's  
    `package.json` → `contributes.configuration`. A setting with `"scope": "machine"` or  
    `"application"` can't be set from a repo's `.vscode/settings.json`. Any other scope can.
3.  **Is it limited by Workspace Trust?** In `package.json`, check `capabilities.untrustedWorkspaces`.  
    If it's missing or `supported: false`, the extension is disabled in Restricted Mode, so the  
    attack only works after the user trusts the folder. That's still the UntrustIDE threat model,  
    but note it. `supported: true` or `"limited"` without restricting the setting is worse.
4.  **When does it run?** `activationEvents` of `*` or `onStartupFinished`, or a call on  
    activation, means it fires when the folder opens. Behind a command means the user has to click something.
5.  **Is it intended?** Some extensions document the behavior (e.g. "runs the CTest path from  
    CMakeCache.txt"). Record those as known patterns, not bugs.

## 6\. Raw per-query output

If something looks off, open `<work-dir>/raw/<ext>@<version>/`:

- `<query>.csv`: that query's decoded results for this extension.
- `<query>.failed`: the first line gives the reason (`compile_error`, `timeout`, `oom`, `error`, `skipped`).
- `<query>.log`: CodeQL's output for that run.
- `<work-dir>/db/<ext>@<version>.create.log`: why a database build failed.
