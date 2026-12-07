"""隔离自测：五要素任务说明的核对（task_brief.py，#358，docs/技能架构.md 第 9 节 5b-1）。

单元部分只调函数；派单部分用 dispatch_harness.py 在临时目录里以真实子进程跑 dispatch.py new，不碰 ~/.hermes、真实工单。
新底座 propose 的拦截在 test_autoloop_grants.Approval 里（要那边的中台夹具）。
"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import sys
import time
import unicodedata
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import task_brief as B  # noqa: E402
from test_dispatch_lock import Base as DispatchBase  # noqa: E402

FULL = "目标：给 README 加一节\n交付物：README.md 里新的一节\n验收：PR 里只有 README.md\n边界：只改 README.md\n交给谁：Claude\n"


class Fields(unittest.TestCase):
    def test_full_brief_has_nothing_missing(self):
        self.assertEqual(B.missing(FULL), [])
        self.assertEqual(B.problems(FULL, worker=True), [])

    def test_accepted_spellings(self):
        texts = {
            "半角冒号": FULL.replace("：", ": "),
            "列表加粗（pdaily_act）": "\n".join(f"- **{x.split('：')[0]}**：{x.split('：')[1]}" for x in FULL.splitlines()),
            "标题行": "\n".join("# " + x for x in FULL.splitlines()),
            "二级标题下一行": "\n\n".join(f"## {x.split('：')[0]}\n{x.split('：')[1]}" for x in FULL.splitlines()),
            "旧车间别名": FULL.replace("验收：", "验收标准：").replace("边界：", "范围："),
        }
        for name, text in texts.items():
            with self.subTest(name):
                self.assertEqual(B.missing(text), [], text)

    def test_missing_and_empty_items_are_named_in_fixed_order(self):
        self.assertEqual(B.missing(""), list(B.FIELDS))
        self.assertEqual(B.missing(None), list(B.FIELDS))
        self.assertEqual(B.missing(FULL.replace("交给谁：Claude", "交给谁：")), ["交给谁"])
        self.assertEqual(B.missing(FULL.replace("交付物：README.md 里新的一节\n", "").replace("边界：只改 README.md\n", "")),
                         ["交付物", "边界"])
        self.assertEqual(B.missing("## 目标\n## 交付物\nx"), ["目标", "验收", "边界", "交给谁"])   # 标题下紧跟标题算空

    def test_heading_followed_by_another_item_is_empty(self):
        """#405 审查 P1-01：「## 目标」下面紧跟着另一项（不管哪种写法），目标算空，不拿下一项冒充。"""
        rest = FULL.split("\n", 1)[1]
        for nxt in ("- **交付物**：README.md", "**交付物**", "交付物", "验收：PR 只有 README.md", "# 交付物：README.md", "## 交付物"):
            with self.subTest(nxt):
                self.assertEqual(B.missing(f"## 目标\n\n{nxt}\n\n{rest}"), ["目标"])
        self.assertEqual(B.missing(f"## 目标\n\n改 README，补一节测试说明\n\n{rest}"), [])   # 标题下一行写正文照旧算数
        self.assertEqual(B.missing("## 目标\n交付物是 README 里新的一节\n" + rest), [])          # 正文里提到某项的名字不算另一项

    def test_names_must_start_the_line(self):
        """正文里顺口提到「目标：」不算写了这一项。"""
        self.assertEqual(B.missing("说明：我们的目标：改 README\n" + FULL.split("\n", 1)[1]), ["目标"])

    def test_first_value_wins_and_aliases_merge(self):
        self.assertEqual(B.fields(FULL + "目标：后来又写一遍")["目标"], "给 README 加一节")
        self.assertEqual(B.fields("范围：只改 README.md")["边界"], "只改 README.md")

    def test_problems_text_names_what_is_missing(self):
        (msg,) = B.problems("目标：x")
        self.assertIn("任务说明缺交付物、验收、边界、交给谁", msg)


