#!/usr/bin/env python3
"""合并执行器：唯一的合并入口。两种授权，各走各的命令，合并前的核对是同一套：

1. 卡片合并（#67，owner_direct，单次）：合并官给 PR 发卡片，常浩点卡片上的「合并」「退回」按钮（#78），或引用卡片回「合并」
   「退回 原因」后，由 Hermes 调 merge / return / button。每次都是常浩本人对一张卡片（仓库、PR、完整 HEAD）说了话；
   只认发过的卡片，不认别的 PR 或版本。
2. 按策略合并（#257，ADR-016，owner_approved_policy）：常浩 2026-11-20 定，L0–L2 的 PR 不再逐张等他点。策略记录有效
   （merge_policy.active）时，开 PR 的会话调 auto 交出一个版本，机械检查全过就合；当时还不能合的（CI 在跑等）由合并官
   每轮巡视再试（auto_scan）。例外不合，仍发卡片问常浩：L3（v4 起只剩凭据、密钥相关路径）、删改已定内容登记表原有的行、ask_labels、改动文件没看全、
   来自 fork 的 PR（merge_officer.exception_reasons；v3 按全局规则「先问清单」缩小，ADR-016 修订 2；v4 按路径的例外全部放开，修订 3）。
   合并官判「退回」的不拦，理由写进账本。每次合并在 merge_policy 的账本先记「要合」、再记结果；合并走 REST 合并接口，
   只有接口回执说这次合上了才记成按策略合并（_merge_verdict，和托管合并同一套证据标准）；结果不明的不重发，巡视和每次交出时只读核对（#509）。
   合并请求由独立的看门进程起、自带硬期限（发起它的进程死了也到点收场）。结果不明、PR 还开着且版本没变的，没有
   「GitHub 那头不会再处理这次请求」的凭据，所以一直挂着不结算、不放开重新交出：PR 换了版本（旧请求绑的是旧版本）
   或关掉了，且本机没有这次请求的进程，才记没合上（reconcile_unsettled，#260-P1-01）。脚本不停任何进程（#260-P2-14）。
   合并后不拉本机主目录、不安装、不发布：这些由开 PR 的会话做并核实（ADR-016 修订 2，常浩 2026-11-28 定）。
   撤回用 revert：撤回 PR 只自动合并开出当时核对过并记下的那个版本；核对到内容：撤回提交的树必须正好等于
   「把原合并提交倒回去」的结果，只取 Git 对象、不检出、不运行（_revert_content_why，#260-P1-07）。

不变基、不改代码、不安装、不写 CURRENT。

合并前逐项核对，任一不满足就停下说明（《工程流程》第 5 节、ARCHITECTURE 5.5）：
  1. 仓库在覆盖范围里（merge_rules.json 的 act：名册里属于 act.owner 的活跃项目，不在 act.exclude，#489）；风险档不是 L3（L3 不走飞书）；
  2. PR 还开着、不是草稿、HEAD 仍是卡片上的、base 是主分支、没冲突、不落后（mergeStateStatus 为 CLEAN）；
  3. 本机主目录的主分支没有没推的提交；
  4. 这个 HEAD 的 GitHub 检查全部通过（还在跑、没过、一项都没有都停下），合进主分支必须通过的那几项要真的 SUCCESS、由指定的
     应用发：要求读 GitHub 的分支保护和规则集；免费账号的私有仓库没有这两项功能，读名册登记的 required_checks（#537）；
     主账号不执行 PR 里的代码（#190 不变量 2）：没有 CI 的仓库合不了，也不在本机跑测试；
  5. 合并命令带 --match-head-commit（服务端再校验一次 HEAD），合并后回读确认已合并；
  6. 改动清单（agent-kit#210，require_change_list）：有代码或测试改动的 PR，正文要有 agent-kit 脚本生成、对应当前 HEAD 的
     改动清单，且在本机仓库目录里按 PR 真实版本重算的结论是可以合并；判定交给本机装好的 agent-kit（change-guard.mjs
     merge-check --dir），和会话里 guard-git 拦合并同一套；
     核对跑不成也停。卡片合并、按策略合并、巡视补合都要过；撤回 PR（按策略合并的撤回内容核对过的、托管合并的撤销 PR）不要求。
连 GitHub 的只读调用（取状态、回读、读名册、git fetch）碰到网络瞬断、GitHub 5xx、gh 一时取不到登录时隔 3 秒、5 秒各重试一次；
合并、留言这类写操作不重试，合并靠 --match-head-commit 和回读确认，不会重复合并。
squash 提交的标题写 PR 现在的标题（squash_title），说明仍按仓库设置。
没合并、没退回时固定说四件事（一两句话）：卡在哪一步（取 PR 状态、核对版本、跑测试、执行合并、合并后回读；退回另有留言退回）、
为什么（人话的原因类别，括号里附不超过 80 字的原文）、现在的状态（PR 有没有被改）、怎么办（一个具体动作）。
合并后主目录停在主分支、又没有未提交改动时才 git pull --ff-only；否则只说明为什么没拉。

用法：
  merge_act.py cards                         列出还没处理的卡片（Hermes 技能核对用）
  merge_act.py merge <仓库#PR@HEAD前缀>        例如 digital-twin#68@1a2b3c4
  merge_act.py return <仓库#PR@HEAD前缀> 原因   在 PR 里留言退回（不关 PR）
  merge_act.py button merge|return <仓库#PR@HEAD前缀> --chat <chat_id>
                                             卡片按钮（#78）：Hermes 的 /card 插件在后台调用；进度和结果直接发到常浩私聊
  merge_act.py auto <仓库#PR[@HEAD前缀]> [--by 谁] [--wait [分钟]]
                                             按策略合并（#257）：交出这个 PR 现在的版本并当场试合（这个 PR 有过结果不明、
                                             后来结清为没合上的按策略合并时，必须写 @版本前缀）。--wait：CI 在跑、断网这类
                                             会自己好的就等着，好了当场合（必须写 @版本；默认等 60 分钟，最多 180；要放后台跑）。
                                             退出码：0 已合并（之前已经按策略合上的也算）；2 已登记，等一会儿自己会好（CI 在跑、
                                             断网、限流），合并官巡视时再试；4 已登记，但要先处理（冲突、CI 没过、改动清单、草稿、
                                             权限），干等没用；3 不归策略管，仍要常浩决定（例外、策略没生效、仓库没覆盖）；
                                             1 其他（没读到名册或 PR、结果不明、PR 已在别处合并或关闭、被上限拦下、出错）
  merge_act.py revert <仓库#PR> [原因]        撤回一个按策略合并的 PR：开撤回 PR，记进账本
环境变量同 merge_officer.py，另有 DT_GH_RETRY_WAITS（只读调用每次重试前等几秒，逗号分隔，默认 3,5）、
DT_MERGE_WAIT_STEP（auto --wait 隔几秒看一眼 CI，默认 30）、
DT_MERGE_REQ_TIMEOUT（按策略合并、开撤回 PR 的请求最多活几秒，默认 60）、DT_PGREP / DT_PS（查进程表用的 pgrep、ps，自测用）。

托管合并（#136）只能调 run_custody_merge（#132）：在函数里从本机钥匙串取合并执行器的专用令牌（常浩账号下只对沙盒仓库，
内容、拉取请求读写），放进最小环境（固定 github.com、空的 gh 配置目录、不继承宿主 GH_* / GITHUB_*）；取不到就停，
不退回常浩本人的 gh 登录；走 REST 合并接口，以接口返回的本次合并提交为成功证据；返回 merged / failed / unsure，unsure 只做只读对账、不重发。卡片合并（B 档）走 run_owner_merge，用本机 gh 登录。
托管合并被常浩推翻（#133）后，run_custody_revert 用同一个凭据开 revert PR，只开不合；本机 git 配置隔离，凭据只经 gh 的 git-credential 取。
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import io
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

import merge_officer as mo
import merge_policy as MP
from tidings_weekly import SendError, send

CARDS = mo.SHADOW / "cards.json"
VIEW_FIELDS = mo.PR_FIELDS + ",baseRefName,mergeStateStatus,url"
REF = re.compile(r"^([\w.-]+)#(\d+)@([0-9a-f]{7,40})$")
COLOR = {mo.MERGE: "green", mo.RETURN: "orange", mo.ASK: "red"}
CHECK_OK = {"SUCCESS", "NEUTRAL", "SKIPPED"}
CHECK_WAIT = {"PENDING", "EXPECTED", "QUEUED", "IN_PROGRESS", "WAITING", "REQUESTED"}
NET_ERR, AUTH_ERR, SERVER_ERR, RATE_ERR = mo.NET_ERR, mo.AUTH_ERR, mo.SERVER_ERR, mo.RATE_ERR
# 免费账号的私有仓库没有分支保护和规则集，GitHub 固定这样回 403（#537，trainee-hub L-26）。只认这一句原文：
# 别的 403（令牌失效、范围不够、被组织限制）仍是权限不足，不能当成「没有保护」。
PLAN_ERR = re.compile(r"Upgrade to GitHub \w+ or make this repository public to enable this feature\b.*\(HTTP 403\)", re.I)
GIT_LOCK = re.compile(r"cannot lock ref|unable to update local ref|\.lock': File exists|Another git process", re.I)
DENY_ERR = re.compile(r"\b403\b|permission|not accessible|forbidden", re.I)
GONE_ERR = re.compile(r"no pull requests found|could not resolve to a pullrequest|\b404\b|not found", re.I)
UNCHANGED = "PR 没有任何改动"
STEP = ["核对版本"]                                    # 现在做到哪一步，失败提示开头说卡在这里
UNSURE = "不确定合上没有"
# GitHub 给的 HTTP 状态码只认 gh api 的「(HTTP 4xx)」写法：裸数字会认错，传输出错时 gh 的报错里带着请求地址，
# PR 号正好是 409、429 这类数字就会被当成拒绝（#260 送审前自审）。
HTTP_4XX = re.compile(r"\(HTTP (4\d\d)\)")
REJECTED = re.compile(r"protected ref|rule violations|not mergeable|base branch policy|Head branch was modified|"
                      r"Base branch was modified|rate limit|\(HTTP 4\d\d\)|bad credentials|not accessible|"
                      r"permission", re.I)                     # GitHub 明确拒绝合并（限流也是：这次请求没被处理）
# 明确拒绝里，过一阵可能自己好的只有这几类（限流、版本或主分支刚变、另一个合并正在进行）：下一轮巡视再试。
# 其余一律当成等多久都不会自己好（登录、权限、要人审批、分支规则、校验失败……）：当天不再对这个版本发请求（#260-P2-13）。
# 反过来列是有意的：漏认一种临时拒绝只是当天少试几次；漏认一种永久拒绝是每半小时撞一次。
TRANSIENT = re.compile(r"rate limit|\(HTTP 429\)|secondary|abuse|Head branch was modified|Base branch was modified|"
                       r"\(HTTP 409\)|merge already in progress", re.I)
SHA40 = re.compile(r"[0-9a-f]{40}\Z")
SECURITY = "/usr/bin/security"
# 改动清单核对（agent-kit#210）：合并前把 PR 交给本机装好的 agent-kit 判断，和会话里 guard-git 拦合并是同一个判定。
# node 先按环境变量，再按 PATH（Hermes 网关的 PATH 里有它自带的 node），最后看 Homebrew 的常见位置。
CHANGE_GUARD = Path(os.environ.get("DT_CHANGE_GUARD")
                    or "~/Library/Application Support/agent-kit/runtime/git-hooks/change-guard.mjs").expanduser()
NODE = (os.environ.get("DT_NODE") or shutil.which("node")
        or next((n for n in ("/opt/homebrew/bin/node", "/usr/local/bin/node") if os.access(n, os.X_OK)), "node"))
CUSTODY_CRED = {"Natsukashii1997/dt-sandbox": ("dt-merge-executor", "dt-sandbox")}  # 托管合并凭据（#132）：完整仓库名 → 钥匙串 (service, account)
CUSTODY_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
CUSTODY_PASS = ("HOME", "LANG", "LC_ALL", "TMPDIR", "SSL_CERT_FILE", "SSL_CERT_DIR",  # 托管合并子进程只继承这些
                "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "all_proxy", "no_proxy")


def at(step):
    STEP[0] = step


class Stop(Exception):
    """核对没过或出错：不合并、不退回。按四段告诉常浩：卡在哪一步（创建时的 STEP）、为什么、现在的状态、怎么办。
    todo 里的 {again} 输出时换成「再点一次合并」或「再说一次「退回 原因」」；{next} 是改完之后怎么接着走：
    从卡片来的换成「会有新卡片」，会话交出的换成「重新交出」（策略开着时，不是例外的 PR 不发卡片，#538 审查 P2-05）。
    soon：等一会儿自己会好的（CI 在跑、断网、限流、GitHub 出错）。只有这种才能说「会再试」，别的要有人先处理（#537）。"""

    def __init__(self, why, todo, state=UNCHANGED, verdict=None, soon=False):
        super().__init__(why)
        self.why, self.todo, self.state, self.verdict, self.step, self.soon = why, todo, state, verdict, STEP[0], soon

    @property
    def todo(self):
        """托管那边（已冻结，不改它）直接取这句、只换 {again}：{next} 先换好，别露给人看。"""
        return self._todo.replace("{next}", "重新交出")

    @todo.setter
    def todo(self, text):
        self._todo = text

    def how(self, again, then="重新交出"):
        """怎么办那一句，占位都换好。"""
        return self._todo.replace("{again}", again).replace("{next}", then)


def fail_text(verb, e):
    again = "再点一次合并" if verb == "merge" else "再说一次「退回 原因」"
    head = e.verdict or ("没合并" if verb == "merge" else "没退回")
    return f"{head}：在『{e.step}』这一步{e.why}。{e.state}。{e.how(again, '会有新卡片')}。"


def clip(text, n=80):
    text = " ".join(str(text).split())
    return text if len(text) <= n else "…" + text[-(n - 1):]


def gh_stop(text, retried=0, other="gh 报了没归类的错"):
    """把 gh 的报错归成人话的原因类别，配一个具体动作。"""
    raw = clip(text)
    if NET_ERR.search(text):
        tried = f"已自动重试 {retried} 次仍失败，" if retried else ""
        return Stop(f"连不上 GitHub（网络中途断开：{raw}）", tried + "隔一分钟{again}", soon=True)
    if RATE_ERR.search(text):
        return Stop(f"被 GitHub 拒绝：超出频率限制（{raw}）", "过一小时{again}", soon=True)
    if SERVER_ERR.search(text):
        tried = f"已自动重试 {retried} 次仍失败，" if retried else ""
        return Stop(f"GitHub 自己出错了（{raw}）", tried + "隔几分钟{again}", soon=True)
    if AUTH_ERR.search(text):
        tried = f"已自动重试 {retried} 次仍是这样，" if retried else ""
        return Stop(f"被 GitHub 拒绝：gh 登录失效（{raw}）", tried + "需要常浩在电脑上重新登录 gh（gh auth login），之后{again}")
    if DENY_ERR.search(text):
        return Stop(f"被 GitHub 拒绝：权限不足（{raw}）", "在电脑上交给 Claude 会话查 gh 的权限")
    if GONE_ERR.search(text):
        return Stop(f"找不到这个 PR（{raw}）", "在电脑上看一下这个 PR 还在不在，这张卡片先不用再点")
    return Stop(f"{other}（{raw}）", "在电脑上交给 Claude 会话看")


# ---------- 卡片 ----------

def read_cards():
    try:
        return json.loads(CARDS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"cards": []}


def update_cards(fn):
    """cards.json 的读改写只走这里（#260-P2-11）：拿它自己的锁 cards.lock（不挂在合并锁上：按钮点击和巡视各有各的
    生命周期，锁只在读改写这一下持有）→ 读 → fn(data) 改 → 写到带进程号的临时文件 → 换名。巡视发卡片（send_cards）和
    退回按钮（ask_return）都是写入者，各改各的那一条，不会互相盖掉。"""
    mo.SHADOW.mkdir(parents=True, exist_ok=True)
    with open(mo.SHADOW / "cards.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = read_cards()
        fn(data)
        tmp = CARDS.with_name(f".{CARDS.name}.tmp{os.getpid()}")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, CARDS)
    return data


def card_ref(repo, pr, head):
    return f"{repo.split('/')[-1]}#{pr}@{head[:7]}"


def build_card(row, facts, url):
    ref = card_ref(row["repo"], row["pr"], row["head_sha"])
    paths = facts.get("paths") or []
    lines = [f"**{row['title']}**", f"[{row['repo']}#{row['pr']}]({url})", "",
             f"风险档 **{row['tier']}** · Hermes 建议 **{row['suggestion']}**" + (f"：{row['reasons']}" if row["reasons"] else ""),
             f"改了 {len(paths)} 个文件：" + "、".join(f"`{p}`" for p in paths[:5]) + ("…" if len(paths) > 5 else ""),
             f"版本 `{row['head_sha'][:7]}`", ""]
    buttons = []
    if row["tier"] == "L3":
        lines.append("⚠️ 高风险（L3），飞书里不合并。请在电脑上让 Claude 会话处理。")
    else:
        lines.append("点 **合并**：Hermes 核对版本、跑测试后合并；点 **退回**：它问你原因，再留言到 PR。")
        buttons = [button("✅ 合并", "primary_filled", "merge", ref), button("↩️ 退回", "default", "return", ref)]
    elements = [{"tag": "markdown", "content": "\n".join(lines)}]
    if buttons:
        elements.append({"tag": "column_set", "flex_mode": "none", "horizontal_spacing": "8px",
                         "columns": [{"tag": "column", "width": "auto", "elements": [b]} for b in buttons]})
    return {"schema": "2.0",
            "header": {"title": {"tag": "plain_text", "content": f"🔀 待你决定 · {ref}"},
                       "template": COLOR.get(row["suggestion"], "blue")},
            "body": {"elements": elements}}


