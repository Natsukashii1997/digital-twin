"""合并执行器整改（#537）自测：私有仓库的必过检查、会不会自己好的区分、等 CI、断网重试、提交标题、交出记录、待签的新规则。
夹具同 test_merge_auto（真 git 临时仓库、假 gh、假 lark-cli），不联网、不碰真实仓库和记录。"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import contextlib
import fcntl
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import actions  # noqa: E402
import merge_act as A  # noqa: E402
import merge_officer as mo  # noqa: E402
import merge_policy as MP  # noqa: E402
from test_merge_act import ACT, Fixture, sh  # noqa: E402
from test_merge_auto import EOF_NET, AutoTools  # noqa: E402

MP_CLI = HERE.parent / "merge_policy.py"
CI = lambda status, conclusion="": [{"name": "test", "status": status, "conclusion": conclusion}]  # noqa: E731
RUNNING = {"statusCheckRollup": CI("IN_PROGRESS"), "mergeStateStatus": "UNSTABLE"}
PASSED = {"statusCheckRollup": CI("COMPLETED", "SUCCESS"), "mergeStateStatus": "CLEAN"}
FAILED = {"statusCheckRollup": CI("COMPLETED", "FAILURE"), "mergeStateStatus": "UNSTABLE"}


class Flow(AutoTools, unittest.TestCase):
    def put(self, name, value=""):
        (self.fake / name).write_text(value if isinstance(value, str) else json.dumps(value))

    def protection(self, need, rules=None, private=("o/app",)):
        self.put("protection.json", {"o/app": need})
        self.put("rules.json", {"o/app": [] if rules is None else rules})
        self.put("private.json", list(private))

    def register(self, checks):
        """在名册里给 app 登记 required_checks（提交并推到主分支）。"""
        roster = json.loads(self.roster.read_text())
        roster["projects"][0]["required_checks"] = checks
        self.set_roster(roster)

    def attempts(self):
        f = self.dir / "attempts.jsonl"
        return [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []

    def stopped(self, code, *said, ref="app#5", args=()):
        r = self.auto(ref, *args)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        for text in said:
            self.assertIn(text, r.stdout)
        self.assertEqual(self.merges_called(), [])
        return r.stdout

    # ---------- 免费账号的私有仓库（trainee-hub L-26） ----------

    def test_private_repo_uses_registered_checks(self):
        """GitHub 明说没有分支保护和规则集、仓库确实是私有的、名册登记了必过检查：检查真的成功就合。"""
        self.sign()
        self.protection("plan", "plan")
        self.register([{"context": "test", "app_id": 15368}])
        r = self.auto()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.merges_called()), 1)

    def test_private_repo_registered_checks_are_as_strict(self):
        """登记的检查和分支保护同一个标准：跳过的、没跑的、别的应用发的同名检查，都不算。"""
        self.sign()
        self.protection("plan", "plan")
        self.register([{"context": "test", "app_id": 15368}])
        ok = {"name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS"}
        for checks, why in ((CI("COMPLETED", "SKIPPED") + [ok], "test（SKIPPED）"), ([ok], "test（没跑）")):
            with self.subTest(why=why):
                self.update_pr(statusCheckRollup=checks)
                self.stopped(4, "项目名册登记的必过检查没有真正跑成功：" + why)
        self.update_pr(**PASSED)
        self.put("check_runs.json", {"o/app": {"total_count": 1, "check_runs": [
            {"name": "test", "status": "completed", "conclusion": "success", "app": {"id": 999}}]}})
        self.stopped(4, "test（没有要求的应用 15368 发的）")

    def test_private_repo_without_registration_stops(self):
        """没登记、写法不对都停，说清要去登记、不说会再试；一个字段都不少。"""
        self.sign()
        self.protection("plan", "plan")
        out = self.stopped(4, "免费账号的私有仓库没有分支保护", "没登记它的 required_checks", "projects.json 给它登记", "干等不会好")
        self.assertNotIn("权限不足", out)
        for bad in ([], ["test"], [{"context": "test"}], [{"context": "", "app_id": 15368}], [{"context": "test", "app_id": "15368"}],
                    [{"context": "test", "app_id": True}], [{"context": "test", "app_id": -1}], {"test": 15368},
                    [{"context": "test", "app_id": 15368, "optional": True}]):
            with self.subTest(bad=bad):
                self.register(bad)
                self.stopped(4, "required_checks 写法不对")

    def test_other_403_is_not_taken_as_no_plan(self):
        """真正的权限不足（令牌范围不够、被组织限制），哪怕名册登记了、仓库也是私有的，照旧按权限不足停。"""
        self.sign()
        self.register([{"context": "test", "app_id": 15368}])
        for said in ("403", "gh: Must have admin rights to Repository. (HTTP 403)",
                     "gh: Resource protected by organization SAML enforcement. You must grant your OAuth token access. (HTTP 403)",
                     "gh: Upgrade to GitHub Pro to do something else. (HTTP 403)"):
            with self.subTest(said=said):
                self.protection(said, "plan")
                self.stopped(4, "权限不足")
        self.protection("plan", "gh: Resource not accessible by integration (HTTP 403)")     # 一个接口说没有、另一个说没权限
        self.stopped(4, "权限不足")

    def test_no_plan_on_public_repo_stops(self):
        """GitHub 说没有这项功能，可仓库是公开的：对不上，不拿名册登记的顶。"""
        self.sign()
        self.protection("plan", "plan", private=())
        self.register([{"context": "test", "app_id": 15368}])
        self.stopped(4, "它又不是私有仓库")

    def test_registration_never_loosens_protected_repo(self):
        """有保护的公开仓库行为不变：名册里登记了什么都不看，照 GitHub 上的要求核；没开保护的照旧停。"""
        self.sign()
        self.register([{"context": "test", "app_id": 15368}])
        self.protection(["test", "build"], private=())
        self.stopped(4, "分支保护要求的检查没有真正跑成功：build（没跑）")
        self.protection(None, private=())
        self.stopped(4, "main 没开分支保护")
        self.protection(None)                                   # 私有、有这项功能（付费账号）、只是没开：也停
        self.stopped(4, "main 没开分支保护")

    def test_private_repo_still_honours_the_endpoint_that_works(self):
        """一个接口说没有这项功能、另一个读到了要求：两边合在一起，登记的不顶替读到的。"""
        self.sign()
        self.register([{"context": "test", "app_id": 15368}])
        self.protection("plan", [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "e2e"}]}}])
        self.stopped(4, "e2e（没跑）")

    def test_roster_pr_changing_required_checks_needs_owner(self):
        """加、改、删 required_checks 都要常浩回「合并」（#489 的 EXEC_FIELDS）。"""
        self.sign()
        self.register([{"context": "test", "app_id": 15368}])
        self.base = sh(self.main, "rev-parse", "HEAD")
        for change in ([{"context": "lint", "app_id": 15368}], None):
            with self.subTest(change=change):
                roster = json.loads(self.roster.read_text())
                roster["projects"][0]["required_checks"] = change
                if change is None:
                    del roster["projects"][0]["required_checks"]
                head = self.pr_commit(5, {"projects.json": json.dumps(roster)})
                self.update_pr(headRefOid=head, baseRefOid=self.base, files=[{"path": "projects.json"}])
                self.stopped(3, "改了项目名册", "required_checks")

    def test_roster_history_survives_required_checks(self):
        """名册提交历史（算绕过用）里有 required_checks 的版本照样读得懂。"""
        self.assertIsNotNone(MP._roster_list([{"id": "a", "category": "活跃", "github": "o/a", "path": "p", "main": "main",
                                              "required_checks": [{"context": "test", "app_id": 1}]}]))

    # ---------- 会不会自己好 ----------

    def test_soon_or_needs_work_are_told_apart(self):
        """CI 在跑、刚推还没检查、GitHub 出错：返回 2、说会再试。冲突、草稿、CI 红、清单、落后：返回 4、说干等不会好、要做什么。"""
        self.sign()
        for change, code, why in ((RUNNING, 2, "CI 还在跑"), ({"statusCheckRollup": []}, 2, "没有任何 CI 检查结果"),
                                  ({"mergeStateStatus": "UNSTABLE"}, 2, "合并状态是 UNSTABLE"),
                                  (FAILED, 4, "CI 没过：test"), ({"isDraft": True}, 4, "草稿"),
                                  ({"mergeable": "CONFLICTING", "mergeStateStatus": "DIRTY"}, 4, "冲突"),
                                  ({"mergeStateStatus": "BLOCKED"}, 4, "合并状态是 BLOCKED")):
            with self.subTest(why=why):
                self.update_pr(**{**PASSED, "isDraft": False, "mergeable": "MERGEABLE", **change})
                out = self.stopped(code, why, "已登记交出")
                self.assertEqual("干等不会好" in out, code == 4)
                self.assertEqual("--wait" in out, code == 2)
                self.assertNotIn("{again}", out)
                self.assertEqual(len(self.handoffs()), 1)
        self.update_pr(**PASSED, isDraft=False, mergeable="MERGEABLE")
        self.guard(1, "PR 正文没有脚本生成的改动清单。\n")
        self.stopped(4, "改动清单", "干等不会好")

    def test_unpushed_main_needs_work(self):
        self.sign()
        sh(self.main, "commit", "-q", "--allow-empty", "-m", "没推的")
        self.stopped(4, "有 1 个没推的提交", "干等不会好")

    def test_ended_pr_is_not_retried(self):
        """PR 已经在别处合并或关掉：清掉登记，不说会再试。"""
        self.sign()
        for state, why in (("CLOSED", "PR 已经关闭"), ("MERGED", "PR 已经合并了")):
            with self.subTest(state=state):
                self.update_pr(**RUNNING, state="OPEN")
                self.auto()
                self.assertEqual(len(self.handoffs()), 1)
                self.update_pr(state=state)
                out = self.stopped(1, why)
                self.assertNotIn("再试", out)
                self.assertEqual(self.handoffs(), [])

    def test_merged_by_patrol_counts_as_done(self):
        """巡视先合了（或重复跑同一条命令）：说已经合了、返回 0，不发第二次请求；交出的是另一个版本就不算。"""
        self.sign()
        self.assertEqual(self.auto().returncode, 0)
        r = self.auto(f"app#5@{self.head[:7]}")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("之前已经按策略合并了", r.stdout)
        self.assertEqual(len(self.merges_called()), 1)
        r = self.auto("app#5@0000000")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("和交出的版本不一样", r.stdout)

    # ---------- 等 CI（auto --wait） ----------

    def wait(self, ref=None, minutes="5", **env):
        return self.cli(ACT, "auto", ref or f"app#5@{self.head}", "--wait", minutes, env={"DT_MERGE_WAIT_STEP": "0.05", **env})

    def after(self, n, **change):
        self.put("after_views.json", {"n": n, "change": change})

    def test_wait_merges_once_ci_passes(self):
        self.sign()
        self.update_pr(**RUNNING)
        self.after(4, **PASSED)
        r = self.wait()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("在等", r.stdout)
        self.assertEqual(r.stdout.count("还不能合"), 1)              # 同一个原因只说一次
        self.assertEqual((self.state(), len(self.merges_called()), self.handoffs()), ("MERGED", 1, []))

    def test_wait_stops_when_it_needs_work(self):
        """等的时候 CI 红了：马上返回 4，不等到时间用完；一开始就有冲突的根本不等。"""
        self.sign()
        self.update_pr(**RUNNING)
        self.after(4, **FAILED)
        r = self.wait()
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertIn("CI 没过：test", r.stdout)
        self.update_pr(**PASSED)
        self.update_pr(mergeable="CONFLICTING", mergeStateStatus="DIRTY")
        r = self.wait()
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertNotIn("在等", r.stdout)
        self.assertEqual(self.merges_called(), [])

    def test_wait_never_merges_a_later_version(self):
        """等的时候 PR 又推了新提交：停下，不合没交出过的版本。"""
        self.sign()
        self.update_pr(**RUNNING)
        new = self.pr_commit(5, {"docs/b.md": "新的\n"})
        self.after(4, headRefOid=new, **PASSED)
        r = self.wait()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"不是交出的 {self.head[:7]}", r.stdout)
        self.assertEqual(self.merges_called(), [])

    def test_wait_needs_a_version(self):
        """#538 审查 P1-01：没写版本号就等，第一次没读成的话，第二次会把等待期间才推的版本当成交出的那版合掉。"""
        self.sign()
        r = self.wait("app#5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("--wait 要写明版本", r.stdout)
        self.assertEqual((self.merges_called(), self.handoffs(), self.calls()), ([], [], []))

    def test_wait_after_failed_first_try_still_refuses_a_later_version(self):
        """第一次断网、PR 都没读到，等的时候推了新提交：第二次照样只认交出的那版。"""
        self.sign()
        self.put("contents_flaky", "4")
        old = self.head
        new = self.pr_commit(5, {"docs/b.md": "新的\n"})
        self.update_pr(headRefOid=new)
        r = self.wait(f"app#5@{old}")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"不是交出的 {old[:7]}", r.stdout)
        self.assertEqual(self.merges_called(), [])

    def test_wait_gives_up_on_time_and_keeps_handoff(self):
        self.sign()
        self.update_pr(**RUNNING)
        r = self.wait(minutes="0.01")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("已登记交出", r.stdout)
        self.assertEqual(len(self.handoffs()), 1)

    def test_wait_rides_out_network(self):
        """一开始连名册都读不到、后来好了：照样等到、照样合。"""
        self.sign()
        self.put("contents_flaky", "4")                          # 一次读名册最多试 3 次：第一次交出必然读不到
        r = self.wait()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("取不到 GitHub 上最新的项目名册", r.stdout)
        self.assertEqual(len(self.merges_called()), 1)

    def test_wait_rides_out_a_busy_lock(self):
        """等锁超时（别的合并或巡视正在跑）：接着等，锁放开后照样合。"""
        self.sign()
        self.dir.mkdir(exist_ok=True)
        lock = open(self.dir / "auto.lock", "w")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)
        out = self.tmp / "wait.out"
        with open(out, "w") as f:
            p = subprocess.Popen([sys.executable, "-B", str(ACT), "auto", f"app#5@{self.head}", "--wait", "5"], stdout=f, stderr=f,
                                 env=self.env({"DT_MERGE_WAIT_STEP": "0.05", "DT_MERGE_LOCK_WAIT": "0.2"}))
        self.addCleanup(lambda: (p.kill(), p.wait()))
        self.wait_for(lambda: "等锁超过" in out.read_text(), "说清在等锁")
        self.assertEqual(self.merges_called(), [])
        fcntl.flock(lock, fcntl.LOCK_UN)
        self.assertEqual(p.wait(240), 0, out.read_text())
        self.assertEqual(len(self.merges_called()), 1)

    def test_wait_does_not_sit_on_a_broken_file(self):
        """#538 审查 P2-02：登记文件坏了要人工核对，不干等到时间用完。"""
        self.sign()
        (self.dir / "handoffs.json").write_text("不是 JSON")
        r = self.wait(minutes="60")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("在等", r.stdout)
        self.assertEqual(self.merges_called(), [])

    def test_wait_without_any_check_needs_a_person(self):
        """#538 审查 P2-05：等了一阵还一项检查都没有，返回 4、说 CI 没被触发，不说成「会自己好」。"""
        said = io.StringIO()
        with unittest.mock.patch.object(A, "auto_once", return_value={"status": "waiting", "why": "x", "repo": "o/app", "text": "t"}), \
                unittest.mock.patch.object(A, "wait_ready", return_value=None), contextlib.redirect_stdout(said):
            self.assertEqual(A.cmd_auto(f"app#5@{self.head}", "会话", 60), 4)
        self.assertIn("CI 没被触发", said.getvalue())

    def test_wait_does_not_sit_on_a_repo_without_ci(self):
        """推上去好一阵了还一项检查都没有：不再等。CI 还有没跑完的，继续看。"""
        views = [{"state": "OPEN", "headRefOid": "a" * 40, "statusCheckRollup": c} for c in (CI("IN_PROGRESS"), [], [])]
        clock = unittest.mock.Mock(monotonic=unittest.mock.Mock(side_effect=[0, 30, 100, 200, 400, 400]))
        with unittest.mock.patch.object(A, "time", clock), unittest.mock.patch.object(A, "gh_read", side_effect=views):
            self.assertIsNone(A.wait_ready("o/app", "5", "a" * 40, 0, 3600))

    # ---------- 断网 ----------

    def test_roster_unreachable_is_not_uncovered(self):
        """读不到 GitHub 上的名册，不再说成「不在覆盖范围」、不返回 3（3 的意思是要常浩决定）。"""
        self.sign()
        for said in ("", "gh: Server Error (HTTP 502)", "gh: API rate limit exceeded for user ID 1. (HTTP 403)"):       # 限流：#538 审查 P2-01
            with self.subTest(said=said):
                self.put("contents_fail", said)
                out = self.stopped(1, "取不到 GitHub 上最新的项目名册", "只是这次没读到")
                self.assertNotIn("不在合并执行器覆盖范围里", out)
        r = self.cli(ACT, "revert", "app#5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("只是这次没读到", r.stdout)
        (self.fake / "contents_fail").write_text("gh: Not Found (HTTP 404)")         # 不是断网：照旧当名册不可信
        self.stopped(3, "这个仓库不在合并执行器覆盖范围里")

    def test_roster_read_is_retried(self):
        self.sign()
        self.put("contents_flaky", "2")
        r = self.auto()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_roster_lost_before_merging_keeps_handoff(self):
        """判定之后、发请求之前断了网：交出登记留着，等巡视再试。"""
        self.sign()
        self.put("contents_later.json", {"n": 2, "content": None})       # 入口、判覆盖各读一次，发请求前那次读不到
        self.stopped(2, "取不到 GitHub 上最新的项目名册", "已登记交出")
        self.assertEqual(len(self.handoffs()), 1)
        self.assertNotIn("intent", self.events())

    def test_gh_login_blip_and_5xx_are_retried(self):
        """gh 偶发取不到登录、GitHub 5xx：只读请求隔几秒再读就好；一直是这样才停。"""
        self.sign()
        for msg in ("HTTP 401: Requires authentication (https://api.github.com/graphql)", "HTTP 502: 502 Bad Gateway (https://api.github.com/graphql)",
                    "To get started with GitHub CLI, please run:  gh auth login"):
            with self.subTest(msg=msg):
                self.update_pr(state="OPEN", mergeCommit=None)
                self.gh_fails(view={"n": 9, "msg": msg})
                self.stopped(1, "已自动重试 2 次")
                self.gh_fails(view={"n": 2, "msg": msg})
                self.update_pr(**RUNNING)
                self.stopped(2, "CI 还在跑")
                self.update_pr(**PASSED)

    def test_unknown_merge_state_is_read_again(self):
        """GitHub 头一次常回 UNKNOWN（还没算），再读就有了：不用会话再交一次。"""
        self.sign()
        self.put("unknown_views", "2")
        r = self.auto()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def git_shim(self, said, n):
        """PATH 里放一个假 git：前 n 次 fetch 报 said，别的照真 git 走。"""
        d = self.tmp / "bin"
        d.mkdir(exist_ok=True)
        (d / "left").write_text(str(n))
        (d / "git").write_text(f"#!/bin/sh\nn=$(cat '{d}/left')\n"
                               f"case \" $* \" in *\" fetch \"*) if [ \"$n\" -gt 0 ]; then echo $((n-1)) > '{d}/left'; "
                               f"echo {json.dumps(said)} >&2; exit 128; fi;; esac\nexec '{shutil.which('git')}' \"$@\"\n")
        (d / "git").chmod(0o755)
        return {"PATH": f"{d}:{os.environ['PATH']}"}

    def test_git_fetch_is_retried(self):
        """git fetch 断网、撞上别的 git 在写：再试；一直不行返回 2；别的错误不重试、返回 4。"""
        self.sign()
        net = "fatal: unable to access 'https://github.com/o/app.git/': Failed to connect to github.com port 443"
        for said, n, code, why in ((net, 9, 2, "连不上 GitHub"), ("error: cannot lock ref 'refs/remotes/origin/main'", 9, 2, "撞上另一个 git"),
                                   ("fatal: bad object refs/heads/x", 9, 4, "git fetch 出错"), (net, 2, 0, "已按策略合并")):
            with self.subTest(said=said, n=n):
                r = self.auto(env=self.git_shim(said, n))
                self.assertEqual(r.returncode, code, r.stdout + r.stderr)
                self.assertIn(why, r.stdout)

    # ---------- 提交标题（trainee-hub L-27） ----------

    def test_squash_title_is_the_pr_title_now(self):
        self.sign()
        self.update_pr(title="改过范围以后的标题  带两个空格")
        r = self.auto()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sh(self.remote, "log", "-1", "--format=%s", "main"), "改过范围以后的标题 带两个空格 (#5)")
        self.assertEqual(A.squash_title({"title": " ", "number": 5}), "")           # 没有标题：照旧由 GitHub 定
        self.assertEqual(A.squash_title({}), "")

    def test_card_merge_uses_pr_title_too(self):
        self.scan()
        self.update_pr(title="新标题")
        r = self.cli(ACT, "merge", self.ref)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        (merge,) = [c for c in self.calls() if c[:2] == ["pr", "merge"]]
        self.assertEqual(merge[merge.index("--subject") + 1], "新标题 (#5)")

    # ---------- 没合成的交出留痕，绕过记录带上它 ----------

    def test_attempts_are_recorded(self):
        self.sign()
        self.update_pr(**RUNNING)
        self.auto("app#5", "--by", "甲会话")
        self.update_pr(**PASSED, files=[{"path": ".env"}])
        self.auto()
        self.update_pr(files=[{"path": "docs/a.md"}])
        self.auto()                                              # 合成了的不记：账本里有
        got = self.attempts()
        self.assertEqual([(a["status"], a["by"], a["pr"], a["repo"], a["head"]) for a in got],
                         [("waiting", "甲会话", "5", "o/app", self.head), ("exception", "会话", "5", "o/app", None)])
        self.assertIn("CI 还在跑", got[0]["why"])
        self.assertIn(".env", got[1]["why"])

    def test_later_handover_does_not_hide_the_earlier_one(self):
        """#538 审查 P2-04：合并之后会话又交了一次，绕过记录仍带上合并之前那次。"""
        self.dir.mkdir(exist_ok=True)
        rows = [{"repo": "o/app", "pr": "5", "at": f"2026-11-07T{h}:00:00+08:00", "status": s, "by": "会话"} for h, s in (("09", "exception"), ("11", "gone"))]
        (self.dir / "attempts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        r = {"repo": "o/app", "pr": "5", "outcome_at": "2026-11-07T02:00:00Z"}                # 北京时间 10 点合的
        self.assertEqual(self.mp(A.handed_before, r)["handed"]["status"], "exception")
        self.assertEqual(self.mp(A.handed_before, {**r, "outcome_at": "2026-11-07T00:00:00Z"}), {})
        self.assertEqual(self.mp(MP.last_attempt, "o/app", 5)["status"], "gone")

    def test_wrong_arguments_do_not_look_like_waiting(self):
        """#538 审查 P3-01：参数顺序写反，返回码不能和「已登记，会自己好」一样。"""
        r = self.cli(ACT, "auto", "--wait", "app#5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("参数不对", r.stderr)

    def test_new_project_says_its_registered_checks(self):
        """#538 审查 P3-05：冻结的项目自带必过检查登记，转活跃时理由里说出来。"""
        p = {"id": "app", "github": "o/app", "category": "冻结", "required_checks": [{"context": "test", "app_id": 15368}]}
        said = mo.roster_changes(self.rules_now(), [p], [{**p, "category": "活跃"}])
        self.assertTrue(any("o/app 自带必过检查登记（test）" in w for w in said), said)

    def test_bypass_says_whether_it_was_handed_over(self):
        """例外交出过、之后手动合的，绕过记录里写着当时为什么没合；从没交出过的没有这一项。日报的事实快照也带上。"""
        self.sign()
        data = json.loads((self.fake / "prs.json").read_text())
        data["o/app"]["6"] = self.pr(6, "6" * 40, ["docs/b.md"])
        data["o/app"]["5"]["files"] = [{"path": ".env"}]
        self.set_prs(data)
        self.scan()
        self.auto()
        for n in (5, 6):
            self.update_pr(n, state="MERGED", mergedAt="2026-11-07T10:05:00Z", mergeCommit={"oid": "a" * 40})
        self.scan_at("2026-11-07T18:30:00+08:00")
        by = {b["pr"]: b for b in self.book() if b["event"] == "bypass"}
        self.assertEqual(sorted(by), ["5", "6"])
        self.assertEqual((by["5"]["handed"]["status"], by["5"]["handed"]["by"]), ("exception", "会话"))
        self.assertNotIn("handed", by["6"])
        with unittest.mock.patch.object(actions, "MERGE_BOOK", self.dir / "auto-merges.jsonl"):
            w = actions.pdaily_data.parse_ts("2026-11-07T00:00:00+08:00"), actions.pdaily_data.parse_ts("2026-11-08T00:00:00+08:00")
            self.assertEqual({b["pr"]: "handed" in b for b in actions.policy_book(w)["bypass"]}, {"5": True, "6": False})

    def test_unwritable_attempts_do_not_matter(self):
        self.sign()
        (self.dir / "attempts.jsonl").mkdir()
        self.update_pr(**RUNNING)
        self.stopped(2, "CI 还在跑")


class Staged(unittest.TestCase):
    """待签的新规则：没签之前旧规则照常有效，常浩签了才换上。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dt-staged-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.live, self.next = self.tmp / "merge_rules.json", self.tmp / "merge_rules.next.json"
        self.live.write_text((HERE.parent / "merge_rules.json").read_text(encoding="utf-8"), encoding="utf-8")
        self.text = ""
        for p in (unittest.mock.patch.dict(os.environ, {"DT_MERGE_DIR": str(self.tmp / "merge"), "DT_NOW": "2026-11-20T15:00:00+08:00"}),
                  unittest.mock.patch.object(mo, "RULES", self.live),
                  unittest.mock.patch.object(MP, "verify_owner_message",
                                             lambda mid: {"message_id": mid, "text": self.text, "sender_open_id": "ou_owner"})):
            p.start()
            self.addCleanup(p.stop)
        self.sign("om_1", self.live)

    def on(self):
        return MP.active(mo.load_rules())[:2]

    def say(self, path):
        self.text = f"开自动合并 {MP.scope_sha(json.loads(path.read_text(encoding='utf-8')))[:12]}"

    def sign(self, mid, path):
        self.say(path)
        return MP.do_sign(mid)

    def stage(self, **change):
        rules = {**json.loads(self.live.read_text(encoding="utf-8")), "version": "99", "merge_sensitive": ["x"], **change}
        self.next.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")

    def test_old_rules_stay_in_force_until_signed(self):
        old = self.live.read_text(encoding="utf-8")
        self.stage()
        self.assertEqual(self.on(), (True, ""))
        said = MP.describe(MP.status())
        self.assertIn("待签的新规则 v99", said)
        self.assertIn("merge_sensitive", said)
        want = self.next.read_text(encoding="utf-8")
        self.assertIn(f"开自动合并 {MP.scope_sha(json.loads(want))[:12]}", said)
        sig = self.sign("om_2", self.next)
        self.assertEqual((sig["rules_version"], self.on(), self.live.read_text(encoding="utf-8"), self.next.exists()),
                         ("99", (True, ""), want, False))
        (kept,) = (self.tmp / "merge").glob("rules-v*.json")                          # 旧规则留了备份
        self.assertEqual(kept.read_text(encoding="utf-8"), old)
        self.assertNotIn("待签", MP.describe(MP.status()))

    def test_used_message_or_wrong_hash_changes_nothing(self):
        before = self.live.read_text(encoding="utf-8")
        self.stage()
        self.say(self.next)
        with self.assertRaisesRegex(MP.Rejected, "已经用过"):
            MP.do_sign("om_1")
        self.text = "开自动合并 000000000000"
        with self.assertRaisesRegex(MP.Rejected, "待签的新规则是"):
            MP.do_sign("om_3")
        self.assertEqual((self.live.read_text(encoding="utf-8"), self.next.exists(), self.on()), (before, True, (True, "")))

    def test_resigning_current_rules_ignores_staged(self):
        self.stage()
        self.sign("om_2", self.live)
        self.assertTrue(self.next.exists())
        self.assertEqual(MP.load_state()["signature"]["rules_version"], json.loads(self.live.read_text(encoding="utf-8"))["version"])

    def test_swapped_while_waiting_for_lock_is_rejected(self):
        """口令核对之后、拿到合并锁之前，待签规则又被换成别的：不换、不签。"""
        self.stage()
        self.say(self.next)
        real = MP.locked

        def swap(*a):
            self.stage(merge_sensitive=["y"])
            return real(*a)
        with unittest.mock.patch.object(MP, "locked", swap), self.assertRaisesRegex(MP.Rejected, "刚刚变了"):
            MP.do_sign("om_2")
        self.assertEqual(self.on(), (True, ""))

    def test_broken_staged_rules_do_not_stop_merging(self):
        for text in ("{坏的", "[]", json.dumps({"version": "99"})):
            with self.subTest(text=text):
                self.next.write_text(text, encoding="utf-8")
                st = MP.status()
                self.assertTrue(st["active"])
                self.assertIn("要人工核对", MP.describe(st))

    def test_same_scope_needs_no_signature(self):
        self.stage(version="5", merge_sensitive=json.loads(self.live.read_text(encoding="utf-8"))["merge_sensitive"], note="只改说明")
        self.assertEqual(MP.staged_rules(), (None, ""))


class Words(unittest.TestCase):
    def test_plan_403_is_matched_word_for_word(self):
        said = "gh: Upgrade to GitHub {} or make this repository public to enable this feature. (HTTP 403)"
        for plan in ("Pro", "Team"):
            self.assertTrue(A.PLAN_ERR.search(said.format(plan)))
        for other in ("gh: Resource not accessible by integration (HTTP 403)", said.format("Pro").replace("403", "404"),
                      "Upgrade to GitHub Pro or make this repository public", "gh: Forbidden (HTTP 403)"):
            self.assertFalse(A.PLAN_ERR.search(other), other)

    def test_sha_is_exact(self):
        for bad in ("a" * 40 + "\n", "a" * 39, "a" * 41, "A" * 40):
            self.assertFalse(A.SHA40.match(bad), repr(bad))
            self.assertFalse(mo.SHA.match(bad), repr(bad))
        self.assertTrue(A.SHA40.match("a" * 40))

    def test_retryable(self):
        for yes in (EOF_NET, "HTTP 503: Service Unavailable", "gh: Server Error (HTTP 502)", "HTTP 401: Bad credentials", "gh auth login",
                    "error connecting to api.github.com"):
            self.assertTrue(mo.retryable(yes), yes)
        for no in ("gh: Not Found (HTTP 404)", "gh: Forbidden (HTTP 403)", "no pull requests found", "PR 500 不存在"):
            self.assertFalse(mo.retryable(no), no)


if __name__ == "__main__":
    unittest.main()
