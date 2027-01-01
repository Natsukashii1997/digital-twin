"""合并账本加固（#512）和卡片合并、退回留言的请求期限（#284）自测。
夹具同 test_merge_auto（真 git 临时仓库、假 gh、假 lark-cli），不联网、不碰真实仓库和记录。"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import json
import math
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import merge_act as A  # noqa: E402
import merge_policy as MP  # noqa: E402
from test_merge_act import ACT, Fixture  # noqa: E402,F401
from test_merge_auto import OFFICER, AutoTools  # noqa: E402

MP_CLI = HERE.parent / "merge_policy.py"
AT = "2026-11-07T09:00:00+08:00"
HEAD, NEW = "5" * 40, "6" * 40


def intent(**kw):
    return {"event": "intent", "id": "m-a", "repo": "o/app", "pr": "5", "head": HEAD, "title": "PR 5",
            "url": "https://github.com/o/app/pull/5", **kw}


def row(event, **kw):
    return {"event": event, "id": "m-a", **kw}


GONE = {"state_now": "CLOSED", "head_now": HEAD}
# 坏法 → (说明里要有的话, 账本里的行)。都是「合法 JSON 里某个值坏了」，其余写法和执行器自己写的一样
BROKEN = {
    "事件名坏了、后面又没有别的行": ("事件名不认识", [intent(event="Intent")]),
    "结果的事件名坏了": ("事件名不认识", [intent(), row("started"), row("merget", merge_commit="c" * 40)]),
    "时间是不存在的日期": ("时间不对", [intent(), row("started"), row("merged", merge_commit="c" * 40, at="2026-02-31T09:00:00+08:00")]),
    "时间不是字符串": ("时间不对", [intent(at=None), row("started"), row("merged", merge_commit="c" * 40)]),
    "时间没有时区": ("时间不对", [intent(), row("started", at="2026-11-07T09:00:00")]),
    "结果写的是另一个 PR": ("和它的「要合」不一样", [intent(), row("started"), row("not_merged", pr="6", **GONE)]),
    "结果写的是另一个版本": ("和它的「要合」不一样", [intent(), row("started"), row("not_merged", head=NEW, **GONE)]),
    "请求起点记了两次": ("请求起点重复或排在结果后面", [intent(), row("started"), row("started")]),
    "请求起点排在结果后面": ("请求起点重复或排在结果后面", [intent(), row("failed"), row("started")]),
    "结果排在要合前面": ("找不到它的「要合」", [row("failed"), intent()]),
    "没合上、版本却没变": ("「没合上」缺依据", [intent(), row("started"), row("unsure"), row("not_merged", state_now="OPEN", head_now=HEAD)]),
    "没合上、版本不完整": ("「没合上」缺依据", [intent(), row("started"), row("unsure"), row("not_merged", state_now="OPEN", head_now=NEW[:9])]),
    "没合上、没写状态": ("「没合上」缺依据", [intent(), row("started"), row("not_merged")]),
    "结果比要合还早": ("时间不对", [intent(), row("started"), row("merged", merge_commit="c" * 40, at="2025-11-07T09:00:00+08:00")]),
    "网址坏得解析不了": ("仓库、PR 号、版本或链接对不上", [intent(url="https://[ithub.com/o/app/pull/5"), row("started")]),
    "记录号格式坏了": ("记录号格式不对", [intent(id="m_a"), row("started", id="m_a"), row("unsure", id="m_a")]),
}
# 执行器真会写出来的几种顺序：一种都不许误报
SOUND = [
    [intent(), row("started"), row("merged", merge_commit="c" * 40)],
    [intent(), row("failed", why="x", sent=False)],                                              # gh 没起来：没有请求起点
    [intent()], [intent(), row("started")], [intent(), row("started"), row("unsure")],
    [intent(), row("merged_unknown", head_now=HEAD, merge_commit=None)],
    [intent(), row("started"), row("unsure"), row("merged_unknown", head_now=NEW, merge_commit="c" * 40)],
    [intent(), row("started"), row("unsure"), row("not_merged", **GONE)],
    [intent(), row("started"), row("unsure"), row("not_merged", state_now="OPEN", head_now=NEW)],
    [intent(), row("started"), row("merged", merge_commit="c" * 40), row("revert_intent", repo="o/app", pr="5", reason="x"),
     row("revert_unsure", repo="o/app", pr="5"), row("revert_quiet", repo="o/app", pr="5"), row("revert_intent", repo="o/app", pr="5"),
     row("revert_opened", repo="o/app", pr="5", revert_pr="6"), row("revert_checked", repo="o/app", pr="5")],
    [{"event": "bypass", "repo": "o/app", "pr": "9"}, {"event": "bypass_unknown", "repo": "o/app", "pr": "8"},
     {"event": "bypass_cleared", "repo": "o/app", "pr": "8"}],
]


class Review(unittest.TestCase):
    """只读账本的判断，不起子进程。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        env = unittest.mock.patch.dict(os.environ, {"DT_MERGE_DIR": str(self.dir), "DT_NOW": "2026-11-07T10:00:00+08:00"})
        env.start()
        self.addCleanup(env.stop)

    def put(self, rows):
        (self.dir / "auto-merges.jsonl").write_text(
            "".join(json.dumps({"schema": "x", "at": AT, **r}, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")

    def test_every_broken_ledger_is_said_and_its_record_is_suspect(self):
        for name, (want, rows) in BROKEN.items():
            self.put(rows)
            self.assertIn(want, MP.ledger_problem() or "没说", name)
            self.assertTrue(MP.review_ledger()[1], name)
            MP.merges(), MP.merged_count("2026-11-07"), MP.describe(MP.status())              # 怎么坏都读得下去

    def test_sound_sequences_are_not_reported(self):
        for rows in SOUND:
            self.put(rows)
            self.assertEqual(MP.review_ledger(), ([], set(), []), rows)

    def test_says_where_to_look(self):
        """#540 审查 P2-03：说清是哪个文件的第几行、哪个 PR 的登记，不让人在一千多行里找。"""
        self.put([intent(), row("started"), row("merget", merge_commit="c" * 40)])
        self.assertIn("auto-merges.jsonl 第 3 行", MP.describe(MP.status()))
        self.put([intent()])
        (self.dir / "handoffs.json").write_text(json.dumps({"handoffs": [{"repo": "o/app", "pr": "7"}]}))
        said = MP.describe(MP.status())
        self.assertIn("handoffs.json 里 o/app#7 的登记", said)
        self.assertNotIn("auto-merges.jsonl 第", said)

    def test_result_cannot_change_what_was_merged(self):
        """结果行里夹带的仓库、PR 号、版本覆盖不了「要合」：结果不明的还是原来那个 PR。"""
        self.put([intent(), row("started"), row("unsure", repo="o/other", pr="6", head=NEW, why="x")])
        (m,) = MP.unsettled("o/app", 5)
        self.assertEqual((m["repo"], m["pr"], m["head"], m["why"]), ("o/app", "5", HEAD, "x"))
        self.assertEqual(MP.unsettled("o/other", 6), [])

    def test_broken_time_still_holds_a_place_and_gets_reminded(self):
        self.put([intent(), row("started"), row("merged", merge_commit="c" * 40, at="2026-02-31T09:00:00+08:00")])
        self.assertEqual(MP.merged_count("2026-11-07"), 1)                                      # 算不出哪天合的：占一个名额
        for bad in (None, 7, "2026-02-31T09:00:00+08:00", "2026-11-07"):
            self.assertEqual(A._age(bad), math.inf, bad)

    def test_broken_handoff_is_kept_said_and_not_used(self):
        good = {"repo": "o/app", "pr": "5", "head": HEAD, "by": "会话", "at": AT}
        for bad in ({k: v for k, v in good.items() if k != "head"}, {**good, "head": None}, {**good, "head": HEAD[:9]},
                    {**good, "repo": None}, {**good, "pr": None}, "坏的"):
            (self.dir / "handoffs.json").write_text(json.dumps({"handoffs": [bad, {**good, "pr": "7"}]}))
            self.assertEqual([h["pr"] for h in MP.handoffs()], ["7"], bad)
            self.assertIn("交出登记有 1 条缺项或写坏", MP.ledger_problem() or "", bad)
            self.assertIn("交出登记有 1 条缺项或写坏", MP.describe(MP.status()), bad)
            MP.drop_handoff("o/app", 7)                                                        # 动别的登记时它原样留着
            self.assertEqual(json.loads((self.dir / "handoffs.json").read_text())["handoffs"], [bad], bad)
        (self.dir / "handoffs.json").write_text("不是 JSON")
        self.assertTrue(MP.ledger_problem())


class Entries(AutoTools, unittest.TestCase):
    """交出、巡视、卡片三个入口：账本或登记有坏的，都不发新的合并请求，也不拿坏记录去结算。"""

    def rows(self, rows):
        self.dir.mkdir(exist_ok=True)
        (self.dir / "auto-merges.jsonl").write_text(
            "".join(json.dumps({"schema": "x", "at": AT, **r}, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")

    def nothing_sent(self, name):
        for r in (self.auto(f"app#5@{self.head}"), self.cli(ACT, "merge", self.ref)):
            self.assertEqual(r.returncode, 1, (name, r.stdout + r.stderr))
            self.assertIn("合并账本不完整", r.stdout, name)
            self.assertNotIn("Traceback", r.stderr, name)
        self.scan()
        sent = [c for c in self.calls() if c[:3] == ["api", "-X", "PUT"] or c[:2] == ["pr", "merge"]]
        self.assertEqual((sent, self.state()), ([], "OPEN"), name)

    def check(self, *names):
        self.scan()                                                                            # 策略没开：发卡片
        self.sign()
        for name in names:
            rows = [{k: (self.head if v == HEAD else v) for k, v in r.items()} for r in BROKEN[name][1]]
            self.rows(rows)
            self.nothing_sent(name)
            self.assertEqual(len(self.book()), len(rows), name)                                # 一行都没多记：没结算、没记绕过

    def test_event_name(self):
        self.check("事件名坏了、后面又没有别的行")

    def test_time(self):
        self.check("时间是不存在的日期")

    def test_identity(self):
        self.check("结果写的是另一个 PR")

    def test_order(self):
        self.check("请求起点记了两次")

    def test_basis(self):
        self.check("没合上、版本却没变")

    def test_record_id(self):
        self.check("记录号格式坏了")

    def test_suspect_record_is_not_settled(self):
        """「要合」自己写的网址和 PR 号对不上：GitHub 上那个 PR 关了，也不拿它记「没合上」，交出登记原样留着。"""
        self.sign()
        self.unsettled_pr(7, "m-7", AT, state="CLOSED")
        self.rows([intent(id="m-7", pr="7", head="7" * 40, url="https://github.com/o/app/pull/8")])
        hand = [{"repo": "o/app", "pr": "7", "head": "7" * 40, "by": "会话", "at": AT}]
        (self.dir / "handoffs.json").write_text(json.dumps({"handoffs": hand}))
        self.auto()
        self.scan()
        self.assertEqual((self.events(), self.handoffs(), self.merges_called()), (["intent"], hand, []))

    def test_handoff_without_head(self):
        """交出登记缺版本：三个入口都说清、不报错，登记原样留着；结果不明的也不结算成「没合上」。"""
        self.scan()
        self.sign()
        self.unsettled_pr(7, "m-7", AT, state="CLOSED")
        hand = [{"repo": "o/app", "pr": "7", "by": "会话", "at": AT}]
        (self.dir / "handoffs.json").write_text(json.dumps({"handoffs": hand}))
        self.nothing_sent("交出登记缺版本")
        self.assertEqual((self.events(), self.handoffs()), (["intent"], hand))
        self.assertIn("交出登记有 1 条缺项或写坏", self.cli(MP_CLI, "status").stdout)

    def test_no_placeholder_is_left(self):
        """#540 审查 P3-01：托管那边只换 {again}，{next} 不能原样露出来。"""
        e = A.Stop("落后", "先并入主分支再{next}，然后{again}")
        self.assertEqual(e.todo.replace("{again}", "再点一次"), "先并入主分支再重新交出，然后再点一次")
        self.assertEqual(e.how("再点一次", "会有新卡片"), "先并入主分支再会有新卡片，然后再点一次")
        e.todo = "先看合上没有，不要再点合并"                                                  # 停下之后改口的，以后一句为准
        self.assertEqual((e.todo, e.how("再点一次")), ("先看合上没有，不要再点合并",) * 2)

    def test_lost_result_is_not_settled(self):
        """#540 审查 P2-02：结果那一行的记录号坏了、或整行读不出，「要合」看着就像没有结果。PR 在 GitHub 上已合并，也不能拿它记
        「已合并、来源不明」：那样撤回口令从此不能用，人修好坏行之后账本反而前后矛盾。"""
        self.sign()
        self.unsettled_pr(7, "m-7", AT, state="MERGED", mergeCommit={"oid": "c" * 40})
        hand = [{"repo": "o/app", "pr": "7", "head": "7" * 40, "by": "会话", "at": AT}]
        rows = [intent(id="m-7", pr="7", head="7" * 40, url="https://github.com/o/app/pull/7"), row("started", id="m-7")]
        for bad in (json.dumps({"schema": "x", "at": AT, "event": "merged", "id": "m-8", "merge_commit": "c" * 40}), '{"event": "merged", "id": "m-7'):
            self.rows(rows)
            with (self.dir / "auto-merges.jsonl").open("a") as fh:
                fh.write(bad + "\n")
            (self.dir / "handoffs.json").write_text(json.dumps({"handoffs": hand}))
            self.auto()
            self.scan()
            got = (self.dir / "auto-merges.jsonl").read_text(encoding="utf-8").split("\n")
            self.assertEqual((len(got), got[2], self.handoffs()), (4, bad, hand))               # 一行没多记，登记没动

    def test_broken_quiet_time_does_not_reopen_revert(self):
        """#540 审查 P2-01：撤回那几行的时间坏了，说不准上次是不是刚开过：停下让人核对，不再开第二个撤回 PR。"""
        self.sign()
        self.auto()
        (self.fake / "revert_fail").write_text("x")
        self.cli(ACT, "revert", "app#5")
        sent = [c for c in self.calls() if c[:2] == ["pr", "revert"]]
        book = self.book()
        self.assertEqual((book[-1]["event"], len(sent)), ("revert_unsure", 1))
        quiet = {**book[-1], "event": "revert_quiet"}
        for name, rows in {"请求那行": [*book[:-1], {**book[-1], "at": "2026-11-37T10:00:00+08:00"}],
                           "静默那行": [*book, {**quiet, "at": "2026-11-37T10:00:00+08:00"}]}.items():
            self.rows(rows)
            r = self.cli(ACT, "revert", "app#5", env={"DT_NOW": "2026-11-08T10:00:00+08:00"})
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("说不准以前开没开过撤回 PR", r.stdout, name)
            self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "revert"]], sent, name)

    def test_pr_without_head_keeps_its_handoff(self):
        """#512 第 4 种：GitHub 给的 PR 没带版本号。交出登记核实不了就留着，也不合。"""
        self.sign()
        hand = [{"repo": "o/app", "pr": "5", "head": self.head, "by": "会话", "at": AT}]
        self.dir.mkdir(exist_ok=True)
        (self.dir / "handoffs.json").write_text(json.dumps({"handoffs": hand}))
        self.update_pr(headRefOid=None)
        self.assertIn("缺完整版本", self.cli(OFFICER, "scan").stdout)
        self.assertEqual((self.handoffs(), self.merges_called(), self.state()), (hand, [], "OPEN"))

    # ---------- 卡片合并、退回留言的期限（#284） ----------

    def card_requests(self, verb):
        return A.live_requests(f"pr {verb}", f"pr {verb} 5 --repo o/app", str(self.fake))

    def dies_alone(self, verb, *args):
        """发起方在请求发出后被杀：看门进程到点照样杀掉 gh、自己退出，不会没人看着继续挂着。"""
        self.scan()
        (self.fake / "card_hang").write_text("900")
        p = self.start_bg(*args, DT_MERGE_REQ_TIMEOUT="20")
        self.addCleanup(lambda: self.kill(self.card_requests(verb)))
        self.wait_for(lambda: [c for c in self.calls() if c[:2] == ["pr", verb]], "请求发出")
        p.kill()
        p.wait()
        self.wait_for(lambda: self.card_requests(verb) == [], "到期后请求的进程自己没了")
        self.assertEqual(self.state(), "OPEN")

    def test_card_merge_request_has_its_own_deadline(self):
        self.dies_alone("merge", "merge", self.ref)

    def test_return_comment_has_its_own_deadline(self):
        self.dies_alone("comment", "return", self.ref, "标题不清楚")

    def test_return_comment_timeout_says_unsure(self):
        self.scan()
        (self.fake / "card_hang").write_text("900")
        r = self.cli(ACT, "return", self.ref, "标题不清楚", env={"DT_MERGE_REQ_TIMEOUT": "1"})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("不确定留言发出去没有", r.stdout)
        self.assertEqual(self.card_requests("comment"), [])


if __name__ == "__main__":
    unittest.main()