def button(label, style, verb, ref):
    """点按钮时网关把 value 转成一条 `/card button {"merge_officer": verb, "ref": ref}` 交给 Hermes（merge-officer 技能认它）。"""
    return {"tag": "button", "text": {"tag": "plain_text", "content": label}, "type": style,
            "behaviors": [{"type": "callback", "value": {"merge_officer": verb, "ref": ref}}]}


def home_chat():
    from feishu_home import home_chat as hc           # 同一套：环境变量，没有再从 ~/.hermes/.env 只读这一项（#165）
    return hc()


def send_cards(rows, facts_by_key, chat=None):
    """scan 判出新的「PR × HEAD」后调用：覆盖范围里的仓库（mo.coverage_gap）每个发一张卡片。返回出错说明列表。"""
    rules = mo.load_rules()
    snap = mo.trusted_roster()                             # 这一轮只取一次名册
    probed = False
    sent = {(c["repo"], str(c["pr"]), c["head"]) for c in read_cards()["cards"]}
    errors = []
    for r in rows:
        key = (r["repo"], r["pr"], r["head_sha"])
        if mo.coverage_gap(rules, r["repo"], snap) or key in sent:
            continue
        if not probed:
            mo.netwait.gate("merge-cards", ("feishu",), limit=min(5, mo.netwait.wait_seconds()))
            probed = True
        chat = chat if chat is not None else home_chat()     # 有要发的才去找 chat_id
        if not chat.startswith("oc_"):
            errors.append("PR 卡片没发：没有私聊 chat_id")
            break
        f = facts_by_key.get(key, {})
        url = f"https://github.com/{r['repo']}/pull/{r['pr']}"
        try:
            mid = send(chat, "interactive", build_card(r, f, url), f"merge-card-{r['repo'].split('/')[-1]}-{r['pr']}-{r['head_sha'][:12]}")
        except SendError as e:
            errors.append(f"{card_ref(*key)} 卡片没发：{e}")
            continue
        card = {"message_id": mid, "repo": r["repo"], "pr": r["pr"], "head": r["head_sha"],
                "tier": r["tier"], "suggestion": r["suggestion"], "title": r["title"], "sent_at": mo.now()}
        if f:
            card["evidence_sha"] = mo.decision_evidence(f, mo.exception_reasons(f, rules))
        update_cards(lambda d: d["cards"].append(card))      # 发一张记一张；发消息不在锁里
    return errors


def find_card(ref):
    m = REF.match(ref.strip())
    if not m:
        raise Stop(f"看不懂「{ref}」（要写成 仓库#PR@版本，例如 digital-twin#68@1a2b3c4）", "引用飞书里的卡片{again}")
    name, pr, h = m.groups()
    pr = str(int(pr))                                       # 05 和 5 是同一个 PR（#260-P1-01 第 7 轮）
    hits = [c for c in read_cards()["cards"]
            if c["repo"].split("/")[-1] == name and str(c["pr"]) == pr and c["head"].startswith(h)]
    if not hits:
        raise Stop(f"没发过 {ref} 这张卡片（只认发过的卡片上的版本）", "引用飞书里最新的卡片{again}，或等下一张卡片")
    if len({c["head"] for c in hits}) > 1:
        raise Stop(f"{ref} 对得上不止一个版本", "引用卡片、写更长的版本号{again}")
    return hits[-1]


# ---------- 记录 ----------

def with_merge_lock(fn, *args):
    """卡片合并 / 退回也拿合并锁（审查 #260-P2-01、P2-02）：同一个 PR 不会被卡片和按策略合并同时发写请求，
    agreement.csv 也只在锁里改。等不到锁就什么都不做、请常浩过会儿再点：不再有「等不到就绕过锁直接写」。"""
    lock = MP.locked()
    try:
        lock.__enter__()
    except MP.Rejected:
        raise Stop("合并官正在巡视，或另一个合并正在跑（等了 3 分钟没等到）", "过几分钟{again}")
    try:
        return fn(*args)
    finally:
        lock.__exit__(None, None, None)


def _mark_owner(repo, pr, head, decision, f=None, rules=None):
    """调用方持合并锁。这个版本还没判定过（会话在合并官巡视之前就交出了）而且给了 f，就补一行判定。"""
    rows = mo.read_rows()
    key = (repo, str(pr), head)
    hit = [r for r in rows if (r["repo"], r["pr"], r["head_sha"]) == key]
    if not hit and f is not None:
        hit = [mo.new_row(f, rules, "live", mo.now())]
        rows += hit
        mo.append_facts([f])
    for r in hit:
        r["owner"], r["owner_at"] = decision, mo.now()
    mo.write_rows(rows)


# ---------- 执行 ----------

def gh_read(args, what, missing=None, retry=True, timeout=None, no_plan=None):
    """只读的 gh 调用：网络瞬断、GitHub 5xx、gh 一时取不到登录（mo.retryable）时按 DT_GH_RETRY_WAITS 等几秒再试（默认 3 秒、
    5 秒各一次），别的错误不重试；最后还是失败就按原因类别变成 Stop。missing：GitHub 回 404 时改抛这个（不当成「找不到 PR」）；
    no_plan：GitHub 说这个仓库的套餐没有这项功能时改抛这个（PLAN_ERR）。合并、留言这类写操作不走这里。
    retry=False：只读一次，不等不重试；timeout：这一次最多等几秒（交出时顺带核对别的 PR 用，#509）。"""
    waits = mo.retry_waits() if retry else []
    for tried, wait in enumerate([*waits, None]):
        try:
            return mo.gh_json(args, what) if timeout is None else mo.gh_json(args, what, timeout=timeout)
        except mo.GhError as e:
            text = str(e).split("：", 1)[-1]              # 去掉 gh_json 加的「做什么：」前缀，只留原文
            if missing is not None and re.search(r"HTTP 404", text):
                raise missing
            if no_plan is not None and PLAN_ERR.search(text):
                raise no_plan
            if wait is None or not mo.retryable(text):
                raise gh_stop(text, tried)
            time.sleep(wait)


def git(cwd, *args, timeout=120):
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Stop(f"git {args[0]} 超过 {timeout} 秒没做完", "隔几分钟{again}", soon=True)
    if r.returncode != 0:
        said = (r.stderr or r.stdout).strip()
        last = (said.splitlines() or ["未知"])[-1]
        if NET_ERR.search(said):
            raise gh_stop(next(l for l in said.splitlines() if NET_ERR.search(l)))
        if GIT_LOCK.search(said):
            raise Stop(f"git {args[0]} 撞上另一个 git 在写同一个仓库（{clip(last)}）", "隔一分钟{again}", soon=True)
        raise Stop(f"git {args[0]} 出错（{clip(last)}）", "在电脑上交给 Claude 会话看")
    return r.stdout.strip()


def git_fetch(path, *refs):
    """git fetch：断网、撞锁这类隔一会儿会好的，按 retry_waits() 再试（#537）；别的错误不重试。"""
    for wait in [*mo.retry_waits(), None]:
        try:
            return git(path, "fetch", "-q", "origin", *refs)
        except Stop as e:
            if wait is None or not e.soon:
                raise
            time.sleep(wait)


def coverage(rules, repo, snap=None):
    """同 mo.coverage_gap，但「这次没读到 GitHub 上的名册」不算不在覆盖里（#537）：抛 Stop，隔一会儿再来，不去找常浩。"""
    snap = snap or mo.trusted_roster()
    if isinstance(snap[1], mo.Unreachable):
        raise roster_stop(snap[1])
    return mo.coverage_gap(rules, repo, snap)


def roster_stop(why):
    """没读到 GitHub 上的名册：说清是没读到，不是这个仓库不归执行器管。"""
    kind = gh_stop(why)
    stop = Stop(f"{clip(why, 300)}（只是这次没读到，不是这个仓库不归执行器管）", kind.todo, soon=kind.soon)
    stop.step = "读项目名册"
    return stop


def roster_growth(repo, f, rules):
    """#489 审查 P1-01：名册是合并执行器覆盖范围和执行配置的来源。覆盖有任何增减（新增、冻结转活跃、冻结、删除、改仓库）、
    改了覆盖中项目的执行配置（github、category、path、main、required_checks，见 mo.EXEC_FIELDS）、重复登记出现或消失的名册 PR 不按策略合并，
    由常浩回一次「合并」；只改说明、删排除名单里本来不覆盖的项目，照常（判定在 mo.roster_changes）。
    名册仓库按名册目录的 git 远端认，基线和新版的名册从 GitHub 接口读（mo.roster_on_github），不检出、不运行；
    认不出、读不到都按例外办。返回例外理由列表。"""
    src, rel, why = mo.roster_source()
    if why:
        return [f"{why}，确认不了这个 PR 会不会改合并执行器的覆盖范围"]
    if src.lower() != repo.lower() or rel not in f["paths"]:
        return []
    try:
        before, after = (json.loads(mo.roster_on_github(src, rel, sha))["projects"] for sha in (f["base_sha"], f["head_sha"]))
    except (mo.GhError, ValueError, KeyError, TypeError) as e:
        if isinstance(e, mo.GhError) and mo.unread(str(e)):    # 只是没读到：不当成例外去找常浩（#537）
            raise gh_stop(str(e).split("：", 1)[-1])
        return [f"改了项目名册，核对不了它会不会改合并执行器的覆盖范围（{str(e)[-120:] or type(e).__name__}）"]
    return [f"改了项目名册，{x}" for x in mo.roster_changes(rules, before, after)]


def roster_entry(ref):
    """按完整名或唯一的短名在名册里找项目（mo.resolve_repo，#490 审查 P2-01）：同短名几个仓库时要写完整名。"""
    hit, why = mo.resolve_repo(json.loads(mo.ROSTER.read_text(encoding="utf-8"))["projects"], ref)
    if not hit:
        raise Stop(why, "在电脑上交给 Claude 会话登记名册" if why.startswith("名册里没有") else "交出时写完整仓库名，例如 owner/repo#PR")
    return hit


def project_of(ref):
    p = roster_entry(ref)
    return Path(p["path"]).expanduser(), p.get("main") or "main"


def require_ci_passed(p):
    """statusCheckRollup（只含当前 HEAD 的检查）全部通过才往下走，否则停下并说明哪项在跑、哪项没过。
    这里 SKIPPED、NEUTRAL 不阻断；分支保护要求的那几项必须 SUCCESS，另由 require_protected_checks 核（#492）。"""
    at("跑测试")
    checks = p.get("statusCheckRollup") or []
    if not checks:
        raise Stop("这个版本没有任何 CI 检查结果（刚推的要等一两分钟；一直没有就是 CI 没被触发）", "刚推的等一两分钟{again}；一直没有，在电脑上交给 Claude 会话看 CI 为什么没跑",
                   soon=True)
    failed, waiting = [], []
    for c in checks:
        name = c.get("name") or c.get("context") or "?"
        status = str(c.get("status") or "").upper()
        result = str(c.get("conclusion") or c.get("state") or "").upper()
        if (status and status != "COMPLETED") or result in CHECK_WAIT or not result:
            waiting.append(name)
        elif result not in CHECK_OK:
            failed.append(f"{name}（{result}）")
    if failed:
        raise Stop("CI 没过：" + "、".join(failed), "交回开这个 PR 的会话修，修好{next}")
    if waiting:
        raise Stop("CI 还在跑：" + "、".join(waiting), "等 CI 跑完{again}", soon=True)


