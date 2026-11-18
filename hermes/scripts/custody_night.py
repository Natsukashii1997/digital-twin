#!/usr/bin/env python3
"""托管接夜跑主控（#134；规格 docs/托管模式-设计.md §2、§3.1；ARCHITECTURE 5.7 第 5、7、8 条；ADR-014 修订 1）。

multica_night.cmd_tick 持 tick.lock 调两个入口：
  observe(night, snap, t)       每次 tick（有托管回复记录时）先调：核对托管评论唤醒的 run（只认 1 个：多于预占、评论后
                                WAKE_WAIT 还没唤醒都是停机原因）；主控上次送达到一半就没了（reserved）的，按账本只读对账；
                                核不清的返回 unclear（主控按 5.3a 冻结）。返回 (停机原因, unclear)。
  take_over(night, snap, t, why)  完整停机检查（violations）之后、停机之前调，**只豁免「agent 请求决策而把子单标为 blocked」**：
      why 里还有别的原因 → None（原样停机）；夜跑授权没写允许托管唤醒（--custody-wakeups 为 0）→ None。
      逐张 blocked 子单核实来源（verify_blocked）：
        时间线（multica issue timeline --action status_changed，截断就算核不清）最近一次状态变化是改成 blocked、
        是计划里这张子单的 agent 改的（主控停机流程以常浩成员身份改的不算）、发生在这个 agent 属于这张子单的一次 run 里、
        那次 run 已正常结束（还在跑：DEFER 之内先等，过了停机），并且那次 run 在子单上留了请求决策的评论（source_task_id）；
        上次托管回复唤醒的 run 还没出现或还在跑 → 等（不停机、不再判断）；它结束了但没有新的 blocked → 停机。
      有核实不了的 → 停机；都在等 → 不停机、不说话。
      然后核：托管准入（custody.read_status 的 admission）、托管唤醒次数、run 额度、锁的剩余时间；取材料（子单、agent 的请求、
      父单、项目 CURRENT、Vault 协作偏好；取不到就停机）；限时交猛鬼兽判断（custody_gate.judge，超时 = 策略第 1 节
      「托管判断超时」，再按锁的剩余时间收紧）；出口闸（custody_gate.gate，挂起 → 停机）；送达闸（custody_reply.deliver）。
      返回 None | ("hold", 文字) | ("stop", 追加原因, unclear)。任何异常由主控接住，回原停机路径。
  一次 tick 最多判断一张子单（判断期间一直持锁）；其余 blocked 子单下一次 tick 再判。
不装定时任务、不发飞书；收尾汇报见 custody_finish.py。
"""
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import custody as C  # noqa: E402
import custody_gate as G  # noqa: E402
import custody_ledger as L  # noqa: E402
import custody_reply as R  # noqa: E402
import multica_night as MN  # noqa: E402

WAKE_WAIT = dt.timedelta(minutes=10)       # 托管评论之后这么久还没唤醒 run：停机（规格 §8 待实测：唤醒的归属与计数）
DEFER = dt.timedelta(minutes=10)           # agent 标了 blocked、那次 run 还没结束：最多等这么久
MARGIN = dt.timedelta(minutes=4)           # 锁的余量：判断之外还要再核、送达、回读，持锁超过 LOCK_STALE 下一次 tick 会应急冻结
MIN_JUDGE = 60                             # 秒：剩余时间不够这么久就不判断了
VAULT = Path(os.environ.get("DT_VAULT_DIR") or "~/Documents/Obsidian Vault").expanduser()
VAULT_PAGES = ("个人上下文/当前人机协作偏好.md",)
CLIP_CURRENT, CLIP_VAULT, CLIP_TEXT = 6000, 12000, 4000


class Bad(Exception):
    """blocked 来源核实不了：停机。"""


