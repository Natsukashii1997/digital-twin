#!/usr/bin/env python3
"""托管送达闸（#134；规格 docs/托管模式-设计.md §2、§3.1「执行授权」、§3.2、§3.3「三道闸」②；ARCHITECTURE 5.7 第 5、6 条；
ADR-014 修订 1；#134 复审遗留：写评论前最后一步查 emergency.json / 停止流程 / frozen，并发验证最后检查与提交之间的窗口）。

deliver() 由夜跑主控在持 tick.lock 时调用（不持锁直接拒绝），按顺序：
  ① 再核：重新对账（collect）并跑完整停机检查（violations），停机原因只能是「这张子单被 agent 标为 blocked」；
     子单仍在父单家族、仍是 blocked；决定在账本里、是回复、对象就是这张子单、还没开始送达；夜跑授权的托管唤醒次数没用完；
     run 额度够（已有 run + 托管预占 + 这次 1 次之后仍低于 max_runs：唤醒的 run 一出现就到上限会被立刻停掉）。
     不过就作废决定（释放账本额度），交回停机路径。
  ② 在夜跑 state.json 的 custody.replies 里预占 1 次 run（先落盘）。
  ③ custody_ledger.begin：现读托管准入、核有效期（过期就作废），issued → executing。
  ④ 最后检查（之后不再有任何等待，直接发）：本次夜跑有 emergency.json（人工 stop 等锁超时后不拿锁直接应急冻结）、
     state.json（从磁盘重读）里有停止流程（stopping / outcome）或冻结（frozen）→ 不发，记没送到（释放额度），交回停机 / 冻结路径。
  ⑤ 以计划里 multica 的登录身份（常浩的成员身份）在子单评论：回复原文 + 末尾〔托管·猛鬼兽代发 d-编号〕。
  ⑥ 发出后立刻复核 emergency.json / 停止流程 / frozen（最后检查和提交之间那一点窗口）：命中就把托管转冻结（汇报标题写
     「托管未能安全收尾」，冻结事项写明这条回复），并让主控停机；回读评论核对作者是计划里的常浩成员，不是就同样冻结托管。
  发送结果不明（命令超时、退出码非 0、输出读不懂）：不重发；只读核对评论里有没有这条标记、子单有没有新 run：
     找到评论 → 记送到；评论列得出来、没有这条、也没有新 run → 记没送到（释放额度）；核不清 → 账本记 UNRECONCILED、
     托管转冻结、主控按 5.3a 以「核不清」停机（回读通过也冻结）。
夜跑 state.json 的 custody.replies 每条：decision、key、issue、session、status（reserved 预占中 / sent 已发 / failed 没送到 /
  unreconciled 核不清）、reserved_at、sent_at、comment_id、runs_before（发之前这张子单已有的 run）、woke（之后出现的 run）、
  blocked_at（这次回答的 blocked 是什么时候设的）。reserved / sent / unreconciled 且还没出现 run 的，计入 run 总数（multica_night）。
不调用模型；不发飞书；不装定时任务。
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import custody as C  # noqa: E402
import custody_ledger as L  # noqa: E402
import multica_night as MN  # noqa: E402

MARKER = "〔托管·猛鬼兽代发 {}〕"


def marker(decision_id):
    return MARKER.format(decision_id)


def blocked_reason(night, key):
    """violations() 里「被 agent 标为 blocked」那一条的原文（两边必须逐字一致）。"""
    return f"{night.ident(key)} 被 agent 标为 blocked"


def only_blocked(night, snap, why):
    """why 里只有 blocked 这一种停机原因时，返回被标为 blocked 的子单 key 列表；否则返回 None（原样停机）。"""
    keys = [c["key"] for c in night.children() if snap["issues"][c["key"]].get("status") == "blocked"]
    marks = {blocked_reason(night, k) for k in keys}
    if not keys or any(w not in marks for w in why):
        return None
    return keys


def replies(night):
    return night.state.setdefault("custody", {}).setdefault("replies", [])


def holds_lock(night):
    """本进程持着这次夜跑的 tick.lock（multica_night.grab_lock 拿到的锁持有到进程结束）。"""
    want = (night.d / "tick.lock").resolve()
    return any(Path(f.name).resolve() == want for f in MN._LOCKS if not f.closed)


def stop_marks(night):
    """最后检查：应急冻结标记、停止流程、冻结。从磁盘现读，不信内存里的 state。返回命中的原因列表。"""
    out = []
    if MN.emergency_file(night.id).exists():
        out.append("本次夜跑已应急冻结（emergency.json）")
    disk = MN.load(night.d / "state.json", {}) or {}
    if disk.get("stopping"):
        out.append("夜跑已进入停止流程")
    if disk.get("outcome"):
        out.append(f"夜跑已结束（{disk['outcome']}）")
    if disk.get("frozen"):
        out.append("夜跑处于冻结状态")
    return out


def find_comment(night, ident, decision_id, since):
    """只读：子单上带这条代发标记的评论。返回 (评论或 None)；列不出来抛 Unclear。"""
    data = night.mc("issue", "comment", "list", ident, "--since", MN.iso(since - dt.timedelta(minutes=1)))
    tag = marker(decision_id)
    hits = [c for c in MN.items(data, "comments") if isinstance(c, dict) and tag in str(c.get("content") or "")]
    return hits[-1] if hits else None


def new_runs(night, ident, before):
    return [r for r in MN.items(night.mc("issue", "runs", ident), "runs") if r.get("id") not in set(before)]


def freeze_custody(reason, items):
    """托管转冻结（收紧方向）；已冻结只补事项。失败只记下来，不挡停机。"""
    try:
        C.do_freeze("night", reason, items=items)
        return ""
    except Exception as e:      # noqa: BLE001
        return f"托管转冻结失败（{type(e).__name__}：{e}）"


def reconcile(night, rec, store, now=None):
    """发送结果不明 / 主控中途没了：只读核对，不重发。返回 rec 的新状态（sent / failed / unreconciled）。"""
    did, ident = rec["decision"], rec["issue"]
    since = MN.parse(rec["reserved_at"])
    try:
        c = find_comment(night, ident, did, since)
        runs = new_runs(night, ident, rec.get("runs_before") or [])
    except Exception as e:      # noqa: BLE001  列不出来：核不清
        L.reconcile(store, did, "unreconciled", {"checked": f"列 {ident} 的评论和 run：{type(e).__name__}: {e}"[:300]}, now=now)
        rec["status"] = "unreconciled"
        return rec["status"]
    if c:
        L.reconcile(store, did, "done", {"checked": f"{ident} 的评论里有标记 {marker(did)}", "comment_found": True,
                                         "comment_id": str(c.get("id") or "?")}, now=now)
        rec.update(status="sent", sent_at=c.get("created_at") or MN.iso(MN.now()), comment_id=c.get("id"))
    elif not runs:
        L.reconcile(store, did, "failed", {"checked": f"{ident} 的评论里没有标记 {marker(did)}，也没有新 run",
                                           "comment_found": False}, now=now)
        rec["status"] = "failed"
    else:                       # 没找到评论却有新 run：说不清是谁唤醒的
        L.reconcile(store, did, "unreconciled", {"checked": f"{ident} 的评论里没有标记，却多了 {len(runs)} 个 run"}, now=now)
        rec["status"] = "unreconciled"
    return rec["status"]


def recheck(night, key, decision, t, store):
    """① 再核。返回不通过的原因列表（空 = 通过）。"""
    out = []
    snap = MN.collect(night)                     # 读不清抛 Unclear，由调用方按核不清停机
    why = MN.violations(night, snap, t)
    keys = only_blocked(night, snap, why)
    if keys is None:
        out.append("再核时出现了别的停机原因：" + "；".join(w for w in why if w != blocked_reason(night, key))[:300])
    elif key not in keys:
        out.append(f"{night.ident(key)} 已经不是 blocked")
    d = L.get(store, decision)
    t_ = d.get("target") or {}
    if d["action"] != "reply" or t_.get("issue") != night.ident(key) or t_.get("night") != night.id:
        out.append(f"决定 {decision} 不是给这张子单的回复")
    if d["status"] != "issued":
        out.append(f"决定 {decision} 现在是「{L.STATUS[d['status']]}」")
    allowed = int(night.state["auth"].get("custody_wakeups") or 0)
    used = sum(1 for r in replies(night) if r.get("status") != "failed")
    if used >= allowed:
        out.append(f"夜跑授权的托管唤醒次数用完了（{used}/{allowed}）")
    total = len(night.state.get("runs", {})) + MN.custody_reserved(night.state) + 1
    if total >= night.limits["max_runs"]:
        out.append(f"run 额度不够：已有 {len(night.state.get('runs', {}))}、托管预占 {MN.custody_reserved(night.state)}，"
                   f"再唤醒 1 次就到上限 {night.limits['max_runs']}")
    return out, snap


def deliver(night, key, decision, blocked_at, store, now=None):
    """送达闸。返回 {"sent": bool, "reasons": [...], "unclear": bool, "text": str}。sent 为真且 reasons 为空才算顺利送到。"""
    if not holds_lock(night):
        raise RuntimeError("送达闸要在持着夜跑主控的锁时调用")
    ident, t = night.ident(key), MN.now()
    try:
        bad, snap = recheck(night, key, decision, t, store)
    except MN.Unclear as e:
        bad, snap = [f"再核时运行记录读不清：{e}"], None
    if bad:
        if L.get(store, decision)["status"] == "issued":
            L.void(store, decision, "送达前再核没过：" + "；".join(bad)[:200], now=now)
        return {"sent": False, "reasons": bad, "unclear": snap is None, "text": ""}
    rec = {"decision": decision, "key": key, "issue": ident, "session": L.get(store, decision)["session_id"],
           "status": "reserved", "reserved_at": MN.iso(MN.now()), "blocked_at": blocked_at,
           "runs_before": [r["id"] for r in snap["runs"][key]], "woke": []}
    replies(night).append(rec)                   # ② 先落盘预占
    night.save()
    night.log("custody_reserve", decision=decision, issue=ident)
    try:
        L.begin(store, decision, now=now)        # ③ 现读托管准入、核有效期
    except L.LedgerError as e:
        rec["status"] = "failed"
        night.save()
        return {"sent": False, "reasons": [f"送达前账本不放行：{e}"], "unclear": False, "text": ""}
    hit = stop_marks(night)                      # ④ 最后检查，之后不再等待
    if hit:
        L.finish(store, decision, "failed", {"refused": "；".join(hit)}, now=now)
        rec["status"] = "failed"
        night.save()
        night.log("custody_refused", decision=decision, why=hit)
        return {"sent": False, "reasons": ["送达闸最后检查拦下了托管回复：" + "；".join(hit)], "unclear": False, "text": ""}
    body = L.read_raw(L.get(store, decision)).get("reply") or ""
    try:                                         # ⑤ 发
        out = night.mc("issue", "comment", "add", ident, "--content-stdin", stdin=f"{body.rstrip()}\n\n{marker(decision)}")
    except MN.Unclear as e:
        L.finish(store, decision, "unknown", {"send_error": str(e)[:300]}, now=now)
        night.log("custody_send_unknown", decision=decision, error=str(e)[:300])
        status = reconcile(night, rec, store, now)
        night.save()
        if status == "sent":
            return post_send(night, rec, store, now)
        if status == "failed":
            return {"sent": False, "reasons": [f"托管回复没发出去（{str(e)[:120]}），核实没送到"], "unclear": False, "text": ""}
        note = freeze_custody("托管回复送没送到核不清", [f"{ident} 的回复 {decision}：发送结果不明，只读核对也核不清"])
        return {"sent": False, "reasons": [f"UNRECONCILED：托管回复 {decision} 送没送到核不清" + (f"；{note}" if note else "")],
                "unclear": True, "text": ""}
    rec.update(status="sent", sent_at=MN.iso(MN.now()), comment_id=(out or {}).get("id") if isinstance(out, dict) else None)
    L.finish(store, decision, "done", {"comment_id": rec["comment_id"]}, now=now)
    night.save()
    night.log("custody_reply", decision=decision, issue=ident, comment_id=rec["comment_id"])
    return post_send(night, rec, store, now)


def post_send(night, rec, store, now=None):
    """⑥ 发出后的复核：应急冻结 / 停止流程 / 冻结、评论作者。命中就冻结托管并让主控停机。"""
    did, ident, reasons = rec["decision"], rec["issue"], []
    hit = stop_marks(night)
    if hit:
        reasons.append("托管回复发出的同时夜跑已停机或冻结：" + "；".join(hit))
    try:
        c = find_comment(night, ident, did, MN.parse(rec["reserved_at"]))
    except Exception as e:      # noqa: BLE001
        c, why = None, f"回读评论失败（{type(e).__name__}）"
    else:
        why = "回读不到这条评论"
    if c is None:
        reasons.append(f"托管回复 {did} 发出后{why}，核对不了是以谁的身份发的")
    elif c.get("author_type") != "member" or c.get("author_id") != night.plan["owner_member_id"]:
        reasons.append(f"托管回复 {did} 不是以常浩的成员身份发的（{c.get('author_type')} {str(c.get('author_id'))[:8]}）")
    elif not rec.get("comment_id"):
        rec["comment_id"] = c.get("id")
        night.save()
    if reasons:
        note = freeze_custody("托管回复发出后复核没过", [f"{ident} 的回复 {did}：" + "；".join(reasons)])
        if note:
            reasons.append(note)
        night.log("custody_post_check", decision=did, why=reasons)
        return {"sent": True, "reasons": reasons, "unclear": False, "text": ""}
    d = L.get(store, did)
    return {"sent": True, "reasons": [], "unclear": False,
            "text": f"托管已替常浩回复 {ident}：{d['summary']}（{did}，评论唤醒的 run 计入 run 总数）。"}
