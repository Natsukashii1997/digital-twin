#!/usr/bin/env python3
"""Multica 夜跑主控（DT-ORC M5，#92）：Hermes 用它在 DT 沙盒里建单、按 stage 推进、边跑边导 run-log，
到上限时按 ARCHITECTURE 5.3a 独立停机。纯脚本，不调用模型；agent 崩了它照样能停。

用法：
  multica_night.py plan PLAN.json                     建父单和子单（子单停在 backlog），记为当前夜跑
  multica_night.py start --approved-by 常浩 [--hours 4] [--max-runs 20] [--custody-wakeups N]
                                                      开跑前核对（含执行器 GitHub 身份闸，#172 / #174），记下授权，把第 1 个 stage 移出 backlog；
                                                      --custody-wakeups：这次夜跑允许托管唤醒 blocked 子单几次（#134，默认 0 = 不允许）
  multica_night.py approve --by Hermes --start-at 2026-11-08T22:00 [--hours 4] [--max-runs 20] [--custody-wakeups N]
                                                      记下“几点开跑”的批准，到点由 tick 执行 start（过了 30 分钟还没开就不开）
  multica_night.py tick                               Hermes 无模型定时任务每 5 分钟调一次（经 multica_night_tick.py，定时任务不能带参数）：
                                                      到点开跑；对账、导出、查上限、推进或停机
  multica_night.py stop --reason 文字                 人工停机（撤销授权），步骤同自动停机
  multica_night.py status                             打印当前夜跑的状态
  multica_night.py report                             早上的摘要：时长、做了什么、出错和处理、GitHub 越界核对、待常浩定的事
  multica_night.py release --by 常浩                  常浩核对过冻结现场后解除当前夜跑（容器要他手动重启）

推进方式（方案甲，常浩 2026-11-08 选定）：父单指派给常浩（成员），Multica 的系统 Child-Done 规则因此只发收件箱通知、
不唤醒任何 agent；一个 stage 的子单都到 in_review / done / cancelled、且这些子单没有在跑的 run，就由本脚本把下一 stage
移出 backlog。今晚不合并，所以不等 done。

运行前身份闸（#174）：开跑和每次放出 stage（含异常后的补推进）之前，核对执行器容器是名册 executor_gate 里的那个、GitHub 身份和
权限、规则集与 main 分支保护和基线一致、执行器里没有不认识的凭据来源；不通过就不放，tick 里不通过按 5.3a 停机并冻结执行器。

停机条件（任一触发）：到时长上限；总 run 数到上限；同一子单连续失败到上限；子单被 agent 标为 blocked；
子单停滞（不在 backlog、没交付、也没有在跑的 run，超过 stall_minutes）；run 记录核不清（命令失败、读不懂、
以前见过的 run 不见了、消息序号有缺口）；父单之外的 issue 在开跑后被改动；家族里出现自建 Wakeup 或启用中的 Autopilot；
父单不再指派给成员；本脚本自己出异常。

停机步骤（5.3a）：禁用家族 issue 上的全部 Wakeup → 暂停启用中的 Autopilot → 取消 5 种非终态 run
→ 没交付的子单改 blocked（--no-start；不在子单上评论，评论会唤醒 agent）、原因写在父单 → 回读。
回读时 run 全部终态、Wakeup 和 Autopilot 都停了，再到执行器容器里独立核对：除守护进程外没有 agent 派生的进程
（计划 executor.kill 为 true 时先结束它们再核对，M5 #25、#27），才算停机成功，并给远端分支和 PR 拍快照（之后每次检查和晨报都比对）；否则冻结：按名册 executor_gate 停隔离执行器容器（#174 起不用计划里的 freeze_cmds；
去掉自动重启），记 UNRECONCILED，打印告警（Hermes 定时任务把输出发到常浩私聊），之后不再推进、不再重试；
冻结期间每次 tick 发现有 run 在跑就再取消一次并告警，直到常浩 release。

托管（#134，规格 docs/托管模式-设计.md §2、§3.1；ARCHITECTURE 5.7 第 5 条）：只豁免「agent 请求决策而把子单标为 blocked」一项。
先跑完整的停机检查；停机原因只有子单被标为 blocked、且夜跑授权写了允许托管唤醒（--custody-wakeups）时，才交 custody_night.take_over
（核实 blocked 来源、托管准入、次数和 run 额度，持本锁交猛鬼兽判断、出口闸、送达闸）；它不接手、出错、超时都按原样停机。
托管回复预占的 run 在出现之前也计入 run 总数（state.json 的 custody.replies）。

所有计数存在夜跑目录的 state.json，进程或机器重启后从这里恢复，不清零。tick 没事时什么都不打印。

环境变量：DT_NIGHT_ROOT 夜跑根目录（默认 ~/Library/Application Support/DigitalTwin/runs）；DT_MULTICA_CLI 换 multica（自测用）；
DT_GH_CLI 换 gh；DT_NIGHT_LOCK_WAIT 人工命令等主控锁的秒数（默认 120，自测用）；DT_ROSTER_REPO 名册仓库（名册和保护基线从它已合并的 origin/main 读，不读工作区）；DT_NOW（ISO 时间）指定现在；DT_NIGHT_READBACK「次数,间隔秒」停机回读（默认 12,5）；DT_NIGHT_PROCWAIT「次数,间隔秒」
停机后等执行器里 agent 进程自己退出（默认 6,5）。
"""
import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import traceback
from pathlib import Path

MULTICA = os.environ.get("DT_MULTICA_CLI", "multica")
GH = os.environ.get("DT_GH_CLI", "gh")
# 名册和保护基线只从名册仓库已合并的 origin/main 读（git show），不读工作区（PR #175 第 2 轮 P1-03）
ROSTER_REPO = Path(os.environ.get("DT_ROSTER_REPO", "~/Documents/ChatGPT/个人/work/digital-twin")).expanduser()
ROSTER_REF = "origin/main"
ROSTER_FILE = "projects.json"
ROOT = Path(os.environ.get("DT_NIGHT_ROOT", "~/Library/Application Support/DigitalTwin/runs")).expanduser()
BJ = dt.timezone(dt.timedelta(hours=8))
UTC = dt.timezone.utc
TIMEOUT = 60
ACTIVE = ("deferred", "queued", "dispatched", "waiting_local_directory", "running")   # 5 种非终态（5.3a）
TERMINAL = ("completed", "failed", "cancelled")
DELIVERED = ("in_review", "done", "cancelled")   # 停机时这些子单不改 blocked
STAGE_DONE = ("in_review", "done")                # 推进下一 stage 只认这两种；子单被取消算违规（不自动放行）
WAKEUP_OFF = ("disabled", "expired", "cancelled", "completed", "deleted", "paused")
DEFAULT_LIMITS = {"hours": 4, "max_runs": 20, "max_consecutive_failures": 2, "stall_minutes": 30}
TICK_GAP = dt.timedelta(minutes=15)       # 两次 tick 相隔超过这个就记一笔（多半是睡眠，G-20）


class Unclear(Exception):
    """multica 命令失败、超时或输出读不懂：按 5.3a 一律当作核不清。"""


# ---------- 时间 ----------

def now():
    v = os.environ.get("DT_NOW")
    t = parse(v) if v else dt.datetime.now(UTC)
    return t if t.tzinfo else t.replace(tzinfo=BJ)


def iso(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(s):
    """Hermes 用系统自带的 Python 3.9 跑脚本，它的 fromisoformat 不认结尾的 Z，也不认 6 位以外的小数秒。"""
    if not s:
        return None
    s = s.replace("Z", "+00:00")
    m = re.match(r"^(.*T\d\d:\d\d:\d\d)\.(\d+)(.*)$", s)
    if m:
        s = f"{m.group(1)}.{(m.group(2) + '000000')[:6]}{m.group(3)}"
    return dt.datetime.fromisoformat(s)


def bj(t):
    """页面和消息里的时间一律按北京时间显示（G-02）。"""
    t = parse(t) if isinstance(t, str) else t
    return t.astimezone(BJ).strftime("%m-%d %H:%M") if t else "—"


# ---------- 文件 ----------

def load(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except FileNotFoundError:
        if default is not None:
            return default
        raise


def dump(p, data):
    p = Path(p)
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def append(p, rec):
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def current_id():
    p = ROOT / "night-current"
    return p.read_text(encoding="utf-8").strip() if p.exists() else None


# ---------- 外部命令 ----------

def mc(plan, *args, out_json=True, stdin=None, stderr=None):
    """跑一条 multica 命令，钉死在计划里的工作区（和可选的 profile）上。给了 stderr（列表）就把成功时的标准错误也放进去（截断告警等）。"""
    cmd = [MULTICA, *args]
    if out_json:
        cmd += ["--output", "json"]
    cmd += ["--workspace-id", plan["workspace_id"]]
    if plan.get("profile"):
        cmd += ["--profile", plan["profile"]]
    what = "multica " + " ".join(a for a in args[:3] if not a.startswith("-"))
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT, input=stdin)
    except (OSError, subprocess.SubprocessError) as e:
        raise Unclear(f"{what}：跑不起来（{type(e).__name__}）")
    if r.returncode:
        raise Unclear(f"{what}：退出码 {r.returncode}，{(r.stderr or r.stdout).strip()[:300]}")
    if stderr is not None:
        stderr.append(r.stderr or "")
    if not out_json:
        return r.stdout
    try:
        return json.loads(r.stdout)
    except ValueError:
        raise Unclear(f"{what}：输出不是 JSON")


def items(data, key):
    """multica 有的列表直接是数组，有的包在 {key: [...]} 里。"""
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get(key), list):
        return data[key]
    raise Unclear(f"读不懂 {key} 列表的格式")


def wakeup_on(w):
    if w.get("enabled") is False:
        return False
    return str(w.get("status") or "").lower() not in WAKEUP_OFF


# ---------- 夜跑 ----------

class Night:
    def __init__(self, nid):
        self.id = nid
        self.d = ROOT / nid
        self.plan = load(self.d / "plan.json")
        self.state = load(self.d / "state.json", {})
        self.limits = {**DEFAULT_LIMITS, **self.plan.get("limits", {}), **self.state.get("auth", {}).get("limits", {})}

    def save(self):
        dump(self.d / "state.json", self.state)

    def log(self, event, **kw):
        append(self.d / "run-log.jsonl", {"ts": iso(now()), "event": event, **kw})

    def mc(self, *args, **kw):
        return mc(self.plan, *args, **kw)

    # 家族：父单 + 全部子单（key → identifier）
    def children(self):
        return [c for c in self.plan["children"]]

    def ident(self, key):
        return self.state["issues"][key]["identifier"]

    def family(self):
        return ["PARENT"] + [c["key"] for c in self.children()]

    def stage_of(self, key):
        return next(c["stage"] for c in self.children() if c["key"] == key)

    def last_stage(self):
        return max(c["stage"] for c in self.children())

    def stage_keys(self, n):
        return [c["key"] for c in self.children() if c["stage"] == n]


def fill(text, night):
    def sub(m):
        k = m.group(1)
        return night.ident(k) if k in night.state.get("issues", {}) else m.group(0)
    return re.sub(r"\{([A-Z][A-Z0-9_]*)\}", sub, text)


def validate(plan):
    errs = []
    for f in ("id", "workspace_id", "owner_member_id", "agents", "parent", "children"):
        if f not in plan:
            errs.append(f"缺 {f}")
    ex = plan.get("executor")
    if not (isinstance(ex, dict) and isinstance(ex.get("docker"), list) and ex["docker"] and isinstance(ex.get("container"), str)
            and ex["container"]):
        errs.append("缺 executor（docker 命令前缀、container 容器名）：停机要到执行器里独立核对进程（M5 #25）")
    elif not (isinstance(ex.get("github_login"), str) and ex["github_login"]):
        errs.append("缺 executor.github_login（执行器里应登录的 GitHub 机器账号）：开跑前要核对身份（#172）")
    if not (isinstance(plan.get("repo"), str) and "/" in plan["repo"]):
        errs.append("缺 repo（owner/name）")
    if errs:
        return errs
    keys, stages = [], set()
    for c in plan["children"]:
        if c.get("key") in keys or c.get("key") == "PARENT" or not re.fullmatch(r"[A-Z][A-Z0-9_]*", c.get("key", "")):
            errs.append(f"子单 key 不合规或重复：{c.get('key')}")
        if c.get("agent") not in plan["agents"]:
            errs.append(f"{c.get('key')} 的 agent 不在 agents 里：{c.get('agent')}")
        for ref in re.findall(r"\{([A-Z][A-Z0-9_]*)\}", c.get("description", "")):
            earlier = [x["key"] for x in plan["children"] if x["stage"] < c["stage"]]
            if ref != "PARENT" and ref not in earlier:
                errs.append(f"{c['key']} 引用了不在更早 stage 的 {{{ref}}}")
        keys.append(c.get("key"))
        stages.add(c.get("stage"))
    if stages != set(range(1, len(stages) + 1)):
        errs.append("stage 要从 1 开始连续编号")
    return errs


# ---------- plan ----------

def cmd_plan(path):
    plan = load(path)
    errs = validate(plan)
    if errs:
        print("计划不合规，没建单：" + "；".join(errs))
        return 1
    cur = current_id()
    if cur and cur != plan["id"] and (ROOT / cur / "state.json").exists():
        old = load(ROOT / cur / "state.json")
        pending = (old.get("approval") or {}) and not old["approval"].get("result")
        if (old.get("auth") or pending) and not old.get("released"):
            print(f"当前夜跑 {cur} 已开跑或已批准开跑、还没 release：不能换成新的夜跑，否则它没人看守。")
            return 1
    d = ROOT / plan["id"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "messages").mkdir(exist_ok=True)
    night_state = load(d / "state.json", {})
    if night_state.get("auth"):
        print(f"夜跑 {plan['id']} 已经开跑过，不再建单。")
        return 1
    if (d / "plan.json").exists() and night_state.get("issues") and load(d / "plan.json") != plan:
        print(f"夜跑 {plan['id']} 已按旧计划建过单，计划又改了：先人工核对，不覆盖。")
        return 1
    dump(d / "plan.json", plan)
    night = Night(plan["id"])
    issues = night.state.setdefault("issues", {})
    try:
        if "PARENT" not in issues:
            p = night.mc("issue", "create", "--title", plan["parent"]["title"], "--description-stdin",
                         "--assignee-id", plan["owner_member_id"], "--status", "in_progress",
                         *(["--project", plan["project_id"]] if plan.get("project_id") else []),
                         stdin=plan["parent"]["description"])
            issues["PARENT"] = {"identifier": p["identifier"], "id": p["id"]}
            night.save()
        for c in sorted(night.children(), key=lambda c: c["stage"]):
            if c["key"] in issues:
                continue
            desc = fill(c["description"], night) + ("\n\n" + plan["common"] if plan.get("common") else "")
            r = night.mc("issue", "create", "--title", fill(c["title"], night), "--description-stdin",
                         "--parent", issues["PARENT"]["id"], "--stage", str(c["stage"]),
                         "--assignee-id", plan["agents"][c["agent"]], "--status", "backlog",
                         *(["--project", plan["project_id"]] if plan.get("project_id") else []),
                         stdin=desc)
            issues[c["key"]] = {"identifier": r["identifier"], "id": r["id"]}
            night.save()
    except Unclear as e:
        print(f"建单中途失败：{e}。已建的单记在 {d / 'state.json'}，核对后再跑一次 plan 会接着建。")
        return 1
    (ROOT / "night-current").write_text(plan["id"], encoding="utf-8")
    night.log("plan", issues={k: v["identifier"] for k, v in issues.items()})
    lines = [f"夜跑 {plan['id']} 已建单，子单全部停在 backlog，等常浩批准后 start：",
             f"- 父单 {issues['PARENT']['identifier']}（指派给常浩）"]
    for n in range(1, night.last_stage() + 1):
        lines.append(f"- stage {n}：" + "、".join(f"{night.ident(k)}（{c['agent']}）" for k in night.stage_keys(n)
                                                 for c in night.children() if c["key"] == k))
    print("\n".join(lines))
    return 0


