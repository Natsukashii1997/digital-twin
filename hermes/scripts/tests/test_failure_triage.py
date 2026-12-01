# -*- coding: utf-8 -*-
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import datetime as dt
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))
import failure_triage as ft  # noqa: E402

AT = "2026-12-01T10:00:00+08:00"
SHA = "a" * 40
NOW = dt.datetime.fromisoformat("2026-12-01T12:00:00+08:00")


def row(id_, state="卡住", evidence="", blocked="", stalled=False, source="dispatch", **more):
    return {"id": id_, "what": "样本", "state": state, "owner": "未知", "evidence": f"12-01 10:00 {evidence}",
            "evidence_at": AT, "next": "", "check_at": AT, "blocked": blocked, "stalled": stalled, "source": source,
            "project": "dt-sandbox", "links": [], **more}


def mismatch_row(**more):
    return {"id": "mismatch:dt/CURRENT:#1@节标题", "project": "dt", "where": "CURRENT.md 第 3 行（节标题）",
            "text": "PR #1 待合并", "fact": "PR #1 已合并（11-20 06:33）", "since": "2026-11-21T15:00:00+08:00", **more}


def stopped(reason):
    return row("dispatch:t-x", evidence=f"中台轮次 r：停下了：{reason}", blocked=f"停下了：{reason}")


