"""主模型回退提醒（#519）：猛鬼兽、亚古兽退到备用模型时当场私信常浩，本机 Claude 登录快到期时提前提醒。纯脚本、不调用模型。

用法：python3 fallback_alert.py [--dry-run] [--replay-since "YYYY-MM-DD HH:MM"]
由 Hermes 无模型定时任务每 2 分钟调用一次，打印的内容由定时任务原样发到常浩私聊；没事什么都不打印（空输出不发）。
--dry-run 照常判断并打印，但不记状态（下次还会再报同样的内容）；
--replay-since 从给定时间起重读两只机器人的日志、按同样格式打印，不看也不改状态（核对用）。

做两件事：
1. 回退：读两只机器人 agent.log 自上次以来新增的回退记录：「Fallback activated: A → B」，以及计费原因时 Hermes 改写的
   「… refused for billing/credits — using fallback B …」。原因取同一会话、同一模型、10 分钟内最后一条「API call failed」
   （登录失效 / 额度或限流 / 模型长时间没输出 / 网络或代理 / 其他），合成一条消息，写清该做什么。
   第一次运行、状态丢失或损坏时只记住日志末尾，不补报历史。日志按大小轮转（agent.log → .1 → .2 → .3，改名 inode 不变）时，
   先按 inode 找到上次读的那份，把它剩下的和之后较新的备份按顺序读完；只读到最后一个换行，正在写的半行留给下次。
2. 登录：最多每小时查一次 `claude auth status`；没登录，或 loginExpiresAt 在 3 天内，提醒一次，同一天不重复。查不了不打印，
   只记在状态里，真掉线时第 1 条照样会报。
脚本自己出错时不以非零退出（那样定时任务每 2 分钟发一次失败通知），只打印一句出错提示，同一天不重复；出错的那只机器人
位置不推进，下次重读。唯一例外：状态文件写不进去（磁盘满、权限）时以非零退出，由定时任务的失败通知提醒去修。

为什么要有：2026-11-27 至 12-18 猛鬼兽 28 次退到 deepseek-flash，25 次是本机 claude 登录失效，3 次是本机代理断开；
原来只有次日 09:45 巡检报前一天的次数，飞书里当场看不到（#519）。

环境变量（自测用）：DT_HERMES_HOME Hermes 目录；DT_FALLBACK_STATE 状态文件；DT_CLAUDE_CMD 换 claude 命令；
DT_FALLBACK_PROXY 代理地址（默认取 HTTPS_PROXY，再没有用 http://127.0.0.1:8086）；DT_NOW（ISO 时间）指定现在。
"""
import argparse
import datetime as dt
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

HOME = Path.home()
HERMES = Path(os.environ.get("DT_HERMES_HOME", str(HOME / ".hermes"))).expanduser()
STATE = Path(os.environ.get("DT_FALLBACK_STATE",
                            str(HOME / "Library/Application Support/DigitalTwin/fallback_alert.json"))).expanduser()
CLAUDE = os.environ.get("DT_CLAUDE_CMD", "claude")
PATH = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:" + str(HOME / ".local/bin")
BOTS = (("猛鬼兽", ""), ("亚古兽", "profiles/agumon"))   # (名字, 相对 Hermes 目录)
BACKUPS = 3                    # Hermes 日志留几份备份（hermes_logging.py：每份 5 MB、3 份）
LOOKBACK = 256 * 1024          # 往回多读这么多字节找回退原因
MAX_READ = 8 * 1024 * 1024     # 一次最多读这么多新内容
MATCH_WINDOW = dt.timedelta(minutes=10)   # 失败记录离回退超过这么久就不当原因
AUTH_EVERY = 3600              # 秒：两次 claude auth status 之间
EXPIRY_WARN = dt.timedelta(days=3)
MAX_LINES = 5                  # 每类原因最多列几条

HEAD = r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})[,.]\d+ \w+ (?:\[(?P<tag>[^\]]+)\] )?\S+: "
FALLBACK = re.compile(HEAD + r"Fallback activated: (?P<old>.+?) → (?P<new>\S+)")
BILLING = re.compile(HEAD + r"Profile \S+: (?P<old>.+?) via \S+ refused for billing/credits — using fallback (?P<new>\S+) via")
FAILED = re.compile(HEAD + r"API call failed \(attempt ")
FIELDS = {k: re.compile(p) for k, p in (("etype", r" error_type=(\S+)"), ("model", r" model=(\S+)"),
                                        ("summary", r" summary=(.*)$"))}
