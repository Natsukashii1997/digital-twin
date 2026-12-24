"""隔离自测：dispatch.py 的派单锁、进程身份与调度关联键（B2.2 S2 / S3 采集 / A03 / A10）。

用 dispatch_harness.py 在临时目录里以真实子进程跑 dispatch.py（只换根目录、名册与 worker 路径），可注入延迟把竞态窗口拉大；
车间是 fake_worker_proc.py。不碰 ~/.hermes、真实工单、Git 远端或外部服务。
单跑：python3 -B -m unittest discover -s hermes/scripts/tests -p test_dispatch_lock.py -v
"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
HARNESS = HERE / "dispatch_harness.py"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="digital-twin-dispatch-lock-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.addCleanup(self.sweep)                  # 先于删临时目录：测试目录里还有进程在跑就强杀（#405 第 8 轮 P3-01）
        (self.root / "repo").mkdir()
        (self.root / "roster.json").write_text(json.dumps({"projects": [
            {"id": "fixture", "name": "夹具", "path": str(self.root / "repo"), "main": "main", "write_allowed": False},
            {"id": "other", "name": "另一个", "path": str(self.root / "repo"), "main": "main", "write_allowed": False}]}))
        self.task = self.root / "task.md"
        self.task.write_text("# 目标：隔离测试\n交付物：无（只读）\n验收：能开单\n边界：不改文件\n交给谁：按派单参数里的执行方\n", encoding="utf-8")
        self.ledger = self.root / "dispatch"

    def env(self, **kw):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("H_", "DT_STATE_NOTIFY"))}
        e.update(H_ROOT=str(self.root), DT_STATE_DB=str(self.root / "state" / "twin-state.db"))   # 不碰默认正式库路径
        e.update({k: str(v) for k, v in kw.items()})
        return e

    def spawn(self, *args, **kw):
        return subprocess.Popen([sys.executable, "-B", str(HARNESS), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=self.env(**kw))

    def result(self, p, timeout=60):
        try:
            out, err = p.communicate(timeout=timeout)
        except BaseException:
            self.reap(p, grace=0)                    # 超时或被打断：不留没回收的子进程（#405 第 6、7 轮 P3-01）
            raise
        lines = out.strip().splitlines()
        return p.returncode, (json.loads(lines[-1]) if lines else {"stderr": err[-500:]})

    def reap(self, p, grace=10):
        """子进程还没回收就先等一会，等不到就连它的后代一起强杀；管道读空，回收过的不再动（#405 第 6 轮 P3-01）。
        dispatch.py run 把车间放进自己的会话（start_new_session），只杀测试桩它会留下来接着跑（第 7 轮 P3-01）：
        先冻住测试桩（SIGSTOP），它就不能在找后代和杀它之间再起新进程；按父子关系找全后代，后代自己是进程组组长的整组杀，
        最后杀测试桩，再按测试目录扫一遍漏下的（第 8 轮 P3-01）。不碰测试自己所在的进程组。"""
        if p.returncode is not None:
            return
        try:
            p.communicate(timeout=grace)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.kill(p.pid, signal.SIGSTOP)
        except ProcessLookupError:
            pass
        own = os.getpgrp()
        unsure = None
        try:
            for pid in self.descendants(p.pid):
                self.kill_one(pid, own)
        except RuntimeError as e:
            unsure = e                               # 找不全后代：照样杀测试桩、扫车间，最后让测试失败（第 10 轮 P3-01）
        finally:
            p.kill()                                 # 找后代出错也照样杀测试桩
            self.sweep()                             # 先扫：漏网的子进程拿着测试桩的输出管道，不先杀掉读管道会一直等
            try:
                p.communicate(timeout=10)
            except subprocess.TimeoutExpired:        # 还有人拿着管道（命令行里不带测试目录的后代）：不等了，关管道收尸
                for f in (p.stdout, p.stderr):
                    if f:
                        f.close()
                p.wait()
        if unsure:
            self.fail(f"确认不了测试桩的子进程都收掉了：{unsure}")

    def sweep(self, wait=10):
        """按这个测试自己记下的车间身份收尾：测试目录里每份 worker.json（假车间起来先删上一轮的、再写这一轮的，写不成就退出），
        进程还在、进程组和会话都还是记下的那个（车间 start_new_session，三者相等）、启动时间也对得上，才整组强杀，等到没了（最多 wait 秒）。
        测试桩先退出、车间已经挂到 launchd 下的也找得到（第 8 轮）；不在全系统命令行文本里搜目录名（第 10 轮）。
        确认不了就让测试失败，不报收干净（第 11、12 轮 P3-01）：身份记录读不了、不完整，身份查不了，
        或者派单已经写成「在跑」、却没有这一轮的车间身份记录（身份写出来之前测试桩就死了；上一轮留下的不算）。
        有一份记录坏了，其余核实过的车间照样先杀，坏的那份留到最后报失败。"""
        deadline = time.monotonic() + wait
        while True:
            # 先问谁在跑却没登记，再列登记了的（#529）：反过来的话，车间正好在两次读取之间写出身份，
            # 前一次没看到它、后一次又当它登记过了，车间还活着就报收干净
            try:
                unknown, problems = self.runs_without_identity(), []
            except RuntimeError as e:
                unknown, problems = [], [str(e)]
            workers, unread = self.recorded_workers()
            problems += unread
            left = []
            for w in workers:
                try:
                    if self.still_that_worker(w):
                        left.append(w)
                except RuntimeError as e:
                    problems.append(str(e))
            for w in left:
                try:
                    os.killpg(w["pgid"], signal.SIGKILL)
                except ProcessLookupError:
                    pass
            if not left and not unknown and not problems:
                return
            if time.monotonic() > deadline:
                if left:
                    self.fail(f"车间 {[w['pid'] for w in left]} 杀不掉")
                if problems:
                    self.fail(f"确认不了车间都收掉了：{'；'.join(problems)}")
                self.fail(f"确认不了车间都收掉了：派单 {unknown} 在跑，却没有这一轮的车间身份记录")
            time.sleep(0.05)

    def recorded_workers(self):
        """测试目录下每份 worker.json → (读得懂的记录, 问题)。读不了、不是对象、pid / pgid / sid 不是正整数的记成问题，不跳过、也不挡别的记录。
        车间写身份用的临时目录（.ident-*）不进去：它随建随删，扫到一半没了会抛错；里面那份也还不算登记（#529）。"""
        found, problems = [], []
        for d, dirs, files in os.walk(self.root, onerror=lambda e: problems.append(f"扫不了身份记录：{e}")):
            dirs[:] = [n for n in dirs if not n.startswith(".ident-")]
            if "worker.json" not in files:
                continue
            f = Path(d) / "worker.json"
            try:
                w = json.loads(f.read_text())
            except (OSError, ValueError) as e:
                problems.append(f"读不了身份记录 {f}：{e}")
                continue
            if not (isinstance(w, dict) and all(isinstance(w.get(k), int) and w[k] > 0 for k in ("pid", "pgid", "sid"))):
                problems.append(f"身份记录 {f} 不完整")
                continue
            found.append(w)
        return found, problems

    def runs_without_identity(self):
        """派单记录写成「在跑」（dispatch 在启动车间之前、锁里写的），却没有这一轮车间身份的单号。
        「这一轮的」= worker.json 的 run_token 等于测试桩为这一轮写的令牌（H_ROOT/run-tokens/<单号>），
        dispatch_pid 也等于 order.json 的；上一轮留下的（进程号碰巧一样也不行）、读不懂的都不算（第 12、13 轮 P3-01）。"""
        out = []
        for f in (self.root / "dispatch").glob("*/order.json"):
            try:
                o = json.loads(f.read_text())
            except (OSError, ValueError) as e:
                raise RuntimeError(f"读不了派单记录 {f}：{e}") from e
            if not isinstance(o, dict):
                raise RuntimeError(f"派单记录 {f} 不是对象")
            if o.get("status") != "running":
                continue
            try:
                token = (self.root / "run-tokens" / f.parent.name).read_text()
            except OSError as e:
                raise RuntimeError(f"派单 {f.parent.name} 在跑，却读不到这一轮的令牌：{e}") from e
            try:
                w = json.loads((f.parent / "out" / "worker.json").read_text())
            except (OSError, ValueError):
                w = None
            if not (isinstance(w, dict) and w.get("run_token") == token and w.get("dispatch_pid") == o.get("dispatch_pid") is not None):
                out.append(f.parent.name)
        return out

    @staticmethod
    def still_that_worker(w):
        """进程还在，而且还是记下的那个车间：自己是进程组和会话的头、和记下的对得上，启动时间也一样（防 PID 复用，第 11 轮）。
        测试自己所在的进程、进程组、会话一律不碰：有的测试在本进程里写 worker.json（test_write_identity_matches_ps），
        测试程序本身是会话头时（独立会话里跑），这份记录看着就像一个车间（第 10 轮改坏试验查出来的）。
        身份查不了（没权限、ps 读不到启动时间）、记录里没有启动时间，都抛 RuntimeError，不当成「不是它」。"""
        if not (w["pid"] == w["pgid"] == w["sid"]):
            return False
        if w["pid"] == os.getpid() or w["pgid"] == os.getpgrp() or w["sid"] == os.getsid(0):
            return False
        try:
            if os.getpgid(w["pid"]) != w["pgid"] or os.getsid(w["pid"]) != w["sid"]:
                return False
        except ProcessLookupError:
            return False
        except PermissionError as e:
            raise RuntimeError(f"查不了进程 {w['pid']} 的身份：{e}") from e
        started = Base.lstart(w["pid"])
        if started is None:
            return False
        if not w.get("started"):
            raise RuntimeError(f"车间 {w['pid']} 的记录没有启动时间，核不了是不是同一个进程")
        return started == w["started"]

    @staticmethod
    def lstart(pid):
        """进程的启动时间（和 run_worker.write_identity 同一种写法）；进程已经没了返回 None，读不到抛 RuntimeError。"""
        try:
            r = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=30,
                               env={**os.environ, "LC_ALL": "C"})
        except (OSError, subprocess.SubprocessError) as e:
            raise RuntimeError(f"ps 读不了进程 {pid} 的启动时间：{e}") from e
        text = " ".join(r.stdout.split())
        if text:
            return text
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except PermissionError:
            pass
        raise RuntimeError(f"ps 读不到进程 {pid} 的启动时间（退出码 {r.returncode}）")

    def assert_gone(self, pid, wait=10):
        """进程在 wait 秒内停了，否则测试失败。已经死了、只差父进程回收的（ps 状态 Z）算停了：kill(pid, 0) 对它照样成功，
        单靠它会误报还在跑（#529）。要在测试自己补杀之前查，不然补杀会把漏杀盖住。"""
        deadline = time.monotonic() + wait
        while True:
            late = time.monotonic() > deadline           # 先看钟再查：ps 慢过了时限、进程又在这期间没了，会再查一圈，不误报
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=30).stdout.strip()
            if stat.startswith("Z"):
                return
            if late:
                self.fail(f"进程 {pid} 还在跑（ps 状态 {stat or '读不到'}）")
            time.sleep(0.05)

    @staticmethod
    def kill_one(pid, own):
        """测试桩的后代：自己是进程组组长（车间 start_new_session）的整组杀，否则只杀它；不碰测试自己的进程组。"""
        try:
            if os.getpgid(pid) == pid != own:
                os.killpg(pid, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    @staticmethod
    def procs():
        """[(pid, ppid, 命令行)]；ps 跑不了、出错或输出不完整都抛 RuntimeError。"""
        try:
            r = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,command="], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as e:
            raise RuntimeError(f"ps 跑不了：{e}") from e
        if r.returncode != 0:
            raise RuntimeError(f"ps 退出码 {r.returncode}")
        return Base.parse_ps(r.stdout, os.getpid())

    @staticmethod
    def parse_ps(text, me):
        """ps 输出 → [(pid, ppid, 命令行)]。有一行读不懂、或输出里没有测试自己，都算这次扫描不完整，抛 RuntimeError（第 10 轮 P3-01）。"""
        out = []
        for line in text.splitlines():
            if not line.strip():
                continue
            parts = line.split(None, 2)
            if len(parts) < 2 or not (parts[0].isdigit() and parts[1].isdigit()):
                raise RuntimeError(f"ps 输出有一行读不懂：{line[:80]!r}")
            out.append((int(parts[0]), int(parts[1]), parts[2] if len(parts) == 3 else ""))
        if not any(pid == me for pid, _, _ in out):
            raise RuntimeError("ps 输出里没有测试自己，扫描不完整")
        return out

    @classmethod
    def descendants(cls, pid):
        """pid 下面还活着的全部后代（按 ps 的父子关系一层层找）。"""
        kids = {}
        for c, parent, _ in cls.procs():
            kids.setdefault(parent, []).append(c)
        found, todo = [], [pid]
        while todo:
            for c in kids.get(todo.pop(), []):
                if c not in found:
                    found.append(c)
                    todo.append(c)
        return found

    def run_cmd(self, *args, **kw):
        return self.result(self.spawn(*args, **kw))

    def new(self, project="fixture", **kw):
        code, out = self.run_cmd("new", "--project", project, "--tool", "claude", "--mode", "read", "--task-file",
                                 str(self.task), **kw)
        self.assertEqual(code, 0, out)
        return out["order"]["no"]

    def order(self, no):
        return json.loads((self.ledger / no / "order.json").read_text())

    def race(self, argvs, **kw):
        go = self.root / f"go-{time.monotonic_ns()}"
        procs = [self.spawn(*argv, H_GO=go, **kw) for argv in argvs]
        time.sleep(0.4)
        go.touch()
        return [self.result(p) for p in procs]

    def worker_runs(self):
        f = self.root / "worker-runs.log"
        return f.read_text().splitlines() if f.exists() else []


class LockTests(Base):
    def test_parallel_new_gets_distinct_numbers(self):
        res = self.race([["new", "--project", "fixture", "--tool", "claude", "--mode", "read", "--task-file", str(self.task)]] * 4,
                        H_DELAY=0.3)
        self.assertEqual([c for c, _ in res], [0, 0, 0, 0], res)
        nos = [o["order"]["no"] for _, o in res]
        self.assertEqual(len(set(nos)), 4, nos)
        self.assertEqual(sorted(p.name for p in self.ledger.glob("D*")), sorted(nos))

    def test_parallel_run_same_project_only_one_runs(self):
        a, b = self.new(), self.new()
        res = self.race([["run", a], ["run", b]], H_DELAY=0.3, H_WORK=1)
        codes = sorted(c for c, _ in res)
        self.assertEqual(codes, [0, 1], res)
        self.assertTrue(any(o.get("busy") for c, o in res if c == 1), res)
        self.assertEqual(sorted(self.order(n)["status"] for n in (a, b)), ["done", "queued"])
        self.assertEqual(len(self.worker_runs()), 1)

    def test_same_order_run_twice_only_once(self):
        a = self.new()
        res = self.race([["run", a], ["run", a]], H_DELAY=0.3, H_WORK=1)
        self.assertEqual(sorted(c for c, _ in res), [0, 1], res)
        self.assertEqual(len(self.worker_runs()), 1)
        self.assertEqual(self.order(a)["status"], "done")

    def test_lock_wait_is_bounded_and_does_nothing(self):
        self.ledger.mkdir()
        with open(self.ledger / ".dispatch.lock", "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            code, out = self.run_cmd("new", "--project", "fixture", "--tool", "claude", "--mode", "read",
                                     "--task-file", str(self.task), H_LOCK_WAIT=0.3)
        self.assertEqual(code, 1, out)
        self.assertIn("派单锁", out["msg"])
        self.assertEqual(list(self.ledger.glob("D*")), [])


class IdentityTests(Base):
    def test_run_records_dispatch_identity_and_worker_runs_in_own_session(self):
        a = self.new()
        code, out = self.run_cmd("run", a)
        self.assertEqual(code, 0, out)
        o = self.order(a)
        self.assertEqual(o["status"], "done")
        self.assertIsInstance(o["dispatch_pid"], int)
        self.assertTrue(o["run_host"] and o["run_started"])
        w = json.loads((self.ledger / a / "out" / "worker.json").read_text())
        self.assertEqual(w["pid"], w["pgid"])            # start_new_session：车间是自己进程组和会话的头
        self.assertEqual(w["pid"], w["sid"])
        self.assertNotEqual(w["pid"], o["dispatch_pid"])
        self.assertTrue(w["started"])
        self.assertEqual(Path(w["out"]), (self.ledger / a / "out").resolve())

    def test_timed_out_run_reaps_worker_in_its_own_session(self):
        """#405 第 7 轮 P3-01：run 等超时后，测试桩和它放进独立会话的车间都要停掉，不留车间接着写测试目录。"""
        a = self.new()
        p = self.spawn("run", a, H_WORK=120)
        info = self.ledger / a / "out" / "worker.json"
        try:
            deadline = time.monotonic() + 30
            while not info.exists():
                self.assertLess(time.monotonic(), deadline, "车间一直没起来")
                time.sleep(0.05)
            time.sleep(0.2)                          # worker.json 写完
            w = json.loads(info.read_text())
            os.kill(w["pid"], 0)                     # 车间确实在跑
            with self.assertRaises(subprocess.TimeoutExpired):
                self.result(p, timeout=0.5)
        finally:
            self.reap(p, grace=0)
        self.assertIsNotNone(p.returncode)
        self.assert_gone(w["pid"])

    def test_worker_left_behind_after_harness_dies_is_swept(self):
        """#405 第 8 轮 P3-01：测试桩自己先死了（这时 reap 看它已回收、直接返回），挂到 launchd 下的车间也要被清理兜底找到、停掉。"""
        a = self.new()
        p = self.spawn("run", a, H_WORK=120)
        info = self.ledger / a / "out" / "worker.json"
        try:
            deadline = time.monotonic() + 30
            while not info.exists():
                self.assertLess(time.monotonic(), deadline, "车间一直没起来")
                time.sleep(0.05)
            time.sleep(0.2)
            w = json.loads(info.read_text())
            p.kill()
            p.communicate()
            self.reap(p)                             # 测试桩已回收：reap 什么都不做
            os.kill(w["pid"], 0)                     # 车间成了孤儿，还在跑
        finally:
            self.reap(p, grace=0)
        self.sweep()
        self.assert_gone(w["pid"])

    def test_reap_stops_a_parent_that_keeps_forking(self):
        """#405 第 8 轮 P3-01：父进程在找后代的同时还在不停起新进程（每个都自成会话），收完后一个都不剩。"""
        loop = ("import subprocess, sys, time\n"
                "while True:\n"
                "    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)', sys.argv[1]], start_new_session=True)\n"
                "    time.sleep(0.01)\n")
        p = subprocess.Popen([sys.executable, "-c", loop, str(self.root)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 30
        while len(self.descendants(p.pid)) < 5:
            self.assertLess(time.monotonic(), deadline, "父进程一直没起够子进程")
            time.sleep(0.05)
        started = time.monotonic()
        self.reap(p, grace=0)
        self.assertLess(time.monotonic() - started, 20, "收得太慢：有子进程漏网，等它自己退出才收完")
        self.assertIsNotNone(p.returncode)
        left = [pid for pid, _, cmd in self.procs() if str(self.root) in cmd]
        self.assertEqual(left, [])

    def test_reap_fails_when_ps_cannot_tell(self):
        """#405 第 9、10 轮 P3-01：找后代的 ps 扫不了时，照样杀掉测试桩，但要让测试失败——确认不了收干净，不能报收干净。"""
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        real = Base.__dict__["procs"]               # 取原样的 staticmethod，放回去才不会变成实例方法

        def broken():
            raise RuntimeError("ps 退出码 1")
        try:
            Base.procs = staticmethod(broken)
            with self.assertRaises(self.failureException) as ctx:
                self.reap(p, grace=0)
        finally:
            Base.procs = real
            if p.returncode is None:
                p.kill()
                p.communicate()
        self.assertIn("确认不了", str(ctx.exception))
        self.assertIsNotNone(p.returncode)

    def test_incomplete_ps_output_is_not_an_empty_list(self):
        """#405 第 10 轮 P3-01：ps 退出码 0 但输出空、有读不懂的行、没有测试自己，都算扫描不完整，不能当成「没有进程」。"""
        me = os.getpid()
        for text in ("", "\n", f"{me} 1 python\n乱码\n", "123 1 sleep\n"):
            with self.subTest(text=text):
                with self.assertRaises(RuntimeError):
                    Base.parse_ps(text, me)
        self.assertEqual(Base.parse_ps(f"  {me}   1 python -m unittest\n", me), [(me, 1, "python -m unittest")])

    def test_sweep_only_takes_recorded_workers(self):
        """#405 第 10 轮 P3-01：收尾只认测试目录里 worker.json 记下的车间。命令行里带测试目录的别的进程（独立参数、-c 代码字符串里）
        一律不碰；记下的 pid 已经换成别的进程（进程组、会话对不上）也不碰。"""
        code = f"import time; time.sleep(60)  # {self.root}/fake"
        others = [subprocess.Popen([sys.executable, "-c", code]),
                  subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", str(self.root / "repo")])]
        fake = self.root / "dispatch" / "D-x" / "out"
        fake.mkdir(parents=True)
        (fake / "worker.json").write_text(json.dumps({"pid": others[1].pid, "pgid": others[1].pid, "sid": others[1].pid}))
        try:
            self.sweep(wait=1)
            for o in others:
                self.assertIsNone(o.poll())
        finally:
            for o in others:
                o.kill()
                o.wait()

    def test_harness_dies_before_worker_identity(self):
        """#405 第 11 轮 P3-01：车间已经起来、身份还没写出来时测试桩就死了。收尾要等到身份出现再收掉车间；
        一直等不到就让测试失败，不能报收干净。"""
        for delay, wait, caught in ((1.5, 10, True), (120, 1, False)):
            with self.subTest(delay=delay):
                a = self.new()
                p = self.spawn("run", a, H_WORK=120, H_IDENTITY_DELAY=delay)
                info = self.ledger / a / "out" / "worker.json"
                deadline = time.monotonic() + 30
                kids = []
                while not kids:                          # 等车间进程起来（这时还在睡、没写身份）
                    self.assertLess(time.monotonic(), deadline, "车间一直没起来")
                    kids = self.descendants(p.pid)
                    time.sleep(0.05)
                self.assertFalse(info.exists())
                p.kill()
                p.communicate()
                try:
                    if caught:
                        self.sweep(wait=wait)            # 等到身份出现、核对后整组杀掉
                        self.assert_gone(json.loads(info.read_text())["pid"])
                    else:
                        with self.assertRaises(self.failureException) as ctx:
                            self.sweep(wait=wait)
                        self.assertIn("没有这一轮的车间身份记录", str(ctx.exception))
                finally:
                    for k in kids:                       # 一直等不到的那种：测试自己按起来时记下的进程号收掉
                        try:
                            os.killpg(k, signal.SIGKILL)
                        except (ProcessLookupError, PermissionError):
                            pass
                    order = self.ledger / a / "order.json"
                    o = json.loads(order.read_text())
                    o["status"] = "failed"               # 这张单不再算「在跑」，后面的收尾不再等它
                    order.write_text(json.dumps(o))

    def test_rerun_old_identity_does_not_hide_new_worker(self):
        """#405 第 12 轮 P3-01：同一张单跑第二次（结果目录复用、上一轮的 worker.json 还在），新车间写出身份之前测试桩就死了：
        上一轮的身份记录不能让收尾以为没事。等得到这一轮的身份就收掉，等不到就让测试失败。"""
        for delay, wait, caught in ((1.5, 10, True), (120, 1, False)):
            with self.subTest(delay=delay):
                a = self.new()
                code, out = self.run_cmd("run", a)       # 第一轮正常跑完，留下 worker.json
                self.assertEqual(code, 0, out)
                info = self.ledger / a / "out" / "worker.json"
                first = json.loads(info.read_text())
                p = self.spawn("run", a, H_WORK=120, H_IDENTITY_DELAY=delay)
                deadline = time.monotonic() + 30
                kids = []
                while not kids:
                    self.assertLess(time.monotonic(), deadline, "第二轮车间一直没起来")
                    kids = self.descendants(p.pid)
                    time.sleep(0.05)
                while self.order(a)["status"] != "running":
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)
                p.kill()
                p.communicate()
                try:
                    if caught:
                        self.sweep(wait=wait)
                        w = json.loads(info.read_text())
                        self.assertNotEqual(w["pid"], first["pid"])
                        self.assert_gone(w["pid"])
                    else:
                        with self.assertRaises(self.failureException) as ctx:
                            self.sweep(wait=wait)
                        self.assertIn("没有这一轮的车间身份记录", str(ctx.exception))
                finally:
                    for k in kids:
                        try:
                            os.killpg(k, signal.SIGKILL)
                        except (ProcessLookupError, PermissionError):
                            pass
                    o = self.order(a)
                    o["status"] = "failed"
                    (self.ledger / a / "order.json").write_text(json.dumps(o))

    def test_identity_written_between_the_two_reads_is_not_missed(self):
        """#529：收尾一圈读两次（谁在跑却没登记、登记了哪些车间），车间正好在两次之间写出身份，也要收掉，不能报收干净。"""
        no = "D-between"
        info, tokens = self.ledger / no / "out" / "worker.json", self.root / "run-tokens"
        info.parent.mkdir(parents=True)
        tokens.mkdir()
        (tokens / no).write_text("这一轮")
        (self.ledger / no / "order.json").write_text(json.dumps({"no": no, "status": "running", "dispatch_pid": 4242}))
        worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        reaper = threading.Thread(target=worker.wait)    # 死了就回收：Linux 上没回收的仍然认得出是那个车间，收尾会一直等它
        reaper.start()
        self.addCleanup(reaper.join)
        self.addCleanup(worker.kill)
        ident = {"pid": worker.pid, "pgid": worker.pid, "sid": worker.pid, "started": self.lstart(worker.pid),
                 "dispatch_pid": 4242, "run_token": "这一轮"}

        def then_write(read):
            def wrapped():
                got = read()
                if not info.exists():                    # 不管先读哪个：第一次读完、第二次读之前写出身份
                    info.write_text(json.dumps(ident))
                return got
            return wrapped
        self.runs_without_identity = then_write(self.runs_without_identity)
        self.recorded_workers = then_write(self.recorded_workers)
        self.sweep()
        self.assert_gone(worker.pid, wait=1)

    def test_sweep_waits_until_the_worker_is_really_gone(self):
        """#529：信号发出去不等于进程没了。第一次没杀掉，收尾要接着杀、等它真没了才返回，不能发完信号就报收干净。"""
        info = self.ledger / "D-still-there" / "out" / "worker.json"
        info.parent.mkdir(parents=True)
        worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        reaper = threading.Thread(target=worker.wait)    # 死了就回收，道理同上一条
        reaper.start()
        self.addCleanup(reaper.join)
        self.addCleanup(worker.kill)
        info.write_text(json.dumps({"pid": worker.pid, "pgid": worker.pid, "sid": worker.pid, "started": self.lstart(worker.pid)}))
        killpg, sent = os.killpg, []

        def first_one_lost(pgid, sig):
            sent.append(pgid)
            if len(sent) > 1:
                killpg(pgid, sig)
        with mock.patch.object(os, "killpg", first_one_lost):
            self.sweep()
        self.assert_gone(worker.pid, wait=1)

    def test_identity_being_written_is_not_scanned(self):
        """#529：车间先在结果目录里的临时目录写身份，写好才换成正式的。临时目录里那份不算登记，也不能因为它扫不了、读不懂就报错。"""
        scratch = self.ledger / "D-writing" / "out" / ".ident-x"
        scratch.mkdir(parents=True)
        (scratch / "worker.json").write_text("{写到一半")
        self.assertEqual(self.recorded_workers(), ([], []))

    def test_assert_gone_tells_running_from_dead(self):
        """#529：还活着的，到时限必须失败；杀掉了、还没回收的算停了（这时 kill(pid, 0) 仍然成功）。"""
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            with self.assertRaisesRegex(self.failureException, "还在跑"):
                self.assert_gone(p.pid, wait=0.3)
            p.kill()
            self.assert_gone(p.pid)
            os.kill(p.pid, 0)                            # 进程号还占着：上一句认出的是已死未回收，不是已经没了
        finally:
            p.kill()
            p.wait()
        self.assert_gone(p.pid, wait=0)

    def test_same_dispatch_pid_other_run_is_not_this_run(self):
        """#405 第 13 轮 P3-01：两轮的 dispatch 进程号碰巧一样（进程号被重用），上一轮的身份记录也不能冒充这一轮：认令牌。"""
        no = "D-pid-reuse"
        run_dir = self.ledger / no
        (run_dir / "out").mkdir(parents=True)
        (run_dir / "order.json").write_text(json.dumps({"no": no, "status": "running", "dispatch_pid": 4242}))
        tokens = self.root / "run-tokens"
        tokens.mkdir(exist_ok=True)
        (tokens / no).write_text("这一轮")
        (run_dir / "out" / "worker.json").write_text(json.dumps({"pid": 999999, "pgid": 999999, "sid": 999999,
                                                                 "dispatch_pid": 4242, "run_token": "上一轮"}))
        self.assertEqual(self.runs_without_identity(), [no])
        (run_dir / "out" / "worker.json").write_text(json.dumps({"pid": 999999, "pgid": 999999, "sid": 999999,
                                                                 "dispatch_pid": 4242, "run_token": "这一轮"}))
        self.assertEqual(self.runs_without_identity(), [])
        (tokens / no).unlink()                            # 令牌读不到：确认不了，不当成已登记
        with self.assertRaises(RuntimeError):
            self.runs_without_identity()
        (run_dir / "order.json").write_text(json.dumps({"no": no, "status": "failed"}))

    def test_one_bad_record_does_not_stop_killing_the_others(self):
        """#405 第 12 轮 P3-01：一份身份记录坏了，其余核实过的车间照样先杀掉，最后再报失败。"""
        a = self.new()
        p = self.spawn("run", a, H_WORK=120)
        info = self.ledger / a / "out" / "worker.json"
        deadline = time.monotonic() + 30
        while not info.exists():
            self.assertLess(time.monotonic(), deadline, "车间一直没起来")
            time.sleep(0.05)
        time.sleep(0.2)
        w = json.loads(info.read_text())
        bad = self.root / "bad" / "out"
        bad.mkdir(parents=True)
        (bad / "worker.json").write_text("{坏的")
        try:
            with self.assertRaises(self.failureException) as ctx:
                self.sweep(wait=1)
            self.assertIn("读不了身份记录", str(ctx.exception))
            self.assert_gone(w["pid"])                   # 好的那个车间已经杀掉了
        finally:
            (bad / "worker.json").unlink()
            self.reap(p, grace=0)

    def test_unreadable_or_unverifiable_identity_fails_closed(self):
        """#405 第 11 轮 P3-01：身份记录读不了、不完整，身份查不了，都让收尾失败；启动时间对不上（PID 被重用）就不碰。"""
        out = self.root / "x" / "out"
        out.mkdir(parents=True)
        for text in ("{坏的", "[]", json.dumps({"pid": "1", "pgid": 1, "sid": 1})):
            with self.subTest(text=text):
                (out / "worker.json").write_text(text)
                with self.assertRaises(self.failureException):
                    self.sweep(wait=0.3)
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        try:
            pid = other.pid
            deadline = time.monotonic() + 10
            while Base.lstart(pid) is None:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.05)
            self.assertFalse(Base.still_that_worker({"pid": pid, "pgid": pid, "sid": pid, "started": "Mon Jan 1 00:00:00 2001"}))
            self.assertTrue(Base.still_that_worker({"pid": pid, "pgid": pid, "sid": pid, "started": Base.lstart(pid)}))
            with self.assertRaises(RuntimeError):
                Base.still_that_worker({"pid": pid, "pgid": pid, "sid": pid})         # 没有启动时间：核不了
            real = os.getsid

            def denied(p=0):
                if p:
                    raise PermissionError("不许查")
                return real(p)
            try:
                os.getsid = denied
                with self.assertRaises(RuntimeError):
                    Base.still_that_worker({"pid": pid, "pgid": pid, "sid": pid, "started": "x"})
            finally:
                os.getsid = real
            (out / "worker.json").write_text(json.dumps({"pid": pid, "pgid": pid, "sid": pid, "started": "Mon Jan 1 00:00:00 2001"}))
            self.sweep(wait=0.5)
            self.assertIsNone(other.poll())              # 启动时间对不上：不是那个车间，不碰
        finally:
            other.kill()
            other.wait()
            (out / "worker.json").unlink()

    def test_sweep_never_takes_the_test_itself(self):
        """#405 第 10 轮：worker.json 记的是测试自己（本进程写的、测试程序又正好是会话头），收尾也不能把测试自己杀了。"""
        me = os.getpid()
        out = self.root / "self-out"
        out.mkdir()
        (out / "worker.json").write_text(json.dumps({"pid": me, "pgid": me, "sid": me}))
        self.assertFalse(Base.still_that_worker({"pid": me, "pgid": me, "sid": me}))
        own = os.getpgrp()
        self.assertFalse(Base.still_that_worker({"pid": own, "pgid": own, "sid": own}))
        self.sweep(wait=0.5)                         # 不抛错、也没把自己杀掉

    def test_write_identity_matches_ps(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("run_worker", HERE.parent / "run_worker.py")
        rw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rw)
        out = self.root / "out"
        out.mkdir()
        ident = rw.write_identity(out)
        ps = subprocess.run(["ps", "-o", "lstart=", "-p", str(os.getpid())], capture_output=True, text=True).stdout
        self.assertEqual(ident["started"], " ".join(ps.split()))
        self.assertEqual(json.loads((out / "worker.json").read_text())["pid"], os.getpid())


class SchedKeyTests(Base):
    def test_new_with_sched_key_writes_field_and_marker(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("twin_state", HERE.parent / "twin_state.py")
        ts = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ts)
        with ts.Store(self.root / "state" / "twin-state.db") as s:      # 调度单要先有仍是 claimed 的预留（F1）
            g = s.create_goal("隔离", by="user", status="authorized", project="fixture")
            t = s.create_task(g["id"], "t", by="hermes", owner="claude")["id"]
            s.set_ready(t, by="hermes")
            s.claim_task(t, "S20000101-T1-abc", {"pid": 0}, lambda st: {"decision": "dispatch", "task_id": t,
                                                                        "evidence": {"project": "fixture"}})
        code, out = self.run_cmd("new", "--project", "fixture", "--tool", "claude", "--mode", "read", "--task-file",
                                 str(self.task), "--sched-key", "S20000101-T1-abc")
        self.assertEqual(code, 0, out)
        no = out["order"]["no"]
        self.assertEqual(self.order(no)["sched_key"], "S20000101-T1-abc")
        self.assertEqual((self.ledger / no / "sched_key").read_text(), "S20000101-T1-abc")
        self.assertEqual(self.order(no)["tool_source"], "调度器任务负责方")

    def test_manual_new_unchanged(self):
        no = self.new()
        o = self.order(no)
        self.assertNotIn("sched_key", o)
        self.assertFalse((self.ledger / no / "sched_key").exists())
        self.assertEqual(set(o), {"no", "project", "tool", "tool_source", "mode", "status", "created", "cwd", "updated"})
        self.assertEqual(o["tool_source"], "点名")   # AI 接入留痕：手工带 --tool 记为点名

    def test_bad_sched_key_rejected_before_numbering(self):
        code, out = self.run_cmd("new", "--project", "fixture", "--tool", "claude", "--mode", "read", "--task-file",
                                 str(self.task), "--sched-key", "../x")
        self.assertEqual(code, 1, out)
        self.assertEqual(list(self.ledger.glob("D*")), [])


if __name__ == "__main__":
    unittest.main()
