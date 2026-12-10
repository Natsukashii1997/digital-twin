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
合并账本里每一条结果不明的合并都单独出一条（不管账本里那个 PR 是什么状态、还在不在）；合并账本有坏行或读不了，
多出一条 unknown_result，并且所有 PR 那几行的处理办法前面加「先核这个 PR 合过没有」（坏行可能正好是某次合并的记录）。
「停下了」的原因按 REASONS 逐条认（原文来自 ops/dt_worktree.py 和 autoloop_grants.check_row，测试按源码核全）；
认不出的不给续接建议，原话交常浩看。账本里沿用旧数据的行（carried）标出原来是哪次取的，要先现查再判。

每一条都带 redo=False：诊断只给方案，「准备重试」不等于「允许重试」；要重试、续接、重派，按 how 里写的人和入口办。

  failure_triage.py diagnose [--id 账本编号 …] [--json]
      不给 --id：诊断账本里卡住、停了、待验证的行和全部对不上的；给了只诊断这几行（找不到的列在 missing）
环境变量：DT_OPENLOOP_DIR（同 openloop.py）、DT_PF_STATUS、DT_BOOT_TIME（门卫状态，同 ops/dt_worktree.py）、
DT_NETWAIT_LOG（同 netwait.py）、DT_MERGE_DIR（同 merge_policy.py）。
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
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
    "unknown_result": "不重试、不重派，先对账。合并类：gh pr view 看这个 PR 合上没有，再看合并账本的核对（merge_policy.py status）。"
                      "派单类：请常浩在电脑上看出口账本明细（sudo \"/Library/Application Support/DigitalTwin/gate/bin/dt-gate-hub\" run autoloop_exits show）"
                      "和恢复闸（同一入口 run autoloop_recovery status，只给开没开、冻结了哪些），工人进程看 ps -u dt-worker",
    "auth": "停下这个动作，按拍板请求模块整理给常浩：恢复、续接、重派、收掉都由他定；不能换执行方或拆单绕过",
    "env": "先查环境能不能恢复（门卫状态、等网络记录、通道在线）；环境好了再按原授权续接，续接命令由常浩在电脑上跑",
    "timeout": "看最近一次进展：在做的问负责方，到期没动静的经账本处置记一次新的下次检查时间；不自动重派",
    "test_fail": "取失败的检查和日志（gh pr checks、gh run view --log-failed），写成返修：会话开的 PR 交回原会话，"
                 "工人单要重新派一单（续接带不进失败证据），新单要常浩点卫士确认卡",
    "worker_exit": "看这一轮停下的原因和本单分支上已提交的改动；要接着做，由常浩在电脑上跑续接命令（resume-dispatch），技能只准备命令",
    "external": "写明在等什么、下次检查时间；没到点不催，到点了提醒负责方",
    "none": "不是故障：按账本处置或日报的拍板办",
}
UNRECOGNIZED = "停下的原因没认出来：不准备续接，把原话交常浩看，等他定"
CARRIED = "这一行沿用 {} 那次的数据，这次没取到新的：先现查真实状态再判"
MERGE_HOLD = "合并账本不完整（{}），先 gh pr view 核这个 PR 合过没有，再按下面办："
# 「停下了」的原因怎么归类，按顺序先命中的算（ops/dt_worktree.py 的 Refused、after_run 和 check_grant，同 autoloop_grants.check_row）。
# 第三项是换掉这一类处理办法的那句：事件来源或身份对不上、工作目录和分支对不上，都不给续接建议。
# 测试从 dt_worktree.py 源码把全部原因抽出来，逐条对预期分类；那边加了新原因，这里和测试的表都要跟着加
INTEGRITY = ("派单事件的来源或身份对不上：不准备续接，先查这一轮的事件是谁发的（autoloop_readonly.py fetch 看事件来源），"
             "按拍板请求把原话交常浩定")
STATE = ("工作目录、分支或代次边界和记录对不上：不准备续接，请常浩在电脑上只读核对 dt-worker 里这张单的工作目录和分支，"
         "把原话交他定")
