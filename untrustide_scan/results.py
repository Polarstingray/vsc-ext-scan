"""Combine per-extension, per-query decoded CSVs into analysis-friendly tables.

Expected layout (produced by the pipeline)::

    work/raw/<ext-dir>/<query-slug>.csv     decoded results (see codeql.py)
    work/raw/<ext-dir>/<query-slug>.failed  optional marker: query run/decode failed
                                            (first line ``reason: <reason>``)

``<ext-dir>`` is ``ext_dir_name(extension_id, version)`` and ``<query-slug>``
is ``codeql.query_slug(relpath)`` (``dataflow/config-to-shell.ql`` ->
``dataflow__config-to-shell``).

Outputs:
    results.csv       long format, one row per distinct (location, message) hit
                      of a query; ``path_count`` is how many raw rows it stood for
    summary.csv       one row per extension, one count column per query
    query_totals.csv  one row per query, with failure counts by reason
    hits.csv          results.csv made easy to read in a spreadsheet: severity,
                      short query name, relative file / line / col, source
    overview.csv      one row per extension, ranked by severity, with hit
                      counts per tier and a short list of the top hits
"""

import csv
import fnmatch
import re
from pathlib import Path

from .codeql import (FAIL_COMPILE, FAIL_ERROR, FAIL_OOM, FAIL_REASONS,
                     FAIL_SKIPPED, FAIL_TIMEOUT, LOCATION_SUFFIX,
                     classify_failure, slug_to_query)

RESULTS_COLUMNS = ["extension_id", "version", "query", "query_category",
                   "result_index", "message", "location", "details", "path_count"]
TOTALS_COLUMNS = ["query", "extensions_run", "extensions_with_hits", "total_results",
                  "total_paths", "timeouts", "oom", "compile_errors", "errors",
                  "skipped"]
# query_totals.csv column for each failure reason.
_REASON_COLUMNS = {FAIL_TIMEOUT: "timeouts", FAIL_OOM: "oom",
                   FAIL_COMPILE: "compile_errors", FAIL_ERROR: "errors",
                   FAIL_SKIPPED: "skipped"}
FAILED_MARKER_SUFFIX = ".failed"
_REASON_PREFIX = "reason: "

HITS_COLUMNS = ["severity", "extension_id", "version", "query", "message", "file",
                "line", "col", "source", "source_file", "source_line", "path_count",
                "abs_path"]
OVERVIEW_COLUMNS = ["extension_id", "version", "install_count", "db_status", "high",
                    "medium", "low", "top_hits", "incomplete"]

# Signal tiers: the table in docs/reading-results.md.  First match wins;
# queries that match nothing are "low" (they only report that an API is used).
SEVERITIES = ("high", "medium", "low")
TIER_PATTERNS = {
    "high": ["terminal-addon/untrusted-to-terminal.ql",
             "child-process-addon/untrusted-to-child-process.ql",
             "cmdExec-addon/untrusted-to-execute-command.ql",
             "dataflow/*-to-shell.ql", "dataflow/*-to-eval.ql", "clipboard-addon/*",
             "envVar-addons/envVar-to-network.ql"],
    "medium": ["dataflow/*-to-fileWrite.ql", "dataflow/filter-file-write/*",
               "envVar-addons/envVar-to-fileWrite.ql",
               "terminal-addon/terminal-sendText.ql",
               "source-and-sink/eval.ql", "source-and-sink/shell.ql",
               "child-process-addon/child-process-sinks.ql"],
}

# "/abs/file.js:1:2:3:4" or "file:///abs/file.js:1:2" inside fallback CSV cells.
_LOC_RE = re.compile(r"((?:file:)?/[^\s:,;\"']+):(\d+)(?::(\d+))?(?::(\d+):(\d+))?")


# --------------------------------------------------------------------------
# naming helpers
# --------------------------------------------------------------------------