REASONS = (
    ("login", re.compile(r"LoggedOut|no usable login|authentication_failed|OAuth session expired|HTTP 401|\b401\b|not logged in", re.I)),
    ("quota", re.compile(r"\b429\b|rate.?limit|usage limit|quota|credit|billing|overloaded", re.I)),
    ("stall", re.compile(r"no (?:substantive )?(?:model )?progress|no parsed stream|no SSE", re.I)),
    ("network", re.compile(r"Connection|ECONNRESET|Incomplete upstream|IncompleteRead|SSLEOF|EOF|timed? ?out|"
                           r"Broken pipe|RemoteDisconnected|refused|unreachable|resolve", re.I)),
)
TITLE = {"login": "登录失效", "quota": "额度或限流", "stall": "模型长时间没输出", "network": "网络或代理断了", "other": "其他错误"}


def now():
    raw = os.environ.get("DT_NOW")
    return dt.datetime.fromisoformat(raw) if raw else dt.datetime.now()


def read_state():
    try:
        s = json.loads(STATE.read_text(encoding="utf-8"))
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_name(STATE.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(STATE)


def read_range(path, start, end=None):
    with open(path, "rb") as f:
        f.seek(start)
        return f.read() if end is None else f.read(max(0, end - start))


def valid_pos(pos):
    """位置记录要 inode、offset 都是非负整数，否则当第一次运行（只记末尾，不补报）。"""
    if not isinstance(pos, dict):
        return None
    vals = (pos.get("inode"), pos.get("offset"))
    ok = all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in vals)
    return pos if ok else None


def backup_with(log, inode):
    for k in range(1, BACKUPS + 1):
        try:
            if log.with_name(f"{log.name}.{k}").stat().st_ino == inode:
                return k
        except OSError:
            continue
    return None


def new_text(log, pos):
    """返回 (上下文文本, 新内容在文本里的起点, 新的位置记录)；pos 为 None 时只记住末尾。"""
    try:
        st = log.stat()
    except OSError:
        return "", 0, pos
    here = {"inode": st.st_ino, "offset": st.st_size}
    if not pos:
        return "", 0, here
    start, chunks, ctx = pos["offset"], [], 0
    if pos["inode"] != st.st_ino:       # 轮转过：从上次那份读起，再按从旧到新读完之后的备份
        k = backup_with(log, pos["inode"])
        if k:
            ctx = min(start, LOOKBACK)
            chunks.append(read_range(log.with_name(f"{log.name}.{k}"), start - ctx))
            chunks += [read_range(log.with_name(f"{log.name}.{j}"), 0) for j in range(k - 1, 0, -1)]
        start = 0
    elif st.st_size < start:            # 被截短：从头读
        start = 0
    else:
        ctx = min(start, LOOKBACK)
    lead = start - (0 if chunks else ctx)
    tail = read_range(log, lead, min(st.st_size, start + MAX_READ))
    cut = max(tail.rfind(b"\n") + 1, start - lead)   # 只读到最后一个换行：正在写的半行留给下次
    here["offset"] = lead + cut
    chunks.append(tail[:cut])
    chunks = [c if c.endswith(b"\n") or not c else c + b"\n" for c in chunks]   # 备份末行没换行时别和下一份粘上
    data = b"".join(chunks)
    return data.decode("utf-8", errors="replace"), len(data[:ctx].decode("utf-8", errors="replace")), here


def classify(blob):
    for name, pat in REASONS:
        if pat.search(blob):
            return name
    return "other"


def parse_ts(ts):
    return dt.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")


def cause(fail, old, ts):
    """同一会话最后一条失败，模型对得上、时间在窗口内才算原因。"""
    if not fail or (fail["model"] and fail["model"] != old) or parse_ts(ts) - parse_ts(fail["ts"]) > MATCH_WINDOW:
        return "other", ""
    return classify(f"{fail['etype']} {fail['summary']}"), fail["summary"]


