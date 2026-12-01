# -*- coding: utf-8 -*-
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import datetime as dt
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import failure_triage as ft  # noqa: E402

AT = "2026-12-01T10:00:00+08:00"
NOW = dt.datetime.fromisoformat("2026-12-01T12:00:00+08:00")


def row(id_, state="卡住", evidence="", blocked="", stalled=False, source="dispatch"):
    return {"id": id_, "what": "样本", "state": state, "owner": "未知", "evidence": f"12-01 10:00 {evidence}",
            "evidence_at": AT, "next": "", "check_at": AT, "blocked": blocked, "stalled": stalled, "source": source,
            "project": "dt-sandbox", "links": []}


class Classify(unittest.TestCase):
    """规格第 9 节 5b-6 的八类，各一个样本；外加不算故障的。"""

    def kind(self, r, **kw):
        return ft.classify(r, AT, **kw)["kind"]

    def test_eight_kinds(self):
        cases = {
            "mismatch": ({"id": "mismatch:dt/CURRENT:#1@节标题", "project": "dt", "where": "CURRENT.md 第 3 行（节标题）",
                          "text": "PR #1 待合并", "fact": "PR #1 已合并（11-20 06:33）", "since": AT}, {"mismatch": True}),
            "unknown_result": (row("dispatch:t-1", evidence="中台轮次 r1：接单程序 5 分钟没报，不确定还在不在跑",
                                   blocked="接单程序没消息"), {}),
            "auth": (row("dispatch:t-2", evidence="中台轮次 r2：停下了：凭证已过期", blocked="停下了：凭证已过期"), {}),
            "env": (row("dispatch:t-3", evidence="中台轮次 r3：停下了：门卫规则不在生效，工人不开工",
                        blocked="停下了：门卫规则不在生效，工人不开工"), {}),
            "timeout": (row("dispatch:t-4", evidence="中台轮次 r4：停下了", blocked="停下了：这张单累计已跑 120 分钟，到了 120 分钟上限"), {}),
            "test_fail": (row("pr:dt-sandbox#5", evidence="检查失败：test", source="pr"), {}),
            "worker_exit": (row("dispatch:t-6", evidence="中台轮次 r6：被取消", blocked="停下了：进程没清干净"), {}),
            "external": (row("relay:x", state="等外部", evidence="已送 ChatGPT 审查，对方在看", source="relay"), {}),
        }
        for want, (r, kw) in cases.items():
            with self.subTest(want=want):
                got = ft.classify(r, AT, **kw)
                self.assertEqual(got["kind"], want)
                self.assertFalse(got["redo"])                          # 诊断从不放行重试
                self.assertTrue(got["evidence"] and all(e["text"] for e in got["evidence"]))
                self.assertEqual(got["how"].split("（")[0], ft.HOW[want].split("（")[0])

    def test_mismatch_evidence_says_record_and_fact(self):
        got = ft.classify({"id": "mismatch:a/CURRENT:#2@节标题", "project": "a", "where": "CURRENT.md 第 9 行（节标题）",
                           "text": "PR #2 待合并", "fact": "PR #2 已合并", "since": AT}, AT, mismatch=True)
        self.assertEqual([e["text"] for e in got["evidence"]], ["记录写着：PR #2 待合并", "事实：PR #2 已合并"])
        self.assertIn("CURRENT.md 第 9 行", got["evidence"][0]["source"])

    def test_unsettled_merge_is_unknown_result(self):
        m = {"id": "m-1", "at": AT, "head": "abcdef123", "repo": "digital-twin", "pr": 7, "status": "unsure"}
        got = ft.classify(row("pr:digital-twin#7", state="等你", source="pr"), AT, unsettled=[m])
        self.assertEqual(got["kind"], "unknown_result")
        self.assertIn("m-1", got["evidence"][-1]["text"])

    def test_paused_channel_is_auth_and_unsent_is_env(self):
        self.assertEqual(self.kind(row("dispatch:t-7", blocked="中台没有接这张单")), "auth")
        self.assertEqual(self.kind(row("dispatch:t-8", blocked="派单事件没送到中台")), "env")
        self.assertEqual(self.kind(row("relay:y", evidence="送审没送成", source="relay")), "env")

    def test_env_problems_attached_only_to_dispatch_faults(self):
        env = {"problems": [{"source": "门卫状态文件", "at": None, "text": "state=failed"}]}
        got = ft.classify(row("dispatch:t-3", blocked="停下了：读不到任务单"), AT, env=env)
        self.assertEqual(got["kind"], "env")
        self.assertIn("state=failed", got["evidence"][-1]["text"])
        self.assertNotIn("state=failed", json.dumps(ft.classify(row("pr:a#1", evidence="检查失败：x"), AT, env=env), ensure_ascii=False))

    def test_stalled_and_vague(self):
        self.assertEqual(self.kind(row("pr:a#2", state="在做", stalled=True, source="pr")), "timeout")
        self.assertEqual(self.kind(row("session:x", state="卡住", source="session")), "timeout")
        self.assertEqual(self.kind(row("pr:a#3", state="等外部", stalled=True)), "external")

    def test_not_faults(self):
        self.assertEqual(self.kind(row("pr:a#4", state="在做")), "none")
        self.assertEqual(self.kind(row("pr:a#5", state="等你", stalled=True)), "none")   # 等常浩：归处置和日报