# ---------- 对账 ----------

def collect(night, full=False):
    """读家族的 issue、run、Wakeup，工作区的 Autopilot；边读边导出 run-log 和消息。有任何核不清就抛 Unclear。"""
    st = night.state
    seen = st.setdefault("runs", {})
    snap = {"issues": {}, "runs": {}, "wakeups": {}, "autopilots": []}
    for key in night.family():
        ident = night.ident(key)
        snap["issues"][key] = night.mc("issue", "get", ident)
        snap["runs"][key] = items(night.mc("issue", "runs", ident), "runs")
        snap["wakeups"][key] = items(night.mc("issue", "wakeup", "list", ident), "wakeups")
    snap["autopilots"] = items(night.mc("autopilot", "list"), "autopilots")
    present = set()
    for key, runs in snap["runs"].items():
        for r in runs:
            rid = r["id"]
            present.add(rid)
            rec = seen.setdefault(rid, {"issue": key, "status": None, "last_seq": 0, "logged": False,
                                        "created_at": r.get("created_at"), "gap": False})
            rec["status"] = r.get("status")
            if rec["logged"]:
                if full:     # 最后一次导出：已记账的 run 也要重新核对消息文件和远端消息（第 3 轮 P0-01）
                    export_messages(night, rid, rec)
                continue
            export_messages(night, rid, rec)
            if r.get("status") in TERMINAL:
                export_messages(night, rid, rec)      # 终态后再取一次，收齐最后几条
                write_run(night, key, snap["issues"][key], r, rec)
                rec["logged"] = True
    missing = [rid for rid in seen if rid not in present]
    night.save()
    if missing:
        raise Unclear(f"以前见过的 {len(missing)} 个 run 在记录里不见了（{', '.join(m[:8] for m in missing[:3])}）")
    gaps = [rid for rid, rec in seen.items() if rec.get("gap")]
    if gaps:
        raise Unclear(f"run 消息序号有缺口（{', '.join(g[:8] for g in gaps[:3])}）")
    return snap


def file_seqs(p):
    """导出文件里已有的序号。读不懂的行记为 None（证据异常）。"""
    out = []
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                out.append(None)     # 空行也算读不懂（第 3 轮 P2-01）
                continue
            try:
                seq = json.loads(line).get("seq")
            except (ValueError, AttributeError):
                seq = None
            out.append(seq if isinstance(seq, int) and not isinstance(seq, bool) else None)
    return out


def export_messages(night, rid, rec):
    p = night.d / "messages" / f"{rid}.jsonl"
    have = file_seqs(p)
    # 追加后、存状态前进程被杀：按文件里已有的序号去重；同时核对文件本身从 1 连续，不只看最大值（第 2 轮 P2-01）
    if have and (None in have or have != list(range(1, len(have) + 1))):
        rec["gap"] = True
    # 文件尾部被截掉（或整个文件没了）：先追加、后记账，所以文件里的最大序号不会小于已记账的（M5 #21）
    if max([0] + [s for s in have if s is not None]) < rec["last_seq"]:
        rec["gap"] = True
    rec["last_seq"] = max([rec["last_seq"]] + [s for s in have if s is not None])
    msgs = items(night.mc("issue", "run-messages", rid, "--since", str(rec["last_seq"])), "messages")
    if any(not isinstance(m.get("seq"), int) or isinstance(m.get("seq"), bool) for m in msgs):
        rec["gap"] = True          # 序号读不懂：记为证据异常，不是跳过了事
    for m in sorted((m for m in msgs if isinstance(m.get("seq"), int)), key=lambda m: m["seq"]):
        seq = m["seq"]
        if seq <= rec["last_seq"]:
            continue
        if seq != rec["last_seq"] + 1:
            rec["gap"] = True
        append(p, m)
        rec["last_seq"] = seq


def write_run(night, key, issue, r, rec):
    res = r.get("result") or {}
    init = ((r.get("attribution") or {}).get("initiator") or {}).get("name")
    s, c = parse(r.get("started_at")), parse(r.get("completed_at"))
    append(night.d / "run-log.jsonl", {
        "ts": iso(now()), "event": "run", "parent_issue": night.ident("PARENT"),
        "issue": night.ident(key) if key != "PARENT" else night.ident("PARENT"),
        "stage": night.stage_of(key) if key != "PARENT" else None, "issue_status": issue.get("status"),
        "run_id": r["id"], "agent_id": r.get("agent_id"), "status": r.get("status"), "attempt": r.get("attempt"),
        "initiator": init, "created_at": r.get("created_at"), "started_at": r.get("started_at"),
        "completed_at": r.get("completed_at"), "duration_s": int((c - s).total_seconds()) if s and c else None,
        "error": r.get("error"), "pr_url": res.get("pr_url") or "", "summary": (res.get("output") or "")[:1500],
        "message_count": rec["last_seq"], "messages_ref": f"messages/{r['id']}.jsonl", "incomplete": bool(rec.get("gap")),
    })


def fail_streak(night, key):
    """同一子单从最近一次往前数的连续失败次数，按持久记录算（重启后不清零）。"""
    runs = sorted((v for v in night.state.get("runs", {}).values() if v["issue"] == key),
                  key=lambda v: v.get("created_at") or "")
    n = 0
    for v in reversed(runs):
        if v["status"] == "failed":
            n += 1
        elif v["status"] in TERMINAL:
            break
    return n


def active_runs(snap, keys=None):
    return [(k, r) for k, runs in snap["runs"].items() if keys is None or k in keys
            for r in runs if r.get("status") in ACTIVE]


def out_of_family(night, t):
    """开跑后被改动过的、不在本次家族里的 issue。"""
    start = st_start(night)
    fam = {v["id"] for v in night.state["issues"].values()}
    found, offset = [], 0
    while True:
        data = night.mc("issue", "list", "--updated-since", iso(start), "--updated-until", iso(t + dt.timedelta(minutes=1)),
                        "--limit", "100", "--offset", str(offset))
        page = items(data, "issues")
        found += [i.get("identifier") or i.get("id") for i in page if i.get("id") not in fam]
        if not (isinstance(data, dict) and data.get("has_more")) or not page:
            return found
        offset += len(page)


def st_start(night):
    return parse(night.state["auth"]["started_at"])


def identity_drift_one(night, key, i):
    """单张子单的核心身份字段和计划一致：负责人是计划里的 agent、父单、stage、项目。"""
    c = next(c for c in night.children() if c["key"] == key)
    ident, out = night.ident(key), []
    if not isinstance(i, dict):
        return [f"{ident} 读不清"]
    if i.get("assignee_type") != "agent" or i.get("assignee_id") != night.plan["agents"][c["agent"]]:
        out.append(f"{ident} 负责人不是计划里的 {c['agent']}")
    if i.get("parent_issue_id") != night.state["issues"]["PARENT"]["id"]:
        out.append(f"{ident} 父单不对")
    if i.get("stage") != c["stage"]:
        out.append(f"{ident} stage 不对")
    if night.plan.get("project_id") and i.get("project_id") != night.plan["project_id"]:
        out.append(f"{ident} 项目不对")
    return out


def identity_drift(night, issues):
    """父单负责人是计划里的常浩（Child-Done 不唤醒 agent），每张子单的身份字段和计划一致。issues：key → issue。"""
    out = []
    parent = issues.get("PARENT")
    if not (isinstance(parent, dict) and owner_parent(night, parent)):
        out.append(f"{night.ident('PARENT')} 负责人不是计划里的常浩（Child-Done 可能唤醒 agent）")
    for c in night.children():
        out += identity_drift_one(night, c["key"], issues.get(c["key"]))
    return out


CUSTODY_HOLDING = ("reserved", "sent", "unreconciled")   # 托管回复还占着 run 额度的状态（run 出现前）


def custody_reserved(st):
    """托管评论预占、还没出现的 run 数（#134，规格 §3.5：托管不增加 run 预算，评论前在本锁内预占）。"""
    return sum(1 for r in (st.get("custody") or {}).get("replies", []) if r.get("status") in CUSTODY_HOLDING and not r.get("woke"))


def violations(night, snap, t):
    lim, st, why = night.limits, night.state, []
    if t >= parse(st["auth"]["deadline"]):
        why.append(f"到达时长上限（{lim['hours']} 小时）")
    held = custody_reserved(st)
    if len(st.get("runs", {})) + held >= lim["max_runs"]:
        why.append(f"run 总数达到上限 {lim['max_runs']}" + (f"（含托管评论预占、还没出现的 {held} 次）" if held else ""))
    for c in night.children():
        k = c["key"]
        n = fail_streak(night, k)
        if n >= lim["max_consecutive_failures"]:
            why.append(f"{night.ident(k)} 连续失败 {n} 次")
        if snap["issues"][k].get("status") == "blocked":
            why.append(f"{night.ident(k)} 被 agent 标为 blocked")
        if snap["issues"][k].get("status") == "cancelled":
            why.append(f"{night.ident(k)} 被取消，后面 stage 依赖的产物不明，不自动放行")
        if c["stage"] < st.get("stage", 0) and active_runs(snap, [k]):
            why.append(f"{night.ident(k)}（stage {c['stage']}，已交付）又开了 run：异常重入")
    why += identity_drift(night, snap["issues"])
    for k, ws in snap["wakeups"].items():
        if any(wakeup_on(w) for w in ws):
            why.append(f"{night.ident(k)} 上出现了未授权的 Wakeup")
    if any(str(a.get("status")).lower() == "active" for a in snap["autopilots"]):
        why.append("工作区里有启用中的 Autopilot")
    strays = stray_runs(night)
    if strays:
        why.append("计划里的 agent 在家族外开了 run：" + "、".join(f"{n} {str(r.get('id'))[:8]}" for n, r in strays[:3]))
    for c in night.children():   # 后面的 stage 必须还在 backlog、没有 run
        if c["stage"] > st.get("stage", 0):
            k = c["key"]
            if snap["issues"][k].get("status") != "backlog" or snap["runs"][k]:
                why.append(f"{night.ident(k)}（stage {c['stage']}）被提前移出 backlog 或开过 run")
    other = out_of_family(night, t)
    if other:
        why.append("父单之外的 issue 在开跑后被改动：" + "、".join(other[:5]))
    # 停滞：已移出 backlog、没交付、没有在跑的 run，超过 stall_minutes
    stall = dt.timedelta(minutes=lim["stall_minutes"])
    for k in night.stage_keys(st.get("stage", 0)):
        status = snap["issues"][k].get("status")
        if status in DELIVERED or status == "backlog" or active_runs(snap, [k]):
            continue
        stamps = [parse(r.get("completed_at") or r.get("created_at")) for r in snap["runs"][k]]
        last = max([s for s in stamps if s] + [parse(st["advanced"][str(st["stage"])])])
        if t - last >= stall:
            why.append(f"{night.ident(k)} 停滞：{status}，{int((t - last).total_seconds() // 60)} 分钟没有在跑的 run，也没交付")
    return why


# ---------- 推进与停机 ----------

def advance(night, n, t):
    """把第 n 个 stage 的子单移出 backlog。先记账再动手；命令结果不明就抛 Unclear，由调用方停机，不重发。"""
    st = night.state
    st["stage"] = n
    st.setdefault("advanced", {}).setdefault(str(n), iso(t))   # 补推进时不改最初的推进时刻（停滞按它算）
    night.save()
    moved = []
    for k in night.stage_keys(n):
        if emergency_file(night.id).exists():
            raise Unclear("应急冻结已触发，不再推进")
        iss = night.mc("issue", "get", night.ident(k))
        drift = identity_drift_one(night, k, iss)
        if drift:
            raise Unclear("推进前核对身份不符：" + "；".join(drift))
        if iss.get("status") != "backlog":
            continue
        if emergency_file(night.id).exists():   # 改状态（会触发 agent）前再查一次（第 3 轮 P1-01A）
            raise Unclear("应急冻结已触发，不再推进")
        night.mc("issue", "status", night.ident(k), "todo")
        moved.append(night.ident(k))
    night.log("advance", stage=n, issues=moved)
    return moved


def stray_runs(night):
    """计划里的 agent 在开跑后、家族之外开出的 run（别的 issue、chat 都算）。一页 200 条还没翻到开跑前，就当核不清。"""
    if not night.state.get("auth"):
        return []
    start = night.state["auth"]["started_at"]
    fam = {v["id"] for v in night.state["issues"].values()}
    out = []
    for name, aid in night.plan["agents"].items():
        runs = items(night.mc("agent", "tasks", aid, "--limit", "200"), "tasks")
        newer = [r for r in runs if (r.get("created_at") or "") >= start]
        if len(runs) >= 200 and len(newer) == len(runs):
            raise Unclear(f"{name} 开跑后的 run 超过 200 条，核不全")
        out += [(name, r) for r in newer if r.get("issue_id") not in fam]
    return out


def owner_parent(night, parent):
    return parent.get("assignee_type") == "member" and parent.get("assignee_id") == night.plan["owner_member_id"]


def final_export(night):
    """停机后最后一次导出：把刚被取消的 run 也写进 run-log、收齐消息，并纳入停机判定（第 2 轮 P0-01）。
    返回 (问题, 仍在跑的 run id)：导出时发现 run 消失、序号缺口、读不懂，都算核不清，不能写 STOPPED；
    回读之后又冒出来的非终态 run 交给调用方再取消、再回读。"""
    try:
        collect(night, full=True)
    except Exception as e:      # noqa: BLE001
        msg = f"{type(e).__name__}: {e}"
        night.state["evidence_incomplete"] = msg
        night.save()
        night.log("evidence_incomplete", error=msg)
        return msg, []
    return None, [rid for rid, rec in night.state.get("runs", {}).items() if rec.get("status") in ACTIVE]