def ext_dir_name(extension_id, version):
    """Directory name for one extension version: ``publisher.name@1.2.3``.

    ``@`` cannot appear in extension ids or versions, so the name can be
    parsed back unambiguously.
    """
    raw = "%s@%s" % (extension_id, version) if version else str(extension_id)
    return re.sub(r"[^A-Za-z0-9._@+-]", "_", raw)


def parse_ext_dir_name(name):
    """Inverse of ``ext_dir_name``: returns ``(extension_id, version)``."""
    ext_id, sep, version = name.rpartition("@")
    if not sep:
        return name, ""
    return ext_id, version


def query_category(query_rel):
    """Top-level folder of a query relpath (``dataflow``), or ``""``."""
    parts = query_rel.split("/")
    return parts[0] if len(parts) > 1 else ""


# --------------------------------------------------------------------------
# row interpretation (pure; unit-testable)
# --------------------------------------------------------------------------

def _substitute_placeholders(message, labels):
    """Replace successive ``$@`` with the given labels (like VS Code does)."""
    if "$@" not in message or not labels:
        return message
    it = iter(labels)

    def repl(m):
        try:
            return next(it)
        except StopIteration:
            return m.group(0)
    return re.sub(r"\$@", repl, message)


def interpret_row(header, row):
    """Return ``(message, location, details)`` for one decoded result row."""
    row = list(row) + [""] * (len(header) - len(row))
    pairs = list(zip(header, row))
    loc_cols = {h for h in header if h.endswith(LOCATION_SUFFIX)}
    entity_cols = {h[:-len(LOCATION_SUFFIX)] for h in loc_cols}

    # location: first non-empty __location column, else regex over all cells.
    location = ""
    location_col = None
    for h, v in pairs:
        if h in loc_cols and v:
            location, location_col = v, h
            break
    if not location:
        for _, v in pairs:
            m = _LOC_RE.search(v or "")
            if m:
                location = m.group(0)
                if location.startswith("file:"):
                    location = re.sub(r"^file:(//)?", "", location)
                break

    # message
    if loc_cols:
        # Structured decode: message = first non-entity column, preferring one
        # with $@ placeholders.
        plain = [(i, h, v) for i, (h, v) in enumerate(pairs)
                 if h not in loc_cols and h not in entity_cols]
    else:
        # Fallback CodeQL CSV: we can't tell kinds apart; skip column 0 (the
        # alert element) when there is more than one column.
        plain = [(i, h, v) for i, (h, v) in enumerate(pairs)
                 if i > 0 or len(pairs) == 1]
    msg_idx = None
    for i, _, v in plain:
        if "$@" in (v or ""):
            msg_idx = i
            break
    if msg_idx is None and plain:
        msg_idx = plain[0][0]

    message = ""
    if msg_idx is not None:
        message = pairs[msg_idx][1]
        # Labels for $@ are the plain (string) columns after the message.
        labels = [v for i, _, v in plain if i > msg_idx]
        message = _substitute_placeholders(message, labels)

    details = "; ".join("%s=%s" % (h, v) for i, (h, v) in enumerate(pairs)
                        if i != msg_idx and v != "" and h != location_col)
    return message, location, details


def read_decoded_csv(path):
    """Return ``(header, rows)`` of a decoded CSV (empty file -> ([], []))."""
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if header is None:
            return [], []
        return header, [r for r in reader if r]


# --------------------------------------------------------------------------
# failure markers
# --------------------------------------------------------------------------

def write_failure_marker(path, reason, text=""):
    """Write a ``.failed`` marker whose first line records the reason."""
    Path(path).write_text("%s%s\n%s" % (_REASON_PREFIX, reason, text or ""),
                          encoding="utf-8")


