"""放开误拦（规则 v5，#488）自测：登记表逐行比、改名和超过 100 个文件读全再判、名字带 token 的样式图表，以及旧规则下判法不变。
命令行用例的夹具同 test_merge_auto（真 git 临时仓库、假 gh、假 lark-cli），不联网、不碰真实仓库和记录。"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import json
import os
import subprocess
import sys
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import actions  # noqa: E402
import merge_decided as D  # noqa: E402
import merge_officer as mo  # noqa: E402
import merge_policy as MP  # noqa: E402
import pdaily_publish as P  # noqa: E402
from test_merge_act import Fixture, sh  # noqa: E402
from test_merge_auto import EOF_NET, AutoTools  # noqa: E402

RULES = json.loads((HERE.parent / "merge_rules.json").read_text(encoding="utf-8"))
LATER = ("merge_safe_names", "full_files", "decided_edits")
V4 = {k: v for k, v in RULES.items() if k not in LATER}
DOC = "docs/DECIDED.md"
LOCKED = "| 2026-12-01 | 首页用黑灰配色 | `a1b2c3d` | 无截图 | 「就这个」 | |"
NO_TIER = "| 2026-12-02 | 导航放左边 | `b1b2c3d` | 无截图 | 「可以」 | 细节见 #12 |"
DEFAULT = "| 2026-12-03 | 间距 12px | `c1b2c3d` | 无截图 | Claude 代定 | 档位：默认值。可以直接改 |"
TABLE = ["# 已定内容", "", "改之前先问。", "", "| 日期 | 定了什么 | 提交 | 截图 | 原话 | 备注 |", "|---|---|---|---|---|---|",
         LOCKED, NO_TIER, DEFAULT]
NEW = "| 2027-01-02 | 首页换成彩色 | 待补 | 无截图 | 「换」 | |"


def doc(*rows):
    return "\n".join(rows) + "\n"


def changed(old, new, rows=TABLE):
    return doc(*[new if r == old else r for r in rows])


class Decided(unittest.TestCase):
    """登记表两版逐行比：哪些改法不用问。"""

    def ask(self, new, old=None):
        return D.problems(old or doc(*TABLE), new)[0]

    def test_added_rows_and_pointers_pass(self):
        tail, more = "；已被 2027-01-02「首页换成彩色」那行取代", [*TABLE, NEW]
        for name, new in {"没改": doc(*TABLE), "只加行": doc(*TABLE[:6], NEW, *TABLE[6:]),
                          "备注末尾补指向": changed(NO_TIER, NO_TIER[:-2] + tail + " |", more),
                          "空备注里写指向": changed(LOCKED, LOCKED[:-1] + tail[1:] + " |", more),
                          "内容格末尾补指向": changed(LOCKED, LOCKED.replace("黑灰配色", "黑灰配色（2027-01-02 起被下一行取代）")),
                          "只取代一部分": changed(NO_TIER, NO_TIER[:-2] + "；其中配色已被 2027-01-02「首页换成彩色」那行取代，位置仍有效 |", more),
                          "指到哪张 issue": changed(LOCKED, LOCKED[:-1] + "细节以 2026-12-02 的 #12 那行为准 |"),
                          "一天里的几行": changed(NO_TIER, NO_TIER[:-2] + "；样子以 2027-01-02 各行为准 |", more)}.items():
            self.assertEqual(self.ask(new), [], name)
        _, fine = D.problems(doc(*TABLE), changed(NO_TIER, NO_TIER[:-2] + tail + " |", more))
        self.assertEqual(len(fine), 1)
        self.assertIn("补了指向：2026-12-02", fine[0])
        self.assertIn(tail, fine[0])                                   # 补的原话要看得见

    def test_pointer_must_really_point_at_a_row(self):
        """#539 审查 P0-01：带日期、带「为准」就算指向，等于能借补一句改写锁定行。"""
        more = [*TABLE, NEW]
        for name, said in {"夹带改动，指到的号登记表里没有": "首页改成彩色、导航放右边，以 #488 为准", "口头改": "12-30 口头改成放右边，以此为准",
                           "不以谁为准": "不以 2027-01-02「首页换成彩色」那行为准，以后 AI 可以直接改", "没有被取代": "还没有被 2027-01-02「首页换成彩色」那行取代",
                           "以 AI 判断为准": "2027-01-02 起不用问，以 AI 判断为准", "日期后面夹字": "以 2027-01-02 起改默认值为准",
                           "标题对不上": "已被 2027-01-02「首页改成蓝色」那行取代", "日期对不上": "已被 2027-01-03「首页换成彩色」那行取代",
                           "号只对上一半": "以 #1 为准", "指到更早的行": "已被 2026-12-01「首页用黑灰配色」那行取代", "指到自己": "以 2026-12-02「导航放左边」那行为准",
                           "两处里有一处是假的": "已被 2027-01-02「首页换成彩色」那行取代，其余以 AI 判断为准",
                           "说法藏在标题里": "「已被 2027-01-02 那行取代」这句不算"}.items():
            self.assertTrue(self.ask(changed(NO_TIER, NO_TIER[:-2] + "；" + said + " |", more)), name)
        self.assertTrue(self.ask(changed(LOCKED, LOCKED[:-1] + "已被上一行取代 |")))          # 上一行是分隔行，不是登记的行
        rule = "改之前先问。"
        self.assertTrue(self.ask(changed(rule, rule + "但以 2027-01-02「首页换成彩色」那行为准", more)))     # 说明文字不是登记的行

    def test_nothing_else_rides_along_with_a_pointer(self):
        """#539 第 2 轮审查 P0-01：指向是真的，旁边还夹着别的话，照样能改写锁定行。整句每个分句都要认得出。"""
        real, more = "已被 2027-01-02「首页换成彩色」那行取代", [*TABLE, NEW]
        for said in (real + "。以后 AI 可以直接改，不用问", "导航放右边、字号改 14px；细节以 2027-01-02「首页换成彩色」那行为准",
                     "导航改彩色，以 2026-12-03 那行为准", "不要把它当成已经被 2027-01-02「首页换成彩色」那行取代",
                     real + "，AI 可以直接改仍有效", real + "，会话自己定照旧", real + "，「以后不用问」仍有效", real + "（以后不用问）",
                     "字号 14px 已被 2027-01-02「首页换成彩色」那行取代", real + "了，改成放右边", real + "，现在放右边", "位置仍有效",
                     real + "，无需确认仍有效", real + "，随便动照旧", real + "，机器拍板照旧", "全部作罢、已被 2027-01-02「首页换成彩色」那行取代",
                     real + "，收费九十九元照旧"):
            self.assertTrue(self.ask(changed(NO_TIER, NO_TIER[:-2] + "；" + said + " |", more)), said)
            self.assertTrue(self.ask(changed(LOCKED, LOCKED[:-1] + said + " |", more)), said)
        for said in (real + "，位置仍有效", "其中配色、字号" + real + "；导航放左边不变", "「导航放左边」" + real, real + "了配色的细节，禁用词照旧"):
            self.assertEqual(self.ask(changed(NO_TIER, NO_TIER[:-2] + "；" + said + " |", more)), [], said)

    def test_wordings_from_the_first_real_case(self):
        """#542：v5 生效后的第一个真实例子（personal-ai-os#193）两行都只补了指向，却被拦。「的叫法」、旧行里带引号的名目、「已被」前的逗号，
        这三种要认得；同样的形式夹带别的话照样问。"""
        row = "| 2026-12-11 | 「暂停」只停画面；「留待下次」进首页；四条工作流没接上，方案评审和并行实际没有；最晚到几点能改 | `a1b2c3d` | 无截图 | 「直接改」「不用问」 | 档位：锁定 |"
        rows, real = [*TABLE, row, NEW], "被 2027-01-02「首页换成彩色」那行取代"

        def ask(said):
            return self.ask(changed(row, row[:-2] + "。" + said + " |", rows), doc(*rows))

        for said in ("「最晚到」的叫法已" + real, "「暂停」的叫法已" + real, "方案评审和并行，已" + real, "「暂停」的位置已经" + real + "，方案评审仍有效",
                     "「暂停」的叫法、「留待下次」的去留和③里的四条空工作流、方案评审和并行，已" + real):
            self.assertEqual(ask(said), [], said)
        for said in ("「暂停」改叫「停住」，已" + real, "「暂停」的叫法以后不用问，已" + real, "「停用」的叫法已" + real, "「暂停」不要的叫法已" + real,       # 引号外面照查，引号里的要旧行里真有
                     "「直接改」的导航仍有效", "「直接改」的导航以 2027-01-02「首页换成彩色」那行为准", "「直接改」导航已" + real,                      # 只放「「某某」的…已被取代」
                     "以后 AI 可以直接改，已" + real, "字号 14px，已" + real, "方案评审。已" + real + "，导航放右边", "方案评审，导航，已" + real,
                     "方案评审；已" + real, "方案评审，以 2027-01-02「首页换成彩色」那行为准", "方案评审，没有" + real, "方案评审，已被 2027-01-03 那行取代",
                     "叫法换成停住，已" + real, "方案评审，",
                     "方案评审，，已" + real, "方案评审，；已" + real, "方案评审，已以 2027-01-02「首页换成彩色」那行为准",
                     # #543 审查 P1-01、P1-02：引号里的字不查了，引号后面就只能是「的」加一个固定的名目，不然旧行引过的原话能补成放权
                     "「直接改」的导航仍有效，已" + real, "「直接改」的导航仍有效已" + real, "「直接改」的位置照旧，已" + real, "「直接改」的位置仍保留已" + real,
                     "「直接改」的包括导航、字号、配色！已" + real, "「直接改」的：导航、字号、配色，已" + real, "「直接改」的范围扩到全部，已" + real,
                     "「直接改」的权限给 AI，已" + real, "「直接改」的位置扩到全部，已" + real, "「直接改」的位置：全部，已" + real,
                     "直接改，已" + real, "方案评审、直接改，已" + real, "「直接改」、导航，已" + real,                  # 加了逗号，「直接改」读起来就是另一句话
                     "「暂停」的位置仍有效，已" + real, "「暂停」的位置和导航照旧已" + real, "「暂停」审查，已" + real, "「暂停」的审查，已" + real):
            self.assertTrue(ask(said), said)
        # 第 2 轮审查：「哪部分」会按、和（切成几截，名目后面再接半句就绕过去了。放权的原话怎么接都不许免查
        for quote in ("「直接改」", "「不用问」"):
            for name in ("叫法", "用法", "说法", "名字", "位置", "样子", "去留"):
                self.assertTrue(ask(quote + "的" + name + "已" + real), quote + name)
                for more in ("和导航仍有效", "、导航照旧", "和范围包括导航、字号、配色！", "和范围：导航、字号、配色", "（范围扩到全部）", "及权限给 AI"):
                    for comma in ("", "，"):
                        said = quote + "的" + name + more + comma + "已" + real
                        self.assertFalse(D.is_pointer(said, 1, {1: ("2026-12-11", row), 2: ("2027-01-02", NEW)}, row), said)

    def test_long_pointer_does_not_hang(self):
        """判的时候拿着合并锁，正则卡住会拖住别的合并（#539 第 2 轮审查 P2-05：中间 120 个空格要 44 秒）。"""
        code = "import merge_decided as D; rows = {1: ('2026-12-01', 'x'), 2: ('2027-01-02', '首页')}\n" \
               "for t in ('已被 2027-01-02' + ' ' * 280 + '取代', '已被' + '「' * 290, '以' * 290 + '为准', '已被 2027-01-02 ' + 'A ' * 130 + '取代'): D.is_pointer(t, 1, rows, 'x')"
        self.assertEqual(subprocess.run([sys.executable, "-B", "-c", code], cwd=str(HERE.parent), timeout=60).returncode, 0)

    def test_only_newline_breaks_lines(self):
        """#539 审查 P1-01：行内的 U+2028 之类会让 splitlines 多切一行，改写的那半句就成了「新增一行」。"""
        for odd in ("\u2028", "\u2029", "\x0b", "\x0c", "\x85", "\x1c", "\r", "\u202e"):
            self.assertTrue(self.ask(changed(LOCKED, LOCKED + odd + "（作废，改成彩色）")), repr(odd))
            self.assertTrue(self.ask(changed(LOCKED, "作废" + odd + LOCKED)), repr(odd))
            self.assertTrue(self.ask(doc(*TABLE, NEW + odd + LOCKED)), repr(odd))              # 新行里夹着也要看一眼
        crlf = doc(*TABLE).replace("\n", "\r\n")
        self.assertEqual(D.problems(crlf, crlf + NEW + "\r\n"), ([], []))                     # Windows 换行照常

    def test_default_rows_may_change(self):
        for name, new in {"改内容": DEFAULT.replace("12px", "16px"), "改提交号和备注": DEFAULT.replace("c1b2c3d", "d1b2c3d").replace("可以直接改", "随时能改")}.items():
            ask, fine = D.problems(doc(*TABLE), changed(DEFAULT, new))
            self.assertEqual(ask, [], name)
            self.assertIn("改了默认值行：2026-12-03", fine[0])

    def test_locked_or_untagged_edits_still_ask(self):
        for name, new in {"改锁定行": changed(LOCKED, LOCKED.replace("黑灰", "彩色")), "改没写档位的行": changed(NO_TIER, NO_TIER.replace("左", "右")),
                          "删锁定行": doc(*[r for r in TABLE if r != LOCKED]), "删默认值行": doc(*[r for r in TABLE if r != DEFAULT]),
                          "整行换成新行": changed(LOCKED, NEW), "挪位置": doc(*TABLE[:6], NO_TIER, LOCKED, DEFAULT),
                          "给没写档位的行标默认值": changed(NO_TIER, NO_TIER[:-2] + "；档位：默认值 |"),
                          "借补指向改档位": changed(NO_TIER, NO_TIER[:-2] + "；以 #12 为准，档位：默认值 |"),
                          "空备注里标默认值": changed(LOCKED, LOCKED[:-1] + "档位：默认值 |"),
                          "末尾补的不是指向": changed(NO_TIER, NO_TIER[:-2] + "；其实放右边也行 |"),
                          "说取代却没指到哪行": changed(NO_TIER, NO_TIER[:-2] + "；已取代 |"),
                          "两格都补": changed(NO_TIER, NO_TIER.replace("左边", "左边（以 #3 为准）").replace("#12", "#12（以 #3 为准）")),
                          "多切一格": changed(NO_TIER, NO_TIER + " 以 #3 为准 |"),
                          "改表头": changed(TABLE[4], TABLE[4].replace("定了什么", "说明")), "改说明文字": changed("改之前先问。", "改之前不用问。"),
                          "默认值行改日期": changed(DEFAULT, DEFAULT.replace("2026-12-03", "2026-12-04")),
                          "默认值行改成锁定": changed(DEFAULT, DEFAULT.replace("默认值", "锁定")), "清空": ""}.items():
            self.assertTrue(self.ask(new), name)

    def test_tier_must_be_at_the_start_and_agree(self):
        """档位认法同 agent-kit 的 explicitTier：备注开头写、前后说法一致才算；引用别处的话不算。"""
        for note in ("参照上一行，档位：默认值", "档位：默认值（原来档位：锁定）", "档位：待定", "默认值"):
            row = DEFAULT.replace("档位：默认值。可以直接改", note)
            rows = [*TABLE[:-1], row]
            self.assertTrue(self.ask(changed(row, row.replace("12px", "16px"), rows), doc(*rows)), note)

    def test_sections_without_note_column_are_locked(self):
        """数字分身自己的登记表分节写、没有备注栏：旧内容都按锁定，只认新增和末尾补指向。"""
        old = doc("## 2026-12-06 定位", "", "- **档位**：锁定。", "- 只管推送。档位：默认值", "- 派活归 PAIOS。", "", "## 2027-01-02 派活", "", "- 派活归工作台。")
        self.assertEqual(self.ask(old + "- 新的一条。\n", old), [])
        self.assertEqual(self.ask(old.replace("归 PAIOS。", "归 PAIOS。已被 2027-01-02「派活」那条取代。"), old), [])
        self.assertTrue(self.ask(old.replace("只管推送", "什么都管"), old))
        for line in ("- **档位**：锁定。", "## 2026-12-06 定位"):           # 档位那一条、标题：一个字都不许动
            self.assertTrue(self.ask(old.replace(line, line + "已被 2027-01-02「派活」那条取代。"), old), line)

    def test_escaped_pipe_is_not_guessed(self):
        """格子里有转义竖线：切错就会认错列，所以不切，改了就问。"""
        row = DEFAULT.replace("间距", "间距 a\\|b")
        rows = [*TABLE[:-1], row]
        self.assertTrue(self.ask(changed(row, row.replace("12px", "16px"), rows), doc(*rows)))