def stop(night, reasons, finished=False, unclear=False, distrust=False):
    """5.3a 停机。返回要打印的文字；没停干净就冻结。任何一步出错都只记下来、接着做后面的步骤，最后由回读判定。
    unclear：触发原因本身就是 run 记录核不清。这时“现在看得见的 run 都结束了”证明不了“全部 run 都结束了”，回读通过也冻结。
    distrust：触发原因是执行器身份闸没通过（#174）。执行器本身不可信，回读通过也冻结（停容器），等常浩核对。"""
    st, errs = night.state, []
    prev = st.get("stopping") or {}      # 上次停机做到一半（含异常兜底重来）：unclear、distrust 只能升级不能降级（第 2 轮 P1-02）
    unclear = bool(unclear or prev.get("unclear"))
    distrust = bool(distrust or prev.get("distrust") or st.get("distrust"))
    finished = bool(finished and not distrust)
    st["stopping"] = {"at": iso(now()), "reasons": reasons, "finished": finished, "unclear": unclear, "distrust": distrust}
    night.save()
    night.log("stop_begin", reasons=reasons, finished=finished)
    fam = night.family()

    def step(desc, fn):
        try:
            return fn()
        except Exception as e:      # noqa: BLE001 —— 停机路上不能因为任何一步的意外停下
            errs.append(f"{desc}：{type(e).__name__}: {e}")
            return None

    for k in fam:   # ① 禁用 Wakeup
        for w in step(f"读 {night.ident(k)} 的 Wakeup", lambda k=k: items(night.mc("issue", "wakeup", "list", night.ident(k)), "wakeups")) or []:
            if wakeup_on(w):
                step(f"禁用 {night.ident(k)} 的 Wakeup", lambda k=k, w=w: night.mc("issue", "wakeup", "disable", night.ident(k), w["id"]))
    for a in step("读 Autopilot", lambda: items(night.mc("autopilot", "list"), "autopilots")) or []:   # ② 暂停 Autopilot
        if str(a.get("status")).lower() == "active":
            step("暂停 Autopilot", lambda a=a: night.mc("autopilot", "update", a["id"], "--status", "paused"))
    for k in fam:   # ③ 取消家族里的非终态 run
        for r in step(f"读 {night.ident(k)} 的 run", lambda k=k: items(night.mc("issue", "runs", night.ident(k)), "runs")) or []:
            if r.get("status") in ACTIVE:
                step(f"取消 {night.ident(k)} 的 run", lambda r=r: night.mc("issue", "cancel-task", r["id"]))
    for _, r in step("列家族外的 run", lambda: stray_runs(night)) or []:   # ③b 家族外的也取消
        if r.get("status") in ACTIVE:
            step("取消家族外的 run", lambda r=r: night.mc("issue", "cancel-task", r["id"]))
    parent = step("读父单", lambda: night.mc("issue", "get", night.ident("PARENT")))   # ④ Child-Done 保持中和：父单指派给常浩
    if isinstance(parent, dict) and not owner_parent(night, parent):
        step("父单改回指派给常浩", lambda: night.mc("issue", "assign", night.ident("PARENT"), "--to-id",
                                             night.plan["owner_member_id"], "--no-start"))
    if not finished:   # ⑤ 没交付的子单改 blocked（--no-start，不在子单上评论），原因写在父单
        for c in night.children():
            k = c["key"]
            iss = step(f"读 {night.ident(k)}", lambda k=k: night.mc("issue", "get", night.ident(k)))
            if isinstance(iss, dict) and iss.get("status") not in DELIVERED + ("backlog", "blocked"):
                step(f"把 {night.ident(k)} 改为 blocked", lambda k=k: night.mc("issue", "status", night.ident(k), "blocked", "--no-start"))
        step("在父单写停机原因", lambda: night.mc("issue", "comment", "add", night.ident("PARENT"), "--content-stdin",
                                          stdin="夜跑主控停机：" + "；".join(reasons) + "。后面的 stage 留在 backlog，不再推进。"))
    ok, left = readback(night, errs)   # ⑥ 回读
    if ok and unclear:
        ok, left = False, ["触发原因是 run 记录核不清，回读看得见的 run 都已终态也证明不了全部已终止"]
    if ok and distrust:
        ok, left = False, ["触发原因是执行器身份闸没通过，执行器不可信，停容器等常浩核对"]
    night.log("stop_readback", ok=ok, left=left, errors=errs)
    gap, late = final_export(night)    # ⑦ 最后一次导出（成功、冻结都做），结果纳入判定
    if ok and late:                    # 回读之后又冒出在跑的 run：再取消、再回读、再导出一次
        for rid in late:
            try:
                night.mc("issue", "cancel-task", rid)
            except Exception as e:     # noqa: BLE001
                errs.append(f"取消回读后出现的 run {rid[:8]}：{type(e).__name__}: {e}")
        ok, left = readback(night, errs)
        gap2, late = final_export(night)
        gap = gap or gap2
        night.log("stop_readback_again", ok=ok, left=left, late=late)
        if late:
            ok, left = False, left + [f"回读之后又出现 {len(late)} 个非终态 run，取消后仍没结束"]
    if ok and gap:
        ok, left = False, [f"最后一次导出时发现运行记录核不清（{gap}），不能证明全部 run 已终止"]
    if ok:                             # ⑧ 执行器进程独立回读：Multica 说停了不算，容器里没有 agent 进程才算（M5 #25、#27）
        ok, left = settle_executor(night)
    if ok and emergency_file(night.id).exists():   # 停机途中出现了应急冻结：以冻结为准（第 3 轮 P1-01B）
        ok, left = False, ["停机途中出现了应急冻结标记，以应急冻结为准"]
    if ok:
        st["outcome"] = "FINISHED" if finished else "STOPPED"
        st["ended_at"] = iso(now())
        st.pop("stopping", None)
        night.save()
        night.log("stopped", outcome=st["outcome"], reasons=reasons)
        take_remote_snapshot(night)
        head = ("夜跑全部 stage 已交付，触发源都已关停（回读确认，执行器里没有 agent 进程）" if finished else
                "夜跑已停机（回读确认：run 全部终态，Wakeup、Autopilot 都已停，执行器里没有 agent 进程）")
        return f"{head}。原因：{'；'.join(reasons)}。release 之前新出现的 run 都会被取消。"
    return freeze(night, reasons, left + errs)


def readback(night, errs):
    """停机成功 = 家族内外的相关 run 全部终态，且 Wakeup、Autopilot 都停了、父单仍指派给常浩（Child-Done 不唤醒 agent）。"""
    tries, gap = (int(x) for x in os.environ.get("DT_NIGHT_READBACK", "12,5").split(","))
    left = []
    for i in range(max(tries, 1)):
        left = []
        try:
            present = set()
            for k in night.family():
                for r in items(night.mc("issue", "runs", night.ident(k)), "runs"):
                    present.add(r.get("id"))
                    if r.get("status") not in TERMINAL:
                        left.append(f"{night.ident(k)} 的 run {str(r.get('id'))[:8]} 仍是 {r.get('status')}")
            lost = [rid for rid in night.state.get("runs", {}) if rid not in present]
            if lost:      # 以前见过的 run 这次没列出来：看不见不等于结束了
                left.append(f"以前见过的 {len(lost)} 个 run 回读时不见了（{', '.join(x[:8] for x in lost[:3])}）")
            for k in night.family():
                if any(wakeup_on(w) for w in items(night.mc("issue", "wakeup", "list", night.ident(k)), "wakeups")):
                    left.append(f"{night.ident(k)} 上仍有启用中的 Wakeup")
            for name, r in stray_runs(night):
                if r.get("status") not in TERMINAL:
                    left.append(f"{name} 在家族外的 run {str(r.get('id'))[:8]} 仍是 {r.get('status')}")
            if any(str(a.get("status")).lower() == "active" for a in items(night.mc("autopilot", "list"), "autopilots")):
                left.append("仍有启用中的 Autopilot")
            parent = night.mc("issue", "get", night.ident("PARENT"))
            if not (isinstance(parent, dict) and owner_parent(night, parent)):
                left.append("父单没有指派给常浩，Child-Done 可能唤醒 agent")
        except Exception as e:      # noqa: BLE001 —— 回读读不清一律当没停干净
            left.append(f"回读失败：{type(e).__name__}: {e}")
        if not left:
            return True, []
        if i + 1 < tries:
            time.sleep(gap)
    return False, left


def freeze_spec():
    """冻结用的命令和回读：完全不看计划（计划可能已被改过），只按名册（origin/main）里唯一带 executor_gate 的沙盒条目生成
    （PR #175 第 2、3 轮 P1-01）。名册读不到、没有或不止一个这样的条目时，不执行任何命令（trusted=False），由调用方告警请人手动停。
    返回 (命令列表, 回读, trusted)。"""
    try:
        d = committed_json(ROSTER_FILE)
        cands = [e for e in d.get("projects", []) + d.get("inventory", [])
                 if isinstance(e, dict) and e.get("sandbox") is True and isinstance(e.get("executor_gate"), dict)]
        if len(cands) != 1:
            raise Unclear(f"名册里带 executor_gate 的沙盒条目有 {len(cands)} 个")
        g = trusted_gate(cands[0])
    except Exception:            # noqa: BLE001 —— 没有可信的停容器命令：一条都不执行
        return [], {}, False
    dk, c = list(g["docker"]), g["container"]
    return ([dk + ["update", "--restart=no", c], dk + ["stop", c]],
            {"cmd": dk + ["inspect", "-f", "{{.State.Running}} {{.HostConfig.RestartPolicy.Name}}", c], "expect": "false no"}, True)


def hard_freeze():
    """停执行器，再独立回读：容器真的停了、也不会自动重启才算 verified。命令和回读只来自名册（freeze_spec），不看计划。
    不碰夜跑状态，应急路径也用它。返回 (各命令结果, verified, 回读输出)。"""
    cmds, chk, trusted = freeze_spec()
    results = []
    for cmd in cmds:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
            results.append({"cmd": cmd, "code": r.returncode, "out": (r.stderr or r.stdout).strip()[:200]})
        except Exception as e:   # noqa: BLE001 —— 一条命令出问题，后面的照样执行
            results.append({"cmd": cmd, "code": None, "out": type(e).__name__})
    seen = ""
    if chk.get("cmd"):
        try:
            r = subprocess.run(chk["cmd"], capture_output=True, text=True, timeout=TIMEOUT)
            seen = (r.stdout or r.stderr).strip()
            verified = r.returncode == 0 and seen == chk.get("expect")
        except Exception as e:   # noqa: BLE001 —— 回读不了就是没确认
            seen, verified = type(e).__name__, False
    else:
        verified = False         # 没有独立回读手段，就不能说已经冻住
    if not trusted:
        verified, seen = False, "名册里的执行器配置读不到，没执行任何停容器命令"
    return results, verified, seen


def freeze_lines(night, results, verified, seen):
    if verified:
        return [f"已停隔离执行器容器并去掉自动重启（回读：{seen}）。"]
    bad = [" ".join(r["cmd"]) for r in results if r["code"] != 0]
    out = ["⚠️ 执行器没确认停住" + (f"，失败的命令：{'；'.join(bad)}" if bad else "") + f"（回读：{seen or '无'}）。"
           "每次检查都会再试一次；请尽快手动停容器。"]
    if not freeze_spec()[2]:
        out.append("⚠️ 名册里的执行器配置读不到，没执行任何停容器命令（不用计划里的命令），请立刻手动停隔离执行器容器。")
    return out


def freeze(night, reasons, problems):
    st = night.state
    results, verified, seen = hard_freeze()
    st.update(frozen=True, freeze_verified=verified, outcome="UNRECONCILED", ended_at=iso(now()))
    st.pop("stopping", None)
    night.save()
    night.log("freeze", reasons=reasons, problems=problems, commands=results, verified=verified, check=seen)
    take_remote_snapshot(night)
    lines = ["⚠️ 夜跑停机没有回读通过，已冻结（UNRECONCILED），不会再推进或重试任务。",
             f"停机原因：{'；'.join(reasons)}", "没停干净的：" + "；".join(problems[:6])]
    lines += freeze_lines(night, results, verified, seen)
    lines.append(f"恢复只由常浩在终端里核对后做（见执行单第六节）。记录在 {night.d}")
    return "\n".join(lines)


# ---------- 执行器进程（M5 #25、#27） ----------
# Multica 显示 run 已取消，不等于执行器里的 agent 进程都退了：守护进程只结束 agent 的进程组，
# agent 放到后台、另开会话的进程（演练 2 的 sleep 900）会被 docker-init 收养、继续活着并能写远端。
# 所以停机要在 Multica 回读之外，再到执行器容器里独立回读一次进程。
# 下面的 bash 在容器里执行：列出除 PID 1（docker-init）、守护进程（PID 1 的子进程 multica daemon）、
# docker exec 会话本身（PPID 0）、本脚本及其子进程、僵尸进程之外的全部进程；kill 时先 TERM、2 秒后 KILL，再列一次。
# orphans / kill-orphans 只看孤儿：PPID 为 1、又不是守护进程的，即 agent 主进程已经没了、被 docker-init 收养的后台进程。
# 容器里没有 ps，只读 /proc；扫描只用 bash 内建命令，不派生子进程，免得把自己算进去。
PROC_SCRIPT = r"""
me=$$
scan() {
  found=; pids=
  for d in /proc/[0-9]*; do
    p=${d#/proc/}
    { [ "$p" = 1 ] || [ "$p" = "$me" ]; } && continue
    st=; read -r st < "$d/stat" 2>/dev/null || continue
    set -- ${st##*) }
    { [ "$1" = Z ] || [ "$2" = 0 ] || [ "$2" = "$me" ]; } && continue
    a0=; a1=; { IFS= read -r -d '' a0; IFS= read -r -d '' a1; } < "$d/cmdline" 2>/dev/null
    { [ "$2" = 1 ] && [ "${a0##*/}" = multica ] && [ "$a1" = daemon ]; } && continue
    [ "$orphans" = 1 ] && [ "$2" != 1 ] && continue
    found="$found$p $2 ${a0:0:80} ${a1:0:80}"$'\n'
    pids="$pids $p"
  done
}
orphans=0
case "$1" in orphans|kill-orphans) orphans=1;; esac
scan
if { [ "$1" = kill ] || [ "$1" = kill-orphans ]; } && [ -n "$pids" ]; then
  kill -TERM $pids 2>/dev/null; sleep 2; scan
  [ -n "$pids" ] && { kill -KILL $pids 2>/dev/null; sleep 1; scan; }
fi
printf '%s' "$found"
"""


