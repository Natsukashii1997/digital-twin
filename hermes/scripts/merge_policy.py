#!/usr/bin/env python3
"""合并策略记录与账本（#257，ADR-016）：按策略合并的授权来源、开关、交出登记和合并账本。只读写本机文件，不碰 GitHub。

常浩 2026-11-20 定：L0–L2 的 PR 由合并执行器（merge_act.py）按策略直接合并，留记录、日报汇报；影子门槛废止。
授权不再是「常浩点过的一张卡片」（owner_direct），而是这里的一条策略记录（owner_approved_policy）：

- 策略内容就是 merge_rules.json 里决定「哪些能自动合」的那几项（scope()：风险档、覆盖仓库、例外和敏感路径、上限等），
  只此一份；策略记录绑定它的 SHA-256。规则文件里这些内容变了，哈希对不上，策略自动失效（回到发卡片），要常浩重签。
- 签：常浩在猛鬼兽私聊发「开自动合并 <范围哈希前 12 位>」，Hermes 调 sign --message-id；这里回读核验发送人、私聊、
  时效（twin_identity.verify_message，同 ARCHITECTURE 5.2a (b)），一条消息只用一次。
- 关：任何入口都可以（off）；关了立即回到发卡片。重新开要再签一次。
- 威胁模型同 5.2a：防模型自报、文本冒充、重放；不防同一 macOS 用户下的恶意本地进程。

文件（DT_MERGE_DIR，默认 ~/Library/Application Support/DigitalTwin/merge/，目录 700、文件 600）：
  policy.json         策略记录：enabled、signature（范围哈希、规则版本、签署消息、签署人、时间）、用过的消息、最近 50 条开关记录
  auto-merges.jsonl   合并账本，只追加。每次按策略合并先记一行 intent（要合），再记结果，同一个 id：
                        merged   合并接口回执说「这次合上了」并给了合并提交号，回读对得上（只有这种算按策略合并、能用撤回口令）
                        failed   确定没合：请求没发出去，或 GitHub 明确拒绝且回读 PR 还开着
                        unsure   请求发出去了、没拿到确定结果（超时、断网、回读失败、没归类的报错）
                      只有 intent（进程中途没了）和 unsure 都算结果不明：不重发，合并官巡视和每次交出（#509）时只读核对，核对后再记一行：
                        merged_unknown  PR 已合并，但证明不了是这次合的（别处也可能合了它）：不算按策略合并，不能用撤回口令
                        not_merged      PR 没合并，而且已经关闭或换了版本（那次请求绑着旧版本，合不了它），本机也没有那次请求的
                                        进程：交出登记作废，要合得重新交出（state_now、head_now 记核对时 PR 的状态和版本；
                                        有过这条记录的 PR，以后交出都要写明版本号）
                      PR 还开着、版本没变的结果不明，没有「GitHub 不会再处理那次请求」的凭据，一直不结算（#260-P1-01）。
                      合并请求的起点也记在同一个 id 下，不算结果：
                        started  合并请求的看门进程已经起来（进程号、期限秒数）；结果行里的 ended 是它怎么结束的
                      撤回（都带原合并记录的 id）：
                        revert_intent   要开撤回 PR
                        revert_opened   撤回 PR 已开；revert_head 是开出当时核对过身份和内容的版本，只有它会被接着自动合并；
                                        身份对得上、内容这次没核成（网络等）的，记 head_pending（开出时读到的版本），下次再核
                        revert_checked  对 head_pending 再核的结论：对得上记 revert_head，对不上记 head_unverified
                        revert_unsure   开撤回 PR 的请求结束了、没拿到撤回 PR 的网址（sent：请求发出去没有）
                        revert_quiet    再跑撤回时查过本机进程表，上次开撤回 PR 的请求进程已经不在
                                        （后两种的时间是重新开之前静默期的起点）
                      另有 bypass（PR 已合并但没经合并执行器）单行记录；名册历史读不到、核对不了合并那一刻在不在覆盖里的
                      先记 bypass_unknown（待核实），以后读到了结算成 bypass 或 bypass_cleared（不算绕过）（#491）。
  roster-history.json 名册各版本的项目列表缓存（按 GitHub 上名册文件的提交号存，版本不会变，读过就不再读，#491）。
  attempts.jsonl      每次交出没合成的结果，只追加（#537）：谁、哪个版本、卡在哪一步、为什么。只给人和绕过记录看，不参与任何判断。
  rules-v*-*.json     换上新规则之前的旧规则备份（见 _record_sign）。
  handoffs.json       交出登记：会话调 merge_act.py auto 时记下「仓库、PR、完整 HEAD、谁、什么时候」。绑定版本：之后 PR 有新提交，登记作废
                      （合并官确认 PR 关了、合了或换了版本才作废；只是没列出来的不算）。
  auto.lock           合并锁：按策略合并、合并官巡视一次只跑一个（上限判断和写账本在同一把锁里），一轮可能占几分钟。
  policy.lock         开关锁：只在读改写 policy.json 的那一下持有。开、关不等合并锁：巡视正跑着，「关自动合并」也立刻生效；
                      merge_act 在发合并命令之前再读一次开关。

待签的新规则（#537）：改了授权范围的新版规则不直接覆盖 merge_rules.json（一盖上去旧签名就失效，签之前所有 PR 都停下发卡片），
先放在同目录的 merge_rules.next.json。没签之前照旧按现在这版合；常浩发的口令对上新版的范围哈希，sign 才把它换上并记签名。

用法：
  merge_policy.py status [--json]          现在开没开、有效没有、今天合了几个、等着的交出、结果不明的；没签或有待签的新规则时给出要发的口令
  merge_policy.py sign --message-id <id>   按常浩那条私聊消息签并开启；口令对上的是待签的新规则时，先换上新规则
  merge_policy.py off [--source 来源] [--reason 原因]
"""
import argparse
import collections
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import merge_officer as mo  # noqa: E402