def find_fallbacks(text, begin=0, since=None):
    """在 text 里找回退；只算 begin 之后（或 since 时间之后）的。"""
    last_fail, out, offset = {}, [], 0
    for line in text.splitlines(keepends=True):
        at = offset
        offset += len(line)
        line = line.rstrip("\n")
        fb = FALLBACK.match(line)
        bill = None if fb else BILLING.match(line)
        hit = fb or bill
        if hit:
            if at >= begin and (since is None or hit["ts"] >= since):
                reason, summary = ("quota", "") if bill else cause(last_fail.get(hit["tag"]), hit["old"], hit["ts"])
                out.append({"ts": hit["ts"], "tag": hit["tag"] or "", "old": hit["old"], "new": hit["new"],
                            "reason": reason, "summary": summary})
            continue
        m = FAILED.match(line)
        if m:
            got = {}
            for k, p in FIELDS.items():
                f = p.search(line)
                got[k] = f.group(1).strip() if f else ""
            last_fail[m["tag"]] = {"ts": m["ts"], **got}
    return out


def job_names(home):
    try:
        d = json.loads((home / "cron/jobs.json").read_text(encoding="utf-8"))
        jobs = d.get("jobs") if isinstance(d, dict) else d
        return {j.get("id"): j.get("name") or j.get("id") for j in (jobs or []) if isinstance(j, dict)}
    except Exception:   # 名字只是锦上添花，读不了就显示编号
        return {}


def where(tag, names):
    m = re.match(r"cron_([0-9a-f]+)_", tag)
    if m:
        return f"定时任务「{names.get(m.group(1), m.group(1))}」"
    return f"会话 {tag}" if tag else "未标会话"


def proxy():
    raw = (os.environ.get("DT_FALLBACK_PROXY") or os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
           or "http://127.0.0.1:8086")
    try:
        u = urlsplit(raw if "://" in raw else "http://" + raw)
        return u.hostname or "127.0.0.1", u.port or 80   # 只用主机和端口，不碰里面可能带的账号
    except ValueError:   # 端口写坏
        return "127.0.0.1", 8086


def proxy_line():
    host, port = proxy()
    try:
        with socket.create_connection((host, port), timeout=2):
            state = "在听"
    except OSError:
        state = "没在听"
    return host, port, state


def advice(reason, old, bot):
    if reason == "login":
        if "claude" in old.lower():
            return ("在走代理的终端里重新登录：`HTTPS_PROXY=http://127.0.0.1:8086 HTTP_PROXY=http://127.0.0.1:8086 claude auth login`，"
                    "登完跑 `claude auth status` 看到 loggedIn: true（全局坑 G-27：没走代理的终端会假登录）。")
        prof = "" if bot == "猛鬼兽" else " -p agumon"
        return f"主模型 {old} 的登录失效，在终端跑 `hermes{prof} auth refresh openai-codex`。"
    if reason == "network":
        host, port, state = proxy_line()
        return f"看闪电猫加速器有没有连上（Hermes 走 {host}:{port}，现在{state}）。"
    if reason == "quota":
        return "主模型额度用完或被限流，等恢复；急用可以在私聊说一声换模型。"
    if reason == "stall":
        return "上游很久没回内容，偶发可以不管；连着出现再看日志。"
    return "原因没认出来，详见 ~/.hermes/logs/agent.log（亚古兽在 profiles/agumon/logs/）。"


def render(found, names):
    """found: {bot: [回退...]} → 消息文本；没有回退返回空串。"""
    parts = []
    for bot, items in found.items():
        groups = {}
        for it in items:
            groups.setdefault((it["reason"], it["old"], it["new"]), []).append(it)
        for (reason, old, new), its in groups.items():
            head = f"⚠️ {bot}从 {old} 退到备用模型 {new}：{TITLE[reason]}，{len(its)} 次"
            rows = []
            for it in its[-MAX_LINES:]:
                why = f"（{it['summary'][:120]}）" if reason == "other" and it["summary"] else ""
                rows.append(f"- {it['ts'][5:16]} {where(it['tag'], names.get(bot, {}))}{why}")
            if len(its) > MAX_LINES:
                rows.insert(0, f"- 另有 {len(its) - MAX_LINES} 次更早的，略")
            parts.append("\n".join([head] + rows + ["处理：" + advice(reason, old, bot)]))
    return "\n\n".join(parts)


