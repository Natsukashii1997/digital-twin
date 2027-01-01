#!/usr/bin/env python3
"""合并官（#61 起影子运行；#257、ADR-016 起按策略合并）：判定 PR，本身只读，不合并、不推送、不改 PR；合并在 merge_act.py。

对名册（projects.json）里活跃仓库的 open PR，按带版本号的 merge_rules.json 给出「建议合并 / 退回 / 问常浩」，
记进 agreement.csv；PR 有了真实结局（合并或关闭）后自动标出是否一致，按风险档（L0–L3）算一致率。
「问常浩」就是例外：L3（v4 起只剩凭据、密钥相关路径，读 merge_sensitive、merge_repo_sensitive）、改定方向文档（direction_docs，v4 清空）、删改已定内容登记表原有的行（append_only_docs；v5 起只拦改写或删掉锁定行、没写档位的行，见 merge_decided）、带 ask_labels 的标签。
判定思路取自 orca/merge_gate.py（在 claude/37-* 分支）：绑定完整 HEAD/base、敏感路径交给人、有硬性问题一律退回
（不能靠「交给人」绕过）；风险档按 docs/DT-ORC/ARCHITECTURE.md 4.2，路径只能上调风险。

一致怎么算：
  - 只比对同一个 HEAD：判定后 PR 又有新提交，旧判定标「取代」，不计入；新 HEAD 另判一次。
  - 建议合并 ↔ 合并、退回 ↔ 关闭 为一致；反过来为不一致。「问常浩」本来就交给人，标「不计」。
  - 历史回填（backfill）事后才判，看不到当时的检查和冲突状态，单列一致率。
  - 按策略合并的（owner 列「策略合并」）是合并官自己促成的结局，不计入一致率。
影子门槛（同类 20 次、一致率 ≥90%）常浩 2026-11-20 废止（ADR-016）；一致率照旧统计，只作观察。

scan 每一轮（定时任务这样跑）：
  1. 判定新的「PR × 版本」，给已关闭的 PR 补结局；
  2. 策略没生效（merge_policy.active 为否）：覆盖范围里（coverage_gap，#489）开着的 PR 版本各发一张卡片，等常浩点（#67）；
     策略生效：只给例外（问常浩）发卡片，其余交给 merge_act.auto_scan 按策略合并（交出过、机械检查全过才合）。
     发没发过按卡片记录算：判定之后才变成例外（加了 needs-info）、或策略后来关了的，下一轮补发；
  3. 策略生效时，发现覆盖仓库的 PR 已经合并、账本里却没有合并执行器的记录，记一条 bypass（没经合并执行器）；
  4. 上次按策略合并结果不明的，只读核对（策略关了也核对）。

用法：
  merge_officer.py [scan] [--verbose]    见上（不带子命令就是 scan；没有要常浩知道的事就不输出）
  merge_officer.py backfill              回填名册仓库的历史 PR（只做一次；已记过的不重复）
  merge_officer.py report [--json]       按风险档报告一致率
  merge_officer.py replay --rules 新.json  用记下的 PR 状态按新旧两版规则重判，给出一致率前后对比（只读）

环境变量：DT_ROSTER 名册；DT_MERGE_RULES 规则文件（默认同目录 merge_rules.json）；DT_SHADOW_DIR 记录目录；
DT_MERGE_DIR 策略记录和合并账本目录（merge_policy.py）；DT_GH 换 gh（自测用）；DT_NOW（ISO 时间）指定现在，自测用；
DT_NO_CARDS 只判定和记录，不发卡片、不按策略合并（自测用）。
"""
import argparse
import base64
import csv
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import merge_decided  # noqa: E402  登记表的改动要不要问（#488）
import netwait  # noqa: E402  唤醒后先等网络（P9）

HERE = Path(__file__).resolve().parent
ROSTER = Path(os.environ.get("DT_ROSTER", "~/Documents/ChatGPT/个人/work/digital-twin/projects.json")).expanduser()
RULES = Path(os.environ.get("DT_MERGE_RULES") or HERE / "merge_rules.json")
SHADOW = Path(os.environ.get("DT_SHADOW_DIR", "~/Library/Application Support/DigitalTwin/shadow")).expanduser()
LEDGER = SHADOW / "agreement.csv"
FACTS = SHADOW / "facts.jsonl"
GH = os.environ.get("DT_GH", "gh")
BJ = dt.timezone(dt.timedelta(hours=8))
TIMEOUT = 60

MERGE, RETURN, ASK = "建议合并", "退回", "问常浩"
MERGED, CLOSED = "合并", "关闭"
POLICY_OWNER = "策略合并"          # agreement.csv 的 owner 列：merge_act 按策略合并的（#257）
TIERS = ("L0", "L1", "L2", "L3")
FIELDS = ["evaluated_at", "source", "repo", "pr", "title", "head_sha", "base_sha", "rules_version",
          "tier", "suggestion", "reasons", "outcome", "outcome_at", "outcome_head", "agree", "owner", "owner_at"]
PR_FIELDS = ("number,title,state,isDraft,mergeable,headRefOid,baseRefOid,labels,files,changedFiles,"
             "isCrossRepository,headRepository,headRepositoryOwner,"
             "statusCheckRollup,body,closingIssuesReferences,mergedAt,closedAt")
END_FIELDS = "number,state,headRefOid,mergedAt,closedAt"
OPEN_LIMIT = 1000        # 每个仓库一次最多取多少个开着的 PR（gh 自己翻页）。原来是 100，超过就漏（#260-P2-10）
SHA = re.compile(r"[0-9a-f]{40}\Z")
CLOSES = re.compile(r"\b(close[sd]?|fix(e[sd])?|resolve[sd]?)\s+(\S+/\S+)?#\d+", re.I)
FAILING = {"FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"}


# 只读的 gh 调用碰到这几种报错时，隔几秒再读多半就好（#537）：网络中途断开；GitHub 自己 5xx；gh 一时取不到本机登录
# （2027-01-01 巡视 8 轮里有仓库报 401 / gh auth login，同一轮别的仓库都正常）。写操作不看这个：发出去了就以回读为准。
NET_ERR = re.compile(r"\bEOF\b|SSL_ERROR_SYSCALL|timed? ?out|connection reset|reset by peer|no such host|"
                     r"could not resolve host|temporary failure in name resolution|dial tcp: lookup|"
                     r"client connection lost|connection refused|GOAWAY|stream error|failed to connect|couldn'?t connect|"
                     r"error connecting to|check your internet connection|HTTP2 framing layer|unexpected disconnect", re.I)
SERVER_ERR = re.compile(r"\bHTTP 5\d\d\b|status code: 5\d\d\b", re.I)
AUTH_ERR = re.compile(r"\b401\b|bad credentials|gh auth login|not logged in|authentication", re.I)


class GhError(Exception):
    """gh 跑不起来、输出不是 JSON 或报错。"""


class Unreachable(str):
    """名册不可信的原因里，只是「这次没读到 GitHub」的那一种（#537）：不等于仓库不在覆盖里，隔一会儿再读就行。
    其余的（本机名册没拉齐、认不出名册仓库、不是合法 JSON）仍是普通字符串。"""


def retryable(text):
    """只读调用的报错值不值得隔几秒再读一次。"""
    return bool(NET_ERR.search(text) or SERVER_ERR.search(text) or AUTH_ERR.search(text))


RATE_ERR = re.compile(r"rate limit", re.I)