SCHEMA = "dt-merge-policy/1"
POLICY_TYPE = "owner_approved_policy"
SIGN_TEXT = re.compile(r"^开自动合并\s+([0-9a-fA-F]{12})$")
PUNCT = " \t\r\n　。.!！~～"
SCOPE_KEYS = ("sensitive", "repo_sensitive", "merge_sensitive", "merge_repo_sensitive", "l0_paths", "rule_docs",
              "direction_docs", "append_only_docs", "l1_max_files", "ask_labels", "auto")
# v5（#488）新加的几项：规则里写了才进哈希，没写的旧规则哈希不变、旧签名照样有效
SCOPE_KEYS_LATER = ("merge_safe_names", "full_files", "decided_edits")
HISTORY_KEEP = 50
USED_KEEP_DAYS = 30
LOCK_WAIT = float(os.environ.get("DT_MERGE_LOCK_WAIT", "180"))      # 等合并锁最多几秒（自测时调小）
DONE = ("merged", "failed", "unsure", "merged_unknown", "not_merged")
REVERT_EVENTS = ("revert_intent", "revert_opened", "revert_unsure", "revert_quiet", "revert_checked")
EVENTS = ("intent", "started", *DONE, *REVERT_EVENTS, "bypass", "bypass_unknown", "bypass_cleared")     # 写进账本的只有这些（#512）；加新的要先装读的一方
SIG_FIELDS = ("scope_sha256", "rules_version", "message_id", "open_id", "signed_at")


class Rejected(Exception):
    """签不了、状态文件有问题。"""


class Busy(Rejected):
    """锁被别的合并或巡视占着：隔一会儿再来就行。别的 Rejected 是文件坏了，等多久都不会好（#538 审查 P2-02）。"""


def home():
    return Path(os.environ.get("DT_MERGE_DIR", "~/Library/Application Support/DigitalTwin/merge")).expanduser()


def _write(path, text):
    """同目录临时文件（600）→ fsync → rename。"""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.tmp{os.getpid()}")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(str(tmp), str(path))


def _read_json(path, empty):
    """文件不在给 empty()；在但读不出来抛 Rejected（不当成空的：策略、交出登记读坏了都按「没有授权」处理）。"""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty()
    except (OSError, ValueError) as e:
        raise Rejected(f"{path} 读不出来（{type(e).__name__}），要人工核对")
    if not isinstance(d, dict):
        raise Rejected(f"{path} 内容不是对象，要人工核对")
    return d


@contextlib.contextmanager
def locked(wait=None, name="auto.lock"):
    """合并锁（默认）或开关锁（name="policy.lock"）。等不到抛 Rejected（调用方按「这一轮没做」处理）。"""
    wait = LOCK_WAIT if wait is None else wait
    home().mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(home() / name), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Busy(f"{'另一个按策略合并正在跑' if name == 'auto.lock' else '策略记录正被另一个进程改'}（等锁超过 {wait:g} 秒）")
                time.sleep(0.1)
        yield
    finally:
        os.close(fd)


# ---------- 授权范围 ----------

def scope(rules):
    """决定「哪些 PR 能按策略合并」的全部内容：改了其中任何一项都要常浩重签。"""
    out = {k: rules.get(k) for k in SCOPE_KEYS}
    out.update({k: rules[k] for k in SCOPE_KEYS_LATER if k in rules})
    out["auto"] = {k: v for k, v in (rules.get("auto") or {}).items() if k != "note"}     # 说明文字不算范围
    act = rules.get("act") or {}                                                       # 覆盖规则（#489）：账号和排除了哪些仓库；
    out["act"] = {**{k: v for k, v in act.items() if k not in ("note", "exclude")},     # 说明和排除原因是给人看的，改了不用重签
                  "exclude": sorted(k.lower() for k in act.get("exclude") or {})}
    return out


