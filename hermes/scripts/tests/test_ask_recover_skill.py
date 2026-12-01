# -*- coding: utf-8 -*-
"""被追问处理技能（5b-3，#360，hermes/skills/ask-recover/SKILL.md）的核对。

技能只能用现成的确定性入口（docs/技能架构.md 第 9 节）：
  1. 技能点名的脚本子命令、选项真有；原因表和 openloop_ask.CAUSES、CAUSE_FITS 一字不差；
  2. 读拍板请求模块、接账本处置技能、续接写给常浩；不把问进度当授权；不另起新任务；
  3. 规程 HERMES.md 第 1 节指到这个技能，第 12、26 行按常浩 12-01 定的改了。
「断在哪、为什么没早发现」判得对不对是模型做的，要装上后人为造一件中断的事、由常浩追问来验。
"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import re
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
SKILLS = SCRIPTS.parent / "skills"
sys.path.insert(0, str(SCRIPTS))
import openloop_ask as oa  # noqa: E402

TEXT = (SKILLS / "ask-recover/SKILL.md").read_text(encoding="utf-8")
RULES = (SCRIPTS.parent / "workspace/HERMES.md").read_text(encoding="utf-8")


class Skill(unittest.TestCase):
    def test_named_commands_and_options_exist(self):
        for script, sub in (("openloop_ask.py", "find"), ("openloop_ask.py", "record"), ("openloop.py", "show"),
                            ("openloop.py", "dispose"), ("autoloop_readonly.py", "fetch"), ("autoloop_readonly.py", "grant")):
            with self.subTest(script=script, sub=sub):
                self.assertRegex((SCRIPTS / script).read_text(encoding="utf-8"), rf"""(add_parser\(|choices=.*|== )["']{sub}["']""")
        src = (SCRIPTS / "openloop_ask.py").read_text(encoding="utf-8")
        for opt in ("--question", "--id", "--pr", "--text", "--cause", "--dry-run"):
            with self.subTest(opt=opt):
                self.assertIn(opt, TEXT)
                self.assertIn(f'"{opt}"', src)
        self.assertIn("`Q find <关键词>`", TEXT)
        self.assertIn("`O show --json`", TEXT)
        self.assertIn("O dispose --id <编号>", TEXT)

    def test_cause_table_matches_script(self):
        rows = [r for r in re.findall(r"^\| `([^`]+)` \| ([^|]+) \|", TEXT, re.M) if r[0] != "--cause"]
        self.assertEqual([c for c, _ in rows], list(oa.CAUSES))
        names = {"漏收": "漏收", "追问": "追问", "已报过": "已报过", "都可以": None}
        for cause, fits in rows:
            want = oa.CAUSE_FITS[cause]
            self.assertEqual(tuple(oa.VERDICTS) if names[fits.strip()] is None else (names[fits.strip()],), tuple(want), cause)

    def test_links_and_limits(self):
        self.assertIn('file_path="references/decision-request.md"', TEXT)
        self.assertTrue((SKILLS / "dt-shared-reference/references/decision-request.md").exists())
        self.assertIn("`openloop-dispose` 技能第 5 节", TEXT)
        self.assertIn("## 5. 记处置", (SKILLS / "openloop-dispose/SKILL.md").read_text(encoding="utf-8"))
        self.assertIn("`autoloop` 技能第 6 节", TEXT)
        self.assertIn("## 6. 「t-… 再跑一次」（续接）", (SKILLS / "autoloop/SKILL.md").read_text(encoding="utf-8"))
        self.assertIn("**都不是授权**", TEXT)
        self.assertIn("**不另起一件新任务代替原来那件**", TEXT)
        version = re.search(r"^version: (\S+)", TEXT, re.M).group(1)
        self.assertIn(f"v{version}", (SKILLS / "ask-recover/CHANGELOG.md").read_text(encoding="utf-8"))

    def test_rules_file_points_here_and_carries_12_01_changes(self):
        # 第 1 节改成按本技能办：常浩 12-01 回改动确认「改」（原规程是他 11-22 定的「被问进度先查账本、记一笔」）
        self.assertIn("被问进度按 `ask-recover` 技能办", RULES)
        self.assertIn("被追问不等于授权", RULES)
        self.assertIn("技能还没装上时照旧", RULES)
        self.assertIn("docs/个人AI底层架构总纲-v2.3.md", RULES)
        self.assertNotIn("唯一总纲为", RULES)
        self.assertIn("在卡上点「批准派单」才签凭证", RULES)
        self.assertNotIn("派单 <确认码>", RULES)


if __name__ == "__main__":
    unittest.main()
