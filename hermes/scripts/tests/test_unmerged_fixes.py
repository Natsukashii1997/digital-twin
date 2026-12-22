"""已修未合并（复盘 N3）自测：修复类标题、开了几天、同一段改动的判定，以及查 GitHub 的每条失败路径（全局坑 G-39）。
全部用假 gh（临时目录里的脚本，按夹具回放 pr list / pr diff），不联网。"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import datetime as dt
import json
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import unmerged_fixes as uf  # noqa: E402

NOW = dt.datetime.fromisoformat("2026-11-19T10:40:00+08:00")

# 假 gh：FAKE_GH_DIR/mode-<仓库短名> 决定这个仓库怎么失败；pr list 回放 <短名>.json，pr diff 回放 <短名>-<编号>.diff，
# diff 夹具不在就像 GitHub 那样报改动太大。每次调用记进 calls.jsonl。
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
root = Path(os.environ["FAKE_GH_DIR"])
args = sys.argv[1:]
with open(root / "calls.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\n")
repo = args[args.index("-R") + 1].split("/")[-1]
mode = (root / f"mode-{repo}").read_text().strip() if (root / f"mode-{repo}").exists() else ""
fail = {"auth": "To get started with GitHub CLI, please run:  gh auth login",
        "rate": "GraphQL: API rate limit exceeded for user ID 1. (rateLimit)",
        "gone": "GraphQL: Could not resolve to a Repository with the name 'o/" + repo + "'. (repository)",
        "net": 'Post "https://api.github.com/graphql": read tcp 10.0.0.2:5->1.2.3.4:443: read: connection reset by peer'}
if mode == "slow":
    time.sleep(5)
if mode in fail:
    sys.stderr.write(fail[mode] + "\n"); sys.exit(1)
if mode == "notjson":
    print("<html>oops</html>"); sys.exit(0)
if args[:2] == ["pr", "list"]:
    sys.stdout.write((root / f"{repo}.json").read_text(encoding="utf-8")); sys.exit(0)
if args[:2] == ["pr", "diff"]:
    f = root / f"{repo}-{args[2]}.diff"
    if not f.exists():
        sys.stderr.write("HTTP 406: Sorry, the diff exceeded the maximum number of lines (20000)\n"); sys.exit(1)
    sys.stdout.flush(); sys.stdout.buffer.write(f.read_bytes()); sys.exit(0)
sys.stderr.write("假 gh 不认这个命令\n"); sys.exit(2)
'''


def pr(n, title, created):
    return {"number": n, "title": title, "createdAt": created}


def diff(*files):
    """files：(路径, [hunk 行…]) → 统一 diff 文本。"""
    out = []
    for path, lines in files:
        out += [f"diff --git a/{path} b/{path}", "index 1111111..2222222 100644", f"--- a/{path}", f"+++ b/{path}",
                "@@ -1,5 +1,5 @@", *lines]
    return "\n".join(out) + "\n"


CI = (".github/workflows/ci.yml", ["   test:", "-    runs-on: ubuntu-latest", "+    runs-on: ubuntu-24.04", "     steps:"])
CURRENT = ("CURRENT.md", ["-- 下一步：等 CI", "+- 下一步：CI 已固定 ubuntu-24.04，等合并"])
TINY = ("src/a.ts", ["   if (x) {", "+  }", "   return"])

# 照 11-19 上午 trainee-hub 的样子：#77～#80 各带一份同一行 CI 改动，交接文件也一样（不该算），#79 还有一块只有「}」
TRAINEE = [pr(77, "docs: PRD 升 v3.0", "2026-11-18T13:31:22Z"), pr(78, "feat: #45 第 1 页里程碑详情", "2026-11-18T13:31:43Z"),
           pr(79, "feat: #75 第 5 页管培生首页", "2026-11-18T13:42:00Z"), pr(80, "LESSONS 升级行补层级词", "2026-11-19T02:26:06Z"),
           pr(72, "安全审计 11-18｜修复初始化原子性、异常泄露与编码错误", "2026-11-17T10:18:04Z")]
AUDIT = [pr(7, "收藏存储：并发收藏不再互相覆盖（审计高危）", "2026-11-12T03:29:30Z"),
         pr(10, "README 补截图", "2026-11-10T03:29:30Z")]


class Judge(unittest.TestCase):
    def test_fix_titles(self):
        for t in ("收藏存储：并发收藏不再互相覆盖；更新整组提交、失败可恢复（审计高危）", "脚本安全：备份清理限定范围（审计高危 3 项）",
                  "fix: 空列表崩溃", "Fix login", "修 CI：固定 ubuntu-24.04", "#172 返修：第 2 轮", "hotfix 发布脚本", "补改审查意见",
                  "回滚 #12", "修正统计口径", "BugFix: x"):
            self.assertTrue(uf.is_fix(t), t)
        for t in ("修改 README", "修订 PRD", "docs: PRD 升 v3.0", "fixture 整理", "feat: 新页面", "LESSONS 升级行补层级词", ""):
            self.assertFalse(uf.is_fix(t), t)

    def test_stale_boundary(self):
        exact = (NOW - dt.timedelta(days=3)).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        over = (NOW - dt.timedelta(days=3, minutes=1)).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        got = uf.stale_fixes([pr(1, "修复 a", exact), pr(2, "修复 b", over), pr(3, "新功能", "2026-11-01T00:00:00Z"), *AUDIT], NOW)
        self.assertEqual([(s["number"], s["days"]) for s in got], [(7, 6), (2, 3)])     # 正好 3 天不算；6 天 23 小时记 6 天；开得最久的在前
        with self.assertRaises(ValueError):
            uf.stale_fixes([pr(1, "修复", "昨天")], NOW)

    def test_same_change_across_prs(self):
        diffs = {77: diff(CI, CURRENT), 78: diff(("web/a.tsx", ["+const a = '第一页里程碑详情';"]), CI, CURRENT),
                 79: diff(CI, TINY, CURRENT), 80: diff(CURRENT, CI), 81: diff(TINY)}
        got = uf.duplicate_changes(diffs)
        self.assertEqual(got, [{"prs": [77, 78, 79, 80], "files": [
            {"file": ".github/workflows/ci.yml", "blocks": 1, "example": "runs-on: ubuntu-24.04"}]}])   # 交接文件、「}」都不算

    def test_not_too_broad(self):
        other_base = (".github/workflows/ci.yml", ["-    runs-on: ubuntu-22.04", "+    runs-on: ubuntu-24.04"])
        split = (".github/workflows/ci.yml", ["-    runs-on: ubuntu-latest", "     # 中间隔了一行上下文", "+    runs-on: ubuntu-24.04"])
        self.assertEqual(uf.duplicate_changes({1: diff(CI), 2: diff(other_base), 3: diff(split)}), [])  # 增删行要整段一样
        self.assertEqual(uf.duplicate_changes({1: diff(CI)}), [])
        moved = (".github/workflows/ci.yml", ["-    runs-on: ubuntu-latest", "+    runs-on: ubuntu-24.04"])
        txt = diff(CI).replace("@@ -1,5 +1,5 @@", "@@ -40,5 +40,5 @@")
        self.assertEqual(len(uf.duplicate_changes({1: txt, 2: diff(moved)})), 1)       # 不比行号

    def test_diff_parsing_edges(self):
        quoted = ('diff --git "a/docs/\\351\\241\\265.md" "b/docs/\\351\\241\\265.md"\n--- "a/docs/\\351\\241\\265.md"\n'
                  '+++ "b/docs/\\351\\241\\265.md"\n@@ -1 +1 @@\n-旧的一句话说明页面清单\n+新的一句话说明页面清单和顺序\n'
                  '\\ No newline at end of file\n')
        deleted = ("diff --git a/old.py b/old.py\ndeleted file mode 100644\n--- a/old.py\n+++ /dev/null\n@@ -1,2 +0,0 @@\n"
                   "-def legacy_entry_point():\n-    return 1\n")
        handoff = diff(("docs/交接-第3轮.md", ["+这一轮交接写了很长的一段说明文字"]),
                       ("docs/history/CURRENT-至2026-12-10.md", ["+归档的交接里也有很长的一段说明文字"]))
        blocks = uf.change_blocks(quoted + deleted + handoff)
        self.assertEqual(sorted(p for p, _ in blocks), ["docs/页.md", "old.py"])
        kept = diff(("docs/history/决定记录.md", ["+归档目录里不是交接的文件照样要比较"]))
        self.assertEqual(len(uf.change_blocks(kept)), 1)

    def test_render_compact(self):
        res = {"repos": ["a", "b"], "failed": {}, "partial": {},
               "stale": [{"repo": "a", "number": 7, "title": "收藏存储：并发收藏不再互相覆盖；更新整组提交、失败可恢复（审计高危 2 项，Refs #3，第 2 轮）", "days": 7}],
               "dups": [{"repo": "b", "prs": [78, 79], "files": [{"file": f"f{k}.md", "blocks": 2, "example": "x"} for k in range(5)]}]}
        lines, has = uf.render(res)
        self.assertTrue(has)
        self.assertEqual(lines[0], "**已修未合并**（只提醒，不用回复）")
        self.assertIn("- a#7 收藏存储：并发收藏不再互相覆盖；更新整组提交、失败可恢复（审计高危 2 项，R…（开了 7 天）", lines)
        self.assertIn("- b #78、#79：f0.md、f1.md、f2.md 等 5 个文件，共 10 处", lines)


class Scan(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dt-unmerged-"))
        self.gh = self.tmp / "gh"
        self.gh.write_text(FAKE_GH, encoding="utf-8")
        self.gh.chmod(0o755)
        self.env = mock.patch.dict("os.environ", {"FAKE_GH_DIR": str(self.tmp)})
        self.env.start()
        self.put("trainee-hub", TRAINEE)
        for n, d in {77: diff(CI, CURRENT), 78: diff(CI), 79: diff(CI, TINY), 80: diff(CURRENT, CI), 72: diff(TINY)}.items():
            (self.tmp / f"trainee-hub-{n}.diff").write_text(d, encoding="utf-8")
        self.put("chatgpt-clipper", AUDIT)
        (self.tmp / "chatgpt-clipper-7.diff").write_text(diff(("a.js", ["+const lock = await acquire(key);"])), encoding="utf-8")
        (self.tmp / "chatgpt-clipper-10.diff").write_text(diff(("README.md", ["+![截图](docs/shot.png)"])), encoding="utf-8")
        self.put("get-index", [pr(1, "增量索引：防符号链接越界写（审计高危 F-08）", "2026-11-12T03:29:03Z")])
        self.repos = [("chatgpt-clipper", "o/chatgpt-clipper"), ("get-index", "o/get-index"), ("trainee-hub", "o/trainee-hub")]

    def tearDown(self):
        self.env.stop()
        subprocess.run(["rm", "-rf", str(self.tmp)], check=False)

    def put(self, repo, prs):
        (self.tmp / f"{repo}.json").write_text(json.dumps(prs, ensure_ascii=False), encoding="utf-8")

    def mode(self, repo, m):
        (self.tmp / f"mode-{repo}").write_text(m, encoding="utf-8")

    def calls(self):
        f = self.tmp / "calls.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def scan(self, exe="default", timeout=None):
        return uf.scan(self.repos, NOW, uf.Gh(str(self.gh) if exe == "default" else exe, timeout))

    def test_all_ok(self):
        res = self.scan()
        self.assertEqual(res["failed"], {})
        self.assertEqual([(s["repo"], s["number"]) for s in res["stale"]], [("chatgpt-clipper", 7), ("get-index", 1)])
        self.assertEqual([(d["repo"], d["prs"]) for d in res["dups"]], [("trainee-hub", [77, 78, 79, 80])])
        lines, has = uf.render(res)
        self.assertTrue(has)
        self.assertIn("- chatgpt-clipper#7 收藏存储：并发收藏不再互相覆盖（审计高危）（开了 6 天）", lines)
        self.assertIn("- trainee-hub #77、#78、#79、#80：.github/workflows/ci.yml 1 处（如「runs-on: ubuntu-24.04」）", lines)
        self.assertFalse([l for l in lines if "⚠️" in l])
        # trainee-hub#72 开了不到 3 天，不列；只有一个开着 PR 的仓库不取 diff
        self.assertNotIn("trainee-hub#72", "\n".join(lines))
        self.assertFalse([c for c in self.calls() if c[:2] == ["pr", "diff"] and "o/get-index" in c])

    def test_nothing_found_is_not_failure(self):
        self.repos = [("get-index", "o/get-index")]
        self.put("get-index", [pr(2, "新功能", "2026-11-01T00:00:00Z")])
        lines, has = uf.render(self.scan())
        self.assertFalse(has)
        self.assertEqual(lines[1], "名册 1 个仓库都查了：没有开着超过 3 天的修复类 PR，也没有重复的同一处改动。")

    # ---------- 失败路径：每条一个测试，都不能当成 0 条 ----------

    def test_no_gh(self):
        lines, has = uf.render(self.scan(exe=None))
        self.assertTrue(has)
        self.assertEqual(lines[1:], ["⚠️ 没查到（不是 0 条）：全部 3 个仓库——找不到 gh 命令"])

    def one_by_one(self):
        """「哪个之后不再查」要看先后，逐个查才确定；并发时的停止另有用例。"""
        p = mock.patch.object(uf, "PARALLEL", 1, create=True)
        p.start()
        self.addCleanup(p.stop)

    def test_not_logged_in_with_parallel_calls(self):
        self.repos = [(f"x{k}", f"o/x{k}") for k in range(10)]
        for name, _ in self.repos:
            self.mode(name, "auth")
        res = self.scan()
        self.assertLessEqual(len(self.calls()), 4)                   # 已经发起的最多 4 个，之后不再查
        self.assertEqual(list(res["failed"]), [name for name, _ in self.repos])
        self.assertEqual(len(uf.render(res)[0]), 2)                  # 原因相同，合成一行

    def test_not_logged_in_stops_after_first(self):
        self.one_by_one()
        for r in ("chatgpt-clipper", "get-index", "trainee-hub"):
            self.mode(r, "auth")
        res = self.scan()
        self.assertEqual(len(self.calls()), 1)                       # 没登录：后面的仓库不再查
        self.assertEqual(set(res["failed"]), {"chatgpt-clipper", "get-index", "trainee-hub"})
        lines, has = uf.render(res)
        self.assertTrue(has)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].startswith("⚠️ 没查到（不是 0 条）：全部 3 个仓库——gh 没登录或登录失效（To get started"))

    def test_rate_limited(self):
        self.one_by_one()
        self.mode("get-index", "rate")
        res = self.scan()
        self.assertEqual(sorted(res["failed"]), ["get-index", "trainee-hub"])   # 限流之前查到的照列，之后的标同一原因
        self.assertEqual([s["number"] for s in res["stale"]], [7])
        lines, _ = uf.render(res)
        self.assertIn("⚠️ 没查到（不是 0 条）：get-index、trainee-hub——被 GitHub 限流（GraphQL: API rate limit exceeded for user ID 1. (rateLimit)）",
                      lines)
        self.assertIn("- chatgpt-clipper#7 收藏存储：并发收藏不再互相覆盖（审计高危）（开了 6 天）", lines)

    def test_network_down(self):
        self.one_by_one()
        self.mode("chatgpt-clipper", "net")
        res = self.scan()
        self.assertEqual(len(self.calls()), 1)
        self.assertTrue(all(w.startswith("连不上 GitHub（") for w in res["failed"].values()))
        self.assertEqual(len(res["failed"]), 3)

    def test_timeout(self):
        self.one_by_one()
        self.mode("chatgpt-clipper", "slow")
        self.mode("get-index", "slow")
        with mock.patch.object(uf, "MAX_TIMEOUTS", 2):
            res = self.scan(timeout=1)
        self.assertEqual(res["failed"]["chatgpt-clipper"], "gh 超过 1 秒没回应")     # 第 1 次超时只算这个仓库
        self.assertEqual(res["failed"]["get-index"], "gh 超过 1 秒没回应")
        self.assertEqual(res["failed"]["trainee-hub"], "gh 已有 2 次超过 1 秒没回应")   # 满 2 次后不再查
        self.assertFalse([c for c in self.calls() if "o/trainee-hub" in c])        # 第 3 个仓库没再调 gh
        lines, has = uf.render(res)
        self.assertTrue(has)
        self.assertIn("⚠️ 没查到（不是 0 条）：chatgpt-clipper、get-index——gh 超过 1 秒没回应", lines)

    def test_one_repo_fails_others_still_checked(self):
        self.mode("chatgpt-clipper", "gone")
        res = self.scan()
        self.assertEqual(list(res["failed"]), ["chatgpt-clipper"])
        self.assertIn("Could not resolve to a Repository", res["failed"]["chatgpt-clipper"])   # 不当成网络问题停下
        self.assertEqual([s["repo"] for s in res["stale"]], ["get-index"])
        self.assertEqual(len(res["dups"]), 1)
        lines, _ = uf.render(res)
        self.assertIn("开着超过 3 天的修复类 PR：", lines)
        self.assertTrue(any(l.startswith("⚠️ 没查到（不是 0 条）：chatgpt-clipper——gh 出错（GraphQL: Could not") for l in lines))

    def test_output_not_json(self):
        self.mode("get-index", "notjson")
        res = self.scan()
        self.assertEqual(list(res["failed"]), ["get-index"])
        self.assertTrue(res["failed"]["get-index"].startswith("gh 输出格式不对（"))
        self.put("get-index", [{"number": 1, "title": "修复"}])                    # 缺 createdAt 也不当 0 条
        (self.tmp / "mode-get-index").unlink()
        self.assertTrue(self.scan()["failed"]["get-index"].startswith("gh 输出格式不对（KeyError"))

    def test_malformed_fields_only_fail_that_repo(self):
        # JSON 合法但字段畸形：createdAt 是 null、开得不久的 PR 缺 number、number 是字符串，都只算这个仓库没查到，不崩
        for prs, kind in (([pr(1, "修复", None)], "TypeError"),
                          ([{"title": "新功能", "createdAt": "2026-11-19T00:00:00Z"}, pr(2, "x", "2026-11-19T00:00:00Z")], "KeyError"),
                          ([pr("3", "修复", "2026-11-01T00:00:00Z")], "TypeError"),
                          (["不是对象"], "TypeError")):
            self.put("get-index", prs)
            res = self.scan()
            self.assertEqual(list(res["failed"]), ["get-index"], prs)
            self.assertTrue(res["failed"]["get-index"].startswith(f"gh 输出格式不对（{kind}"), res["failed"]["get-index"])
            self.assertEqual(len(res["dups"]), 1)                                     # 其他仓库照查
            lines, has = uf.render(res)
            self.assertTrue(has)

    def test_non_utf8_diff_does_not_crash(self):
        # diff 里带 GBK 字节：换成替换符照常比较，不抛 UnicodeDecodeError
        gbk = diff(("legacy.txt", ["+旧编码的一行说明文字，足够长"])).encode("gbk")
        (self.tmp / "trainee-hub-79.diff").write_bytes(diff(CI).encode("utf-8") + gbk)
        res = self.scan()
        self.assertEqual(res["failed"], {})
        self.assertEqual(res["partial"], {})
        self.assertEqual(res["dups"][0]["prs"], [77, 78, 79, 80])

    def test_one_diff_missing(self):
        (self.tmp / "trainee-hub-79.diff").unlink()
        res = self.scan()
        self.assertEqual(res["failed"], {})
        self.assertEqual(res["dups"][0]["prs"], [77, 78, 80])
        lines, _ = uf.render(res)
        self.assertIn("⚠️ trainee-hub 只查了一部分：#79 的改动没取到（gh 出错（HTTP 406: Sorry, the diff exceeded the maximum "
                      "number of lines (20000)）），重复改动没比它", lines)

    def test_list_limit_reached(self):
        self.repos = [("get-index", "o/get-index")]
        self.put("get-index", [pr(n, "新功能", "2026-11-18T00:00:00Z") for n in range(1, 4)])
        with mock.patch.object(uf, "LIST_LIMIT", 3):
            res = self.scan()
        self.assertEqual(res["partial"]["get-index"][0], "开着的 PR 到了 3 个上限，可能没列全")
        self.assertTrue(uf.render(res)[1])

    def test_roster(self):
        roster = self.tmp / "projects.json"
        roster.write_text(json.dumps({"projects": [{"id": "x", "github": "o/b"}, {"id": "y"}, {"id": "z", "github": "o/a"},
                                                   {"id": "x2", "github": "o/b"}]}), encoding="utf-8")
        self.assertEqual(uf.roster_repos(roster), ([("a", "o/a"), ("b", "o/b")], None))
        roster.write_text("{坏的", encoding="utf-8")
        res = uf.collect(roster, NOW, uf.Gh(str(self.gh)))
        self.assertEqual(self.calls(), [])
        lines, has = uf.render(res)
        self.assertTrue(has)
        self.assertTrue(lines[1].startswith(f"⚠️ 本期没查到（不是 0 条）：项目名册 {roster} 读不了（JSONDecodeError"))
        self.assertEqual(uf.render(uf.collect(self.tmp / "没有.json", NOW, uf.Gh(str(self.gh))))[1], True)


class FakeTime:
    """假时钟加假 gh：每次调用按 cost(参数) 走掉几秒，超过给它的时限就抛 TimeoutExpired，不真等。
    并发时按结束时间先后放行：等该同时在跑的都到齐了（最多 workers 个），才把时钟拨到最早结束的那个。
    一直等不到齐（没有并发）就改成来一个放一个，免得卡死。"""
    SETTLE = 10                                                      # 真实秒数，只在没有并发时等一次

    def __init__(self, prs, cost, diffs=None, workers=1, budget=45):
        self.now, self.prs, self.cost, self.diffs, self.calls = 1000.0, prs, cost, diffs or {}, []
        self.workers, self.end = workers, 1000.0 + budget
        self.cond, self.running, self.gave_up = threading.Condition(), [], False
        self.left = {"list": len(prs), "diff": 0}
        self.peak, self.finished = {"list": 0, "diff": 0}, []

    def monotonic(self):
        return self.now

    def ready(self, me):
        if me != min(self.running):
            return False
        want = min(self.workers, self.left["list"] or self.left["diff"])
        return self.gave_up or self.now >= self.end or len(self.running) >= want

    def run(self, cmd, timeout=None, **_):
        args = cmd[1:]
        kind, repo, cost = args[1], args[args.index("-R") + 1].split("/")[-1], self.cost(args)
        with self.cond:
            me = (self.now + min(cost, timeout), len(self.calls))
            self.calls.append({"args": args, "at": self.now - 1000.0, "timeout": timeout})
            self.running.append(me)
            self.peak[kind] = max(self.peak[kind], len(self.running))
            self.cond.notify_all()
            while not self.ready(me):
                if not self.cond.wait(self.SETTLE):
                    self.gave_up = True
            self.running.remove(me)
            self.now = max(self.now, me[0])
            self.left[kind] -= 1
            self.finished.append(me[1])
            if kind == "list" and cost <= timeout and len(self.prs[repo]) >= 2:
                self.left["diff"] += len(self.prs[repo])
            self.cond.notify_all()
        if cost > timeout:
            raise subprocess.TimeoutExpired(cmd, timeout)
        out = json.dumps(self.prs[repo]) if kind == "list" else self.diffs.get((repo, int(args[2])), diff(TINY))
        return subprocess.CompletedProcess(cmd, 0, out, "")


class Budget(unittest.TestCase):
    """整次扫描的总时限（PR 274 第 1 轮审查 P1-01）：周卡发出前同步调用它，超了 Hermes 的前台时限整张卡都发不出去。"""
    BUDGET = 45
    WHY = "超过总时限 45 秒"

    def scan(self, cost, repos=9, prs=3, diffs=None, workers=1, timeout=None):
        """workers=1：逐个查，结果只由时间决定，用来核对总时限；并发另见 Parallel。"""
        names = [f"r{k}" for k in range(1, repos + 1)]
        rows = [pr(n, "新功能", "2026-11-18T23:00:00Z") for n in range(1, prs + 1)]
        self.t = FakeTime({n: rows for n in names}, cost, diffs, workers)
        with mock.patch("time.monotonic", self.t.monotonic), mock.patch.object(uf.subprocess, "run", self.t.run), \
                mock.patch.object(uf, "PARALLEL", workers, create=True):
            self.gh = uf.Gh("gh", timeout)
            res = uf.scan([(n, f"o/{n}") for n in names], NOW, self.gh)
        self.spent = self.t.now - 1000.0
        return res

    def check_honest(self, res):
        """总耗时、每次的时限都不超过预算；没查和没查完的仓库都标了原因，其余的确实每个 PR 都取到了。"""
        self.assertLessEqual(self.spent, self.BUDGET)
        for c in self.t.calls:
            self.assertLessEqual(c["timeout"], self.BUDGET - c["at"], c)
        for name in res["repos"]:
            got = [c["args"][:2] for c in self.t.calls if f"o/{name}" in c["args"]]
            if name not in res["failed"] and name not in res["partial"]:
                self.assertEqual(got, [["pr", "list"]] + [["pr", "diff"]] * 3, name)
        lines, has = uf.render(res)
        self.assertTrue(has)
        self.assertNotIn("都查了", "\n".join(lines))
        return lines

    def test_every_call_slow_but_none_times_out(self):
        res = self.scan(lambda a: 2.4)                                  # 36 次 × 2.4 秒，全查完要 86 秒
        lines = self.check_honest(res)
        marked = {**res["failed"], **{k: "；".join(v) for k, v in res["partial"].items()}}
        self.assertTrue(marked)
        for name, why in marked.items():
            self.assertIn(self.WHY, why, name)
        self.assertEqual(len([l for l in lines if l.startswith("⚠️") and self.WHY in l]),
                         len(res["partial"]) + (1 if res["failed"] else 0))
        done = len(res["repos"]) - len(marked)
        self.assertIn(f"多个开着的 PR 里重复的同一处改动：没有（查了 {done} 个仓库）", lines)      # 没比完的仓库不算进「查了」

    def test_lists_come_before_diffs(self):
        # 时间不够查全时，先保证每个仓库的 PR 列表（开着超过 3 天的修复）都查到，不让名册里靠后的仓库每周都轮不到
        res = self.scan(lambda a: 2.4)
        kinds = [c["args"][1] for c in self.t.calls]
        self.assertEqual(kinds[:9], ["list"] * 9)
        self.assertEqual(res["failed"], {})
        self.assertEqual(sorted(res["partial"]), ["r4", "r5", "r6", "r7", "r8", "r9"])
        self.assertEqual(res["partial"]["r9"], [f"从 #1 起的改动没取到（{self.WHY}），重复改动没比完"])

    def test_one_call_hangs(self):
        res = self.scan(lambda a: 999 if a[:2] == ["pr", "list"] and "o/r1" in a else 0.5)
        self.check_honest(res)
        self.assertRegex(res["failed"]["r1"], r"^gh 超过 \d+ 秒没回应$")   # 一次卡住只算这个仓库，时间还够，其余照查
        self.assertEqual((list(res["failed"]), res["partial"]), (["r1"], {}))

    def test_hang_cut_short_by_budget(self):
        # 前面已用掉 40 秒，这时卡住：只等剩下的 5 秒，原因写总时限，不写「超过 N 秒没回应」
        res = self.scan(lambda a: 10 if a[:2] == ["pr", "list"] and "o/r5" not in a else 999, prs=1)
        self.assertEqual(self.spent, self.BUDGET)
        self.assertEqual(self.t.calls[-1]["timeout"], 5)
        self.assertEqual(res["failed"], {f"r{k}": self.WHY for k in range(5, 10)})

    def test_no_call_after_budget_is_used_up(self):
        res = self.scan(lambda a: 15, prs=1)                             # 3 次正好用完 45 秒：第 3 次的结果照用
        self.assertEqual(len(self.t.calls), 3)
        self.assertEqual(res["failed"], {f"r{k}": self.WHY for k in range(4, 10)})
        with mock.patch("time.monotonic", self.t.monotonic), mock.patch.object(uf.subprocess, "run", self.t.run):
            with self.assertRaises(uf.GhError) as e:
                self.gh.run(["pr", "list", "-R", "o/r1"])
        self.assertTrue(e.exception.stop)
        self.assertEqual(len(self.t.calls), 3)
        lines, _ = uf.render(res)
        self.assertIn(f"⚠️ 没查到（不是 0 条）：r4、r5、r6、r7、r8、r9——{self.WHY}", lines)

    def test_unfinished_compare_is_not_shown_as_none(self):
        # 只有一个仓库，列表取到了、改动没取完：不能写「重复的同一处改动：没有」
        res = self.scan(lambda a: 15, repos=1, prs=4)
        self.assertEqual(res["partial"], {"r1": [f"从 #3 起的改动没取到（{self.WHY}），重复改动没比完"]})
        lines, has = uf.render(res)
        self.assertTrue(has)
        self.assertFalse([l for l in lines if l.startswith("多个开着的 PR 里重复的同一处改动：没有")], lines)
        self.assertIn(f"⚠️ r1 只查了一部分：从 #3 起的改动没取到（{self.WHY}），重复改动没比完", lines)


class Parallel(Budget):
    """有上限的并发（第 2 轮审查前补）：逐个查时 45 秒平时就查不全。"""

    def scan(self, cost, workers=4, **kw):
        return super().scan(cost, workers=workers, **kw)

    def test_at_most_four_at_once(self):
        self.scan(lambda a: 2.4)
        self.assertEqual(self.t.peak, {"list": 4, "diff": 4})

    def test_limit_is_four_by_default(self):
        self.assertEqual(getattr(uf, "PARALLEL", None), 4)

    def test_every_call_slow_but_none_times_out(self):
        # 同样 36 次 × 2.4 秒，逐个查要 86 秒、比不完；4 个同时在预算内比完
        res = self.scan(lambda a: 2.4)
        self.assertEqual((res["failed"], res["partial"]), ({}, {}))
        self.assertEqual(len(self.t.calls), 36)
        self.assertLessEqual(self.spent, self.BUDGET)
        self.assertEqual(uf.render(res)[1], False)

    def test_lists_come_before_diffs(self):
        self.scan(lambda a: 2.4)
        self.assertEqual([c["args"][1] for c in self.t.calls], ["list"] * 9 + ["diff"] * 27)

    def test_no_call_after_budget_is_used_up(self):
        res = self.scan(lambda a: 15)                                     # 9 个列表 3 轮正好 45 秒，diff 一个都不发起
        self.assertEqual([c["args"][1] for c in self.t.calls], ["list"] * 9)
        self.assertEqual(self.spent, self.BUDGET)
        self.assertEqual(res["failed"], {})
        self.assertEqual(res["partial"], {f"r{k}": [f"从 #1 起的改动没取到（{self.WHY}），重复改动没比完"] for k in range(1, 10)})
        self.check_honest(res)

    def test_hang_cut_short_by_budget(self):
        # 只有 r1 的 #1 卡住：等到总时限为止；后面的 #2、#3 已经取到，不能写成「从 #1 起」都没取到
        res = self.scan(lambda a: 999 if a[1] == "diff" and a[2] == "1" and "o/r1" in a else 1, timeout=100)
        self.assertEqual(self.spent, self.BUDGET)
        self.assertEqual((res["failed"], res["partial"]), ({}, {"r1": [f"#1 的改动没取到（{self.WHY}），重复改动没比完"]}))

    def test_unfinished_compare_is_not_shown_as_none(self):
        res = self.scan(lambda a: 15 if a[1] == "list" else 999, repos=1, prs=5, timeout=100)
        self.assertEqual(res["partial"], {"r1": [f"从 #1 起的改动没取到（{self.WHY}），重复改动没比完"]})
        self.assertEqual(len(self.t.calls), 5)                            # 1 个列表、4 个 diff；第 5 个没发起
        self.assertFalse([l for l in uf.render(res)[0] if l.startswith("多个开着的 PR 里重复的同一处改动：没有")])

    def test_result_does_not_depend_on_finish_order(self):
        diffs = {(f"r{k}", n): diff(CI) if n != 2 else diff(TINY) for k in (2, 5, 8) for n in (1, 2, 3)}
        want = None
        for seed in range(5):
            rnd = random.Random(seed)
            cost = {(a, r, n): rnd.uniform(0.1, 3) for a in ("list", "diff") for r in range(1, 10) for n in range(4)}
            res = self.scan(lambda a: cost[a[1], int(a[a.index("-R") + 1][3:]), int(a[2]) if a[1] == "diff" else 0], diffs=diffs)
            self.assertNotEqual(self.t.finished, sorted(self.t.finished))      # 确实是乱序完成的
            self.assertEqual([(d["repo"], d["prs"]) for d in res["dups"]], [("r2", [1, 3]), ("r5", [1, 3]), ("r8", [1, 3])])
            want = want or (json.dumps(res), uf.render(res))
            self.assertEqual((json.dumps(res), uf.render(res)), want)          # 连字典里仓库的先后都一样

    def test_timeouts_at_the_same_moment(self):
        # 4 个同时超时：计数不丢，之后不再发起；真等过的写「超过 15 秒」，没发起的写「已有 2 次」，不看谁先谁后
        barrier, lock, tried = threading.Barrier(4), threading.Lock(), []

        def run(cmd, timeout=None, **_):
            with lock:
                tried.append(cmd[cmd.index("-R") + 1].split("/")[-1])
                early = len(tried) <= 4
            if early:
                try:
                    barrier.wait(5)
                except threading.BrokenBarrierError:
                    pass
            raise subprocess.TimeoutExpired(cmd, timeout)
        names = [f"r{k}" for k in range(1, 13)]
        with mock.patch.object(uf.subprocess, "run", run):
            gh = uf.Gh("gh")
            res = uf.scan([(n, f"o/{n}") for n in names], NOW, gh)
        self.assertIn(len(tried), (4, 5))                                  # 第 1 个超时的线程可能赶在计到 2 之前又领了一个
        self.assertEqual(gh.timeouts, len(tried))
        self.assertEqual(res["failed"], {n: "gh 超过 15 秒没回应" if n in tried else "gh 已有 2 次超过 15 秒没回应" for n in names})

    def test_running_calls_are_killed_at_the_deadline(self):
        # 真的起子进程：到总时限时 4 个都还在跑，要一起结束掉，不等它们自己跑完
        tmp = Path(tempfile.mkdtemp(prefix="dt-unmerged-"))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tmp)], check=False)
        exe = tmp / "gh"
        exe.write_text(f'#!/bin/sh\necho $$ >> "{tmp}/pids"\nexec /bin/sleep 60\n', encoding="utf-8")
        exe.chmod(0o755)
        names = [f"r{k}" for k in range(1, 7)]
        with mock.patch.object(uf, "SCAN_BUDGET", 3):
            t = time.monotonic()
            res = uf.scan([(n, f"o/{n}") for n in names], NOW, uf.Gh(str(exe)))
            spent = time.monotonic() - t
        self.assertLess(spent, 15)
        self.assertEqual(res["failed"], {n: "超过总时限 3 秒" for n in names})
        pids = [int(x) for x in (tmp / "pids").read_text().split()]
        self.assertEqual(len(pids), 4)
        for pid in pids:
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)


if __name__ == "__main__":
    unittest.main()