REASONS = (
    # 派单事件本身不可信或对不上：按授权不足停下，不续接
    ("派单事件的单号或代次不对", "auth", INTEGRITY), ("派单事件的内容读不懂", "auth", INTEGRITY),
    ("这一轮有不是派单网关发来的事件", "auth", INTEGRITY), ("这一轮的事件不属于同一张任务单", "auth", INTEGRITY),
    ("事件对象不是任务单号", "auth", INTEGRITY), ("不认识的事件类型", "auth", INTEGRITY), ("这一轮没有派单事件", "auth", INTEGRITY),
    # dt-gate 写的文件读不了、格式坏了：环境
    ("凭证镜像格式不对", "env", None), ("不合格式", "env", None),
    ("凭证", "auth", None), ("已作废", "auth", None), ("代次不对", "auth", None), ("比这张单上次跑的旧", "auth", None),
    ("任务已完成", "auth", None), ("和凭证记的范围对不上", "auth", None), ("任务单的仓库或执行方对不上", "auth", None),
    ("续接时范围、仓库或执行方和第一轮不一样", "auth", None), ("五要素原文里有分隔标记", "auth", None),
    ("分钟上限", "timeout", None),
    # 工作目录、分支、代次边界和记录对不上：准入拒绝，不是工人退出
    ("工作目录或分支对不上", "env", STATE), ("同名分支或工作目录", "env", STATE), ("工作目录不在本单分支上", "env", STATE),
    ("分支不见了", "env", STATE), ("代次边界", "env", STATE), ("没记下起点", "env", STATE), ("没有派单记录", "env", STATE),
    ("派单目录不对", "env", STATE),
    ("门卫规则", "env", None), ("工人不开工", "env", None), ("读不到", "env", None), ("格式不对", "env", None),
    ("准备工作目录失败", "env", None), ("认不出提示词的位置", "env", None), ("取不到", "env", None),
    # 真正的工人中途退出
    ("进程没清干净", "worker_exit", None), ("被中台取消", "worker_exit", None), ("被取消", "worker_exit", None),
    ("提交或交接失败", "worker_exit", None),
)
# 合并账本里认得的事件（merge_policy.py、merge_act.py 写的全部；测试按源码核），和每种事件少不了的字段、字段值要长什么样。
# 按写入方 merge_act.py 的真实写法：每个字段写入方一定写这个键；值按下面的检查核类型和格式，不只看非空——
# 结果记录是 merge_policy.merges() 拿来结算的，一个乱写的合并提交号也不能让一次合并被当成结清。
SHA40 = re.compile(r"[0-9a-f]{40}")   # 同 merge_act.SHA40：GitHub 给的提交号


def _sha(v):
    return isinstance(v, str) and SHA40.fullmatch(v) is not None


def _pr(v):
    """PR 号：正整数，或只由 ASCII 数字组成的字符串（isdigit 会认「²」这类，int() 转不了，不用它）。"""
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return v > 0
    return isinstance(v, str) and re.fullmatch(r"[0-9]+", v) is not None and int(v) > 0


CHECKS = {
    "id": lambda v: isinstance(v, str) and v != "" and v == v.strip(),
    "repo": lambda v: isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+", v) is not None,
    "pr": _pr,
    "sha": _sha,
    "sha_or_none": lambda v: v is None or _sha(v),
    "pid": lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0,
    "text": lambda v: isinstance(v, str) and v.strip() != "",
    "state": lambda v: v in ("OPEN", "CLOSED"),          # merge_act 只在 PR 关了、或开着且版本换了时写 not_merged
}
_REVERT = {"id": "id", "repo": "repo", "pr": "pr"}
MERGE_EVENTS = {
    "intent": {"id": "id", "repo": "repo", "pr": "pr", "head": "sha"},
    "started": {"id": "id", "pid": "pid"},
    "merged": {"id": "id", "merge_commit": "sha"},
    "failed": {"id": "id", "why": "text"},
    "unsure": {"id": "id", "why": "text"},
    "merged_unknown": {"id": "id", "head_now": "sha_or_none", "merge_commit": "sha_or_none"},   # GitHub 可能没给，空是正常的
    "not_merged": {"id": "id", "state_now": "state", "head_now": "sha_or_none", "why": "text"},
    "bypass": {"repo": "repo", "pr": "pr"},
    "bypass_unknown": {"repo": "repo", "pr": "pr"}, "bypass_cleared": {"repo": "repo", "pr": "pr"},   # 待核实、核实不算（#491）
    "revert_intent": _REVERT, "revert_opened": _REVERT, "revert_checked": _REVERT, "revert_unsure": _REVERT, "revert_quiet": _REVERT,
}