# ---------- 托管回复之后 ----------
def observe(night, snap, t):
    reasons, unclear = [], False
    recs = R.replies(night)
    pending = [r for r in recs if r.get("status") == "reserved"]
    if pending:                                  # 主控上次送达到一半就没了：只读对账，不重发
        with L.open_store() as store:
            for r in pending:
                d = L.get(store, r["decision"])
                if d["status"] == "issued":
                    L.void(store, d["id"], "夜跑主控送达到一半中断，没发出")
                    r["status"] = "failed"
                elif d["status"] in ("executing", "unknown", "unreconciled"):
                    R.reconcile(night, r, store)
                else:
                    r["status"] = {"done": "sent"}.get(d["status"], "failed")
                night.log("custody_recover", decision=r["decision"], status=r["status"])
    for r in recs:
        if r.get("status") == "unreconciled":
            reasons.append(f"UNRECONCILED：托管回复 {r['decision']}（{r['issue']}）送没送到核不清")
            unclear = True
        if r.get("status") != "sent":
            continue
        new = [x for x in snap["runs"].get(r["key"], []) if x.get("id") not in set(r.get("runs_before") or [])]
        r["woke"] = [x["id"] for x in new]
        if len(new) > 1:
            reasons.append(f"托管回复 {r['decision']} 之后 {r['issue']} 冒出 {len(new)} 个 run，多于预占的 1 个")
        if not new and t - MN.parse(r["sent_at"]) >= WAKE_WAIT:
            reasons.append(f"托管回复 {r['decision']} 发出 {int(WAKE_WAIT.total_seconds() // 60)} 分钟了，{r['issue']} 还没唤醒 run")
    night.save()
    return reasons, unclear


# ---------- blocked 来源 ----------
def status_changes(night, ident):
    """时间线里的状态变化：[(时刻, 改成什么, actor_type, actor_id)]，按时刻排。读不懂、被截断都抛 Unclear（字段名待实测，fail closed）。"""
    err = []
    data = night.mc("issue", "timeline", ident, "--action", "status_changed", stderr=err)
    if "truncat" in "".join(err).lower():
        raise MN.Unclear(f"{ident} 的时间线被服务端截断，核不清 blocked 是谁设的")
    if isinstance(data, dict):
        keys = [k for k in ("timeline", "entries", "activities", "items") if isinstance(data.get(k), list)]
        if len(keys) != 1:
            raise MN.Unclear(f"读不懂 {ident} 的时间线格式")
        data = data[keys[0]]
    if not isinstance(data, list):
        raise MN.Unclear(f"读不懂 {ident} 的时间线格式")
    out = []
    for e in data:
        if not isinstance(e, dict) or e.get("action") != "status_changed":
            continue
        det = e.get("details") if isinstance(e.get("details"), dict) else {}
        ts = MN.parse(e.get("created_at")) if isinstance(e.get("created_at"), str) else None
        if not (isinstance(det.get("to"), str) and ts and isinstance(e.get("actor_type"), str)):
            raise MN.Unclear(f"{ident} 的时间线条目读不懂（缺 details.to / created_at / actor_type）")
        out.append((ts, det["to"], e["actor_type"], e.get("actor_id")))
    return sorted(out, key=lambda x: x[0])


def last_reply(night, key):
    recs = [r for r in R.replies(night) if r.get("key") == key]
    return recs[-1] if recs else None