def scope_sha(rules):
    return hashlib.sha256(json.dumps(scope(rules), ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def auto_conf(rules):
    return rules.get("auto") or {}


def staged_path():
    return mo.RULES.with_name(mo.RULES.stem + ".next.json")


def staged_rules():
    """待签的新规则（规则, 文件原文）；没有、或范围和现在这版一样（不用签）返回 (None, "")。读不出、缺字段抛 Rejected。"""
    try:
        text = staged_path().read_bytes().decode("utf-8")
        rules = mo.parse_rules(text)
        if not auto_conf(rules).get("tiers"):
            raise ValueError("没有 auto 一节")
    except FileNotFoundError:
        return None, ""
    except (OSError, ValueError, AttributeError) as e:
        raise Rejected(f"待签的规则 {staged_path().name} 用不了（{type(e).__name__}：{e}），要人工核对")
    return (None, "") if scope_sha(rules) == scope_sha(mo.load_rules()) else (rules, text)


def scope_changes(old, new):
    """两版规则的授权范围差在哪几项，给人看的。"""
    a, b = scope(old), scope(new)
    return [k for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)]


# ---------- 策略记录 ----------

def _empty_state():
    return {"schema": SCHEMA, "enabled": False, "signature": None, "used_messages": {}, "history": []}


def load_state():
    d = _read_json(home() / "policy.json", _empty_state)
    if d.get("schema") != SCHEMA or not isinstance(d.get("enabled"), bool):
        raise Rejected("policy.json 结构不对，要人工核对")
    return d


def _save_state(d, event, source, note=""):
    at = mo.now()
    d["history"] = (d.get("history") or [])[-(HISTORY_KEEP - 1):] + [{"at": at, "event": event, "source": source, "note": note}]
    old = (dt.datetime.fromisoformat(at) - dt.timedelta(days=USED_KEEP_DAYS)).isoformat()
    d["used_messages"] = {k: v for k, v in (d.get("used_messages") or {}).items() if v.get("at", "") >= old}
    d["updated_at"] = at
    _write(home() / "policy.json", json.dumps(d, ensure_ascii=False, indent=2) + "\n")


def active(rules):
    """现在能不能按策略合并：返回 (能不能, 一句原因, 签署记录)。任何读不出、对不上都是不能。"""
    try:
        d = load_state()
    except Rejected as e:
        return False, str(e), None
    sig = d.get("signature")
    if not d["enabled"]:
        return False, "自动合并没开" + ("（签过，已关）" if sig else "（还没签）"), sig
    if (not isinstance(sig, dict) or sig.get("type") != POLICY_TYPE
            or not all(isinstance(sig.get(k), str) and sig[k] for k in SIG_FIELDS)):
        return False, "策略记录不完整（签署记录缺字段或类型不对），要常浩重签", None
    if sig["scope_sha256"] != scope_sha(rules):
        return False, "合并规则在签过之后改了（范围哈希对不上），要常浩重签", sig
    return True, "", sig


def owner_config():
    import twin_state as T   # 只用它读本机受控配置（常浩的 open_id、和猛鬼兽的私聊号）
    try:
        return T.owner_open_id(), T.owner_chat_id()
    except T.StateError as e:
        raise Rejected(str(e))


def fetch_message(message_id):
    import twin_identity as I
    return I.lark_fetch(message_id, with_text=True)


def verify_owner_message(message_id):
    """常浩本人、和猛鬼兽的私聊、10 分钟内。返回回读到的消息（带 text、sender_open_id）。"""
    import twin_identity as I
    owner, chat = owner_config()
    box = {}

    def fetch(mid):
        box["m"] = fetch_message(mid)
        return box["m"]

    now = dt.datetime.fromisoformat(mo.now()).astimezone()    # lark-cli 的 create_time 是本机时区
    v = I.verify_message(message_id, owner, fetch=fetch, now=now, owner_chat_id=chat)
    if not v["ok"]:
        raise Rejected(f"身份核实不通过：{v['reason']}")
    return box["m"]


def do_sign(message_id, rules=None):
    rules = rules or mo.load_rules()
    if not message_id:
        raise Rejected("要带 --message-id（常浩发「开自动合并 <范围哈希前 12 位>」的那条私聊消息）")
    if not auto_conf(rules).get("tiers"):
        raise Rejected("合并规则里没有 auto 一节，这一版规则不支持按策略合并")
    m = verify_owner_message(message_id)              # 联网回读放在锁外
    cmd = SIGN_TEXT.match((m.get("text") or "").strip(PUNCT))
    if not cmd:
        raise Rejected("这条消息不是开启口令（应为「开自动合并 <范围哈希前 12 位>」）")
    said = cmd.group(1).lower()
    if said == scope_sha(rules)[:12]:
        return _record_sign(message_id, m, rules)
    nxt = staged_rules()[0]
    if nxt is None or said != scope_sha(nxt)[:12]:
        raise Rejected(f"哈希对不上：现在的授权范围是 {scope_sha(rules)[:12]}" + (f"，待签的新规则是 {scope_sha(nxt)[:12]}" if nxt else "")
                       + f"，口令里是 {said}（规则改过，或抄错了）")
    with locked():                                    # 口令对上待签的新规则：等正跑着的巡视、合并按旧规则做完再换，锁里重读重核
        nxt, text = staged_rules()
        if nxt is None or said != scope_sha(nxt)[:12]:
            raise Rejected("待签的新规则刚刚变了，和口令对不上；先看状态里现在的口令")
        return _record_sign(message_id, m, nxt, text)


def _record_sign(message_id, m, rules, text=None):
    """记签名并开启。text 是待签规则的文件原文：先备份旧规则、换上新规则，再写签名。中间断了的话是新规则配旧签名，
    哈希对不上，按没生效处理（发卡片），不会拿旧签名放行新范围；同一句口令再签一次就接上。换规则时调用方持合并锁。"""
    sha = scope_sha(rules)
    with locked(10, "policy.lock"):
        d = load_state()
        if message_id in (d.get("used_messages") or {}):
            raise Rejected("这条飞书消息已经用过：一条消息只开一次，要再开请常浩再说一次")
        at = mo.now()
        if text is not None:
            old = mo.load_rules()
            _write(home() / f"rules-v{old['version']}-{scope_sha(old)[:12]}.json", mo.RULES.read_text(encoding="utf-8"))
            _write(mo.RULES, text)
            staged_path().unlink()
        d.setdefault("used_messages", {})[message_id] = {"at": at, "purpose": "开自动合并"}
        d["signature"] = {"type": POLICY_TYPE, "scope_sha256": sha, "rules_version": rules["version"],
                          "message_id": message_id, "open_id": m.get("sender_open_id"), "signed_at": at}
        d["enabled"] = True
        _save_state(d, "on", "飞书私聊", f"范围 {sha[:12]}，规则 v{rules['version']}")
    return d["signature"]


def do_off(source, reason=""):
    """关。只拿开关锁，不等合并锁：巡视或合并正跑着也立刻关上，正在核对的那个 PR 在发合并命令前会再读一次开关。"""
    with locked(10, "policy.lock"):
        d = load_state()
        was = d["enabled"]
        d["enabled"] = False
        _save_state(d, "off", source or "未注明", reason)
    return was


# ---------- 账本 ----------

def ledger_path():
    return home() / "auto-merges.jsonl"


def append(rec):
    """追加一行。O_APPEND 一次写完；调用方在合并锁里（bypass 记录除外，它只是旁注）。
    上一行没写完（文件末尾不是换行，进程中途没了、磁盘满了）时先补一个换行再写（#509 第 5 轮审查 P1-01）：残缺的那行
    只坏它自己，不会把这一行（比如合并请求之前的「要合」）也拖成坏行，让这次请求在账本里「消失」、挡不住重发。"""
    home().mkdir(parents=True, exist_ok=True, mode=0o700)
    line = json.dumps({"schema": "dt-merge-auto/1", "at": mo.now(), **rec}, ensure_ascii=False, sort_keys=True) + "\n"
    fd = os.open(str(ledger_path()), os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            line = "\n" + line
        data = memoryview(line.encode("utf-8"))
        while data:
            n = os.write(fd, data)
            if n <= 0:                                     # 一个字节都写不进去：报错，别占着合并锁空转（第 6 轮审查 P3-02）
                raise OSError("合并账本写不进去")
            data = data[n:]
        os.fsync(fd)
    finally:
        os.close(fd)


def lines(path=None):
    """账本原样的每一行（坏行跳过并计数）。返回 (记录列表, 坏行数)。path：读别处的账本（日报取数、测试）。"""
    got = _rows(path)
    return [r for _, r in got if r is not None], sum(r is None for _, r in got)


def _rows(path=None):
    """账本逐行：[(第几行, 记录)]，读不出的行记录是 None。"""
    out = []
    try:
        raw = (path or ledger_path()).read_bytes()
    except FileNotFoundError:
        return out
    # 先按字节 \n 切行、再逐行解码（#509 第 5、6 轮审查）：splitlines 会把 JSON 字符串里原样保留的 U+2028 等也当成换行，
    # 标题里带它的「要合」就被拆成两行坏行；整本先解码的话，最后一行断在半个汉字上就整本读不出来。解不了码的行算坏行。
    for no, chunk in enumerate(raw.split(b"\n"), 1):
        if not chunk.strip():
            continue
        try:
            r = json.loads(chunk.decode("utf-8"))
            if not isinstance(r, dict) or not isinstance(r.get("event"), str) or not r["event"]:
                raise ValueError
            if r.get("id") is not None and not isinstance(r["id"], str):          # 字段类型不对也算坏行（#509 第 8 轮审查 P2-01）：
                raise ValueError                                                  # 不然后面按记录号归并时整轮出错
            if r["event"] == "intent" and not (isinstance(r.get("repo"), str) and isinstance(r.get("pr"), (str, int))
                                               and not isinstance(r.get("pr"), bool) and isinstance(r.get("head"), str)):
                raise ValueError
            out.append((no, r))
        except ValueError:                                 # UnicodeDecodeError 也是 ValueError
            out.append((no, None))
    return out


def merges(path=None):
    """按 id 把 intent 和结果合成一条（后一条结果覆盖前一条的同名字段，结果时间放 done_at；「要合」自己写的字段一概不动：
    结果行里夹带的仓库、PR 号、版本改不了这次合的是谁，#512）。
    还没有结果的 status 是 pending：结果不明。按 intent 的时间排序。"""
    by, own, revert, checked = {}, {}, {}, {}
    for r in lines(path)[0]:
        if r["event"] == "intent":
            if not r.get("id"):                                    # 缺记录号的坏行：跳过，不让整本账读不出来
                continue
            by[r["id"]], own[r["id"]] = {**r, "status": "pending"}, set(r)
        elif r["event"] in DONE and r.get("id") in by:
            by[r["id"]].update({k: v for k, v in r.items() if k not in own[r["id"]] | {"at"}}, status=r["event"], done_at=r.get("at"))
        elif r["event"] == "started" and r.get("id") in by:
            by[r["id"]]["started"] = {k: r.get(k) for k in ("at", "pid", "limit")}
        elif r["event"] == "revert_opened":
            revert[r.get("id")] = r
            checked.pop(r.get("id"), None)
        elif r["event"] == "revert_checked":                       # 开出时内容没核成、后来再核的结论
            checked[r.get("id")] = r
        elif r["event"] == "revert_intent" and r.get("id") in by:   # 又要开一次：静默期重新算；first_at 留第一次的
            first = (by[r["id"]].get("revert_intent") or {}).get("first_at") or r.get("at")
            by[r["id"]]["revert_intent"] = {"at": r.get("at"), "first_at": first, "reason": r.get("reason")}
        elif r["event"] in ("revert_unsure", "revert_quiet") and by.get(r.get("id"), {}).get("revert_intent"):
            by[r["id"]]["revert_intent"]["quiet_at"] = r.get("at")
    for i, r in revert.items():
        if i in by:
            by[i]["revert"] = {k: r.get(k) for k in ("at", "revert_pr", "revert_url", "reason", "revert_head", "head_unverified",
                                                     "head_pending", "adopted")}
            c = checked.get(i)
            if c:
                by[i]["revert"].update(head_pending=None, revert_head=c.get("revert_head"), head_unverified=c.get("head_unverified"))
    return sorted(by.values(), key=lambda r: str(r.get("at") or ""))


def time_ok(v):
    """账本里的时间说得通：真有这一天，带时区。"""
    try:
        return isinstance(v, str) and dt.datetime.fromisoformat(v).tzinfo is not None
    except ValueError:
        return False


def _basis_ok(r, intent):
    """「没合上」要有依据才算数（和 merge_act.reconcile_unsettled 结算的条件一致）：PR 关着，或还开着但换成了另一个完整的版本。"""
    now = r.get("head_now")
    return r.get("state_now") == "CLOSED" or (r.get("state_now") == "OPEN" and isinstance(now, str) and bool(SHA40.match(now))
                                              and now != intent.get("head"))


def review_ledger(path=None):
    """把账本从头到尾对一遍（#509 第 7 轮审查、#512），返回 (问题列表, 对不上的记录号集合, 有问题的是第几行)。
    集合里有 None：有的坏行说不出是哪条记录的（读不出、缺记录号、找不到「要合」），哪条记录少了结果都可能（#540 审查 P2-02）。
    每一种问题都可能是某次已经发出的合并请求，账本里却看不出它结果不明。改成另一个前后自洽的合法值、整条记录被删掉而又
    没有别的证据的，查不出来（见文件开头）。按文件里的先后看：执行器总是先记「要合」，再记请求起点（至多一次），再记结果。"""
    intents, started, results, suspect, where, last = {}, set(), {}, set(), [], {}
    n = collections.Counter()

    def flag(kind, mid=None):
        n[kind] += 1
        suspect.add(mid)
        where.append(no)

    for no, r in _rows(path):
        if r is None:
            flag("bad")
            continue
        event, mid = r["event"], r.get("id") or None
        if event not in EVENTS:
            flag("event", mid)
            continue
        if not time_ok(r.get("at")):
            flag("time", mid)
        if event == "intent":
            if mid is None:
                flag("no_id")
                continue
            if mid in intents:
                flag("dup", mid)
            if not CURSOR_ID.match(mid):
                flag("id", mid)
            if not intent_ok(r):
                flag("odd", mid)
            intents[mid] = r
        elif event == "started" or event in DONE or event in REVERT_EVENTS:
            if mid not in intents:
                flag("orphan")                              # 这个记录号本身可能就是坏的：说不出是哪条
                continue
            own = intents[mid]
            if time_ok(r.get("at")) and time_ok(own.get("at")) and _when(r["at"]) < _when(own["at"]) - CLOCK_SLACK:
                flag("time", mid)                           # 结果比「要合」还早
            if any(k in r and str(r[k]) != str(own.get(k)) for k in ("repo", "pr", "head")):
                flag("who", mid)
            if event == "started":
                if mid in started or mid in results:
                    flag("order", mid)
                started.add(mid)
            elif event in DONE:
                results.setdefault(mid, []).append(event)
                last[mid] = no
                if event == "not_merged" and not _basis_ok(r, own):
                    flag("basis", mid)
    for mid, seq in results.items():
        no = last[mid]
        if not (len(seq) == 1 or (len(seq) == 2 and seq[0] == "unsure" and seq[1] in ("merged_unknown", "not_merged"))):
            flag("clash", mid)
    say = (("bad", "行读不出"), ("no_id", "条「要合」缺记录号"), ("dup", "个记录号重复"), ("id", "个记录号格式不对"),
           ("odd", "条「要合」的仓库、PR 号、版本或链接对不上"), ("orphan", "条请求起点或结果找不到它的「要合」"),
           ("who", "条结果写的仓库、PR 号或版本和它的「要合」不一样"), ("order", "条请求起点重复或排在结果后面"),
           ("clash", "次合并的结果前后矛盾"), ("basis", "条「没合上」缺依据"), ("event", "行的事件名不认识"), ("time", "行的时间不对"))
    return [f"有 {n[k]} {text}" for k, text in say if n[k]], suspect, sorted(set(where))


CLOCK_SLACK = dt.timedelta(minutes=5)                       # 本机对时会往回拨一点


def _when(stamp):
    return dt.datetime.fromisoformat(stamp)


def ledger_problem(path=None):
    """合并账本、交出登记完不完整。有问题就返回说明，没有返回 None。调用方（按策略合并、卡片合并）据此不发新的合并请求，
    只读核对照做；要人在电脑上核对后处理。path：只看别处的那本账（日报取数），不看交出登记。"""
    why = review_ledger(path)[0]
    if path is None:
        why += [w for w in (handoff_problem(),) if w]
    return "，".join(why) or None


SHA40 = re.compile(r"[0-9a-f]{40}\Z")


def intent_ok(r):
    """「要合」这一行本身说得通（#509 第 8 轮审查 P1-02）：仓库是「所有者/名字」，PR 号是不带前导零的正整数，版本是完整的
    40 位提交号，带了网址的话网址指的就是这个仓库的这个 PR。改成另一个说得通的值的，这里查不出来（见 PR 正文的已知风险）。"""
    repo, pr, head, url = r.get("repo"), str(r.get("pr")), r.get("head"), r.get("url")
    if not (re.fullmatch(r"[^/\s]+/[^/\s]+", repo or "") and re.fullmatch(r"[1-9][0-9]*", pr) and SHA40.match(head or "")):
        return False
    if not isinstance(url, str) or not url.lower().startswith("http"):
        return True                                        # 旧记录没写网址、测试替身的网址：不核对
    # 仓库名不分大小写（GitHub 和名册写法可能不同，第 9 轮审查 P2-03）：不然执行器会写出一条下次自己判不合格的「要合」
    try:
        parts = urllib.parse.urlsplit(url).path.strip("/").split("/")
    except ValueError:                                      # 网址坏得解析不了（https://[ithub.com/…）
        return False
    return len(parts) == 4 and "/".join(parts[:2]).lower() == repo.lower() and parts[2] == "pull" and parts[3] == pr


def unsettled(repo=None, pr=None):
    """结果不明的合并：记了要合却没有结果，或结果就是 unsure。这些 PR 不再自动重试。"""
    return [m for m in merges() if m["status"] in ("pending", "unsure")
            and (repo is None or (m["repo"], str(m["pr"])) == (repo, str(pr)))]


def merged_count(day):
    """这一天（北京时间日历日）占了几个上限名额（#260-P2-12）：合上的、核对出「已合并、来源不明」的，按有了这个结果的
    那一天算（不按发请求那天：跨零点的合并占的是合上那天的名额）；结果不明的不管哪天发的，没结清就一直占一个。
    时间坏了、算不出是哪天的也占一个（#512）：宁可少合。"""
    return sum(1 for m in merges() if m["status"] in ("pending", "unsure")
               or (m["status"] in ("merged", "merged_unknown") and (not time_ok(m["done_at"]) or m["done_at"][:10] == day)))


def failed_today(repo, pr, head, day):
    """这个版本最近一次按策略合并是不是今天被永久性地拒绝了（登录失效、权限不够、分支规则不让合：等多久都不会自己好）。
    是的话合并官今天不再对它发请求（#260-P2-13）；第二天再试一次，或会话重新交出时当场试。"""
    hits = [m for m in merges() if (m["repo"], str(m["pr"]), m.get("head")) == (repo, str(pr), head)]
    return bool(hits) and hits[-1]["status"] == "failed" and bool(hits[-1].get("permanent")) and str(hits[-1]["done_at"])[:10] == day


def find_merged(repo, pr, statuses=("merged",)):
    """账本里这个 PR 最近一条按策略合上的记录（撤回只认它）。statuses 加上 merged_unknown 可以查「合并执行器对它发过请求」。"""
    hits = [m for m in merges() if (m["repo"], str(m["pr"])) == (repo, str(pr)) and m["status"] in statuses]
    return hits[-1] if hits else None


def merged_since(merged_at, since):
    """绕过只算策略签署之后合的（#322）：合并时间（GitHub 给的 UTC，带 Z）不早于签署时间。
    任何一边读不出就不算，没有依据不记、不报。巡视记绕过、日报读绕过共用这一处。"""
    try:
        utc = lambda v: dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))  # noqa: E731
        return utc(merged_at) >= utc(since)
    except (TypeError, ValueError):
        return False