def unread(text):
    """只是这次没读到：断网、GitHub 出错、登录偶发失效，还有超出频率限制。限流隔几秒再读没用，所以不算 retryable，
    但同样不能说成「不在覆盖范围」、不能当例外（#538 审查 P2-01）。"""
    return retryable(text) or bool(RATE_ERR.search(text))


def retry_waits():
    """只读调用每次重试前等几秒：DT_GH_RETRY_WAITS，逗号分隔，默认 3、5 秒各一次。"""
    return [float(x) for x in os.environ.get("DT_GH_RETRY_WAITS", "3,5").split(",") if x.strip()]


def now():
    v = os.environ.get("DT_NOW")
    t = dt.datetime.fromisoformat(v) if v else dt.datetime.now(BJ)
    return (t if t.tzinfo else t.replace(tzinfo=BJ)).isoformat(timespec="seconds")


def gh_json(args, what, timeout=None):
    try:
        r = subprocess.run([GH, *args], capture_output=True, text=True, timeout=TIMEOUT if timeout is None else timeout)
    except (OSError, subprocess.SubprocessError) as e:
        raise GhError(f"{what}：gh 跑不起来（{type(e).__name__}）")
    if r.returncode != 0:
        last = ((r.stderr or r.stdout).strip().splitlines() or ["gh 失败"])[-1]
        raise GhError(f"{what}：{last}"[:300])
    try:
        return json.loads(r.stdout)
    except ValueError:
        raise GhError(f"{what}：gh 输出不是 JSON")


def gh_json_retry(args, what):
    """同 gh_json，碰到 retryable 的报错按 retry_waits() 再读；最后还是失败就抛最后一次的 GhError。"""
    for wait in [*retry_waits(), None]:
        try:
            return gh_json(args, what)
        except GhError as e:
            if wait is None or not retryable(str(e).split("：", 1)[-1]):
                raise
            time.sleep(wait)


# ---------- 规则与判定（纯函数） ----------

def load_rules(path=None):
    return parse_rules(Path(path or RULES).read_text(encoding="utf-8"))


def parse_rules(text):
    rules = json.loads(text)
    for k in ("version", "sensitive", "l0_paths", "rule_docs", "l1_max_files", "return_when"):
        if k not in rules:
            raise ValueError(f"规则文件缺少 {k}")
    return rules


def _any(patterns, p):
    return any(re.search(rx, p, re.I) for rx in patterns)


def facts_of(repo, pr):
    """把 gh 的 PR JSON 收成判定要用的状态快照（也是回放的依据）。
    files_total：GitHub 报的改动文件总数（gh 的 files 一次最多给 100 个，对不上就是没看全）；renamed：改名的文件
    （gh 只给新路径，看不到原来的路径）。这两种都判不了有没有碰敏感路径，exception_reasons 按例外处理。
    deleting：删了行的文件，GitHub 没给删除行数的也算进来（只新增不删改的已定内容登记表不算例外，#412）。"""
    checks = []
    total = pr.get("changedFiles")
    owner, _, name = repo.partition("/")
    if pr.get("isCrossRepository") is None:           # 没有来源信息（旧的状态快照，或 GitHub 没给）：记 None
        from_fork = None
    else:                                             # 来源分支就在目标仓库本身才不算外来：三样都对得上（不只看名字）
        from_fork = not (pr.get("isCrossRepository") is False
                         and str((pr.get("headRepositoryOwner") or {}).get("login") or "").lower() == owner.lower()
                         and str((pr.get("headRepository") or {}).get("name") or "").lower() == name.lower())
    for c in pr.get("statusCheckRollup") or []:
        checks.append(str(c.get("conclusion") or c.get("state") or c.get("status") or "").upper())
    return {
        "repo": repo, "pr": pr["number"], "title": pr.get("title") or "",
        "head_sha": pr.get("headRefOid") or "", "base_sha": pr.get("baseRefOid") or "",
        "draft": bool(pr.get("isDraft")), "mergeable": pr.get("mergeable") or "UNKNOWN",
        "labels": sorted(l.get("name", "") for l in pr.get("labels") or []),
        "paths": sorted(f.get("path", "") for f in pr.get("files") or []),
        "files_total": total if isinstance(total, int) and not isinstance(total, bool) else None,
        "renamed": sorted(f.get("path", "") for f in pr.get("files") or [] if f.get("changeType") == "RENAMED"),
        "deleting": sorted(f.get("path", "") for f in pr.get("files") or []
                           if not (isinstance(f.get("deletions"), int) and not isinstance(f.get("deletions"), bool)
                                   and f["deletions"] == 0)),
        "from_fork": from_fork,
        "checks": checks,
        "target": pr.get("baseRefName"), "merge_state": pr.get("mergeStateStatus"),
        "check_details": sorted([str(c.get(k) or "") for k in
                                 ("__typename", "workflowName", "name", "context", "status", "conclusion", "state")]
                                for c in pr.get("statusCheckRollup") or []),
        "closes": bool(pr.get("closingIssuesReferences")) or bool(CLOSES.search(pr.get("body") or "")),
    }


def merge_sensitive(rules, name):
    """判 L3 用的路径表。v4（ADR-016 修订 3）起合并有自己的两张表 merge_sensitive、merge_repo_sensitive（只留凭据、密钥相关）；
    sensitive、repo_sensitive 不动，仍给执行底座发布边界（autoloop_publish）和托管合并用。
    规则文件里没有 merge_ 开头的两项（旧规则、旧测试夹具）就照旧读 sensitive、repo_sensitive。"""
    if "merge_sensitive" in rules or "merge_repo_sensitive" in rules:
        return list(rules.get("merge_sensitive") or []) + list((rules.get("merge_repo_sensitive") or {}).get(name, []))
    return rules["sensitive"] + rules.get("repo_sensitive", {}).get(name, [])


def sensitive_paths(repo, paths, rules):
    """paths 里碰敏感路径的。规则里的 merge_safe_names（v5，#488）是设计变量、用量图表这类名字带 token 的文件名（只比文件名、
    整个对上、分大小写）：只把名字里的 token 这个词去掉再判，所在目录和名字里的其他敏感词（secret、credential）照拦。"""
    sens, safe = merge_sensitive(rules, repo.split("/")[-1]), rules.get("merge_safe_names") or []

    def judged(p):
        head, slash, base = p.rpartition("/")
        return head + slash + re.sub("tokens?", "x", base, flags=re.I) if any(re.fullmatch(rx, base) for rx in safe) else p
    return [p for p in paths if _any(sens, judged(p))]


def tier_of(repo, paths, rules):
    if sensitive_paths(repo, paths, rules):
        return "L3"
    if paths and all(_any(rules["l0_paths"], p) and not _any(rules["rule_docs"], p) for p in paths):
        return "L0"
    return "L1" if len(paths) <= rules["l1_max_files"] else "L2"


