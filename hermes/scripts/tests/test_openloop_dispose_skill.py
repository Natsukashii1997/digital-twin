# -*- coding: utf-8 -*-
"""账本处置技能（5b-4，#361，hermes/skills/openloop-dispose/SKILL.md）的核对。

技能只能用现成的确定性入口（docs/技能架构.md 第 9 节）：
  1. 技能点名的字段、子命令、状态在 openloop.py 里真有，账本的五种状态加「停了」「对不上」六类各有一行；
  2. 按技能第 5 节的命令样子，给六类各造一行（加一条对不上），经命令行真的记得上处置；对不上写成已完成被拒；
     缺必填、复查时间不晚于现在被拒；记完 ledger.json 一个字节不变（技能不直接改账本）。
模型判得合不合理（该恢复还是保留、下一步写得对不对）这里测不到，要装上后真跑。
"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import io
import json
import os
import re
import shlex
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
SKILLS = SCRIPTS.parent / "skills"
sys.path.insert(0, str(SCRIPTS))
import openloop as ol  # noqa: E402

TEXT = (SKILLS / "openloop-dispose/SKILL.md").read_text(encoding="utf-8")
SOURCE = (SCRIPTS / "openloop.py").read_text(encoding="utf-8")
SCANNED = "2026-12-01T12:30:00+08:00"
NOW = "2026-12-01T14:00:00+08:00"


def row(id_, state, stalled=False, **more):
    return {"id": id_, "what": "样本", "state": state, "owner": "未知", "evidence": "12-01 10:00 样本",
            "evidence_at": "2026-12-01T10:00:00+08:00", "next": "", "check_at": "2026-12-01T16:00:00+08:00",
            "blocked": "", "done_when": "PR 合并", "links": [], "since": "2026-11-28T12:30:00+08:00",
            "source": "pr", "project": "dt-sandbox", "stalled": stalled, **more}


# 六类各一行：在做、等你、等外部、待验证、卡住、停了（停了不是状态，是 stalled），另加一条对不上
ROWS = [row("pr:dt-sandbox#1", "在做"), row("pr:dt-sandbox#2", "等你"), row("mainline:dt-sandbox/主线:等审", "等外部", source="mainline"),
        row("pr:dt-sandbox#3", "待验证"), row("pr:dt-sandbox#4", "卡住", blocked="和主分支有冲突"),
        row("session:local_fixture", "等你", stalled=True, source="session")]
MISMATCH = {"id": "mismatch:dt-sandbox/CURRENT:#5@节标题", "project": "dt-sandbox", "where": "CURRENT.md 第 3 行（节标题）",
            "text": "PR #5 待合并", "fact": "PR #5 已合并（11-30 10:00）", "since": SCANNED}


def template():
    """技能第 5 节那条命令（代码块里唯一一条 O dispose），拆成参数列表。"""
    block = re.search(r"```\n(O dispose [^\n]+)\n```", TEXT)
    assert block, "技能第 5 节没有 O dispose 的命令样子"
    return shlex.split(block.group(1))[1:]


def fill(args, id_, **values):
    """把命令样子里的 <占位> 换成真值；没给值的可选项（--blocked、--ref、--note）整个去掉。"""
    out, i = [], 0
    while i < len(args):
        flag, val = args[i], args[i + 1] if i + 1 < len(args) else None
        if flag.startswith("--"):
            key = flag[2:].replace("-", "_")
            if key == "id":
                out += [flag, id_]
            elif key == "by":
                out += [flag, val]
            elif key in values:
                out += [flag, values[key]]
            i += 2
            continue
        out.append(flag)
        i += 1
    return out


GOOD = {"fact": "现查：PR 还开着，等送审", "owner": "Claude", "next": "Claude 送审", "check_at": "2026-12-01T18:00",
        "done_when": "PR 合并或关掉"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)
        ledger = {"version": 1, "generated_at": SCANNED, "counts": {}, "rows": ROWS, "parked": [], "mismatches": [MISMATCH],
                  "unparsed": [], "reviews": [], "coverage": {}}
        (self.out / "ledger.json").write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
        self.env = mock.patch.dict(os.environ, {"DT_OPENLOOP_DIR": str(self.out), "DT_NOW": NOW})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def run_cli(self, argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = ol.main(argv)
        return code, json.loads(buf.getvalue())


class Text(unittest.TestCase):
    def test_six_categories_have_a_row(self):
        for state in ol.STATES:
            with self.subTest(state=state):
                self.assertTrue(re.search(rf"^\| \*\*{state}\*\*", TEXT, re.M), state)
        for name in ("停了", "记录和事实对不上"):
            self.assertTrue(re.search(rf"^\| \*\*{name}\*\*", TEXT, re.M), name)

    def test_named_fields_exist_in_ledger(self):
        for field in ("generated_at", "id", "state", "stalled", "what", "owner", "evidence", "evidence_at", "next", "check_at",
                      "blocked", "done_when", "links", "disposition", "disposition_due", "carried", "since", "where", "text", "fact"):
            with self.subTest(field=field):
                self.assertIn(f"`{field}`", TEXT)
                self.assertRegex(SOURCE, rf"""["']{field}["']""")

    def test_named_commands_exist(self):
        for script, sub in (("openloop.py", "show"), ("openloop.py", "dispose"), ("openloop_ask.py", "find"),
                            ("autoloop_readonly.py", "fetch"), ("autoloop_readonly.py", "grant")):
            with self.subTest(script=script, sub=sub):
                self.assertRegex((SCRIPTS / script).read_text(encoding="utf-8"), rf"""(add_parser\(|choices=.*|== )["']{sub}["']""")
        self.assertIn("`O show --json`", TEXT)
        self.assertIn("openloop_ask.py find", TEXT)
        self.assertIn("autoloop_readonly.py grant --task", TEXT)

    def test_never_tells_hermes_to_scan_or_edit_ledger(self):
        for line in TEXT.splitlines():
            if "O scan" in line:
                self.assertRegex(line, "不要自己跑|不自己跑")
        self.assertIn("不直接改 `ledger.json`", TEXT)
        self.assertIn("不另发拍板请求", TEXT)

    def test_decision_module_and_changelog(self):
        self.assertIn('file_path="references/decision-request.md"', TEXT)
        self.assertTrue((SKILLS / "dt-shared-reference/references/decision-request.md").exists())
        self.assertIn("## 6. 「t-… 再跑一次」（续接）", (SKILLS / "autoloop/SKILL.md").read_text(encoding="utf-8"))
        version = re.search(r"^version: (\S+)", TEXT, re.M).group(1)
        self.assertIn(f"v{version}", (SKILLS / "openloop-dispose/CHANGELOG.md").read_text(encoding="utf-8"))


class Dispose(Base):
    def test_each_category_records_through_cli(self):
        before = (self.out / "ledger.json").read_bytes()
        ids = [r["id"] for r in ROWS] + [MISMATCH["id"]]
        for id_ in ids:
            with self.subTest(id=id_):
                values = dict(GOOD)
                if id_ == MISMATCH["id"]:
                    values.update(fact="记录写 PR #5 待合并，事实是已合并", next="dt-sandbox 下一个会话改 CURRENT 那一句",
                                  done_when="CURRENT 那一句改成已合并")
                if id_ == "pr:dt-sandbox#4":
                    values["blocked"] = "和主分支有冲突"
                if id_ == "session:local_fixture":
                    values.update(fact="交接过的老会话，同一件事已有新会话", next="等常浩定收不收", owner="常浩")
                code, out = self.run_cli(fill(template(), id_, **values))
                self.assertEqual((code, out["ok"]), (0, True), out)
                self.assertEqual(out["disposition"]["id"], id_)
        self.assertEqual((self.out / "ledger.json").read_bytes(), before)   # 技能不直接改账本：dispose 只追加处置文件
        lines = (self.out / "dispositions.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(l)["id"] for l in lines], ids)
        self.assertEqual({json.loads(l)["by"] for l in lines}, {"猛鬼兽"})

    def test_mismatch_cannot_be_written_as_done(self):
        code, out = self.run_cli(fill(template(), MISMATCH["id"], **{**GOOD, "next": "已完成，不用管了"}))
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertIn("不能写成已完成", out["why"])

    def test_missing_required_and_past_check_time_rejected(self):
        code, out = self.run_cli(fill(template(), "pr:dt-sandbox#1", **{**GOOD, "check_at": "2026-12-01T13:00"}))
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertIn("不晚于现在", out["why"])
        code, out = self.run_cli(fill(template(), "pr:dt-sandbox#9", **GOOD))
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertIn("账本里没有", out["why"])
        self.assertFalse((self.out / "dispositions.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