class Leaks(unittest.TestCase):
    def test_restricted_text_only_checked_for_worker(self):
        key = "sk-" + "Ab1_" * 6
        for extra, why in ((f"\n令牌 {key}", "疑似密钥"), ("\n-----BEGIN OPENSSH PRIVATE KEY-----", "疑似密钥"),
                           ("\n见 /Users/nat/Documents/Obsidian Vault/a.md", "Vault"), ("\nsensitivity: 受限", "sensitivity")):
            with self.subTest(why=why):
                self.assertEqual(B.problems(FULL + extra), [])                 # 旧车间（主账号）不核
                (msg,) = B.problems(FULL + extra, worker=True)
                self.assertIn(why, msg)
                self.assertNotIn(key, msg)

    def test_sensitivity_marker_with_list_or_bold_prefix(self):
        for line in ("- sensitivity: 受限", "**sensitivity**: restricted", "> sensitivity：受限", "sensitivity: 受限",
                     "ｓｅｎｓｉｔｉｖｉｔｙ: 受限", "见 Ｏｂｓｉｄｉａｎ Ｖａｕｌｔ/a.md", "见 Obsidian\u200b Vault/a.md",   # 第 4 轮：全角、零宽
                     "sensi\ufe0ftivity: 受限", "见 Obsidian\ufe0f Vault/a.md", "见 Obsidian\u3164Vault/a.md",          # 第 5 轮：变体选择符、韩文填充字
                     "sensi\u034ftivity: 受限",
                     # 第 6 轮：高棉文填充字（本身归 Mn，要先换空格）、盲文空白、零宽夹在中间删掉后两词连在一起
                     "见 Obsidian\u17b4Vault/a.md", "见 Obsidian\u17b5Vault/a.md", "见 Obsidian\u2800Vault/a.md", "见 Obsidian\u200bVault/a.md"):
            with self.subTest(line):
                self.assertEqual(len(B.leaks(FULL + "\n" + line)), 1)

    def test_default_ignorable_code_points_cannot_hide_markers(self):
        """#405 第 7 轮 P2-01：Default_Ignorable_Code_Point 里归 Cn 的未分配码位（U+2065、U+FFF0–FFF8、U+E0000 起）原来不删。"""
        for cp in (0x2065, 0xFFF0, 0xFFF8, 0xE0000, 0xE0002, 0xE001F, 0xE0080, 0xE0FFF, 0x180F, 0x1BCA0, 0x1D173):
            c = chr(cp)
            for line in (f"sensi{c}tivity: restricted", f"见 Obsidian{c}Vault/a.md", f"见 Obsidian{c} Vault/a.md"):
                with self.subTest(cp=hex(cp), line=line):
                    self.assertEqual(len(B.leaks(FULL + "\n" + line)), 1)
        # 第 8～10 轮：Unicode 14 起新加的组合符号（U+11F42 KAWI CONJOINER 归 Mn），系统自带的 3.9 还不认得、归 Cn，照固定表删
        for line in ("sensi\U00011f42tivity: restricted", "见 Obsidian\U00011f42 Vault/a.md"):
            with self.subTest(line=line):
                self.assertEqual(len(B.leaks(FULL + "\n" + line)), 1)
        for a, b in B._IGNORABLE:                    # 表里每一个都删得掉
            for cp in range(a, b + 1):
                self.assertEqual(B._plain(f"x_{chr(cp)}_y").replace(" ", ""), "x__y", hex(cp))   # 前后用 _：字母会和组合符号合成带调字母（ì）；填充字换成空格

    def test_new_letters_are_kept_new_marks_are_dropped(self):
        """#405 第 9 轮 P2-01：Unicode 14 起新加的真文字（U+1E4D0 那格蒙达文字母，3.9 里是 Cn）不删：
        「Claude<字母>」不是固定写法，「sensi<字母>tivity」不是 sensitivity；固定表 _MARKS 里的照删（含 3.9 不认得的 U+11F42）。"""
        letter = "\U0001e4d0"
        self.assertEqual(B.who_of(f"Claude{letter}"), (False, None))
        self.assertEqual(B.leaks(FULL + f"\nsensi{letter}tivity: restricted"), [])
        self.assertEqual(B.who_of("Clau\U00011f42de"), (True, "claude"))
        for a, b in B._MARKS:
            for cp in range(a, b + 1):
                self.assertEqual(B._plain(f"x_{chr(cp)}_y").replace(" ", ""), "x__y", hex(cp))   # 前后用 _：字母会和组合符号合成带调字母（ì）；填充字换成空格

    def test_classification_is_frozen_not_runtime(self):
        """#405 第 10 轮 P2-01：哪些字删、哪些折，只看固定表和 Unicode 3.2 的 NFKC，不问运行时的 unicodedata。
        Unicode 17 新加的组合符号 U+1ACF 不在表里：在哪个 Python 上都原样留着（以后的 Python 认得它是 Mn 也一样）。"""
        self.assertNotEqual(B._plain("Clau\u1acfde"), "Claude")
        self.assertEqual(B.who_of("Clau\u1acfde"), (False, None))
        # 兼容写法的折叠也定死在 Unicode 3.2：Unicode 16 新加的空心拉丁字母（U+1CCD6 起），3.14 的 NFKC 会折成 CLAUDE、3.9 不认得；
        # 两边都按 3.2 不折，结果一样（不认作 Claude）
        outlined = "".join(chr(0x1CCD6 + ord(ch) - ord("A")) for ch in "CLAUDE")
        self.assertEqual(B._plain(outlined), outlined)
        self.assertEqual(B.who_of(outlined), (False, None))
        real = unicodedata.category
        try:                                         # 假装运行时把什么都当成 Mn：结果不能变
            unicodedata.category = lambda c: "Mn"
            self.assertNotEqual(B._plain("Clau\u1acfde"), "Claude")
            self.assertEqual(B._plain("Claude"), "Claude")
        finally:
            unicodedata.category = real

    def test_marks_table_matches_unicode_16(self):
        """_MARKS 和运行时的 Unicode 数据对得上：16.0 里正好等于全部 Cf / Mn / Me；系统 3.9（13.0）里，
        表外的 Cf / Mn / Me 只有之后改归 Mc 的两个（U+1734、U+1171E），表里多出来的都是 3.9 还不认得的（Cn）。"""
        table = {cp for a, b in B._MARKS for cp in range(a, b + 1)}
        runtime = {cp for cp in range(0x110000) if unicodedata.category(chr(cp)) in ("Cf", "Mn", "Me")}
        if unicodedata.unidata_version == "16.0.0":
            self.assertEqual(table, runtime)
        elif unicodedata.unidata_version == "13.0.0":
            self.assertEqual(runtime - table, {0x1734, 0x1171E})
            self.assertEqual({unicodedata.category(chr(cp)) for cp in table - runtime}, {"Cn"})
        else:
            self.skipTest(f"只核 Unicode 13.0、16.0，运行时是 {unicodedata.unidata_version}")
        self.assertEqual(B._MARKS, tuple(sorted(B._MARKS)))   # 二分查找要按起点排好、不重叠
        self.assertTrue(all(B._MARKS[i][1] < B._MARKS[i + 1][0] for i in range(len(B._MARKS) - 1)))

    def test_joined_or_split_obsidian_vault_is_not_a_path(self):
        """#405 第 7 轮 P3-02：本来就连着写的 ObsidianVault（类名、示例）、跨行的两个词不算 Vault 路径。"""
        for line in ("文档中使用 ObsidianVault 作为示例类名", "class ObsidianVaultReader:", "obsidianvault", "Obsidian\nVault",
                     # 第 8 轮：看得见的组合符号（圆圈、斜线）、新版本的组合符号不当空格，不把连着写的拆开
                     "文档中使用 Obsidian\u20ddVault 作为示例类名", "Obsidian\u0338Vault", "Obsidian\U00011f42Vault"):
            with self.subTest(line=line):
                self.assertEqual(B.leaks(FULL + "\n" + line), [])

    def test_executor_must_match_who(self):
        """#405 审查 P2-01：「交给谁」只点名一家时要和实际派的一致；两家都写或都没写不判。"""
        self.assertEqual(B.problems(FULL, executor="claude"), [])
        (msg,) = B.problems(FULL, executor="codex")
        self.assertEqual(msg, "任务说明写交给 Claude，实际要派给 Codex")
        for who in ("Claude 或 Codex", "跟随默认执行方", "CLAUDE CODE"):
            with self.subTest(who):
                text = FULL.replace("交给谁：Claude", f"交给谁：{who}")
                self.assertEqual(B.problems(text, executor="claude"), [])
        self.assertEqual(B.problems(FULL.replace("交给谁：Claude", "交给谁：Codex"), executor="codex"), [])
        self.assertIsNone(B.mismatch(FULL, None))

    def test_who_only_takes_fixed_forms(self):
        """#405 第 3 轮 P2-01：「交给谁」只认固定写法；否定、未定、先后顺序、两家并列一律不认，不再猜自由文本。"""
        ok = (("Claude", "claude"), ("claude code", "claude"), ("Codex", "codex"), ("Claude 或 Codex", None),
              ("跟随默认执行方", None), ("车间默认执行方。", None), ("按派单参数里的执行方", None), ("Claude（常浩点名）", "claude"),
              ("Codex (日报推荐)", "codex"), ("Claude。", "claude"),
              # 第 4 轮：全角写的固定写法、全角括号里的普通说明照样认
              ("Ｃｌａｕｄｅ", "claude"), ("Ｃｏｄｅｘ（常浩点名）", "codex"),
              # 第 5 轮：括号说明只许中文、数字、空格、常见标点；NFKC 兼容写法的固定写法本身照认（同一个名字，见 task-brief.md 第 2 节）
              ("Claude（11-27 私聊，常浩说的）", "claude"), ("Codex（日报 ② 推荐）", "codex"), ("Ⓒⓛⓐⓤⓓⓔ", "claude"),
              ("Claude（#405 返修）", "claude"))   # 第 6 轮：括号里可以写 # 号
        for who, want in ok:
            with self.subTest(who=who):
                self.assertEqual(B.who_of(who), (True, want))
        bad = ("不要 Claude，给 Codex", "不要用 Claude", "不要给 Claude", "不让 Claude", "不要 Claude 或 Codex",
               "Claude 或 Codex 都不行", "Claude / Codex 不确定", "Claude 和 Codex，先后顺序随便", "非常适合 Claude",
               "Claude（不是 Codex）", "随便", "Claude Codex", "Claude？",
               # 第 4 轮：括号里的执行方用全角大写、全角小写、半全角混写、夹零宽字符
               "Claude（ＣＯＤＥＸ）", "Claude（ｃｏｄｅｘ）", "Claude（Ｃodｅx）", "Claude (Co\u200bdex)", "Codex（ｃｌａｕｄｅ 也行）",
               # 第 5 轮：变体选择符、组合字素连接符、韩文填充字、Markdown 符号、西里尔形近字；括号里有任何字母都不认
               "Claude（Co\ufe0fdex）", "Claude（Co\u034fdex）", "Claude（C\u3164odex）", "Claude（Co**dex**）", "Claude（C\u043edex）",
               "Claude（PR 405 返修）", "Clau\u3164de",
               # 第 6 轮：高棉文填充字、盲文空白看着是空格，名字中间夹了就不是固定写法
               "Clau\u17b4de", "Clau\u17b5de", "Clau\u2800de", "Claude（C\u2800odex）",
               # 第 7 轮：未分配的默认不可见码位删掉后括号里就是字母
               "Claude（C\u2065odex）", "Claude（Co\U000e0001dex）")
        for who in bad:
            with self.subTest(who=who):
                self.assertEqual(B.who_of(who), (False, None))
                for executor in ("claude", "codex"):
                    msg = B.mismatch(FULL.replace("交给谁：Claude", f"交给谁：{who}"), executor)
                    self.assertIn("交给谁只能写", msg)

    def test_named_worker_must_be_the_executor(self):
        cases = (("Claude", "claude", None), ("Claude", "codex", "任务说明写交给 Claude，实际要派给 Codex"),
                 ("Codex（常浩点名）", "claude", "任务说明写交给 Codex，实际要派给 Claude"),
                 ("Claude 或 Codex", "codex", None), ("跟随默认执行方", "claude", None))
        for who, executor, want in cases:
            with self.subTest(who=who, executor=executor):
                self.assertEqual(B.mismatch(FULL.replace("交给谁：Claude", f"交给谁：{who}"), executor), want)
        self.assertIsNone(B.mismatch(FULL.replace("交给谁：Claude\n", ""), "claude"))   # 缺这一项归 missing 报
        self.assertIsNone(B.mismatch(FULL, "gpt"))

    def test_ordinary_words_are_not_flagged(self):
        """task-brief、ghp 开头的短词、正文里的 sensitivity 都不算。"""
        text = FULL + "\n参考 references/task-brief.md；讨论 sensitivity 分级怎么写；ghp_short"
        self.assertEqual(B.leaks(text), [])


