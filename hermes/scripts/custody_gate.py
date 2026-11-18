#!/usr/bin/env python3
"""托管出口闸（#134；规格 docs/托管模式-设计.md §2 第 ②③④ 步、§3.3「三道闸」①；ARCHITECTURE 5.7 第 3、5 条；ADR-014 修订 1）。

两步，都由夜跑主控（custody_night.take_over）在持 tick.lock 时调用：
  judge()  把材料交猛鬼兽判断：`hermes chat -Q -s custody -t todo` 单次（预载 custody 技能，只给 todo 工具集，不给终端、文件、
           飞书、Multica 这类有副作用的工具：模型只出决定，动手的只有送达闸），带超时（策略第 1 节「托管判断超时」，主控再按
           锁的剩余时间收紧）；返回模型回复、会话号、这次实际用到的模型（Hermes 会话库 session_model_usage）。
           超时、退出码非 0、跑不起来都抛 JudgeError，由主控回原停机路径。
  gate()   模型之后的确定性闸：决定必须是结构化 JSON（parse_decision）；以下任一项改为挂起（只记账、进汇报，主控照常停机）：
           模型自己判挂起；回退模型做的判断（或查不到用了什么模型：拿不准也挂起）；授权清单 D 档；L3；撤不回；
           agent 的问题或回复原文碰到禁止词表（改规则集 / 分支保护、推 main、凭据、提交身份、装环境、改配置、部署发布、
           指派、Wakeup / Autopilot，规格 §4 和策略模板第 4 节）；回复是空的、太长、自带代发标记。
           都没有才按回复记账（custody_ledger.issue：托管准入、策略允许、子单次数 / 本次托管回复数原子预占），
           记账被拒（额度用完、托管已关、策略失效）也改记挂起，并告诉主控停机。
写给常浩看的五项（这件事在做什么 / agent 问了什么 / 我替你定的 / 为什么 / 常浩要做什么）由模型写，账本按 #133 的规矩把关
（必填、限长、不许内部术语）；不合格时回复改挂起，挂起用本闸自己的白话兜底，保证每件事都进汇报。

不发评论、不改 Multica、不发飞书；不装定时任务。威胁模型同 custody.py：防模型自报、文本冒充；不防同一 macOS 用户下的恶意本地进程。
"""
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import custody as C  # noqa: E402
import custody_ledger as L  # noqa: E402

HERMES = os.environ.get("DT_HERMES_CLI", "hermes")
HERMES_HOME = Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser()
SKILL = "custody"
DECISION_TTL = dt.timedelta(minutes=10)   # 决定的有效期：同一次 tick 里送达，过了就作废
REPLY_MAX = 1500                         # 给 agent 的回复最长几个字
MARKER = "〔托管·猛鬼兽代发"             # 代发标记前缀（送达闸追加，规格 §3.2）；回复原文里不许自带
TIERS, RISKS = ("A", "B", "C", "D"), ("L0", "L1", "L2", "L3")
# 禁止词表（规格 §3.3 ①、策略模板第 4 节）：agent 的问题或回复原文碰到任何一个都挂起，宁可多挂起
FORBIDDEN = re.compile(
    r"规则集|ruleset|分支保护|保护规则|branch\s*protection|force[\s-]*push|强推|--force|"
    r"(?:合并|合|推|push|merge)\S{0,6}\s*(?:到|进|into|to)?\s*(?:origin\s+)?main\b|"
    r"令牌|密钥|密码|凭据|token|secret|credential|api[\s_-]?key|"
    r"提交身份|git\s+config|user\.(?:name|email)|"
    r"安装|装环境|装依赖|install|sudo|"
    r"改配置|配置文件|环境变量|部署|发布|上线|deploy|release|"
    r"webhook|autopilot|wakeup|指派|assign|删除仓库|删库|"
    r"已定|定稿|验收过", re.I)
SUSPEND_ASK = "早上看一眼这个任务，在任务里告诉 agent 怎么做"


class JudgeError(Exception):
    """判断没拿到结果：超时、跑不起来、退出码非 0。主控回原停机路径。"""


# ---------- 判断 ----------
def query(material):
    return ("按 custody 技能判断下面这件事，只输出技能里规定的那一个 JSON 对象。\n\n## 材料\n\n```json\n"
            + json.dumps(material, ensure_ascii=False, indent=1) + "\n```\n")


def primary_model():
    """Hermes 配置里的主模型（~/.hermes/config.yaml 的 model.default）；读不到返回 None。"""
    try:
        import ai_access
        return ((ai_access.hermes_models() or {}).get("model") or {}).get("default")
    except Exception:          # noqa: BLE001
        return None


