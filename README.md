# Extension scraper and automated querying for UntrustIDE add-ons

`untrustide_scan` is a small command-line tool that:

1. searches the VS Code Marketplace and downloads extensions (`.vsix`),
2. builds a CodeQL JavaScript database for each one,
3. runs the UntrustIDE queries (ours and the originals) on every database,
4. writes the results to CSV files you can use for graphs and analysis.

See [docs/reading-results.md](docs/reading-results.md) for how to read the results.

## Requirements

- Python 3.8 or newer. It uses only the standard library, so there is nothing to `pip install`.
- The [CodeQL CLI](https://github.com/github/codeql-cli-binaries). One comes bundled with the VS Code CodeQL extension. 
- A checkout of the UntrustIDE repo. It is **not** included here. Its `ql/` folder
  provides the `codeql/javascript-all` library, so you don't need to download any packs.

### Pointing the tool at UntrustIDE

The tool looks for UntrustIDE in this order:

1. `--untrustide-dir DIR`
2. the `UNTRUSTIDE_DIR` environment variable
3. a folder named `UntrustIDE` next to this repo, for example
   `~/src/vsc-ext-scan` and `~/src/UntrustIDE`

```bash
export UNTRUSTIDE_DIR=/path/to/UntrustIDE
```

Every `.ql` file under its `queries/` folder runs, including folders added later,
such as `clipboard-addon/`.

### Pointing the tool at CodeQL

A shell `alias codeql=...` **does not work**, instead Pick one:

```bash
# 1. pass it each time
python3 -m untrustide_scan build --codeql /path/to/codeql

# 2. or export it once (e.g. in ~/.bashrc, next to the alias)
export CODEQL=/path/to/codeql
```

If you set neither, the tool tries `codeql` on `PATH` and then the CLI bundled
with the VS Code CodeQL extension, which it finds in the usual VS Code and VS Code
Server folders (`.../globalStorage/github.vscode-codeql/distribution*/codeql/codeql`,
newest first). If you have the extension installed, you usually don't need to set anything.

## Usage

Run every command from the repository root:

```bash
python3 -m untrustide_scan --help
python3 -m untrustide_scan <command> --help
```

| Command  | What it does |
|----------|--------------|
| `scrape` | Searches the Marketplace, then downloads and extracts the VSIX files. Extensions with no `.js/.ts` files (themes, language packs) are marked `no_js`. |
| `local`  | Adds a source folder you already have (`--source DIR`) or a finished CodeQL database (`--db DIR`) to the manifest. |
| `build`  | Creates a CodeQL database for every manifest entry with status `ok`. |
| `query`  | Runs every query on every database with status `db_ok`, then writes the reports. |
| `report` | Rebuilds all CSV reports from the existing `raw/` output without running anything. |
| `run`    | Runs `scrape`, `build` and `query` in that order. It accepts all of their options. |

### Examples

For a complete example run (scrape by several search terms, build, query),
see [examples/targeted-scan.sh](examples/targeted-scan.sh). Its settings are environment
variables, for example `QUERIES="terminal;clipboard" COUNT=5 bash examples/targeted-scan.sh`.
[examples/large-scan.sh](examples/large-scan.sh) is the same scan scaled up to about
200 unique extensions (`TARGET`) across ten search terms. It takes about 2 days.
To check your setup without downloading or building anything,
[examples/sample-databases.sh](examples/sample-databases.sh) queries the databases that
ship with UntrustIDE.

```bash
export CODEQL=/path/to/codeql

# The whole pipeline: the 50 most-installed extensions
python3 -m untrustide_scan run --count 50

# Step by step, with a search term and a separate work dir
python3 -m untrustide_scan scrape --count 200 --query "terminal" --sort installs --work-dir work-terminal
python3 -m untrustide_scan build  --work-dir work-terminal --threads 4 --timeout 900
python3 -m untrustide_scan query  --work-dir work-terminal

# Only one category, sorted by rating
python3 -m untrustide_scan scrape --count 100 --category "Programming Languages" --sort rating

# Mid-popularity extensions whose code the queries can actually see
# (unbundled, not minified), searching on an attack surface
python3 -m untrustide_scan scrape --count 50 --query "terminal" --max-installs 500000 \
    --skip-bundled --work-dir work-terminal

# Run on the sample databases that come with UntrustIDE (no download or build)
bash examples/sample-databases.sh

# Run on a folder of hand-written test files
python3 -m untrustide_scan local --source path/to/my-test-ext --name test.malicious
python3 -m untrustide_scan build && python3 -m untrustide_scan query

# Try one or two queries only
python3 -m untrustide_scan query --queries "$UNTRUSTIDE_DIR"/queries/terminal-addon/terminal-sendText.ql
```

Useful options:

- `--work-dir DIR`: where everything is stored. The default is `./work`.
- `--sort installs|rating|updated|name`, `--query TEXT`, `--category C`: control the Marketplace search.
- `--max-installs N`: leave out extensions with more than N installs, such as the big
  first-party ones at the top of the install ranking. The search pages further down
  until it has `--count` extensions.
- `--skip-bundled`: leave out extensions whose main code is bundled or minified, and
  mark them `filtered`. This applies to webpack/esbuild bundles and single minified
  files. The queries mostly can't see into this kind of code: they find the `vscode`
  API through `require("vscode")`, which bundlers replace, and large bundles also hit
  the query timeouts. The check reads the `main` file from `package.json` (following
  it when it's a small loader) and ignores webview scripts. Because bundling is only
  known after download, the scrape keeps going through the search results until
  `--count` extensions pass, checking at most 10 × `--count` candidates. The filter
  applies to newly scraped extensions only. A later scrape without the flag takes
  `filtered` ones back in.
- `--threads N`: passed to CodeQL. The default, `0`, uses one thread per core.
- `--timeout SEC`: time limit for each database build. `--query-timeout SEC` sets the limit for each query on each database. Both default to 1800, and `0` turns the limit off.
- `--ram MB`: memory limit passed to CodeQL for builds and queries. The default is
  70% of physical memory. `0` uses CodeQL's own default, which can be as low as
  1800 MB and is too little for large bundled extensions.
- `--skip-minified`: let CodeQL skip files that look minified. By default the tool
  sets `CODEQL_EXTRACTOR_JAVASCRIPT_ALLOW_MINIFIED_FILES=true` so they are analyzed,
  because most extensions ship only bundled, minified JavaScript and CodeQL would
  otherwise ignore almost all of it.
- `--overwrite`: rebuild databases that already exist. `--retry-failed`: try failed builds again.
- `--rerun`: run queries again even if they already have results, including ones
  that timed out or were skipped.
- `--max-timeouts N`: after N query timeouts on one database, skip that database's
  remaining queries. The default is 2, and `0` never skips.
- `--db-query-budget SEC`: total query time allowed per database. Once it is used
  up, that database's remaining queries are recorded as `skipped`, and the query
  running when it runs out is cut short as a `timeout`. This catches extensions
  where every query is slow but none hits `--query-timeout`. The default is 3600,
  and `0` turns it off.
- `--retry-timeouts`: retry queries that timed out or were skipped in an earlier
  run. Without it they are left alone, so resuming a run doesn't spend the same
  hours again.
- `--no-preflight`: don't type-check the queries before running them.
- `--keep-bqrs`: keep CodeQL's raw `.bqrs` result files.
- `--untrustide-dir DIR`: the UntrustIDE repo root (see above). By default, every
  query under its `queries/` folder runs. On each database, `source-and-sink`,
  `terminal-addon` and `envVar-addons` run first, then `dataflow`, then any other folder.

### Resuming and failures

Every step skips work that is already done. That covers downloaded VSIX files,
extracted sources, finished databases, and queries that already have a CSV. If
a run is interrupted or crashes, run the same command again to continue.

When one extension fails to download, extract, build or run a query, the tool
prints a `!` line, records the problem, and moves on to the next one. The manifest
`status` and `error` columns hold the details, and so do the log files: `work/db/<ext>.create.log`
for builds and `work/raw/<ext>/<query>.log` for queries. Every log line starts with a timestamp.

To keep failures cheap, the `query` step:

- **Checks all queries first.** One `codeql query compile --check-only` call
  (about a minute) finds queries that don't compile. They are reported once and
  recorded as `compile_error` instead of failing on every database.
- **Runs cheap queries first.** On each database, `source-and-sink`, then
  `terminal-addon`, then `envVar-addons`, then `dataflow`. Databases run smallest first.
- **Limits time per database.** After `--max-timeouts` timeouts on one database,
  or once it has used `--db-query-budget` seconds of query time, its remaining
  queries are recorded as `skipped`. `summary.csv` counts them in its `skipped` column.
- **Updates the reports after every database,** so you can look at them during a long run.

A build killed for running out of memory (exit status 137) is retried once with one
thread. If it fails again, its manifest `error` starts with `oom:`.

Expect database builds to take from about 20 seconds to several minutes per
extension. The first query run against a database also compiles the query,
which takes about a minute.

## Output files

Everything goes under the work directory:

```
work/
  vsix/                     downloaded .vsix packages
  src/<ext>/extension/      extracted source (<ext> = publisher.name@version)
  db/<ext>/                 CodeQL databases (+ <ext>.create.log)
  raw/<ext>/<query>.csv     decoded results of one query on one extension
  raw/<ext>/<query>.failed  marker: this query failed for this extension; the first
                            line is `reason: compile_error|timeout|oom|error|skipped`
  results/
    manifest.csv
    results.csv
    summary.csv
    query_totals.csv
```

Query names in the outputs are paths relative to `UntrustIDE/queries`, for example
`dataflow/config-to-shell.ql`.

Next to every outcome, `raw/<ext>/<query>.qhash` stores a fingerprint of the query
and of the `.qll` files in its folder and the folders above it. When a query or one
of those libraries changes, the next `query` run runs it again on every database.
Results from before fingerprints existed are kept. Use `--rerun` for those if the
query has changed since. Changes to the CodeQL standard library in `ql/` aren't
tracked.

**`manifest.csv`** has one row per extension: `extension_id, publisher, name,
display_name, version, install_count, last_updated, vsix_url, source_dir, status,
db_dir, error`. The `status` column is one of:

| status | meaning |
|--------|---------|
| `ok` | sources extracted, waiting for `build` |
| `no_js` | no JavaScript/TypeScript, skipped |
| `filtered` | left out by `--skip-bundled`; `error` says why |
| `download_failed` / `extract_failed` | see `error` |
| `db_ok` | the database is ready, or was added with `local --db` |
| `db_failed` | the database build failed; see `error` and the create log |

**`results.csv`** has one row per distinct query hit: `extension_id, version, query,
query_category, result_index, message, location, details, path_count`.
Path queries return one row per source-to-sink path, so in bundled code the same
location can repeat thousands of times. Rows with the same `location` and `message`
are merged, and `path_count` says how many raw rows each one stands for.
- `query_category` is the query's top-level folder, for example `dataflow`.
- `message` is the query's message, with any `$@` placeholders filled in.
- `location` is `/path/file.js:startLine:startCol:endLine:endCol`.
- `details` lists the other selected columns as `name=value; ...`.

**`summary.csv`** has one row per extension: `extension_id, version, install_count,
db_status`, one column per query holding the number of distinct hits, and then
`total_results, queries_failed, timeouts`. The reports always cover every query with
results under `raw/`, even when `--queries` ran only some of them.
A blank cell means the query failed or never ran, which is different from `0`.
`db_status` is `ok`, `failed` or `skipped`.

**`query_totals.csv`** has one row per query: `query, extensions_run,
extensions_with_hits, total_results, total_paths`, then how many extensions it
failed on, by reason: `timeouts, oom, compile_errors, errors, skipped`. Read
`extensions_run` together with these. A query that timed out on the 14 largest
extensions has really only been run on the small ones.

## Adding new queries

1. Put a `.ql` file anywhere under `UntrustIDE/queries/`, for example
   `UntrustIDE/queries/terminal-addon/my-query.ql`. Shared code
   goes in a `.qll` file next to it, and `.qll` files are never run as queries.
   `example.ql` is skipped as well.
2. Start the file with `import javascript`. Because the file sits inside the
   UntrustIDE workspace, the libraries are found automatically.
3. End it with a `select`. Put the element that should provide the location first,
   then a message string. For example: `select call, "terminal.sendText call"`.
   Path queries such as `select sink.getNode(), source, sink, "Flow from $@", source.getNode(), "here"`
   work too, because the `$@` placeholders get filled in from the later string columns.
4. Run `python3 -m untrustide_scan query`. Only the new query runs (plus any you
   edited), since the existing results are reused. The summary gets a new column for it.

To run only some queries, use
`--queries "$UNTRUSTIDE_DIR"/queries/my-folder "$UNTRUSTIDE_DIR"/queries/dataflow ...`.
When you pass `--queries`, only those queries run, and folders are searched
recursively.

## Tests

The unit tests run offline in under a second. They don't need the network or CodeQL:

```bash
python3 -m unittest discover -s tests -v
```