def exception_reasons(f, rules):
    """例外（仍然问常浩，不按策略合并）的理由；空列表就是不属于例外。
    L3（敏感路径）、改定方向文档（PRD、架构、ADR、常设授权清单，#257；v3 起全局规则、《工程流程》放开，#412）、
    已定内容登记表（append_only_docs）里删改了原有的行（只新增条目不问，#412）、带 ask_labels 的标签；
    改动文件没看全（超过 gh 一次给的 100 个）或有文件改名（看不到原路径）：判不了有没有碰敏感路径，按碰了处理；
    来自别的仓库（fork）的 PR：仓库是公开的，机制不核对审查结论，外来代码一律问常浩（常浩 2026-11-20 定，#260-P1-05）；
    规则里收窄了 auto.tiers 时，风险档不在里面的也算。
    改动文件总数、来源仓库这两项，现读的状态里有这个键、值却是 None，就是 GitHub 这次没给：核对不了，也按例外交常浩
    （#260-P2-09，不再静默卡着）；旧的状态快照（facts.jsonl 里早先存的）根本没有这两个键，照原来判。"""
    paths = f.get("paths") or []
    ask = []
    tier = tier_of(f["repo"], paths, rules)
    if tier == "L3":
        ask.append("改动敏感路径：" + "、".join(sensitive_paths(f["repo"], paths, rules)[:5]))
    docs = [p for p in paths if _any(rules.get("direction_docs") or [], p)]
    if docs:
        ask.append("改动定方向文档：" + "、".join(docs[:5]))
    deleting = f.get("deleting")                     # 旧的状态快照没有这个键：当成都删改过（看不出来就按例外）
    why = f.get("decided") or {}                    # 逐行比过的登记表（full_facts，#488）：空列表＝只有不用问的改法
    edited = [p for p in paths if _any(rules.get("append_only_docs") or [], p) and (deleting is None or p in deleting)
              and why.get(p) != []]
    if edited:
        rows = [f"「{x}」" for p in edited for x in why.get(p) or []]
        free = "不问的只有新增条目、改「档位：默认值」的行，和旧行末尾只补「哪部分已被 <日期>「<标题>」那行取代，哪部分仍有效」" if rows else "只新增条目才不问"
        ask.append(f"改了或删了已定内容登记表里原有的内容（{free}）：" + "、".join(edited[:5])
                   + (f"，锁定或没写档位的旧行：{'、'.join(rows[:3])}" + (f" 等 {len(rows)} 行" if len(rows) > 3 else "") if rows else ""))
    total, seen = f.get("files_total"), f.get("files_seen", len(paths))     # files_seen：翻页读全的，paths 里多出改名的原路径
    if "files_total" in f and total is None:
        ask.append("GitHub 没给出改动文件总数，核对不了改动文件有没有看全")
    elif total is not None and total != seen:
        ask.append(f"改动文件 {total} 个，只读得到 {seen} 个，看不全有没有敏感路径")
    if f.get("renamed"):
        ask.append("有文件改名，看不到原来的路径：" + "、".join(f["renamed"][:5]))
    if "from_fork" in f and f["from_fork"] is None:
        ask.append("GitHub 没给出 PR 的来源仓库，核对不了是不是外来的 PR")
    elif f.get("from_fork"):
        ask.append("来自别的仓库（fork）的 PR，不是本仓库的分支")
    labels = sorted(set(f.get("labels") or []) & set(rules.get("ask_labels") or []))
    if labels:
        ask.append("标签 " + "、".join(labels))
    tiers = (rules.get("auto") or {}).get("tiers")
    if tiers and not ask and tier not in tiers:
        ask.append(f"风险档 {tier} 不在按策略合并的范围里")
    return ask


# ---------- 放开误拦要的事实（规则 v5，#488；常浩 2027-01-02 定） ----------

FILES_PAGE, FILES_PAGES = 100, 30      # REST 的改动文件列表一页 100 个、最多给 3000 个


def file_on_github(repo, rel, ref, what):
    """GitHub 接口上 repo 里 rel 这个文件在 ref（分支名或提交号）上的原文。读不到、不是文件、解不开抛 GhError。"""
    got = gh_json_retry(["api", "--hostname", "github.com", f"repos/{repo}/contents/{urllib.parse.quote(rel)}?ref={ref}"], f"{what}（{ref}）")
    if not isinstance(got, dict) or got.get("encoding") != "base64" or not isinstance(got.get("content"), str):
        raise GhError(f"{what}：返回的不是文件内容")
    try:
        raw = base64.b64decode(re.sub(r"\s", "", got["content"]), validate=True)   # 非法字符不忽略（第 4 轮审查 P3）
        text = raw.decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        raise GhError(f"{what}：内容解不开")
    # 这个路径要是符号链接，接口照样说 type 是 file、给的是被指的那个文件的内容，只有 sha 是链接自己的（#539 审查 P2-01，
    # 用 torvalds/linux 的 Documentation/Changes 实测）。内容和 sha 对不上就不认
    if got.get("sha") != hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest():
        raise GhError(f"{what}：不是普通文件（内容和它的编号对不上）")
    return text


def pr_files(repo, pr, head):
    """PR 在 head 这个版本的全部改动文件：[(路径, 原路径或空, 删了行没有)]。contents_url 带着版本号，要对得上 head；
    删掉的文件 GitHub 给的是改之前那一版的号（digiworld#229 实测），证明不了，所以整份清单里至少要有一条是 head 的。
    结构不对、版本对不上都抛 GhError：不拿看不全的清单当看全了。"""
    what, out, proved = f"{repo}#{pr} 读改动文件清单", [], False
    for page in range(1, FILES_PAGES + 1):
        got = gh_json_retry(["api", "--hostname", "github.com", f"repos/{repo}/pulls/{pr}/files?per_page={FILES_PAGE}&page={page}"], what)
        if not isinstance(got, list):
            raise GhError(f"{what}：返回的不是列表")
        for x in got:
            name, old, status = (x.get("filename"), x.get("previous_filename"), x.get("status")) if isinstance(x, dict) else (None,) * 3
            ref = str(x.get("contents_url")).rpartition("?ref=")[2] if isinstance(x, dict) else ""
            if (not isinstance(name, str) or not name or not SHA.match(ref) or (ref != head and status != "removed")
                    or (status == "renamed") != (isinstance(old, str) and bool(old))):
                raise GhError(f"{what}：有一条认不出，或不是 {head[:7]} 这个版本的")
            proved = proved or ref == head
            out.append((name, old or "", type(x.get("deletions")) is not int or x["deletions"] != 0 or status in ("removed", "renamed")))
        if len(got) < FILES_PAGE:
            break
    if not proved:
        raise GhError(f"{what}：没有一条能证明是 {head[:7]} 这个版本的")
    return out


