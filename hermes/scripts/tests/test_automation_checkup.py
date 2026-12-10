"""隔离自测：hermes/scripts/automation_checkup.py（自动化体检推送，#501）。

体检脚本换成临时的假脚本（写一份固定结果、或按要求失败），不碰真实任务、报告目录和 ~/.hermes；netwait 不联网。
"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import importlib.util
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).parents[1] / "automation_checkup.py"
spec = importlib.util.spec_from_file_location("automation_checkup", SCRIPT)
ac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ac)


COUNTS = "需要处理 1 项，注意 2 项，正常 1 项。"


def finding(severity, problem, new=False):
    return {"severity": severity, "problem": problem, "advice": f"处理{problem}", "new": new}


def item(name, *findings):
    return {"name": name, "findings": list(findings)}


def report(*items, **over):
    return {"now": "2026-12-14T11:00", "items": list(items), "notes": [], "previous": "2026-12-07T11:00",
            "checked": ["launchagents", "hermes", "crontab"], "hermes_status": "读了 2 份任务文件",
            "crontab_status": "没有 crontab 定时任务。", **over}


MIXED = report(
    item("网关", finding("注意", "旧的报错")),
    item("周报", finding("注意", "新的报错", new=True)),
    item("进度卡", finding("需要处理", "连续失败 2 次"), finding("注意", "顺带暂停", new=True)),
    item("日报"))


class Message(unittest.TestCase):
    def test_lists_act_items_and_new_warnings_only(self):
        out = ac.to_message(MIXED, "/r.md", COUNTS)
        self.assertIn("自动化体检（2026-12-14）", out)
        self.assertIn(COUNTS, out)
        act, fresh = out.split("**这次新出现、留意一下**")
        self.assertIn("- **进度卡**：连续失败 2 次\n  怎么办：处理连续失败 2 次", act)
        self.assertNotIn("顺带暂停", act)
        self.assertIn("- **周报**：新的报错", fresh)
        self.assertIn("- **进度卡**：顺带暂停", fresh)
        self.assertNotIn("旧的报错", out)
        self.assertNotIn("没查到", out)
        self.assertTrue(out.endswith(ac.FOOTER))

    def test_all_clear_only_when_everything_was_checked(self):
        out = ac.to_message(report(item("日报")), "/r.md", COUNTS)
        self.assertIn("\n没有要处理的，也没有新问题。", out)
        self.assertNotIn("没查到", out)
        self.assertNotIn(ac.FOOTER, out)

    def test_blind_spots_are_reported_and_never_read_as_all_clear(self):
        cases = {
            "launchd 状态没读到": ({"notes": ["有 3 个任务没读到 launchd 状态"]}, "- 有 3 个任务没读到 launchd 状态"),
            "Hermes 没查": ({"checked": ["launchagents", "crontab"], "hermes_status": "没找到 hermes 的数据目录，跳过。"},
                          "- Hermes 定时任务没查：没找到 hermes 的数据目录，跳过。"),
            "crontab 没查": ({"checked": ["launchagents", "hermes"], "crontab_status": "没有 crontab 命令，跳过。"},
                           "- crontab没查：没有 crontab 命令，跳过。"),
        }
        for name, (over, line) in cases.items():
            with self.subTest(name):
                out = ac.to_message(report(item("日报"), **over), "/r.md", COUNTS)
                self.assertIn("**这次没查到，不代表正常**\n" + line, out)
                self.assertNotIn("\n没有要处理的", out)
                self.assertIn("查到的部分没有要处理的", out)

    def test_blind_spots_are_reported_next_to_findings_too(self):
        out = ac.to_message({**MIXED, "notes": ["有 1 个路径没有权限读"]}, "/r.md", COUNTS)
        self.assertIn("连续失败 2 次", out)
        self.assertIn("- 有 1 个路径没有权限读", out)

    def test_without_a_previous_report_all_warnings_are_listed(self):
        out = ac.to_message(report(item("网关", finding("注意", "第一次见", new=None)), previous=None), "/r.md", COUNTS)
        self.assertIn("没有上次报告可比", out)
        self.assertIn("- **网关**：第一次见", out)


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
        path = self.root / "自动化体检-20261214-1100.md"
        path.with_suffix(".json").write_text(json.dumps(MIXED, ensure_ascii=False), encoding="utf-8")
        code, out, err = self.run_main(f"print('报告：{path}')\nprint('{COUNTS}')\n")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("连续失败 2 次", out)
        self.assertIn(COUNTS, out)
        self.assertIn(f"完整报告：{path}", out)

    def test_failures_exit_1_with_reason_and_no_stdout(self):
        bad = self.root / "bad.md"
        bad.with_suffix(".json").write_text('{"now": "2026-12-14T11:00"}', encoding="utf-8")
        cases = {
            "体检脚本报错": ("import sys\nsys.exit('配置读不了')\n", "配置读不了"),
            "没打印报告路径": ("print('跑完了')\n", "没给报告路径或计数"),
            "报告旁边没有结果文件": (f"print('报告：{self.root}/none.md')\nprint('{COUNTS}')\n", "FileNotFoundError"),
            "结果缺字段": (f"print('报告：{bad}')\nprint('{COUNTS}')\n", "KeyError"),
            "没打印计数": (f"print('报告：{bad}')\n", "没给报告路径或计数"),
        }
        for name, (body, why) in cases.items():
            with self.subTest(name):
                code, out, err = self.run_main(body)
                self.assertEqual((code, out), (1, ""))
                self.assertIn(why, err)

    def test_timeout_is_a_failure_and_leaves_no_child_behind(self):
        pid_file = self.root / "pid"
        body = ("import subprocess, time\n"
                f"p = subprocess.Popen(['/bin/sleep', '60'])\nopen({str(pid_file)!r}, 'w').write(str(p.pid))\ntime.sleep(60)\n")
        with patch.object(ac, "TIMEOUT", 3):
            code, out, err = self.run_main(body)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("超时", err)
        pid = int(pid_file.read_text())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        os.kill(pid, 9)
        self.fail("体检起的子进程还在跑")


if __name__ == "__main__":
    unittest.main()