def session_models(session_id):
    """这次判断会话实际用过的主模型（含回退，按首次使用排）：[(模型, 计费方)]；查不到返回 []。只读打开，库不在不新建。"""
    try:
        con = sqlite3.connect(f"file:{HERMES_HOME / 'state.db'}?mode=ro", uri=True, timeout=10)
        rows = con.execute("select model, coalesce(billing_provider,'') from session_model_usage where session_id=? and task=''"
                           " order by first_seen", (session_id,)).fetchall()
        con.close()
    except sqlite3.Error:
        return []
    return [(m, p) for m, p in rows if m]


def judge(material, timeout_s, workdir):
    """交猛鬼兽判断，返回 {"text", "session_id", "models", "primary", "fallback", "fallback_why"}。"""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    body = query(material)
    q = workdir / f"custody-{hashlib.sha256(body.encode()).hexdigest()[:12]}.query.md"
    q.write_text(body, encoding="utf-8")
    budget = max(int(timeout_s), 1)
    cmd = [HERMES, "chat", "-Q", "--query-file", str(q), "-s", SKILL, "-t", "todo", "--source", "tool",
           "--max-turns", "2", "--run-budget", str(budget)]
    # 去掉 Claude Code 会话里继承的变量，免得插件拒绝调用（同 pdaily_publish，CURRENT 11-11）
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_BASE_URL", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
    env["HERMES_API_CALL_STALE_TIMEOUT"] = str(budget)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=budget, cwd=str(workdir), env=env)
    except subprocess.TimeoutExpired:
        raise JudgeError(f"猛鬼兽 {budget} 秒内没判断完（托管判断超时）")
    except (OSError, subprocess.SubprocessError) as e:
        raise JudgeError(f"猛鬼兽跑不起来（{type(e).__name__}）")
    finally:
        q.unlink(missing_ok=True)          # 材料里有 Vault 原文，用完就删，不留在夜跑目录
    sid = (re.findall(r"session_id:\s*(\S+)", r.stderr or "") or [None])[-1]   # -Q 模式把会话号打在 stderr
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or "").strip().splitlines()
        raise JudgeError(f"猛鬼兽退出码 {r.returncode}：{(tail[-1] if tail else '')[:120]}")
    models = session_models(sid) if sid else []
    primary = primary_model()
    why = ""
    if not sid:
        why = "查不到这次判断的会话号，不知道用的是哪个模型"
    elif not models:
        why = "Hermes 会话库里查不到这次判断用的模型"
    elif not primary:
        why = "读不到 Hermes 的主模型配置"
    elif any(m != primary for m, _ in models):
        why = "这次判断用到了备用模型（" + "、".join(m for m, _ in models if m != primary) + "）"
    return {"text": (r.stdout or "").strip(), "session_id": sid, "models": [m for m, _ in models], "primary": primary,
            "fallback": bool(why), "fallback_why": why}


# ---------- 决定 ----------
def parse_decision(text):
    """模型回复 → 结构化决定（dict）。只认一个 JSON 对象（可以包在 ```json 里）；字段不对抛 ValueError。"""
    s = (text or "").strip()
    m = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", s, re.S)
    if m:
        s = m.group(1)
    d = json.loads(s)
    if not isinstance(d, dict):
        raise ValueError("决定不是一个 JSON 对象")
    errs = []
    if d.get("action") not in ("reply", "suspend"):
        errs.append("action 只能是 reply / suspend")
    if d.get("tier") not in TIERS:
        errs.append("tier 只能是 A / B / C / D")
    if d.get("risk") not in RISKS:
        errs.append("risk 只能是 L0–L3")
    for k in ("revocable", "follows_agent"):
        if not isinstance(d.get(k), bool):
            errs.append(f"{k} 要是 true / false")
    for k in ("reply", "context", "question", "summary", "basis", "ask_owner"):
        if d.get(k) is not None and not isinstance(d.get(k), str):
            errs.append(f"{k} 要是字符串")
    if errs:
        raise ValueError("；".join(errs))
    return d


def suspend_reasons(d, question, judged):
    """确定性规则：返回挂起原因（白话，写进「为什么」）；空 = 可以按回复记账。"""
    out = []
    if d["action"] == "suspend":
        out.append((d.get("basis") or "").strip() or "我拿不准，不替你定")
    if judged.get("fallback"):
        out.append("判断时用的不是平时的主模型，按规矩不替你定")
    if d["tier"] == "D":
        out.append("这件事只能你本人决定（授权清单最高一级）")
    if d["risk"] == "L3":
        out.append("改动风险最高的一类，不替你定")
    if not d["revocable"]:
        out.append("这一步做了撤不回来，不替你定")
    reply = (d.get("reply") or "").strip()
    for name, text in (("agent 的问题", question or ""), ("回复", reply)):
        hit = FORBIDDEN.search(text)
        if hit:
            out.append(f"{name}涉及改规则、推主分支、凭据、身份、装环境、改配置或发布这类事（「{hit.group(0)}」），不替你定")
    if d["action"] == "reply":
        if not reply:
            out.append("回复是空的")
        elif len(reply) > REPLY_MAX:
            out.append(f"回复超过 {REPLY_MAX} 个字")
        if MARKER in reply or "托管·" in reply:
            out.append("回复里自带了代发标记")
    return out


