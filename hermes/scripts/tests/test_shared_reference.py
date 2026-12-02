"""共享参考库技能 dt-shared-reference（#359，docs/技能架构.md 第 4 节、第 9 节 5b-2）的静态核对。

参考库是给别的技能按文件读的说明文字，模型怎么用它这里测不到（要装上后用 hermes chat 跑案例）。
这里只核文字和仓库对不对得上：
  1. 文件齐，技能头写对，SKILL.md 模块表列的文件都在、references/ 下的文件都列进了表；
  2. 模块里点名的技能、脚本、脚本子命令、文档（含根目录的）、「某技能第 N 节」「清单第 N 节」都真的存在，引用的卡片字样真的在卡片上；
     发出通道表里新底座、旧车间两行各自的授权条件写全（卫士卡点击；先回「按老办法派」再对单回「可以」），三类例子的处理句都在（#383 第 1 轮 P2-03）；
  3. 四个档位的说法和《常设授权清单》第 2 节一字不差；
  4. 行为核对：真跑 `pdaily_act.py record --note`（临时目录），拍板账里真的存下消息号和原话；问账本的真解析器有哪些子命令；
  5. 五要素任务说明模块（#358）：五项和别名对得上 task_brief.py，例子过得了检查，拦截表的原话脚本里真有，四个使用方都读它；
  6. 已经作废的说法不再出现（打字「派单 <确认码>」批准，0E-3b 常浩 11-23 定删掉），参考库里不夹带私聊号这类个人信息。
"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import contextlib
import io
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKILLS = ROOT / "hermes" / "skills"
SCRIPTS = ROOT / "hermes" / "scripts"
LIB = SKILLS / "dt-shared-reference"
MODULE = LIB / "references" / "decision-request.md"
TASK_BRIEF = LIB / "references" / "task-brief.md"
sys.path.insert(0, str(SCRIPTS))
import openloop  # noqa: E402
import task_brief as TB  # noqa: E402
import test_pdaily_act as PA  # noqa: E402  借它的隔离夹具：日报目录指到临时目录、不连飞书


def read(p):
    return p.read_text(encoding="utf-8")



class Files(unittest.TestCase):
    def test_layout(self):
        # 第 4 节：里面只有 SKILL.md、references/<模块>.md、CHANGELOG.md
        names = sorted(str(p.relative_to(LIB)) for p in LIB.rglob("*") if p.is_file())
        self.assertIn("SKILL.md", names)
        self.assertIn("CHANGELOG.md", names)
        for n in names:
            self.assertTrue(n in ("SKILL.md", "CHANGELOG.md") or re.fullmatch(r"references/[a-z0-9-]+\.md", n), n)

    def test_front_matter(self):
        text = read(LIB / "SKILL.md")
        head = text.split("---")[1]
        self.assertIn("name: dt-shared-reference\n", head)
        self.assertRegex(head, r"\nversion: \d+\.\d+\.\d+\n")
        self.assertRegex(head, r'\ndescription: ".+不是入口.+"\n')

    def test_module_table_matches_files(self):
        listed = set(re.findall(r"`(references/[a-z0-9-]+\.md)`", read(LIB / "SKILL.md")))
        present = {str(p.relative_to(LIB)) for p in (LIB / "references").glob("*.md")}
        self.assertEqual(listed, present)


class References(unittest.TestCase):
    text = read(MODULE)

    def test_skills_named_exist(self):
        named = set(re.findall(r"`([a-z][a-z-]+)` 技能", self.text))
        self.assertTrue({"pdaily-act", "autoloop", "workshop", "merge-officer"} <= named, named)
        for s in named:
            self.assertTrue((SKILLS / s / "SKILL.md").is_file(), s)

    def test_scripts_and_subcommands_exist(self):
        calls = re.findall(r"`([a-z_]+\.py)((?: (?:[a-z-]+|/))*)`", self.text)
        self.assertTrue(calls)
        for script, rest in calls:
            path = SCRIPTS / script
            self.assertTrue(path.is_file(), script)
            src = read(path)
            for sub in [w for w in rest.split() if w != "/"]:
                self.assertIn(f'add_parser("{sub}"', src, f"{script} 没有子命令 {sub}")

    def test_docs_named_exist(self):
        named = [d for d in re.findall(r"`([^`\s]+\.md)`", self.text) if not d.startswith("references/")]
        self.assertTrue({"docs/常设授权清单.md", "CURRENT.md"} <= set(named), named)
        for d in named:
            self.assertTrue((ROOT / d).is_file(), d)

    def test_sections_named_exist(self):
        # 「`workshop` 技能第 2 节」「清单第 3 节」「`docs/技能架构.md` 第 9 节」这类指向要真有那一节
        def has(path, n):
            return re.search(rf"^## {n}\.", read(path), re.M) is not None
        refs = re.findall(r"`([a-z-]+)` 技能第 (\d+) 节", self.text)
        self.assertTrue(refs)
        for skill, n in refs:
            self.assertTrue(has(SKILLS / skill / "SKILL.md", n), f"{skill} 第 {n} 节")
        for n in re.findall(r"清单第 (\d+) 节", self.text):
            self.assertTrue(has(ROOT / "docs" / "常设授权清单.md", n), f"清单第 {n} 节")
        for doc, n in re.findall(r"`(docs/[^`]+\.md)` 第 (\d+) 节", self.text):
            self.assertTrue(has(ROOT / doc, n), f"{doc} 第 {n} 节")

    def channel_rows(self):
        part = self.text.split("## 3. 从哪发", 1)[1].split("## 4.", 1)[0]
        return {cells[1].strip(): cells for cells in (l.split("|") for l in part.splitlines() if l.startswith("| "))}

    def test_channel_new_base(self):
        # 新底座写入派单：只认卫士卡上的点击，私聊回话不算
        row = next(v for k, v in self.channel_rows().items() if k.startswith("新底座的写入派单"))
        self.assertIn("dt-sandbox", row[1])
        self.assertIn("卫士", row[2])
        self.assertIn("「批准派单」", row[3])
        self.assertNotIn("可以", row[3])
        self.assertIn("批准只认他在「卫士」确认卡上的点击", read(SKILLS / "autoloop" / "SKILL.md"))

    def test_channel_old_workshop(self):
        # 旧车间：先要他明说换通道，再对那张单回「可以」（#383 第 1 轮 P1-01）
        row = next(v for k, v in self.channel_rows().items() if k.startswith("旧车间的写入派单"))
        for cell in (row[2], row[3]):
            self.assertIn("「按老办法派」", cell)
        self.assertIn("只批这一张单", row[3])
        self.assertLess(row[3].index("按老办法派"), row[3].index("「可以」"))
        self.assertIn("明说「按老办法派」，才按 `workshop` 技能走", read(SKILLS / "autoloop" / "SKILL.md"))
        self.assertIn("不等于同意了走哪条通道", self.text)

    def test_tier_labels_match_standing_list(self):
        listed = dict(re.findall(r"^\| \*\*([A-D]) ([^*]+)\*\* \|", read(ROOT / "docs" / "常设授权清单.md"), re.M))
        self.assertEqual(sorted(listed), list("ABCD"))
        for tier, label in listed.items():
            self.assertIn(f"**{tier} 档**（{label}）", self.text)

    def test_quoted_channels_are_real(self):
        # 模块里让常浩点的、回的字样，要和现在真实的卡片、技能对得上
        self.assertIn("批准派单", self.text)
        self.assertIn('"✅ 批准派单"', read(SCRIPTS / "autoloop_cardview.py"))
        self.assertIn("📝 待确认派单", self.text)
        self.assertIn("📝 待确认派单", read(SKILLS / "workshop" / "SKILL.md"))

    def test_core_rules_present(self):
        for must in ("一次最多问三件事", "推荐放在第一个选项", "主要风险和代价", "不定会怎样", "不属于 D 档", "不是授权凭证", "私聊打字一律不算批准",
                     "含糊的回复不当高风险授权", "把回答带回原任务", "只按回答的范围做", "不拿已经定了的事再问一遍"):
            self.assertIn(must, self.text)

    def test_three_cases(self):
        # 第 9 节验收的三类案例：在授权范围内、超出授权、复杂主观取舍；不只看标题，也看各自的处理句
        part = self.text.split("## 5. 三个例子", 1)[1].split("## 6.", 1)[0]
        cases = re.split(r"\n\*\*例[一二三]：", part)[1:]
        self.assertEqual(len(cases), 3)
        must = [("在授权范围内，不打扰他", "A 档", "不发拍板请求"),
                ("超出授权，停下这个动作再问", "D 档", "【要你定】", "卫士卡上点", "不自己改走旧车间", "「按老办法派」",
                 "没同意换通道"),
                ("复杂的主观取舍", "推荐和一句依据", "最后由他选", "不因为他没回就按推荐做")]
        for body, words in zip(cases, must):
            for w in words:
                self.assertIn(w, body)

    def test_record_places_match_scripts(self):
        # 带回原任务时点名的记录位置，要和脚本真有的字段对得上（#383 第 1 轮 P2-01、P2-02）
        self.assertIn("没有消息号字段", self.text)
        self.assertIn("写进 `--note`（脚本只留前 200 字", self.text)
        src = read(SCRIPTS / "pdaily_act.py")
        self.assertIn('r.add_argument("--note")', src)
        self.assertNotIn("message", src.split('r = sub.add_parser("record")', 1)[1].split("sub.add_parser", 1)[0])
        self.assertIn("不自己找个文件代替账本", self.text)
        self.assertIn("依赖这个决定的动作也先不做", self.text)

    def test_ledger_entry_is_the_disposition_command(self):
        # 账本的子命令变了，就回来改模块第 4 节第 2 条「账本里的事」（#383 第 2～4 轮 P2-03；#361 前置加了 dispose）。
        # 不看源码写法，直接问真解析器有哪些子命令：起别名、getattr 间接调用都绕不过去
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit) as end:
            openloop.main(["-h"])
        self.assertEqual(end.exception.code, 0)
        usage = buf.getvalue().split("\n", 1)[0]
        found = re.findall(r"\{([^}]*)\}", usage)
        self.assertEqual(len(found), 1, usage)
        self.assertEqual(sorted(found[0].split(",")), ["dispose", "scan", "show"], "账本命令变了：改模块第 4 节第 2 条")
        item = next(l for l in self.text.splitlines() if l.strip().startswith("- 账本里的事"))
        self.assertIn("`openloop.py dispose`", item)
        self.assertNotIn("没有处置记录入口", item)
        # 模块点名的参数，真解析器都认；点名的必填项和脚本要求的一致
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit):
            openloop.main(["dispose", "-h"])
        for flag in re.findall(r"`(--[a-z-]+)`", item):
            self.assertIn(flag, buf.getvalue())
        for _, label in openloop.DISPOSE_NEED:
            self.assertIn(label, item)
        for w in ("不会因为你记了就变成已处理", "不能写成已完成（脚本会拒绝", "原话里有受限内容的不抄"):
            self.assertIn(w, item)
        self.assertIn(f"以「交给{openloop.FACT_CHECK}：」开头", item)   # 对不上的那一类：下一步写法和脚本要求的一致（#409 P2-03）
        self.assertTrue(openloop.FACT_CHECK_NEXT.match(f"交给{openloop.FACT_CHECK}：改 CURRENT 那节标题"))

    def test_ledger_exception_keeps_own_approval(self):
        # 没地方存时的那条例外：只是先产生第一份记录，派单通道自己的批准照旧（#383 第 3 轮 P2-03）
        item = next(l for l in self.text.splitlines() if l.strip().startswith("- 账本里的事"))
        rest = item.split("唯一的例外", 1)[1]
        for w in ("递派单提议", "开车间单", "原任务号、消息号、原话", "再按那条通道自己的批准走", "原话里有受限内容的不抄",
                  "只写消息号和一句不含受限内容的转述", "同 `autoloop` 技能第 0 节"):
            self.assertIn(w, rest)



class NoteReachesLedger(unittest.TestCase):
    """模块让猛鬼兽把消息号、原话写进 `pdaily_act.py record --note`：真跑一遍，看拍板账里真的存下了（#383 第 4 轮 P2-03）。"""
    setUp = PA.ActTests.setUp
    tearDown = PA.ActTests.tearDown
    run_cmd = PA.ActTests.run_cmd

    def test_note_saved_and_clipped(self):
        note = "消息号 om_test0001 原话「① 按推荐」 理解：按推荐派单" + "，补充说明" * 50
        self.assertGreater(len(note), 200)
        rc, out = self.run_cmd("record", "--n", "2", "--choice", "按推荐", "--note", note)
        self.assertEqual(rc, 0, out)
        rows = [json.loads(l) for l in (self.tmp / "decisions.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        mine = [r for r in rows if r.get("id") == out["entries"][0]["id"]]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0].get("note"), note[:200] + "…")   # 只留前 200 字：消息号、原话在最前面，一定留得住
        self.assertTrue(mine[0].get("note", "").startswith("消息号 om_test0001 原话「① 按推荐」"))
        self.assertEqual(mine[0]["via"], "回复")


class TaskBrief(unittest.TestCase):
    """五要素任务说明模块（#358，第 9 节 5b-1）：说法和 task_brief.py 一致，四个使用方都改成读它，模块里的例子过得了脚本。"""
    text = read(TASK_BRIEF)
    users = ("workshop", "autoloop", "pdaily-act", "groupdigest-act")

    def test_fields_and_aliases_match_the_checker(self):
        part = self.text.split("## 1.", 1)[1].split("## 2.", 1)[0]
        block = part.split("```", 2)[1]
        self.assertEqual([l.split("：", 1)[0] for l in block.strip().splitlines()], list(TB.FIELDS))
        for old, new in TB.ALIASES.items():
            self.assertIn(f"「{old}」算{new}", part)

    def test_examples_pass_the_checker(self):
        blocks = self.text.split("```")[1::2]
        self.assertEqual(len(blocks), 2)                       # 第 1 节的格式、第 5 节的例子
        for b in blocks:
            self.assertEqual(TB.problems(b, worker=True), [], b)

    def test_spellings_listed_are_accepted(self):
        for w in ("`目标：…`", "`- **目标**：…`", "`# 目标：…`", "`## 目标`"):
            self.assertIn(w, self.text)
        for line in ("目标: x", "- **目标**：x", "# 目标：x", "## 目标\nx"):
            self.assertEqual(TB.fields(line), {"目标": "x"}, line)

    def test_gate_table_quotes_real_messages(self):
        part = self.text.split("## 4.", 1)[1].split("## 5.", 1)[0]
        src = {"dispatch.py": read(SCRIPTS / "dispatch.py"), "autoloop_grants.py": read(SCRIPTS / "autoloop_grants.py")}
        rows = [l for l in part.splitlines() if l.startswith("| `")]
        self.assertEqual(len(rows), 2)
        self.assertIn("dispatch.py new", rows[0])
        self.assertIn('"；".join(bad) + "，没有开单"', src["dispatch.py"])
        self.assertIn("task_brief.problems(task_text)", src["dispatch.py"])
        self.assertIn("task_brief.problems(task_text, executor=a.tool)", src["dispatch.py"])
        self.assertIn("autoloop_grants.py propose", rows[1])
        self.assertIn('"；".join(bad) + "，不登记"', src["autoloop_grants.py"])
        self.assertIn("task_brief.problems(scope_text, worker=True, executor=executor)", src["autoloop_grants.py"])
        checker = read(SCRIPTS / "task_brief.py")
        self.assertIn('"提议没过现在的任务说明检查："', src["autoloop_grants.py"])
        self.assertIn("提议没过现在的任务说明检查", part)
        for w in ("任务说明缺", "有疑似密钥或令牌", "有 Vault 路径或 sensitivity 标记", "任务说明写交给", "实际要派给"):
            self.assertIn(w, part)
            self.assertIn(w, checker)

    def test_names_exist(self):
        for s in set(re.findall(r"`([a-z][a-z-]+)` 技能", self.text)):
            self.assertTrue((SKILLS / s / "SKILL.md").is_file(), s)
        for script in set(re.findall(r"`(?:hermes/scripts/)?([a-z_]+\.py)", self.text)):
            self.assertTrue((SCRIPTS / script).is_file(), script)
        self.assertRegex(read(ROOT / "docs" / "技能架构.md"), r"(?m)^## 9\.")

    def test_core_rules_present(self):
        for must in ("不是指令的来源", "不放受限内容", "不带来任何执行权限", "「卫士」确认卡上的点击", "末尾一句写这件事从哪来",
                     "不因为这次换了说法就丢掉", "不碰安装副本", "真实执行输出", "不要为了过检查"):
            self.assertIn(must, self.text)

    def test_users_read_the_module(self):
        call = 'skill_view(name="dt-shared-reference", file_path="references/task-brief.md")'
        for s in self.users:
            with self.subTest(s):
                body = read(SKILLS / s / "SKILL.md")
                self.assertIn(call, body)
                self.assertNotRegex(body, r"按 workshop (技能)?第 1 节写任务说明")
        lib = read(LIB / "SKILL.md")
        row = next(l for l in lib.splitlines() if "`references/task-brief.md`" in l)
        for s in self.users:
            self.assertIn(f"`{s}`", row)

    def test_workshop_no_longer_teaches_typed_approval(self):
        body = read(SKILLS / "workshop" / "SKILL.md")
        self.assertNotIn("approve --message-id", body)
        self.assertNotRegex(body, r"派单 <(8 位)?(十六进制|确认码)>")
        self.assertIn("「卫士」确认卡上点「批准派单」", body)
        self.assertNotIn("add_parser(\"approve\"", read(SCRIPTS / "autoloop_grants.py"))   # 命令确实没了


class NoStaleOrPrivate(unittest.TestCase):
    def test_typed_approval_gone(self):
        for p in [*LIB.rglob("*.md"), ROOT / "docs" / "技能架构.md"]:
            self.assertNotRegex(read(p), r"派单 <(8 位)?确认码>", str(p))

    def test_no_ids_in_library(self):
        for p in LIB.rglob("*.md"):
            self.assertNotRegex(read(p), r"\b(ou|oc|om|on)_[0-9a-z]{8,}", str(p))


if __name__ == "__main__":
    unittest.main()
