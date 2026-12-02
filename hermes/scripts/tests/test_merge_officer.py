"""合并官（#61；例外判定 #257）自测：判定、例外、一致率、HEAD 绑定、回放；命令行用假 gh，不联网、不碰真实记录，并核对只调了只读的 gh 命令。"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import merge_officer as mo  # noqa: E402

SCRIPT = HERE.parent / "merge_officer.py"
RULES = mo.load_rules(HERE.parent / "merge_rules.json")
A, B, BASE = "a" * 40, "b" * 40, "c" * 40

# 假 gh：按 FAKE_DIR/prs.json 的 {repo: [PR...]} 回答 pr list / pr view，每次调用记进 calls.jsonl；FAKE_DIR/fail 里写的仓库一律失败。
FAKE = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
root = Path(os.environ["FAKE_DIR"])
args = sys.argv[1:]
with open(root / "calls.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps(args, ensure_ascii=False) + "\n")
repo = args[args.index("--repo") + 1]
if (root / "fail").exists() and repo in (root / "fail").read_text():
    sys.stderr.write("error connecting to api.github.com\n"); sys.exit(1)
prs = json.loads((root / "prs.json").read_text(encoding="utf-8")).get(repo, [])
prs = [{"changedFiles": len(p.get("files") or []), "isCrossRepository": False,      # 没写的按「本仓库分支开的 PR」补
        "headRepository": {"name": repo.split("/")[1]}, "headRepositoryOwner": {"login": repo.split("/")[0]}, **p} for p in prs]
if args[:2] == ["pr", "list"]:
    state = args[args.index("--state") + 1]
    print(json.dumps([p for p in prs if state == "all" or p["state"] == state.upper()], ensure_ascii=False))
elif args[:2] == ["pr", "view"]:
    hit = [p for p in prs if str(p["number"]) == args[2]]
    if not hit:
        sys.stderr.write("no pull requests found\n"); sys.exit(1)
    print(json.dumps(hit[0], ensure_ascii=False))
else:
    sys.stderr.write("fake gh: 不该调用 " + " ".join(args) + "\n"); sys.exit(2)
'''


def facts(paths, repo="o/app", **kw):
    f = {"repo": repo, "pr": 1, "title": "t", "head_sha": A, "base_sha": BASE, "draft": False,
         "mergeable": "MERGEABLE", "labels": [], "paths": paths, "checks": [], "closes": True}
    f.update(kw)
    return f


def pr(number, head, state="OPEN", paths=("docs/a.md",), body="Closes #1", **kw):
    p = {"number": number, "title": f"PR {number}", "state": state, "isDraft": False, "mergeable": "MERGEABLE",
         "headRefOid": head, "baseRefOid": BASE, "labels": [], "files": [{"path": x} for x in paths],
         "statusCheckRollup": [], "body": body, "closingIssuesReferences": [], "mergedAt": None, "closedAt": None}
    p.update(kw)
    return p


class Evaluate(unittest.TestCase):
    def test_docs_only_is_l0_merge(self):
        self.assertEqual(mo.evaluate(facts(["docs/a.md", "README.md"]), RULES), ("L0", mo.MERGE, []))

    def test_rule_docs_raise_to_l1(self):
        tier, sug, _ = mo.evaluate(facts(["AGENTS.md"]), RULES)
        self.assertEqual((tier, sug), ("L1", mo.MERGE))

    def test_file_count_splits_l1_l2(self):
        self.assertEqual(mo.evaluate(facts(["a.py", "b.py", "c.py"]), RULES)[0], "L1")
        self.assertEqual(mo.evaluate(facts(["a.py", "b.py", "c.py", "d.md"]), RULES)[0], "L2")

    def test_sensitive_path_asks_owner(self):
        tier, sug, why = mo.evaluate(facts(["ops/health_check.py", "docs/a.md"]), RULES)
        self.assertEqual((tier, sug), ("L3", mo.ASK))
        self.assertIn("ops/health_check.py", why[0])

    def test_repo_specific_sensitive(self):
        self.assertEqual(mo.evaluate(facts(["hermes/scripts/custody_ledger.py"], repo="o/digital-twin"), RULES)[:2], ("L3", mo.ASK))
        self.assertEqual(mo.evaluate(facts(["hermes/scripts/custody_ledger.py"], repo="o/other"), RULES)[:2], ("L1", mo.MERGE))
        # v4：合并、授权、派单这类路径不再算敏感路径
        self.assertEqual(mo.evaluate(facts(["hermes/scripts/merge_act.py"], repo="o/digital-twin"), RULES)[:2], ("L1", mo.MERGE))

    def test_v4_merge_only_keeps_credential_paths(self):
        """ADR-016 修订 3（常浩 2026-12-02「开工并放开例外」）：合并只留凭据、密钥相关路径算 L3；授权、合并、派单、
        执行方设置、项目名册、CI 工作流、保护基线这些按路径的例外全部放开。v2、v3 的整张表见 test_v4_keeps_shared_sensitive_lists。"""
        def tier(path):
            return mo.tier_of("o/digital-twin", [path], RULES)
        for path in ("ops/self_check.py", "a/b.plist", "src/tokens.css", ".env.local", "x/id.pem", "a/secret_store.py",
                     "a/credentials.json", "a/password_reset.py", "hermes/scripts/custody_ledger.py"):
            self.assertEqual(tier(path), "L3", path)
        for path in ("hermes/scripts/merge_officer.py", "hermes/scripts/merge_policy.py", "hermes/scripts/merge_rules.json",
                     "hermes/scripts/autoloop_grants.py",
                     "hermes/scripts/twin_identity.py", "hermes/scripts/twin_state.py", "hermes/scripts/run_worker.py",
                     "hermes/scripts/dispatch.py", "hermes/scripts/ai_access.py", "hermes/scripts/multica_night_tick.py",
                     "hermes/scripts/pdaily_act.py", "hermes/scripts/sidebar_reports.py", "hermes/scripts/tests/_isolation/__init__.py",
                     "hermes/plugins/merge-buttons/__init__.py", "hermes/workspace/HERMES.md", "hermes/baselines/dt-sandbox-github.json",
                     "hermes/skills/merge-officer/SKILL.md", "hermes/skills/workshop/SKILL.md", "hermes/install_hold.txt",
                     "ai_access.json", "projects.json", ".github/workflows/ci.yml",
                     "hermes/scripts/pdaily_publish.py", "hermes/scripts/actions.py", "hermes/prompts/pdaily_report.md"):
            self.assertNotEqual(tier(path), "L3", path)

    def test_hard_problem_beats_ask(self):
        tier, sug, why = mo.evaluate(facts(["ops/x.sh"], draft=True), RULES)
        self.assertEqual((tier, sug), ("L3", mo.RETURN))
        self.assertTrue(any("草稿" in w for w in why) and any("敏感" in w for w in why))

    def test_each_return_reason(self):
        cases = {"还是草稿": {"draft": True}, "冲突": {"mergeable": "CONFLICTING"},
                 "检查没过": {"checks": ["SUCCESS", "FAILURE"]}, "Closes": {"closes": False},
                 "40 位": {"head_sha": "abc123"}, "不合法": {"paths": ["../x.md"]}, "没有改动": {"paths": []}}
        for word, kw in cases.items():
            paths = kw.pop("paths", ["docs/a.md"])
            tier, sug, why = mo.evaluate(facts(paths, **kw), RULES)
            self.assertEqual(sug, mo.RETURN, word)
            self.assertTrue(any(word in w for w in why), (word, why))

    def test_needs_info_label_asks(self):
        self.assertEqual(mo.evaluate(facts(["docs/a.md"], labels=["needs-info"]), RULES)[1], mo.ASK)

    def test_direction_docs_ask_owner(self):
        """#257 原来改定方向文档问常浩；v4（ADR-016 修订 3，常浩 2026-12-02）起 direction_docs 清空，全部放开。
        没有这一项的旧规则文件照样不报错。"""
        self.assertEqual(RULES["direction_docs"], [])
        for path in ("PRD.md", "docs/DT-ORC/ARCHITECTURE.md", "docs/DT-ORC/adr/ADR-016.md", "docs/常设授权清单.md",
                     "AGENTS.md", "CLAUDE.md", "docs/LESSONS.md", "CURRENT.md", "docs/adr-notes.md", "myglobal/claude/x.md",
                     "global/claude/CLAUDE.md", "global/codex/AGENTS.md", "工程流程.md"):
            self.assertEqual(mo.evaluate(facts([path], deleting=[path]), RULES)[1], mo.MERGE, path)

    def test_v4_keeps_shared_sensitive_lists(self):
        """ADR-016 修订 3：sensitive、repo_sensitive 原样不动——执行底座发布边界（autoloop_publish）和托管合并共用这两张表；
        合并只读 merge_sensitive、merge_repo_sensitive。"""
        import autoloop_publish as AP
        pats = [p.pattern for p in AP.sensitive_patterns("digital-twin")]
        for must in ("^\\.github/", "^ops/", "token", "^hermes/scripts/(merge_|custody|secretary|autoloop_|twin_|run_worker|dispatch|ai_access|multica_night|pdaily_act|button_probe|sidebar_reports)", "^projects\\.json$"):
            self.assertIn(must, pats)
        for rx in RULES["merge_sensitive"] + RULES["merge_repo_sensitive"]["digital-twin"]:
            self.assertTrue(rx in pats or rx.startswith("^hermes/scripts/custody"), rx)   # 合并那份只是共用表的子集

    def decided(self, *files):
        """按 gh 的 files 格式造 PR，走 facts_of，再判例外。"""
        pr = {"number": 1, "files": [{"path": p, "additions": a, "deletions": d} for p, a, d in files],
              "changedFiles": len(files), "isCrossRepository": False, "headRepositoryOwner": {"login": "o"},
              "headRepository": {"name": "app"}}
        return mo.exception_reasons(mo.facts_of("o/app", pr), RULES)

    def test_decided_append_only(self):
        """#412（审查 #165-P1-03 的六种情况）：已定内容登记表只新增条目不问；改已有行（git 里是删一行加一行）、删行、
        增删混合都问；看不出删没删（旧快照、GitHub 没给删除行数）也问。"""
        D = "docs/DECIDED.md"
        self.assertEqual(self.decided((D, 1, 0), ("src/a.py", 3, 5)), [])                   # 只增加一行（别的文件删行不影响）
        for name, files in {"改已有行正文": [(D, 1, 1)], "改已有行备注": [(D, 1, 1)], "删已有行": [(D, 0, 1)],
                            "新增一行同时改已有行": [(D, 2, 1)], "删一行后新增一行": [(D, 1, 1)],
                            "没给删除行数": [(D, 1, None)]}.items():
            why = self.decided(*files)
            self.assertTrue(any("已定内容登记表" in w and D in w for w in why), (name, why))
        self.assertTrue(mo.exception_reasons(facts([D]), RULES))                            # 旧快照没有 deleting 键
        old = {k: v for k, v in RULES.items() if k != "append_only_docs"}                    # 旧规则文件没有这一项：不报错
        self.assertEqual(mo.exception_reasons(facts([D]), old), [])

    def test_facts_deleting_from_gh_files(self):
        """删除行数是 0 的才算没删；GitHub 没给、给的不是整数的，都当删过。"""
        f = mo.facts_of("o/app", {"number": 1, "files": [
            {"path": "a.md", "additions": 3, "deletions": 0}, {"path": "b.md", "additions": 1, "deletions": 2},
            {"path": "c.md"}, {"path": "d.md", "deletions": None}, {"path": "e.md", "deletions": True}]})
        self.assertEqual(f["deleting"], ["b.md", "c.md", "d.md", "e.md"])

    def test_exception_reasons_are_exactly_the_ask_cases(self):
        self.assertEqual(mo.exception_reasons(facts(["docs/a.md"]), RULES), [])
        self.assertEqual(mo.exception_reasons(facts(["docs/a.md"], closes=False, draft=True), RULES), [])   # 退回理由不是例外
        why = mo.exception_reasons(facts(["ops/x.sh", "PRD.md"], labels=["needs-info"]), RULES)
        self.assertEqual([w.split("：")[0].split(" ")[0] for w in why], ["改动敏感路径", "标签"])       # v4：PRD 不再是定方向文档
        old = {k: v for k, v in RULES.items() if k != "direction_docs"}                  # 旧规则文件没有这一项：不报错
        self.assertEqual(mo.exception_reasons(facts(["PRD.md"]), old), [])
        v3 = dict(RULES, direction_docs=["(^|/)PRD\\.md$"])                              # 规则里写了定方向文档，判定函数照样认
        self.assertEqual([w.split("：")[0] for w in mo.exception_reasons(facts(["PRD.md"]), v3)], ["改动定方向文档"])
        legacy = {k: v for k, v in RULES.items() if not k.startswith("merge_")}          # 旧规则文件没有 merge_ 两张表：照旧读 sensitive
        self.assertEqual(mo.tier_of("o/app", [".github/workflows/ci.yml"], legacy), "L3")

    def test_malformed(self):
        self.assertEqual(mo.malformed(facts(["docs/a.md"])), [])
        self.assertEqual(len(mo.malformed(facts([], head_sha="abc"))), 2)

    def test_does_not_mutate_input(self):
        f = facts(["docs/a.md"])
        snap = json.dumps(f, sort_keys=True)
        mo.evaluate(f, RULES)
        self.assertEqual(json.dumps(f, sort_keys=True), snap)

    def test_facts_of_reads_closes_from_body_or_links(self):
        self.assertTrue(mo.facts_of("o/r", pr(1, A, body="说明\n\nCloses #12"))["closes"])
        self.assertTrue(mo.facts_of("o/r", pr(1, A, body="", closingIssuesReferences=[{"number": 3}]))["closes"])
        self.assertFalse(mo.facts_of("o/r", pr(1, A, body="见 #12"))["closes"])


class Agreement(unittest.TestCase):
    def test_judge(self):
        self.assertEqual(mo.judge(mo.MERGE, A, mo.MERGED, A), "是")
        self.assertEqual(mo.judge(mo.RETURN, A, mo.CLOSED, A), "是")
        self.assertEqual(mo.judge(mo.MERGE, A, mo.CLOSED, A), "否")
        self.assertEqual(mo.judge(mo.RETURN, A, mo.MERGED, A), "否")
        self.assertEqual(mo.judge(mo.ASK, A, mo.MERGED, A), "不计")
        self.assertEqual(mo.judge(mo.MERGE, A, mo.MERGED, B), "取代")
        self.assertEqual(mo.judge(mo.MERGE, A, "", ""), "")

    def rows(self, yes, no, tier="L0", source="live", sug=mo.MERGE):
        return [{"tier": tier, "source": source, "suggestion": sug, "agree": "是"}] * yes + \
               [{"tier": tier, "source": source, "suggestion": sug, "agree": "否"}] * no

    def test_no_threshold_any_more(self):
        """影子门槛 2026-11-20 废止（ADR-016）：规则文件里没有 threshold，一致率只统计、不判达标。"""
        self.assertNotIn("threshold", RULES)
        r = mo.rates(self.rows(18, 2))["L0"]
        self.assertNotIn("qualified", r)
        self.assertEqual((r["live"]["n"], r["live"]["rate"]), (20, 0.9))

    def test_policy_merges_not_counted(self):
        """按策略合并的结局是合并官自己促成的，不计入一致率。"""
        rows = self.rows(3, 1) + [{"tier": "L0", "source": "live", "suggestion": mo.MERGE, "agree": "是", "owner": mo.POLICY_OWNER}] * 5
        self.assertEqual(mo.rates(rows)["L0"]["live"]["n"], 4)

    def test_backfill_and_ask_not_counted(self):
        rows = self.rows(30, 0, source="backfill") + [{"tier": "L0", "source": "live", "suggestion": mo.ASK, "agree": "不计"}] * 25
        r = mo.rates(rows)["L0"]
        self.assertEqual((r["live"]["n"], r["live"]["ask"]), (0, 25))
        self.assertEqual((r["backfill"]["n"], r["backfill"]["rate"]), (30, 1.0))

    def test_return_agree_counted_separately(self):
        rows = self.rows(3, 0) + self.rows(2, 0, sug=mo.RETURN)
        self.assertEqual(mo.rates(rows)["L0"]["live"]["return_agree"], 2)


class Replay(unittest.TestCase):
    def test_before_after_and_changed(self):
        f1 = facts(["docs/a.md"], closes=False)
        f2 = facts(["docs/b.md"], pr=2)
        rows = [{"repo": "o/app", "pr": "1", "head_sha": A, "source": "live", "outcome": mo.MERGED, "outcome_head": A},
                {"repo": "o/app", "pr": "2", "head_sha": A, "source": "live", "outcome": mo.MERGED, "outcome_head": A},
                {"repo": "o/app", "pr": "3", "head_sha": A, "source": "live", "outcome": mo.MERGED, "outcome_head": A}]
        fx = {("o/app", "1", A): f1, ("o/app", "2", A): f2}          # 第 3 条没记状态，跳过
        new = json.loads(json.dumps(RULES))
        new["version"] = "5"
        new["return_when"]["missing_closes"] = False
        before, after, changed = mo.replay(rows, fx, RULES, new)
        self.assertEqual((before["L0"]["live"]["agree"], before["L0"]["live"]["n"]), (1, 2))
        self.assertEqual((after["L0"]["live"]["agree"], after["L0"]["live"]["n"]), (2, 2))
        self.assertEqual([(c["pr"], c["before"], c["after"]) for c in changed], [("1", ("L0", mo.RETURN), ("L0", mo.MERGE))])


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dt-shadow-"))
        self.fake = self.tmp / "fake"
        self.fake.mkdir()
        (self.fake / "gh").write_text(FAKE, encoding="utf-8")
        (self.fake / "gh").chmod(0o755)
        self.roster = self.tmp / "projects.json"
        self.roster.write_text(json.dumps({"projects": [
            {"id": "app", "category": "活跃", "github": "o/app"},
            {"id": "two", "category": "活跃", "github": "o/two"},
            {"id": "local", "category": "活跃", "github": None},
            {"id": "old", "category": "停用", "github": "o/old"}]}), encoding="utf-8")
        self.shadow = self.tmp / "shadow"

    def tearDown(self):
        subprocess.run(["rm", "-rf", str(self.tmp)], check=False)

    def prs(self, data):
        (self.fake / "prs.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def run_cli(self, *args):
        env = {**os.environ, "FAKE_DIR": str(self.fake), "DT_GH": str(self.fake / "gh"), "DT_ROSTER": str(self.roster),
               "DT_SHADOW_DIR": str(self.shadow), "DT_MERGE_DIR": str(self.tmp / "merge"),
               "DT_NOW": "2026-11-07T10:00:00+08:00"}
        return subprocess.run([sys.executable, "-B", str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=60)

    def ledger(self):
        with (self.shadow / "agreement.csv").open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    def calls(self):
        return [json.loads(l) for l in (self.fake / "calls.jsonl").read_text().splitlines()]

    def test_scan_binds_head_and_settles_outcome(self):
        self.prs({"o/app": [pr(1, A), pr(2, A, paths=("ops/x.sh",))]})
        r = self.run_cli("scan")
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)       # 成功不输出
        rows = self.ledger()
        self.assertEqual([(x["pr"], x["tier"], x["suggestion"], x["rules_version"]) for x in rows],
                         [("1", "L0", mo.MERGE, "4"), ("2", "L3", mo.ASK, "4")])
        self.assertEqual(self.run_cli("scan").returncode, 0)
        self.assertEqual(len(self.ledger()), 2)                               # 同一个 HEAD 不重复判
        self.prs({"o/app": [pr(1, B), pr(2, A, paths=("ops/x.sh",))]})       # PR 1 又推了提交
        self.run_cli("scan")
        self.assertEqual([(x["pr"], x["head_sha"][:1]) for x in self.ledger()], [("1", "a"), ("2", "a"), ("1", "b")])
        self.prs({"o/app": [pr(1, B, state="MERGED", mergedAt="2026-11-07T03:00:00Z"),
                            pr(2, A, state="CLOSED", paths=("ops/x.sh",), closedAt="2026-11-07T03:00:00Z")]})
        self.run_cli("scan")
        got = {(x["pr"], x["head_sha"][:1]): (x["outcome"], x["agree"]) for x in self.ledger()}
        self.assertEqual(got, {("1", "a"): (mo.MERGED, "取代"), ("1", "b"): (mo.MERGED, "是"), ("2", "a"): (mo.CLOSED, "不计")})
        facts_lines = (self.shadow / "facts.jsonl").read_text().splitlines()
        self.assertEqual(len(facts_lines), 3)
        for args in self.calls():                                            # 只读：只有 pr list / pr view
            self.assertIn(args[:2], (["pr", "list"], ["pr", "view"]), args)

    def test_no_subcommand_is_scan(self):
        self.prs({"o/app": [pr(1, A)]})
        r = self.run_cli()                                                   # 定时任务不带参数调用
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.assertEqual(len(self.ledger()), 1)

    def test_pr_beyond_list_falls_back_to_view(self):
        self.prs({"o/app": [pr(7, A)]})
        self.run_cli("scan")
        data = {"o/app": [pr(7, A, state="CLOSED", closedAt="x")]}
        self.prs(data)
        # 模拟结局列表里取不到：把 PR 7 藏起来，只让 pr view 找到
        (self.fake / "gh").write_text(FAKE.replace('state == "all" or ', 'state != "all" and '), encoding="utf-8")
        self.run_cli("scan")
        self.assertEqual(self.ledger()[0]["agree"], "否")
        self.assertIn(["pr", "view", "7"], [c[:3] for c in self.calls()])

    def test_one_repo_failing_reports_and_continues(self):
        self.prs({"o/app": [pr(1, A)], "o/two": [pr(5, A)]})
        (self.fake / "fail").write_text("o/app")
        r = self.run_cli("scan")
        self.assertEqual(r.returncode, 1)
        self.assertIn("o/app", r.stdout)
        self.assertEqual([x["repo"] for x in self.ledger()], ["o/two"])
        repos = {c[c.index("--repo") + 1] for c in self.calls()}
        self.assertEqual(repos, {"o/app", "o/two"})                          # 没 github 和停用的不扫

    def test_backfill_is_marked_and_idempotent(self):
        self.prs({"o/app": [pr(1, A, state="MERGED", body="无关联"), pr(2, A, state="CLOSED"), pr(3, A)]})
        r = self.run_cli("backfill")
        self.assertIn("回填 2 条", r.stdout)
        rows = self.ledger()
        self.assertEqual({(x["pr"], x["source"], x["agree"]) for x in rows}, {("1", "backfill", "否"), ("2", "backfill", "否")})
        self.assertIn("回填 0 条", self.run_cli("backfill").stdout)
        rep = self.run_cli("report", "--json")
        d = json.loads(rep.stdout)["tiers"]["L0"]
        self.assertEqual((d["live"]["n"], d["backfill"]["n"]), (0, 2))
        self.assertIn("| L0 | 0 |", self.run_cli("report").stdout)

    def test_replay_cli(self):
        self.prs({"o/app": [pr(1, A, state="MERGED", body="")]})
        self.run_cli("backfill")
        new = json.loads((HERE.parent / "merge_rules.json").read_text(encoding="utf-8"))
        new["version"] = "5"
        new["return_when"]["missing_closes"] = False
        p = self.tmp / "v4.json"
        p.write_text(json.dumps(new, ensure_ascii=False), encoding="utf-8")
        r = self.run_cli("replay", "--rules", str(p))
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("v4 → v5", r.stdout)
        self.assertIn("0/1（0%） | 1/1（100%）", r.stdout)
        self.assertIn("o/app#1（合并）：L0 退回 → L0 建议合并", r.stdout)
        self.assertEqual(len(self.ledger()), 1)                              # 回放只读，不改记录


if __name__ == "__main__":
    unittest.main()