def coverage_timeline(rules, signed_at):
    """合并执行器的覆盖范围随时间怎么变（#491）：[(名册这一版进 main 的时间, 这一版覆盖的仓库小写集合)]，按时间从早到晚。
    按 GitHub 上 main 里名册文件的提交历史算（提交时间用提交者时间，squash 合并就是合进 main 的时间），往前翻到签署时间之前
    那一版为止；各版内容按提交号缓存在 roster-history.json。覆盖按现在的规则（act.owner、act.exclude）算：规则改了要重签，
    签署时间之前的不归策略管。返回 (时间线, 读不到的原因)：名册仓库认不出、读不到、读不全、历史是空的，时间线为 None、
    原因写明（调用方记待核实，不当成在覆盖里或不在，#498 审查 P1-01）。调用方持 locked()。"""
    src, rel, why = mo.roster_source()
    if why:
        return None, f"认不出名册仓库（{why}）"
    path = home() / "roster-history.json"
    try:
        cache = _read_json(path, lambda: {"projects": {}}).get("projects")
    except Rejected:
        cache = None                                       # 缓存坏了就当没有，从 GitHub 重建（#498 审查 P2-05）
    fresh = not isinstance(cache, dict)
    cache = cache if isinstance(cache, dict) else {}
    try:
        commits = []
        for page in range(1, 11):
            got = mo.gh_json(["api", "--hostname", "github.com",
                              f"repos/{src}/commits?path={rel}&sha=main&per_page=100&page={page}"], "读名册的提交历史")
            if not isinstance(got, list):
                return None, "名册提交历史接口返回的不是列表"
            commits += [(c["commit"]["committer"]["date"], c["sha"]) for c in got]
            if len(got) < 100 or (commits and merged_since(signed_at, commits[-1][0])):
                break                                      # 翻完了，或已经翻到签署之前的那一版
        else:
            return None, "名册提交历史翻了 10 页还没到签署之前，读不全"
        if not commits:                                    # main 上名册明明在，历史却是空的：证据对不上，不当成「当时没有覆盖」
            return None, "名册提交历史是空的"
        # 一页可能跨过签署日数年。只解析签署后各版及签署时生效的那一版。
        for i, (at, _) in enumerate(commits):
            if merged_since(signed_at, at):
                commits = commits[:i + 1]
                break
        timeline = []
        for at, sha in reversed(commits):
            if not _roster_list(cache.get(sha)):           # 没缓存过，或缓存里这一版坏了：从 GitHub 重读（#498 审查 P2-05）
                cache[sha] = json.loads(mo.roster_on_github(src, rel, sha))["projects"]
                if not _roster_list(cache[sha]):
                    return None, f"名册 {sha[:7]} 那一版的内容不是项目列表"
                fresh = True
            timeline.append((at, {r.lower() for r in mo.covered_in(rules, cache[sha])}))
    except (mo.GhError, ValueError, KeyError, TypeError, AttributeError) as e:
        return None, f"读名册历史出错（{str(e).split('：', 1)[-1][-120:] or type(e).__name__}）"
    if fresh:
        _write(path, json.dumps({"projects": cache}, ensure_ascii=False) + "\n")
    return timeline, ""