def read_failure_reason(path):
    """Reason stored in a ``.failed`` marker.  Markers written before reasons
    were recorded are classified from their log text."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return FAIL_ERROR
    first = text.split("\n", 1)[0].strip()
    if first.startswith(_REASON_PREFIX):
        reason = first[len(_REASON_PREFIX):].strip()
        if reason in FAIL_REASONS:
            return reason
    return classify_failure(text)


# --------------------------------------------------------------------------
# collect / summarize
# --------------------------------------------------------------------------

def _write_csv(path, columns, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def collect(raw_root, out_csv=None):
    """Walk ``raw_root/<ext-dir>/<query-slug>.csv`` and build the long table.

    Path queries emit one raw row per (source, sink) path, so in bundled code
    one location can repeat thousands of times.  Rows of one query on one
    extension are therefore merged by ``(location, message)``; ``path_count``
    holds how many raw rows each merged row stands for.

    Writes ``out_csv`` (if given) with ``RESULTS_COLUMNS`` and returns
    ``(rows, counts)`` where ``counts[ext_dir][query_rel]`` is the number of
    distinct results, or ``None`` if the query failed for that extension (a
    ``<slug>.failed`` marker without a CSV; see ``collect_failures``).
    """
    raw_root = Path(raw_root)
    rows, counts = [], {}
    if raw_root.is_dir():
        for ext_dir in sorted(p for p in raw_root.iterdir() if p.is_dir()):
            ext_id, version = parse_ext_dir_name(ext_dir.name)
            ext_counts = counts.setdefault(ext_dir.name, {})
            for marker in sorted(ext_dir.glob("*" + FAILED_MARKER_SUFFIX)):
                slug = marker.name[:-len(FAILED_MARKER_SUFFIX)]
                if not (ext_dir / (slug + ".csv")).exists():
                    ext_counts[slug_to_query(slug)] = None
            for csv_path in sorted(ext_dir.glob("*.csv")):
                query_rel = slug_to_query(csv_path.stem)
                header, data = read_decoded_csv(csv_path)
                merged = {}
                for idx, r in enumerate(data):
                    message, location, details = interpret_row(header, r)
                    key = (location, message)
                    if key in merged:
                        merged[key]["path_count"] += 1
                        continue
                    merged[key] = {
                        "extension_id": ext_id,
                        "version": version,
                        "query": query_rel,
                        "query_category": query_category(query_rel),
                        "result_index": idx,
                        "message": message,
                        "location": location,
                        "details": details,
                        "path_count": 1,
                    }
                ext_counts[query_rel] = len(merged)
                rows.extend(merged.values())
    if out_csv:
        _write_csv(out_csv, RESULTS_COLUMNS, rows)
    return rows, counts


def collect_failures(raw_root):
    """``{ext_dir: {query_rel: reason}}`` for every query that has a
    ``.failed`` marker and no results CSV."""
    raw_root = Path(raw_root)
    failures = {}
    if raw_root.is_dir():
        for ext_dir in sorted(p for p in raw_root.iterdir() if p.is_dir()):
            for marker in sorted(ext_dir.glob("*" + FAILED_MARKER_SUFFIX)):
                slug = marker.name[:-len(FAILED_MARKER_SUFFIX)]
                if (ext_dir / (slug + ".csv")).exists():
                    continue
                failures.setdefault(ext_dir.name, {})[slug_to_query(slug)] = \
                    read_failure_reason(marker)
    return failures


def _db_status(manifest_row, has_counts):
    status = (manifest_row or {}).get("status", "") or ""
    if status in ("db_ok", "analyzed", "ok"):
        return "ok"
    if status in ("db_failed", "failed"):
        return "failed"
    if has_counts:
        return "ok"
    return "skipped"


def summarize(counts, summary_csv, totals_csv, manifest_rows=None, queries=None,
              failures=None, path_totals=None):
    """Write ``summary.csv`` and ``query_totals.csv``.

    ``counts``: as returned by ``collect``.
    ``manifest_rows``: rows from ``marketplace.read_manifest`` (used for
    install_count and db status; ``status`` values db_ok/analyzed -> ok,
    db_failed -> failed, anything else -> skipped).
    ``queries``: query relpaths for the column order; defaults to every
    query seen in ``counts``.

    ``failures``: as returned by ``collect_failures``; counted per reason in
    the totals and per extension in ``queries_failed`` / ``timeouts`` / ``skipped``.
    ``path_totals``: ``{query_rel: raw row count}`` for ``total_paths``.

    Per-query cells are the number of distinct results, or empty if the query
    was not run or failed for that extension.  Returns
    ``(summary_rows, totals_rows)``.
    """
    manifest_rows = manifest_rows or []
    failures = failures or {}
    path_totals = path_totals or {}
    if queries is None:
        queries = sorted({q for c in counts.values() for q in c})
    else:
        queries = list(queries)

    by_dir = {}
    order = []
    for m in manifest_rows:
        key = ext_dir_name(m.get("extension_id", ""), m.get("version", ""))
        if key not in by_dir:
            order.append(key)
        by_dir[key] = m
    for key in sorted(counts):
        if key not in by_dir:
            order.append(key)

    summary_rows = []
    totals = {}
    for q in queries:
        totals[q] = dict({"query": q, "extensions_run": 0, "extensions_with_hits": 0,
                          "total_results": 0, "total_paths": path_totals.get(q, 0)},
                         **{col: 0 for col in _REASON_COLUMNS.values()})
    for key in order:
        m = by_dir.get(key)
        ext_counts = counts.get(key, {})
        if m:
            ext_id, version = m.get("extension_id", ""), m.get("version", "")
        else:
            ext_id, version = parse_ext_dir_name(key)
        db_status = _db_status(m, bool(ext_counts))
        row = {"extension_id": ext_id, "version": version,
               "install_count": (m or {}).get("install_count", ""),
               "db_status": db_status}
        total = 0
        ext_failures = failures.get(key, {}) if db_status == "ok" else {}
        for q in queries:
            reason = ext_failures.get(q)
            if reason in _REASON_COLUMNS:
                totals[q][_REASON_COLUMNS[reason]] += 1
            n = ext_counts.get(q)
            if n is None or db_status != "ok":
                row[q] = ""
                continue
            row[q] = n
            total += n
            totals[q]["extensions_run"] += 1
            totals[q]["total_results"] += n
            if n > 0:
                totals[q]["extensions_with_hits"] += 1
        row["total_results"] = total if db_status == "ok" else ""
        failed_here = [q for q in queries if q in ext_failures]
        row["queries_failed"] = len(failed_here) if db_status == "ok" else ""
        row["timeouts"] = (sum(1 for q in failed_here if ext_failures[q] == FAIL_TIMEOUT)
                           if db_status == "ok" else "")
        row["skipped"] = (sum(1 for q in failed_here if ext_failures[q] == FAIL_SKIPPED)
                          if db_status == "ok" else "")
        summary_rows.append(row)

    columns = (["extension_id", "version", "install_count", "db_status"]
               + queries + ["total_results", "queries_failed", "timeouts",
                            "skipped"])
    _write_csv(summary_csv, columns, summary_rows)
    totals_rows = [totals[q] for q in queries]
    _write_csv(totals_csv, TOTALS_COLUMNS, totals_rows)
    return summary_rows, totals_rows


# --------------------------------------------------------------------------
# spreadsheet-friendly reports: hits.csv and overview.csv
# --------------------------------------------------------------------------

def severity_of(query_rel):
    """``high``, ``medium`` or ``low`` for a query relpath."""
    for tier in ("high", "medium"):
        if any(fnmatch.fnmatch(query_rel, p) for p in TIER_PATTERNS[tier]):
            return tier
    return "low"


def short_query(query_rel):
    """``dataflow/config-to-shell.ql`` -> ``config-to-shell``."""
    return query_rel.rsplit("/", 1)[-1][:-3] if query_rel.endswith(".ql") \
        else query_rel.rsplit("/", 1)[-1]


def split_location(location, ext_dir=None):
    """``(file, line, col)`` of ``/path/f.js:L:C:L2:C2``.  ``file`` is made
    relative to the extension's folder when it lives under ``<ext_dir>/``."""
    m = re.match(r"^(.*?):(\d+)(?::(\d+))?(?::\d+:\d+)?$", location or "")
    if not m:
        return location or "", "", ""
    path, line, col = m.group(1), m.group(2), m.group(3) or ""
    if ext_dir:
        marker = "/" + ext_dir + "/"
        i = path.rfind(marker)
        if i >= 0:
            path = path[i + len(marker):]
            if path.startswith("extension/"):
                path = path[len("extension/"):]
    return path, line, col