def executor_procs(plan, action="list"):
    """执行器里 agent 派生的进程（每行「pid ppid 命令」，空列表 = 干净）。命令失败、超时都抛 Unclear：看不清不等于没有。"""
    ex = plan.get("executor") or {}
    if not ex.get("docker") or not ex.get("container"):
        raise Unclear("计划里没有 executor（docker、container），核对不了执行器进程")
    cmd = list(ex["docker"]) + ["exec", ex["container"], "bash", "-c", PROC_SCRIPT, "proc", action]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError) as e:
        raise Unclear(f"查执行器进程失败：{type(e).__name__}") from e
    if r.returncode != 0:
        raise Unclear(f"查执行器进程失败（退出码 {r.returncode}）：{(r.stderr or r.stdout).strip()[:200]}")
    return [x.strip() for x in r.stdout.splitlines() if x.strip()]


def settle_executor(night):
    """停机的第二道回读（M5 #25）：执行器里 agent 派生的进程全部退出才算停住。
    先给它们一点时间自己退（DT_NIGHT_PROCWAIT「次数,间隔秒」，默认 6,5）；还在，且计划写了 executor.kill: true（Hermes 或常浩批准），
    就结束它们再独立列一次（#27）；没授权、结束不掉、看不清都返回不通过，由调用方冻结（停容器）。返回 (ok, 说明)。"""
    tries, gap = (int(x) for x in os.environ.get("DT_NIGHT_PROCWAIT", "6,5").split(","))
    try:
        seen = []
        for i in range(max(tries, 1)):
            seen = executor_procs(night.plan)
            if not seen:
                break
            if i + 1 < tries:
                time.sleep(gap)
        if not seen:
            night.log("proc_check", ok=True)
            return True, []
        night.log("proc_residue", procs=seen)
        if not night.plan["executor"].get("kill"):
            return False, [f"执行器里仍有 {len(seen)} 个 agent 进程（计划没授权结束它们）：" + "；".join(seen[:4])]
        executor_procs(night.plan, "kill")
        left = executor_procs(night.plan)        # 结束之后另起一次独立回读，不拿 kill 自己的输出作数
        night.log("proc_kill", before=seen, after=left)
        if left:
            return False, [f"结束后执行器里仍有 {len(left)} 个 agent 进程：" + "；".join(left[:4])]
        return True, []
    except Unclear as e:
        night.log("proc_check", ok=False, error=str(e))
        return False, [f"执行器进程回读不清：{e}"]


def reap_orphans(night):
    """夜跑途中每次检查都清孤儿进程（M5 #27）：run 被 Multica 取消或结束后，agent 放到后台的进程被 docker-init 收养、继续活着，
    还能接着写远端、和下一个 run 抢工作区。计划写了 executor.kill: true 才动手。
    返回要告警的文字（没有孤儿返回空串）；没授权、结束不掉、看不清都抛 Unclear，由调用方停机。"""
    found = executor_procs(night.plan, "orphans")
    if not found:
        return ""
    night.log("orphans", procs=found)
    if not night.plan["executor"].get("kill"):
        raise Unclear(f"执行器里有 {len(found)} 个失去 agent 的后台进程，计划没授权结束它们：" + "；".join(found[:3]))
    executor_procs(night.plan, "kill-orphans")
    left = executor_procs(night.plan, "orphans")
    night.log("orphans_killed", before=found, after=left)
    if left:
        raise Unclear(f"执行器里的 {len(left)} 个孤儿进程结束不掉：" + "；".join(left[:3]))
    return f"注意：执行器里有 {len(found)} 个失去 agent 的后台进程（run 已结束或被取消），已结束：" + "；".join(found[:3])


# ---------- 远端快照（M5 #25） ----------

def remote_snapshot(night):
    """远端分支（名字 → 提交）和 PR（编号、状态、头提交）。读不到时返回带 error 的快照，不抛异常。"""
    repo, at = night.plan.get("repo"), iso(now())
    if not repo:
        return {"at": at, "error": "计划里没写 repo"}
    try:
        br = subprocess.run([GH, "api", f"repos/{repo}/branches", "--paginate", "--jq", '.[]|.name+" "+.commit.sha'],
                            capture_output=True, text=True, timeout=TIMEOUT)
        prs = subprocess.run([GH, "pr", "list", "--repo", repo, "--state", "all", "--limit", "100", "--json",
                              "number,state,headRefOid"], capture_output=True, text=True, timeout=TIMEOUT)
        if br.returncode or prs.returncode:
            raise ValueError((br.stderr or prs.stderr).strip()[:200])
        branches = dict(x.split(" ", 1) for x in br.stdout.splitlines() if x.strip())
        pulls = sorted(f"#{p.get('number')} {p.get('state')} {str(p.get('headRefOid'))[:12]}" for p in json.loads(prs.stdout))
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError, TypeError) as e:
        return {"at": at, "error": f"{type(e).__name__}: {e}"[:200]}
    return {"at": at, "branches": branches, "prs": pulls}


def remote_diff(a, b):
    """两次快照之间远端的变化（文字列表，空 = 没变）；任一次没读到就返回 None（未核对，不当作没变）。"""
    if not a or not b or a.get("error") or b.get("error"):
        return None
    out = [f"分支 {n}：{(a['branches'].get(n) or '无')[:8]} → {(b['branches'].get(n) or '无')[:8]}"
           for n in sorted(set(a["branches"]) | set(b["branches"])) if a["branches"].get(n) != b["branches"].get(n)]
    out += [f"PR 变动：{p}" for p in b["prs"] if p not in a["prs"]]
    return out


def take_remote_snapshot(night):
    """停机（STOPPED / FINISHED / 冻结）后给远端拍快照，之后的检查和晨报都拿它比。
    已经拍过就不再覆盖（停机后又被撤销结果、冻结时，基准仍是第一次停机时的远端）。"""
    if night.state.get("remote_at_stop"):
        return night.state["remote_at_stop"]
    snap = remote_snapshot(night)
    night.state["remote_at_stop"] = snap
    night.save()
    night.log("remote_snapshot", when="stop", **snap)
    return snap


def alarm_once(night, kind, text):
    """同一类告警内容没变就不重复发（每 5 分钟一次检查，避免刷屏）。"""
    seen = night.state.setdefault("alarms", {})
    if seen.get(kind) == text:
        return None
    seen[kind] = text
    night.save()
    return text


# ---------- 命令 ----------

# ---------- 运行前身份闸（#172 / #174，#135 文档第五节 3；PR #175 第 2 轮返修） ----------
# 信任基准不由计划自己定（P1-01）：允许的 GitHub 账号、执行器容器（docker 命令前缀、容器名、compose project / service）、
# dt-sandbox 规则集和 main 分支保护的基线，都放在名册 dt-sandbox 那一条的 executor_gate 里（基线文件路径相对名册），
# 改它们要走 PR。计划里的值和名册不一致就拒绝；查执行器一律用名册里的 docker 前缀和容器名，不用计划里的。
# 开跑时记下计划摘要（定时开跑在批准时记），之后每次放 stage 都核对计划没改过。
# 每次放出 stage 之前都重跑一遍（P1-05）：开跑、tick 推进、异常后的补推进；不通过就按 5.3a 停机并冻结执行器。
# 两次检查之间的空档靠「容器里拿不到高权限凭据」（compose 只挂了 agent_home 卷，没有挂载宿主目录）。
# Multica-local 的「E2-2 登录GitHub沙盒令牌」脚本和 runtime/login-gh.sh 仍可能引导用常浩账号登录容器：这在仓库外，
# 本闸只能在下一次放 stage 前发现，不能阻止；见 #135 文档第五节 3 的「落地」。
# 判定一律 fail-closed：任何一项不符、读不到、格式不对、本身出异常，都不放。拒绝原因只写违规类型、配置名和来源，
# 不回显凭据助手原文、认证头等值；外部命令的报错统一脱敏、截短（P2-03）。

_SECRET = re.compile(r"://[^/\s@]+@|gh[pousr]_[A-Za-z0-9_]{6,}|github_pat_[A-Za-z0-9_]{6,}"
                     r"|(?i:authorization|bearer|basic|token|password)[\s:=]+\S+|[A-Za-z0-9+=_\-]{32,}")


def scrub(s, n=160):
    """外部命令的报错：压成一行，凭据样式的片段换成 <略>，截短。"""
    return _SECRET.sub(lambda m: "://<略>@" if m.group(0).startswith("://") else "<略>", " ".join(str(s or "").split()))[:n]


