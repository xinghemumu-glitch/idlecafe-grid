import subprocess
import sys
import unittest
from pathlib import Path

from tools.check_docs import anchors_for, slugify

ROOT = Path(__file__).resolve().parents[1]


class CheckDocsTests(unittest.TestCase):
    def test_slugify_matches_github_style_for_chinese_and_punctuation(self):
        self.assertEqual(slugify("1. 谁能决定一台电脑是否计算"), "1-谁能决定一台电脑是否计算")
        self.assertEqual(slugify("E0 · 设备、存储与网络基线 / M0"), "e0--设备存储与网络基线--m0")
        self.assertEqual(slugify("使用 `code` 与 Under_score"), "使用-code-与-under_score")

    def test_anchors_ignore_code_fences_and_deduplicate(self):
        content = "# Title\n\n```markdown\n## Not A Heading\n```\n\n## Same\n## Same\n### Same\n"
        anchors = anchors_for(content)
        self.assertEqual(anchors, {"title", "same", "same-1", "same-2"})

    def test_repository_docs_pass(self):
        proc = subprocess.run([sys.executable, str(ROOT / "tools" / "check_docs.py")], cwd=ROOT,
                              capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("Checked", proc.stdout)


if __name__ == "__main__":
    unittest.main()
