import csv
import tempfile
import unittest
from pathlib import Path

import helpers  # noqa: F401  (sets sys.path)
from untrustide_scan import results as res


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        csv.writer(f).writerows(rows)


def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


class NamingTests(unittest.TestCase):
    def test_ext_dir_round_trip(self):
        name = res.ext_dir_name("pub.my-ext", "1.2.3")
        self.assertEqual(name, "pub.my-ext@1.2.3")
        self.assertEqual(res.parse_ext_dir_name(name), ("pub.my-ext", "1.2.3"))
        self.assertEqual(res.parse_ext_dir_name(res.ext_dir_name("local", "")), ("local", ""))

    def test_unsafe_characters(self):
        self.assertNotIn("/", res.ext_dir_name("../x", "1"))


class InterpretRowTests(unittest.TestCase):
    def test_placeholder_substitution(self):
        header = ["sink", "sink__location", "msg", "source", "source__location", "label"]
        row = ["exec(x)", "/a.js:1:1:1:5", "Flow from $@ to shell", "readFile()",
               "/a.js:9:1:9:9", "a file read"]
        message, location, details = res.interpret_row(header, row)
        self.assertEqual(message, "Flow from a file read to shell")
        self.assertEqual(location, "/a.js:1:1:1:5")
        self.assertIn("source__location=/a.js:9:1:9:9", details)
        self.assertNotIn("sink__location", details)

    def test_fallback_csv_location_regex(self):
        message, location, _ = res.interpret_row(
            ["col0", "col1"], ["file:///x/y.js:4:2:4:8", "found it"])
        self.assertEqual(message, "found it")
        self.assertEqual(location, "/x/y.js:4:2:4:8")