def full_facts(repo, p, rules):
    """facts_of，再补上规则放开误拦要看的事实；规则里没写这几项（v4 及以前）就和 facts_of 一模一样。
      full_files：有文件改名、或超过 gh 一次给的 100 个，改从 REST 接口读全：改名的新旧路径都算进 paths；个数对不上仍按没看全办。
      decided_edits：登记表有删改的，按 PR 分叉点和 HEAD 两版内容逐行比（merge_decided）。
    relaxed 记下这次靠放开才不问的是什么，进账本和日报。只是这次没读到（断网等）抛 GhError，调用方隔一会儿再来；
    别的读不到，照没放开时那样按例外问常浩。"""
    f = facts_of(repo, p)
    head, base, relaxed = f["head_sha"], f["base_sha"], []
    if not (SHA.match(head) and SHA.match(base)):
        return f
    try:
        if rules.get("full_files") and f["files_total"] is not None and (f["renamed"] or f["files_total"] != len(f["paths"])):
            files = pr_files(repo, f["pr"], head)
            if len(files) == f["files_total"] and set(f["paths"]) <= {n for n, _, _ in files}:
                moved = [(old, n) for n, old, _ in files if old]
                f.update(paths=sorted({x for n, old, _ in files for x in (n, old) if x}), files_seen=len(files), renamed=[],
                         deleting=sorted({x for n, old, gone in files if gone for x in (n, old) if x}))
                if moved:
                    relaxed.append(f"{len(moved)} 个文件改名，新旧路径都查过")
                if len(files) > 100:
                    relaxed.append(f"改了 {len(files)} 个文件，翻页读全了")
        edited = [x for x in f["paths"] if x in f["deleting"] and _any(rules.get("append_only_docs") or [], x)]
        if edited and rules.get("decided_edits"):
            got = gh_json_retry(["api", "--hostname", "github.com", f"repos/{repo}/compare/{base}...{head}", "--jq",
                                 "{sha: .merge_base_commit.sha}"], f"{repo}#{f['pr']} 找分叉点")
            fork = got.get("sha") if isinstance(got, dict) else None
            if not SHA.match(str(fork)):
                raise GhError("分叉点认不出")
            f["decided"] = {}
            for x in edited:
                ask, fine = merge_decided.problems(*(file_on_github(repo, x, ref, f"读 {x}") for ref in (fork, head)))
                f["decided"][x] = ask
                relaxed += [] if ask else [f"{x} {t}" for t in fine or ["只动了空行或行尾空白"]]
    except GhError as e:
        if unread(str(e).split("：", 1)[-1]):
            raise
    if rules.get("merge_safe_names"):
        plain = {k: v for k, v in rules.items() if k != "merge_safe_names"}
        relaxed += [f"名字带 token 的样式或图表：{x}" for x in sensitive_paths(repo, f["paths"], plain)
                    if not sensitive_paths(repo, [x], rules)]
    if relaxed:
        f["relaxed"] = relaxed
    return f


def decision_evidence(f, reasons):
    """卡片缓存与日报共用。检查顺序、网址和运行时间不改变证据，名称和结果会改变。"""
    basis = {k: f.get(k) for k in ("repo", "pr", "head_sha", "base_sha", "target", "draft", "closes",
                                   "mergeable", "merge_state", "check_details")}
    basis["exceptions"] = sorted(reasons)
    return hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()


def malformed(f):
    """PR 状态本身不对（缺完整 SHA、没有改动文件、路径不合法）：判退回；按策略合并时这几条一律不合。"""
    out = []
    if not (SHA.match(f.get("head_sha") or "") and SHA.match(f.get("base_sha") or "")):
        out.append("缺少完整 40 位 HEAD/base SHA")
    paths = f.get("paths") or []
    if not paths:
        out.append("没有改动文件")
    bad = [p for p in paths if not p or p.startswith("/") or ".." in p.split("/")]
    if bad:
        out.append("改动路径不合法：" + "、".join(bad[:3]))
    return out


def evaluate(f, rules):
    """返回 (风险档, 建议, 理由列表)；不改动入参。有退回理由时一律退回。"""
    ret = malformed(f)
    rw = rules["return_when"]
    paths = f.get("paths") or []
    tier = tier_of(f["repo"], paths, rules)
    if rw.get("draft") and f.get("draft"):
        ret.append("还是草稿")
    if rw.get("conflicting") and f.get("mergeable") == "CONFLICTING":
        ret.append("和 base 有冲突")
    failing = [c for c in f.get("checks") or [] if c in FAILING]
    if rw.get("failing_checks") and failing:
        ret.append(f"检查没过（{len(failing)} 项）")
    if rw.get("missing_closes") and not f.get("closes"):
        ret.append("正文没有 Closes #号")
    ask = exception_reasons(f, rules)
    if ret:
        return tier, RETURN, ret + ask
    if ask:
        return tier, ASK, ask
    return tier, MERGE, []


def judge(suggestion, head, outcome, outcome_head):
    """一个判定和真实结局比：是 / 否 / 不计（问常浩）/ 取代（之后又有新提交）/ 空（还没结局）。"""
    if outcome not in (MERGED, CLOSED):
        return ""
    if head != outcome_head:
        return "取代"
    if suggestion == ASK:
        return "不计"
    return "是" if (suggestion == MERGE) == (outcome == MERGED) else "否"


def rates(rows):
    """rows 里每条要有 source、tier、agree。按档算 live 与 backfill 的一致率（只作观察，ADR-016 起不再有放权门槛）。
    按策略合并的行（owner=策略合并）不算：那个结局是合并官自己促成的。"""
    rows = [r for r in rows if r.get("owner") != POLICY_OWNER]
    out = {}
    for t in TIERS:
        d = {"tier": t}
        for src in ("live", "backfill"):
            rs = [r for r in rows if r["tier"] == t and r["source"] == src]
            n = sum(1 for r in rs if r["agree"] in ("是", "否"))
            yes = sum(1 for r in rs if r["agree"] == "是")
            d[src] = {"n": n, "agree": yes, "rate": (yes / n) if n else None,
                      "return_agree": sum(1 for r in rs if r["agree"] == "是" and r["suggestion"] == RETURN),
                      "ask": sum(1 for r in rs if r["suggestion"] == ASK),
                      "pending": sum(1 for r in rs if not r["agree"]),
                      "superseded": sum(1 for r in rs if r["agree"] == "取代")}
        out[t] = d
    return out


# ---------- 记录 ----------

def read_rows():
    if not LEDGER.exists():
        return []
    with LEDGER.open(encoding="utf-8", newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def write_rows(rows):
    SHADOW.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=SHADOW, prefix=".agreement-", suffix=".csv")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})
    os.replace(tmp, LEDGER)


def read_facts():
    out = {}
    if FACTS.exists():
        for line in FACTS.read_text(encoding="utf-8").split("\n"):   # 只认 \n：PR 标题里有 U+2028 时 splitlines 会把一条记录切断（#539）
            try:
                f = json.loads(line)
            except ValueError:
                continue
            out[(f["repo"], str(f["pr"]), f["head_sha"])] = f
    return out


def append_facts(facts):
    if not facts:
        return
    SHADOW.mkdir(parents=True, exist_ok=True)
    with FACTS.open("a", encoding="utf-8") as fh:
        for f in facts:
            fh.write(json.dumps(f, ensure_ascii=False, sort_keys=True) + "\n")


def active_repos():
    projects = json.loads(ROSTER.read_text(encoding="utf-8"))["projects"]
    return [p["github"] for p in projects if p.get("category") == "活跃" and p.get("github")]


def _active(projects):
    return [p["github"] for p in projects if p.get("category") == "活跃" and p.get("github")]


def _git_out(d, *args, timeout=30):
    r = subprocess.run(["git", "-C", d, *args], capture_output=True, text=True, timeout=timeout)
    return r.stdout if r.returncode == 0 else None


def github_repo(url):
    """严格解析 GitHub 仓库地址，返回 owner/repo，认不出返回空串（#490 第 3 轮审查）：主机名必须正好是 github.com；
    只认 https://[用户[:令牌]@]github.com/o/r[.git]、ssh://git@github.com/o/r[.git]、git@github.com:o/r[.git] 三种，带端口、
    多一层路径、notgithub.com 这类都不认。"""
    url, name = (url or "").strip(), r"[\w.-]+"
    m = re.fullmatch(rf"git@github\.com:({name})/({name})", url)
    if m:
        owner, repo = m[1], m[2]
    else:
        try:
            u = urllib.parse.urlsplit(url)
            port = u.port
        except ValueError:
            return ""
        parts = u.path.strip("/").split("/")
        if u.scheme not in ("https", "ssh") or u.hostname != "github.com" or port is not None or u.query or u.fragment \
                or len(parts) != 2 or not all(re.fullmatch(name, x) for x in parts):
            return ""
        owner, repo = parts
    repo = repo[:-4] if repo.endswith(".git") else repo
    return f"{owner}/{repo}" if owner and repo and repo not in (".", "..") else ""