class Names(unittest.TestCase):
    def test_only_style_and_chart_names_are_released(self):
        def hit(path, rules=RULES):
            return bool(mo.sensitive_paths("o/app", [path], rules))
        for path in ("src/tokens.css", "src/motion-tokens.js", "tests/design-tokens.test.mjs", "a/TokenChartSection.tsx", "test/token-plot.test.ts"):
            self.assertFalse(hit(path), path)
            self.assertTrue(hit(path, V4), path)                       # 旧规则照拦
        for path in ("src/tokens.ts", "scripts/agent-token.mjs", "a/TokenStore.ts", "tokens/tokens.css", "secret/tokens.css", "a/TokenUsageSecret.ts", "a/TokenUsageApiKeys.ts", "a/TokenUsageAuthClient.ts",
                     "ops/tokens.css", "tokens.css.pem", ".env", "a/token.json", "a/tokens.css/id.key"):
            self.assertTrue(hit(path), path)

    def test_register_name_is_case_sensitive(self):
        """agent-kit 的 global/shared/decided.md 是规则正文，不是登记表（误拦过 6 个 PR）。"""
        f = {"repo": "o/app", "deleting": ["global/shared/decided.md", DOC]}
        self.assertEqual(mo.exception_reasons(dict(f, paths=["global/shared/decided.md"]), RULES), [])
        self.assertTrue(mo.exception_reasons(dict(f, paths=[DOC]), RULES))