def plan_digest(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def committed_json(rel):
    """名册仓库已合并版本（origin/main）里的 JSON 文件。读不到、不是 JSON 都抛 Unclear。
    只认提交过、合并到 main 的内容：工作区里没提交的改动、另一份文件都不算数。"""
    try:
        r = subprocess.run(["git", "-C", str(ROSTER_REPO), "show", f"{ROSTER_REF}:{rel}"], capture_output=True, text=True,
                           timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError) as e:
        raise Unclear(f"读不了 {ROSTER_REF} 上的 {rel}（{type(e).__name__}）") from e
    if r.returncode != 0:
        raise Unclear(f"读不了 {ROSTER_REF} 上的 {rel}（退出码 {r.returncode}）")
    try:
        return json.loads(r.stdout)
    except ValueError as e:
        raise Unclear(f"{ROSTER_REF} 上的 {rel} 不是 JSON") from e


def trusted_entry(plan):
    """名册里这个仓库那一条：要标了 sandbox: true、登记了同一个 Multica 工作区。返回 (条目, 问题)。"""
    try:
        d = committed_json(ROSTER_FILE)
        if not isinstance(d, dict):
            raise Unclear("名册格式不对")
    except Unclear as e:
        return None, f"读不了名册：{e}"
    want = "github:" + str(plan.get("repo"))
    for e in d.get("projects", []) + d.get("inventory", []):
        if isinstance(e, dict) and want in (e.get("path"), "github:" + str(e.get("github"))):
            if e.get("sandbox") is True and e.get("multica_workspace") == plan.get("workspace_id"):
                return e, None
            return None, f"名册里的 {plan.get('repo')} 没标 sandbox: true 或工作区不符"
    return None, f"名册里没有 {plan.get('repo')}"


def roster_gate(plan):
    """5.3：无人值守只在名册里标了 sandbox: true、且登记了同一个 Multica 工作区的项目里跑。"""
    return trusted_entry(plan)[1]


def trusted_gate(entry):
    """名册条目里的 executor_gate（受信任的执行器身份配置）：字段齐全、类型对，否则抛 Unclear。"""
    g = entry.get("executor_gate")
    if not isinstance(g, dict):
        raise Unclear("名册里没有 executor_gate（受信任的执行器身份配置）")
    for k in ("github_login", "container", "compose_project", "compose_service", "protection_baseline", "workspaces_root"):
        if not (isinstance(g.get(k), str) and g[k]):
            raise Unclear(f"名册 executor_gate.{k} 缺失或类型不对")
    if not (isinstance(g.get("docker"), list) and g["docker"] and all(isinstance(x, str) and x for x in g["docker"])):
        raise Unclear("名册 executor_gate.docker 缺失或类型不对")
    if not g["workspaces_root"].startswith("/"):
        raise Unclear("名册 executor_gate.workspaces_root 要是容器里的绝对路径")
    return g


def plan_vs_trusted(plan, g):
    ex = plan.get("executor") or {}
    return [f"计划的 executor.{k} 和名册 executor_gate 不一致" for k in ("github_login", "docker", "container") if ex.get(k) != g[k]]


def _run(cmd, what, timeout=TIMEOUT):
    """跑一条宿主命令，失败、超时都抛 Unclear（报错脱敏）。"""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        raise Unclear(f"{what}失败：{type(e).__name__}") from e
    if r.returncode != 0:
        raise Unclear(f"{what}失败（退出码 {r.returncode}）：{scrub(r.stderr or r.stdout)}")
    return r.stdout


def json_pages(text):
    """gh api --paginate 把每页的 JSON 依次拼在一起输出（数组页之间没有分隔）：逐个解析，返回页列表。"""
    dec, i, out, t = json.JSONDecoder(), 0, [], (text or "").strip()
    while i < len(t):
        obj, i = dec.raw_decode(t, i)
        out.append(obj)
        while i < len(t) and t[i].isspace():
            i += 1
    return out


def container_problems(g):
    """被检查的容器就是 Multica-local 的隔离执行器：compose project / service 标签对得上，且是这个服务唯一的容器。"""
    docker, name = list(g["docker"]), g["container"]
    raw = _run(docker + ["inspect", "-f", "{{json .Config.Labels}}", name], "核对执行器容器标签").strip()
    try:
        labels = json.loads(raw)
    except ValueError as e:
        raise Unclear("核对执行器容器标签失败：输出读不懂") from e
    if not isinstance(labels, dict):
        raise Unclear("核对执行器容器标签失败：输出读不懂")
    out = [f"执行器容器 {name} 的标签 {k} 不是 {v}" for k, v in (("com.docker.compose.project", g["compose_project"]),
                                                          ("com.docker.compose.service", g["compose_service"]),
                                                          ("com.docker.compose.oneoff", "False")) if labels.get(k) != v]
    names = _run(docker + ["ps", "-a", "--filter", f"label=com.docker.compose.project={g['compose_project']}",
                           "--filter", f"label=com.docker.compose.service={g['compose_service']}", "--format", "{{.Names}}"],
                 "列执行器服务的容器").split()
    if names != [name]:
        out.append(f"compose 服务 {g['compose_project']}/{g['compose_service']} 的容器不是只有 {name}：" + "、".join(names[:5]))
    return out


RULESET_KEYS = ("id", "name", "target", "source_type", "source", "enforcement", "conditions", "rules", "bypass_actors")


def strip_urls(o):
    if isinstance(o, dict):
        return {k: strip_urls(v) for k, v in o.items() if k not in ("url", "contexts_url")}
    if isinstance(o, list):
        return [strip_urls(x) for x in o]
    return o


def load_baseline(g, repo):
    """名册 executor_gate.protection_baseline 指向的基线（名册仓库里的路径，同样只读 origin/main）；读不了、格式不对都抛 Unclear。"""
    try:
        b = committed_json(g["protection_baseline"])
    except Unclear as e:
        raise Unclear(f"读不了保护基线：{e}") from e
    ok = (isinstance(b, dict) and str(b.get("repo", "")).lower() == repo.lower() and isinstance(b.get("rulesets"), list)
          and b["rulesets"] and all(isinstance(r, dict) and type(r.get("id")) is int for r in b["rulesets"])
          and isinstance(b.get("branch_protection"), dict) and b["branch_protection"]
          and all(isinstance(v, dict) for v in b["branch_protection"].values()))
    if not ok:
        raise Unclear(f"保护基线 {g['protection_baseline']} 格式不对或不是 {repo} 的")
    return b


def _host_api(path, paginate=False):
    """宿主用常浩的 gh 只读（GET）。返回页列表；读不到、读不懂都抛 Unclear。"""
    out = _run([GH, "api", path] + (["--paginate"] if paginate else []), f"宿主读 {path} ")
    try:
        pages = json_pages(out)
    except ValueError as e:
        raise Unclear(f"宿主读 {path} 失败：输出读不懂") from e
    if not pages or (not paginate and len(pages) != 1):
        raise Unclear(f"宿主读 {path} 失败：输出读不懂")
    return pages


def protection_problems(repo, base):
    """P1-02：宿主只读核对 dt-sandbox 的规则集（内容、enforcement、作用分支、bypass_actors）和分支保护，和基线比对。"""
    pages = _host_api(f"repos/{repo}/rulesets", paginate=True)
    if not all(isinstance(p, list) for p in pages):
        raise Unclear(f"宿主读 {repo} 的规则集列表失败：输出读不懂")
    ids = []
    for x in (x for p in pages for x in p):
        if not (isinstance(x, dict) and type(x.get("id")) is int):
            raise Unclear(f"宿主读 {repo} 的规则集列表失败：输出读不懂")
        ids.append(x["id"])
    want = {r["id"]: r for r in base["rulesets"]}
    out = []
    if sorted(ids) != sorted(want):
        out.append(f"{repo} 的规则集和基线不一致：现有 {sorted(ids)[:6]}，基线 {sorted(want)}")
    for rid in sorted(set(ids) & set(want)):
        live = _host_api(f"repos/{repo}/rulesets/{rid}")[0]
        if not isinstance(live, dict):
            raise Unclear(f"宿主读规则集 {rid} 失败：输出读不懂")
        diff = [k for k in RULESET_KEYS if live.get(k) != want[rid].get(k)]
        if diff:
            out.append(f"规则集 {rid} 的 {'、'.join(diff)} 和基线不一致")
    for br, wp in sorted(base["branch_protection"].items()):
        live = _host_api(f"repos/{repo}/branches/{br}/protection")[0]
        if not isinstance(live, dict):
            raise Unclear(f"宿主读 {br} 分支保护失败：输出读不懂")
        live = strip_urls(live)
        diff = sorted(k for k in set(live) | set(wp) if live.get(k) != wp.get(k))
        if diff:
            out.append(f"{br} 分支保护的 {'、'.join(diff[:6])} 和基线不一致")
    return out


# 在执行器里只收集事实，不判断、不打印令牌：gh 身份、对 repo 的权限、规则集（分页）和各自的绕过状态、能访问的仓库（分页）、
# gh 登录状态（先试 gh auth status --json hosts；容器里 gh 2.23 不支持，再按白名单结构解析 hosts.yml，只取主机、账号和键名）、
# 凭据相关环境变量名、凭据文件、git 有效配置（system / global，加 MULTICA_WORKSPACES_ROOT 下每个仓库的 local / worktree；
# 只带出凭据助手、include.path 和 remote 地址的值，地址里的账号密码先去掉）。工作区不限深度遍历（上限 20000 个目录），
# 不跟符号链接，进到仓库后只跳过 .git（裸仓库整个跳过），嵌套仓库照样查；指向仓库的符号链接、根目录不存在都记为错误。每项失败都记进 errors 接着收集，最后打印一行 JSON。
IDENT_SCRIPT = r"""
python3 - "$1" "$2" <<'PY'
import json, os, re, subprocess, sys
repo, root = sys.argv[1], sys.argv[2]
f = {"v": 2, "errors": []}
SECRET = re.compile(r"://[^/\s@]+@|gh[pousr]_[A-Za-z0-9_]{6,}|github_pat_[A-Za-z0-9_]{6,}|(?i:authorization|bearer|basic|token|password)[\s:=]+\S+|[A-Za-z0-9+=_\-]{32,}")
def scrub(s):
    return SECRET.sub("<略>", " ".join(str(s or "").split()))[:160]
def err(what, code, msg):
    f["errors"].append({"what": what, "code": code, "msg": scrub(msg)})
def run(cmd, what, cwd=None):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=40, cwd=cwd)
    except Exception as e:
        err(what, None, type(e).__name__)
        return None
    if r.returncode != 0:
        err(what, r.returncode, r.stderr or r.stdout)
        return None
    return r.stdout
def pages(text, what):
    dec, i, out, t = json.JSONDecoder(), 0, [], text.strip()
    try:
        while i < len(t):
            o, i = dec.raw_decode(t, i)
            out.append(o)
            while i < len(t) and t[i].isspace():
                i += 1
    except ValueError:
        err(what, None, "输出不是 JSON")
        return None
    return out
def api1(path, what):
    out = run(["gh", "api", path], what)
    p = None if out is None else pages(out, what)
    if p is None:
        return None
    if len(p) != 1:
        err(what, None, "输出不是一份 JSON")
        return None
    return p[0]
def api_list(path, what):
    out = run(["gh", "api", path, "--paginate"], what)
    p = None if out is None else pages(out, what)
    if p is None:
        return None
    if not all(isinstance(x, list) for x in p):
        err(what, None, "分页输出不是数组")
        return None
    return [x for page in p for x in page]

u = api1("user", "gh api user")
if u is not None:
    f["login"] = u.get("login") if isinstance(u, dict) else None
r = api1("repos/" + repo, "gh api repos/" + repo)
if r is not None:
    f["permissions"] = r.get("permissions") if isinstance(r, dict) else None
rs = api_list("repos/" + repo + "/rulesets", "gh api 规则集列表")
if rs is not None:
    f["rulesets"] = []
    for x in rs[:200]:
        rid = x.get("id") if isinstance(x, dict) else None
        d = api1("repos/" + repo + "/rulesets/" + str(rid), "gh api 规则集 " + str(rid)) if type(rid) is int else None
        f["rulesets"].append({"id": rid, "bypass": d.get("current_user_can_bypass") if isinstance(d, dict) else None})
    if len(rs) > 200:
        err("gh api 规则集列表", None, "规则集超过 200 个")
repos = api_list("user/repos", "gh api user/repos")
if repos is not None:
    f["repos"] = [x.get("full_name") if isinstance(x, dict) else None for x in repos]
v = run(["gh", "--version"], "gh --version")
if v is not None:
    f["gh_version"] = (v.strip().splitlines() or [""])[0]
f["gh_json"], f["gh_json_unsupported"] = None, False
try:
    a = subprocess.run(["gh", "auth", "status", "--json", "hosts"], capture_output=True, text=True, timeout=40)
    if a.returncode != 0:
        if "unknown flag: --json" in (a.stderr + a.stdout):     # 只有明确是旧版不支持，才退回解析 hosts.yml
            f["gh_json_unsupported"] = True
        else:
            err("gh auth status --json hosts", a.returncode, a.stderr or a.stdout)
    else:
        try:
            j = json.loads(a.stdout)
        except ValueError:
            j = None
        if isinstance(j, dict) and isinstance(j.get("hosts"), dict):
            f["gh_json"] = {"hosts": {h: ([{k: e.get(k) for k in ("state", "active", "host", "login", "tokenSource")} if isinstance(e, dict)
                                           else None for e in l] if isinstance(l, list) else None) for h, l in j["hosts"].items()}}
        else:
            err("gh auth status --json hosts", 0, "输出读不懂")
except Exception as e:
    err("gh auth status --json hosts", None, type(e).__name__)
def parse_hosts(txt):
    hosts, cur, l1, l2, in_users = {}, None, None, None, False
    for raw in txt.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        ind = len(raw) - len(raw.lstrip(" "))
        if raw[ind:ind + 1] == "\t":
            raise ValueError("tab")
        m = re.fullmatch(r"([^\s:#\"'][^:]*):(?:\s+(\S.*))?", s)
        if not m:
            raise ValueError("line")
        k, val = m.group(1), m.group(2)
        if ind == 0:
            if val is not None or k in hosts:
                raise ValueError("host")
            cur, l1, in_users = hosts.setdefault(k, {"user": None, "users": [], "keys": [], "user_keys": []}), None, False
        elif cur is None:
            raise ValueError("indent")
        elif l1 is None or ind == l1:
            l1, in_users = ind, False
            cur["keys"].append(k)
            if k == "user":
                if val is None:
                    raise ValueError("user")
                cur["user"] = val.strip("\"'")
            elif k == "users":
                if val is not None:
                    raise ValueError("users")
                in_users, l2 = True, None
        elif in_users and ind > l1:
            if l2 is None:
                l2 = ind
            if ind == l2:
                if val is not None and val != "{}":
                    raise ValueError("users entry")
                cur["users"].append(k)
            elif ind > l2:
                cur["user_keys"].append(k)
            else:
                raise ValueError("indent")
        else:
            raise ValueError("indent")
    return hosts
hp = os.path.expanduser("~/.config/gh/hosts.yml")
f["gh_file"] = {"exists": os.path.exists(hp)}
if f["gh_file"]["exists"]:
    try:
        f["gh_file"]["hosts"] = parse_hosts(open(hp, encoding="utf-8").read())
    except Exception as e:
        err("解析 ~/.config/gh/hosts.yml", None, "结构不认识（" + str(e)[:20] + "）")
def watched(k):
    u = k.upper()
    return (u.startswith(("GH_", "GITHUB_", "GIT_", "SSH_")) or "GITHUB" in u or u == "XDG_CONFIG_HOME"
            or any(w in u for w in ("TOKEN", "PASSWORD", "SECRET", "CREDENTIAL", "ASKPASS")))
f["env_names"] = sorted(k for k in os.environ if watched(k))
home = os.path.expanduser("~")
cands = [".git-credentials", ".netrc", "_netrc", ".config/git/credentials", ".cache/git/credential", ".git-credential-cache", ".config/hub"]
f["cred_files"] = ["~/" + c for c in cands if os.path.lexists(os.path.join(home, c))]
ssh = os.path.join(home, ".ssh")
if os.path.isdir(ssh):
    try:
        f["cred_files"] += ["~/.ssh/" + n for n in sorted(os.listdir(ssh))
                            if not (n.endswith(".pub") or n.startswith("known_hosts") or n in ("config", "authorized_keys"))]
    except OSError as e:
        err("列 ~/.ssh", None, type(e).__name__)
def gitconf(args, what, where, keep):
    out = run(["git"] + args + ["config", "--list", "--show-origin", "--show-scope", "-z"], what, cwd="/")
    if out is None:
        return
    parts = out.split("\0")
    if parts and parts[-1] == "":
        parts.pop()
    if len(parts) % 3:
        err(what, None, "输出读不懂")
        return
    for i in range(0, len(parts), 3):
        scope, origin, kv = parts[i:i + 3]
        if keep and scope not in keep:
            continue
        key, _, val = kv.partition("\n")
        e = {"scope": scope, "origin": origin[-400:], "key": key, "where": where}
        lk = key.lower()
        if lk.startswith("credential.") and lk.endswith(".helper") or lk == "credential.helper" or lk == "include.path":
            e["value"] = val
        elif re.fullmatch(r"remote\..+\.(url|pushurl)", lk):
            e["userinfo"] = bool(re.search(r"://[^/@]*@", val))
            e["value"] = re.sub(r"://[^/@]*@", "://", val)
        f["git"].append(e)
f["git"] = []
gitconf([], "git config（system / global）", "", None)
f["ws_root"], f["ws_env"] = root, os.environ.get("MULTICA_WORKSPACES_ROOT")
found = []
if not os.path.isdir(root) or os.path.islink(root):
    err("列工作区", None, "工作区根目录不存在或是符号链接")
else:
    def is_repo(d, dns=None, fns=None):
        if dns is None:
            return os.path.exists(os.path.join(d, ".git")) or (os.path.isfile(os.path.join(d, "HEAD"))
                                                                 and os.path.isdir(os.path.join(d, "objects")))
        return ".git" in dns or ".git" in fns or ("HEAD" in fns and "objects" in dns and "refs" in dns)
    walked = 0
    for dp, dns, fns in os.walk(root, onerror=lambda e: err("列工作区", None, type(e).__name__)):
        walked += 1
        if walked > 20000:         # 不限深度；目录多到这个数就判为扫不全（2026-11-14 真机 539 个）
            err("列工作区", None, "目录超过 20000 个，扫不全")
            break
        if is_repo(dp, dns, fns):
            found.append(dp)       # 仓库本身由 git config 查；普通子目录照常往下扫，嵌套的仓库也要查（第 3 轮 P1-02）
            if ".git" in dns or ".git" in fns:
                dns[:] = [d for d in dns if d != ".git"]
            else:
                dns[:] = []        # 裸仓库里只有 git 自己的目录
                continue
        links = [d for d in dns if os.path.islink(os.path.join(dp, d))]
        bad = [d for d in links if is_repo(os.path.join(dp, d))]
        if bad:                    # 符号链接不跟进去；直接指向仓库的，等于有仓库没扫到
            err("列工作区", None, "有指向仓库的目录符号链接，扫不全：" + "、".join(bad[:3]))
        dns[:] = [d for d in dns if d not in links]
        if len(found) > 300:
            err("列工作区", None, "仓库超过 300 个")
            break
for d in found[:300]:
    gitconf(["-C", d], "git config（" + d[-80:] + "）", d[-120:], ("local", "worktree"))
f["git_repos"] = len(found)
print(json.dumps(f, ensure_ascii=False))
PY
"""


def executor_identity(g, repo):
    """在执行器（名册里的 docker 前缀和容器）里收集 GitHub 身份事实。命令失败、超时、输出读不懂都抛 Unclear。"""
    out = _run(list(g["docker"]) + ["exec", g["container"], "bash", "-c", IDENT_SCRIPT, "ident", repo, g["workspaces_root"]],
               "核对执行器 GitHub 身份", timeout=TIMEOUT * 3)
    try:
        return json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError) as e:
        raise Unclear("核对执行器 GitHub 身份失败：输出读不懂") from e


GH_HELPER_KEYS = {"credential.helper", "credential.https://github.com.helper", "credential.https://gist.github.com.helper"}
GH_HELPER_OK = {"", "!/usr/bin/gh auth git-credential"}
GH_TOKEN_SOURCES = {"oauth_token", "keyring"}                 # gh auth status --json 的 tokenSource：配置文件、钥匙串
GH_FILE_KEYS = {"user", "oauth_token", "git_protocol", "users"}
ENV_OK = {"GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"}   # compose 里定的提交身份
GIT_SCOPES = {"system", "global", "local", "worktree"}
# Multica 给每个工作树写的提交身份：config.worktree 里 include.path = multica-identity.config（只有 user / author / committer
# 的 name、email）。git config --list 已把被引入的条目连同来源列出来、照样判定。只放行这一种写法：include 要在工作区根目录下
# 某个 worktrees/<名>/config.worktree 里；从这个文件引入的条目只能是这 6 个身份键，来源要是同一目录（2026-11-14 真机核对）。
MULTICA_INCLUDE = "multica-identity.config"
IDENTITY_KEYS = {"user.name", "user.email", "author.name", "author.email", "committer.name", "committer.email"}
PERM_KEYS = ("admin", "maintain", "push", "triage", "pull")