def verify_blocked(night, key, snap, t):
    """返回 ("wait", 说明) | ("ok", {run, comment, blocked_at})；核实不了抛 Bad。"""
    ident = night.ident(key)
    child = next(c for c in night.children() if c["key"] == key)
    agent = night.plan["agents"][child["agent"]]
    runs = snap["runs"].get(key, [])
    prev = last_reply(night, key)
    if prev and prev.get("status") == "sent":
        woke = [r for r in runs if r.get("id") in set(prev.get("woke") or [])]
        if not woke:
            return "wait", f"{ident}：等托管回复唤醒的 run"
        if any(r.get("status") in MN.ACTIVE for r in woke):
            return "wait", f"{ident}：托管回复唤醒的 run 还在跑"
    elif prev:
        raise Bad(f"{ident} 上次托管回复{('没送到' if prev.get('status') == 'failed' else '核不清')}，不再托管")
    changes = status_changes(night, ident)
    if not changes:
        raise Bad(f"{ident} 的时间线里没有状态变化记录，核不清 blocked 是谁设的")
    ts, to, atype, aid = changes[-1]
    if to != "blocked":
        raise Bad(f"{ident} 最近一次状态变化是改成 {to}，不是 blocked")
    if atype != "agent" or aid != agent:
        raise Bad(f"{ident} 的 blocked 不是这张子单的 agent 设的（{atype} {str(aid)[:8]}；主控停机设的 blocked 不进托管）")
    if prev and ts <= MN.parse(prev["sent_at"]):
        raise Bad(f"{ident} 托管回复唤醒的 run 结束了，子单还是回复之前的 blocked，没有新的请求")
    run = None
    for r in runs:
        s, c = MN.parse(r.get("started_at")), MN.parse(r.get("completed_at"))
        if r.get("agent_id") == agent and s and s <= ts and (c is None or ts <= c):
            run = r
    if run is None:
        raise Bad(f"{ident} 的 blocked 不在这个 agent 属于这张子单的任何一次 run 里")
    if run.get("status") in MN.ACTIVE:
        if t - ts < DEFER:
            return "wait", f"{ident}：agent 标了 blocked，那次 run 还没结束"
        raise Bad(f"{ident} 标了 blocked {int((t - ts).total_seconds() // 60)} 分钟，那次 run 还没结束")
    if run.get("status") != "completed":
        raise Bad(f"{ident} 标 blocked 的那次 run 没有正常结束（{run.get('status')}）")
    data = night.mc("issue", "comment", "list", ident, "--since", MN.iso(MN.parse(run["started_at"]) - dt.timedelta(minutes=1)))
    mine = [c for c in MN.items(data, "comments") if isinstance(c, dict) and c.get("author_type") == "agent"
            and c.get("author_id") == agent and c.get("source_task_id") == run["id"] and str(c.get("content") or "").strip()]
    if not mine:
        raise Bad(f"{ident} 标 blocked 的那次 run 没有在子单上留请求决策的评论")
    comment = sorted(mine, key=lambda c: str(c.get("created_at") or ""))[-1]
    return "ok", {"run": run, "comment": comment, "blocked_at": MN.iso(ts)}


# ---------- 材料 ----------
def read_current(repo):
    """项目 CURRENT.md（GitHub 现读）：没有这个文件写「项目没有 CURRENT.md」；别的失败抛 Unclear（取数失败 → 停机）。"""
    try:
        r = subprocess.run([MN.GH, "api", "-H", "Accept: application/vnd.github.raw", f"repos/{repo}/contents/CURRENT.md"],
                           capture_output=True, text=True, timeout=MN.TIMEOUT)
    except (OSError, subprocess.SubprocessError) as e:
        raise MN.Unclear(f"读 {repo} 的 CURRENT.md 跑不起来（{type(e).__name__}）")
    if r.returncode == 0:
        return r.stdout[:CLIP_CURRENT]
    if "404" in (r.stderr or "") + (r.stdout or ""):
        return "（项目没有 CURRENT.md）"
    raise MN.Unclear(f"读 {repo} 的 CURRENT.md 失败：{MN.scrub((r.stderr or r.stdout).strip())}")


def read_vault():
    out = {}
    for rel in VAULT_PAGES:
        try:
            out[rel] = (VAULT / rel).read_text(encoding="utf-8")[:CLIP_VAULT]
        except OSError as e:
            raise MN.Unclear(f"读不了 Vault 的 {rel}（{e.strerror or e}）")
    return out


def material(night, key, snap, info, project):
    iss, parent = snap["issues"][key], snap["issues"]["PARENT"]
    done = [{"决定": r["decision"], "状态": r["status"]} for r in R.replies(night) if r.get("key") == key]
    return {
        "夜跑": night.id, "项目": project, "仓库": night.plan["repo"],
        "子单": {"编号": night.ident(key), "标题": iss.get("title"), "说明": str(iss.get("description") or "")[:CLIP_TEXT]},
        "agent 的请求": str(info["comment"].get("content") or "")[:CLIP_TEXT],
        "父单": {"标题": parent.get("title"), "说明": str(parent.get("description") or "")[:CLIP_TEXT]},
        "项目 CURRENT": read_current(night.plan["repo"]),
        "常浩的协作偏好（Vault，只供判断，不许写进回复）": read_vault(),
        "这张子单之前的托管回复": done,
    }