class CollectSummarizeTests(unittest.TestCase):
    QUERIES = ["dataflow/config-to-shell.ql", "terminal-addon/terminal-sendText.ql",
               "envVar-addons/envVar.ql"]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        raw = self.dir / "raw"
        a = raw / "pub.alpha@1.0.0"
        write_csv(a / "dataflow__config-to-shell.csv", [
            ["call", "call__location", "col1"],
            ["exec(cmd)", "/s/a.js:3:5:3:13", "shell"],
            ["spawn(x)", "/s/b.js:7:1:7:9", "shell"],
        ])
        write_csv(a / "terminal-addon__terminal-sendText.csv",
                  [["t", "t__location", "col1"]])  # header only: zero hits
        (a / "envVar-addons__envVar.failed").write_text("boom")
        b = raw / "pub.beta@2.0.0"
        write_csv(b / "terminal-addon__terminal-sendText.csv", [
            ["t", "t__location", "col1"],
            ["sendText(c)", "/s/t.js:1:1:1:9", "terminal"],
        ])
        (b / "empty.csv").write_text("")  # completely empty decode
        self.manifest = [
            {"extension_id": "pub.alpha", "version": "1.0.0", "install_count": 100,
             "status": "db_ok"},
            {"extension_id": "pub.beta", "version": "2.0.0", "install_count": 50,
             "status": "db_ok"},
            {"extension_id": "pub.gamma", "version": "3.0.0", "install_count": 7,
             "status": "db_failed"},
            {"extension_id": "pub.delta", "version": "0.1", "install_count": 1,
             "status": "no_js"},
        ]

    def tearDown(self):
        self.tmp.cleanup()

    def test_collect(self):
        out = self.dir / "results" / "results.csv"
        rows, counts = res.collect(self.dir / "raw", out)
        self.assertEqual(len(rows), 3)
        self.assertEqual(counts["pub.alpha@1.0.0"], {
            "dataflow/config-to-shell.ql": 2,
            "terminal-addon/terminal-sendText.ql": 0,
            "envVar-addons/envVar.ql": None,
        })
        self.assertEqual(counts["pub.beta@2.0.0"]["terminal-addon/terminal-sendText.ql"], 1)
        written = read_csv(out)
        self.assertEqual(list(written[0]), res.RESULTS_COLUMNS)
        first = written[0]
        self.assertEqual(first["extension_id"], "pub.alpha")
        self.assertEqual(first["version"], "1.0.0")
        self.assertEqual(first["query"], "dataflow/config-to-shell.ql")
        self.assertEqual(first["query_category"], "dataflow")
        self.assertEqual(first["message"], "shell")
        self.assertEqual(first["location"], "/s/a.js:3:5:3:13")
        self.assertEqual(first["result_index"], "0")

    def test_collect_missing_dir(self):
        rows, counts = res.collect(self.dir / "nope")
        self.assertEqual((rows, counts), ([], {}))

    def test_summarize(self):
        _, counts = res.collect(self.dir / "raw")
        summary_csv = self.dir / "summary.csv"
        totals_csv = self.dir / "query_totals.csv"
        res.summarize(counts, summary_csv, totals_csv,
                      manifest_rows=self.manifest, queries=self.QUERIES,
                      failures=res.collect_failures(self.dir / "raw"))

        summary = {r["extension_id"]: r for r in read_csv(summary_csv)}
        self.assertEqual(list(read_csv(summary_csv)[0]),
                         ["extension_id", "version", "install_count", "db_status"]
                         + self.QUERIES + ["total_results", "queries_failed", "timeouts",
                                          "skipped"])
        alpha = summary["pub.alpha"]
        self.assertEqual(alpha["db_status"], "ok")
        self.assertEqual(alpha["install_count"], "100")
        self.assertEqual(alpha["dataflow/config-to-shell.ql"], "2")
        self.assertEqual(alpha["terminal-addon/terminal-sendText.ql"], "0")
        self.assertEqual(alpha["envVar-addons/envVar.ql"], "")  # failed -> blank
        self.assertEqual(alpha["total_results"], "2")
        self.assertEqual(summary["pub.beta"]["total_results"], "1")
        self.assertEqual(summary["pub.gamma"]["db_status"], "failed")
        self.assertEqual(summary["pub.gamma"]["total_results"], "")
        self.assertEqual(summary["pub.delta"]["db_status"], "skipped")

        totals = {r["query"]: r for r in read_csv(totals_csv)}
        self.assertEqual(totals["dataflow/config-to-shell.ql"],
                         {"query": "dataflow/config-to-shell.ql", "extensions_run": "1",
                          "extensions_with_hits": "1", "total_results": "2",
                          "total_paths": "0", "timeouts": "0", "oom": "0",
                          "compile_errors": "0", "errors": "0", "skipped": "0"})
        self.assertEqual(totals["envVar-addons/envVar.ql"]["errors"], "1")
        self.assertEqual(alpha["queries_failed"], "1")
        self.assertEqual(alpha["timeouts"], "0")
        self.assertEqual(totals["terminal-addon/terminal-sendText.ql"]["extensions_run"], "2")
        self.assertEqual(totals["terminal-addon/terminal-sendText.ql"]["extensions_with_hits"], "1")
        self.assertEqual(totals["envVar-addons/envVar.ql"]["extensions_run"], "0")

    def test_collect_merges_duplicate_paths(self):
        write_csv(self.dir / "raw" / "pub.alpha@1.0.0" / "dataflow__config-to-shell.csv", [
            ["call", "call__location", "col1"],
            ["exec(cmd)", "/s/a.js:3:5:3:13", "shell"],
            ["exec(cmd)", "/s/a.js:3:5:3:13", "shell"],
            ["exec(cmd)", "/s/a.js:3:5:3:13", "shell"],
            ["spawn(x)", "/s/b.js:7:1:7:9", "shell"],
        ])
        rows, counts = res.collect(self.dir / "raw")
        self.assertEqual(counts["pub.alpha@1.0.0"]["dataflow/config-to-shell.ql"], 2)
        shell = [r for r in rows if r["query"] == "dataflow/config-to-shell.ql"]
        self.assertEqual([(r["location"], r["path_count"]) for r in shell],
                         [("/s/a.js:3:5:3:13", 3), ("/s/b.js:7:1:7:9", 1)])

    def test_failure_reasons(self):
        b = self.dir / "raw" / "pub.beta@2.0.0"
        res.write_failure_marker(b / "dataflow__config-to-shell.failed", "timeout", "log")
        (b / "envVar-addons__envVar.failed").write_text(
            "$ codeql query run\n[untrustide-scan] TIMED OUT after 1801s\n")
        res.write_failure_marker(b / "dataflow__x.failed", "compile_error")
        failures = res.collect_failures(self.dir / "raw")
        self.assertEqual(failures["pub.alpha@1.0.0"], {"envVar-addons/envVar.ql": "error"})
        self.assertEqual(failures["pub.beta@2.0.0"], {
            "dataflow/config-to-shell.ql": "timeout",
            "envVar-addons/envVar.ql": "timeout",  # legacy marker, from its text
            "dataflow/x.ql": "compile_error",
        })
        _, counts = res.collect(self.dir / "raw")
        summary, totals = res.summarize(counts, self.dir / "s.csv", self.dir / "t.csv",
                                        manifest_rows=self.manifest, queries=self.QUERIES,
                                        failures=failures)
        beta = next(r for r in summary if r["extension_id"] == "pub.beta")
        self.assertEqual((beta["queries_failed"], beta["timeouts"]), (2, 2))
        by_q = {t["query"]: t for t in totals}
        self.assertEqual(by_q["envVar-addons/envVar.ql"]["timeouts"], 1)
        self.assertEqual(by_q["envVar-addons/envVar.ql"]["errors"], 1)

    def test_summarize_without_manifest(self):
        _, counts = res.collect(self.dir / "raw")
        summary_rows, _ = res.summarize(counts, self.dir / "s.csv", self.dir / "t.csv")
        self.assertEqual({r["extension_id"] for r in summary_rows}, {"pub.alpha", "pub.beta"})