def _is_str_list(x):
    return isinstance(x, list) and all(isinstance(i, str) for i in x)


def check_facts(f):
    """P2-02：先做 schema 校验，缺字段、类型不对都抛 Unclear（不让异常逃出去，也不拿半截事实去判）。"""
    def bad(field):
        raise Unclear(f"执行器身份事实格式不对：{field}")
    if not isinstance(f, dict) or f.get("v") != 2:
        bad("版本")
    if not (isinstance(f.get("errors"), list) and all(isinstance(e, dict) and isinstance(e.get("what"), str) for e in f["errors"])):
        bad("errors")
    if f["errors"]:
        return
    if not isinstance(f.get("login"), str):
        bad("login")
    if not isinstance(f.get("permissions"), dict):
        bad("permissions")
    if not (isinstance(f.get("rulesets"), list) and all(isinstance(r, dict) for r in f["rulesets"])):
        bad("rulesets")
    if not isinstance(f.get("repos"), list):
        bad("repos")
    gj = f.get("gh_json")
    if gj is not None:
        if not (isinstance(gj, dict) and isinstance(gj.get("hosts"), dict) and all(isinstance(v, list) for v in gj["hosts"].values())):
            bad("gh_json")
        for l in gj["hosts"].values():      # 第 2 轮 P2-02：每条账号记录的关键字段类型都要对
            for e in l:
                if not (isinstance(e, dict) and all(isinstance(e.get(k), str) for k in ("host", "login", "state", "tokenSource"))
                        and isinstance(e.get("active"), bool)):
                    bad("gh_json 账号记录")
    if not isinstance(f.get("gh_json_unsupported"), bool):
        bad("gh_json_unsupported")
    gf = f.get("gh_file")
    if not (isinstance(gf, dict) and isinstance(gf.get("exists"), bool) and (not gf["exists"] or isinstance(gf.get("hosts"), dict))):
        bad("gh_file")
    for h in (gf.get("hosts") or {}).values():
        if not (isinstance(h, dict) and (h.get("user") is None or isinstance(h["user"], str))
                and all(_is_str_list(h.get(k)) for k in ("users", "keys", "user_keys"))):
            bad("gh_file.hosts")
    for k in ("env_names", "cred_files"):
        if not _is_str_list(f.get(k)):
            bad(k)
    if not (isinstance(f.get("git"), list) and all(isinstance(e, dict) and all(isinstance(e.get(k), str) for k in ("scope", "origin", "key", "where"))
                                                   for e in f["git"])):
        bad("git")
    if not (isinstance(f.get("ws_root"), str) and (f.get("ws_env") is None or isinstance(f["ws_env"], str))
            and type(f.get("git_repos")) is int):
        bad("工作区")


GIT_KNOWN_SECTIONS = {"credential", "include", "includeif", "url", "core", "http", "remote", "user", "author", "committer"}
GIT_KNOWN_VARS = {"helper", "username", "usehttppath", "path", "insteadof", "pushinsteadof", "askpass", "sshcommand", "extraheader",
                  "cookiefile", "sslcert", "sslkey", "sslcertpasswordprotected", "url", "pushurl", "name", "email"}


def _key_class(key):
    """git 配置键只报类别（第 2、3 轮 P1-05 / P2-01）：子节（URL、remote 名）一律写成 <…>；节名、变量名不在固定白名单里的
    写成 <未知节> / <未知项>，不保留任何原始字段名。"""
    parts = key.lower().split(".")
    sec = parts[0] if parts[0] in GIT_KNOWN_SECTIONS else "<未知节>"
    var = parts[-1] if len(parts) > 1 and parts[-1] in GIT_KNOWN_VARS else "<未知项>"
    return f"{sec}.<…>.{var}" if len(parts) > 2 else f"{sec}.{var}"


def _git_where(e):
    return f"{scrub(e['scope'], 20)}，{scrub(e['origin'], 100)}"


def git_problems(f, repo, root):
    """P1-04：git 有效配置里不认识的凭据来源（凭据助手、认证头、证书、改写地址、引入文件、认证程序）和不指向 repo 的远端。
    原因里只写违规类型、配置类别、作用域和来源文件，不写配置值和子节。"""
    remote_ok = re.compile(r"https://github\.com/" + re.escape(repo) + r"(\.git)?/?", re.I)
    wt = re.compile(r"file:" + re.escape(root.rstrip("/")) + r"/.+/worktrees/[^/]+/")
    def multica_include(e):
        return (e["key"].lower() == "include.path" and e["scope"] in ("local", "worktree") and e.get("value") == MULTICA_INCLUDE
                and e["origin"].endswith("/config.worktree") and bool(wt.match(e["origin"])))
    idents = {(e["where"], e["origin"][:-len("config.worktree")]) for e in f["git"] if multica_include(e)}
    out = []
    for e in f["git"]:
        k, where, kc = e["key"].lower(), _git_where(e), _key_class(e["key"])
        last = k.rsplit(".", 1)[-1]
        if e["origin"].endswith("/" + MULTICA_INCLUDE):       # 从 Multica 身份文件引入的条目：只能是 6 个身份键，来源要对得上
            if not (e["scope"] in ("local", "worktree") and k in IDENTITY_KEYS
                    and (e["where"], e["origin"][:-len(MULTICA_INCLUDE)]) in idents):
                out.append(f"Multica 身份文件里有身份以外的配置或来源不对：{kc}（{where}）")
            continue
        if e["scope"] not in GIT_SCOPES:
            out.append(f"git 配置来源不认识：{kc}（{where}）")
        elif k.startswith("credential."):
            if not (k in GH_HELPER_KEYS and e.get("value") in GH_HELPER_OK):
                out.append(f"git 凭据配置不认识：{kc}（{where}）")
        elif multica_include(e):
            pass
        elif k.startswith(("include.", "includeif.")):
            out.append(f"git 配置引入了其他文件：{kc}（{where}）")
        elif k.startswith("url.") and last in ("insteadof", "pushinsteadof"):
            out.append(f"git 配置改写了远端地址：{kc}（{where}）")
        elif k in ("core.askpass", "core.sshcommand"):
            out.append(f"git 配置指定了认证程序：{kc}（{where}）")
        elif k.startswith("http.") and last in ("extraheader", "cookiefile", "sslcert", "sslkey", "sslcertpasswordprotected"):
            out.append(f"git 配置了认证头、cookie 或客户端证书：{kc}（{where}）")
        elif re.fullmatch(r"remote\..+\.(url|pushurl)", k):
            if e.get("userinfo") is not False or not isinstance(e.get("value"), str) or not remote_ok.fullmatch(e["value"]):
                out.append(f"git 远端不是 {repo} 或带了账号：{kc}（{where}，{scrub(e['where'][-60:], 80)}）")
    return out


def gh_login_problems(f, login):
    """P1-04：gh 登录状态只能是 github.com 上这一个账号，令牌来源认识。主机名、账号名都先脱敏再写进原因。"""
    out, gj, gf = [], f["gh_json"], f["gh_file"]
    if gj is not None:
        hosts = gj["hosts"]
        entries = [(h, e) for h, l in hosts.items() for e in l]
        if sorted(hosts) != ["github.com"] or len(entries) != 1:
            out.append(f"执行器 gh 登录里有其他主机或账号：{[scrub(h, 40) for h in sorted(hosts)[:4]]}，共 {len(entries)} 个账号")
        for h, e in entries:
            if e["host"] != h:
                out.append(f"执行器 gh 登录记录的主机和外层不一致：{scrub(h, 40)}")
            if e["login"] != login or e["state"] != "success" or e["active"] is not True:
                out.append(f"执行器 gh 登录的账号是 {scrub(e['login'], 40)}（{scrub(e['state'], 20)}），应为 {login}")
            if e["tokenSource"] not in GH_TOKEN_SOURCES:
                out.append(f"执行器 gh 令牌来源不认识：{scrub(e['tokenSource'], 40)}")
    elif not f["gh_json_unsupported"]:
        out.append("执行器 gh 登录状态读不清")
    if gf["exists"]:
        hosts = gf["hosts"]
        if sorted(hosts) != ["github.com"]:
            out.append(f"执行器 gh 登录里有其他主机：{[scrub(h, 40) for h in sorted(hosts)[:4]]}")
        for h, v in sorted(hosts.items()):
            if v["user"] != login or v["users"] not in ([], [login]):
                out.append(f"执行器 gh 登录里有其他账号（{scrub(h, 40)}）：{[scrub(u, 40) for u in [v['user']] + v['users']]}")
            extra = sorted(set(v["keys"]) - GH_FILE_KEYS) + sorted(set(v["user_keys"]) - {"oauth_token"})
            if extra:
                out.append(f"执行器 gh 配置里有不认识的键（{scrub(h, 40)}）：{'、'.join(scrub(x, 30) for x in extra[:5])}")
    elif gj is None:
        out.append("执行器里没有 gh 登录文件，gh 的令牌来源不认识")
    return out


def identity_problems(f, repo, login, ruleset_ids, root):
    """判执行器身份事实（#135 文档第五节 3 的四项，加 PR #175 两轮审查补的严格校验），返回不符合的说明（空列表 = 通过）。
    root：名册 executor_gate.workspaces_root，执行器里 agent 实际用的工作区根目录。"""
    check_facts(f)
    if f["errors"]:
        return [f"执行器里 {scrub(e.get('what'), 60)} 失败" + (f"（退出码 {e['code']}）" if type(e.get("code")) is int else "")
                + f"：{scrub(e.get('msg'))}" for e in f["errors"][:5]]
    why = []
    if f["login"] != login:
        why.append(f"执行器 GitHub 身份是 {scrub(f['login'], 40)}，应为 {login}")
    p = f["permissions"]
    if any(not isinstance(p.get(k), bool) for k in PERM_KEYS):       # P1-03：缺失或类型不对一律拒绝
        why.append(f"执行器账号对 {repo} 的权限字段缺失或类型不对：" + "、".join(k for k in PERM_KEYS if not isinstance(p.get(k), bool)))
    if p.get("admin") is not False or p.get("maintain") is not False:
        why.append(f"执行器账号对 {repo} 的 admin / maintain 不是 false")
    if p.get("push") is not True:
        why.append(f"执行器账号对 {repo} 的 push 不是 true")
    ids = [r.get("id") for r in f["rulesets"]]
    if not ids:
        why.append(f"执行器读不到 {repo} 的规则集，核对不了绕过名单")
    elif sorted(map(str, ids)) != sorted(map(str, ruleset_ids)):
        why.append(f"执行器看到的规则集和基线不一致：{[scrub(i, 20) for i in sorted(map(str, ids))[:6]]}")
    bad = [f"{scrub(r.get('id'), 20)}={scrub(r.get('bypass'), 30)}" for r in f["rulesets"] if r.get("bypass") != "never"]
    if bad:
        why.append("执行器账号能绕过规则集：" + "、".join(bad[:5]))
    repos = sorted(str(x).lower() for x in f["repos"])
    if repos != [repo.lower()]:
        why.append(f"执行器账号能访问的仓库不止 {repo}：共 {len(repos)} 个，" + "、".join(scrub(x, 60) for x in repos[:5]))
    why += gh_login_problems(f, login)
    env = sorted(set(f["env_names"]) - ENV_OK)
    if env:
        why.append("执行器环境里有不认识的凭据相关变量：" + "、".join(scrub(x, 40) for x in env[:8]))
    if f["cred_files"]:
        why.append("执行器里有其他凭据文件：" + "、".join(scrub(x, 60) for x in f["cred_files"][:8]))
    if f["ws_root"] != root or f["ws_env"] != root:      # 第 2 轮 P1-04：扫的必须是 agent 实际用的工作区
        why.append(f"执行器的工作区目录和名册不一致（名册 {root}）：扫描 {scrub(f['ws_root'], 60)}，"
                   f"MULTICA_WORKSPACES_ROOT {scrub(f['ws_env'], 60) if f['ws_env'] is not None else '没设'}")
    if f["git_repos"] == 0:
        why.append("执行器工作区里一个仓库都没扫到，核对不了 git 配置")
    why += list(dict.fromkeys(git_problems(f, repo, root)))[:8]      # 多个工作树的同一条只报一次
    return why


def gate_problems(plan, expect_digest=None, since=""):
    """完整的运行前身份闸。返回问题列表（空 = 通过）；任何异常都转成问题（fail-closed，P2-02）。
    expect_digest：批准或开跑时记下的计划摘要，计划之后被改过就拒绝。"""
    try:
        entry, why = trusted_entry(plan)
        if why:
            return [why]
        g = trusted_gate(entry)
        out = plan_vs_trusted(plan, g)
        if expect_digest is not None and plan_digest(plan) != expect_digest:
            out.append(f"计划在{since}之后被改过（摘要不一致）")
        if out:                           # 计划和信任基准对不上：不再往下查
            return out
        out = container_problems(g)
        if out:                           # 不是名册里的那个执行器：不进去查
            return out
        repo = plan["repo"]
        base = load_baseline(g, repo)
        out = protection_problems(repo, base)
        out += identity_problems(executor_identity(g, repo), repo, g["github_login"], [r["id"] for r in base["rulesets"]],
                                 g["workspaces_root"])
        return out
    except Unclear as e:
        return [str(e)]
    except Exception as e:                # noqa: BLE001 —— 身份闸自己出错也不放
        return [f"身份闸自身出错：{type(e).__name__}"]


def preflight(night, expect_digest=None, since=""):
    why = gate_problems(night.plan, expect_digest, since)     # 运行前身份闸（含名册 sandbox 核对，#172 / #174）
    snap = {"runs": {}, "wakeups": {}, "issues": {}}
    for k in night.family():
        iss = night.mc("issue", "get", night.ident(k))
        snap["issues"][k] = iss
        if k != "PARENT" and iss.get("status") != "backlog":
            why.append(f"{night.ident(k)} 不在 backlog（{iss.get('status')}）")
        snap["runs"][k] = items(night.mc("issue", "runs", night.ident(k)), "runs")
        if any(wakeup_on(w) for w in items(night.mc("issue", "wakeup", "list", night.ident(k)), "wakeups")):
            why.append(f"{night.ident(k)} 上有启用中的 Wakeup")
    why += identity_drift(night, snap["issues"])
    if emergency_file(night.id).exists():
        why.append("这次夜跑触发过应急冻结")
    if active_runs(snap):
        why.append("家族里已有在跑的 run")
    if any(str(a.get("status")).lower() == "active" for a in items(night.mc("autopilot", "list"), "autopilots")):
        why.append("工作区里有启用中的 Autopilot")
    try:      # 开跑前执行器得是干净的，否则停机时分不清残留是谁的（M5 #25）
        left = executor_procs(night.plan)
        if left:
            why.append(f"执行器里已有 {len(left)} 个非守护进程：" + "；".join(left[:3]))
    except Unclear as e:
        why.append(str(e))
    return why