def roster_source():
    """（名册所在仓库的完整名, 名册在仓库里的相对路径, 认不出的原因）。按名册目录的 git 远端认（#490 第 2、3 轮审查 P1-01），
    不读名册里能被 PR 改掉的字段；origin 有几个地址、不是 github.com 上的仓库都按认不出办，调用方一律按不可信停。"""
    d = str(ROSTER.parent)
    try:
        urls, prefix = _git_out(d, "config", "--get-all", "remote.origin.url"), _git_out(d, "rev-parse", "--show-prefix")
    except (OSError, subprocess.SubprocessError) as e:
        return "", "", f"读不了项目名册所在的仓库（{type(e).__name__}）"
    urls = (urls or "").split()
    repo = github_repo(urls[0]) if len(urls) == 1 else ""
    if not repo or prefix is None:
        return "", "", "认不出项目名册所在的 GitHub 仓库（名册目录的 origin 不是唯一一个 github.com 上的仓库地址）"
    return repo, prefix.strip() + ROSTER.name, ""


def roster_on_github(repo, rel, ref):
    """从 GitHub 接口读名册在 ref（分支名或提交号）上的原文（#490 第 3 轮审查 P1-01）。走 gh api，不经本机 git 的 fetch 配置、
    地址改写和远端跟踪分支，读到的就是 GitHub 上那个仓库那一版的内容。读不到抛 GhError。"""
    return file_on_github(repo, rel, ref, "读 GitHub 上的项目名册")


def trusted_roster():
    """（项目列表, 不可信的原因）。覆盖范围只认 GitHub 上 main 最新的名册（#489 审查 P1-01，第 2、3 轮）：每次从 GitHub 接口读，
    读不到就不可信（原因是 Unreachable：网络断了、GitHub 出错，#537）；本机名册和读到的逐字节一致才用。本机没提交、没推送、没拉齐，或 GitHub 上已经冻结、删掉某个项目而
    本机还是旧的，都不按它覆盖。"""
    repo, rel, why = roster_source()
    if why:
        return [], why
    try:
        local = ROSTER.read_text(encoding="utf-8")
        latest = roster_on_github(repo, rel, "main")
    except OSError as e:
        return [], f"读不了本机的项目名册（{type(e).__name__}）"
    except GhError as e:
        why = str(e).split("：", 1)[-1]
        return [], (Unreachable if unread(why) else str)(f"取不到 GitHub 上最新的项目名册（{why}），先不按名册合并")
    if latest != local:
        return [], "本机项目名册和 GitHub 上最新的不一致（有没提交、没推送或没拉齐的改动），先拉齐名册"
    try:
        return json.loads(local)["projects"], ""
    except (ValueError, KeyError, TypeError):
        return [], "项目名册不是合法的 JSON"


# 合并执行器从名册读的字段（覆盖判断、本机目录、目标分支；required_checks 见 roster_checks）；执行器新读一个字段要加进来
EXEC_FIELDS = ("github", "category", "path", "main", "required_checks")


def valid_checks(v):
    """名册里 required_checks 的写法对不对：非空列表，每项正好是 {"context": 检查名, "app_id": 发它的应用号}。"""
    return (isinstance(v, list) and bool(v) and all(
        isinstance(c, dict) and set(c) == {"context", "app_id"} and isinstance(c["context"], str) and c["context"].strip()
        and type(c["app_id"]) is int and c["app_id"] > 0 for c in v))


def roster_checks(repo):
    """（必过检查列表, 没有的原因）。给 GitHub 不提供分支保护的仓库用（免费账号的私有仓库，#537）：合进主分支前哪几项检查
    必须真的成功、由哪个应用发，由名册登记。只认 GitHub 上最新的名册（trusted_roster）；改它的名册 PR 要常浩回「合并」（EXEC_FIELDS）。"""
    projects, why = trusted_roster()
    if why:
        return None, why
    hit, why = resolve_repo(projects, repo)
    if not hit:
        return None, why
    checks = hit.get("required_checks")
    if checks is None:
        return None, "项目名册也没登记它的 required_checks"
    if not valid_checks(checks):
        return None, "项目名册里它的 required_checks 写法不对（要是非空列表，每项写明检查名 context 和应用号 app_id）"
    return checks, ""


def _exec_view(projects):
    """（按完整仓库名小写 → 执行配置, 重复登记的仓库）。按 github 认项目（#490 第 4 轮审查），id 可以随便改，不当身份用。"""
    view, dup = {}, set()
    for p in projects:
        g = (p.get("github") or "").lower()
        if g:
            if g in view:
                dup.add(g)
            view[g] = {k: p.get(k) for k in EXEC_FIELDS}
    return view, dup


def roster_changes(rules, before, after):
    """名册改动里要常浩确认的（#489 审查 P1-01，#490 第 3、4 轮）：覆盖范围有任何变化（新增、冻结转活跃、冻结、删除、改仓库），
    或覆盖中项目的执行配置（EXEC_FIELDS：github、category、path、main、required_checks）变了。项目按完整仓库名对照，不按可改的 id；
    同一个仓库在名册里登记两次、或原来登记两次的少了一条（有歧义的短名会重新能解析，#493）也要确认。
    排除名单里本来不覆盖的项目、只改说明的，照常。返回理由列表。"""
    b_cov, a_cov = {r.lower() for r in covered_in(rules, before)}, {r.lower() for r in covered_in(rules, after)}
    (b_view, b_dup), (a_view, a_dup) = _exec_view(before), _exec_view(after)
    out = []
    if a_cov - b_cov:
        out.append(f"合并执行器会多覆盖 {'、'.join(sorted(a_cov - b_cov))}：新项目准入要常浩确认")
        for g in sorted(a_cov - b_cov):                     # 它自带的必过检查登记一并生效，说出来（#538 审查 P3-05）
            need = a_view[g].get("required_checks")
            if need:
                names = "、".join(str(c.get("context")) if isinstance(c, dict) else str(c) for c in need) if isinstance(need, list) else str(need)
                out.append(f"{g} 自带必过检查登记（{names}），准入后私有仓库按它合：一并确认")
    if b_cov - a_cov:
        out.append(f"合并执行器会不再覆盖 {'、'.join(sorted(b_cov - a_cov))}：退出覆盖要常浩确认")
    moved = sorted(g for g in b_cov & a_cov if b_view.get(g) != a_view.get(g))
    if moved:
        out.append(f"改了覆盖中项目 {'、'.join(moved)} 的执行配置（{'、'.join(EXEC_FIELDS)}）：要常浩确认")
    dup = sorted(a_dup - b_dup)
    if dup:
        out.append(f"名册里 {'、'.join(dup)} 登记了不止一次：要常浩确认")
    gone = sorted(b_dup - a_dup)
    if gone:
        out.append(f"名册里 {'、'.join(gone)} 不再重复登记（原来登记了不止一次）：要常浩确认")
    return out