class Diagnose(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        ledger = {"generated_at": AT, "rows": [
            row("pr:a#1", evidence="检查失败：test", source="pr"),
            row("pr:a#2", state="在做"),
            row("pr:digital-twin#7", state="等你", source="pr"),
        ], "mismatches": [row("mismatch:a/CURRENT:#9@待合并", state="等你")]}
        (self.dir / "openloop").mkdir()
        (self.dir / "openloop/ledger.json").write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
        (self.dir / "merge").mkdir()
        (self.dir / "merge/auto-merges.jsonl").write_text(json.dumps(
            {"schema": "dt-merge-auto/1", "at": AT, "event": "intent", "id": "m-7", "repo": "digital-twin", "pr": 7,
             "head": "abc"}) + "\n", encoding="utf-8")
        (self.dir / "pf.status").write_text("state=ok boot=1\n", encoding="utf-8")
        self.env = mock.patch.dict(os.environ, {"DT_OPENLOOP_DIR": str(self.dir / "openloop"), "DT_MERGE_DIR": str(self.dir / "merge"),
                                                "DT_PF_STATUS": str(self.dir / "pf.status"),
                                                "DT_NETWAIT_LOG": str(self.dir / "netwait.jsonl")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_default_picks_faults_only(self):
        r = ft.diagnose(now=NOW)
        self.assertTrue(r["ok"])
        self.assertEqual({x["id"]: x["kind"] for x in r["items"]},
                         {"pr:a#1": "test_fail", "mismatch:a/CURRENT:#9@待合并": "mismatch"})

    def test_ids_and_missing(self):
        r = ft.diagnose(["pr:digital-twin#7", "pr:nope#1"], now=NOW)
        self.assertEqual([x["kind"] for x in r["items"]], ["unknown_result"])   # 合并账本里只有 intent：结果不明
        self.assertEqual(r["missing"], ["pr:nope#1"])

    def test_environment_problems(self):
        (self.dir / "pf.status").write_text("state=failed reason=x\n", encoding="utf-8")
        (self.dir / "netwait.jsonl").write_text(
            json.dumps({"at": "2026-12-01T11:00:00+08:00", "kind": "openloop", "ok": False, "error": "github：超时"}) + "\n"
            + json.dumps({"at": "2026-11-30T01:00:00+08:00", "kind": "old", "ok": False, "error": "旧的"}) + "\n", encoding="utf-8")
        texts = [p["text"] for p in ft.environment(NOW)["problems"]]
        self.assertEqual(len(texts), 2)
        self.assertIn("state=failed", texts[0])
        self.assertIn("github：超时", texts[1])
        os.remove(self.dir / "pf.status")
        self.assertIn("读不了", ft.environment(NOW)["problems"][0]["text"])   # 读不了也算一条，不当成没问题

    def test_no_ledger(self):
        os.remove(self.dir / "openloop/ledger.json")
        r = ft.diagnose(now=NOW)
        self.assertFalse(r["ok"])
        self.assertIn("读不了账本", r["why"])

    def test_cli(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = ft.main(["diagnose"])
        self.assertEqual(code, 0)
        self.assertIn("[测试失败] pr:a#1", out.getvalue())
        self.assertIn("怎么办：", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            ft.main(["diagnose", "--json", "--id", "pr:a#2"])
        self.assertEqual(json.loads(out.getvalue())["items"][0]["kind"], "none")


class Skill(unittest.TestCase):
    """技能里点名的分类、脚本子命令都真的有（规格第 9 节：技能只能用现成的确定性入口）。"""
    TEXT = (SCRIPTS.parent / "skills/failure-triage/SKILL.md").read_text(encoding="utf-8")

    def test_every_kind_has_a_row(self):
        for kind in ft.KINDS:
            self.assertIn(f"| `{kind}` |", self.TEXT)

    def test_named_commands_exist(self):
        for script, sub in (("failure_triage.py", "diagnose"), ("openloop_ask.py", "find"), ("autoloop_readonly.py", "fetch"),
                            ("autoloop_readonly.py", "grant"), ("merge_policy.py", "status")):
            with self.subTest(script=script, sub=sub):
                self.assertIn(f"{script} {sub}", self.TEXT.replace("`T diagnose", "`failure_triage.py diagnose"))
                self.assertRegex((SCRIPTS / script).read_text(encoding="utf-8"), rf"""(add_parser\(|choices=.*|== )["']{sub}["']""")

    def test_reads_decision_request_module(self):
        self.assertIn('file_path="references/decision-request.md"', self.TEXT)
        self.assertTrue((SCRIPTS.parent / "skills/dt-shared-reference/references/decision-request.md").exists())
        self.assertIn("autoloop` 技能第 6 节", self.TEXT)
        self.assertIn("## 6. 「t-… 再跑一次」（续接）", (SCRIPTS.parent / "skills/autoloop/SKILL.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
