#!/usr/bin/env python3
"""失败诊断（批 5b-6，#363，规格 docs/技能架构.md 第 9 节）：把未闭环账本里出了问题的事，按八类故障分出来，
每条带上判断用的证据（出处、时间、原文）和这一类的固定处理办法，交给猛鬼兽的 failure-triage 技能写恢复方案。

只读：读账本（openloop.py 写的 ledger.json）、合并账本（merge_policy 的结果不明）、门卫状态文件、等网络记录；
不扫描、不改账本、不派单、不重试、不调 AI。账本是推出来的副本，出处里写明账本是哪次扫的（协议设计第五块 1.3）。

八类（规格第 9 节 5b-6），先成立的算数：
  mismatch        账本和真实情况对不上（账本 mismatches 一节）
  unknown_result  操作结果不明：中台轮次 unknown、停单后轮次还活着、合并账本里结果不明的合并
  auth            授权不足：凭证冻结 / 撤销 / 过期 / 代次作废、派单通道暂停或没有规则
  env             工具或环境故障：门卫规则不在生效、派单事件送不到中台、读不到任务单或镜像、送审没送成
  timeout         超时没进展：工人累计用满时限、到了下次检查时间证据没变（「停了」）
  test_fail       测试失败：PR 的检查失败
  worker_exit     工人异常退出：这一轮被取消或「停下了」而原因不属于上面几类
  external        外部依赖阻塞：等 ChatGPT 回信、等发布、等前一项
不算故障的（在做、等常浩拍板）返回 none，账本处置和日报管它们。

每一条都带 redo=False：诊断只给方案，「准备重试」不等于「允许重试」；要重试、续接、重派，按 how 里写的人和入口办。

  failure_triage.py diagnose [--id 账本编号 …] [--json]
      不给 --id：诊断账本里卡住、停了、待验证的行和全部对不上的；给了只诊断这几行（找不到的列在 missing）
环境变量：DT_OPENLOOP_DIR（同 openloop.py）、DT_PF_STATUS（门卫状态文件）、DT_NETWAIT_LOG（同 netwait.py）、
DT_MERGE_DIR（同 merge_policy.py）。
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import merge_policy  # noqa: E402  结果不明的合并
import netwait  # noqa: E402  等网络记录在哪
import openloop  # noqa: E402  账本位置、读账本、停下了的写法

KINDS = {
    "mismatch": "账本和真实情况对不上",
    "unknown_result": "操作结果不明",
    "auth": "授权不足",
    "env": "工具或环境故障",
    "timeout": "超时没进展",
    "test_fail": "测试失败",
    "worker_exit": "工人异常退出",
    "external": "外部依赖阻塞",
    "none": "不算故障",
}
# 每一类的处理办法：谁来做、先做什么。都不自动重试（redo=False）
HOW = {
    "mismatch": "交事实核对：以 GitHub、中台这些原记录为准，改记录要经原记录方；不能直接写成完成",
    "unknown_result": "不重试、不重派，先对账：合并类看合并账本的核对（merge_policy.py status），派单类请常浩在电脑上看工人进程和出口账本"
                      "（sudo \"/Library/Application Support/DigitalTwin/gate/bin/dt-gate-hub\" run autoloop_recovery status）",
    "auth": "停下这个动作，按拍板请求模块整理给常浩：恢复、续接、重派、收掉都由他定；不能换执行方或拆单绕过",
    "env": "先查环境能不能恢复（门卫状态、等网络记录、通道在线）；环境好了再按原授权续接，续接命令由常浩在电脑上跑",
    "timeout": "看最近一次进展：在做的问负责方，到期没动静的经账本处置记一次新的下次检查时间；不自动重派",
    "test_fail": "取失败的检查和日志（gh pr checks、gh run view --log-failed），写成返修：会话开的 PR 交回原会话，"
                 "工人单要重新派一单（续接带不进失败证据），新单要常浩点卫士确认卡",
    "worker_exit": "看这一轮停下的原因和本单分支上已提交的改动；要接着做，由常浩在电脑上跑续接命令（resume-dispatch），技能只准备命令",
    "external": "写明在等什么、下次检查时间；没到点不催，到点了提醒负责方",
    "none": "不是故障：按账本处置或日报的拍板办",
}
# 「停下了」的原因怎么归类（ops/dt_worktree.py 的 Refused 原因、autoloop_grants.check_row 的拒绝原因）
AUTH_WORDS = ("凭证已冻结", "凭证已撤销", "任务已完成", "凭证已过期", "凭证不允许", "代已作废", "代次不对", "没有这张任务凭证",
              "凭证镜像里没有这张单", "比这张单上次跑的旧")
ENV_WORDS = ("门卫规则", "工人不开工", "读不到", "格式不对", "派单目录不对", "准备工作目录失败", "认不出提示词", "派单事件的内容读不懂",
             "不是派单网关发来的事件")
TIMEOUT_WORDS = ("分钟上限", "超时")
# 账本里几句固定的「卡住」原因（openloop.py dispatch_row、relay_row 的 blocked 和 evidence）
UNKNOWN_BLOCKED = ("接单程序没消息", "停单后轮次还活着")
AUTH_BLOCKED = ("中台没有接这张单",)
ENV_BLOCKED = ("派单事件没送到中台",)
CHECK_FAILED = "检查失败："
RELAY_FAILED = "送审没送成"


def ev(source, at, text):
    return {"source": source, "at": at, "text": text}


def verdict(row, kind, evidence, note=""):
    return {"id": row.get("id"), "what": row.get("what"), "project": row.get("project"), "state": row.get("state"),
            "stalled": bool(row.get("stalled")), "kind": kind, "name": KINDS[kind], "evidence": evidence,
            "how": HOW[kind] + (f"（{note}）" if note else ""), "redo": False}


def stop_reason(row):
    """派单行「停下了」的原因（openloop 把轮次结论第一行放进 blocked）；不是这种行返回 None。"""
    b = str(row.get("blocked") or "")
    return b[len(openloop.STOPPED):].lstrip("：: ") if b.startswith(openloop.STOPPED) else None


def classify(row, ledger_at, unsettled=(), env=None, mismatch=False):
    """一行判成哪一类。ledger_at：账本是哪次扫的（证据出处）；unsettled：这一行对应的结果不明的合并；
    env：门卫、网络的现状（environment() 给的），只在派单类故障里附上。"""
    env = env or {}
    src = f"账本（{ledger_at} 扫描）"
    base = [ev(src, row.get("evidence_at"), row.get("evidence") or "")]
    blocked = str(row.get("blocked") or "")
    evidence = str(row.get("evidence") or "")
    if blocked:
        base.append(ev(src, row.get("evidence_at"), f"卡在：{blocked}"))
    if mismatch:   # 对不上的一节字段不一样（openloop.mismatches_of）：记录在哪、写的什么、事实是什么
        said = ev(f"{row.get('project')} {row.get('where') or ''}".strip(), row.get("since"), f"记录写着：{openloop.clip(row.get('text'), 120)}")
        return verdict({**row, "what": openloop.clip(row.get("text"), 80)}, "mismatch",
                       [said, ev(src, row.get("since"), f"事实：{row.get('fact') or '（没写）'}")])
    if unsettled:
        return verdict(row, "unknown_result",
                       base + [ev("合并账本", m.get("at"), f"合并请求结果不明（版本 {str(m.get('head'))[:7]}，记录 {m.get('id')}）")
                               for m in unsettled])
    if any(w in blocked for w in UNKNOWN_BLOCKED):
        return verdict(row, "unknown_result", base, "轮次可能还在跑，重派会重复做")
    reason = stop_reason(row)
    if reason is not None or any(w in blocked for w in AUTH_BLOCKED + ENV_BLOCKED):
        extra = [ev(e["source"], e["at"], e["text"]) for e in env.get("problems", [])]
        if any(w in blocked for w in AUTH_BLOCKED) or (reason and any(w in reason for w in AUTH_WORDS)):
            return verdict(row, "auth", base)
        if any(w in blocked for w in ENV_BLOCKED) or (reason and any(w in reason for w in ENV_WORDS)):
            return verdict(row, "env", base + extra)
        if reason and any(w in reason for w in TIMEOUT_WORDS):
            return verdict(row, "timeout", base, "这张单的时限用完了，接着做要重新派")
        return verdict(row, "worker_exit", base + extra)
    if CHECK_FAILED in evidence:
        return verdict(row, "test_fail", base)
    if RELAY_FAILED in evidence:
        return verdict(row, "env", base, "送审通道的问题，重新送审前先看驿窗")
    if row.get("state") == "等外部":
        return verdict(row, "external", base, "已过下次检查时间" if row.get("stalled") else "")
    if row.get("stalled") and row.get("state") != "等你":
        return verdict(row, "timeout", base + [ev(src, row.get("check_at"), "到了下次检查时间，证据没变")])
    if row.get("state") in ("卡住", "待验证"):
        return verdict(row, "timeout", base, "原因账本里没写清，先只读核对真实状态")
    return verdict(row, "none", base)


def environment(now=None):
    """门卫规则和网络的现状，只收有问题的。读不了的也算一条（不当成没问题）。"""
    now = now or dt.datetime.now(openloop.TZ)
    problems = []
    pf = Path(os.environ.get("DT_PF_STATUS") or "/Library/Application Support/DigitalTwin/pf-dt-worker.status")
    try:
        kv = dict(line.split("=", 1) for line in pf.read_text(encoding="utf-8").split() if "=" in line)
        if kv.get("state") != "ok":
            problems.append(ev(f"门卫状态文件 {pf}", kv.get("at"), f"state={kv.get('state')} {kv.get('reason', '')}".strip()))
    except OSError as e:
        problems.append(ev(f"门卫状态文件 {pf}", None, f"读不了（{type(e).__name__}）"))
    try:
        since = now - dt.timedelta(hours=6)
        for line in netwait.log_path().read_text(encoding="utf-8").splitlines()[-200:]:
            try:
                r = json.loads(line)
                at = dt.datetime.fromisoformat(str(r.get("at")).replace("Z", "+00:00"))
            except (ValueError, TypeError):
                continue
            if at >= since and r.get("ok") is False:
                problems.append(ev("等网络记录", r.get("at"), f"{r.get('kind')} 等网络没等到：{r.get('error', '')}"))
    except OSError:
        pass   # 没有记录就是最近没等过网络
    return {"problems": problems[-5:]}


def pr_key(row):
    m = re.match(r"^pr:([^#]+)#(\d+)$", str(row.get("id") or ""))
    return (m.group(1), m.group(2)) if m else None


def diagnose(ids=None, folder=None, now=None):
    ledger = openloop.read_ledger(folder)
    if not ledger:
        return {"ok": False, "why": f"读不了账本 {(folder or openloop.out_dir()) / 'ledger.json'}（还没扫过，或文件坏了）"}
    at = ledger.get("generated_at")
    rows = [(r, False) for r in ledger.get("rows", [])] + [(m, True) for m in ledger.get("mismatches", [])]
    if ids:
        picked = [(r, mm) for r, mm in rows if r.get("id") in ids]
        missing = [i for i in ids if i not in {r.get("id") for r, _ in picked}]
    else:
        picked = [(r, mm) for r, mm in rows if mm or r.get("stalled") or r.get("state") in ("卡住", "待验证")]
        missing = []
    try:
        pending = merge_policy.unsettled()
        merge_ok = True
    except Exception:   # 合并账本读不了：不当成没有结果不明的
        pending, merge_ok = [], False
    env = environment(now)
    out = []
    for r, mm in picked:
        k = pr_key(r)
        mine = [m for m in pending if k and (m.get("repo"), str(m.get("pr"))) == k]
        out.append(classify(r, at, mine, env, mm))
    return {"ok": True, "ledger_at": at, "merge_ledger": "ok" if merge_ok else "读不了，结果不明的合并没核",
            "items": out, "missing": missing}


def show(result):
    if not result["ok"]:
        return result["why"]
    lines = [f"失败诊断（账本 {result['ledger_at']} 扫描；合并账本：{result['merge_ledger']}）"]
    if not result["items"]:
        lines.append("没有要诊断的事。")
    for x in result["items"]:
        lines.append(f"\n[{x['name']}] {x['id']}  {x['what'] or ''}")
        for e in x["evidence"]:
            lines.append(f"  证据：{e['source']} {e['at'] or ''} {e['text']}")
        lines.append(f"  怎么办：{x['how']}")
    for i in result["missing"]:
        lines.append(f"\n账本里没有 {i}（可能已经完了，或编号写错了；用 openloop.py show 看现在的编号）")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="失败诊断：账本里出问题的事分八类、带证据和处理办法（只读）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("diagnose", help="诊断账本里卡住、停了、待验证、对不上的事")
    d.add_argument("--id", action="append", help="只诊断这个账本编号，可以给多次")
    d.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    result = diagnose(a.id)
    print(json.dumps(result, ensure_ascii=False, indent=1) if a.json else show(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