def merge_record_ok(r):
    """一条合并账本记录是不是写入方会写出来的样子：事件认得、每个字段都在、值的类型和格式对。"""
    need = MERGE_EVENTS.get(r.get("event"))
    if need is None or any(k not in r or not CHECKS[c](r[k]) for k, c in need.items()):
        return False
    if r["event"] == "not_merged" and r["state_now"] == "OPEN" and r["head_now"] is None:
        return False        # 开着却没合上：只有版本换了才写，开着的版本一定读到了
    return True


MERGE_NEEDS_INTENT = ("started", "merged", "failed", "unsure", "merged_unknown", "not_merged")


def reason_rule(reason):
    """「停下了」的原因归哪一类、要不要换掉处理办法：(类, 换的那句或 None)；认不出返回 None。"""
    for word, kind, how in REASONS:
        if word in reason:
            return kind, how
    return None


def reason_kind(reason):
    rule = reason_rule(reason)
    return rule[0] if rule else None


# 账本里几句固定的「卡住」原因（openloop.py dispatch_row、relay_row 的 blocked 和 evidence）
UNKNOWN_BLOCKED = ("接单程序没消息", "停单后轮次还活着")
AUTH_BLOCKED = ("中台没有接这张单",)
ENV_BLOCKED = ("派单事件没送到中台",)
CHECK_FAILED = "检查失败："
# 送审接力卡住（openloop.relay_row）：送审失败、回信没送回会话、驿窗自动往返停下
RELAY_STUCK = ("送审没送成", "送审失败", "回信没送回会话", "驿窗自动往返停下")
PF_STALE_SECONDS = 10 * 60   # 同 ops/dt_worktree.py
PF_ACCOUNT = "dt-worker"


def ev(source, at, text):
    return {"source": source, "at": at, "text": text}


def verdict(row, kind, evidence, note="", how=None, hold=None):
    """hold：合并账本不完整时，PR 那几行的处理办法前面加一句先核合没合过。"""
    carried = bool(row.get("carried"))
    lead = (MERGE_HOLD.format(hold) if hold else "") + (CARRIED.format(row.get("carried_from") or "更早") + "。" if carried else "")
    return {"id": row.get("id"), "what": row.get("what"), "project": row.get("project"), "state": row.get("state"),
            "stalled": bool(row.get("stalled")), "carried": carried, "carried_from": row.get("carried_from"),
            "kind": kind, "name": KINDS[kind], "evidence": evidence,
            "how": lead + (how or HOW[kind]) + (f"（{note}）" if note else ""), "redo": False}


def stop_reason(row):
    """派单行「停下了」的原因（openloop 把轮次结论第一行放进 blocked）；不是这种行返回 None。"""
    b = str(row.get("blocked") or "")
    return b[len(openloop.STOPPED):].lstrip("：: ") if b.startswith(openloop.STOPPED) else None


def source_of(row, ledger_at):
    """证据出处：账本是推出来的副本，写明哪次扫的；沿用旧数据的行写明原来是哪次取的。"""
    if row.get("carried"):
        return f"账本（{ledger_at} 扫描；这一行沿用 {row.get('carried_from') or '更早'} 的数据）"
    return f"账本（{ledger_at} 扫描）"