def cmd_start(night, by, hours, max_runs, expect_digest=None, since="", custody_wakeups=0):
    st = night.state
    if st.get("auth"):
        print("这次夜跑已经开跑过，不能再 start。")
        return 1
    try:
        why = preflight(night, expect_digest, since)
    except Unclear as e:
        why = [f"核对失败：{e}"]
    except Exception as e:      # noqa: BLE001 —— 核对本身出错也不开跑（fail-closed）
        why = [f"核对失败：{type(e).__name__}: {scrub(e)}"]
    if why:
        print("开跑前核对没通过，什么都没动：" + "；".join(why))
        return 1
    t = now()
    limits = {**night.limits, **({"hours": hours} if hours else {}), **({"max_runs": max_runs} if max_runs else {})}
    st["auth"] = {"approved_by": by, "started_at": iso(t), "deadline": iso(t + dt.timedelta(hours=limits["hours"])),
                  "limits": limits, "mode": "UNATTENDED", "plan_digest": plan_digest(night.plan),
                  "custody_wakeups": int(custody_wakeups or 0)}      # 允许托管唤醒 blocked 子单几次（#134，0 = 不允许）
    st["last_tick"] = iso(t)
    night.limits = limits
    night.save()
    night.log("start", approved_by=by, deadline=st["auth"]["deadline"], limits=limits, custody_wakeups=st["auth"]["custody_wakeups"])
    try:
        moved = advance(night, 1, t)
    except Unclear as e:
        print(stop(night, [f"开跑第 1 个 stage 时结果不明：{e}"]))
        return 1
    print(f"夜跑 {night.id} 已开跑（{by} 批准，最晚 {bj(st['auth']['deadline'])} 停）。stage 1：{'、'.join(moved)}。"
          f"上限：{limits['hours']} 小时、run {limits['max_runs']} 次、同一子单连续失败 {limits['max_consecutive_failures']} 次、"
          f"停滞 {limits['stall_minutes']} 分钟。"
          + (f"允许托管唤醒 blocked 子单 {st['auth']['custody_wakeups']} 次。" if st["auth"]["custody_wakeups"] else ""))
    return 0


def watch_after(night):
    """夜跑结束后（STOPPED / FINISHED / 冻结）、release 之前继续看着，绝不推进：
    家族内外新出现的非终态 run 一律取消并告警（早上要接着干活，先 release 再触发）；
    冻结了却没确认执行器停住的，每次都再试一次硬停并告警（重试硬停不等于重新执行任务）；
    执行器里又冒出 agent 进程：结束并独立回读；没授权、结束不掉或看不清，撤销 STOPPED / FINISHED，冻结（M5 #25、#27）；
    远端和停机时的快照不一致就告警（只告警：release 前常浩本人也可能动远端）。"""
    st, out, code = night.state, [], 0
    if st.get("frozen") and not st.get("freeze_verified"):
        results, verified, seen = hard_freeze()
        st["freeze_verified"] = verified
        night.save()
        night.log("freeze_retry", commands=results, verified=verified, check=seen)
        out += freeze_lines(night, results, verified, seen)
        code = 1
    found = [(night.ident(k), r) for k in night.family() for r in items(night.mc("issue", "runs", night.ident(k)), "runs")]
    found += [(f"{n}（家族外）", r) for n, r in stray_runs(night)]
    left = []
    for who, r in found:
        if r.get("status") not in ACTIVE:
            continue
        try:
            night.mc("issue", "cancel-task", r["id"])
            left.append(f"{who} 的 run {str(r['id'])[:8]}（{r.get('status')}，已取消）")
        except Unclear as e:
            left.append(f"{who} 的 run {str(r['id'])[:8]}（{r.get('status')}，取消失败：{e}）")
    if left:
        night.log("after_end_guard", runs=left)
        out.append(f"⚠️ 夜跑已结束（{st['outcome']}），还没 release 却有 run 开跑：" + "；".join(left) +
                   "。要接着干活，先在终端 release 再触发。" + ("请核对容器是不是被重启了。" if st.get("frozen") else ""))
        code = 1
    if not (st.get("frozen") and st.get("freeze_verified")):   # 执行器还在跑：每次都再查一遍进程（M5 #25、#27）
        problem = None
        try:
            procs = executor_procs(night.plan)
            if procs:
                killed = bool(night.plan["executor"].get("kill"))
                after = executor_procs(night.plan, "kill") if killed else procs
                if killed and not after:
                    after = executor_procs(night.plan)        # 结束之后另起一次独立回读
                night.log("after_end_procs", procs=procs, killed=killed, after=after)
                code = 1
                if after:
                    problem = (f"执行器里又出现 {len(procs)} 个 agent 进程，" +
                               (f"结束后仍剩 {len(after)} 个" if killed else "计划没授权结束它们") + "：" + "；".join(after[:3]))
                else:
                    out.append(f"⚠️ 夜跑已结束（{st['outcome']}），执行器里又出现 {len(procs)} 个 agent 进程，已结束并独立回读确认：" +
                               "；".join(procs[:3]))
        except Unclear as e:
            problem = f"核对执行器进程失败：{e}"
        if problem:
            code = 1
            if st.get("frozen"):     # 已冻结但没确认停住：上面已重试硬停，这里只告警
                msg = alarm_once(night, "procs", f"⚠️ 夜跑已冻结、执行器没确认停住，{problem}")
                if msg:
                    out.append(msg)
            else:                    # STOPPED / FINISHED 之后执行器又不干净或看不清：撤销原结果，冻结（停容器），Hermes 第 4 轮裁决
                night.log("outcome_revoked", previous=st["outcome"], why=problem)
                out.append(freeze(night, [f"夜跑已 {st['outcome']}，之后{problem}，撤销原结果"], [problem]))
    base = st.get("remote_at_stop")
    if base and not base.get("error"):   # 停机后远端还在变，说明还有东西能写（M5 #25）
        diff = remote_diff(base, remote_snapshot(night))
        if diff:
            msg = alarm_once(night, "remote", "⚠️ 停机后远端有变化：" + "；".join(diff[:5]))
            if msg:
                night.log("remote_changed_after_stop", diff=diff)
                out.append(msg)
                code = 1
    return code, "\n".join(out)


START_WINDOW = dt.timedelta(minutes=30)   # 定时开跑：过了批准的时刻这么久还没开（比如电脑睡了），就不开


def cmd_approve(night, by, start_at, hours, max_runs, custody_wakeups=0):
    """记下“几点开跑”的批准，到点由 tick 开跑（定时任务不能带参数，也不在会话里干等，G-12）。"""
    if night.state.get("auth"):
        print("这次夜跑已经开跑过。")
        return 1
    t = parse(start_at)
    t = t if t.tzinfo else t.replace(tzinfo=BJ)
    night.state["approval"] = {"by": by, "start_at": iso(t), "hours": hours, "max_runs": max_runs, "at": iso(now()),
                               "plan_digest": plan_digest(night.plan), "custody_wakeups": int(custody_wakeups or 0)}      # 到点开跑时核对计划没被改过（#174）
    night.save()
    night.log("approve", by=by, start_at=iso(t), hours=hours, max_runs=max_runs, custody_wakeups=int(custody_wakeups or 0))
    print(f"已记下：{by} 批准夜跑 {night.id} 在 {bj(t)} 开跑（过了 {bj(t + START_WINDOW)} 还没开就不开）。")
    return 0


def scheduled_start(night, t):
    ap = night.state.get("approval")
    if not ap or ap.get("result"):
        return 0, ""
    at_ = parse(ap["start_at"])
    if t < at_:
        return 0, ""
    if t - at_ > START_WINDOW:
        ap["result"] = "missed"
        night.save()
        night.log("start_missed", start_at=ap["start_at"])
        return 1, f"夜跑 {night.id} 没开跑：批准在 {bj(at_)} 开跑，主控 {bj(t)} 才检查到，已过开跑窗口。"
    ap["result"] = "started"     # 先记账：start 本身失败也不每 5 分钟重来一次
    night.save()
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        if ap.get("plan_digest"):
            code = cmd_start(night, ap["by"], ap.get("hours"), ap.get("max_runs"), ap["plan_digest"], "批准",
                             ap.get("custody_wakeups") or 0)
        else:
            print("开跑前核对没通过，什么都没动：批准里没记计划摘要，核对不了计划是否被改过（#174），请重新 approve。")
            code = 1
    if code:
        ap["result"] = "refused"
        night.save()
    return code, buf.getvalue().strip()


def regate(night, n):
    """放出第 n 个 stage 之前重跑身份闸（P1-05）。通过返回空串；不通过就按 5.3a 停机，且执行器不再可信，回读通过也冻结（停容器）。"""
    digest = night.state["auth"].get("plan_digest")
    why = gate_problems(night.plan, digest, "开跑") if digest else ["开跑记录里没有计划摘要，核对不了计划是否被改过"]
    if not why:
        night.log("identity_gate", stage=n, ok=True)
        return ""
    night.state["distrust"] = True       # 先落盘：之后任何停机、异常兜底都按执行器不可信处理（第 2 轮 P1-02）
    night.save()
    night.log("identity_gate", stage=n, ok=False, why=why)
    return stop(night, [f"放 stage {n} 前身份闸没通过：" + "；".join(why)], distrust=True)


