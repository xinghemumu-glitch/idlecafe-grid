import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.e3_report import build_report as build_e3
from tools.e4_report import build_report as build_e4
from tools.make_tasks import CATEGORIES, generate, verify
from tools.stats import nearest_rank, summarize

ROOT = Path(__file__).resolve().parents[1]


class StatsTests(unittest.TestCase):
    def test_nearest_rank(self):
        self.assertEqual(nearest_rank(range(1, 11), 50), 5)
        self.assertEqual(nearest_rank(range(1, 11), 95), 10)
        self.assertEqual(nearest_rank(range(1, 101), 95), 95)
        self.assertEqual(nearest_rank([7.0], 95), 7.0)
        with self.assertRaises(ValueError):
            nearest_rank([], 95)
        with self.assertRaises(ValueError):
            nearest_rank([1.0], 0)

    def test_summarize(self):
        s = summarize([3, 1, 2, 4, 5, 6, 7, 8, 9, 10])
        self.assertEqual((s["n"], s["min"], s["p50"], s["p95"], s["max"]), (10, 1.0, 5.0, 10.0, 10.0))
        self.assertIsNone(summarize([])["p95"])


class TaskTests(unittest.TestCase):
    def test_generate_is_deterministic_and_balanced(self):
        first = generate(100, 20261228)
        second = generate(100, 20261228)
        self.assertEqual(first, second)
        self.assertEqual(len(first), 100)
        self.assertEqual(sorted({t["id"] for t in first}), sorted(t["id"] for t in first))
        self.assertEqual(len({t["id"] for t in first}), 100)
        for category in CATEGORIES:
            self.assertEqual(sum(1 for t in first if t["category"] == category), 25)
        self.assertNotEqual(first, generate(100, 7))

    def test_every_reference_answer_verifies(self):
        tasks = generate(40, 5)
        for task in tasks:
            with self.subTest(task=task["id"], category=task["category"]):
                expected = task["expected"]
                output = json.dumps(expected, ensure_ascii=False) if task["check"]["type"] == "json_fields" else str(expected)
                self.assertTrue(verify(task, output))
                self.assertFalse(verify(task, ""))
                self.assertFalse(verify(task, "definitely wrong"))

    def test_normalization_and_json_extraction(self):
        task = {"id": "x", "category": "short_answer", "prompt": "", "expected": "42",
                "check": {"type": "exact"}}
        self.assertTrue(verify(task, "  42。\n"))
        self.assertTrue(verify(task, "４２"))
        self.assertFalse(verify(task, "43"))
        structured = {"id": "y", "category": "structured", "prompt": "", "expected": {"a": 2, "ok": True, "tag": "x"},
                      "check": {"type": "json_fields", "fields": ["a", "ok", "tag"]}}
        fenced = '答案如下：\n```json\n{"a": 2, "ok": true, "tag": "x", "extra": 1}\n```'
        self.assertTrue(verify(structured, fenced))
        self.assertFalse(verify(structured, '{"a": 2.0, "ok": 1, "tag": "x"}'))
        self.assertFalse(verify(structured, '{"a": 2, "ok": true}'))

    def test_task_cli_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks_path = Path(tmp) / "tasks.jsonl"
            proc = subprocess.run([sys.executable, str(ROOT / "tools" / "make_tasks.py"), "--out", str(tasks_path),
                                   "--count", "12"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            tasks = [json.loads(line) for line in tasks_path.read_text(encoding="utf-8").splitlines()]
            preds = Path(tmp) / "preds.jsonl"
            with preds.open("w", encoding="utf-8") as fh:
                for task in tasks:
                    output = (json.dumps(task["expected"], ensure_ascii=False)
                              if task["check"]["type"] == "json_fields" else str(task["expected"]))
                    fh.write(json.dumps({"id": task["id"], "output": output}, ensure_ascii=False) + "\n")
                fh.write(json.dumps({"id": "unknown", "output": "x"}) + "\n")
            out = Path(tmp) / "summary.json"
            score = subprocess.run([sys.executable, str(ROOT / "tools" / "make_tasks.py"), "--verify", str(preds),
                                    "--tasks", str(tasks_path), "--json-out", str(out)],
                                   cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(score.returncode, 0, score.stderr)
            summary = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual((summary["tasks"], summary["passed"], summary["pass_rate"]), (12, 12, 1.0))
            self.assertEqual(sum(summary["per_category"][c]["total"] for c in summary["per_category"]), 12)


def e4_rows(variant="Q2_K", input_tokens=128, concurrency=1, count=100, ttft=1500.0,
            tokens_out=64, speed_tps=8.0, failures=None):
    rows = []
    for i in range(count):
        generation_ms = max(1.0, (tokens_out - 1) * 1000.0 / speed_tps) if tokens_out >= 2 else 0.0
        start = float(i * 100)
        rows.append({"request_id": f"{variant}-{input_tokens}-{concurrency}-{i}", "variant": variant,
                     "input_tokens": input_tokens, "concurrency": concurrency, "status": "SUCCESS",
                     "ttft_ms": ttft + (i % 10), "tokens_out": tokens_out, "generation_ms": generation_ms,
                     "start_ms": start, "end_ms": start + ttft + generation_ms})
    for j, status in enumerate(failures or []):
        rows.append({"request_id": f"fail-{j}", "variant": variant, "input_tokens": input_tokens,
                     "concurrency": concurrency, "status": status, "start_ms": 0.0, "end_ms": 100.0})
    return rows


class E4ReportTests(unittest.TestCase):
    def test_interactive_tier_pass_with_one_failure(self):
        rows = e4_rows(failures=["TIMEOUT"])
        report = build_e4(rows)
        self.assertEqual(report["records"], 101)
        group = report["groups"][0]
        self.assertEqual((group["total"], group["success"]), (101, 100))
        self.assertAlmostEqual(group["success_rate"], 100 / 101)
        self.assertGreaterEqual(group["gen_speed_tps"]["p50"], 5.0)
        self.assertEqual(group["tier"]["verdict"], "PASS")
        expected_tps = 100 * 64 / ((max(r["end_ms"] for r in rows) - min(r["start_ms"] for r in rows)) / 1000.0)
        self.assertAlmostEqual(group["effective_throughput_tps"], expected_tps)
        self.assertEqual(report["overall"]["status_counts"], {"SUCCESS": 100, "TIMEOUT": 1})

    def test_insufficient_samples(self):
        group = build_e4(e4_rows(count=50))["groups"][0]
        self.assertEqual(group["tier"]["verdict"], "INSUFFICIENT_SAMPLES")
        self.assertTrue(group["insufficient_latency_samples"])

    def test_failed_thresholds(self):
        slow = build_e4(e4_rows(ttft=6000.0))["groups"][0]["tier"]
        self.assertEqual(slow["verdict"], "FAIL")
        self.assertIn("ttft_p95", slow["failed_checks"])
        slow_gen = build_e4(e4_rows(speed_tps=3.0))["groups"][0]["tier"]
        self.assertIn("gen_speed_median", slow_gen["failed_checks"])
        lossy = build_e4(e4_rows(count=100, failures=["FAILED", "FAILED", "TIMEOUT"]))["groups"][0]["tier"]
        self.assertIn("success_rate", lossy["failed_checks"])

    def test_non_interactive_groups_have_no_tier_and_are_grouped(self):
        rows = e4_rows(count=3) + e4_rows(input_tokens=1024, count=2) + e4_rows(concurrency=4, count=2)
        rows[0]["cache"] = "cold"
        groups = build_e4(rows)["groups"]
        self.assertEqual(len(groups), 4)
        self.assertEqual(sum(1 for g in groups if "tier" in g), 2)  # the 128/1 cold and unspecified groups
        self.assertTrue(all("tier" not in g for g in groups if g["input_tokens"] != 128 or g["concurrency"] != 1))

    def test_cli_strict_and_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good.jsonl"
            good.write_text("".join(json.dumps(r) + "\n" for r in e4_rows(count=100)), encoding="utf-8")
            md, js = Path(tmp) / "out.md", Path(tmp) / "out.json"
            proc = subprocess.run([sys.executable, str(ROOT / "tools" / "e4_report.py"), "--input", str(good),
                                   "--md-out", str(md), "--json-out", str(js), "--strict"],
                                  cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("PASS", md.read_text(encoding="utf-8"))
            bad = Path(tmp) / "bad.jsonl"
            bad.write_text("".join(json.dumps(r) + "\n" for r in e4_rows(count=100, ttft=9000.0)), encoding="utf-8")
            strict = subprocess.run([sys.executable, str(ROOT / "tools" / "e4_report.py"), "--input", str(bad), "--strict"],
                                    cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(strict.returncode, 1)
            invalid = Path(tmp) / "invalid.jsonl"
            invalid.write_text('{"request_id": "x"}\n', encoding="utf-8")
            err = subprocess.run([sys.executable, str(ROOT / "tools" / "e4_report.py"), "--input", str(invalid)],
                                 cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(err.returncode, 2)


def e3_rows(layout, scope="microbenchmark", nodes=2, stages=4, compute=100.0, wait=20.0, correct=True):
    rows = []
    for stage in range(stages):
        rows.append({"run_id": "run1", "scope": scope, "layout": layout, "variant": "Q2_K",
                     "precision": "Q2_K", "nodes": nodes, "stage": f"stage_{stage}",
                     "compute_ms": compute, "wait_ms": wait, "transfer_bytes": 2**20,
                     "peak_mem_bytes": 3 * 2**30, "max_abs_error": 0.001, "correct": correct})
    return rows


class E3ReportTests(unittest.TestCase):
    def test_layouts_and_scopes_aggregate_separately(self):
        rows = (e3_rows("contiguous_layers") + e3_rows("remote_experts", wait=50.0)
                + e3_rows("full_contiguous", scope="full_model", stages=10, compute=200.0))
        report = build_e3(rows)
        self.assertEqual(report["records"], 18)
        by_key = {(g["scope"], g["layout"]): g for g in report["groups"]}
        self.assertEqual(len(by_key), 3)
        micro = by_key[("microbenchmark", "contiguous_layers")]
        self.assertEqual((micro["stages"], micro["compute_ms_total"], micro["wait_ms_total"]), (4, 400.0, 80.0))
        self.assertAlmostEqual(micro["wait_share"], 80.0 / 480.0)
        self.assertAlmostEqual(micro["transfer_mib"], 4.0)
        self.assertEqual(micro["peak_mem_gib"], 3.0)
        expert = by_key[("microbenchmark", "remote_experts")]
        self.assertGreater(expert["wait_share"], micro["wait_share"])
        full = by_key[("full_model", "full_contiguous")]
        self.assertEqual(full["stages"], 10)
        self.assertEqual((full["correct"], full["correct_checked"]), (10, 10))

    def test_strict_fails_on_incorrect_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.jsonl"
            path.write_text("".join(json.dumps(r) + "\n" for r in e3_rows("x", correct=False)), encoding="utf-8")
            proc = subprocess.run([sys.executable, str(ROOT / "tools" / "e3_report.py"), "--input", str(path), "--strict"],
                                  cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 1)
            self.assertIn("microbenchmark", proc.stdout)
            self.assertIn("never imply end-to-end", proc.stdout)
            bad = Path(tmp) / "bad.jsonl"
            bad.write_text(json.dumps({**e3_rows("x")[0], "scope": "guess"}) + "\n", encoding="utf-8")
            err = subprocess.run([sys.executable, str(ROOT / "tools" / "e3_report.py"), "--input", str(bad)],
                                 cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(err.returncode, 2)


if __name__ == "__main__":
    unittest.main()