def resolve_repo(projects, ref):
    """（名册条目, 认不出的原因）：完整名精确对；短名只在名册里唯一时才认，同短名几个仓库一律不认（#490 审查 P2-01）。"""
    want = (ref or "").lower()
    hits = [p for p in projects if p.get("github") and
            (p["github"].lower() == want if "/" in want else p["github"].split("/")[-1].lower() == want)]
    if len(hits) > 1:
        return None, f"名册里有 {len(hits)} 个仓库都叫 {want}（{'、'.join(p['github'] for p in hits)}），要写完整仓库名"
    return (hits[0], "") if hits else (None, f"名册里没有 {ref}")


def roster_gap(rules, projects, repo):
    """按给定的名册判覆盖（#489）：活跃、登记了 GitHub、属于 act.owner 账号、不在 act.exclude 里的项目覆盖；覆盖就返回空串。
    repo 写完整名就按完整名精确对；写短名只在名册里唯一时才认，同短名有几个仓库的一律不认（审查 P2-01）。"""
    act = rules.get("act") or {}
    owner = (act.get("owner") or "").lower()
    want = (repo or "").lower()
    name = want.split("/")[-1]
    head = "这个仓库不在合并执行器覆盖范围里："
    for skip, why in (act.get("exclude") or {}).items():
        if skip.lower() == name:
            return head + why
    active = _active(projects)
    hits = [f for f in active if (f.lower() == want if "/" in want else f.split("/")[-1].lower() == name)]
    if len(hits) > 1:
        return head + f"名册里有 {len(hits)} 个活跃项目都叫 {name}（{'、'.join(hits)}），要写完整仓库名"
    if not hits:
        return head + "项目名册（projects.json）里没有这个活跃项目"
    if not owner or hits[0].split("/")[0].lower() != owner:
        return head + f"不属于 {act.get('owner') or '（规则没写 act.owner）'} 账号"
    return ""


def covered_in(rules, projects):
    return [r for r in _active(projects) if not roster_gap(rules, projects, r)]


def coverage_gap(rules, repo, snap=None):
    """合并执行器为什么不覆盖这个仓库（#489）；覆盖就返回空串。覆盖范围按规则定、不按名单，名册只认可信版本（trusted_roster）；
    snap 给同一轮里事先取好的 trusted_roster() 结果，免得每个仓库都 fetch 一次。新项目进名册就覆盖，不用改规则、不用重签；
    但让覆盖变大的名册改动本身不按策略合并（merge_act.roster_growth）。没有 CI 的仓库照样合不了。"""
    projects, why = snap or trusted_roster()
    return f"这个仓库不在合并执行器覆盖范围里：{why}" if why else roster_gap(rules, projects, repo)


def covered_repos(rules):
    """合并执行器现在覆盖的仓库（完整名），给状态和日报看；名册不可信时为空。"""
    projects, why = trusted_roster()
    return [] if why else covered_in(rules, projects)


def new_row(f, rules, source, at):
    tier, sug, why = evaluate(f, rules)
    return {"evaluated_at": at, "source": source, "repo": f["repo"], "pr": str(f["pr"]), "title": f["title"],
            "head_sha": f["head_sha"], "base_sha": f["base_sha"], "rules_version": rules["version"],
            "tier": tier, "suggestion": sug, "reasons": "；".join(why),
            "outcome": "", "outcome_at": "", "outcome_head": "", "agree": ""}


def settle(row, end):
    state = end.get("state")
    if state not in ("MERGED", "CLOSED"):
        return False
    row["outcome"] = MERGED if state == "MERGED" else CLOSED
    row["outcome_at"] = end.get("mergedAt") or end.get("closedAt") or ""
    row["outcome_head"] = end.get("headRefOid") or ""
    row["agree"] = judge(row["suggestion"], row["head_sha"], row["outcome"], row["outcome_head"])
    return True


# ---------- 命令 ----------

class UnverifiedHead(GhError):
    """有 PR 但本轮尚无版本依据，留待后续核实。"""

    def __init__(self, repo, pr):
        super().__init__(f"{repo}#{pr} 缺完整版本")
        self.pr = pr


def patrol_read(args, what, budget):
    """只重试巡视的只读请求。每次最多追加两次，整轮共用网络等待预算。"""
    for attempt in range(3):
        try:
            return gh_json(args, what, timeout=20)
        except GhError as e:
            if attempt == 2 or not (netwait.is_net_error(str(e)) or retryable(str(e))) or not budget.retry():
                raise


def _time(stamp):
    value = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("时间缺时区")
    return value