if __name__ == "__main__":
    unittest.main()


class ReadableReportTests(unittest.TestCase):
    def test_split_location_relative(self):
        loc = "/w/src/pub.a@1.0/extension/out/x.js:12:3:12:9"
        self.assertEqual(res.split_location(loc, "pub.a@1.0"), ("out/x.js", "12", "3"))
        self.assertEqual(res.split_location("/o/y.js:5", "pub.a@1.0"), ("/o/y.js", "5", ""))
        self.assertEqual(res.split_location("", None), ("", "", ""))

    def test_parse_details_keeps_semicolons_in_values(self):
        d = res.parse_details("source=a; b; source__location=/x.js:1:1:1:2; kind=k")
        self.assertEqual(d["source"], "a; b")
        self.assertEqual(d["source__location"], "/x.js:1:1:1:2")
        self.assertEqual(d["kind"], "k")

    def test_severity(self):
        self.assertEqual(res.severity_of("dataflow/config-to-shell.ql"), "high")
        self.assertEqual(res.severity_of("terminal-addon/terminal-sendText.ql"), "medium")
        self.assertEqual(res.severity_of("source-and-sink/file-read.ql"), "low")
        self.assertEqual(res.severity_of("child-process-addon/untrusted-to-child-process.ql"), "high")
        self.assertEqual(res.severity_of("cmdExec-addon/untrusted-to-execute-command.ql"), "high")
        self.assertEqual(res.severity_of("child-process-addon/child-process-sinks.ql"), "medium")

    def test_hits_and_overview(self):
        def row(ext, q, line):
            return {"extension_id": ext, "version": "1", "query": q,
                    "query_category": "", "result_index": 0, "message": "m",
                    "location": "/w/src/%s@1/extension/a.js:%d:1:%d:2" % (ext, line, line),
                    "details": "source=s; source__location=/w/src/%s@1/extension/b.js:3:1:3:2" % ext,
                    "path_count": 1}
        rows = [row("p.low", "source-and-sink/file-read.ql", 1),
                row("p.hi", "dataflow/config-to-shell.ql", 7),
                row("p.hi", "source-and-sink/file-read.ql", 2)]
        hits = res.hit_rows(rows)
        self.assertEqual([h["severity"] for h in hits], ["high", "low", "low"])
        self.assertEqual((hits[0]["file"], hits[0]["line"], hits[0]["source_file"],
                          hits[0]["source_line"]), ("a.js", "7", "b.js", "3"))
        summary = [{"extension_id": e, "version": "1", "install_count": 5,
                    "db_status": "ok", "timeouts": 1 if e == "p.low" else 0,
                    "skipped": 0} for e in ("p.low", "p.hi")]
        ov = res.overview_rows(rows, summary)
        self.assertEqual([o["extension_id"] for o in ov], ["p.hi", "p.low"])
        self.assertEqual((ov[0]["high"], ov[0]["low"]), (1, 1))
        self.assertEqual(ov[0]["top_hits"], "config-to-shell x1; file-read x1")
        self.assertEqual((ov[0]["incomplete"], ov[1]["incomplete"]), ("", "yes"))


if __name__ == "__main__":
    unittest.main()