def load_worktree():
    spec = importlib.util.spec_from_file_location("dt_worktree_for_triage", REPO / "ops/dt_worktree.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Classify(unittest.TestCase):
    """规格第 9 节 5b-6 的八类，各一个样本；外加不算故障的。"""

    def kind(self, r, **kw):
        return ft.classify(r, AT, **kw)["kind"]

    def test_eight_kinds(self):
        cases = {
            "mismatch": (mismatch_row(), {"mismatch": True}),
            "unknown_result": (row("dispatch:t-1", evidence="中台轮次 r1：接单程序 5 分钟没报，不确定还在不在跑",
                                   blocked="接单程序没消息"), {}),
            "auth": (stopped("凭证已过期"), {}),
            "env": (stopped("门卫规则没在生效（failed：x），工人不开工"), {}),
            "timeout": (stopped("这张单累计已跑 120 分钟，到了 120 分钟上限"), {}),
            "test_fail": (row("pr:dt-sandbox#5", evidence="检查失败：test", source="pr"), {}),
            "worker_exit": (stopped("CLI 的进程没清干净，本轮没提交、没交接"), {}),
            "external": (row("relay:x", state="等外部", evidence="已送 ChatGPT 审查，对方在看", source="relay"), {}),
        }
        for want, (r, kw) in cases.items():
            with self.subTest(want=want):
                got = ft.classify(r, AT, **kw)
                self.assertEqual(got["kind"], want)
                self.assertFalse(got["redo"])                          # 诊断从不放行重试
                self.assertTrue(got["evidence"] and all(e["text"] for e in got["evidence"]))
                self.assertIn(ft.HOW[want].split("（")[0], got["how"])

    # dt_worktree.py 里全部原因原话（占位符换成 X）→ 预期（类别, 换掉处理办法的那句）。DT463-P2-01：不只认得出，还要分对
    UPSTREAM = {
        "CLI 的进程没清干净，本轮没提交、没交接": ("worker_exit", None),
        "X，工人不开工": ("env", None),
        "不认识的事件类型 X": ("auth", "INTEGRITY"),
        "事件对象不是任务单号": ("auth", "INTEGRITY"),
        "五要素原文里有分隔标记，放不进提示词": ("auth", None),
        "代次不对（凭证现在是第 X 代，这一轮是第 X 代）": ("auth", None),
        "代次边界不在本单分支上（不是从基线长出来的，或不是分支头的祖先）": ("env", "STATE"),
        "代次边界的提交不在本单的仓库里": ("env", "STATE"),
        "任务单格式不对": ("env", None),
        "任务单的五要素和凭证记的范围对不上": ("auth", None),
        "任务单的仓库或执行方对不上": ("auth", None),
        "凭证不允许改文件": ("auth", None),
        "凭证已过期": ("auth", None),
        "凭证的执行方、仓库或规则对不上": ("auth", None),
        "凭证的有效期读不懂": ("auth", None),
        "凭证镜像格式不对": ("env", None),
        "凭证镜像里没有这张单": ("auth", None),
        "凭证镜像里的代次边界不合格式": ("env", None),
        "工作目录不在本单分支上": ("env", "STATE"),
        "提交或交接失败（X），没有交接": ("worker_exit", None),
        "本轮被中台取消，X没有交接": ("worker_exit", None),
        "本轮被中台取消；交接清单在取消前已写出，这一轮不算交接": ("worker_exit", None),
        "没有派单记录，回答或复查接不上": ("env", "STATE"),
        "派单事件的内容读不懂": ("auth", "INTEGRITY"),
        "派单事件的单号或代次不对": ("auth", "INTEGRITY"),
        "派单目录不对（应在 X/<仓库>）": ("env", "STATE"),
        "第 X 代已作废": ("auth", None),
        "第 X 代比这张单上次跑的旧": ("auth", None),
        "第 X 代没记下起点，接不上（旧版启动脚本跑过换代）": ("env", "STATE"),
        "第一轮却已有同名分支或工作目录": ("env", "STATE"),
        "续接时范围、仓库或执行方和第一轮不一样": ("auth", None),
        "认不出提示词的位置，五要素放不进去": ("env", None),
        "读不到X": ("env", None),
        "读不到任务单": ("env", None),
        "这一轮有不是派单网关发来的事件": ("auth", "INTEGRITY"),
        "这一轮没有派单事件": ("auth", "INTEGRITY"),
        "这一轮的事件不属于同一张任务单": ("auth", "INTEGRITY"),
        "这张单的分支不见了": ("env", "STATE"),
        "这张单累计已跑 X 分钟，到了 X 分钟上限": ("timeout", None),
        "这张单累计用时到了 X 分钟上限，本轮已停，X没有交接": ("timeout", None),
        "这张单记下的工作目录或分支对不上": ("env", "STATE"),
    }

    def test_every_upstream_reason_classified_as_expected(self):
        """从 ops/dt_worktree.py 源码抽出全部 Refused / after_run / check_grant 的原因原文，和上表一一对上（多了少了都红），
        逐条断言类别和处理办法：事件来源和身份对不上、工作目录和分支对不上的都不给续接建议。"""
        src = (REPO / "ops/dt_worktree.py").read_text(encoding="utf-8")
        found = re.findall(r'Refused\(f?"([^"]+)"', src) + re.findall(r'return "(?:stopped|cancelled)", f?"([^"]+)"', src)
        grant = src[src.index("def check_grant"):]
        found += re.findall(r'return f?"([^"]+)"', grant[:grant.index("\ndef ", 1)])
        filled = {re.sub(r"\{[^}]*\}", "X", t) for t in found} - {"X，X没有交接"}   # 交接前重核：前半句是上面某条原因
        self.assertEqual(filled, set(self.UPSTREAM))
        for reason, (kind, how) in self.UPSTREAM.items():
            with self.subTest(reason=reason):
                got = ft.classify(stopped(reason), AT)
                self.assertEqual(got["kind"], kind)
                if how:
                    self.assertEqual(got["how"], getattr(ft, how))
                    self.assertNotIn("续接命令由常浩", got["how"])
                else:
                    self.assertTrue(got["how"].startswith(ft.HOW[kind].split("（")[0]))

    def test_grant_rejections_outside_dt_worktree(self):
        """check_grant 用字典取的几句（不在 return 里）和交接前重核的包装句。"""
        for reason in ("凭证状态不对", "凭证已冻结", "凭证已撤销", "任务已完成", "凭证已过期，改动已提交在本地分支，没有交接"):
            with self.subTest(reason=reason):
                self.assertEqual(ft.classify(stopped(reason), AT)["kind"], "auth")

    def test_unrecognized_reason_is_not_resumable(self):
        got = ft.classify(stopped("某种以后才加的新原因"), AT)
        self.assertEqual(got["kind"], "worker_exit")
        self.assertEqual(got["how"], ft.UNRECOGNIZED)
        self.assertNotIn("resume-dispatch", got["how"])

    def test_unsettled_merge_is_unknown_result(self):
        m = {"id": "m-1", "at": AT, "head": "abcdef123", "repo": "digital-twin", "pr": 7, "status": "unsure"}
        got = ft.classify(row("pr:digital-twin#7", state="等你", source="pr"), AT, unsettled=[m])
        self.assertEqual(got["kind"], "unknown_result")
        self.assertIn("m-1", got["evidence"][-1]["text"])

    def test_paused_channel_unsent_and_relay(self):
        self.assertEqual(self.kind(row("dispatch:t-7", blocked="中台没有接这张单")), "auth")
        self.assertEqual(self.kind(row("dispatch:t-8", blocked="派单事件没送到中台")), "env")
        for blocked in ("送审失败：超时", "回信没送回会话：会话关了", "驿窗自动往返停下"):
            with self.subTest(blocked=blocked):   # DT463-P2-01 后半：接力卡住不落到「原因不清」
                got = ft.classify(row("relay:y", evidence="x", blocked=blocked, source="relay"), AT)
                self.assertEqual(got["kind"], "env")

    def test_env_problems_attached_only_to_dispatch_faults(self):
        env = {"problems": [{"source": "门卫状态文件", "at": None, "text": "state=failed"}]}
        got = ft.classify(stopped("读不到任务单"), AT, env=env)
        self.assertEqual(got["kind"], "env")
        self.assertIn("state=failed", got["evidence"][-1]["text"])
        self.assertNotIn("state=failed", json.dumps(ft.classify(row("pr:a#1", evidence="检查失败：x"), AT, env=env), ensure_ascii=False))
        self.assertNotIn("state=failed", json.dumps(ft.classify(stopped("凭证已过期"), AT, env=env), ensure_ascii=False))

    def test_stalled_and_vague(self):
        self.assertEqual(self.kind(row("pr:a#2", state="在做", stalled=True, source="pr")), "timeout")
        self.assertEqual(self.kind(row("session:x", state="卡住", source="session")), "timeout")
        self.assertEqual(self.kind(row("pr:a#3", state="等外部", stalled=True)), "external")

    def test_not_faults(self):
        self.assertEqual(self.kind(row("pr:a#4", state="在做")), "none")
        self.assertEqual(self.kind(row("pr:a#5", state="等你", stalled=True)), "none")   # 等常浩：归处置和日报

    def test_carried_rows_are_marked(self):
        """DT463-P2-04：沿用旧数据的行标出原来是哪次取的，处理办法先要求现查。"""
        got = ft.classify(row("pr:a#6", evidence="检查失败：x", carried=True, carried_from="2026-11-30T21:00:00+08:00"), AT)
        self.assertTrue(got["carried"])
        self.assertEqual(got["carried_from"], "2026-11-30T21:00:00+08:00")
        self.assertIn("沿用 2026-11-30T21:00:00+08:00", got["evidence"][0]["source"])
        self.assertTrue(got["how"].startswith(ft.CARRIED.format("2026-11-30T21:00:00+08:00")))
        fresh = ft.classify(row("pr:a#7", evidence="检查失败：x"), AT)
        self.assertFalse(fresh["carried"])
        self.assertNotIn("沿用", fresh["how"])

    def test_mismatch_evidence_times(self):
        """对不上的：since 是第一次发现；事实是这次扫描核的，沿用的不写成这次。"""
        got = ft.classify(mismatch_row(), AT, mismatch=True)
        self.assertIn("第一次发现于 2026-11-21", got["evidence"][0]["text"])
        self.assertEqual(got["evidence"][1]["at"], AT)
        self.assertEqual(got["evidence"][1]["text"], "事实：PR #1 已合并（11-20 06:33）")
        old = ft.classify(mismatch_row(carried=True, carried_from="2026-11-29T12:30:00+08:00"), AT, mismatch=True)
        self.assertIsNone(old["evidence"][1]["at"])
        self.assertIn("沿用 2026-11-29T12:30:00+08:00", old["evidence"][1]["source"])
        self.assertTrue(old["carried"])

    def test_hold_prefix_on_pr_rows(self):
        got = ft.classify(row("pr:a#8", state="在做", stalled=True, source="pr"), AT, hold="有 1 行坏的")
        self.assertTrue(got["how"].startswith(ft.MERGE_HOLD.format("有 1 行坏的")))

    def test_unknown_result_command_reads_exit_ledger(self):
        """DT463-P2-03：给常浩的命令要能看到出口账本明细，不只看恢复闸开没开。"""
        how = ft.HOW["unknown_result"]
        self.assertIn("run autoloop_exits show", how)
        self.assertIn("run autoloop_recovery status", how)
        self.assertIn('sub.add_parser("show")', (SCRIPTS / "autoloop_exits.py").read_text(encoding="utf-8"))
        self.assertIn('"autoloop_exits"', (REPO / "ops/dt_gate_hub.py").read_text(encoding="utf-8"))


class Pf(unittest.TestCase):
    """DT463-P2-02：门卫判定和工人开工前的 dt_worktree.pf_problem 逐条对得上。"""

    def test_same_as_worker(self):
        wt = load_worktree()
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "pf.status"
            good = "state=ok enabled=yes users=dt-worker,dt-secretary boot=111"
            cases = {
                "ok": (good, 0), "stale": (good, 11 * 60), "other_boot": (good.replace("boot=111", "boot=222"), 0),
                "no_enabled": ("state=ok users=dt-worker boot=111", 0), "no_users": ("state=ok enabled=yes boot=111", 0),
                "failed": ("state=failed reason=x enabled=yes users=dt-worker boot=111", 0),
                "applying": ("state=applying enabled=yes users=dt-worker boot=111", 0), "old_format": ("state=ok boot=1", 0),
            }
            with mock.patch.dict(os.environ, {"DT_PF_STATUS": str(p), "DT_BOOT_TIME": "111"}):
                for name, (text, age) in cases.items():
                    p.write_text(text + "\n")
                    t = time.time()
                    os.utime(p, (t - age, t - age))
                    with self.subTest(name=name):
                        mine, theirs = ft.pf_problem(t), wt.pf_problem(t)
                        self.assertEqual(mine is None, theirs is None)
                        if theirs:
                            self.assertEqual(mine, theirs[0])
                os.remove(p)
                self.assertEqual(ft.pf_problem(), wt.pf_problem()[0])


class Diagnose(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.write_ledger([
            row("pr:a#1", evidence="检查失败：test", source="pr"),
            row("pr:a#2", state="在做"),
            row("pr:digital-twin#7", state="等你", source="pr"),   # 等你、没到点：默认不挑，但合并账本里有结果不明的
        ], [mismatch_row()])
        (self.dir / "merge").mkdir()
        self.merge_lines([self.intent("m-7", 7)])
        (self.dir / "pf.status").write_text("state=ok enabled=yes users=dt-worker boot=111\n", encoding="utf-8")
        roster = {"projects": [{"id": p, "github": f"Natsukashii1997/{p}", "category": "活跃", "path": f"/x/{p}"}
                               for p in ("digital-twin", "my-skills")]}
        (self.dir / "projects.json").write_text(json.dumps(roster), encoding="utf-8")
        self.roster = mock.patch.object(ft.openloop.progress_data, "ROSTER", self.dir / "projects.json")
        self.roster.start()
        self.addCleanup(self.roster.stop)
        self.env = mock.patch.dict(os.environ, {"DT_OPENLOOP_DIR": str(self.dir / "openloop"), "DT_MERGE_DIR": str(self.dir / "merge"),
                                                "DT_PF_STATUS": str(self.dir / "pf.status"), "DT_BOOT_TIME": "111",
                                                "DT_NETWAIT_LOG": str(self.dir / "netwait.jsonl")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def write_ledger(self, rows, mismatches):
        (self.dir / "openloop").mkdir(exist_ok=True)
        (self.dir / "openloop/ledger.json").write_text(json.dumps({"generated_at": AT, "rows": rows, "mismatches": mismatches},
                                                                  ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def intent(id_, pr, repo="Natsukashii1997/digital-twin"):
        return json.dumps({"schema": "dt-merge-auto/1", "at": AT, "event": "intent", "id": id_, "repo": repo, "pr": pr, "head": SHA})

    def merge_lines(self, lines):
        (self.dir / "merge/auto-merges.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def kinds(self, r):
        return {x["id"]: x["kind"] for x in r["items"]}

    def test_default_picks_faults_and_every_unsettled_merge(self):
        """DT463-P1-02：等你、没到点的 PR 有结果不明的合并，默认巡检也要挑出来。"""
        r = ft.diagnose(now=NOW)
        self.assertTrue(r["ok"])
        self.assertEqual(self.kinds(r), {"pr:a#1": "test_fail", "mismatch:dt/CURRENT:#1@节标题": "mismatch",
                                         "pr:digital-twin#7": "unknown_result"})

    def test_unsettled_merge_without_ledger_row_and_no_duplicates(self):
        """PR 已合并或关闭、账本里没这一行，照样单出一条；同一个 PR 几条记录并成一条；多个都要出。"""
        self.merge_lines([self.intent("m-7", 7), self.intent("m-9a", 9), self.intent("m-9b", 9), self.intent("m-11", 11, "Natsukashii1997/my-skills")])
        r = ft.diagnose(now=NOW)
        k = self.kinds(r)
        self.assertEqual([k[i] for i in ("pr:digital-twin#7", "pr:digital-twin#9", "pr:my-skills#11")], ["unknown_result"] * 3)
        self.assertEqual(len([x for x in r["items"] if x["id"] == "pr:digital-twin#9"]), 1)
        nine = next(x for x in r["items"] if x["id"] == "pr:digital-twin#9")
        self.assertEqual(len(nine["evidence"]), 2)
        self.assertIn("账本里没有这个 PR", nine["evidence"][0]["text"])
        self.assertEqual(self.kinds(ft.diagnose(["pr:my-skills#11"], now=NOW)), {"pr:my-skills#11": "unknown_result"})

    def test_bad_merge_lines_are_not_ok(self):
        """DT463-P1-01：合并账本有坏行（坏的可能正好是某次合并的要合或结果记录），不当成没有结果不明的合并。"""
        for name, lines in (("坏的要合记录", ['{"event": "intent", "id": "m-8", "repo": "digital-twin", "pr": 8, ']),
                            ("坏的结果记录", [self.intent("m-7", 7), '{"event": "merged", "id": "m-7"']),
                            ("不是对象", [self.intent("m-7", 7), '["intent"]'])):
            with self.subTest(name=name):
                self.merge_lines(lines)
                r = ft.diagnose(now=NOW)
                self.assertNotEqual(r["merge_ledger"], "ok")
                self.assertEqual(r["items"][0]["id"], "merge-ledger")
                self.assertEqual(r["items"][0]["kind"], "unknown_result")
                test_fail = next(x for x in r["items"] if x["id"] == "pr:a#1")
                self.assertTrue(test_fail["how"].startswith("合并账本不完整"))      # PR 的恢复建议先停
                mm = next(x for x in r["items"] if x["kind"] == "mismatch")
                self.assertFalse(mm["how"].startswith("合并账本不完整"))

    def test_semantic_bad_records_are_not_ok(self):
        """DT463-P1-01 第 2 轮：语法对、内容坏的记录（merge_policy.merges 会静默跳过）也不算完整。"""
        cases = {
            "要合记录缺 id": json.dumps({"event": "intent", "repo": "Natsukashii1997/digital-twin", "pr": "8", "head": "a"}),
            "要合记录缺仓库": json.dumps({"event": "intent", "id": "m-8", "pr": "8", "head": "a"}),
            "要合记录缺 PR": json.dumps({"event": "intent", "id": "m-8", "repo": "Natsukashii1997/digital-twin", "head": "a"}),
            "结果找不到要合": json.dumps({"event": "merged", "id": "m-nope"}),
            "结果缺 id": json.dumps({"event": "unsure"}),
            "认不得的事件": json.dumps({"event": "merge_maybe", "id": "m-7"}),
        }
        for name, line in cases.items():
            with self.subTest(name=name):
                self.merge_lines([self.intent("m-7", 7), line])
                r = ft.diagnose(now=NOW)
                self.assertNotEqual(r["merge_ledger"], "ok")
                self.assertEqual(r["items"][0]["id"], "merge-ledger")

    def test_result_without_its_proof_is_not_ok(self):
        """DT463-P1-01 第 3 轮：结果记录缺了写入方一定会写的凭据（合上了没有合并提交号等），不能让这次合并被当成结清。"""
        cases = {
            "合上了没有合并提交号": {"event": "merged", "id": "m-7"},
            "合上了合并提交号是空的": {"event": "merged", "id": "m-7", "merge_commit": ""},
            "没合上没有原因": {"event": "failed", "id": "m-7", "sent": True},
            "来源不明的合并没有核对时读到的东西": {"event": "merged_unknown", "id": "m-7"},
            "核对没合上缺 PR 状态": {"event": "not_merged", "id": "m-7", "head_now": SHA, "why": "x"},
            # 第 4 轮：非空但格式不对的，也不能当凭据
            "合并提交号不是提交号": {"event": "merged", "id": "m-7", "merge_commit": "not-a-sha"},
            "合并提交号是短号": {"event": "merged", "id": "m-7", "merge_commit": "abc1234"},
            "合并提交号是大写": {"event": "merged", "id": "m-7", "merge_commit": "A" * 40},
            "合并提交号是数字": {"event": "merged", "id": "m-7", "merge_commit": 123},
            "来源不明的合并核对到的版本不是提交号": {"event": "merged_unknown", "id": "m-7", "head_now": "abc", "merge_commit": None},
            "来源不明的合并提交号类型不对": {"event": "merged_unknown", "id": "m-7", "head_now": None, "merge_commit": ["x"]},
            "核对没合上的状态不对": {"event": "not_merged", "id": "m-7", "state_now": "MERGED", "head_now": SHA, "why": "x"},
            "核对没合上版本不是提交号": {"event": "not_merged", "id": "m-7", "state_now": "CLOSED", "head_now": "zzz", "why": "x"},
            "开着却没读到版本": {"event": "not_merged", "id": "m-7", "state_now": "OPEN", "head_now": None, "why": "x"},
            "原因只有空格": {"event": "unsure", "id": "m-7", "why": "   "},
            "进程号是字符串": {"event": "started", "id": "m-7", "pid": "42"},
            "进程号是布尔": {"event": "started", "id": "m-7", "pid": True},
        }
        for name, rec in cases.items():
            with self.subTest(name=name):
                self.merge_lines([self.intent("m-7", 7), json.dumps({"at": AT, **rec})])
                for r in (ft.diagnose(now=NOW), ft.diagnose(["pr:digital-twin#7"], now=NOW)):
                    self.assertNotEqual(r["merge_ledger"], "ok")
                    self.assertEqual(r["items"][0]["id"], "merge-ledger")

    def test_writer_shaped_records_are_ok(self):
        """照写入方真实写法的记录不误判：失败记录 sent=false、来源不明的合并 GitHub 没给合并提交号（键在、值是空）都算正常。"""
        recs = [{"event": "started", "id": "m-1", "pid": 42, "limit": 60},
                {"event": "failed", "id": "m-1", "why": "被拒", "sent": False, "permanent": False, "ended": None},
                {"event": "merged", "id": "m-2", "merge_commit": "c" * 40, "base_ref": "main", "ended": AT},
                {"event": "merged_unknown", "id": "m-3", "head_now": SHA, "merge_commit": None},
                {"event": "not_merged", "id": "m-3", "state_now": "OPEN", "head_now": "b" * 40, "why": "版本换了"},
                {"event": "not_merged", "id": "m-4", "state_now": "CLOSED", "head_now": None, "why": "只读核对"},
                {"event": "bypass", "repo": "Natsukashii1997/digital-twin", "pr": "9", "title": "t"},
                {"event": "revert_quiet", "id": "m-2", "repo": "Natsukashii1997/digital-twin", "pr": "2"}]
        self.merge_lines([self.intent(f"m-{i}", i) for i in range(1, 5)] + [json.dumps({"at": AT, **r}) for r in recs])
        r = ft.diagnose(now=NOW)
        self.assertEqual(r["merge_ledger"], "ok")
        self.assertNotIn("merge-ledger", self.kinds(r))

    def test_required_fields_are_written_by_writers(self):
        """DT463-P1-01 第 3 轮：这里要求的每个键，merge_act.py 里写这种事件的每一句都写了（写入方改了写法，这里会红）。"""
        src = (SCRIPTS / "merge_act.py").read_text(encoding="utf-8")
        for event, need in ft.MERGE_EVENTS.items():
            spans = re.findall(r'MP\.append\(\{"event": "%s",(.*?)\}\)' % event, src, re.S)
            with self.subTest(event=event):
                self.assertTrue(spans, event)
                for span in spans:
                    for key in need:
                        self.assertRegex(span, rf'"{key}":', f"{event} 缺 {key}")
                self.assertTrue(set(need.values()) <= set(ft.CHECKS))

    def test_merge_events_match_writers(self):
        """认得的事件就是 merge_policy.py、merge_act.py 会写的全部（那边加了新事件，这里要跟着加）。"""
        written = set()
        for f in ("merge_policy.py", "merge_act.py"):
            written |= set(re.findall(r'"event": "([a-z_]+)"', (SCRIPTS / f).read_text(encoding="utf-8")))
        self.assertEqual(written, set(ft.MERGE_EVENTS))

    def test_real_repo_names_map_to_ledger_ids(self):
        """DT463-P1-02 第 2 轮：合并账本写完整仓库名，账本 PR 编号用短名；按名册对上，默认巡检、--id、已在故障里的行都不重复。"""
        self.write_ledger([row("pr:digital-twin#7", state="等你", source="pr"),
                           row("pr:digital-twin#8", evidence="检查失败：test", source="pr")], [])
        self.merge_lines([self.intent("m-7", 7), self.intent("m-8", 8)])
        r = ft.diagnose(now=NOW)
        self.assertEqual(self.kinds(r), {"pr:digital-twin#7": "unknown_result", "pr:digital-twin#8": "unknown_result"})
        self.assertEqual(len(r["items"]), 2)
        self.assertEqual(self.kinds(ft.diagnose(["pr:digital-twin#7"], now=NOW)), {"pr:digital-twin#7": "unknown_result"})

    def test_repo_name_case_does_not_matter_but_owner_still_counts(self):
        """DT463-P1-02 第 3 轮：GitHub 仓库名不分大小写。owner、仓库名、两者都换大小写，默认巡检和 --id 都对上同一行；
        别的账号下的同名仓库照样不并；PR 号带前导零的也是同一个 PR。"""
        self.write_ledger([row("pr:digital-twin#7", state="等你", source="pr")], [])
        for repo in ("natsukashii1997/digital-twin", "Natsukashii1997/Digital-Twin", "NATSUKASHII1997/DIGITAL-TWIN"):
            for pr in (7, "07"):
                with self.subTest(repo=repo, pr=pr):
                    self.merge_lines([self.intent("m-7", pr, repo)])
                    self.assertEqual(self.kinds(ft.diagnose(now=NOW)), {"pr:digital-twin#7": "unknown_result"})
                    self.assertEqual(self.kinds(ft.diagnose(["pr:digital-twin#7"], now=NOW)), {"pr:digital-twin#7": "unknown_result"})
        self.merge_lines([self.intent("m-x", 7, "Someone/Digital-Twin")])
        r = ft.diagnose(now=NOW)
        self.assertEqual(self.kinds(r), {"pr:someone/digital-twin#7": "unknown_result"})
        self.assertIn("Someone/Digital-Twin#7", r["items"][0]["evidence"][0]["text"])     # 证据里照原样写
        self.assertEqual(self.kinds(ft.diagnose(["pr:digital-twin#7"], now=NOW)), {"pr:digital-twin#7": "none"})

    def test_other_owner_same_name_not_merged_in(self):
        """别的账号下的同名仓库不并到名册里的那个：按完整仓库名单出一条。"""
        self.merge_lines([self.intent("m-x", 7, "someone/digital-twin")])
        r = ft.diagnose(now=NOW)
        self.assertNotIn("pr:digital-twin#7", self.kinds(r))                      # 等你、没到点：没被别人的记录拉进来
        self.assertEqual(self.kinds(r)["pr:someone/digital-twin#7"], "unknown_result")
        self.assertEqual(self.kinds(ft.diagnose(["pr:digital-twin#7"], now=NOW)), {"pr:digital-twin#7": "none"})

    def test_bad_intent_fields_hold_without_crashing(self):
        """第 4 轮：要合记录的 PR 号是「²」这类 isdigit 认、int() 转不了的，或仓库名、版本不对：算账本不完整，不抛错。"""
        for name, rec in {"PR 号是上标数字": {"pr": "²"}, "PR 号是 0": {"pr": "0"}, "PR 号是布尔": {"pr": True},
                          "仓库名不是 owner/仓库": {"repo": "digital-twin"}, "版本不是提交号": {"head": "abc"}}.items():
            with self.subTest(name=name):
                base = {"at": AT, "event": "intent", "id": "m-9", "repo": "Natsukashii1997/digital-twin", "pr": "9", "head": SHA}
                self.merge_lines([self.intent("m-7", 7), json.dumps({**base, **rec})])
                for r in (ft.diagnose(now=NOW), ft.diagnose(["pr:digital-twin#7"], now=NOW)):
                    self.assertNotEqual(r["merge_ledger"], "ok")
                    self.assertEqual(r["items"][0]["id"], "merge-ledger")

    def test_two_owners_same_short_name_hold(self):
        """DT463-P2-05：名册里两个账号下有同名仓库，账本的 PR 编号（只用短名）分不出是哪个：有结果不明的合并就先核，不并。"""
        roster = {"projects": [{"id": "digital-twin", "github": "Natsukashii1997/digital-twin", "category": "活跃", "path": "/x/a"},
                               {"id": "dt-fork", "github": "Other/Digital-Twin", "category": "活跃", "path": "/x/b"}]}
        (self.dir / "projects.json").write_text(json.dumps(roster), encoding="utf-8")
        for r in (ft.diagnose(now=NOW), ft.diagnose(["pr:digital-twin#7"], now=NOW)):
            self.assertIn("短名都是", r["merge_ledger"])
            self.assertEqual(r["items"][0]["id"], "merge-ledger")
        self.assertTrue(ft.diagnose(["pr:digital-twin#7"], now=NOW)["items"][1]["how"].startswith("合并账本不完整"))

    def test_roster_unreadable_holds(self):
        os.remove(self.dir / "projects.json")
        r = ft.diagnose(now=NOW)
        self.assertIn("名册读不了", r["merge_ledger"])
        self.assertEqual(r["items"][0]["id"], "merge-ledger")

    def test_hold_with_known_pending_and_targeted(self):
        """坏行 + 已知的结果不明 + 定向诊断：合并账本那条照出，这个 PR 的建议也带「先核」。"""
        self.merge_lines([self.intent("m-7", 7), "{bad"])
        r = ft.diagnose(["pr:digital-twin#7"], now=NOW)
        self.assertEqual([x["id"] for x in r["items"]], ["merge-ledger", "pr:digital-twin#7"])
        self.assertTrue(r["items"][1]["how"].startswith("合并账本不完整"))
        self.assertEqual(r["items"][1]["kind"], "unknown_result")

    def test_merge_ledger_unreadable(self):
        with mock.patch.object(ft.merge_policy, "lines", side_effect=PermissionError("x")):
            r = ft.diagnose(now=NOW)
        self.assertIn("读不了", r["merge_ledger"])
        self.assertEqual(r["items"][0]["id"], "merge-ledger")

    def test_ids_and_missing(self):
        r = ft.diagnose(["pr:digital-twin#7", "pr:nope#1"], now=NOW)
        self.assertEqual([x["kind"] for x in r["items"]], ["unknown_result"])
        self.assertEqual(r["missing"], ["pr:nope#1"])

    def test_environment_problems(self):
        (self.dir / "pf.status").write_text("state=failed reason=x\n", encoding="utf-8")
        (self.dir / "netwait.jsonl").write_text(
            json.dumps({"at": "2026-12-01T11:00:00+08:00", "kind": "openloop", "ok": False, "error": "github：超时"}) + "\n"
            + json.dumps({"at": "2026-11-30T01:00:00+08:00", "kind": "old", "ok": False, "error": "旧的"}) + "\n", encoding="utf-8")
        texts = [p["text"] for p in ft.environment(NOW)["problems"]]
        self.assertEqual(len(texts), 2)
        self.assertIn("门卫规则没在生效（failed：x）", texts[0])
        self.assertIn("github：超时", texts[1])
        os.remove(self.dir / "pf.status")
        self.assertIn("门卫规则没装", ft.environment(NOW)["problems"][0]["text"])   # 读不了也算一条，不当成没问题

    def test_netwait_missing_vs_unreadable(self):
        """DT463-P2-02 后半：等网络记录不存在 = 最近没等过；存在却读不了要算一条。"""
        with mock.patch.object(ft, "pf_problem", return_value=None):
            self.assertEqual(ft.environment(NOW)["problems"], [])
            (self.dir / "netwait.jsonl").write_text("", encoding="utf-8")
            with mock.patch.object(Path, "read_text", side_effect=PermissionError("x")):
                probs = ft.environment(NOW)["problems"]
        self.assertEqual(len(probs), 1)
        self.assertIn("等网络记录", probs[0]["source"])
        self.assertIn("读不了", probs[0]["text"])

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

    def test_reads_decision_request_module_and_has_changelog(self):
        self.assertIn('file_path="references/decision-request.md"', self.TEXT)
        self.assertTrue((SCRIPTS.parent / "skills/dt-shared-reference/references/decision-request.md").exists())
        self.assertIn("autoloop` 技能第 6 节", self.TEXT)
        self.assertIn("## 6. 「t-… 再跑一次」（续接）", (SCRIPTS.parent / "skills/autoloop/SKILL.md").read_text(encoding="utf-8"))
        version = re.search(r"^version: (\S+)", self.TEXT, re.M).group(1)
        self.assertIn(f"v{version}", (SCRIPTS.parent / "skills/failure-triage/CHANGELOG.md").read_text(encoding="utf-8"))

    def test_mentions_carried_merge_hold_and_unrecognized(self):
        for word in ("carried", "merge-ledger", "原因没认出来"):
            self.assertIn(word, self.TEXT)


if __name__ == "__main__":
    unittest.main()
