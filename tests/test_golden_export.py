"""导出不变的回归测试：tests/golden/ 是重构前（v0.1 的 sync/ai_sync.py）对同一批假记录导出的 Markdown，
现在的导出必须一个字节都不差。

    python3 -m unittest discover -s tests -v
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sync_fixtures as fx  # noqa: E402


class GoldenExportTest(unittest.TestCase):
    def check(self, scenario):
        golden = fx.GOLDEN / scenario
        want = {str(p.relative_to(golden)): p.read_bytes() for p in sorted(golden.rglob("*.md"))}
        self.assertTrue(want, f"golden/{scenario} 是空的")
        with tempfile.TemporaryDirectory() as td:
            h = Path(td)
            fx.build(h, scenario)
            fx.run_once(h)
            got = fx.snapshot(h / ".cross-ai" / "chats")
            self.assertEqual(sorted(got), sorted(want))
            for rel in want:
                self.assertEqual(got[rel].decode("utf-8"), want[rel].decode("utf-8"), rel)
            # 再同步一次（增量、没变化）也不能改动任何文件
            fx.run_once(h)
            self.assertEqual(fx.snapshot(h / ".cross-ai" / "chats"), got)

    def test_basic_fixtures_export_unchanged(self):
        self.check("basic")

    def test_rich_fixtures_export_unchanged(self):
        self.check("rich")


if __name__ == "__main__":
    unittest.main()