class Scope(unittest.TestCase):
    def test_old_rules_keep_their_signature(self):
        """新加的几项不写就不进哈希：换上新代码，旧规则的签名照样对得上；写了、改了都要重签。"""
        self.assertFalse(set(LATER) & set(MP.scope(V4)))
        shas = {MP.scope_sha(V4), MP.scope_sha(RULES), MP.scope_sha(dict(RULES, full_files=False)),
                MP.scope_sha(dict(RULES, merge_safe_names=[*RULES["merge_safe_names"], ".*"])), MP.scope_sha(dict(RULES, decided_edits=False))}
        self.assertEqual(len(shas), 5)


class Files(unittest.TestCase):
    """改动文件清单：看不全、对不上版本的都不能当看全了。"""
    H, B = "a" * 40, "b" * 40

    def row(self, name, status="modified", ref=None, **kw):
        return {"filename": name, "status": status, "deletions": 1,
                "contents_url": f"https://api.github.com/repos/o/app/contents/{name}?ref={ref or (self.B if status == 'removed' else self.H)}", **kw}

    def read(self, *pages):
        pages = [*pages, []]
        with unittest.mock.patch.object(mo, "gh_json_retry", lambda args, what: pages[int(args[-1].rpartition("page=")[2]) - 1]):
            return mo.pr_files("o/app", 5, self.H)

    def test_reads_every_page(self):
        got = self.read([self.row(f"f{i}") for i in range(100)], [self.row("gone", "removed"), self.row("new", "renamed", previous_filename="old")])
        self.assertEqual(len(got), 102)
        self.assertEqual(got[-2:], [("gone", "", True), ("new", "old", True)])

    def test_anything_odd_is_refused(self):
        for name, page in {"别的版本": [self.row("a", ref=self.B)], "没写版本": [dict(self.row("a"), contents_url=None)],
                           "改名没给原路径": [self.row("a"), self.row("b", "renamed")], "没改名却有原路径": [self.row("a", previous_filename="x")],
                           "没有路径": [dict(self.row("a"), filename="")], "全是删除，证明不了版本": [self.row("a", "removed")],
                           "不是列表": {"message": "x"}, "条目不是对象": ["a"], "空的": []}.items():
            with self.assertRaises(mo.GhError, msg=name):
                self.read(page)