def _merged_since(start, previous, at):
    # 取巡视开始时刻，留出搜索索引延迟；时钟回拨、换签、无记录都从签署时刻查起。
    floor = _time(start)
    if previous and _time(previous) <= _time(at):
        floor = max(floor, _time(previous) - dt.timedelta(days=1))
    return floor.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _discover(repo, budget, since, audit_errors=None):
    def listing(state, fields, extra=()):
        data = patrol_read(["pr", "list", "--repo", repo, "--state", state, "--limit", str(OPEN_LIMIT),
                            "--json", fields, *extra], f"{repo} 取 {state} PR", budget)
        if not isinstance(data, list) or (state == "open" and len(data) >= OPEN_LIMIT):
            raise GhError(f"{repo} 的 {state} PR 列表不全或达到 {OPEN_LIMIT} 条上限")
        seen = set()
        for p in data:
            if (not isinstance(p, dict) or p.get("state") != state.upper()
                    or type(p.get("number")) is not int or p["number"] <= 0 or p["number"] in seen):
                raise GhError(f"{repo} 的 {state} PR 列表无法核实")
            if not SHA.fullmatch(p.get("headRefOid") or ""):
                raise UnverifiedHead(repo, p["number"])
            seen.add(p["number"])
        return data

    def merged_window(lo, hi=None):
        def utc(t):
            return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        query = ">=" + utc(lo) if hi is None else utc(lo) + ".." + utc(hi)
        page = listing("merged", END_FIELDS + ",title", ["--search", "merged:" + query])
        if len(page) < OPEN_LIMIT:
            return page
        # GitHub 搜索有硬上限。按整秒拆成不重叠的闭区间，任一片失败就整仓重读。
        hi = hi or _time(now())
        if hi <= lo:
            raise GhError(f"{repo} 同一秒合并记录达到上限，无法核实")
        mid = lo + dt.timedelta(seconds=int((hi - lo).total_seconds()) // 2)
        return merged_window(lo, mid) + merged_window(mid + dt.timedelta(seconds=1), hi)

    rules = load_rules()
    opened = [full_facts(repo, p, rules) for p in listing("open", PR_FIELDS + ",baseRefName,mergeStateStatus")]
    merged = {}
    if since:
        try:
            for p in merged_window(_time(since)):
                stamp = p.get("mergedAt") or p.get("closedAt")
                if not stamp or _time(stamp) >= _time(since):
                    merged[p["number"]] = p          # 缺时间的交给 record_bypasses 记待核，不能当没合
        except (GhError, TypeError, ValueError, AttributeError) as e:
            if audit_errors is None:
                raise
            audit_errors.append(str(e) if isinstance(e, GhError) else f"{repo} 合并时间读不全")
            merged = {}                              # 不耽误这个仓库开着的 PR
    return [f for f in opened if f["pr"] not in merged], list(merged.values())


def _gaps(repo, ends, rows):
    """补合并的事实，不伪造影子意见。即便上轮在写完 CSV 后中断，也能靠合并列表补账。"""
    known = {(r["pr"], r["head_sha"]): r for r in rows if r["repo"] == repo}
    handled = {r["pr"] for r in rows if r["repo"] == repo and r.get("owner") in (MERGED, POLICY_OWNER)}
    for p in ends:
        pr, head = str(p["number"]), p["headRefOid"]
        if pr not in handled:
            r = known.get((pr, head), {"repo": repo, "pr": pr, "head_sha": "", "title": p.get("title", "")})
            yield {**r, "outcome": MERGED, "outcome_at": p.get("mergedAt") or p.get("closedAt") or "",
                   "outcome_head": head}


def _save_patrol(report):
    import merge_policy as mp
    mp._write(SHADOW / "patrol.json", json.dumps(report, ensure_ascii=False) + "\n")
    with (SHADOW / "patrol.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps(report, ensure_ascii=False) + "\n")


def cmd_scan(verbose=False):
    import merge_policy as mp
    # 同时只让一轮巡视读取和写入；这把锁不挡会话交出。状态与是否通知分别记。
    try:
        with mp.locked(0, "patrol.lock"):
            return scan(verbose, act=not os.environ.get("DT_NO_CARDS"))
    except mp.Rejected as e:
        print(f"合并官未完成巡视：{e}")
        return 1


def scan(verbose, act):
    import merge_policy as mp
    at = now()
    prior = mp._read_json(SHADOW / "patrol.json", dict)
    report = {"at": at, "status": "not_started", "complete": dict(prior.get("complete", {})),
              "failed": {}, "notice": "none", "audit": prior.get("audit", {})}
    try:
        # 飞书不可用不应阻止读取 GitHub；只有需要发卡片时才检查通知通道。
        netwait.guard("merge-officer", ("github",), "合并官这一轮", quiet_hours=6)
        report["status"] = "partial"
        return _patrol(verbose, act, report)
    finally:
        _save_patrol(report)


def _patrol(verbose, act, report):
    import merge_policy as mp
    rules = load_rules()
    signed = mp.active(rules) if act else (False, "", None)
    start = signed[2]["signed_at"] if signed[0] else None
    budget = netwait.Budget(limit=min(30, netwait.wait_seconds()), interval=2)
    found, errors = {}, []
    at = report["at"]
    for repo in active_repos():
        prior = report["audit"].get(repo, {})
        previous = prior.get("through") if prior.get("start") == start else None
        try:
            since = _merged_since(start, previous, at) if start else None
            audit_errors = []
            found[repo] = _discover(repo, budget, since, audit_errors)
            if audit_errors:
                report["failed"][repo] = "merged"
                errors.extend(audit_errors)
        except UnverifiedHead as e:
            report["failed"][repo] = "unknown_head"
            if not mp.unsettled(repo, e.pr):
                errors.append(str(e))
        except (GhError, TypeError, KeyError, ValueError, AttributeError) as e:
            report["failed"][repo] = "discovery"
            errors.append(str(e) if isinstance(e, GhError) else f"{repo} PR 数据不完整")
    # 批量读取不持有合并锁。进锁后重读策略、名册、交出和判定账本。
    with mp.locked():
        if (set(active_repos()) != set(found) | set(report["failed"]) or rules != load_rules()
                or (act and mp.active(rules) != signed)):
            raise GhError("巡视期间名册或策略变化，等待下一轮重查")
        return _apply_scan(verbose, act, rules, found, report, errors, start)


def _apply_scan(verbose, act, rules, found, report, errors, start):
    import merge_policy as mp
    rows = read_rows()
    seen = {(r["repo"], r["pr"], r["head_sha"]) for r in rows}
    at, added, facts, open_now, settled = report["at"], [], [], [], []
    already_done = {(r["repo"], r["pr"]) for r in rows if r.get("outcome") == MERGED or r.get("owner") in (MERGED, POLICY_OWNER)}
    for repo, (opened, merged) in found.items():
        settled.extend(_gaps(repo, merged, rows))
        for f in opened:
            if (repo, str(f["pr"])) in already_done:
                continue
            open_now.append(f)
            if (repo, str(f["pr"]), f["head_sha"]) in seen:
                continue
            row = new_row(f, rules, "live", at)
            rows.append(row)
            added.append(row)
            facts.append(f)
            seen.add((repo, row["pr"], row["head_sha"]))
        open_nums = {str(f["pr"]) for f in opened}
        pending = [r for r in rows if r["repo"] == repo and not r["outcome"] and r["pr"] not in open_nums]
        confirmed = {str(p["number"]): p for p in merged}
        for r in pending:
            if r["pr"] in confirmed and settle(r, confirmed[r["pr"]]):
                settled.append(r)
        pending = [r for r in pending if not r["outcome"]]
        if not pending:
            continue
        try:
            ends = gh_json(["pr", "list", "--repo", repo, "--state", "all", "--limit", "300", "--json", END_FIELDS],
                           f"{repo} 取 PR 结局")
        except GhError as e:
            report["failed"][repo] = "outcomes"
            errors.append(str(e))
            continue
        by = {str(e["number"]): e for e in ends}
        for r in pending:
            end = by.get(r["pr"])
            if end is None:
                try:
                    end = gh_json(["pr", "view", r["pr"], "--repo", repo, "--json", END_FIELDS], f"{repo}#{r['pr']} 取结局")
                except GhError as e:
                    report["failed"][repo] = "outcomes"
                    errors.append(str(e))
                    continue
            if settle(r, end):
                settled.append(r)
    live = set(active_repos())
    for r in rows:                                     # 看到过开着、项目后来冻结或移出名册的 PR：只读补结局（#498 审查 P1-01），
        if r["outcome"] or r["repo"] in live:          # 合的时候在覆盖里的照样要记绕过；读不到下一轮再试
            continue
        try:
            end = gh_json(["pr", "view", r["pr"], "--repo", r["repo"], "--json", END_FIELDS], f"{r['repo']}#{r['pr']} 取结局")
        except GhError as e:
            if not re.search(r"HTTP 404", str(e)):       # 仓库删了（404）才不报；权限、网络等照样报出来（#498 第 3 轮审查）
                errors.append(str(e))
            continue
        if settle(r, end):
            settled.append(r)
    append_facts(facts)
    write_rows(rows)
    scan_errors = bool(errors)
    said = []
    if act:
        import merge_act
        on = mp.active(rules)[0]
        # 该有卡片的：策略没生效时每个开着的 PR 版本；策略生效时只有例外（#257）。按例外理由判，不按「问常浩」判：
        # 例外同时有退回理由时建议是「退回」，照样要发。看的是这一轮读到的全部 open PR，不只是新版本（#260-P2-05）：
        # 判定过之后才加上 needs-info、或策略后来关了的，也补一张；发过的 send_cards 自己跳过。补发的卡片按现在的状态
        # 写建议和理由，判定记录里那一行不改（同一个版本只判一次）。
        by_key = {(f["repo"], str(f["pr"]), f["head_sha"]): f for f in open_now}
        row_by = {(r["repo"], r["pr"], r["head_sha"]): r for r in rows}
        fresh = {(r["repo"], r["pr"], r["head_sha"]) for r in added}
        cards = []
        for key, f in by_key.items():
            r = row_by.get(key)
            if r is None or (on and not exception_reasons(f, rules)):
                continue
            if key not in fresh:
                tier, sug, why = evaluate(f, rules)
                r = {**r, "tier": tier, "suggestion": sug, "reasons": "；".join(why)}
            cards.append(r)
        if cards:
            try:
                issues = merge_act.send_cards(cards, by_key)
                report["notice"] = "failed" if issues else "checked"
                errors.extend(issues)
            except (netwait.NotReady, OSError, ValueError, merge_act.Stop) as e:
                report["notice"] = "failed"
                errors.append(f"卡片未确认：{e}")
        # 策略没生效也核对上次结果不明的合并（只读）：合并命令已经发过，不能因为关了开关就一直挂着
        said = merge_act.auto_scan(rules, open_now, settled) if on else merge_act.reconcile_unsettled()
    if start:
        if mp.ledger_problem():
            report["failed"].update({repo: "ledger" for repo in found})
        for m in mp.unsettled():
            if m["repo"] in found:
                report["failed"][m["repo"]] = "unsettled"
        for repo, _ in mp.unknown_bypasses():
            if repo in found:
                report["failed"][repo] = "coverage"
    for repo in found:
        if repo not in report["failed"]:
            report["complete"][repo] = at
            if start:
                report["audit"][repo] = {"start": start, "through": at}
    if not report["failed"] and not scan_errors:
        report["status"] = "complete"
    if verbose:
        for r in added:
            print(f"{r['repo']}#{r['pr']} {r['tier']} {r['suggestion']}  {r['title'][:40]}"
                  + (f"（{r['reasons']}）" if r["reasons"] else ""))
        print(f"新判定 {len(added)} 条，记录在 {LEDGER}")
    for line in said:                        # 要常浩知道的：结果不明、被上限拦下（合成功的进日报，不在这里说）
        print(line)
    for e in errors:
        print(f"合并官：{e}")
    return 1 if errors else 0


def cmd_backfill():
    rules = load_rules()
    rows = read_rows()
    seen = {(r["repo"], r["pr"], r["head_sha"]) for r in rows}
    at, errors, n, facts = now(), [], 0, []
    for repo in active_repos():
        try:
            prs = gh_json(["pr", "list", "--repo", repo, "--state", "all", "--limit", "500", "--json", PR_FIELDS],
                          f"{repo} 取历史 PR")
        except GhError as e:
            errors.append(str(e))
            continue
        for pr in prs:
            if pr.get("state") not in ("MERGED", "CLOSED"):
                continue
            f = facts_of(repo, pr)
            if (repo, str(f["pr"]), f["head_sha"]) in seen:
                continue
            row = new_row(f, rules, "backfill", at)
            settle(row, pr)
            rows.append(row)
            facts.append(f)
            seen.add((repo, row["pr"], row["head_sha"]))
            n += 1
    append_facts(facts)
    write_rows(rows)
    print(f"回填 {n} 条历史 PR，记录在 {LEDGER}")
    for e in errors:
        print(f"合并官：{e}")
    return 1 if errors else 0


def _pct(x):
    return "—" if x is None else f"{x * 100:.0f}%"


def format_report(rs, rules, total, policy=0):
    lines = [f"合并官一致率（规则 v{rules['version']}；只作观察：影子门槛 2026-11-20 废止，放不放权看策略记录 merge_policy.py status）",
             "", "| 档 | 计入 | 一致 | 一致率 | 其中退回且一致 | 问常浩 | 待结局 | 被新提交取代 | 回填 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for t in TIERS:
        d = rs[t]
        lv, bf = d["live"], d["backfill"]
        lines.append(f"| {t} | {lv['n']} | {lv['agree']} | {_pct(lv['rate'])} | {lv['return_agree']} | "
                     f"{lv['ask']} | {lv['pending']} | {lv['superseded']} | "
                     f"{bf['agree']}/{bf['n']}（{_pct(bf['rate'])}） |")
    lines += ["", "「其中退回且一致」很少时，一致率主要来自「建议合并 ↔ 合并」；PR 绝大多数会被合并，这时高一致率不说明会拦。",
              f"共 {total} 条判定" + (f"（其中按策略合并 {policy} 条，不计入）" if policy else "") + f"；记录：{LEDGER}"]
    return "\n".join(lines)


def cmd_report(as_json=False):
    rules = load_rules()
    rows = read_rows()
    rs = rates(rows)
    policy = sum(1 for r in rows if r.get("owner") == POLICY_OWNER)
    if as_json:
        print(json.dumps({"rules_version": rules["version"], "tiers": rs, "total": len(rows), "policy": policy},
                         ensure_ascii=False, indent=2))
    else:
        print(format_report(rs, rules, len(rows), policy))
    return 0


def replay(rows, facts, old, new):
    """用记下的 PR 状态按两版规则重判，返回 (旧一致率, 新一致率, 结论变了的条目)。"""
    before, after, changed = [], [], []
    for r in rows:
        f = facts.get((r["repo"], r["pr"], r["head_sha"]))
        if f is None or r.get("owner") == POLICY_OWNER:
            continue
        pair = []
        for rules, bucket in ((old, before), (new, after)):
            tier, sug, why = evaluate(f, rules)
            bucket.append({"source": r["source"], "tier": tier, "suggestion": sug,
                           "agree": judge(sug, r["head_sha"], r["outcome"], r["outcome_head"])})
            pair.append((tier, sug, "；".join(why)))
        if pair[0][:2] != pair[1][:2]:
            changed.append({"repo": r["repo"], "pr": r["pr"], "outcome": r["outcome"] or "待结局",
                            "before": pair[0][:2], "after": pair[1][:2], "why": pair[1][2]})
    return rates(before), rates(after), changed


def cmd_replay(new_path):
    old, new = load_rules(), load_rules(new_path)
    b, a, changed = replay(read_rows(), read_facts(), old, new)
    print(f"回放：规则 v{old['version']} → v{new['version']}（同一批 PR 状态重判）\n")
    print("| 档 | 实时 前 | 实时 后 | 回填 前 | 回填 后 |")
    print("|---|---|---|---|---|")
    for t in TIERS:
        fmt = lambda d: f"{d['agree']}/{d['n']}（{_pct(d['rate'])}）"
        print(f"| {t} | {fmt(b[t]['live'])} | {fmt(a[t]['live'])} | {fmt(b[t]['backfill'])} | {fmt(a[t]['backfill'])} |")
    print(f"\n结论变了 {len(changed)} 条" + ("：" if changed else "。"))
    for c in changed[:30]:
        print(f"- {c['repo']}#{c['pr']}（{c['outcome']}）：{c['before'][0]} {c['before'][1]} → {c['after'][0]} {c['after'][1]}"
              + (f"（{c['why']}）" if c["why"] else ""))
    return 0


def main(argv=None):
    a = argparse.ArgumentParser(description="合并官：判定 PR；策略生效时交给 merge_act 按策略合并")
    a.add_argument("--verbose", action="store_true")
    sub = a.add_subparsers(dest="cmd")
    s = sub.add_parser("scan")
    s.add_argument("--verbose", action="store_true")
    sub.add_parser("backfill")
    r = sub.add_parser("report")
    r.add_argument("--json", action="store_true")
    p = sub.add_parser("replay")
    p.add_argument("--rules", required=True)
    a = a.parse_args(argv)
    try:
        if a.cmd in (None, "scan"):   # 定时任务每 30 分钟一跑：先等网络（P9），等不到第一次说原因，6 小时内不重复报
            return cmd_scan(a.verbose)
        if a.cmd == "backfill":
            return cmd_backfill()
        if a.cmd == "report":
            return cmd_report(a.json)
        return cmd_replay(a.rules)
    except (OSError, ValueError, KeyError, GhError) as e:
        print(f"合并官没跑成：{type(e).__name__}：{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
