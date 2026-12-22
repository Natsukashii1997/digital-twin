"""双端功能全景卡（亚古兽）取数：fullview_cards.fetch_base_records。用假的 lark-cli，不联网。"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fullview_cards as fc  # noqa: E402


class Done:
    returncode, stderr = 0, ""

    def __init__(self, stdout):
        self.stdout = stdout


class FakeLark:
    """照 lark-cli 的规矩：--output 必须是当前目录下的相对路径，否则拒绝。"""
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def __call__(self, args, cwd=None, **kw):
        out = args[args.index("--output") + 1]
        offset = int(args[args.index("--offset") + 1]) if "--offset" in args else 0
        self.calls.append((out, cwd, offset))
        if cwd is None or Path(out).is_absolute() or ".." in Path(out).parts:
            return Done(json.dumps({"ok": False, "error": {"message": f"unsafe output path: {out}"}}))
        rows = self.pages[len(self.calls) - 1]
        Path(cwd, out).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return Done(json.dumps({"ok": True, "has_more": len(self.calls) < len(self.pages)}))


class FetchTest(unittest.TestCase):
    def test_output_stays_in_cwd_and_pages_are_joined(self):
        fake = FakeLark([[{"功能点": "甲"}, {"功能点": "乙"}], [{"功能点": "丙"}]])
        with mock.patch.object(fc.subprocess, "run", fake):
            rows = fc.fetch_base_records()
        self.assertEqual([r["功能点"] for r in rows], ["甲", "乙", "丙"])
        self.assertEqual([c[2] for c in fake.calls], [0, 2])
        self.assertFalse(any(Path(c[1]).exists() for c in fake.calls), "临时目录用完要删掉")

    def test_refusal_is_reported(self):
        refused = Done(json.dumps({"ok": False, "error": {"message": "unsafe output path"}}))
        with mock.patch.object(fc.subprocess, "run", lambda *a, **k: refused):
            with self.assertRaisesRegex(fc.md.Fail, "unsafe output path"):
                fc.fetch_base_records()


if __name__ == "__main__":
    unittest.main()