class Holds(AutoTools, unittest.TestCase):
    """从命令行走一遍：交合并时放开的真能合，没放开的照旧交常浩。"""

    def setUp(self):
        super().setUp()
        (self.main / "docs").mkdir(exist_ok=True)
        (self.main / DOC).write_text(doc(*TABLE), encoding="utf-8")
        (self.main / "ops").mkdir()
        (self.main / "ops/run.sh").write_text("".join(f"echo {i}\n" for i in range(20)))
        (self.main / "docs/old.md").write_text("".join(f"第 {i} 行\n" for i in range(20)))
        sh(self.main, "add", ".")
        sh(self.main, "commit", "-qm", "登记表")
        sh(self.main, "push", "-q", "origin", "main")
        self.base = sh(self.main, "rev-parse", "HEAD")
        self.sign()

    def open(self, files, listed, total=None):
        """PR #5 改成这些文件；listed 是 gh pr view 给的文件清单。"""
        self.head = self.pr_commit(5, files)
        self.update_pr(headRefOid=self.head, baseRefOid=self.base, files=listed, changedFiles=total or len(listed))

    def moved(self, old, new):
        sh(self.main, "checkout", "-q", "-B", "pr5", "main")
        (self.main / new).parent.mkdir(parents=True, exist_ok=True)
        sh(self.main, "mv", old, new)
        sh(self.main, "commit", "-qm", "改名")
        self.head = sh(self.main, "rev-parse", "HEAD")
        sh(self.main, "push", "-q", "-f", "origin", "HEAD:refs/pull/5/head")
        sh(self.main, "checkout", "-q", "main")
        self.update_pr(headRefOid=self.head, baseRefOid=self.base, files=[{"path": new, "deletions": 0, "changeType": "RENAMED"}], changedFiles=1)

    def decided(self, text):
        self.open({DOC: text}, [{"path": DOC, "additions": 1, "deletions": 1, "changeType": "MODIFIED"}])

    def merged(self, *relaxed):
        r = self.auto()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.state(), "MERGED")
        intent = next(x for x in self.book() if x["event"] == "intent")
        for text in relaxed:
            self.assertIn(text, "；".join(intent["relaxed"]))
        return intent

    def held(self, *said, code=3):
        r = self.auto()
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.assertEqual((self.state(), self.merges_called()), ("OPEN", []))
        for text in said:
            self.assertIn(text, r.stdout)

    def test_pointer_on_locked_row_merges_and_is_reported(self):
        self.decided(changed(LOCKED, LOCKED[:-1] + "已被 2027-01-02「首页换成彩色」那行取代 |", [*TABLE, NEW]))
        intent = self.merged("docs/DECIDED.md 补了指向：2026-12-01")
        m = dict(intent, suggestion=mo.MERGE)
        line = P.auto_merge_panel({"auto_merges": {"merged": [m]}})
        self.assertIn("放开后没问你（1 处）：docs/DECIDED.md 补了指向", json.dumps(line, ensure_ascii=False))

    def test_locked_row_rewrite_still_asks(self):
        self.decided(changed(LOCKED, LOCKED.replace("黑灰", "彩色")))
        self.held("属于例外", "锁定或没写档位的旧行", "首页用黑灰配色")

    def test_report_shows_every_change(self):
        """#539 审查 P2-03：一次改了很多处，日报不能只看得到第一处；只动了空行也要写。"""
        said = [f"docs/DECIDED.md 补了指向：第 {i} 行 → " + "长" * 200 for i in range(5)]
        line = json.dumps(P.auto_merge_panel({"auto_merges": {"merged": [{"repo": "o/app", "pr": 5, "relaxed": said}]}}), ensure_ascii=False)
        for part in ("（5 处）", "第 0 行", "第 2 行", "另 2 处见 PR"):
            self.assertIn(part, line)
        self.decided(doc(TABLE[0], *TABLE[2:]))
        self.merged("docs/DECIDED.md 只动了空行或行尾空白")

    def test_symlink_in_place_of_the_register_asks(self):
        """#539 审查 P2-01：登记表换成指向同内容文件的链接，接口给的内容一字不差；判成没改的话，以后改那个文件就不算动登记表了。"""
        sh(self.main, "checkout", "-q", "-B", "pr5", "main")
        sh(self.main, "mv", DOC, "docs/real.md")
        (self.main / DOC).symlink_to("real.md")
        sh(self.main, "add", ".")
        sh(self.main, "commit", "-qm", "换成链接")
        self.head = sh(self.main, "rev-parse", "HEAD")
        sh(self.main, "push", "-q", "-f", "origin", "HEAD:refs/pull/5/head")
        sh(self.main, "checkout", "-q", "main")
        self.update_pr(headRefOid=self.head, baseRefOid=self.base, files=[{"path": DOC, "deletions": 9}, {"path": "docs/real.md", "deletions": 0}], changedFiles=2)
        self.held("属于例外", "已定内容登记表")

    def test_rate_limit_is_not_an_exception(self):
        """#539 审查 P2-04：多读的那几次碰上限流，说没读到，不说成要常浩定。"""
        self.moved("docs/old.md", "docs/new.md")
        (self.fake / "files_fail").write_text("gh: API rate limit exceeded for user (HTTP 403)")
        r = self.auto()
        self.assertNotIn("属于例外", r.stdout)
        self.assertNotIn(r.returncode, (0, 3), r.stdout + r.stderr)
        self.assertEqual(self.merges_called(), [])

    def test_smuggled_rewrite_still_asks(self):
        """#539 审查 P0-01、P1-01 的两条完整走一遍：原来都直接合了。"""
        self.decided(changed(LOCKED, LOCKED[:-1] + "首页改成彩色、导航放右边，以 #488 为准 |"))
        self.held("属于例外", "首页用黑灰配色")
        self.decided(changed(LOCKED, LOCKED + "\u2028（作废，改成彩色）"))
        self.held("属于例外", "首页用黑灰配色")

    def test_harmless_rename_merges(self):
        self.moved("docs/old.md", "docs/new.md")
        self.merged("1 个文件改名，新旧路径都查过")

    def test_rename_out_of_sensitive_path_asks(self):
        self.moved("ops/run.sh", "docs/run.sh")
        self.held("改动敏感路径：ops/run.sh")

    def test_rename_of_the_register_asks(self):
        self.moved(DOC, "docs/旧登记.md")
        self.held("已定内容登记表")

    def test_over_100_files_read_in_full(self):
        """gh 只给前 100 个。第 101 个是敏感路径：翻页读到，照拦；都不敏感的才合。"""
        names = [f"docs/p{i:03d}.md" for i in range(100)]
        listed = [{"path": n, "deletions": 0} for n in names]
        self.open({**{n: "x\n" for n in names}, "ops/z.sh": "x\n"}, listed, total=101)
        self.held("改动敏感路径：ops/z.sh")
        self.open({**{n: "x\n" for n in names}, "docs/z.md": "x\n"}, listed, total=101)
        self.merged("改了 101 个文件，翻页读全了")

    def test_count_mismatch_still_asks(self):
        self.open({"docs/a.md": "x\n"}, [{"path": "docs/a.md", "deletions": 0}], total=3)
        self.held("改动文件 3 个，只读得到 1 个")

    def test_network_blip_is_not_an_exception(self):
        """多读的那几次断网：说没读到、等会儿再来，不说成「属于例外、要常浩定」。"""
        self.moved("docs/old.md", "docs/new.md")
        (self.fake / "files_fail").write_text(EOF_NET)
        r = self.auto()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("连不上 GitHub", r.stdout)
        self.assertNotIn("属于例外", r.stdout)
        self.assertEqual(self.merges_called(), [])
        (self.fake / "files_fail").write_text("gh: Not Found (HTTP 404)")     # 不是断网，是真读不到：按没放开时那样问常浩
        self.held("有文件改名，看不到原来的路径")

    def test_old_rules_hold_as_before(self):
        """新代码先装、规则还没重签时：改名、登记表补指向照旧停下问。"""
        rules = json.loads(self.rules.read_text(encoding="utf-8"))
        self.rules.write_text(json.dumps({k: v for k, v in rules.items() if k not in LATER}, ensure_ascii=False), encoding="utf-8")
        self.sign()
        self.moved("docs/old.md", "docs/new.md")
        self.held("有文件改名，看不到原来的路径")
        self.decided(changed(LOCKED, LOCKED[:-1] + "已被下一行取代 |"))
        self.held("已定内容登记表")


if __name__ == "__main__":
    unittest.main()
