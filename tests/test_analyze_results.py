import tempfile
import unittest
from pathlib import Path

from tools.analyze_results import (compare_groups, csv_summary, demo,
                                   frame_summary, nearest_rank, one_percent_low_fps,
                                   summarize, validate_record)


class StatisticsTests(unittest.TestCase):
    def test_nearest_rank_p95_rule(self):
        values = [float(i) for i in range(1, 101)]
        self.assertEqual(nearest_rank(values, 0.95), 95.0)
        self.assertEqual(nearest_rank([1, 2, 3], 0.95), 3.0)
        with self.assertRaises(ValueError):
            nearest_rank([], 0.95)
        with self.assertRaises(ValueError):
            nearest_rank([1, 2], 0)
        with self.assertRaises(ValueError):
            nearest_rank([-1, 2], 0.95)

    def test_small_sample_warning_and_maximum(self):
        s = summarize([10, 20, 30], 0.95)
        self.assertEqual((s.n, s.p95, s.max), (3, 30, 30))
        self.assertIn("样本不足 100", s.warning)
        self.assertNotIn("样本不足 100", summarize(list(range(100)), 0.95).warning)

    def test_one_percent_low_fps_convention(self):
        # 100 frames: one 100 ms frame, rest 10 ms -> slowest 1 frame = 100 ms -> 10 FPS
        frames = [10.0] * 99 + [100.0]
        self.assertAlmostEqual(one_percent_low_fps(frames), 10.0)
        self.assertEqual(frame_summary(frames)["slowest_frames_used"], 1)
        with self.assertRaises(ValueError):
            one_percent_low_fps([0.0, 10.0])

    def test_compare_groups_direction(self):
        self.assertTrue(compare_groups(100, 104, 5.0, "increase")["within_threshold"])
        self.assertFalse(compare_groups(100, 105.1, 5.0, "increase")["within_threshold"])
        self.assertTrue(compare_groups(60, 57, 5.0, "decrease")["within_threshold"])
        self.assertFalse(compare_groups(60, 56, 5.0, "decrease")["within_threshold"])
        self.assertIsNone(compare_groups(0, 10)["delta_pct"])

    def test_csv_summary_and_grouping(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "samples.csv"
            path.write_text("group,frame_ms\nA,10\nA,20\nB,30\n", encoding="utf-8")
            result = csv_summary(path, "frame_ms", "group")
            self.assertEqual(result["A"]["n"], 2)
            self.assertEqual(result["A"]["p95"], 20)
            self.assertEqual(result["B"]["p95"], 30)
            frames = csv_summary(path, "frame_ms", "group", frame_times=True)
            self.assertIn("one_percent_low_fps", frames["A"])
            with self.assertRaises(ValueError):
                csv_summary(path, "missing")

    def test_demo_is_reproducible(self):
        self.assertEqual(demo(), demo())


class RecordValidationTests(unittest.TestCase):
    def test_valid_filled_template(self):
        text = """# 实验记录

## 结论
- E1 实验室通过

## 环境与复现
| 项目 | 记录 |
|---|---|
| 提交 | abc123 |

## 数据

| 指标与单位 | 组别 | n | P50 | P95 | 最差 | 失败/超时 | 备注 |
|---|---|---:|---:|---:|---:|---:|---|
| 停止提交 ms | B | 40 | 90 | 160 | 180 | 0 | 合成事件 |
"""
        result = validate_record(text)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(len(result.warnings), 1)
        self.assertIn("n=40", result.warnings[0])
        self.assertEqual(len(result.rows), 1)

    def test_missing_section_and_bad_quantiles(self):
        text = """## 数据
| 指标与单位 | 组别 | n | P50 | P95 | 最差 | 失败/超时 | 备注 |
|---|---|---:|---:|---:|---:|---:|---|
| 延迟 ms | B | 40 | 200 | 150 | 100 | 0 | |
"""
        result = validate_record(text)
        self.assertFalse(result.ok)
        self.assertTrue(any("章节" in e for e in result.errors))
        self.assertTrue(any("P50 <= P95" in e for e in result.errors))

    def test_privacy_and_small_sample_warnings(self):
        text = """## 结论
- 测试机 IP 192.168.1.10

## 环境与复现
- 无

## 数据
| 指标与单位 | 组别 | n | P50 | P95 | 最差 | 失败/超时 | 备注 |
|---|---|---:|---:|---:|---:|---:|---|
| 延迟 ms | B | 20 | 10 | 30 | 40 | 0 | |
"""
        result = validate_record(text)
        self.assertTrue(result.ok)
        self.assertTrue(any("IPv4" in w for w in result.warnings))
        self.assertTrue(any("n=20" in w for w in result.warnings))


if __name__ == "__main__":
    unittest.main()