def _roster_list(v):
    """是不是一份能用的名册项目列表：列表、每项是对象；category 必须有、是字符串（覆盖判断靠它，缺了不能当空值）；
    EXEC_FIELDS 里别的字段可以没有（没登记 GitHub 的项目就没有 github），有就得是字符串或 null（#498 审查 P2-05）；
    required_checks 不看：它不影响当时在不在覆盖里，用它的地方（mo.roster_checks）自己核写法。"""
    return isinstance(v, list) and all(
        isinstance(p, dict) and isinstance(p.get("category"), str)
        and all(isinstance(p.get(k), (str, type(None))) for k in mo.EXEC_FIELDS if k != "required_checks") for p in v)


def covered_at(timeline, repo, stamp):
    """这个仓库在 stamp 那一刻在不在覆盖里：取 stamp 时已经生效的最后一版名册；比最早一版还早算不在。"""
    now = None
    for at, covered in timeline:
        if merged_since(stamp, at):
            now = covered
        else:
            break
    return bool(now) and repo.lower() in now


def bypassed():
    return {(r["repo"], str(r["pr"])) for r in lines()[0] if r["event"] == "bypass"}


def unknown_bypasses():
    """记成待核实（bypass_unknown）、还没结算成 bypass 或 bypass_cleared 的：{(仓库, 号): 那条记录}。"""
    out = {}
    for r in lines()[0]:
        key = (r.get("repo"), str(r.get("pr")))
        if r["event"] == "bypass_unknown":
            out[key] = r
        elif r["event"] in ("bypass", "bypass_cleared"):
            out.pop(key, None)
    return out