def check_auth(state, t):
    """返回提醒文本或空串；会改 state。"""
    try:
        last = dt.datetime.fromisoformat(state.get("auth_checked_at") or "")
    except (TypeError, ValueError):
        last = None
    if last and (t - last).total_seconds() < AUTH_EVERY:
        return ""
    state["auth_checked_at"] = t.isoformat(timespec="seconds")
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}   # 别继承桌面应用的转发地址
    env["PATH"] = PATH + ":" + env.get("PATH", "")
    try:
        r = subprocess.run([CLAUDE, "auth", "status"], capture_output=True, text=True, timeout=30, env=env)
        info = json.loads(r.stdout)
        if not isinstance(info, dict):
            raise ValueError("not an object")
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        state["auth_error"] = f"{type(e).__name__}"
        return ""
    state.pop("auth_error", None)
    msg = ""
    if not info.get("loggedIn"):
        msg = "⚠️ 猛鬼兽用的本机 Claude 没登录，Opus 会退到备用模型。"
    else:
        try:
            exp = dt.datetime.fromisoformat(str(info.get("loginExpiresAt")).replace("Z", "+00:00"))
            exp = exp.astimezone().replace(tzinfo=None)
        except (TypeError, ValueError):
            exp = None
        if exp and exp - t < EXPIRY_WARN:
            msg = f"⏰ 猛鬼兽用的本机 Claude 登录 {exp:%m-%d %H:%M} 到期，到期后 Opus 会退到备用模型。"
    if not msg or state.get("auth_reminded_on") == t.date().isoformat():
        return ""
    state["auth_reminded_on"] = t.date().isoformat()
    return msg + "\n处理：" + advice("login", "claude", "猛鬼兽")


def replay(since, names):
    found = {}
    for bot, sub in BOTS:
        log = (HERMES / sub if sub else HERMES) / "logs/agent.log"
        text = ""
        for p in [log.with_name(f"{log.name}.{k}") for k in range(BACKUPS, 0, -1)] + [log]:
            if p.exists():
                part = p.read_text(encoding="utf-8", errors="replace")
                text += part if part.endswith("\n") or not part else part + "\n"
        found[bot] = find_fallbacks(text, since=since)
    return render(found, names)


def scan(state, errors):
    """两只机器人各自读；返回 (回退, 新位置)。出错的那只位置不动，下次重读；位置要等消息排好才写回。"""
    if not isinstance(state.get("logs"), dict):   # 损坏的状态当成第一次运行：只记末尾，不补报
        state["logs"] = {}
    found, pending = {}, {}
    for bot, sub in BOTS:
        log = (HERMES / sub if sub else HERMES) / "logs/agent.log"
        try:
            text, begin, here = new_text(log, valid_pos(state["logs"].get(bot)))
            found[bot] = find_fallbacks(text, begin) if text else []
        except Exception as e:
            errors.append(f"{bot}：{type(e).__name__}: {str(e)[:120]}")
            continue
        if here:
            pending[bot] = here
    return found, pending


def main(argv=None):
    ap = argparse.ArgumentParser(description="主模型回退提醒：两只机器人退到备用模型、Claude 登录快到期时私信常浩（#519）")
    ap.add_argument("--dry-run", action="store_true", help="照常判断并打印，不记状态")
    ap.add_argument("--replay-since", metavar="时间", help="从这个时间（YYYY-MM-DD HH:MM）起重读日志打印，不看也不改状态")
    args = ap.parse_args(argv)
    t = now()
    names = {bot: job_names(HERMES / sub if sub else HERMES) for bot, sub in BOTS}
    if args.replay_since:
        out = replay(args.replay_since, names)
        if out:
            print(out)
        return 0
    state, msgs, errors = read_state(), [], []
    try:   # 出错不以非零退出，否则定时任务每 2 分钟发一次失败通知
        found, pending = scan(state, errors)
        msgs.append(render(found, names))
        state["logs"].update(pending)   # 消息排好了才推进位置，排版出错时下次重报
    except Exception as e:
        errors.append(f"{type(e).__name__}: {str(e)[:120]}")
    try:
        msgs.append(check_auth(state, t))
    except Exception as e:
        errors.append(f"{type(e).__name__}: {str(e)[:120]}")
    if errors:
        state["last_error"] = {"at": t.isoformat(timespec="seconds"), "what": errors}
        if state.get("error_reported_on") != t.date().isoformat():
            state["error_reported_on"] = t.date().isoformat()
            msgs.append(f"⚠️ 回退提醒脚本自己出错了（{'；'.join(errors)}），今天不再重复；详情在 {STATE}")
    msgs = [m for m in msgs if m]
    if msgs:
        print("\n\n".join(msgs))
    if not args.dry_run:
        write_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
