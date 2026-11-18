#!/usr/bin/env python3
"""托管收尾（#134，规格 §3.8 第 5 步、§3.6 汇报）：排空中就试着证明排空完成并置 off，收尾（排空完成或冻结）后发汇报卡。

由 multica_night_tick.py 在每次夜跑 tick 之后调用（有没有夜跑都调；定时任务已有，不新增）：
  ① custody 是 draining：调 custody.do_off(drained=True)（自己读账本证明排空完成：先作废已出未送达的决定，再核对没有在途、
     结果不明、UNRECONCILED、有原文没账本的）。证明不了就什么都不说，下次再试；到排空截止 custody 自动转冻结。
  ② custody 是 frozen：给现在这次托管发「托管未能安全收尾」汇报卡（custody_report.send_report，kind=frozen）。
  ③ 最近一次已结束的托管（history 最后一条）：发收尾汇报卡（kind=final）。
  汇报卡本身同一种收尾只发一次（已核实就不再发）；没核实的，本脚本对同一张卡最多再试 MAX_TRIES 次，免得每 5 分钟发一张。
  进度记在 DT_CUSTODY_DIR/<托管号>/finish.json：{kind: {"tries", "last_error", "done"}}。
托管从没开过（状态文件不在、没有历史）时什么都不做、不打印。只打印需要常浩知道的：发了汇报卡、发不出去（同一个错误只说一次）。
不调用模型；不装定时任务。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import custody as C  # noqa: E402
import custody_ledger as L  # noqa: E402

MAX_TRIES = 3


def progress_path(session_id):
    return L.raw_dir() / session_id / "finish.json"


def read_progress(session_id):
    try:
        return json.loads(progress_path(session_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_progress(session_id, data):
    p = progress_path(session_id)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(p)


def report(session_id, kind, now, send=None):
    """发一种收尾汇报卡；返回要打印的一行（没事返回空串）。"""
    import custody_report as REP
    prog = read_progress(session_id)
    rec = prog.setdefault(kind, {"tries": 0, "last_error": None, "done": False})
    if rec["done"] or rec["tries"] >= MAX_TRIES:
        return ""
    rec["tries"] += 1
    try:
        out = (send or REP.send_report)(session_id, now=now)
    except Exception as e:      # noqa: BLE001
        msg = f"{type(e).__name__}：{e}"
        first = msg != rec["last_error"]
        rec["last_error"] = msg
        write_progress(session_id, prog)
        if rec["tries"] >= MAX_TRIES:
            return f"⚠️ 托管 {session_id} 的汇报卡试了 {MAX_TRIES} 次都没发成，不再自动重试：{msg}。电脑上跑 custody_report.py send --session {session_id}"
        return f"⚠️ 托管 {session_id} 的汇报卡没发成：{msg}" if first else ""
    rec.update(done=True, last_error=None)
    write_progress(session_id, prog)
    if out.get("unchanged") or out.get("rechecked"):
        return ""
    return f"托管 {session_id} 已收尾，汇报卡已发到私聊（{'未能安全收尾' if kind == 'frozen' else '排空完成'}）。"


def run(now=None, send=None):
    """返回要打印的行（列表）。"""
    now = now or C.now_tz()
    if not C.state_path().exists():
        return []
    lines = []
    try:
        st = C.read_status(now=now)
    except Exception as e:      # noqa: BLE001
        return [f"⚠️ 托管收尾读不了托管状态：{type(e).__name__}：{e}"]
    if st["error"]:
        return [f"⚠️ 托管收尾读不了托管状态：{st['error']}"]
    if st["state"] == "draining":
        try:
            C.do_off("night", drained=True, now=now)
        except C.Rejected as e:
            if e.code not in ("DrainUnverified", "BadTransition"):
                lines.append(f"⚠️ 托管排空收尾出错：{e}")
        st = C.read_status(now=now)
    if st["state"] == "frozen" and st["session"]:
        lines.append(report(st["session"]["id"], "frozen", now, send))
    last = st.get("last")
    if last and (last.get("ledger") or {}).get("id"):
        lines.append(report(last["id"], "final", now, send))
    return [x for x in lines if x]


def main():
    lines = run()
    if lines:
        print("\n".join(lines))
    return 1 if any(x.startswith("⚠️") for x in lines) else 0


if __name__ == "__main__":
    sys.exit(main())
