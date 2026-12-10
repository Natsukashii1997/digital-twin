"""隔离自测：hermes/scripts/automation_checkup.py（自动化体检推送，#501）。

体检脚本换成临时的假脚本（写一份固定结果、或按要求失败），不碰真实任务、报告目录和 ~/.hermes；netwait 不联网。
"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).parents[1] / "automation_checkup.py"
spec = importlib.util.spec_from_file_location("automation_checkup", SCRIPT)
ac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ac)


def finding(severity, problem, new=False):
    return {"severity": severity, "problem": problem, "advice": f"处理{problem}", "new": new}


def item(name, tier, *findings):
    return {"name": name, "tier": tier, "findings": list(findings)}


MIXED = {"now": "2026-12-14T11:00", "items": [
    item("网关", "注意", finding("注意", "旧的报错")),
    item("周报", "注意", finding("注意", "新的报错", new=True)),
    item("进度卡", "需要处理", finding("需要处理", "连续失败 2 次"), finding("注意", "顺带暂停", new=True)),
    item("日报", "正常"),
]}


class Message(unittest.TestCase):
    def test_lists_act_items_and_new_warnings_only(self):
        out = ac.to_message(MIXED, "/r.md")
        self.assertIn("自动化体检（2026-12-14）", out)
        self.assertIn("需要处理 1 项，注意 2 项，正常 1 项。", out)
        act, fresh = out.split("**这次新出现、留意一下**")
        self.assertIn("- **进度卡**：连续失败 2 次\n  怎么办：处理连续失败 2 次", act)
        self.assertNotIn("顺带暂停", act)
        self.assertIn("- **周报**：新的报错", fresh)
        self.assertIn("- **进度卡**：顺带暂停", fresh)
        self.assertNotIn("旧的报错", out)
        self.assertTrue(out.endswith(ac.FOOTER))

    def test_act_item_is_listed_even_when_not_new(self):
        out = ac.to_message({"now": "2026-12-14T11:00", "items": [
            item("进度卡", "需要处理", finding("需要处理", "还在失败", new=False))]}, "/r.md")
        self.assertIn("还在失败", out)

    def test_all_clear_still_says_so(self):
        out = ac.to_message({"now": "2026-12-14T11:00", "items": [item("日报", "正常")]}, "/r.md")
        self.assertIn("没有要处理的，也没有新问题。", out)
        self.assertIn("完整报告：/r.md", out)
        self.assertNotIn(ac.FOOTER, out)


class Main(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_main(self, body):
        script = self.root / "checkup.py"
        script.write_text(body, encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with patch.object(ac, "SCRIPT", script), patch.object(ac.netwait, "guard") as guard, \
                redirect_stdout(out), redirect_stderr(err):
            code = ac.main()
        guard.assert_called_once()
        return code, out.getvalue(), err.getvalue()

    def test_reads_json_next_to_the_printed_report(self):
        report = self.root / "自动化体检-20261214-1100.md"
        report.with_suffix(".json").write_text(json.dumps(MIXED, ensure_ascii=False), encoding="utf-8")
        code, out, err = self.run_main(f"print('报告：{report}')\nprint('需要处理 1 项')\n")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("连续失败 2 次", out)
        self.assertIn(f"完整报告：{report}", out)

    def test_failures_exit_1_with_reason_and_no_stdout(self):
        bad = self.root / "bad.md"
        bad.with_suffix(".json").write_text('{"now": "2026-12-14T11:00"}', encoding="utf-8")
        cases = {
            "体检脚本报错": ("import sys\nsys.exit('配置读不了')\n", "配置读不了"),
            "没打印报告路径": ("print('跑完了')\n", "没给路径"),
            "报告旁边没有结果文件": (f"print('报告：{self.root}/none.md')\n", "读不懂结果"),
            "结果缺字段": (f"print('报告：{bad}')\n", "KeyError"),
        }
        for name, (body, why) in cases.items():
            with self.subTest(name):
                code, out, err = self.run_main(body)
                self.assertEqual((code, out), (1, ""))
                self.assertIn(why, err)

    def test_timeout_is_a_failure(self):
        with patch.object(ac, "TIMEOUT", 0.2):
            code, out, err = self.run_main("import time\ntime.sleep(5)\n")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("超时", err)


if __name__ == "__main__":
    unittest.main()