def project_of(night):
    names = [n for n, repo in L.sandbox_projects().items() if repo == night.plan["repo"]]
    if len(names) != 1:
        raise Bad(f"名册里找不到唯一一个 sandbox: true 的项目对应 {night.plan['repo']}")
    return names[0]


def lock_started(night):
    try:
        return MN.parse((night.d / "tick.lock").read_text(encoding="utf-8").strip() or None)
    except (OSError, ValueError):
        return None


# ---------- 主入口 ----------
def take_over(night, snap, t, why):
    allowed = int(night.state["auth"].get("custody_wakeups") or 0)
    if allowed <= 0:
        return None
    keys = R.only_blocked(night, snap, why)
    if keys is None:
        return None                              # 还有别的停机原因：原样停机，不进托管
    if not R.holds_lock(night):
        return "stop", ["托管没接手：没有持着夜跑主控的锁"], False
    ready, waits = [], []
    try:
        for k in keys:
            kind, val = verify_blocked(night, k, snap, t)
            (ready.append((k, val)) if kind == "ok" else waits.append(val))
    except Bad as e:
        return "stop", [f"托管没接手：{e}"], False
    except MN.Unclear as e:
        return "stop", [f"托管没接手：核实 blocked 来源时读不清（{e}）"], False
    if not ready:
        night.log("custody_wait", waits=waits)
        return "hold", ""
    key, info = ready[0]
    status = C.read_status()
    if not status["admission"]["eligible"]:
        return "stop", ["托管没接手：" + "；".join(status["admission"]["reasons"])], False
    used = sum(1 for r in R.replies(night) if r.get("status") != "failed")
    if used >= allowed:
        return "stop", [f"托管没接手：夜跑授权的托管唤醒次数用完了（{used}/{allowed}）"], False
    total = len(night.state.get("runs", {})) + MN.custody_reserved(night.state) + 1
    if total >= night.limits["max_runs"]:
        return "stop", [f"托管没接手：run 额度不够（再唤醒 1 次就到上限 {night.limits['max_runs']}）"], False
    started = lock_started(night)
    if started is None:
        return "stop", ["托管没接手：读不到这次持锁的开始时刻"], False
    left = (started + MN.LOCK_STALE - MARGIN - MN.now()).total_seconds()
    timeout = min(int(status["policy"]["judge_minutes"]) * 60, int(left))
    if timeout < MIN_JUDGE:
        return "stop", ["托管没接手：这次检查持锁太久，剩下的时间不够判断"], False
    try:
        project = project_of(night)
        mat = material(night, key, snap, info, project)
    except (Bad, MN.Unclear) as e:
        return "stop", [f"托管没接手：取材料失败（{e}）"], False
    ident = night.ident(key)
    night.log("custody_judge", issue=ident, run=info["run"]["id"], timeout_s=timeout)
    ctx = {"session_id": status["session"]["id"], "project": project, "repo": night.plan["repo"], "night": night.id,
           "issue": ident, "title": snap["issues"][key].get("title"), "question": mat["agent 的请求"],
           "received": {"issue": ident, "run": info["run"]["id"], "comment_id": info["comment"].get("id"),
                        "comment": mat["agent 的请求"], "blocked_at": info["blocked_at"],
                        "material_sha256": hashlib.sha256(json.dumps(mat, ensure_ascii=False, sort_keys=True).encode()).hexdigest()}}
    try:
        judged = G.judge(mat, timeout, night.d / "custody")
    except G.JudgeError as e:
        with L.open_store() as store:
            G.record_suspend(store, ctx, None, "我这次没判断完（超时或出错），不替你定", {**ctx["received"], "judge_error": str(e)})
        return "stop", [f"托管没接手：{e}"], False
    with L.open_store() as store:
        dec, stop_why = G.gate(store, ctx, judged)
        night.log("custody_gate", issue=ident, decision=dec["id"], action=dec["action"], why=stop_why)
        if stop_why:
            return "stop", stop_why, False
        res = R.deliver(night, key, dec["id"], info["blocked_at"], store)
    if res["sent"] and not res["reasons"]:
        return "hold", res["text"]
    return "stop", res["reasons"] or ["托管回复没送到"], res["unclear"]