def classify(row, ledger_at, unsettled=(), env=None, mismatch=False, hold=None):
    """一行判成哪一类。ledger_at：账本是哪次扫的（证据出处）；unsettled：这一行对应的结果不明的合并；
    env：门卫、网络的现状（environment() 给的），只在派单类故障里附上；hold：合并账本不完整的说明（只给 PR 行）。"""
    env = env or {}
    src = source_of(row, ledger_at)
    base = [ev(src, row.get("evidence_at"), row.get("evidence") or "")]
    blocked = str(row.get("blocked") or "")
    evidence = str(row.get("evidence") or "")
    if blocked:
        base.append(ev(src, row.get("evidence_at"), f"卡在：{blocked}"))
    if mismatch:   # 对不上的一节字段不一样（openloop.mismatches_of）：since 是第一次发现，事实是这次扫描核的（沿用的除外）
        said = ev(f"{row.get('project')} {row.get('where') or ''}".strip(), row.get("since"),
                  f"记录写着：{openloop.clip(row.get('text'), 120)}（第一次发现于 {row.get('since')}）")
        return verdict({**row, "what": openloop.clip(row.get("text"), 80)}, "mismatch",
                       [said, ev(src, None if row.get("carried") else ledger_at, f"事实：{row.get('fact') or '（没写）'}")])
    if unsettled:
        return verdict(row, "unknown_result",
                       base + [ev("合并账本", m.get("at"), f"合并请求结果不明（版本 {str(m.get('head'))[:7]}，记录 {m.get('id')}）")
                               for m in unsettled], hold=hold)
    if any(w in blocked for w in UNKNOWN_BLOCKED):
        return verdict(row, "unknown_result", base, "轮次可能还在跑，重派会重复做")
    reason = stop_reason(row)
    if reason is not None or any(w in blocked for w in AUTH_BLOCKED + ENV_BLOCKED):
        extra = [ev(e["source"], e["at"], e["text"]) for e in env.get("problems", [])]
        rule = ("auth", None) if any(w in blocked for w in AUTH_BLOCKED) else ("env", None) \
            if any(w in blocked for w in ENV_BLOCKED) else reason_rule(reason)
        if rule is None:   # 认不出：不当成可以续接的工人退出
            return verdict(row, "worker_exit", base + extra, how=UNRECOGNIZED)
        kind, how = rule
        if kind == "timeout":
            return verdict(row, "timeout", base, "这张单的时限用完了，接着做要重新派")
        return verdict(row, kind, base + (extra if kind in ("env", "worker_exit") else []), how=how)
    if CHECK_FAILED in evidence:
        return verdict(row, "test_fail", base, hold=hold)
    if row.get("source") == "relay" and row.get("state") == "卡住" or any(w in evidence or w in blocked for w in RELAY_STUCK):
        return verdict(row, "env", base, "送审通道的问题：送审失败、回信没送回会话、驿窗自动往返停下（到顶要常浩本人授权），先看驿窗")
    if row.get("state") == "等外部":
        return verdict(row, "external", base, "已过下次检查时间" if row.get("stalled") else "", hold=hold)
    if row.get("stalled") and row.get("state") != "等你":
        return verdict(row, "timeout", base + [ev(src, row.get("check_at"), "到了下次检查时间，证据没变")], hold=hold)
    if row.get("state") in ("卡住", "待验证"):
        return verdict(row, "timeout", base, "原因账本里没写清，先只读核对真实状态", hold=hold)
    return verdict(row, "none", base, hold=hold)


