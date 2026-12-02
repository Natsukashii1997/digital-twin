"""测试用：在隔离目录里跑真实的 dispatch.py——只换派单根目录、名册、worker 路径，可注入延迟复现竞态。
环境变量：H_ROOT（隔离根目录，派单根目录是 H_ROOT/dispatch、名册是 H_ROOT/roster.json）、H_WORKER（假车间脚本）、
H_DELAY（next_no / orders 读完后睡几秒，拉大竞态窗口）、H_GO（这个文件出现才开始，几个进程同时起跑）、H_LOCK_WAIT（等锁上限）、
H_PRELOCK_DELAY（拿派单锁之前先睡几秒：模拟锁前的 git fetch / gh 拖很久）、H_DONE_FILE（进程退出时写这个文件和退出码）、
H_PRELOCK_MARK / H_PRELOCK_RELEASE（拿派单锁之前写记号文件，再等放行文件出现：测试按握手排先后，不靠睡眠）。
自己会设 H_DISPATCH_PID = 本进程号（= order.json 的 dispatch_pid）和 H_RUN_TOKEN = 这一轮的随机令牌，车间随环境继承；
run 时令牌另写进 H_ROOT/run-tokens/<单号>。
不碰 ~/.hermes、真实工单与外部服务。"""
import atexit
import importlib.util
import os
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("dispatch", HERE.parent / "dispatch.py")
d = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(d)
root = Path(os.environ["H_ROOT"])
os.environ["H_DISPATCH_PID"] = str(os.getpid())   # 车间启动时随环境带走：假车间据此记是哪一轮（#405 第 12 轮），不靠它起来后再问 getppid
# 每一轮的唯一令牌（#405 第 13 轮 P3-01：进程号会被系统重用，不能单独当「这一轮」的标识）：随环境交给车间，
# run 单号的令牌在 dispatch 写「在跑」之前原子写进 H_ROOT/run-tokens/<单号>，测试收尾拿它和车间身份记录核
os.environ["H_RUN_TOKEN"] = uuid.uuid4().hex
if sys.argv[1:2] == ["run"] and len(sys.argv) > 2:
    tokens = root / "run-tokens"
    tokens.mkdir(exist_ok=True)
    tmp = tokens / f".{sys.argv[2]}.{os.getpid()}.tmp"
    tmp.write_text(os.environ["H_RUN_TOKEN"])
    os.replace(tmp, tokens / sys.argv[2])
d.ROOT, d.WT_ROOT, d.ROSTER = root / "dispatch", root / "worktrees", root / "roster.json"
d.WORKER = Path(os.environ.get("H_WORKER", HERE / "fake_worker_proc.py"))
if os.environ.get("H_LOCK_WAIT") and hasattr(d, "LOCK_WAIT"):
    d.LOCK_WAIT = float(os.environ["H_LOCK_WAIT"])
delay = float(os.environ.get("H_DELAY") or 0)
if delay:
    real_next, real_orders = d.next_no, d.orders

    def next_no():
        n = real_next()
        time.sleep(delay)
        return n

    def orders():
        o = real_orders()
        time.sleep(delay)
        return o

    d.next_no, d.orders = next_no, orders
prelock = float(os.environ.get("H_PRELOCK_DELAY") or 0)
mark, release = os.environ.get("H_PRELOCK_MARK"), os.environ.get("H_PRELOCK_RELEASE")
if prelock or mark:
    real_lock = d.dispatch_lock

    def dispatch_lock():
        if mark:
            Path(mark).touch()
            while not Path(release).exists():
                time.sleep(0.005)
        time.sleep(prelock)
        return real_lock()

    d.dispatch_lock = dispatch_lock
done_file = os.environ.get("H_DONE_FILE")
if done_file:
    atexit.register(lambda: Path(done_file).write_text("exited"))
go = os.environ.get("H_GO")
if go:
    while not Path(go).exists():
        time.sleep(0.005)
sys.argv = ["dispatch.py", *sys.argv[1:]]
d.main()