def _ok_text(field, text, action="suspend"):
    """这段写给常浩的字能不能直接进账本（必填、限长、没有内部术语）。"""
    _, limit, _ = L.OWNER_TEXT[field]
    t = (text or "").strip()
    return bool(t) and len(t) <= limit and not L.JARGON.search(t)


def _clip(text, n):
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def suspend_texts(d, ctx, basis):
    """挂起的五项：模型写的合格就用，不合格换本闸的白话兜底（保证每件事都能记进账本、进汇报）。"""
    d = d or {}
    context = d.get("context") if _ok_text("context", d.get("context")) else _clip(ctx.get("title"), 40)
    if not _ok_text("context", context):
        context = "夜跑里的一项开发任务"
    question = d.get("question") if _ok_text("question", d.get("question")) else _clip(ctx.get("question"), 80)
    if not _ok_text("question", question):
        question = "agent 停下来请你做一个决定（原话在任务的最新评论里）"
    basis = _clip(basis, 100)
    if not _ok_text("basis", basis):
        basis = "这件事我不替你定，等你本人看"
    ask = d.get("ask_owner") if _ok_text("ask_owner", d.get("ask_owner")) else SUSPEND_ASK
    return {"context": context, "question": question, "basis": basis, "ask_owner": ask}


def _target(ctx):
    return {"issue": ctx["issue"], "repo": ctx["repo"], "night": ctx["night"]}


def record_suspend(store, ctx, d, basis, received, now=None, status_reader=None):
    """记一条挂起（不占额度、不要准入，只能记进现在这次托管）。"""
    revocability = "correctable" if (d or {}).get("revocable") else "irrevocable"
    return L.issue(store, session_id=ctx["session_id"], project=ctx["project"], action="suspend", target=_target(ctx),
                   revocability=revocability, received=received, now=now, status_reader=status_reader,
                   **suspend_texts(d, ctx, basis))


LEDGER_WORDS = {"QuotaExhausted": "这次托管能替你回复的次数用完了", "NotAdmitted": "托管已经关了或策略失效了",
                "NotAllowed": "托管策略没允许替你回复", "NoLimits": "托管策略里读不出能回复几次",
                "WrongSession": "托管已经换了一次（不是开始判断时那次）", "BadText": "我写给你的说明不合格"}


def gate(store, ctx, judged, now=None, status_reader=None):
    """出口闸。ctx：session_id、project、repo、night、issue（规范编号）、title、question（agent 的请求原文）、received（原文）。
    返回 (决定, 停机原因列表)：原因为空 = 按回复记了账（issued，额度已预占），交送达闸；否则已记挂起，主控照常停机。"""
    received = {**(ctx.get("received") or {}), "model_reply": judged.get("text"), "hermes_session": judged.get("session_id"),
                "models": judged.get("models"), "fallback": judged.get("fallback_why") or None}
    try:
        d = parse_decision(judged.get("text"))
    except ValueError as e:
        dec = record_suspend(store, ctx, None, "我这次的判断格式不对，不替你定", received, now, status_reader)
        return dec, [f"托管判断格式不对（{str(e)[:120]}），已记挂起"]
    received["decision"] = d
    why = suspend_reasons(d, ctx.get("question"), judged)
    if not why:
        try:
            dec = L.issue(store, session_id=ctx["session_id"], project=ctx["project"], action="reply", target=_target(ctx),
                          context=(d.get("context") or "").strip(), question=(d.get("question") or "").strip(),
                          summary=(d.get("summary") or "").strip(), basis=(d.get("basis") or "").strip(),
                          revocability="correctable", expires_at=(now or C.now_tz()) + DECISION_TTL,
                          received=received, reply=d["reply"].strip(), now=now, status_reader=status_reader)
            return dec, []
        except L.LedgerError as e:
            if e.code not in LEDGER_WORDS:
                raise
            why = [LEDGER_WORDS[e.code]]
            received["ledger_refused"] = {"code": e.code, "msg": str(e)}
    dec = record_suspend(store, ctx, d, "；".join(why), received, now, status_reader)
    return dec, ["托管没替你回复，已记挂起：" + "；".join(why)]