_DETAIL_KEY_RE = re.compile(r"(?:^|; )([A-Za-z_][A-Za-z0-9_]*)=")


def parse_details(details):
    """``"a=1; b=x; y"`` -> ``{"a": "1", "b": "x; y"}``.  Values may contain
    ``"; "``, so only text before a ``key=`` marks the end of a value."""
    keys = list(_DETAIL_KEY_RE.finditer(details or ""))
    out = {}
    for i, k in enumerate(keys):
        end = keys[i + 1].start() if i + 1 < len(keys) else len(details)
        out.setdefault(k.group(1), details[k.end():end])
    return out


def hit_rows(rows):
    """Readable version of ``collect``'s rows, most severe first."""
    out = []
    for r in rows:
        ext_dir = ext_dir_name(r["extension_id"], r["version"])
        f, line, col = split_location(r["location"], ext_dir)
        d = parse_details(r["details"])
        sf, sl, _ = split_location(d.get("source__location", ""), ext_dir)
        out.append({
            "severity": severity_of(r["query"]),
            "extension_id": r["extension_id"], "version": r["version"],
            "query": short_query(r["query"]), "message": r["message"],
            "file": f, "line": line, "col": col,
            "source": d.get("source", ""), "source_file": sf, "source_line": sl,
            "path_count": r["path_count"], "abs_path": r["location"],
        })
    out.sort(key=lambda h: (SEVERITIES.index(h["severity"]), h["extension_id"],
                            h["query"], h["file"], int(h["line"] or 0)))
    return out