# ---------- 没合成的交出（#537） ----------

def attempts_path():
    return home() / "attempts.jsonl"


def note_attempt(rec):
    """记一次没合成的交出。只是给人看的旁注：写不进去不影响交出本身的结论。"""
    line = json.dumps({"at": mo.now(), **rec}, ensure_ascii=False, sort_keys=True) + "\n"
    try:
        home().mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(str(attempts_path()), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    except OSError:
        pass


def last_attempt(repo, pr, before=None):
    """这个 PR 最近一次没合成的交出；没有、读不出返回 None。坏行跳过。before：只看这个时间之前的（合并之后又交了一次的，
    不能盖掉合并之前那次，#538 审查 P2-04）。"""
    try:
        raw = attempts_path().read_bytes()
    except OSError:
        return None
    for chunk in reversed(raw.split(b"\n")):
        try:
            r = json.loads(chunk.decode("utf-8"))
        except ValueError:
            continue
        if (isinstance(r, dict) and (r.get("repo"), str(r.get("pr"))) == (repo, str(pr))
                and not (before and merged_since(r.get("at"), before))):
            return r
    return None


# ---------- 交出登记 ----------

CURSOR_ID = re.compile(r"m-[0-9A-Za-z-]{1,64}\Z")   # 游标里的记录号只认这个样子（#509 第 6、7 轮审查：编码不了的字符写不回去）


def _handoff_doc():
    d = _read_json(home() / "handoffs.json", lambda: {"handoffs": []})
    if not isinstance(d.get("handoffs"), list):
        raise Rejected("handoffs.json 结构不对，要人工核对")
    cur = d.pop("settle_cursor", None)                      # 游标只是轮转进度：只留两个合法字段，坏了就去掉（第 7、8 轮审查），
    if isinstance(cur, dict) and all(isinstance(cur.get(k), str) and CURSOR_ID.match(cur[k]) for k in ("head", "upto")):
        d["settle_cursor"] = {"head": cur["head"], "upto": cur["upto"]}   # 别让它把登记、提醒一起写不回去
    return d


def handoff_ok(h):
    return (isinstance(h, dict) and isinstance(h.get("repo"), str) and bool(re.fullmatch(r"[^/\s]+/[^/\s]+", h["repo"]))
            and bool(re.fullmatch(r"[1-9][0-9]*", str(h.get("pr")))) and isinstance(h.get("head"), str) and bool(SHA40.match(h["head"]))
            and isinstance(h.get("by"), str) and isinstance(h.get("at"), str))


def handoffs():
    """交出登记里写得全的那些。缺项、写坏的留在文件里不动、也不拿来用，由 handoff_problem 说出来（#512）。"""
    return [h for h in _handoff_doc()["handoffs"] if handoff_ok(h)]


def handoff_problem():
    """交出登记有没有坏的：说明或 None。它是「这个 PR 交出的是哪个版本」的对照依据，坏了就不发新的合并请求、不结算「没合上」。"""
    try:
        broken = sum(1 for h in _handoff_doc()["handoffs"] if not handoff_ok(h))
    except Rejected as e:
        return str(e)
    return f"交出登记有 {broken} 条缺项或写坏" if broken else None


def problem_places():
    """账本、交出登记的问题在哪个文件的哪里，给去核对的人看（#540 审查 P2-03）。"""
    out, where = [], review_ledger()[2]
    if where:
        out.append(f"{ledger_path()} 第 {'、'.join(map(str, where[:10]))} 行" + (f" 等 {len(where)} 行" if len(where) > 10 else ""))
    try:
        broken = [h for h in _handoff_doc()["handoffs"] if not handoff_ok(h)]
    except Rejected:
        broken = [None]
    if broken:
        named = [f"{h.get('repo') or '?'}#{h.get('pr') or '?'}" if isinstance(h, dict) else "认不出是哪个 PR 的" for h in broken]
        out.append(f"{home() / 'handoffs.json'} 里 {'、'.join(named[:10])} 的登记")
    return out


def _same_pr(h, repo, pr):
    return isinstance(h, dict) and (h.get("repo"), str(h.get("pr"))) == (repo, str(pr))


def _save_handoffs(d):
    _write(home() / "handoffs.json", json.dumps(d, ensure_ascii=False, indent=2) + "\n")


def add_handoff(repo, pr, head, by):
    """登记交出（同一个 PR 只留最新的版本）。调用方持合并锁。"""
    d = _handoff_doc()
    keep = [h for h in d["handoffs"] if not _same_pr(h, repo, pr)]
    old = next((h for h in d["handoffs"] if handoff_ok(h) and _same_pr(h, repo, pr) and h["head"] == head), None)
    d["handoffs"] = keep + [old or {"repo": repo, "pr": str(pr), "head": head, "by": by, "at": mo.now()}]
    _save_handoffs(d)
    return d["handoffs"][-1]


def drop_handoff(repo, pr):
    d = _handoff_doc()
    keep = [h for h in d["handoffs"] if not _same_pr(h, repo, pr)]
    if len(keep) != len(d["handoffs"]):
        d["handoffs"] = keep
        _save_handoffs(d)


def note_once(key, day):
    """同一件事一天只说一次（上限拦下、某个 PR 被拒绝、结果不明一直挂着）：第一次返回 True 并记下。调用方持合并锁。
    前些天说过的顺手清掉，这份记录不会越攒越多。"""
    d = _handoff_doc()
    said = {k: v for k, v in (d.get("said") or {}).items() if v == day}
    if said.get(key) == day:
        return False
    said[key] = day
    d["said"] = said
    _save_handoffs(d)
    return True


def settle_cursor():
    """会话交出时顺带核对别的 PR 的结果不明，轮流打头的进度：{"head": 上次打头的记录号, "upto": 这一圈到哪条为止}
    （merge_act.reconcile_unsettled，#509 审查）。调用方持合并锁。"""
    return _handoff_doc().get("settle_cursor")


def set_settle_cursor(mid):
    d = _handoff_doc()
    d["settle_cursor"] = mid
    _save_handoffs(d)


# ---------- 命令 ----------

def status(rules=None):
    rules = rules or mo.load_rules()
    ok, why, sig = active(rules)
    day = mo.now()[:10]
    conf = auto_conf(rules)
    try:
        waiting = handoffs()
    except Rejected as e:
        waiting, why = [], why or str(e)
    try:
        nxt, staged_why = staged_rules()[0], ""
    except Rejected as e:
        nxt, staged_why = None, str(e)
    staged = nxt and {"rules_version": nxt["version"], "scope_sha256": scope_sha(nxt), "changes": scope_changes(rules, nxt)}
    return {"staged": staged, "staged_problem": staged_why, "active": ok, "why": why, "signature": sig, "scope_sha256": scope_sha(rules), "rules_version": rules["version"],
            "tiers": conf.get("tiers") or [], "repos": sorted(r.split("/")[-1] for r in mo.covered_repos(rules)),
            "owner": (rules.get("act") or {}).get("owner"), "exclude": sorted((rules.get("act") or {}).get("exclude") or {}), "daily_cap": conf.get("daily_cap"),
            "merged_today": merged_count(day), "handoffs": waiting,
            "unsettled": [{k: m.get(k) for k in ("id", "repo", "pr", "head", "at", "status")} for m in unsettled()],
            "ledger": str(ledger_path()), "bad_lines": lines()[1], "ledger_problem": ledger_problem(), "problem_places": problem_places()}


def describe(st):
    out = []
    if st["active"]:
        sig = st["signature"]
        out.append(f"自动合并开着：{'、'.join(st['tiers'])} 的 PR 按策略合并（规则 v{st['rules_version']}，范围 {st['scope_sha256'][:12]}，"
                   f"{sig['signed_at'][:16]} 签）。今天合了 {st['merged_today']} 个，上限 {st['daily_cap']}。")
    else:
        out.append(f"自动合并没生效：{st['why']}。现在每个 PR 仍发卡片等常浩点。")
        if st["tiers"]:
            out.append(f"要开：常浩在猛鬼兽私聊发「开自动合并 {st['scope_sha256'][:12]}」，范围是 {'、'.join(st['tiers'])}，"
                       f"覆盖名册里 {st['owner']} 的全部活跃项目，新项目进名册就算（进名册的 PR 要常浩回一次合并；现在是 {'、'.join(st['repos'])}"
                       + (f"；不含 {'、'.join(st['exclude'])}" if st["exclude"] else "") + f"），每天最多 {st['daily_cap']} 个。")
    if st.get("staged"):
        n = st["staged"]
        out.append(f"有一版待签的新规则 v{n['rules_version']}（授权范围变了：{'、'.join(n['changes'])}）。没签之前照旧按现在这版来；"
                   f"要启用：常浩在猛鬼兽私聊发「开自动合并 {n['scope_sha256'][:12]}」。")
    elif st.get("staged_problem"):
        out.append(f"⚠️ {st['staged_problem']}")
    for h in st["handoffs"]:
        out.append(f"等着合：{h['repo']}#{h['pr']}@{h['head'][:7]}（{h['by']} {h['at'][:16]} 交出）")
    for m in st["unsettled"]:
        out.append(f"结果不明，不再自动重试：{m['repo']}#{m['pr']}@{str(m['head'])[:7]}（{str(m['at'])[:16]}）。到 GitHub 上看合上没有；"
                   "还开着的话不会自己放开，要合就推一个新提交再重新交出")
    if st.get("ledger_problem"):                            # 账本不完整：按策略合并、卡片合并都不发新的请求（#509）
        out.append(f"⚠️ 合并账本不完整（{st['ledger_problem']}），按策略合并和卡片合并都暂停发新的合并请求，只读核对照做。"
                   f"请在电脑上交给 Claude 会话核对：{'；'.join(st.get('problem_places') or [st['ledger']])}")
    elif st["bad_lines"]:
        out.append(f"账本有 {st['bad_lines']} 行读不出来：{st['ledger']}")
    return "\n".join(out)


def main(argv=None):
    a = argparse.ArgumentParser(description="合并策略记录：开关、签署、状态")
    sub = a.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status")
    s.add_argument("--json", action="store_true")
    g = sub.add_parser("sign")
    g.add_argument("--message-id", default="")
    o = sub.add_parser("off")
    o.add_argument("--source", default="本机命令")
    o.add_argument("--reason", default="")
    a = a.parse_args(argv)
    try:
        if a.cmd == "status":
            st = status()
            print(json.dumps(st, ensure_ascii=False, indent=2) if a.json else describe(st))
            return 0
        if a.cmd == "sign":
            sig = do_sign(a.message_id)
            print(f"已开自动合并：范围 {sig['scope_sha256'][:12]}，规则 v{sig['rules_version']}。合了什么进日报；要关，回「关自动合并」。")
            return 0
        was = do_off(a.source, a.reason)
        print("已关自动合并：之后每个 PR 发卡片等常浩点。" if was else "自动合并本来就没开。")
        return 0
    except Rejected as e:
        print(f"没办成：{e}")
        return 1
    except (OSError, ValueError, KeyError) as e:
        print(f"没办成：{type(e).__name__}：{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