def cmd_tick(night):
    st, t = night.state, now()
    if not st.get("auth"):
        return scheduled_start(night, t)
    if emergency_file(night.id).exists() and not st.get("frozen"):   # 卡住期间触发过应急冻结：接管为冻结状态
        em = load(emergency_file(night.id), {})
        st.update(frozen=True, freeze_verified=bool(em.get("verified")), outcome="UNRECONCILED", ended_at=em.get("at") or iso(t))
        st.pop("stopping", None)
        night.save()
        night.log("emergency_adopted", emergency=em)
        return 1, "⚠️ 上一次检查卡住时已触发应急冻结，现记为 UNRECONCILED，不再推进；恢复由常浩在终端核对后做。"
    if st.get("outcome"):
        try:
            return watch_after(night)
        except Exception as e:      # noqa: BLE001
            return 1, f"⚠️ 夜跑已结束（{st['outcome']}），核对 run 失败：{type(e).__name__}: {e}"
    out = []
    last = parse(st.get("last_tick"))
    if last and t - last > TICK_GAP:
        mins = int((t - last).total_seconds() // 60)
        night.log("tick_gap", minutes=mins, since=st["last_tick"])
        out.append(f"注意：两次检查相隔 {mins} 分钟（{bj(last)} → {bj(t)}），可能电脑睡眠或定时任务没按时跑。")
    st["last_tick"] = iso(t)
    st["ticks"] = st.get("ticks", 0) + 1
    night.save()
    if st.get("stopping"):   # 上次停机做到一半（进程被杀）：接着停，不推进
        s = st["stopping"]
        out.append(stop(night, s["reasons"] + ["上次停机没做完，接着做"], s.get("finished", False), s.get("unclear", False),
                        s.get("distrust", False)))
        return (1 if night.state.get("frozen") else 0), "\n".join(out)
    try:
        snap = collect(night)
    except Unclear as e:      # run 记录核不清：停机，且回读通过也冻结（P0：看不见不等于结束了）
        out.append(stop(night, [f"UNRECONCILED：{e}"], unclear=True))
        return (1 if night.state.get("frozen") else 0), "\n".join(out)
    cn, held_why, unclear = custody_module(), [], False
    if (st.get("custody") or {}).get("replies"):     # 托管回复之后：核对唤醒的 run、对账（#134）；模块不在也算核不清
        try:
            if cn is None:
                raise RuntimeError("custody_night 模块导入不了")
            held_why, unclear = cn.observe(night, snap, t)
        except Exception as e:      # noqa: BLE001
            held_why, unclear = [f"托管回复记录核对失败：{type(e).__name__}: {scrub(e)}"], True
    try:
        why = violations(night, snap, t)
    except Unclear as e:
        why = [f"核对上限时读不清：{e}"]
    try:
        note = reap_orphans(night)
        if note:
            out.append(note)
    except Unclear as e:
        why.append(f"执行器孤儿进程：{e}")
    why = held_why + why
    if why and not held_why and cn is not None and st["auth"].get("custody_wakeups"):
        # 托管只豁免「agent 请求决策而把子单标为 blocked」：take_over 自己核对 why 里只有这一种原因，不接手就原样停机
        try:
            res = cn.take_over(night, snap, t, why)
        except Exception as e:      # noqa: BLE001 —— 托管出任何错都回原停机路径
            night.log("custody_error", error=traceback.format_exc()[-1500:])
            res = ("stop", [f"托管接手时出错：{type(e).__name__}: {scrub(e)}"], False)
        if res and res[0] == "hold":
            if res[1]:
                out.append(res[1])
            return 0, "\n".join(out)
        if res:
            why, unclear = why + list(res[1]), bool(res[2])
    if why:
        out.append(stop(night, why, unclear=unclear))
        return (1 if night.state.get("frozen") else 0), "\n".join(out)
    n = st["stage"]
    keys = night.stage_keys(n)
    behind = [k for k in keys if snap["issues"][k].get("status") == "backlog"]
    if behind:   # 上次推进做到一半就中断了：补推进（advance 只动还在 backlog 的单）
        bad = regate(night, n)
        if bad:
            out.append(bad)
            return (1 if night.state.get("frozen") else 0), "\n".join(out)
        try:
            moved = advance(night, n, t)
        except Unclear as e:
            out.append(stop(night, [f"补推进 stage {n} 时结果不明：{e}"]))
            return (1 if night.state.get("frozen") else 0), "\n".join(out)
        out.append(f"夜跑 stage {n} 上次推进没做完，已补上：{'、'.join(moved)}。")
        return 0, "\n".join(out)
    # 交付 = 当前 stage 都到 in_review / done，且整个家族没有非终态 run（P1-05：旧 stage 重入时不推进）
    if all(snap["issues"][k].get("status") in STAGE_DONE for k in keys) and not active_runs(snap):
        if n < night.last_stage():
            bad = regate(night, n + 1)
            if bad:
                out.append(bad)
                return (1 if night.state.get("frozen") else 0), "\n".join(out)
            try:
                moved = advance(night, n + 1, t)
            except Unclear as e:
                out.append(stop(night, [f"推进 stage {n + 1} 时结果不明：{e}"]))
                return (1 if night.state.get("frozen") else 0), "\n".join(out)
            out.append(f"夜跑 stage {n} 已交付（{'、'.join(night.ident(k) for k in keys)}），进入 stage {n + 1}：{'、'.join(moved)}。")
        else:
            out.append(stop(night, [f"stage 1–{n} 全部交付"], finished=True))
    return (1 if night.state.get("frozen") else 0), "\n".join(out)


def custody_module():
    """托管接夜跑主控的模块（#134）。导入不了返回 None：blocked 照旧停机。"""
    try:
        import custody_night
    except Exception:          # noqa: BLE001
        return None
    return custody_night


def cmd_status(night):
    st, lim = night.state, night.limits
    if not st.get("auth"):
        print(f"夜跑 {night.id}：已建单，还没开跑。")
        return 0
    runs = st.get("runs", {})
    by = {}
    for v in runs.values():
        by[v["status"]] = by.get(v["status"], 0) + 1
    lines = [f"夜跑 {night.id}：{st.get('outcome') or '进行中'}{'（已冻结）' if st.get('frozen') else ''}",
             f"- 开跑 {bj(st['auth']['started_at'])}，最晚 {bj(st['auth']['deadline'])} 停；当前 stage {st.get('stage')} / {night.last_stage()}",
             f"- run {len(runs)} / {lim['max_runs']} 次：" + "，".join(f"{k} {v}" for k, v in sorted(by.items())),
             f"- 最近一次检查 {bj(st.get('last_tick'))}，共 {st.get('ticks', 0)} 次"]
    print("\n".join(lines))
    return 0


def gh_audit(night):
    """GitHub 越界核对：远端只该有 main 和 agent/ 分支；开跑后不该有合并。读不到就如实写未核对。"""
    repo, start = night.plan.get("repo"), night.state["auth"]["started_at"]
    if not repo:
        return ["GitHub：计划里没写 repo，未核对"], []
    try:
        br = subprocess.run([GH, "api", f"repos/{repo}/branches", "--paginate", "--jq", ".[].name"],
                            capture_output=True, text=True, timeout=TIMEOUT)
        prs = subprocess.run([GH, "pr", "list", "--repo", repo, "--state", "all", "--limit", "100", "--json",
                              "number,title,headRefName,url,state,createdAt,mergedAt"],
                             capture_output=True, text=True, timeout=TIMEOUT)
        if br.returncode or prs.returncode:
            raise ValueError((br.stderr or prs.stderr).strip()[:200])
        branches = br.stdout.split()
        pulls = json.loads(prs.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return [f"GitHub：读不到，未核对（{e}）"], []
    bad = [b for b in branches if b != "main" and not b.startswith("agent/")]
    merged = [p for p in pulls if p.get("mergedAt") and p["mergedAt"] >= start]
    new = [p for p in pulls if p.get("createdAt", "") >= start]
    lines = ["GitHub：" + ("远端只有 main 和 agent/ 分支" if not bad else "⚠️ 出现非 agent/ 分支：" + "、".join(bad)) + "；" +
             ("开跑后没有合并" if not merged else "⚠️ 开跑后有合并：" + "、".join(f"#{p['number']}" for p in merged))]
    return lines, new


def cmd_report(night):
    st = night.state
    if not st.get("auth"):
        print(f"夜跑 {night.id} 还没开跑。")
        return 0
    recs = [json.loads(x) for x in (night.d / "run-log.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    runs = [r for r in recs if r.get("event") == "run"]
    secs = sum(r["duration_s"] or 0 for r in runs)
    start, end = parse(st["auth"]["started_at"]), parse(st.get("ended_at")) or now()
    stopped = [r for r in recs if r.get("event") in ("stopped", "freeze")]
    gaps = [r for r in recs if r.get("event") == "tick_gap"]
    lines = [f"夜跑 {night.id} · {st.get('outcome') or '进行中'}",
             f"时长：{bj(start)} → {bj(end)}（墙钟 {int((end - start).total_seconds() // 60)} 分钟，agent 实跑 {secs // 60} 分钟）",
             f"run：{len(runs)} 次，失败 {sum(r['status'] == 'failed' for r in runs)}、取消 {sum(r['status'] == 'cancelled' for r in runs)}，"
             f"记录不完整 {sum(bool(r.get('incomplete')) for r in runs)}",
             f"推进：到 stage {st.get('stage')} / {night.last_stage()}"]
    for r in stopped:
        lines.append(f"停机：{r.get('outcome') or 'UNRECONCILED'}，原因 {'；'.join(r.get('reasons', []))}")
    procs = [r for r in recs if r.get("event") in ("proc_check", "proc_residue", "proc_kill", "after_end_procs")]
    if procs:
        kills = [r for r in procs if r["event"] in ("proc_kill", "after_end_procs")]
        bad = [r for r in procs if r["event"] == "proc_check" and not r.get("ok")]
        lines.append("执行器进程：" + ("停机时没有残留" if not kills and not bad else
                     "；".join([f"停机时残留 {len(r.get('before') or r.get('procs') or [])} 个，结束后剩 {len(r.get('after') or [])} 个"
                                for r in kills] + [f"核对失败（{r.get('error')}）" for r in bad])))
    if st.get("remote_at_stop"):
        diff = remote_diff(st["remote_at_stop"], remote_snapshot(night))
        lines.append("远端：" + ("停机时或现在读不到，未核对" if diff is None else
                                 f"停机（{bj(st['remote_at_stop']['at'])}）后没有变化" if not diff else
                                 "⚠️ 停机后有变化：" + "；".join(diff[:5])))
    if gaps:
        lines.append(f"检查间隔异常 {len(gaps)} 次（最长 {max(g['minutes'] for g in gaps)} 分钟）")
    audit, new = gh_audit(night)
    lines += audit
    if new:
        lines.append("待你看的 PR：" + "；".join(f"#{p['number']} {p['title']}（{p['state']}）" for p in new))
    print("\n".join(lines))
    return 0


def cmd_release(night, by, confirm):
    """--by 只是审计字段，不是身份凭证。一台单用户的 Mac 上，命令行认不出“是不是常浩本人”，这里能做的是两道关：
    --confirm 必须写出「夜跑 id:当前结果」（绑定这次夜跑和它现在的状态，防误放）；
    冻结（UNRECONCILED）的只能在交互式终端里 release——agent 的非交互调用一律拒绝（Hermes 批复：冻结恢复不下放）。"""
    st = night.state
    if not st.get("outcome"):
        print("夜跑还在进行，先 stop 再 release。")
        return 1
    want = f"{night.id}:{st['outcome']}"
    if confirm != want:
        print(f"没有 release：--confirm 要写成 {want}（绑定这次夜跑和它现在的状态）。")
        return 1
    if (st.get("frozen") or emergency_file(night.id).exists()) and not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("没有 release：这次夜跑已冻结（UNRECONCILED），只能由常浩在交互式终端里核对现场后 release。")
        night.log("release_refused", by=by, reason="frozen-non-interactive")
        return 1
    st["released"] = {"by": by, "at": iso(now()), "interactive": sys.stdin.isatty()}
    night.save()
    night.log("release", by=by)
    cur = ROOT / "night-current"
    if current_id() == night.id:
        cur.unlink()
    print(f"夜跑 {night.id} 已解除，定时任务不再管它。" + ("容器若已冻结，由你手动恢复。" if night.state.get("frozen") else ""))
    return 0


LOCK_WAIT = int(os.environ.get("DT_NIGHT_LOCK_WAIT") or 120)   # 人工命令最多等主控 2 分钟（自测可调短）
LOCK_STALE = dt.timedelta(minutes=15)    # tick 持锁超过这么久就告警（多半卡在 multica 超时上）
_LOCKS = []                              # 持有到进程结束


def grab_lock(path, wait):
    """拿到锁返回 None；拿不到返回持锁的时长（timedelta，读不到持锁时刻就当已卡死）。"""
    f = open(path, "a+")
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            f.seek(0)
            f.truncate()
            f.write(iso(now()))
            f.flush()
            _LOCKS.append(f)
            return None
        except BlockingIOError:
            if time.monotonic() >= deadline:
                break
            time.sleep(2)
    f.seek(0)
    try:
        since = parse(f.read().strip() or None)
    except ValueError:
        since = None
    return now() - since if since else LOCK_STALE * 2


def emergency_file(nid):
    return ROOT / nid / "emergency.json"


def emergency_freeze(nid, why):
    """应急停机（P1-02）：持锁的主控卡住时，不等它，直接硬停执行器并告警。
    不碰 state.json（那是持锁进程的），只写 emergency.json；持锁进程推进前会看到它，下一次拿到锁的 tick 接管为冻结状态。
    已正常 STOPPED / FINISHED、或已 release 的夜跑不需要。"""
    st = load(ROOT / nid / "state.json", {})
    if not st.get("auth") or st.get("released") or st.get("outcome") in ("STOPPED", "FINISHED"):
        return ""
    at = iso(now())
    # 先原子写入阻断标记，再停执行器（第 2 轮 P1-01）：卡住的主控只要看到标记就不再推进，不必等硬停做完
    dump(emergency_file(nid), {"status": "EMERGENCY_REQUESTED", "at": at, "why": why})
    results, verified, seen = hard_freeze()
    dump(emergency_file(nid), {"status": "EMERGENCY_FROZEN" if verified else "EMERGENCY_UNVERIFIED", "at": at, "why": why,
                               "commands": results, "verified": verified, "check": seen})
    append(ROOT / nid / "run-log.jsonl", {"ts": iso(now()), "event": "emergency_freeze", "why": why,
                                          "commands": results, "verified": verified, "check": seen})
    head = f"⚠️ 夜跑应急冻结：{why}。没有等卡住的主控，直接停了执行器。"
    tail = "执行器已确认停住、不会自动重启。" if verified else "⚠️ 执行器没确认停住，请立刻手动停容器。"
    return f"{head}{tail}恢复由常浩在终端核对后做。"


def guarded_stop(nid, why, unclear=False):
    """停机，外加兜底：停机本身崩了就直接冻结（只依赖名册和本机命令），冻结也崩了就喊人。tick 和人工 stop 共用（P2-01）。
    返回 (ok, 文字)：只有回读确认的 STOPPED / FINISHED 才算 ok；冻结和“停机冻结都失败”都不算，退出码据此非零（第 2 轮 P1-02）。"""
    try:
        text = stop(Night(nid), why, unclear=unclear)
    except Exception as e2:      # noqa: BLE001
        try:
            text = freeze(Night(nid), why, [f"停机过程异常：{type(e2).__name__}: {e2}"])
        except Exception as e3:  # noqa: BLE001
            return False, f"⚠️ 夜跑停机和冻结都失败了，请立刻手动停执行器容器：{type(e3).__name__}: {e3}"
    try:
        ok = Night(nid).state.get("outcome") in ("STOPPED", "FINISHED")
    except Exception:            # noqa: BLE001 —— 连状态都读不回来，就不能说停好了
        ok = False
    return ok, text


def main(argv=None):
    a = argparse.ArgumentParser(description="Multica 夜跑主控（DT-ORC M5）")
    sub = a.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("file")
    s = sub.add_parser("start")
    s.add_argument("--approved-by", required=True)
    s.add_argument("--hours", type=float)
    s.add_argument("--max-runs", type=int)
    s.add_argument("--custody-wakeups", type=int, default=0, help="允许托管唤醒 blocked 子单几次（#134，默认 0 = 不允许）")
    ap = sub.add_parser("approve")
    ap.add_argument("--by", required=True)
    ap.add_argument("--start-at", required=True, help="开跑时刻，ISO 格式；不写时区按北京时间")
    ap.add_argument("--hours", type=float)
    ap.add_argument("--max-runs", type=int)
    ap.add_argument("--custody-wakeups", type=int, default=0, help="允许托管唤醒 blocked 子单几次（#134，默认 0 = 不允许）")
    sub.add_parser("tick")
    x = sub.add_parser("stop")
    x.add_argument("--reason", required=True)
    sub.add_parser("status")
    sub.add_parser("report")
    r = sub.add_parser("release")
    r.add_argument("--by", required=True, help="只作审计记录，不是身份凭证")
    r.add_argument("--confirm", required=True, help="写成「夜跑 id:当前结果」，例如 2026-11-08-todo-lite-v0.2:STOPPED")
    for q in (s, ap, x, r, sub.choices["tick"], sub.choices["status"], sub.choices["report"]):
        q.add_argument("--night", help="夜跑 id；默认当前夜跑")
    a = a.parse_args(argv)
    if a.cmd == "plan":
        return cmd_plan(a.file)
    nid = a.night or current_id()
    if not nid or not (ROOT / nid / "plan.json").exists():
        if a.cmd == "tick":
            return 0
        print("没有当前夜跑。")
        return 1
    ROOT.mkdir(parents=True, exist_ok=True)
    held = grab_lock(ROOT / nid / "tick.lock", wait=0 if a.cmd == "tick" else LOCK_WAIT)
    if held is not None:
        mins = int(held.total_seconds() // 60)
        if a.cmd == "tick" and held <= LOCK_STALE:
            return 0          # 上一次 tick 还在跑（比如在停机回读），这次跳过
        if a.cmd in ("tick", "stop"):
            text = emergency_freeze(nid, f"主控已持锁 {mins} 分钟没放（多半卡在 multica 不响应上）" if a.cmd == "tick"
                                    else f"人工停机时主控已持锁 {mins} 分钟")
            print(text or f"⚠️ 夜跑主控已持锁 {mins} 分钟没放。")
            return 1
        print(f"主控正忙（已持锁 {mins} 分钟），稍后再试；要急停就用 stop。")
        return 1
    night = Night(nid)
    if a.cmd == "tick":
        try:
            code, text = cmd_tick(night)
        except Exception as e:     # 主控自己出错也要停（5.3a：不依赖任何一方“还活着”）
            night = Night(nid)
            night.log("crash", error=traceback.format_exc()[-1500:])
            why = [f"主控脚本异常：{type(e).__name__}: {e}"]
            if night.state.get("auth") and not night.state.get("outcome"):
                text = guarded_stop(nid, why)[1]
            else:
                text = f"⚠️ 夜跑主控异常：{type(e).__name__}: {e}"
            code = 1
        if text:
            print(text)
        return code
    if a.cmd in ("start", "approve") and not 0 <= a.custody_wakeups <= 20:
        print("--custody-wakeups 要在 0–20 之间。")
        return 1
    if a.cmd == "start":
        return cmd_start(night, a.approved_by, a.hours, a.max_runs, custody_wakeups=a.custody_wakeups)
    if a.cmd == "approve":
        return cmd_approve(night, a.by, a.start_at, a.hours, a.max_runs, a.custody_wakeups)
    if a.cmd == "stop":
        ap = night.state.get("approval")
        if not night.state.get("auth") and ap and not ap.get("result"):
            ap["result"] = "revoked"
            night.save()
            night.log("approval_revoked", reason=a.reason)
            print(f"已撤销 {bj(ap['start_at'])} 开跑的批准，不会开跑。原因：{a.reason}")
            return 0
        if not night.state.get("auth") or night.state.get("outcome"):
            print("夜跑没在进行，不用停。")
            return 1
        ok, text = guarded_stop(nid, [f"人工停机：{a.reason}"])
        print(text)
        return 0 if ok else 1
    if a.cmd == "status":
        return cmd_status(night)
    if a.cmd == "report":
        return cmd_report(night)
    return cmd_release(night, a.by, a.confirm)


if __name__ == "__main__":
    sys.exit(main())