def overview_rows(rows, summary_rows):
    """One row per extension: hits per tier, the top hits, and whether the
    row is incomplete.  Most severe extensions first."""
    per_ext = {}
    for r in rows:
        key = (r["extension_id"], r["version"])
        q = per_ext.setdefault(key, {})
        q[r["query"]] = q.get(r["query"], 0) + 1
    out = []
    for s in summary_rows:
        queries = per_ext.get((s["extension_id"], s["version"]), {})
        tiers = {t: 0 for t in SEVERITIES}
        for q, n in queries.items():
            tiers[severity_of(q)] += n
        ranked = sorted(queries.items(), key=lambda kv: (
            SEVERITIES.index(severity_of(kv[0])), -kv[1], kv[0]))
        top = "; ".join("%s x%d" % (short_query(q), n) for q, n in ranked[:3])
        incomplete = s["db_status"] == "ok" and bool(
            int(s["timeouts"] or 0) or int(s["skipped"] or 0))
        out.append({"extension_id": s["extension_id"], "version": s["version"],
                    "install_count": s["install_count"],
                    "db_status": s["db_status"], "high": tiers["high"],
                    "medium": tiers["medium"], "low": tiers["low"],
                    "top_hits": top, "incomplete": "yes" if incomplete else ""})
    out.sort(key=lambda o: (-o["high"], -o["medium"], -o["low"], o["extension_id"]))
    return out


def write_readable(rows, summary_rows, hits_csv, overview_csv):
    """Write ``hits.csv`` and ``overview.csv``."""
    _write_csv(hits_csv, HITS_COLUMNS, hit_rows(rows))
    _write_csv(overview_csv, OVERVIEW_COLUMNS, overview_rows(rows, summary_rows))