def require_change_list(p, repo):
    """改动清单核对（agent-kit#210）：有代码或测试改动的 PR，正文要有脚本生成、对应当前版本、结论可以合并的改动清单
    （没有测试保护的大改先补测试；删改原有测试这类改变已有行为的项由另一家模型审过）。判定在 agent-kit 的
    git-hooks/change-guard.mjs（merge-check），这里只转交、照它的结论停：它在本机仓库目录里按 PR 的基线和当前版本
    重算一遍，正文写的结论只用来核对版本。核对跑不成（没装、node 找不到、超时）也停：宁可这次不合，不在核对缺席时放行。"""
    at("核对改动清单")
    path, _ = project_of(repo)
    data = json.dumps({"repo": repo, "number": p.get("number"), "body": p.get("body") or "", "headRefOid": p.get("headRefOid"),
                       "baseRefOid": p.get("baseRefOid"), "baseRefName": p.get("baseRefName"),
                       "files": [f.get("path", "") for f in p.get("files") or []], "changedFiles": p.get("changedFiles")})
    try:
        r = subprocess.run([NODE, str(CHANGE_GUARD), "merge-check", "--dir", str(path)], input=data, capture_output=True,
                           text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        raise Stop(f"改动清单的核对没跑成（{clip(str(e))}）",
                   "在电脑上交给 Claude 会话：确认本机装好了 agent-kit（node tools/install.mjs --apply），之后{again}")
    if r.returncode == 1:
        raise Stop(f"PR 的改动清单不满足合并条件：{clip(r.stdout.strip(), 300)}",
                   "交回开这个 PR 的会话照这句话补齐改动清单，补好后{again}")
    if r.returncode != 0:
        raise Stop(f"改动清单的核对没跑成（退出码 {r.returncode}：{clip(r.stderr.strip() or r.stdout.strip())}）",
                   "在电脑上交给 Claude 会话：确认本机装好了 agent-kit（node tools/install.mjs --apply），之后{again}")


def read_pr(repo, pr, what):
    """读 PR 状态。GitHub 的可合并状态是有人问了才算的，头一次常回 UNKNOWN：等几秒再读，算完为止（#537）。"""
    for wait in [*mo.retry_waits(), None]:
        p = gh_read(["pr", "view", str(pr), "--repo", repo, "--json", VIEW_FIELDS], what)
        if wait is None or p.get("state") != "OPEN" or p.get("mergeStateStatus") != "UNKNOWN":
            return p
        time.sleep(wait)


def check_pr(card, rules, main, ci=False, change_list=True, protected=True):
    at("取 PR 状态")
    p = read_pr(card["repo"], card["pr"], f"{card['repo']}#{card['pr']} 取状态")
    at("核对版本")
    if p.get("state") != "OPEN":
        raise Stop(f"PR 已经是 {p.get('state')}", "不用再合，这张卡片可以不管了")
    if p.get("headRefOid") != card["head"]:
        raise Stop(f"PR 在卡片之后又有提交（现在是 {str(p.get('headRefOid'))[:7]}）", "等新卡片再决定")
    if p.get("baseRefName") != main:
        raise Stop(f"PR 不是合进 {main}（是 {p.get('baseRefName')}）", "在电脑上交给 Claude 会话看")
    if p.get("isDraft"):
        raise Stop("PR 还是草稿", "等开 PR 的会话转成正式 PR，之后{next}")
    if change_list:
        require_change_list(p, card["repo"])
        at("核对版本")
    tier = mo.tier_of(card["repo"], sorted(f.get("path", "") for f in p.get("files") or []), rules)
    if tier == "L3" or card.get("tier") == "L3":      # 卡片上的档是连改名前的旧路径一起判的，这里只看得到新路径（#539 审查 P3-02）
        raise Stop("改动碰了敏感路径（L3），飞书里不合并", "在电脑上交给 Claude 会话处理")
    state = p.get("mergeStateStatus")
    if p.get("mergeable") == "CONFLICTING" or state == "DIRTY":
        raise Stop("和主分支有冲突", "在电脑上交给开这个 PR 的会话变基、解掉冲突（登记表 DECIDED.md 冲突的不变基，把主分支合进来、两边的行都留），推上去后{next}")
    if state == "BEHIND":
        raise Stop("落后主分支", "在电脑上交给开这个 PR 的会话变基，推上去后{next}")
    if ci:
        require_ci_passed(p)                          # CI 没过或在跑时 GitHub 报 UNSTABLE，先说清楚是 CI
        if protected:
            require_protected_checks(p, card["repo"], main)
        at("核对版本")
    if state != "CLEAN":
        raise Stop(f"GitHub 现在的合并状态是 {state}，不是 CLEAN", "隔几分钟{again}，还不行就在电脑上看",
                   soon=state in (None, "UNKNOWN", "UNSTABLE"))       # 还没算完，或检查刚跑完、状态没跟上
    return p


def sync_main(path, main):
    branch = git(path, "branch", "--show-current")
    if branch != main:
        return f"主目录没拉齐：检出的是 {branch or '游离 HEAD'}，不是 {main}"
    if git(path, "status", "--porcelain"):
        return "主目录没拉齐：有未提交的改动，没动它"
    try:
        git(path, "pull", "-q", "--ff-only")
    except Stop as e:
        return f"主目录没拉齐：{e}"
    return f"主目录已拉齐到 {git(path, 'rev-parse', '--short', 'HEAD')}"


def custody_token(repo):
    """托管合并凭据（#132）：按完整仓库名从钥匙串取合并执行器的专用令牌。没登记的仓库不读钥匙串；读不到、为空都停。"""
    if repo not in CUSTODY_CRED:
        raise Stop(f"{repo} 没有托管合并凭据（只登记了 {'、'.join(CUSTODY_CRED)}）", "托管合并只做登记过的沙盒仓库，交给常浩决定")
    service, account = CUSTODY_CRED[repo]
    try:
        r = subprocess.run([SECURITY, "find-generic-password", "-s", service, "-a", account, "-w"],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        raise Stop(f"读不了钥匙串（{type(e).__name__}）", "在电脑上检查钥匙串")
    token = (r.stdout or "").strip()
    if r.returncode != 0 or not token:
        raise Stop(f"钥匙串里没有合并执行器令牌（{service} / {account}）",
                   "常浩按 docs/DT-ORC/migration/2026-11-10-合并隔离实测.md 重新生成并存入钥匙串")
    return token


def custody_env(token, config_dir):
    """托管合并子进程的最小环境：不继承宿主的 GH_* / GITHUB_* 等变量，只带网络要用的代理与证书设置；
    主机固定 github.com，凭据只有 GH_TOKEN，配置目录是空的临时目录（读不到本机 gh 登录），不交互、不调试输出。"""
    env = {k: os.environ[k] for k in CUSTODY_PASS if k in os.environ}
    env.update(PATH=CUSTODY_PATH, GH_HOST="github.com", GH_TOKEN=token, GH_CONFIG_DIR=str(config_dir),
               GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", NO_COLOR="1")
    return env


def _gh_write(cmd, env, secret=None):
    """发一次 gh 写命令（不重试：没收到回应也可能已经执行，以回读为准），返回结构化结果；输出里出现令牌就打码。"""
    res = {"returncode": None, "timed_out": False, "launched": True, "why": "", "detail": "", "stdout": ""}
    try:
        mr = subprocess.run(cmd, capture_output=True, text=True, timeout=mo.TIMEOUT, env=env)
        res["returncode"], res["stdout"] = mr.returncode, mr.stdout or ""
        res["detail"] = (mr.stderr or mr.stdout or "").strip()      # 完整报错，分类用；why 只给人看
        res["why"] = (res["detail"].splitlines() or ["没有输出"])[-1]
    except subprocess.TimeoutExpired:
        res["timed_out"] = True
        res["why"] = f"超过 {mo.TIMEOUT} 秒没回应（timeout）"
    except OSError as e:                              # gh 没起来（卸载、链接失效、没执行权限）：一个请求都没发出去
        res["launched"] = False
        res["why"] = f"gh 跑不起来（{type(e).__name__}）"
    if secret:
        for k in ("why", "detail", "stdout"):
            res[k] = res[k].replace(secret, "***")
    return res


REQ_TIMEOUT = float(os.environ.get("DT_MERGE_REQ_TIMEOUT") or mo.TIMEOUT)     # 按策略合并、开撤回 PR 的请求最多活几秒
PGREP = os.environ.get("DT_PGREP", "pgrep")
PS = os.environ.get("DT_PS", "ps")
# 看门进程（#260-P1-01）：请求的硬期限不能靠发起它的进程。发起方被杀掉之后，子进程不会跟着死；所以 gh 由这个独立的
# 小进程起，它自己计时，到点杀掉 gh 再退出（退出码 124），和发起方死活无关。gh 起不来退出码 127。
# 收到 TERM / HUP / INT 时先杀 gh 再退；被 KILL 掉拦不住，那种情况巡视时查进程表（live_requests）会看到，告诉常浩，脚本不去停它。
WATCHDOG = r"""
import signal, subprocess, sys
try:
    p = subprocess.Popen(sys.argv[2:])
except OSError as e:
    sys.stderr.write(type(e).__name__)
    sys.exit(127)
def stop(*_):
    p.kill()
    sys.exit(143)
for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
    signal.signal(s, stop)
try:
    sys.exit(p.wait(timeout=float(sys.argv[1])))
except subprocess.TimeoutExpired:
    p.kill()
    p.wait()
    sys.exit(124)
"""


def _gh_start(cmd, env=None):
    """经看门进程起一个 gh 写命令，不等它（按策略合并用：在开关锁里起，出了锁再等）。看门进程自成一个进程组，
    期限是 REQ_TIMEOUT 秒。连看门进程都起不来就返回那个 OSError。"""
    try:
        return subprocess.Popen([sys.executable, "-c", WATCHDOG, f"{REQ_TIMEOUT:g}", *cmd], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env, start_new_session=True)
    except OSError as e:
        return e


def _gh_finish(proc):
    """等 _gh_start 起的请求，结果的样子同 _gh_write（不重试），多一项 ended：这个请求怎么结束的（写进账本）。
    返回时请求的进程一定已经不在了：正常退出、看门进程到点杀掉，或者看门进程自己也没按期收场时这里连组杀掉。"""
    res = {"returncode": None, "timed_out": False, "launched": True, "why": "", "detail": "", "stdout": ""}
    if isinstance(proc, OSError):                     # 一个请求都没发出去
        res.update(launched=False, why=f"gh 跑不起来（{type(proc).__name__}）", ended={"how": "没起来"})
        return res
    try:
        out, err = proc.communicate(timeout=REQ_TIMEOUT + 5)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        res.update(timed_out=True, why=f"超过 {REQ_TIMEOUT:g} 秒没回应（timeout）", ended={"how": "连组杀掉", "exit": proc.returncode})
        return res
    if proc.returncode == 127:                        # 看门进程起来了，gh 没起来：一个请求都没发出去
        res.update(launched=False, why=f"gh 跑不起来（{clip(err) or '没有输出'}）", ended={"how": "没起来", "exit": 127})
    elif proc.returncode == 124:
        res.update(timed_out=True, why=f"超过 {REQ_TIMEOUT:g} 秒没回应（timeout）", ended={"how": "到期杀掉", "exit": 124})
    else:
        res["returncode"], res["stdout"] = proc.returncode, out or ""
        res["detail"] = (err or out or "").strip()
        res["why"] = (res["detail"].splitlines() or ["没有输出"])[-1]
        res["ended"] = {"how": "自己退出", "exit": proc.returncode}
    return res


def live_requests(grep, *needles, deadline=None):
    """本机进程表里还活着、完整命令行同时含 needles 的进程号（看门进程和它起的 gh 的命令行里都带着请求的地址和参数）。
    grep：不含正则特殊字符的片段，交给 pgrep -f 粗筛；筛出来的逐个用 ps 读完整命令行再核对（一次只读一个进程，
    命令行里有换行也不会认错行）。只用来看，不停任何进程（#260-P2-14）。deadline：time.monotonic() 的截止时间，
    每一步最多等到它（#509），到了还没查完按「查不了」返回 None。
    查不了返回 None，调用方按「证明不了请求的进程已经不在」处理，不能当成没有：pgrep 跑不了；或者 pgrep 筛出了一个
    进程、ps 却读不出它的命令行，而它又不是「确实已经没了」（#260-P1-01：ps 失败不等于没有这个进程）。"""
    def wait():
        left = 30 if deadline is None else min(30, deadline - time.monotonic())
        if left <= 0:
            raise subprocess.TimeoutExpired(PGREP, 0)
        return left

    try:
        r = subprocess.run([PGREP, "-f", grep], capture_output=True, text=True, timeout=wait())
        if r.returncode not in (0, 1):                # 1 是一个都没筛到
            return None
        out = []
        for pid in map(int, r.stdout.split()):
            if pid == os.getpid():
                continue
            c = subprocess.run([PS, "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=wait())
            if c.returncode != 0 or not c.stdout.strip():
                try:
                    os.kill(pid, 0)                   # 信号 0 只探测，不影响进程
                except ProcessLookupError:
                    continue                          # 筛出来之后它自己退出了
                return None                           # 进程还在（或探测不了），命令行却读不出：不能当它不是
            if all(n in c.stdout for n in needles):
                out.append(pid)
        return out
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _merge_verdict(res, reply, detail, after, head):
    """REST 合并接口（PUT pulls/{n}/merge，sha 绑定 HEAD）的结果判定，托管合并和按策略合并共用：
    merged  接口回执说本次合上了并给了合并提交号，回读已合并、HEAD 对得上、合并提交号一致；
    failed  请求没发出去，或 GitHub 明确拒绝且回读 PR 仍开着；GitHub 回了 4xx 状态码（「(HTTP 4xx)」）而回读失败的
            也算：服务端已经答复不处理这次请求，回读读不到改变不了这一点（不然限流时回读跟着失败，PR 会一直挂成结果不明）；
    unsure  其余一切：超时、断网、没归类的报错、已被别处合上、HEAD 对不上、回读失败。只做只读对账，不重发。
    「PR 现在是已合并」本身不是证据：gh pr merge 对已经被别人合上的 PR 也返回 0。"""
    if not res["launched"]:
        return "failed"
    state = (after or {}).get("state")
    commit = ((after or {}).get("mergeCommit") or {}).get("oid")
    rejected = res["returncode"] not in (None, 0) and REJECTED.search(detail) and not NET_ERR.search(detail)  # 网络错误优先
    if after is None and rejected and HTTP_4XX.search(detail):
        return "failed"
    if after is None or after.get("headRefOid") != head:
        return "unsure"
    if res["returncode"] == 0 and reply.get("merged") is True and reply.get("sha") and state == "MERGED" and commit == reply["sha"]:
        return "merged"
    if rejected and state == "OPEN":                  # 只有 GitHub 明确拒绝、PR 仍开着才算确定没合
        return "failed"
    return "unsure"


def squash_title(p):
    """squash 提交的标题：PR 现在的标题加（#号）。不写的话，仓库设置 COMMIT_OR_PR_TITLE 会在「只有一个提交」时拿那个提交的
    标题（并入主分支的提交不算在内），PR 中途改了范围和标题，main 上留的还是第一版的说法（#537，trainee-hub L-27）。
    说明仍按仓库设置取各提交的说明，里面有署名和「同类」那几行。没有标题返回空串，照旧由 GitHub 定。"""
    title = " ".join(str(p.get("title") or "").split())
    return f"{title} (#{p.get('number')})" if title and p.get("number") else ""


def run_owner_merge(card, title=""):
    """卡片合并（B 档，常浩本人点的）：用本机 gh 登录。托管合并不能走这里，用 run_custody_merge。"""
    cmd = [mo.GH, "pr", "merge", str(card["pr"]), "--repo", card["repo"], "--squash", "--match-head-commit", card["head"],
           *(["--subject", title] if title else [])]
    res = _gh_finish(_gh_start(cmd))                        # 经看门进程发：发起方被杀掉，请求也到点收场（#284）
    res.pop("stdout"), res.pop("detail"), res.pop("ended")
    return {**res, "identity": "owner"}


def _json_dict(text):
    try:
        d = json.loads(text)
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def run_custody_merge(card):
    """托管合并（#136 调用）：凭据在函数里强制取，调用方选不了身份；取不到就停，不发任何写命令、不退回本机 gh 登录。
    走 REST 合并接口（PUT pulls/{n}/merge，sha 绑定 HEAD），以接口返回的「本次已合并 + 合并提交号」为成功证据——
    gh pr merge 对已经被别人合上的 PR 也返回 0，不能当本次合并的证据。写和回读用同一个受控环境。status：
    merged（接口说本次合上了、回读已合并、HEAD 对得上、合并提交号一致）；
    failed（GitHub 明确拒绝且回读仍开着；合并请求自己收到「(HTTP 4xx)」而回读失败或不是对象，也算——服务端已答复不处理
    这次请求，#260-P2-16；或 gh 没起来、请求没发出去）；
    unsure（其余一切：超时、网络中断、没归类的报错、已被别人合上、HEAD 对不上、没有状态码时的回读失败或不是对象）——
    只做只读对账，不重发合并。判定见 _merge_verdict，和按策略合并共用。"""
    token = custody_token(card["repo"])
    out = {"identity": "custody", "repo": card["repo"], "pr": card["pr"], "head": card["head"], "merge_commit": None}
    cmd = [mo.GH, "api", "-X", "PUT", f"repos/{card['repo']}/pulls/{card['pr']}/merge",
           "-f", "merge_method=squash", "-f", f"sha={card['head']}"]
    with tempfile.TemporaryDirectory(prefix="dt-custody-gh-") as cfg:
        env = custody_env(token, cfg)
        res = _gh_write(cmd, env, token)
        try:
            r = subprocess.run([mo.GH, "pr", "view", str(card["pr"]), "--repo", card["repo"], "--json",
                                "state,mergeCommit,headRefOid"], capture_output=True, text=True, timeout=mo.TIMEOUT, env=env)
            after = _json_dict(r.stdout) if r.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            after = None
    reply = _json_dict(res.pop("stdout")) or {}
    detail = res.pop("detail")
    out.update(res)
    out["merge_commit"] = ((after or {}).get("mergeCommit") or {}).get("oid") if res["launched"] else None
    out["status"] = _merge_verdict(res, reply, detail, after, card["head"])
    return out


GIT = "git"
GIT_URL = "https://github.com/{repo}.git"      # 测试换成本地裸仓库
REVERT_BRANCH = "custody-revert/{decision}"


def _git_env(env, home):
    """托管回退里 git 的环境：在合并执行器最小环境上再隔离本机 git 配置（不读 ~/.gitconfig、系统配置和钥匙串助手），
    凭据只经 gh 的 git-credential 从 GH_TOKEN 取，不进命令行参数、不写进仓库配置；不交互。"""
    return {**env, "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/usr/bin/false"}


def same_repo(p, repo):
    """PR 的来源分支就在目标仓库本身（不是从 fork 用同名分支开过来的，#133 定向复核 P1-01）。
    p 要带 gh 的 isCrossRepository、headRepository、headRepositoryOwner 字段。"""
    owner, _, name = repo.partition("/")
    return (p.get("isCrossRepository") is False
            and str((p.get("headRepositoryOwner") or {}).get("login") or "").lower() == owner.lower()
            and str((p.get("headRepository") or {}).get("name") or "").lower() == name.lower())


REVERT_PR_FIELDS = "number,url,headRefOid,state,baseRefName,isCrossRepository,headRepository,headRepositoryOwner"


def run_custody_revert(repo, merge_commit, decision, title, on_head=None):
    """托管合并被常浩推翻后开 revert PR（#133，规格 §3.6「已回退」）：只开 PR、不合并（revert PR 的合并仍由常浩点卡片，B 档）。
    凭据同 run_custody_merge：函数里从钥匙串取合并执行器令牌，最小环境，不退回本机 gh 登录。
    步骤：查令牌对应的账号（提交署名用它的 noreply 邮箱）→ 浅克隆 → 核对合并提交在 main 上 → 从 main 开分支
    custody-revert/<决定号> → git revert（合并提交有两个父提交时 -m 1）→ on_head(本地撤销提交号) → 推分支 → gh pr create → 回读 PR。
    on_head 由调用方在推送之前把完整提交号落盘（#133 定向复核 P1-01）：中断后只认 HEAD 正好是这个提交号、来源就是目标仓库的 PR；
    on_head 抛异常就停在推送之前（failed），所以「没记下提交号」一定等于「没推过」。
    返回 {"status": opened | failed | unsure, "why", "pr", "url", "head", "branch"}：
    failed＝确定没在 GitHub 上留下东西（推之前就停了）；unsure＝推了分支或建 PR 之后没拿到确定结果，要人工看；
    revert 有冲突就是 failed（转常浩处理，不自动解决冲突）。"""
    token = custody_token(repo)
    branch = REVERT_BRANCH.format(decision=decision)
    out = {"status": "failed", "why": "", "pr": None, "url": None, "head": None, "branch": branch, "repo": repo}
    with tempfile.TemporaryDirectory(prefix="dt-custody-gh-") as cfg, tempfile.TemporaryDirectory(prefix="dt-custody-revert-") as work:
        env = custody_env(token, cfg)
        genv = _git_env(env, work)
        cred = ["-c", "credential.helper=", "-c", f"credential.helper=!{mo.GH} auth git-credential"]

        def run(cmd, e, cwd=None):
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=mo.TIMEOUT, env=e, cwd=cwd)
                return r.returncode, (r.stdout or "").replace(token, "***"), (r.stderr or "").replace(token, "***")
            except (OSError, subprocess.SubprocessError) as x:
                return None, "", type(x).__name__

        def stop(why, status="failed"):
            out.update(status=status, why=why)
            return out

        code, so, se = run([mo.GH, "api", "user", "--jq", ".login + \" \" + (.id|tostring)"], env)
        if code != 0 or len(so.split()) != 2:
            return stop(f"查不到合并执行器令牌对应的账号（{clip(se.strip() or so.strip() or '没有输出', 100)}）")
        login, uid = so.split()
        ident = ["-c", f"user.name={login}", "-c", f"user.email={uid}+{login}@users.noreply.github.com"]
        dest = str(Path(work) / "repo")
        code, _, se = run([GIT, *cred, "clone", "--quiet", "--no-tags", "--branch", "main", GIT_URL.format(repo=repo), dest], genv)
        if code != 0:
            return stop(f"克隆 {repo} 失败（{clip(se.strip(), 100)}）")
        code, _, _ = run([GIT, "merge-base", "--is-ancestor", merge_commit, "origin/main"], genv, dest)
        if code != 0:
            return stop(f"合并提交 {merge_commit[:7]} 不在 main 上，不能回退")
        code, so, _ = run([GIT, "rev-list", "--parents", "-n", "1", merge_commit], genv, dest)
        parents = so.split()[1:]
        mainline = ["-m", "1"] if len(parents) > 1 else []
        code, _, se = run([GIT, "checkout", "--quiet", "-b", branch, "origin/main"], genv, dest)
        if code != 0:
            return stop(f"开分支失败（{clip(se.strip(), 100)}）")
        code, _, se = run([GIT, *ident, "revert", "--no-edit", *mainline, merge_commit], genv, dest)
        if code != 0:
            run([GIT, "revert", "--abort"], genv, dest)
            return stop(f"git revert 有冲突或失败，没推任何东西（{clip(se.strip(), 100)}）")
        code, head, _ = run([GIT, "rev-parse", "HEAD"], genv, dest)
        out["head"] = head.strip()
        if code != 0 or not re.fullmatch(r"[0-9a-f]{40}", out["head"]):
            return stop("取不到撤销提交号，没推任何东西")
        if on_head:
            try:
                on_head(out["head"])
            except Exception as x:  # noqa: BLE001  记不下就不推：中断后要靠它认领
                return stop(f"记不下撤销提交号，没推任何东西（{type(x).__name__}）")
        code, _, se = run([GIT, *cred, "push", "--quiet", "origin", f"HEAD:refs/heads/{branch}"], genv, dest)
        if code != 0:
            return stop(f"推分支 {branch} 没拿到确定结果，要到 GitHub 上看（{clip(se.strip(), 100)}）", "unsure")
        body = (f"托管决定 {decision} 被常浩推翻，回退合并提交 {merge_commit}。\n\n"
                "本 PR 由合并执行器开出；合并仍由常浩在飞书卡片上点（B 档），托管不会自己合它。")
        run([mo.GH, "pr", "create", "--repo", repo, "--base", "main", "--head", branch, "--title", title, "--body", body], env)
        code, so, _ = run([mo.GH, "pr", "view", branch, "--repo", repo, "--json", REVERT_PR_FIELDS], env)
        got = _json_dict(so) if code == 0 else None
        if (not got or got.get("headRefOid") != out["head"] or got.get("state") != "OPEN" or got.get("baseRefName") != "main"
                or not same_repo(got, repo)):
            return stop(f"分支已推（{branch}），但回读不到对得上的 revert PR，要到 GitHub 上看", "unsure")
        out.update(status="opened", pr=got["number"], url=got["url"])
    return out


def unproven_checks(p, names):
    """names 里哪些检查在当前 HEAD 上没有真正跑成功：没跑写「没跑」，跑了但不是 SUCCESS（跳过、中立、失败、还在跑）写结论。
    同名的几次运行（重跑、矩阵）要全部 SUCCESS。返回「名字（原因）」列表，空列表才算都成功。"""
    got = {}
    for c in p.get("statusCheckRollup") or []:
        got.setdefault(c.get("name") or c.get("context"), []).append(
            (str(c.get("status") or "COMPLETED").upper(), str(c.get("conclusion") or c.get("state") or "").upper()))
    out = []
    for n in names:
        runs = got.get(n)
        if not runs:
            out.append(f"{n}（没跑）")
        else:
            bad = sorted({r or s for s, r in runs if s != "COMPLETED" or r != "SUCCESS"})
            if bad:
                out.append(f"{n}（{'、'.join(bad)}）")
    return out


class _NoProtection(Exception):
    pass


class _NoPlan(Exception):
    """GitHub 说这个仓库的套餐没有分支保护、规则集这项功能（PLAN_ERR）。"""


class Need(dict):
    """{检查名: 要求由哪些应用发的集合}；where：这些要求是哪来的，报错时说给人听。"""
    where = "分支保护要求的检查"


def _required_app(value, name):
    """要求里指定的应用号（经典分支保护的 app_id、规则集的 integration_id）。没指定（空或 -1）返回 None；认不出就停。"""
    if value is None or value == -1:
        return None
    if type(value) is not int or value <= 0:
        raise Stop(f"必须通过的检查「{name}」指定的应用认不出（{clip(value)}），核对不了", "在电脑上交给 Claude 会话看分支保护和规则集设置")
    return value


def required_checks(repo, branch):
    """合进 branch 必须通过的检查（#492）：经典分支保护的 required_status_checks，加上对这个分支生效的规则集
    （rules/branches，含组织级）里 required_status_checks 规则的检查，两边合在一起。返回 {检查名: 要求由哪些应用发的集合}，
    没指定应用的是空集合；两边对同名检查指定了不同应用的，都要（#499）。一项都没有就停：不知道哪几项是必须跑的，
    就没有「测试真的跑过」的证据。规则集要求特定工作流（workflows 规则）的，执行器核对不了，也停。读取走 gh_read（网络瞬断重试）。
    免费账号的私有仓库没有这两项功能（#537，常浩 2027-01-02 定）：GitHub 明说没有、仓库也确实是私有的，改用项目名册登记的
    required_checks，条件一样严（检查名加发它的应用都要对）；没登记就停。别的 403 照旧按权限不足停。"""
    need, no_plan = Need(), False

    def add(name, app=None):
        need.setdefault(name, set()).update({_required_app(app, name)} - {None})

    try:
        d = gh_read(["api", f"repos/{repo}/branches/{branch}/protection/required_status_checks"], "读分支保护要求的检查",
                    missing=_NoProtection(), no_plan=_NoPlan())
        for c in d.get("checks") or []:
            if c.get("context"):
                add(c["context"], c.get("app_id"))
        for name in d.get("contexts") or []:
            add(name)
    except _NoProtection:
        pass                                               # 没开经典分支保护：看规则集
    except _NoPlan:
        no_plan = True
    try:
        rules = gh_read(["api", f"repos/{repo}/rules/branches/{branch}"], "读规则集", no_plan=_NoPlan())
    except _NoPlan:
        no_plan, rules = True, []
    if not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules):   # 结构不对不当成没有规则集（#498 审查 P2-02）
        raise Stop("读规则集：返回的不是规则列表，核对不了必须通过的检查", "隔几分钟{again}，还不行就在电脑上交给 Claude 会话看")
    for r in rules:
        if r.get("type") == "required_status_checks":
            checks = (r.get("parameters") or {}).get("required_status_checks") if isinstance(r.get("parameters"), dict) else None
            if (not isinstance(checks, list) or not checks
                    or not all(isinstance(c, dict) and isinstance(c.get("context"), str) and c["context"] for c in checks)):
                raise Stop("读规则集：必须通过的检查那条规则结构不对（没有检查名），核对不了", "在电脑上交给 Claude 会话看规则集设置")
            for c in checks:
                add(c["context"], c.get("integration_id"))
        elif r.get("type") == "workflows":
            raise Stop(f"{branch} 的规则集要求特定工作流通过，合并执行器核对不了这种要求",
                       "在电脑上交给 Claude 会话：改成要求检查名（分支保护或规则集的 required_status_checks），或请常浩回「合并」")
    if no_plan:
        need.where = "项目名册登记的必过检查"
        for c in registered_checks(repo):
            add(c["context"], c["app_id"])
    if not need:
        raise Stop(f"{branch} 没开分支保护、规则集也没要求必须通过的检查，不知道哪几项检查必须真的跑过",
                   "在电脑上交给 Claude 会话给这个仓库的 main 开分支保护、要求 CI 检查")
    return need


def registered_checks(repo):
    """GitHub 不提供分支保护的私有仓库，名册里登记的必过检查（mo.roster_checks）。仓库其实不是私有的、没登记、写法不对都停。"""
    d = gh_read(["api", f"repos/{repo}"], "看仓库是不是私有的")
    if not isinstance(d, dict) or d.get("private") is not True:
        raise Stop("GitHub 说这个仓库用不了分支保护，可它又不是私有仓库，对不上", "在电脑上交给 Claude 会话看")
    checks, why = mo.roster_checks(repo)
    if isinstance(why, mo.Unreachable):
        raise roster_stop(why)
    if not checks:
        raise Stop(f"免费账号的私有仓库没有分支保护，{why}，不知道哪几项检查必须真的跑过",
                   "在电脑上交给 Claude 会话：在 digital-twin 的 projects.json 给它登记 required_checks（检查名和发它的应用号），"
                   "那个名册 PR 要常浩回「合并」")
    return checks


def unproven_apps(repo, head, name, apps):
    """要求由 apps 发的检查 name，在 head 上有没有每个应用自己发的、真的 SUCCESS 的运行（#499）。statusCheckRollup 不带应用，
    另读 check-runs（GitHub 默认只给重跑后最近的，同一应用仍可能有几次，要全部 SUCCESS）。读不到、结构不对、一页装不下都停，不退回只按名字认。
    提交状态（commit status）在这个接口里没有，指定了应用又只有提交状态的按没有算。返回「名字（原因）」列表。"""
    what = f"读检查「{name}」是哪个应用发的"
    d = gh_read(["api", f"repos/{repo}/commits/{head}/check-runs?check_name={urllib.parse.quote(name, safe='')}&per_page=100"], what)
    runs = d.get("check_runs") if isinstance(d, dict) else None
    if not isinstance(runs, list) or len(runs) >= 100 or not all(isinstance(r, dict) and isinstance(r.get("app"), dict) for r in runs):
        raise Stop(f"{what}：返回的内容不对或太多，核对不了", "隔几分钟{again}，还不行就在电脑上交给 Claude 会话看")
    out = []
    for app in sorted(apps):
        mine = [r for r in runs if r.get("name") == name and r["app"].get("id") == app]
        bad = sorted({str(r.get("conclusion") or r.get("status") or "?").upper() for r in mine
                      if r.get("status") != "completed" or r.get("conclusion") != "success"})
        if not mine:
            out.append(f"{name}（没有要求的应用 {app} 发的）")
        elif bad:
            out.append(f"{name}（应用 {app} 发的：{'、'.join(bad)}）")
    return out


def require_protected_checks(p, repo, branch):
    """分支保护要求的每项检查必须在当前 HEAD 上真的 SUCCESS（#492）：require_ci_passed 把 SKIPPED、NEUTRAL 当不阻断，
    GitHub 的分支保护也把被跳过的必需检查当通过，带条件跳过或 paths 过滤的 CI 会让测试整个没跑也能合，只能这里拦。
    要求里指定了应用的，还要是那个应用发的（#499）：别的应用发一个同名检查顶不上。两样都要过，名字这一关不因此放松。"""
    need = required_checks(repo, branch)
    bad = unproven_checks(p, sorted(need)) or [x for name in sorted(need) if need[name]
                                               for x in unproven_apps(repo, p["headRefOid"], name, need[name])]
    if bad:
        raise Stop(f"{need.where}没有真正跑成功：" + "、".join(bad), "交回开这个 PR 的会话看 CI 为什么没跑或被跳过")


def require_named_checks(p, names):
    """撤销 PR 的有效测试证据（#133 第 2 轮审查 P1-03）：require_ci_passed 把 SKIPPED / NEUTRAL 当作不阻断，全是跳过也能过；
    撤销 PR 另外要求 merge_rules.json 的 revert_required_checks[完整仓库名] 里登记的每项检查，在当前 HEAD 上真的跑完并且 SUCCESS。
    没登记就停（不知道哪项是测试，就没有测试通过的证据）。飞书卡片合并不走这里，现有规则不变。"""
    at("跑测试")
    if not names:
        raise Stop("这个仓库没登记撤销 PR 必须通过的测试检查（merge_rules.json 的 revert_required_checks）",
                   "在电脑上交给 Claude 会话：给这个仓库配好 CI 并登记检查名")
    bad = unproven_checks(p, names)
    if bad:
        raise Stop("必须通过的测试检查没有成功跑完：" + "、".join(bad), "交回开这个 PR 的会话看 CI")
    at("核对版本")


def merge_revert_as_owner(repo, pr, head):
    """撤销托管合并的 PR（#133 第 1 轮审查 P0-01）：常浩点「合并撤销 PR」后，走和飞书卡片合并同一套合并前检查（check_pr：
    PR 开着、HEAD 是开出来时的、合进 main、不是草稿、风险档不是 L3、没冲突不落后、当前 HEAD 的 CI 全部通过、CLEAN），
    任一项不过就停（Stop），不合并、转电脑上处理。撤销 PR 没有 CI 也停：沙盒没登记本机测试命令，不在宿主跑 PR 里的脚本；
    另外要求 revert_required_checks 里登记的测试检查真的 SUCCESS（require_named_checks，跳过 / 中立不算）。
    通过后用本机 gh（常浩本人，B 档）带 --match-head-commit 合并，再回读。返回 {"status", "merge_commit", "why"}：
    merged＝本次合并命令成功且回读已合并；merged_unattributed＝回读已合并但本次命令没成功（可能被别人合上），不归到这次按钮；
    failed＝回读仍没合并。"""
    card = {"repo": repo, "pr": pr, "head": head}
    rules = mo.load_rules()
    p = check_pr(card, rules, "main", ci=True, change_list=False,    # 撤销 PR 是把托管合并倒回去，不要求改动清单（agent-kit#210）；
                 protected=False)                                    # 沙盒按下面登记的检查名核，不读分支保护
    require_named_checks(p, (rules.get("revert_required_checks") or {}).get(repo))
    at("执行合并")
    res = run_owner_merge(card)
    at("合并后回读")
    try:
        after = gh_read(["pr", "view", str(pr), "--repo", repo, "--json", "state,mergeCommit"], "合并后回读")
    except Stop as e:
        e.verdict, e.state = UNSURE, "合并命令已经发出，但回读没成功，不知道合上没有"
        e.todo = "到 GitHub 上看这个 PR 合上没有，不要再点合并"
        raise
    sha = (after.get("mergeCommit") or {}).get("oid")
    if after.get("state") == "MERGED":
        return {"status": "merged" if res["returncode"] == 0 else "merged_unattributed", "merge_commit": sha, "why": res["why"]}
    return {"status": "failed", "merge_commit": None, "why": res["why"]}


def cmd_merge(ref):
    card = find_card(ref)
    rules = mo.load_rules()
    gap = coverage(rules, card["repo"])
    if gap:
        raise Stop(gap, "在电脑上交给 Claude 会话处理")
    path, main = project_of(card["repo"])
    broken = MP.ledger_problem()
    if broken:                                              # 账本不完整：可能漏了这个 PR 结果不明的合并（#509 第 7 轮审查）
        raise Stop(f"合并账本不完整（{broken}），可能漏了上一次结果不明的合并", "在电脑上交给 Claude 会话核对账本")
    if MP.unsettled(card["repo"], card["pr"]):
        raise Stop("这个 PR 上一次按策略合并结果不明，还没核对清楚",
                   "先到 GitHub 上看它合上没有：已经合上就不用再点；还开着的话，请开 PR 的会话推一个新提交，等新卡片再决定")
    p = check_pr(card, rules, main, ci=True)
    git_fetch(path)
    ahead = git(path, "rev-list", "--count", f"origin/{main}..{main}")
    if ahead != "0":
        raise Stop(f"本机主目录的 {main} 有 {ahead} 个没推的提交", "按《工程流程》第 5 节在电脑上决定推不推，处理完{again}")
    at("执行合并")
    why = run_owner_merge(card, squash_title(p))["why"]
    at("合并后回读")
    try:
        after = gh_read(["pr", "view", str(card["pr"]), "--repo", card["repo"], "--json", "state,mergeCommit"], "合并后回读")
    except Stop as e:
        e.verdict, e.state = UNSURE, "合并命令已经发出，但回读没成功，不知道合上没有"
        e.todo = "隔一分钟{again}：会先查 PR 状态，已经合上会直接说，不会重复合并"
        raise
    if after.get("state") != "MERGED":
        at("执行合并")
        if "Head branch was modified" in why:
            stop = Stop(f"被 GitHub 拒绝：PR 版本变了（{clip(why)}）", "等新卡片再决定")
        else:
            stop = gh_stop(why, other="GitHub 没执行合并")
        stop.state = f"回读确认 PR 还是 {after.get('state')}，{UNCHANGED}"
        raise stop
    _mark_owner(card["repo"], card["pr"], card["head"], "合并")
    sha = ((after.get("mergeCommit") or {}).get("oid") or "")[:7]
    print(f"已合并 {card_ref(card['repo'], card['pr'], card['head'])}（{card['title']}）→ {sha}。CI 通过。")
    print(sync_main(path, main) + "。如果要安装或写 CURRENT，交给 Claude 会话。")
    return 0


def cmd_return(ref, reason):
    card = find_card(ref)
    reason = (reason or "").strip()
    if not reason:
        raise Stop("没写退回原因", "回「退回 原因」")
    at("取 PR 状态")
    p = gh_read(["pr", "view", str(card["pr"]), "--repo", card["repo"], "--json", "state,headRefOid"], "取状态")
    at("核对版本")
    if p.get("state") != "OPEN":
        raise Stop(f"PR 已经是 {p.get('state')}", "不用退回了")
    body = f"常浩在飞书退回（Hermes 代发）：{reason}\n\n针对的版本：`{card['head']}`"
    r = _gh_finish(_gh_start([mo.GH, "pr", "comment", str(card["pr"]), "--repo", card["repo"], "--body", body]))      # 经看门进程发（#284）
    if r["returncode"] != 0:
        at("留言退回")
        last = r["why"]
        stop = gh_stop(last, other="留言没发出去")
        if r["timed_out"] or NET_ERR.search(last):                      # 留言不重试：请求可能已经到了 GitHub
            stop.state = "不确定留言发出去没有"
            stop.todo = "先在 GitHub 的 PR 页面看一眼这条留言在不在，不在再说一次「退回 原因」"
        raise stop
    _mark_owner(card["repo"], card["pr"], card["head"], "退回")
    print(f"已在 {card['repo']}#{card['pr']} 留言退回：{reason}。PR 没关，等开 PR 的会话改。")
    return 0


# ---------- 按策略合并（#257，ADR-016） ----------

AUTO_REF = re.compile(r"^([\w.-]+(?:/[\w.-]+)?)#(\d+)(?:@([0-9a-f]{7,40}))?$")   # 仓库写短名或 owner/repo（#490 审查 P2-01）
PULL_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/(\d+)")
# waiting 等一会儿自己会好；blocked 已登记，但要有人先处理，干等没用（#537）。其余退出码 1
AUTO_EXIT = {"merged": 0, "already": 0, "waiting": 2, "blocked": 4, "exception": 3, "off": 3, "uncovered": 3}


def trusted_repo(name):
    """（完整仓库名, 名册快照）。auto、revert 入口先核对名册可不可信，再用这份名册解析仓库（#493）：本机名册旧了、
    少了 GitHub 名册里有的项目时，说「名册不可信」、返回 3，而不是说「名册里没有」、返回 1。名册不可信抛 Untrusted；
    只是这次没读到 GitHub 上的名册（断网等）抛 Stop、返回 1，隔一会儿再来就行，不是要常浩决定的事（#537）。"""
    snap = mo.trusted_roster()
    if isinstance(snap[1], mo.Unreachable):
        raise roster_stop(snap[1])
    if snap[1]:
        raise Untrusted(f"这个仓库不在合并执行器覆盖范围里：{snap[1]}")
    hit, why = mo.resolve_repo(snap[0], name)
    if not hit:
        raise Stop(why, "在电脑上交给 Claude 会话登记名册" if why.startswith("名册里没有") else "交出时写完整仓库名，例如 owner/repo#PR")
    return hit["github"], snap


class Untrusted(Exception):
    """名册不可信或仓库不在覆盖里：auto、revert 不往下走，返回 3。"""


def _res(status, text, **kw):
    return {"status": status, "text": text, **kw}


def verified_revert(repo, pr, head):
    """这个版本是不是合并执行器开出、内容核对过正好倒回一次按策略合并的撤回 PR（账本里记成 revert_head 的）。
    这种 PR 回到合并前的样子，不要求改动清单（agent-kit#210）；核对没成（head_unverified、head_pending）的不算。"""
    return any(m.get("repo") == repo and str((m.get("revert") or {}).get("revert_pr")) == str(pr)
               and (m.get("revert") or {}).get("revert_head") == head for m in MP.merges())


def ended_before(repo, pr, ref, p, want):
    """交出的 PR 已经合并或关掉了（#537）。账本里是按策略合上的、版本也对，就算交出成功（多半是巡视先合了）。"""
    if p.get("state") == "CLOSED":
        return _res("gone", f"{ref} 没合并：PR 已经关闭，没有可合的。要合就重新打开，再重新交出。")
    hit = MP.find_merged(repo, pr)
    if hit and (not want or str(hit.get("head")).startswith(want)):
        return _res("already", f"{ref}@{str(hit['head'])[:7]} 之前已经按策略合并了 → {str(hit.get('merge_commit'))[:7]}"
                               f"（{hit['done_at'][:16]}，记录 {hit['id']}，{(hit.get('ready') or {}).get('by') or '未注明'}交出）。不用再交。",
                    id=hit["id"], merge_commit=hit.get("merge_commit"))
    return _res("gone", f"{ref} 没合并：PR 已经合并了（版本 {str(p.get('headRefOid'))[:7]}"
                        + ("，和交出的版本不一样" if hit else "，不是合并执行器合的") + "），没有可合的，不用再交。")


def auto_try(repo, pr, by, rules, want=None, register=True):
    """按策略合并一个 PR（调用方持 MP.locked()）。返回 {"status", "text", …}，status：
    off 策略没生效；uncovered 仓库不在覆盖范围里（mo.coverage_gap）；exception 例外，仍问常浩；frozen 上一次结果不明还没核对；
    waiting 机械检查现在没过、等一会儿自己会好（CI 在跑、断网）；blocked 机械检查没过、要有人先处理（冲突、清单、CI 红了、
    权限）：这两种已登记交出的，合并官每轮都会再试；already 之前已经按策略合上了；gone PR 已经在别处合并或关掉，没有可合的；
    capped 今天到上限；merged；failed 回读确认没合上
    （permanent：登录、权限、分支规则这类不会自己好的拒绝）；unsure 合并命令发了、回读没成功（下一轮只读核对，不重发）。
    GitHub 没给出改动文件总数或来源仓库的，和别的例外一样返回 exception（#260-P2-09）。
    want：交出时的 HEAD（前缀也行），PR 现在不是这个版本就不合；register：把现在的版本登记为交出（auto 命令用）。
    判定、交出、核对、合并命令（--match-head-commit）绑的是同一个 HEAD。"""
    name = repo.split("/")[-1]
    ref = f"{name}#{pr}"
    on, why, sig = MP.active(rules)
    if not on:
        return _res("off", f"{ref} 没合并：{why}。这个 PR 仍等常浩说合并。")
    gap = coverage(rules, repo)
    if gap:
        return _res("uncovered", f"{ref} 没合并：{gap}。仍等常浩说合并。")
    broken = MP.ledger_problem()
    if broken:                                              # 账本不完整：可能漏了结果不明的合并，不发新的请求（#509 第 7 轮审查）
        return _res("frozen", f"{ref} 没合并：合并账本不完整（{broken}），可能漏了上一次结果不明的合并，先不发新的合并请求。"
                              "只读核对照做；请在电脑上交给 Claude 会话核对账本（merge_policy.py status）。")
    if MP.unsettled(repo, pr):
        return _res("frozen", f"{ref} 没合并：上一次按策略合并结果不明，还没核对清楚。合并官巡视时只读核对，不会重发，这期间不要另外合并。"
                              "PR 一直开着、版本没变的不会自己放开：要合就给它推一个新提交，再重新交出。")
    path, main = project_of(repo)
    at("取 PR 状态")
    p = read_pr(repo, pr, f"{ref} 取状态")
    if p.get("state") in ("MERGED", "CLOSED"):              # 没有可合的：不登记，以前的登记也清掉（#537：原来照样说「会再试」）
        MP.drop_handoff(repo, pr)
        return ended_before(repo, pr, ref, p, want)

    def judge(p):
        """按一次读取判：状态不对抛 Stop；返回 (状态快照, 档, 建议, 理由, 例外的答复或 None)。"""
        try:
            f = mo.full_facts(repo, p, rules)
        except mo.GhError as e:                             # 断网这类没读到：隔一会儿再来，不当成例外（#488）
            raise gh_stop(str(e).split("：", 1)[-1])
        at("核对版本")
        bad = mo.malformed(f)
        if bad:
            raise Stop("PR 状态不对：" + "；".join(bad), "")
        if want and not f["head_sha"].startswith(want):
            stop = Stop(f"PR 现在的版本是 {f['head_sha'][:7]}，不是交出的 {want[:7]}（之后又有提交）", "")
            stop.moved = True                               # 撤回续接要认出这一种（#260-P1-07）
            raise stop
        tier, sug, reasons = mo.evaluate(f, rules)
        exc = mo.exception_reasons(f, rules)
        grow = [] if exc else roster_growth(repo, f, rules)   # 合并官不会为它发卡片：由开 PR 的会话请常浩回「合并」
        out = (exc or grow) and _res("exception", f"{ref} 属于例外，不按策略合并，仍要常浩决定：{'；'.join(exc or grow)}。"
                                     + ("L3 不走飞书合并，在电脑上处理。" if tier == "L3" else "合并官巡视时会发卡片给常浩。" if exc
                                        else "由开 PR 的会话请常浩回「合并」。"), tier=tier, reasons=exc or grow)
        return f, tier, sug, reasons, out or None

    f, tier, sug, reasons, exc = judge(p)
    head = f["head_sha"]
    if exc:
        return exc
    ready = MP.add_handoff(repo, pr, head, by) if register else \
        next((h for h in MP.handoffs() if (h["repo"], str(h["pr"]), h["head"]) == (repo, str(pr), head)), None)
    card = {"repo": repo, "pr": str(pr), "head": head, "title": f["title"]}

    def held(e):
        """机械检查没过：会自己好的才说会再试；要人处理的说清怎么处理，不让会话干等（#537）。"""
        again = f"再跑一次 merge_act.py auto {ref}@{head}"     # 给完整的版本号：会话里照抄，钩子才认（#538 审查 P3-06）
        if e.soon:
            tail = (f"已登记交出，条件满足就合：合并官每轮巡视会再试（夜里不巡）；想当场等到合上，{again} --wait。"
                    "PR 有新提交要重新交出。" if ready else "")
        else:
            todo = e.how(again)
            tail = (f"干等不会好，要先处理：{todo or '按上面这句处理，之后' + again}。" if register else "")
            tail += "已登记交出，处理好后合并官巡视时也会再试；PR 有新提交要重新交出。" if ready and register else ""
        return _res("waiting" if e.soon else "blocked", f"{ref}@{head[:7]} 现在还不能合：在『{e.step}』这一步{e.why}。{tail}",
                    step=e.step, why=e.why, head=head)

    try:
        p = check_pr(card, rules, main, ci=True, change_list=not verified_revert(repo, pr, head))
        git_fetch(path)
        ahead = git(path, "rev-list", "--count", f"origin/{main}..{main}")
        if ahead != "0":
            raise Stop(f"本机主目录的 {main} 有 {ahead} 个没推的提交", "按《工程流程》第 5 节列给常浩，由他决定推不推；处理完{again}")
    except Stop as e:
        return held(e)
    try:                                                    # 以最后这次读取为准再判一遍（#260-P1-04）：两次读取之间
        f, tier, sug, reasons, exc = judge(p)               # 加了 needs-info、文件集合变了，都按例外办；交出登记作废
    except Stop as e:
        if not e.soon:
            raise
        return held(e)                                      # 只是这次没读到（名册 PR 要读两版名册，#537）
    if exc:
        MP.drop_handoff(repo, pr)
        return exc
    try:
        gap = coverage(rules, repo)                        # 发合并请求前最后再按 GitHub 上最新的名册核一次（第 2 轮审查 P1-01）
    except Stop as e:                                      # 这次没读到名册：交出登记留着，不当成退出覆盖（#537）
        return held(e)
    if gap:
        MP.drop_handoff(repo, pr)
        return _res("uncovered", f"{ref} 没合并：{gap}。仍等常浩说合并。")
    conf = MP.auto_conf(rules)
    cap, day = conf.get("daily_cap"), mo.now()[:10]
    if cap is not None and MP.merged_count(day) >= cap:
        return _res("capped", f"{ref} 没合并：今天按策略已经合了 {MP.merged_count(day)} 个，到上限 {cap} 了。"
                              "明天自动继续；要今天合，常浩说一声。")
    mid = "m-" + re.sub(r"\D", "", mo.now())[:14] + "-" + os.urandom(3).hex()
    title = squash_title(p)
    cmd = [mo.GH, "api", "-X", "PUT", f"repos/{repo}/pulls/{pr}/merge", "-f", "merge_method=squash", "-f", f"sha={head}",
           *(["-f", f"commit_title={title}"] if title else [])]
    at("执行合并")
    # 关的分界点（#260-P1-03）：在开关锁里最后读一次开关、记「要合」、起合并请求的子进程，出了锁再等结果。
    # 「关自动合并」拿的是同一把锁：它成功之后不会再有新的合并请求启动；已经启动的照常做完。
    with MP.locked(10, "policy.lock"):
        on, why, sig = MP.active(rules)
        if not on:
            return _res("off", f"{ref} 没合并：{why}。这个 PR 仍等常浩说合并。")
        MP.append({"event": "intent", "id": mid, "repo": repo, "pr": str(pr), "title": f["title"], "url": p.get("url"),
                   "head": head, "base": f["base_sha"], "tier": tier, "rules_version": rules["version"],
                   "suggestion": sug, "reasons": "；".join(reasons), **({"relaxed": f["relaxed"]} if f.get("relaxed") else {}),
                   "ready": {"mode": conf.get("ready"), "by": (ready or {}).get("by") or by, "at": (ready or {}).get("at")},
                   "auth": {"type": MP.POLICY_TYPE, "scope_sha256": sig["scope_sha256"], "message_id": sig["message_id"],
                            "signed_at": sig["signed_at"]},
                   "checks": sorted({c.get("name") or c.get("context") or "?" for c in p.get("statusCheckRollup") or []}),
                   "review": "未核实（第一版不核对审查结论，ADR-016）", "identity": "owner-gh"})
        proc = _gh_start(cmd)
        if not isinstance(proc, OSError):                   # 请求的起点记进账本；它怎么结束的记在结果行的 ended 里（#260-P1-01）
            MP.append({"event": "started", "id": mid, "pid": proc.pid, "limit": REQ_TIMEOUT})
    res = _gh_finish(proc)                                  # 返回时这个请求的进程已经不在了
    reply, detail, ended = _json_dict(res.pop("stdout")) or {}, res.pop("detail"), res.pop("ended")
    at("合并后回读")
    try:
        after = gh_read(["pr", "view", str(pr), "--repo", repo, "--json", "state,mergeCommit,headRefOid,baseRefName"], "合并后回读")
        read_why = ""
    except Stop as e:
        after, read_why = None, f"；回读：{clip(e.why)}"
    verdict = _merge_verdict(res, reply, detail, after, head)
    if verdict == "merged":                                 # 有接口回执为证：这次请求合上的（#260-P1-02）
        sha = reply["sha"]
        MP.append({"event": "merged", "id": mid, "merge_commit": sha, "base_ref": after.get("baseRefName"), "ended": ended})
        MP.drop_handoff(repo, pr)
        _mark_owner(repo, pr, head, mo.POLICY_OWNER, f, rules)
        wrong = after.get("baseRefName") != main            # 目标分支在最后一次核对之后被改了（接口绑不住目标分支）
        return _res("merged", (f"⚠️ {ref} 合进的是 {after.get('baseRefName')}，不是 {main}，请常浩看一眼。" if wrong else "")
                    + f"已按策略合并 {ref}@{head[:7]} → {sha[:7]}（记录 {mid}）。没拉本机主目录、没安装；"
                    f"拉齐主目录、装机、发布由开 PR 的会话接着做并核实（ADR-016 修订 2；先问清单里的动作仍先问）。撤回：merge_act.py revert {ref}", id=mid, merge_commit=sha, warn=wrong)
    if verdict == "failed":                                 # 确定没合：请求没发出去，或 GitHub 明确拒绝且 PR 还开着
        why = clip(res["why"])
        permanent = not res["launched"] or not TRANSIENT.search(detail)       # 只有限流、版本刚变这几类会自己好
        MP.append({"event": "failed", "id": mid, "why": why, "sent": res["launched"], "permanent": permanent, "ended": ended})
        return _res("failed", f"{ref}@{head[:7]} 没合上：" + (f"GitHub 明确拒绝（{why}），回读确认 PR 还开着，没有被改动。"
                                                             if res["launched"] else f"合并请求没发出去（{why}）。"),
                    id=mid, why=why, permanent=permanent)
    MP.append({"event": "unsure", "id": mid, "why": f"合并请求：{clip(res['why']) or '已返回'}{read_why}", "ended": ended})
    return _res("unsure", f"{ref}@{head[:7]} 结果不明：合并请求已经发出，没拿到确定的结果（{clip(res['why']) or '回执和回读对不上'}{read_why}）。"
                          "合并官巡视时只读核对，不会重发；这期间不要另外合并。之后它一直开着的话不会自己放开："
                          "要合就推一个新提交再重新交出。", id=mid)


SETTLE_HOLD = 600      # 秒。结果不明的请求发出后过了这么久还没结清，开始每天提醒常浩；重新开撤回 PR 前的静默期也是它
OTHERS_BUDGET = 30.0   # 秒，见 others_budget()
MIN_TURN = 1.0         # 秒。顺带核对的预算不到这么多就不核对、也不轮换打头（#509 第 4 轮审查 P2-02）
CURSOR_ID = MP.CURSOR_ID


def others_budget():
    """会话交出时顺带核对别的 PR 的结果不明，总共最多花几秒（#509 审查 P2-02）：在合并锁里，又是 PAIOS 等着的调用（默认 300 秒），
    不能让几条读不到的旧记录拖住这次交出。超了的留到下一次交出或巡视再核对。DT_SETTLE_OTHERS_BUDGET 可改；写的不是
    有限的非负数就按默认（用到时才读：写错了也不影响巡视和这个 PR 自己的核对，审查 P3-02）。"""
    try:
        v = float(os.environ.get("DT_SETTLE_OTHERS_BUDGET", OTHERS_BUDGET))
    except ValueError:
        return OTHERS_BUDGET
    return v if math.isfinite(v) and v >= 0 else OTHERS_BUDGET


def _age(stamp):
    """过了几秒。时间坏了算不出来的当成很久以前（#512）：该提醒的照样提醒，别让整轮巡视停在这里。"""
    if not MP.time_ok(stamp):
        return math.inf
    return (dt.datetime.fromisoformat(mo.now()) - dt.datetime.fromisoformat(stamp)).total_seconds()


def reconcile_unsettled(repo=None, pr=None, remind=True, skip=None, budget=None):
    """上次结果不明的合并（只记了要合、或记了 unsure）：只读核对，从不重发，也不停任何进程（调用方持 MP.locked()）。
    和策略现在开没开无关。合并官巡视和每次会话交出（cmd_auto，#509）都调它核对全部。
    skip：(仓库, 号)，这一个不核对（调用方刚单独核对过）。budget：秒（交出时顺带核对别的 PR 用）：查进程、读 GitHub 每一步
    都只等到截止时间，每条只读一次、不重试，不发每天的提醒；不到 MIN_TURN 就什么都不做。轮流打头、一圈一圈地轮
    （MP.settle_cursor 记 {这次打头的, 这一圈到哪条为止}，记录号按时间排）：一圈开始时定下名单（当时全部结果不明的记录），
    名单里每条按顺序各打头一次、拿满整个预算，之后进来的新记录等下一圈（#509 第 3、4 轮审查 P2-01）；打头的在查进程之前
    就记下；时间剩下的再接着核对后面的；没核对到的保持原状，下次再核对；结论只说一句短话（不带操作指示，审查 P3-02）。
    巡视不传 budget：照旧从头核对全部、照常重试、不碰游标。
    结清时先作废交出登记、再记结果（第 4 轮审查 P1-01）：中间出错的话记录还是结果不明，不会留下「已结清、登记却还有效」。repo、pr：只核对这一个 PR；remind=False 时不发每天一次的提醒（会话当场核对用）。
    核对只能看到 PR 现在的状态，证明不了是谁合的。同步合并接口也没有「这次请求在 GitHub 那头已经结束」的凭据可取：
    本机进程没了、过了多久，都不等于 GitHub 不会再处理它（#260-P1-01）。所以只在下面两种有远端依据的情况下结算：
      PR 已合并 → merged_unknown（已合并、来源不明）：不算按策略合并，不能用撤回口令；
      PR 已关闭或换了版本，且本机没有这次请求的进程 → not_merged：那次请求用 sha 绑着旧版本，GitHub 不会拿它合别的
        版本，关着的 PR 也合不了；交出登记作废，要合得由会话重新交出。
    其余一律保持结果不明，不放开重新交出：
      PR 还开着、版本没变 → 一直挂着。要合：给 PR 推一个新提交（上面第二种）再重新交出；
      进程表查不了 → 证明不了请求的进程已经不在；
      请求的进程还活着 → 脚本不去停它（按命令行认进程有认错的可能，#260-P2-14），给出进程号请常浩在电脑上确认后停。
    后三种过了 SETTLE_HOLD 每天说一次。返回要常浩知道的话。"""
    said, day = [], mo.now()[:10]

    def once(kind, m, text):
        if remind and budget is None and _age(m["at"]) >= SETTLE_HOLD and MP.note_once(f"{kind}:{m['id']}", day):
            said.append(text)

    # 账本自己都对不上的记录不拿去核对、更不结算（#512）：它写的是哪个 PR、哪个版本都不可信，等人核对账本
    suspect = MP.review_ledger()[1]
    todo = [m for m in MP.unsettled(repo, pr) if m["id"] not in suspect]
    # 有坏行说不出是哪条记录的（这条「没有结果」可能就是它的结果坏了），或交出登记有坏的：只看不记，登记也不动，
    # 那是核对要用的对照（#540 审查 P2-02、P3-02）
    hold = None in suspect or bool(MP.handoff_problem())
    deadline = None
    if budget is not None:
        if budget < MIN_TURN:
            return said                                    # 时间不够读一次：不核对，也不占一次打头的机会
        deadline = time.monotonic() + budget
        mine = lambda m: bool(skip) and (m["repo"], str(m["pr"])) == skip   # noqa: E731
        todo = sorted(todo, key=lambda m: str(m["id"]))     # 记录号带着时间，按它排：游标那条结清了也找得到它原来的位置
        cur = MP.settle_cursor()
        cur = cur if isinstance(cur, dict) else {}
        head, upto = (v if isinstance(v, str) and CURSOR_ID.match(v) else "" for v in (cur.get("head"), cur.get("upto")))
        if todo and upto > str(todo[-1]["id"]):           # 上界比现有的都大（坏了，第 5 轮审查 P2-01）：这一圈作废，重新开
            head, upto = "", ""
        rest = [m for m in todo if head < str(m["id"]) <= upto and not mine(m)]   # 这一圈还没打过头的
        if not rest and todo:                              # 这一圈轮完了：按现在的全部记录开新的一圈
            upto = str(todo[-1]["id"])
            rest = [m for m in todo if not mine(m)]
        todo = [m for m in todo if not mine(m)]
        if rest:
            i = todo.index(rest[0])
            todo = todo[i:] + todo[:i]                     # 打头的先核对，剩下的时间再接着核对后面的
            MP.set_settle_cursor({"head": rest[0]["id"], "upto": upto})   # 先记下这次谁打头：查进程用完了时间也算轮过
    left = lambda: None if deadline is None else deadline - time.monotonic()  # noqa: E731
    for m in todo:
        if deadline is not None and left() <= 0:
            break                                          # 这次的时间用完了：剩下的保持结果不明，下次再核对
        ref = f"{m['repo'].split('/')[-1]}#{m['pr']}@{str(m['head'])[:7]}"
        alive = live_requests(f"pulls/{m['pr']}/merge", f"repos/{m['repo']}/pulls/{m['pr']}/merge", f"sha={m['head']}",
                              deadline=deadline)
        if deadline is not None and left() < 0.1:
            break                                          # 查进程就用完了时间：这条这次不读 GitHub
        try:                                               # 先查进程、后读 PR：读到的状态一定不早于这次进程检查
            after = gh_read(["pr", "view", str(m["pr"]), "--repo", m["repo"], "--json", "state,mergeCommit,headRefOid"],
                            "只读核对", retry=deadline is None,
                            timeout=None if deadline is None else min(mo.TIMEOUT, left()))
        except Stop:
            continue                                       # 这一轮读不到，下一轮再核对
        commit = after.get("mergeCommit") if isinstance(after, dict) else None
        if not isinstance(after, dict) or not (commit is None or isinstance(commit, dict)):
            continue                                       # 读回来的样子不对（#509 审查 P3）：没有依据，不结算，下一轮再核对
        state, now_head = after.get("state"), after.get("headRefOid")
        if state == "MERGED" and hold:
            continue
        elif state == "MERGED":
            MP.drop_handoff(m["repo"], m["pr"])            # 先作废交出登记、再记结果（第 4 轮审查 P1-01）
            MP.append({"event": "merged_unknown", "id": m["id"], "head_now": now_head,
                       "merge_commit": (after.get("mergeCommit") or {}).get("oid")})
            said.append(f"顺带只读核对：{ref} 已合并，记成「已合并、来源不明」（记录 {m['id']}）。" if deadline is not None else
                        f"只读核对：{ref} 现在已合并，但证明不了是这次按策略合的（合并请求发出后没拿到确定结果，别处也可能合了它）。"
                        "记成「已合并、来源不明」：不算按策略合并，不能用撤回口令，要撤回在电脑上处理。")
        elif alive is None:
            once("ps", m, f"只读核对：{ref} 没合并，但本机进程表查不了，证明不了那次合并请求的进程已经不在。先一直按结果不明挂着，"
                          "不放开重新交出；请在电脑上交给 Claude 会话看。")
        elif alive:
            once("alive", m, f"只读核对：{ref} 那次合并请求的进程过了期限还活着（进程号 {'、'.join(map(str, alive))}）。脚本不会去停它："
                             "请在电脑上确认是它之后手动停掉。停掉之前这个 PR 一直按结果不明挂着。")
        elif state == "OPEN" and now_head == m["head"]:
            once("open", m, f"只读核对：{ref} 还开着、版本没变。那次合并请求 GitHub 到底处理没有，查不到凭据，所以一直按结果不明挂着，"
                            "不重发、不放开。要合：给这个 PR 推一个新提交（旧请求绑的是旧版本，合不了新版本），再由会话重新交出；"
                            "不要了就关掉 PR。")
        elif not (state == "CLOSED" or (state == "OPEN" and isinstance(now_head, str) and SHA40.fullmatch(now_head))):
            continue                                       # 状态或版本没读全：没有依据，不结算，下一轮再核对
        elif hold or any((h["repo"], str(h["pr"])) == (m["repo"], str(m["pr"])) and h["head"] != m["head"]
                                         for h in MP.handoffs()):
            continue                                       # 交出登记的版本和账本里这次请求的版本对不上（第 8 轮审查 P1-02）：
            #                                                结果不明期间这个 PR 不会再登记新版本，对不上说明有一边坏了，不结算
        else:
            # 先作废交出登记、再记「没合上」（第 4 轮审查 P1-01）：两个文件分开写，反过来的话中间出错会留下「账本说结清了、
            # 交出登记却还有效」，PR 以原版本重新打开时巡视会对它再发一次合并请求。现在中间出错，记录仍是结果不明，挡着合并。
            MP.drop_handoff(m["repo"], m["pr"])
            MP.append({"event": "not_merged", "id": m["id"], "state_now": state, "head_now": now_head,
                       "why": f"只读核对：PR 现在是 {state}，版本 {str(now_head)[:7]}（那次请求绑的是 {str(m['head'])[:7]}）；本机已没有这次合并请求的进程"})
            if deadline is not None:
                said.append(f"顺带只读核对：{ref} 没合上（PR 现在是 {state}），记成没合上（记录 {m['id']}）。")
                continue
            said.append(f"只读核对：{ref} 没合上（PR 现在是 {state}，版本 {str(now_head)[:7]}）。不会自动重试：还要合的话，请开 PR 的会话看过现在的版本后，写明版本号重新交出（merge_act.py auto 仓库#号@版本前缀）。")
    return said


BYPASS_NOTE = "PR 已合并，账本里没有合并执行器的记录（会话或网页上直接合的）"


def handed_before(r):
    """绕过记录里带上「合之前交出过没有、当时为什么没合」（#537）：例外经常浩点头后手动合的，和从没交出过的，是两回事。
    只按本机的交出记录写，证明不了常浩点没点过头。合并之后才有的记录不算。"""
    a = MP.last_attempt(r["repo"], r["pr"], before=r["outcome_at"])
    if not a or not isinstance(a.get("at"), str):
        return {}
    return {"handed": {k: a.get(k) for k in ("at", "by", "head", "status", "why")}}


def record_bypasses(rules, settled, since):
    """记「没经合并执行器的合并」（调用方持 MP.locked()）。只算签署后合的、合并那一刻项目在覆盖里的（#491）：还没准入、
    冻结中合的不算，合完才冻结的照算。合并那一刻在不在覆盖里按名册提交历史判（MP.coverage_timeline）；读不到历史时不拿
    现在的覆盖顶替（#498 第 3 轮审查 P1-01），记一条 bypass_unknown（待核实），以后哪一轮读到了再结算成 bypass 或 bypass_cleared。"""
    done = MP.bypassed()
    unknown = MP.unknown_bypasses()
    # 请求尚未核清时不可归因。已合、来源未明和仍在核实的都由执行账本负责。
    recorded = {(m["repo"], str(m["pr"])) for m in MP.merges()
                if m["status"] in ("pending", "unsure", "merged", "merged_unknown")}
    skip = done | set(unknown) | recorded
    by_pr = {}                                             # 同一个 PR 看到过几个版本、都补上了同一个合并结局：只记一条，
    for r in settled:                                      # 优先合进去的那个版本那一行（#498 审查 P2-06）
        key = (r["repo"], r["pr"])
        u = unknown.get(key)
        if (u and not u.get("merged_at") and r["outcome"] == mo.MERGED
                and u.get("head") and r["outcome_head"] == u["head"]
                and MP.merged_since(r["outcome_at"], u.get("policy_signed_at"))):
            unknown[key] = {**u, "merged_at": r["outcome_at"]}
        if (r["outcome"] == mo.MERGED and r.get("owner") not in (mo.MERGED, mo.POLICY_OWNER) and key not in skip
                and (not r["outcome_at"] or MP.merged_since(r["outcome_at"], since))):
            if key not in by_pr or r["head_sha"] == r["outcome_head"]:
                by_pr[key] = r
    cands = list(by_pr.values())
    if not cands and not unknown:
        return
    # 重签之后仍可能有旧的待核记录，时间线须覆盖最早一笔。
    earliest = since
    for u in unknown.values():
        if u.get("merged_at") and MP.merged_since(earliest, u["merged_at"]):
            earliest = u["merged_at"]
    timeline, why = MP.coverage_timeline(rules, earliest)
    for r in cands:
        seen = r["head_sha"] == r["outcome_head"]           # 合进去的版本巡视看到过没有；没看到就不拿旧版本的判定顶（#498 审查 P2-07）
        rest = {"title": r["title"], "head": r["outcome_head"], "tier": r["tier"] if seen else "未判定",
                "suggestion": r["suggestion"] if seen else "未判定", "merged_at": r["outcome_at"], "policy_signed_at": since,
                **handed_before(r)}
        if not r["outcome_at"]:                            # GitHub 说合了却没给合并时间：核对不了，记待核实，须同版时间证据（#498 审查 P1-01 D）
            MP.append({"event": "bypass_unknown", "repo": r["repo"], "pr": r["pr"], **rest, "why": "GitHub 没给合并时间",
                       "note": "PR 已合并、账本里没有合并执行器的记录；GitHub 没给合并时间，核对不了是不是签署后、在覆盖里合的，待人工核实"})
        elif timeline is None:
            MP.append({"event": "bypass_unknown", "repo": r["repo"], "pr": r["pr"], **rest, "why": why,
                       "note": f"PR 已合并、账本里没有合并执行器的记录；名册历史读不到（{why}），核对不了合并那一刻在不在覆盖里，待核实"})
        elif MP.covered_at(timeline, r["repo"], r["outcome_at"]):
            MP.append({"event": "bypass", "repo": r["repo"], "pr": r["pr"], **rest, "note": BYPASS_NOTE})
    if timeline is None:
        return
    for (repo, pr), u in unknown.items():                 # 以前读不到历史的：这一轮读到了，结算
        if (repo, pr) in recorded or not u.get("merged_at"):
            continue                                       # 没有合并时间的结算不了，留着待人工核实
        rest = {k: u.get(k) for k in ("title", "head", "tier", "suggestion", "merged_at", "policy_signed_at", "handed") if k in u}
        if MP.covered_at(timeline, repo, u["merged_at"]):
            MP.append({"event": "bypass", "repo": repo, "pr": pr, **rest, "note": BYPASS_NOTE + "（名册历史之前读不到，这一轮核实）"})
        else:
            MP.append({"event": "bypass_cleared", "repo": repo, "pr": pr, "merged_at": u["merged_at"],
                       "note": "核实：合并那一刻这个项目不在覆盖里，不算绕过"})


def auto_scan(rules, open_now, settled):
    """合并官每轮巡视时调（调用方持 MP.locked()，策略已确认生效）。open_now：这一轮读到的 open PR 状态；
    settled：这一轮刚有了结局的判定行。返回要常浩知道的话（没有就是空列表）：结果不明、只读核对的结论、到上限、
    合并被 GitHub 拒绝（每个 PR 每天说一次）；合成功的默认不说，进日报（auto.notify 为 each 时每个都说）。"""
    conf = MP.auto_conf(rules)
    day = mo.now()[:10]
    snap = mo.trusted_roster()                             # 这一轮只取一次名册
    covered = lambda repo: not mo.coverage_gap(rules, repo, snap)  # noqa: E731
    said = reconcile_unsettled()                           # 1. 上次结果不明的：只读核对，不重发
    broken = MP.ledger_problem()                           # 账本不完整时 auto_try 一律不发请求：这里每天说一次为什么（第 8 轮审查 P2-02）
    if broken and MP.note_once("ledger", day):
        said.append(f"合并账本不完整（{broken}），按策略合并和卡片合并都暂停发新的合并请求，只读核对照做。"
                    "请在电脑上交给 Claude 会话核对账本（merge_policy.py status）。")
    since = MP.active(rules)[2]["signed_at"]               # 只算这次签了以后合的：签之前（或关着的时候）合的本来就不归策略管
    if not broken:
        record_bypasses(rules, settled, since)             # 2. 已合并却没经合并执行器的：留一条记录
    now_open = {(f["repo"], str(f["pr"])): f for f in open_now}
    hand, todo = {}, []                                    # todo：这一轮要试的 (仓库, 号, 版本, 交出登记)
    for h in [] if broken else list(MP.handoffs()):        # 3. 交出登记：确认 PR 关了、合了或有了新提交才作废（#260-P2-10）；
        #                                                     账本或登记有坏的就先不动它，那是核对账本要用的对照（#512）
        key = (h["repo"], str(h["pr"]))
        f = now_open.get(key)
        if f is None or f["head_sha"] != h["head"]:         # 锁外快照可能早于交出，逐个核实后才能作废
            try:
                p = gh_read(["pr", "view", key[1], "--repo", key[0], "--json", "state,headRefOid"], "核实交出登记")
            except Stop:
                continue                                   # 核实不了：登记留着，下一轮再看
            if p.get("state") not in ("OPEN", "CLOSED", "MERGED") or not mo.SHA.fullmatch(p.get("headRefOid") or ""):
                continue
            if p["state"] != "OPEN" or p["headRefOid"] != h["head"]:
                MP.drop_handoff(*key)
            elif covered(h["repo"]):
                todo.append((*key, h["head"], h))          # 还开着、版本没变，只是没列出来：照样试（auto_try 自己会完整读一遍）
        else:
            hand[key] = h
    for f in open_now:                                     # 4. 能合的合
        key = (f["repo"], str(f["pr"]))
        h = hand.get(key)
        if not covered(f["repo"]) or (conf.get("ready") != "any" and h is None):
            continue
        checks = f.get("checks") or []
        if (f.get("draft") or f.get("mergeable") == "CONFLICTING" or not checks or any(c not in CHECK_OK for c in checks)
                or mo.exception_reasons(f, rules)):
            continue                                       # 列表里就看得出现在不能合的，不再逐个去读
        todo.append((*key, f["head_sha"], h))
    for repo, pr, head, h in todo:
        if MP.failed_today(repo, pr, head, day):
            continue                                       # 今天已经被永久性地拒绝过（说过了）：不再每轮撞一次
        try:
            res = auto_try(repo, pr, (h or {}).get("by") or "合并官巡视", rules, want=head, register=False)
        except (Stop, MP.Rejected):
            continue                                       # 合并前的读取或核对没过（网络、版本刚变、开关锁没等到）：下一轮再试
        if res["status"] == "unsure" or res.get("warn") or (res["status"] == "merged" and conf.get("notify") == "each"):
            said.append(res["text"])
        elif res["status"] == "failed":                    # 交出登记留着；同一个 PR 一天只说一次（#260-P2-13）
            if MP.note_once(f"failed:{repo}#{pr}", day):
                said.append(res["text"] + ("这类拒绝不会自己好：今天不再重试，交出登记留着；处理好登录、权限或分支规则后，"
                                           "请开 PR 的会话重新交出，或等明天巡视再试一次。" if res.get("permanent")
                                           else "交出登记留着，合并官下一轮巡视会再试；今天不再重复提醒。"))
        elif res["status"] == "capped":
            if MP.note_once("capped", day):
                said.append(res["text"])
            break
    return said


WAIT_STEP = 30.0       # 秒。auto --wait 每隔多久看一眼 CI
WAIT_MAX = 180         # 分钟。--wait 最多等这么久
NO_CHECK_GRACE = 300   # 秒。等了这么久还一项检查都没有，就不是「刚推、还没登记」了


def cmd_auto(ref, by, wait=0):
    """交出一个 PR 并当场试合，返回退出码。wait：CI 在跑、断网这类会自己好的，在这里等着、好了当场合，最多等几分钟
    （#537：原来要会话自己写轮询，或等巡视，夜里交出的要等到早上）。等的时候不占合并锁；合的条件一条不少，每次都从头核对。
    必须写明版本：等的时候 PR 可能又推了新提交，没写版本的话，第一次没读成（断网、等锁）、第二次就会拿新版本去合
    （#538 审查 P1-01）。写了就一直只认它，换了版本按「版本变了」停下。"""
    m = AUTO_REF.match(ref.strip())
    if not m:
        raise Stop(f"看不懂「{ref}」（要写成 仓库#PR，或 仓库#PR@版本，例如 my-skills#121@1a2b3c4）", "")
    name, pr, want = m.groups()
    # PR 号规范成不带前导零的写法：gh 和 GitHub 把 05、0005 都当成 5，账本和交出登记却按原样的字符串比，
    # 不规范的话 app#05 能绕过 app#5 的结果不明和「要写版本号」的约束（#260-P1-01，第 7 轮审查）。
    pr = str(int(pr))
    if wait and not want:
        raise Stop("--wait 要写明版本：等的时候 PR 可能又推了新提交，不写就不知道交出的是哪一版",
                   f"写成 merge_act.py auto {ref}@<完整 HEAD> --wait 再跑")
    begin = time.monotonic()
    deadline, told = begin + 60 * min(wait, WAIT_MAX), ""
    while True:
        res, stop = {}, None
        try:
            res = auto_once(name, pr, want, by)
        except (Stop, MP.Rejected) as e:                   # Busy：合并锁没等到，别的合并或巡视正在跑；其余 Rejected 是文件坏了，等不好
            stop = e
        soon = res.get("status") == "waiting" or isinstance(stop, MP.Busy) or getattr(stop, "soon", False)
        if not soon or time.monotonic() >= deadline:
            break
        why = res.get("why") or str(stop)
        if why != told:
            print(f"{name}#{pr} 还不能合：{why}。在等，最多再等 {max(1, round((deadline - time.monotonic()) / 60))} 分钟。", flush=True)
            told = why
        ready = wait_ready(res.get("repo"), pr, want, begin, deadline)
        if ready is None:
            print(f"{name}#{pr} 推上去好一阵了还一项检查都没有，不等了：CI 没被触发，先看它为什么没跑（工作流文件、触发条件、有没有冲突），"
                  f"处理好后再跑一次 merge_act.py auto {name}#{pr}@{want}。已登记的交出留着，合并官巡视时也会再试。")
            return AUTO_EXIT["blocked"]
        if not ready:
            break
    if stop:
        raise stop
    if wait and soon:
        print(f"{name}#{pr} 等了 {round((time.monotonic() - begin) / 60)} 分钟还没好。", flush=True)
    print(res["text"])
    return AUTO_EXIT.get(res["status"], 1)


def wait_ready(repo, pr, head, begin, deadline):
    """不拿锁，隔 WAIT_STEP 秒看一眼 PR，直到值得再交一次：CI 都跑完了、PR 换了版本或不再开着。
    返回 False 表示时间到了；None 表示推上去好一阵了还一项检查都没有，再等也没用。还没读到过 PR（上次断网）的，歇一会儿就再交一次。"""
    step = float(os.environ.get("DT_MERGE_WAIT_STEP") or WAIT_STEP)
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        time.sleep(min(step, left))
        if not (repo and head):
            return True
        try:
            p = gh_read(["pr", "view", pr, "--repo", repo, "--json", "state,headRefOid,statusCheckRollup"], "等 CI")
        except Stop as e:
            if e.soon:
                continue
            raise
        if p.get("state") != "OPEN" or not str(p.get("headRefOid")).startswith(head):
            return True
        checks = p.get("statusCheckRollup") or []
        if not checks:
            if time.monotonic() - begin >= NO_CHECK_GRACE:
                return None
            continue
        if all(str(c.get("status") or "COMPLETED").upper() == "COMPLETED"
               and str(c.get("conclusion") or c.get("state") or "").upper() not in CHECK_WAIT | {""} for c in checks):
            return True


def auto_once(name, pr, want, by):
    """交出一次：返回 auto_try 的结果（带 repo）。没合成的记一条交出记录（MP.note_attempt）。"""
    try:
        repo, _ = trusted_repo(name)
    except Untrusted as e:
        return _res("uncovered", f"{name}#{pr} 没合并：{e}")
    res = {}
    try:
        res = {**auto_locked(name, repo, pr, want, by), "repo": repo}
        return res
    except (Stop, MP.Rejected) as e:
        res = {"status": "stopped", "step": getattr(e, "step", None), "why": str(e)}
        raise
    finally:
        if res and res["status"] not in ("merged", "already"):
            MP.note_attempt({"repo": repo, "pr": pr, "head": res.get("head") or want, "by": by, "status": res["status"],
                             "step": res.get("step"), "why": clip(res.get("why") or res.get("text") or "", 300)})


def auto_locked(name, repo, pr, want, by):
    with MP.locked():
        pending = MP.unsettled(repo, pr)
        # 先当场只读核对结果不明的记录（#509）：这个 PR 自己的照旧完整核对；再顺带核对别的 PR 的（限时、每条只读一次）。
        # 合并官巡视停着时（定时任务暂停），交出是唯一还会结清它们的地方；不结清的话，已经合并了的也一直挂着、
        # 天天占一个上限名额（merged_count）。规则同巡视：只读、不重发、不停进程。
        if pending:
            for line in reconcile_unsettled(repo, pr, remind=False):
                print(line)
        for line in reconcile_unsettled(remind=False, skip=(repo, pr), budget=others_budget()):
            print(line)
        known = MP.find_merged(repo, pr, statuses=("merged_unknown",))
        if known:                                          # 核对出来已经合并了（来源不明）：没有可合的，不登记交出（#509 审查 P2-01）
            return _res("gone", f"{name}#{pr} 没合并：账本里它已核对为「已合并、来源不明」（记录 {known['id']}），没有可合的。")
        settled = [m for m in MP.merges() if (m["repo"], str(m["pr"])) == (repo, str(pr)) and m["status"] == "not_merged"]
        if not want and settled:
            # 这个 PR 有过「结果不明、后来结清为没合上」的按策略合并：从此交出它都要写明版本号（#260-P1-01，第 5、6 轮）。
            # 没写版本号的交出命令分不清是看过新版本后的重新交出，还是会话异常恢复后重跑的旧命令；不管旧请求是
            # 这次当场结清的、还是巡视先结清的，都不能拿它给没人看过的版本建立授权。
            closed = settled[-1].get("state_now") == "CLOSED"
            why = ("核对时 PR 已关闭（关着的 PR 不能合；重新打开后要看过现在的版本再交出）" if closed
                   else "核对时 PR 已经换了版本")
            return _res("need_head", f"{name}#{pr} 没合并：这个 PR 有过一次按策略合并结果不明、后来结清为没合上（{why}）。"
                        f"从此交出它都要写明版本号：这次没写，不知道交出的是不是现在这个版本，所以不登记、不合并。"
                        f"看过现在的版本后再交出：merge_act.py auto {name}#{pr}@<版本前缀>")
        return auto_try(repo, pr, by, mo.load_rules(), want=want, register=True)


REVERT_VIEW = ("number,url,state,body,baseRefName,headRefOid,isCrossRepository,headRepository,headRepositoryOwner,"
               "files,changedFiles,createdAt")
REVERT_LIST = 100      # 找已经开出的撤回 PR 时，一次列最近创建的多少个 PR
CLOCK_SLACK = 600      # 秒。比撤回 PR 的创建时间时，GitHub 的时钟和本机的差这么多以内都算正常


def _utc(stamp):
    return dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))


def _revert_mismatch(p, repo, pr, hit, main, orig, since):
    """一个 PR 是不是「撤回 <仓库>#<pr> 的那个撤回 PR」：身份逐项核对（刚开出时、事后认领时共用，#260-P2-03）。
    p 是它的完整信息（REVERT_VIEW），orig 是原 PR 的 files、changedFiles，since 是第一次要开撤回 PR 的时间。
    返回对不上的地方；空列表才算对得上。这里比的改动只是 GitHub 给的文件名和增删行数；内容另由 _revert_content_why 核对。"""
    bad = []
    body = p.get("body") or ""
    if not (hit["id"] in body and f"{repo}#{pr}" in body and str(hit.get("merge_commit")) in body):
        bad.append("正文里的记录号、原 PR 编号、原合并提交号对不全")
    if p.get("baseRefName") != main:
        bad.append(f"目标分支是 {p.get('baseRefName')}，不是 {main}")
    if not same_repo(p, repo):
        bad.append("来源分支不在本仓库")
    if not SHA40.match(str(p.get("headRefOid") or "")):
        bad.append("读不到完整的版本号")
    try:                                                   # 早就有的 PR 后来把正文改成带记录号的，不是这次开出来的
        early = (_utc(since) - _utc(p.get("createdAt"))).total_seconds() > CLOCK_SLACK
    except (TypeError, ValueError):
        early = True
    if early:
        bad.append(f"它的创建时间（{p.get('createdAt') or '读不到'}）早于这次撤回（{str(since)[:16]}），不是这次开出来的")
    want = {f.get("path"): (f.get("deletions") or 0, f.get("additions") or 0) for f in orig.get("files") or []}
    got = {f.get("path"): (f.get("additions") or 0, f.get("deletions") or 0) for f in p.get("files") or []}
    if not want or got != want or orig.get("changedFiles") != len(want) or p.get("changedFiles") != len(got):
        bad.append("改动和原 PR 反过来对不上（文件不一样，或某个文件的增删行数不是原 PR 的减增行数）")
    return bad


def _revert_content_why(path, main, number, head, merge_commit):
    """撤回 PR 的版本 head 是不是「正好把原合并提交倒回去」：按内容核对（#260-P1-07；文件名和增删行数一样、内容不同的
    提交，_revert_mismatch 认不出来）。只取 Git 对象：在项目主目录 fetch 主分支和 refs/pull/<number>/head，不检出、
    不运行里面的任何东西（#190）。要同时成立：
      head 只有一个父提交 B；原合并提交 M 只有一个父提交（squash 合并出来的）；
      M 是 B 的祖先，B 在 origin/<main> 上：撤回提交直接落在主分支的某个提交上，下面没有夹带别的提交；
      以 M 为基、把 M 的父提交合到 B 上得到的树（git revert M 做的就是这个三方合并），等于 head 的树。
    版本号是内容的哈希：核对过的 head 不会再变，之后的合并请求又用 sha 绑着它，所以这里核对的就是会被合进去的东西。
    返回 (原因, 能不能再试)：原因是空字符串才算对得上；对不上的原因照写，能不能再试为 False。这一次做不了的（取对象时
    网络断了、GitHub 还没生成 refs/pull/<号>/head、git 命令出错、倒回去有冲突）原因以「暂时核对不了」开头、能不能再试为
    True：不算对得上，也不记成对不上，下次再跑撤回命令时重新核对（#260 送审前自审：一次网络抖动不该让撤回 PR 永远不能自动合）。"""
    if not (SHA40.match(str(head)) and SHA40.match(str(merge_commit))):
        return "撤回 PR 的版本号或原合并提交号不完整", False

    def holds(older, newer):
        return subprocess.run(["git", "-C", str(path), "merge-base", "--is-ancestor", older, newer],
                              capture_output=True, timeout=120).returncode == 0
    try:
        git_fetch(path, main, f"refs/pull/{number}/head")
        h = git(path, "rev-list", "--parents", "-n", "1", head + "^{commit}").split()
        m = git(path, "rev-list", "--parents", "-n", "1", merge_commit + "^{commit}").split()
        if len(h) != 2:
            return f"撤回 PR 的版本有 {len(h) - 1} 个父提交，不是单独一个撤回提交", False
        if len(m) != 2:
            return f"原合并提交有 {len(m) - 1} 个父提交，不是 squash 合并出来的", False
        if not holds(merge_commit, h[1]):
            return "撤回提交没有落在包含原合并提交的提交上", False
        if not holds(h[1], f"origin/{main}"):
            return f"撤回提交下面夹着不在 {main} 上的提交", False
        want = git(path, "merge-tree", "--write-tree", "--no-messages", f"--merge-base={merge_commit}", h[1], m[1]).split()[0]
        if git(path, "rev-parse", head + "^{tree}") != want:
            return "撤回提交的内容不是正好把原合并倒回去（文件内容对不上）", False
        return "", False
    except (Stop, OSError, IndexError, subprocess.SubprocessError) as e:
        return f"暂时核对不了撤回提交的内容（{clip(getattr(e, 'why', None) or type(e).__name__)}）", True


def _find_revert(repo, hit, since):
    """正文带这条记录号的 PR（号）。用列表接口（实时；正文搜索有索引延迟，搜不到不等于没创建，#260-P2-03）：
    列表从新到旧，要么不满一页（全列到了），要么最旧的一个早于 since（第一次要开撤回 PR 的时间），才算把 since 之后
    创建的都看到了；否则证明不了没漏，抛 Stop。"""
    got = [x for x in gh_read(["pr", "list", "--repo", repo, "--state", "all", "--limit", str(REVERT_LIST),
                               "--json", "number,body,createdAt"], "找已经开出的撤回 PR") if isinstance(x, dict)]
    if len(got) >= REVERT_LIST:
        try:
            complete = min(_utc(x.get("createdAt")) for x in got) < _utc(since) - dt.timedelta(seconds=CLOCK_SLACK)
        except (TypeError, ValueError):
            complete = False
        if not complete:
            raise Stop(f"上次要开撤回 PR 之后新开的 PR 超过 {REVERT_LIST} 个，列不全，证明不了撤回 PR 没开出来", "在电脑上交给 Claude 会话看")
    return [str(x["number"]) for x in got if hit["id"] in (x.get("body") or "")]


def _adopt_revert(repo, pr, hit, path, main, orig, again):
    """上次要开撤回 PR、账本里没有它开出来的记录（超时、断网、GitHub 报错、发起的进程没了）：先找，不重发（#260-P2-03）。
    返回认领到的撤回 PR；返回 None 表示可以重新开；其余情况抛 Stop 停下，脚本不停进程、不重开已关掉的 PR。
    认领：从第一次要开到现在的 PR 列表里，正文带记录号的正好一个；它是这次撤回之后创建的，身份和内容都核对得上，
    而且还开着或已经合并（被关掉的停下交人）。
    重新开要同时满足：本机没有上次那个请求的进程；列表里一个候选都没有；「上次的请求已经结束」有记录（请求返回时记的
    revert_unsure，或这里第一次看到进程不在时记的 revert_quiet），那条记录之后又过了 SETTLE_HOLD（留给已经到了
    GitHub、撤回 PR 还没出现在列表里的请求）。"""
    alive = live_requests("pr revert", f"pr revert {pr} --repo {repo} ", hit["id"])    # 命令行里的正文带着这条记录号
    if alive is None:
        raise Stop("本机进程表查不了，证明不了上一次开撤回 PR 的请求已经停了", "在电脑上交给 Claude 会话看")
    if alive:
        raise Stop(f"上一次开撤回 PR 的请求还在跑（进程号 {'、'.join(map(str, alive))}）",
                   "过几分钟再试；它一直不退的话，在电脑上确认是它之后手动停掉，脚本不会去停")
    since = again["first_at"]
    found = _find_revert(repo, hit, since)
    if len(found) > 1:
        raise Stop(f"找到 {len(found)} 个正文带记录号 {hit['id']} 的 PR（#{'、#'.join(found)}），认不出哪个是撤回 PR",
                   "在电脑上交给 Claude 会话看")
    if found:
        cand = gh_read(["pr", "view", found[0], "--repo", repo, "--json", REVERT_VIEW], "核对找到的撤回 PR")
        bad = _revert_mismatch(cand, repo, pr, hit, main, orig, since)
        if not bad and cand.get("state") not in ("OPEN", "MERGED"):
            raise Stop(f"上次开的撤回 PR #{found[0]} 找到了，但它已经被关掉", "在电脑上看一下是谁、为什么关的：还要撤回就把它重新打开再跑一次，"
                                                                  "或在电脑上另开；脚本不会自己重开或另开")
        if not bad:
            why, retry = _revert_content_why(path, main, found[0], cand["headRefOid"], hit.get("merge_commit"))
            if retry:
                raise Stop(f"找到正文带记录号的 PR #{found[0]}，身份对得上，但{why}", "过几分钟再跑一次同一条命令")
            bad = [why] if why else []
        if bad:
            raise Stop(f"找到正文带记录号的 PR #{found[0]}，但核对不上，不认它是撤回 PR：{'；'.join(bad)}",
                       "在电脑上交给 Claude 会话看")
        rev = {"revert_pr": found[0], "revert_url": cand.get("url"), "reason": again.get("reason"),
               "head_unverified": "事后认领的，没看到它开出时的版本"}
        MP.append({"event": "revert_opened", "id": hit["id"], "repo": repo, "pr": str(pr), "adopted": True, **rev})
        print(f"上次开的撤回 PR 找到了：{rev['revert_url']}。")
        return rev
    wait = f"过 {SETTLE_HOLD // 60} 分钟再试：还找不到才会重新开"
    if not again.get("quiet_at"):
        MP.append({"event": "revert_quiet", "id": hit["id"], "repo": repo, "pr": str(pr)})
        raise Stop("上一次开撤回 PR 没留下结果，GitHub 上还找不到它；刚确认本机已经没有那次请求的进程", wait)
    if not MP.time_ok(again["quiet_at"]) or _age(again["quiet_at"]) < SETTLE_HOLD:       # 时间坏了算不出过了多久：当还没到
        raise Stop("上一次开撤回 PR 结果不明，GitHub 上还找不到它", wait)
    return None


def cmd_revert(ref, reason):
    """撤回一个按策略合并的 PR：只认账本里合并执行器按策略合过的；用 gh pr revert 开撤回 PR（经看门进程，不重试），记进账本。
    auto.revert_auto_merge 开着、策略有效时，撤回 PR 接着按同一套检查合并（它自己的 CI 过了才合），但只合
    「开出当时核对过并记下的那个版本」（revert_head，#260-P1-07）：身份（_revert_mismatch）和内容（_revert_content_why）
    都核对得上才记。之后有了新提交、开出时没核对上、或是事后认领的（没亲眼看到开出时的版本），都不自动合并，说清楚，
    要合得由会话重新交出那个版本（merge_act.py auto）。上次要开、没记下它开出来的，见 _adopt_revert。"""
    m = AUTO_REF.match(ref.strip())
    if not m:
        raise Stop(f"看不懂「{ref}」（要写成 仓库#PR，例如 my-skills#121）", "")
    name, pr, _ = m.groups()
    pr = str(int(pr))                                       # 同 cmd_auto：05 和 5 是同一个 PR
    rules = mo.load_rules()
    try:
        repo, snap = trusted_repo(name)
        gap = coverage(rules, repo, snap)                   # 开撤回 PR 之前就核对覆盖（#493）：退出覆盖的项目不开
        if gap:
            raise Untrusted(gap)
    except Untrusted as e:
        print(f"{name}#{pr} 没撤回：{e}")
        return 3
    with MP.locked():
        hit = MP.find_merged(repo, pr)
        if not hit:
            raise Stop(f"账本里没有按策略合并过 {name}#{pr}（只撤回合并执行器按策略合的，有接口回执为证的）", "")
        if hit["id"] in MP.review_ledger()[1]:              # 上次开没开过撤回 PR 都说不准，再开可能重复（#540 审查 P2-01）
            raise Stop(f"账本里 {name}#{pr} 这条记录（{hit['id']}）对不上，说不准以前开没开过撤回 PR",
                       "在电脑上交给 Claude 会话核对账本（merge_policy.py status），改好后{again}")
        path, main = project_of(repo)
        rev = hit.get("revert")
        if rev:
            print(f"{name}#{pr} 已经开过撤回 PR：{rev.get('revert_url')}（{rev['at'][:16]}）。")
        else:
            at("开撤回 PR")
            orig = gh_read(["pr", "view", str(pr), "--repo", repo, "--json", "files,changedFiles"], "读原 PR 的改动")
            again = hit.get("revert_intent")
            if again:
                rev = _adopt_revert(repo, pr, hit, path, main, orig, again)
        if not rev:
            gap = coverage(rules, repo)                     # 真开撤回 PR 之前再读一次 GitHub 名册（#498 审查 P2-03）：
            if gap:                                         # 入口核过以后名册 PR 可能刚合进去、项目刚冻结
                print(f"{name}#{pr} 没撤回：{gap}")
                return 3
            reason = (reason or "").strip() or "常浩要求撤回"
            body = (f"撤回按策略合并的 {repo}#{pr}（合并提交 `{hit.get('merge_commit')}`，记录 {hit['id']}）。\n\n"
                    f"原因：{reason}\n\n由合并执行器开出（merge_act.py revert，#257）。")
            since = (again or {}).get("first_at") or mo.now()
            MP.append({"event": "revert_intent", "id": hit["id"], "repo": repo, "pr": str(pr), "reason": reason})
            r = _gh_finish(_gh_start([mo.GH, "pr", "revert", str(pr), "--repo", repo, "--body", body]))
            url = PULL_URL.search(r["stdout"] or "")
            if r["returncode"] != 0 or not url:                # 没拿到撤回 PR 的网址：这次请求已经结束，记下来当静默期的起点
                MP.append({"event": "revert_unsure", "id": hit["id"], "repo": repo, "pr": str(pr), "sent": r["launched"],
                           "why": clip(r["why"]), "ended": r.get("ended")})
                stop = gh_stop(r["why"], other="撤回 PR 没开出来")
                stop.state = "不确定撤回 PR 开出来没有（再跑一次会先找，不会重复开）" if r["launched"] \
                    else "没有开出撤回 PR（请求没发出去）"
                raise stop
            rev = {"revert_pr": url.group(1), "revert_url": url.group(0), "reason": reason}
            try:                                           # 马上读它开出时的版本并核对：只有这个版本以后会被自动合并
                born = gh_read(["pr", "view", rev["revert_pr"], "--repo", repo, "--json", REVERT_VIEW], "读撤回 PR 开出时的版本")
                bad = _revert_mismatch(born, repo, pr, hit, main, orig, since)
            except Stop as e:
                born, bad = {}, [f"开出后没读到它（{clip(e.why)}）"]
            retry = False
            if not bad:
                why, retry = _revert_content_why(path, main, rev["revert_pr"], born["headRefOid"], hit.get("merge_commit"))
                bad = [why] if why else []
            if retry:                                      # 身份对得上、内容这次没核成：记下这个版本，下次再跑时再核
                rev["head_pending"], rev["head_unverified"] = born["headRefOid"], bad[0]
            elif bad:
                rev["head_unverified"] = "；".join(bad)
            else:
                rev["revert_head"] = born["headRefOid"]
            MP.append({"event": "revert_opened", "id": hit["id"], "repo": repo, "pr": str(pr), **rev})
            print(f"已开撤回 PR：{url.group(0)}（撤回 {name}#{pr}，原因：{reason}）。已经装机的改动撤回后要不要重装，仍先问常浩。")
        # 接着合撤回 PR；上次停在这一步之前的，再跑一次从这里续上（#260-P2-03）。只合开出当时记下的版本（#260-P1-07）
        if not (MP.auto_conf(rules).get("revert_auto_merge") and MP.active(rules)[0]):
            print("撤回 PR 没有自动合并，等常浩说合并。")
            return 0
        rref = f"{name}#{rev['revert_pr']}"
        how = f"要合：看过它的内容后，由会话交出 merge_act.py auto {rref}，或常浩在电脑上合。"
        want = rev.get("revert_head")
        if not want and rev.get("head_pending"):          # 开出时内容没核成：开出时读到的那个版本，现在再核一次
            why, retry = _revert_content_why(path, main, rev["revert_pr"], rev["head_pending"], hit.get("merge_commit"))
            if retry:
                print(f"撤回 PR 还没合并：{why}。过一会儿再跑一次 merge_act.py revert {name}#{pr} 会接着核对、接着合。")
                return 0
            MP.append({"event": "revert_checked", "id": hit["id"], "repo": repo, "pr": str(pr),
                       **({"revert_head": rev["head_pending"]} if not why else {"head_unverified": why})})
            want = None if why else rev["head_pending"]
            rev = {**rev, "head_unverified": why or None}

        def later(e):
            why = f"在『{e.step}』这一步{e.why}" if isinstance(e, Stop) else str(e)
            return f"撤回 PR 还没合并：{why}。过一会儿再跑一次 merge_act.py revert {name}#{pr} 会接着合，或等常浩说合并。"

        def moved(now):
            return (f"撤回 PR {rref} 在开出之后又有新提交（开出时是 {want[:7]}，现在是 {str(now)[:7]}），不自动合并："
                    f"新版本没有人交出过，要常浩重新决定。{how}")

        try:
            now = gh_read(["pr", "view", rev["revert_pr"], "--repo", repo, "--json", "state,headRefOid"], "看撤回 PR 状态")
        except Stop as e:
            now, unread = None, e
        if now and now.get("state") != "OPEN":
            print("撤回 PR 已经合并。" if now.get("state") == "MERGED" else f"撤回 PR 现在是 {now.get('state')}，没有合并。")
        elif not want:
            print(f"撤回 PR 没有自动合并：没记下它开出时的版本（{rev.get('head_unverified') or '没有记录'}），"
                  f"证明不了现在的版本就是当时开出的。{how}")
        elif now is None:
            print(later(unread))
        elif now.get("headRefOid") != want:
            print(moved(now.get("headRefOid")))
        else:
            try:
                print(auto_try(repo, rev["revert_pr"], f"撤回 {name}#{pr}", rules, want=want, register=True)["text"])
            except (Stop, MP.Rejected) as e:               # 撤回 PR 已经开出、记了账；只是接着合并这一步没做成
                print(moved("另一个版本") if getattr(e, "moved", False) else later(e))     # moved：两次读取之间又被推了新提交
    return 0


def cmd_cards():
    rows = {(r["repo"], r["pr"], r["head_sha"]): r for r in mo.read_rows()}
    left = [c for c in read_cards()["cards"] if not rows.get((c["repo"], str(c["pr"]), c["head"]), {}).get("owner")]
    if not left:
        print("没有等你决定的 PR 卡片。")
    for c in left:
        wait = "  【等你说退回原因】" if c.get("return_asked_at") else ""
        print(f"{card_ref(c['repo'], c['pr'], c['head'])}  {c['tier']} {c['suggestion']}  {c['title']}（{c['sent_at'][:16]}）{wait}")
    return 0


# ---------- 卡片按钮（#78） ----------

def cmd_button(verb, ref, chat):
    """点卡片按钮后由 /card 插件在后台调用。网关回复按钮点击会失败（拿回调 token 当消息号），所以进度和结果都由这里直接发到私聊。
    只认常浩私聊里的点击；同一张卡片同时只跑一个。"""
    if not chat or chat != home_chat():
        print(f"不处理：点击不是来自常浩私聊（{chat or '没有 chat_id'}）")
        return 1
    said = []
    try:                                    # 先认出是哪张卡片：同一张卡片的不同写法（app#05、app#5）要落到同一把锁上（#260-P2-18）
        card = find_card(ref)
        key = card_ref(card["repo"], card["pr"], card["head"])
    except Stop as e:
        card, key, early = None, ref, e
    click = hashlib.sha1(f"{verb} {key} {dt.datetime.now().isoformat()}".encode()).hexdigest()[:16]

    def say(text):                          # lark-cli 的幂等键最长 50 个字符
        send(chat, "text", {"text": text}, f"merge-btn-{click}-{len(said)}")
        said.append(text)

    if card is None:                        # 没发过这张卡片、引用写错：什么都不做，说清楚
        say(fail_text(verb, early))
        return 1
    mo.SHADOW.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w.-]", "_", key)
    lock = open(mo.SHADOW / f"button-{safe}.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        say(f"{key} 已经在处理了，等上一次的结果就好。")
        return 1
    try:
        if verb == "return":
            try:
                card = find_card(ref)       # 拿到锁之后再读一次（卡片记录可能刚被改过）
            except Stop as e:
                say(fail_text("return", e))
                return 1
            say(f"↩️ 退回 {key} 的原因是？直接回「退回 原因」就行，不用引用卡片。")
            ask_return(card)                # 问出去了才打标记
            return 0
        say(f"⏳ 在核对 {key}，稍后告诉你结果。")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["merge", ref])
        say(out.getvalue().strip() or f"没合并：{key} 没有输出")
        return code
    finally:
        lock.close()