class DispatchNew(DispatchBase):
    """真实 dispatch.py new：缺要素不开单、说缺哪项；补齐照常开单。"""

    def test_missing_parts_refuse_without_order(self):
        self.task.write_text("# 目标：隔离测试\n验收：能开单\n", encoding="utf-8")
        code, out = self.run_cmd("new", "--project", "fixture", "--tool", "claude", "--mode", "read", "--task-file", str(self.task))
        self.assertNotEqual(code, 0, out)
        self.assertIn("任务说明缺交付物、边界、交给谁", out.get("msg", ""), out)
        self.assertEqual(list(self.ledger.glob("D*/order.json")), [])

    def test_unreadable_task_file_refuses(self):
        code, out = self.run_cmd("new", "--project", "fixture", "--tool", "claude", "--mode", "read",
                                 "--task-file", str(self.root / "nope.md"))
        self.assertNotEqual(code, 0, out)
        self.assertIn("任务文件读不了", out.get("msg", ""), out)

    def test_full_brief_opens_order(self):
        self.assertTrue(self.new())

    def test_who_must_match_the_tool(self):
        self.task.write_text(FULL.replace("交给谁：Claude", "交给谁：Codex"), encoding="utf-8")
        code, out = self.run_cmd("new", "--project", "fixture", "--tool", "claude", "--mode", "read", "--task-file", str(self.task))
        self.assertNotEqual(code, 0, out)
        self.assertIn("任务说明写交给 Codex，实际要派给 Claude", out.get("msg", ""), out)
        self.assertEqual(list(self.ledger.glob("D*/order.json")), [])

    def test_order_gets_the_text_that_was_checked(self):
        """#405 审查 P1-03：核完之后源文件被改掉，交给车间的仍是核过的那份；权限位照源文件带上（原来 shutil.copy 也这样）。"""
        self.task.write_text(FULL, encoding="utf-8")
        self.task.chmod(0o600)
        mark, release = self.root / "checked", self.root / "release"
        p = self.spawn("new", "--project", "fixture", "--tool", "claude", "--mode", "read", "--task-file", str(self.task),
                       H_PRELOCK_MARK=mark, H_PRELOCK_RELEASE=release)   # 读完、核完，拿派单锁之前留记号、等放行
        try:
            deadline = time.monotonic() + 60
            while not mark.exists():                 # 按握手排先后，不靠睡眠（12-01 全量在负载高时，睡 1 秒不够读完）
                self.assertIsNone(p.poll(), "派单进程没走到拿锁之前就退出了")
                self.assertLess(time.monotonic(), deadline, "派单进程一直没走到拿锁之前")
                time.sleep(0.01)
            self.task.write_text("目标：被换掉的内容\n", encoding="utf-8")   # 这时已经核完：把源文件换掉
            release.touch()
            code, out = self.result(p)
        finally:
            try:
                release.touch()                      # 哪一步失败都先放行，再回收子进程（#405 第 5、6 轮 P3-01）
            finally:
                self.reap(p)                         # 放行文件写不成也照样回收（第 7 轮 P3-01）
        self.assertEqual(code, 0, out)
        saved = self.ledger / out["order"]["no"] / "task.md"
        self.assertEqual(saved.read_text(encoding="utf-8"), FULL)
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
