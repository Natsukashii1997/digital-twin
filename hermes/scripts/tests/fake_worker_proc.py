"""测试用假车间（真实子进程）：像 run_worker 一样先写 out/worker.json（先删上一轮的；写不成或读回来不是自己就退出 3；H_IDENTITY_DELAY 先睡几秒再写；另记 dispatch_pid），
按 H_WORK 睡几秒，写回执后退出。
每跑一次往 H_ROOT/worker-runs.log 追加一行，测试据此数车间被拉起几次。不调用模型、Git 或外部服务。"""
import argparse
import datetime as dt
import importlib.util
import json
import os
import time
from pathlib import Path

# 是哪个 dispatch 起的这一轮：测试桩把自己的进程号放在环境里（启动时就带进来，不怕测试桩先死）；
# 没有这个变量（别的测试直接起假车间）才退回问父进程（#405 第 12 轮 P3-01）
parent = int(os.environ.get("H_DISPATCH_PID") or os.getppid())
HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("run_worker", HERE.parent / "run_worker.py")
rw = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rw)
ap = argparse.ArgumentParser()
ap.add_argument("--out", required=True)
a, _ = ap.parse_known_args()
out = Path(a.out)
out.mkdir(parents=True, exist_ok=True)
# 同一张单再跑时结果目录是复用的：先删掉上一轮的身份记录，免得它冒充这一轮（#405 第 12 轮 P3-01）
try:
    (out / "worker.json").unlink()
except FileNotFoundError:
    pass
time.sleep(float(os.environ.get("H_IDENTITY_DELAY") or 0))   # 模拟写身份之前卡住（测试收尾在身份出现前的窗口，#405 第 11 轮）
ident = rw.write_identity(out) if hasattr(rw, "write_identity") else {"pid": os.getpid()}   # 基线（改前）没有这个函数
if hasattr(rw, "write_identity"):
    # 测试专用：记下是哪个 dispatch 进程起的这一轮（= order.json 的 dispatch_pid），测试收尾据此认「这一轮的身份」
    ident["dispatch_pid"] = parent
    tmp = out / ".worker.json.tmp"
    tmp.write_text(json.dumps(ident, ensure_ascii=False))
    os.replace(tmp, out / "worker.json")
    # 身份写不成、或读回来不是自己，就不干活：测试收尾只认这份记录（#405 第 11、12 轮 P3-01）
    try:
        back = json.loads((out / "worker.json").read_text())
    except (OSError, ValueError):
        raise SystemExit(3)
    if (back.get("pid"), back.get("pgid"), back.get("sid"), back.get("dispatch_pid")) != \
            (os.getpid(), os.getpgid(0), os.getsid(0), parent):
        raise SystemExit(3)
with open(Path(os.environ["H_ROOT"]) / "worker-runs.log", "a") as f:
    f.write(f"{out.parent.name} {ident['pid']}\n")
if os.environ.get("H_IGNORE_TERM"):   # 模拟不理 SIGTERM 的车间：取消只能报告“停不下来”
    import signal
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
time.sleep(float(os.environ.get("H_WORK") or 0))
now = dt.datetime.now().isoformat(timespec="seconds")
(out / "receipt.json").write_text(json.dumps({"exit_code": 0, "timed_out": False, "worker_error": False, "started": now,
                                              "ended": now, "need_decision": None, "summary": "假车间"}))