def ask_return(card):
    """记下「常浩点了退回、等他说原因」：merge-officer 技能看到他没引用卡片说「退回 原因」时，用 cards 里这个标记认卡片。"""
    def mark(data):
        for c in data["cards"]:
            if (c["repo"], str(c["pr"]), c["head"]) == (card["repo"], str(card["pr"]), card["head"]):
                c["return_asked_at"] = mo.now()

    update_cards(mark)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        """参数写错返回 1：argparse 默认的 2 在 auto 里是「已登记，等一会儿自己会好」（#538 审查 P3-01）。"""
        self.print_usage(sys.stderr)
        self.exit(1, f"参数不对：{message}\n")


def main(argv=None):
    a = Parser(description="飞书一句话合并：按常浩对卡片的回复合并或退回 PR")
    sub = a.add_subparsers(dest="cmd", required=True)
    sub.add_parser("cards")
    m = sub.add_parser("merge")
    m.add_argument("ref")
    r = sub.add_parser("return")
    r.add_argument("ref")
    r.add_argument("reason", nargs="+")
    b = sub.add_parser("button")
    b.add_argument("verb", choices=["merge", "return"])
    b.add_argument("ref")
    b.add_argument("--chat", default="")
    u = sub.add_parser("auto")
    u.add_argument("ref")
    u.add_argument("--by", default="会话")
    u.add_argument("--wait", nargs="?", type=float, const=60, default=0, metavar="分钟")
    v = sub.add_parser("revert")
    v.add_argument("ref")
    v.add_argument("reason", nargs="*")
    a = a.parse_args(argv)
    at("核对版本")
    if a.cmd == "button":
        try:
            return cmd_button(a.verb, a.ref, a.chat)
        except SendError as e:
            print(f"按钮结果没发出去：{e}")
            return 1
    try:
        if a.cmd == "cards":
            return cmd_cards()
        if a.cmd == "merge":
            return with_merge_lock(cmd_merge, a.ref)
        if a.cmd == "auto":
            return cmd_auto(a.ref, a.by, a.wait)
        if a.cmd == "revert":
            return cmd_revert(a.ref, " ".join(a.reason))
        return with_merge_lock(cmd_return, a.ref, " ".join(a.reason))
    except Stop as e:
        if a.cmd in ("auto", "revert"):                  # 这两个不是从卡片来的，不套「再点一次」的说法
            todo = e.how("再跑一次同一条命令")      # 怎么办也要说（原来这两条命令只说了卡在哪、为什么）
            print((f"{a.ref.strip()} 没合并" if a.cmd == "auto" else "没撤回")      # 交出：说清是哪个 PR（第 5 轮审查 P3-01）
                  + f"：在『{e.step}』这一步{e.why}。{e.state}。" + (f"{todo}。" if todo else ""))
            return 1
        print(fail_text(a.cmd, e))
        return 1
    except MP.Rejected as e:
        print((f"{a.ref.strip()} " if a.cmd == "auto" else "") + f"没办成：{e}")
        return 1
    except (mo.GhError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as e:
        stop = Stop(f"本机出错（{type(e).__name__}：{clip(e)}）", "在电脑上交给 Claude 会话看")
        if stop.step in ("执行合并", "合并后回读"):
            stop.verdict, stop.state = UNSURE, "合并命令可能已经发出"
            stop.todo = "先在 GitHub 看一眼 PR 状态，再交给 Claude 会话看"
        if a.cmd == "auto":                                 # 交出：说清是哪个 PR 没合并（第 4 轮审查 P3-01）
            print(f"{a.ref.strip()} " + fail_text("merge", stop))
        else:
            print(fail_text(a.cmd, stop))
        return 1


if __name__ == "__main__":
    sys.exit(main())