def boot_time():
    """本次开机时间（秒），同 ops/dt_worktree.boot_time；读不出返回 None。"""
    if os.environ.get("DT_BOOT_TIME"):
        return os.environ["DT_BOOT_TIME"]
    try:
        out = subprocess.run(["/usr/sbin/sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.match(r"\{ sec = (\d+),", out)
    return m.group(1) if m else None


def pf_problem(now_ts=None):
    """门卫规则在不在生效：判法和工人开工前的 ops/dt_worktree.pf_problem 一样（测试逐条对照），在生效返回 None，
    否则返回原因。这里只用来说明环境，不分临时、长期。工人侧那份装在 dt-worker 那边，主账号的安装位置没有它，所以照抄一份。"""
    p = Path(os.environ.get("DT_PF_STATUS") or "/Library/Application Support/DigitalTwin/pf-dt-worker.status")
    try:
        text = p.read_text()
        age = (now_ts or time.time()) - p.stat().st_mtime
    except OSError:
        return "门卫规则没装（没有状态文件）"
    f = dict(kv.split("=", 1) for kv in text.split() if "=" in kv)
    if f.get("state") == "applying" and 0 <= age <= PF_STALE_SECONDS:
        return "门卫规则正在重新加载"
    if f.get("state") != "ok":
        return f"门卫规则没在生效（{f.get('state') or '状态不明'}：{f.get('reason', '').replace('_', ' ')[:80]}）"
    if f.get("enabled") != "yes" or PF_ACCOUNT not in f.get("users", "").split(",") or not f.get("boot"):
        return "门卫规则的状态不对（pf 没开、没管上 dt-worker，或状态文件是旧版）"
    if f["boot"] != boot_time():
        return "门卫规则还没在这次开机后核对过"
    if not 0 <= age <= PF_STALE_SECONDS:
        return f"门卫规则 {int(age // 60)} 分钟没刷新，开机任务可能停了"
    return None


def environment(now=None):
    """门卫规则和网络的现状，只收有问题的。读不了的也算一条（不当成没问题）；等网络记录不存在才算最近没等过。"""
    now = now or dt.datetime.now(openloop.TZ)
    problems = []
    pf = pf_problem(now.timestamp())
    if pf:
        problems.append(ev("门卫状态文件", None, pf))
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
    except FileNotFoundError:
        pass   # 没有记录就是最近没等过网络
    except OSError as e:
        problems.append(ev(f"等网络记录 {netwait.log_path()}", None, f"读不了（{type(e).__name__}）"))
    return {"problems": problems[-5:]}


def pr_key(row):
    m = re.match(r"^pr:([^#]+)#(\d+)$", str(row.get("id") or ""))
    return (m.group(1), m.group(2)) if m else None


def merge_problems(records):
    """合并账本里语法对、内容坏的记录有几条：认不得的事件、缺少关联字段、结果记录找不到它的要合记录。
    merge_policy.merges() 会把这些静默跳过，所以这里单独数，不当成账本完整。"""
    intents = {r.get("id") for r in records if r.get("event") == "intent" and merge_record_ok(r)}
    bad = 0
    for r in records:
        if not merge_record_ok(r) or (r["event"] in MERGE_NEEDS_INTENT and r.get("id") not in intents):
            bad += 1
    return bad


def merge_ledger():
    """（结果不明的合并, 有问题时的说明或 None）。坏行、内容坏的记录都可能正好是某次合并的要合或结果记录，有就不算完整。"""
    try:
        records, bad = merge_policy.lines()
        broken = merge_problems(records)
        pending = merge_policy.unsettled()
    except Exception as e:   # 读不了：不当成没有结果不明的
        return [], f"读不了：{type(e).__name__}"
    why = [f"有 {bad} 行读不出" if bad else "", f"有 {broken} 条记录缺字段、事件认不得或对不上要合记录" if broken else ""]
    why = "，".join(w for w in why if w)
    return pending, (why + "，可能漏了结果不明的合并" if why else None)


def repo_names():
    """合并账本写完整仓库名（Natsukashii1997/digital-twin），账本的 PR 编号用短名（pr:digital-twin#N，openloop.key_of）。
    只按名册里登记的完整仓库名一一对应，不靠截掉 owner 去猜（别的账号下的同名仓库不会被并过来）。GitHub 的 owner 和仓库名
    不分大小写，所以键整体转小写再对（owner 照样整个比，不丢）。返回（对照表, 对不上的原因）：名册读不了，或名册里两个仓库
    的短名一样（账本的 PR 编号只用短名，分不出是哪个账号下的），对照表是 None。"""
    try:
        projects = [p for p in openloop.roster() if p.get("github")]
    except Exception:
        return None, "名册读不了"
    names, seen = {}, {}
    for p in projects:
        full, short = str(p["github"]).lower(), openloop.key_of(p)
        if short.lower() in seen and seen[short.lower()] != full:
            return None, f"名册里 {seen[short.lower()]} 和 {full} 的短名都是 {short}，账本的 PR 编号分不出是哪个"
        seen[short.lower()] = full
        names[full] = short
    return names, None


def merge_key(m, names):
    """（账本短名, PR 号）。名册里没有的仓库保留完整名单出（不猜归属），大小写不同的并成一条；PR 号去掉前导零。"""
    repo, pr = str(m.get("repo")), m.get("pr")
    return ((names or {}).get(repo.lower(), repo.lower()), str(int(pr)) if _pr(pr) else str(pr))   # 号不对的那条已算账本不完整


def diagnose(ids=None, folder=None, now=None):
    ledger = openloop.read_ledger(folder)
    if not ledger:
        return {"ok": False, "why": f"读不了账本 {(folder or openloop.out_dir()) / 'ledger.json'}（还没扫过，或文件坏了）"}
    at = ledger.get("generated_at")
    rows = [(r, False) for r in ledger.get("rows", [])] + [(m, True) for m in ledger.get("mismatches", [])]
    pending, hold = merge_ledger()
    names, why = repo_names()
    if pending and names is None:
        hold = "；".join(x for x in (hold, f"{why}，结果不明的合并对不上账本里的 PR") if x)
    by_pr = {}
    for m in pending:
        by_pr.setdefault(merge_key(m, names), []).append(m)
    known = {r.get("id") for r, _ in rows}
    if ids:
        picked = [(r, mm) for r, mm in rows if r.get("id") in ids]
    else:   # 有问题的行，加上合并账本里每一个结果不明的 PR（不管账本里它什么状态）
        picked = [(r, mm) for r, mm in rows if mm or r.get("stalled") or r.get("state") in ("卡住", "待验证")
                  or (pr_key(r) in by_pr)]
    env = environment(now)
    out = []
    for r, mm in picked:
        k = pr_key(r)
        out.append(classify(r, at, by_pr.get(k, []) if k else [], env, mm, hold if k else None))
    # 合并账本里结果不明、账本里却没有这个 PR 的（已合并、已关闭，或这次没扫到）：照样单出一条，编号和账本同一种写法
    for (repo, pr), ms in sorted(by_pr.items()):
        id_ = f"pr:{repo}#{pr}"
        if id_ in known or (ids and id_ not in ids):
            continue
        out.append(verdict({"id": id_, "what": f"合并记录 {', '.join(str(m.get('id')) for m in ms)}", "project": repo},
                           "unknown_result", [ev("合并账本", m.get("at"), f"合并请求结果不明（{m.get('repo')}#{m.get('pr')}，"
                                                 f"版本 {str(m.get('head'))[:7]}，记录 {m.get('id')}）；账本里没有这个 PR（可能已合并或关闭）")
                                              for m in ms], hold=hold))
    if hold:   # 定向诊断也放：合并账本不完整这件事不随 --id 消失
        out.insert(0, {"id": "merge-ledger", "what": "合并账本", "project": None, "state": None, "stalled": False, "carried": False,
                       "carried_from": None, "kind": "unknown_result", "name": KINDS["unknown_result"],
                       "evidence": [ev(f"合并账本 {merge_policy.ledger_path()}", None, hold)],
                       "how": "合并账本不完整：所有和合并有关的恢复建议先停，请常浩看合并账本（merge_policy.py status）并核对最近合并的 PR",
                       "redo": False})
    reported = {x["id"] for x in out}
    missing = [i for i in (ids or []) if i not in reported]
    return {"ok": True, "ledger_at": at, "merge_ledger": hold or "ok", "items": out, "missing": missing}


def show(result):
    if not result["ok"]:
        return result["why"]
    lines = [f"失败诊断（账本 {result['ledger_at']} 扫描；合并账本：{result['merge_ledger']}）"]
    if not result["items"]:
        lines.append("没有要诊断的事。")
    for x in result["items"]:
        lines.append(f"\n[{x['name']}] {x['id']}  {x['what'] or ''}" + ("（沿用旧数据）" if x.get("carried") else ""))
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
