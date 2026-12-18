"""主模型回退提醒（#519）：猛鬼兽、亚古兽退到备用模型时当场私信常浩，本机 Claude 登录快到期时提前提醒。纯脚本、不调用模型。

用法：python3 fallback_alert.py [--dry-run] [--replay-since "YYYY-MM-DD HH:MM"]
由 Hermes 无模型定时任务每 2 分钟调用一次，打印的内容由定时任务原样发到常浩私聊；没事什么都不打印（空输出不发）。
--dry-run 照常判断并打印，但不记状态（下次还会再报同样的内容）；
--replay-since 从给定时间起重读两只机器人的日志、按同样格式打印，不看也不改状态（核对用）。

做两件事：
1. 回退：读两只机器人 agent.log 自上次以来新增的「Fallback activated」行，按前面同一会话最后一条「API call failed」判原因
   （登录失效 / 网络或代理 / 额度或限流 / 其他），合成一条消息，写清该做什么。第一次运行只记住日志末尾，不补报历史；
   日志按大小轮转（agent.log → agent.log.1）时，先把旧文件剩下的读完。
2. 登录：最多每小时查一次 `claude auth status`；没登录，或 loginExpiresAt 在 3 天内，提醒一次，同一天不重复。查不了不打印，
   只记在状态里，真掉线时第 1 条照样会报。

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
LOOKBACK = 256 * 1024          # 往回多读这么多字节找回退原因
MAX_READ = 8 * 1024 * 1024     # 一次最多读这么多新内容，防止状态丢失后一口气读整份旧日志
AUTH_EVERY = 3600              # 秒：两次 claude auth status 之间
EXPIRY_WARN = dt.timedelta(days=3)
MAX_LINES = 5                  # 每类原因最多列几条

FALLBACK = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}):\d{2}[,.]\d+ \w+ (?:\[(?P<tag>[^\]]+)\] )?\S+: "
                      r"Fallback activated: (?P<old>.+?) → (?P<new>\S+)")
FAILED = re.compile(r"(?:\[(?P<tag>[^\]]+)\] )?\S+: API call failed \(attempt [^)]*\)"
                    r"(?: error_type=(?P<etype>\S+))?.*?(?: summary=(?P<summary>.*))?$")
REASONS = (
    ("login", re.compile(r"LoggedOut|no usable login|authentication_failed|OAuth session expired|HTTP 401|\b401\b|not logged in", re.I)),
    ("quota", re.compile(r"\b429\b|rate.?limit|usage limit|quota|credit|billing|overloaded", re.I)),
    ("network", re.compile(r"Connection|ECONNRESET|Incomplete upstream|IncompleteRead|SSLEOF|EOF|timed? ?out|"
                           r"Broken pipe|RemoteDisconnected|refused|unreachable|resolve", re.I)),
)
TITLE = {"login": "登录失效", "network": "网络或代理断了", "quota": "额度或限流", "other": "其他错误"}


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


def read_range(path, start, end):
    with open(path, "rb") as f:
        f.seek(start)
        return f.read(max(0, end - start))


def new_text(log, pos):
    """返回 (上下文文本, 新内容在文本里的起点, 新的位置记录)；pos 为 None 时只记住末尾。"""
    try:
        st = log.stat()
    except OSError:
        return "", 0, pos
    here = {"inode": st.st_ino, "offset": st.st_size}
    if not pos:
        return "", 0, here
    chunks = []
    start = pos.get("offset", 0)
    if pos.get("inode") != st.st_ino:   # 轮转过：先读完旧文件（改名成 agent.log.1，inode 不变）
        old = log.with_name(log.name + ".1")
        try:
            if old.stat().st_ino == pos.get("inode"):
                chunks.append(read_range(old, max(0, start - LOOKBACK), old.stat().st_size))
                ctx = min(start, LOOKBACK)
            else:
                ctx = 0
        except OSError:
            ctx = 0
        start = 0
    elif st.st_size < start:            # 被截短：从头读
        start, ctx = 0, 0
    else:
        ctx = min(start, LOOKBACK)
    end = min(st.st_size, start + MAX_READ)
    lead = start - (ctx if not chunks else 0)
    tail = read_range(log, lead, end)
    cut = tail.rfind(b"\n") + 1        # 只读到最后一个换行：正在写的半行留给下次，免得越过去漏报
    if lead + cut <= start:             # 新内容里还没有完整的一行
        cut = start - lead
    chunks.append(tail[:cut])
    here["offset"] = lead + cut
    data = b"".join(chunks)
    return data.decode("utf-8", errors="replace"), len(data[:ctx].decode("utf-8", errors="replace")), here


def classify(failure):
    if not failure:
        return "other", ""
    etype, summary = failure
    blob = f"{etype} {summary}"
    for name, pat in REASONS:
        if pat.search(blob):
            return name, summary
    return "other", summary


def find_fallbacks(text, begin=0, since=None):
    """在 text 里找回退；只算 begin 之后（或 since 时间之后）的，原因从同一会话前面最后一条失败里取。"""
    last_fail, out, offset = {}, [], 0
    for line in text.splitlines(keepends=True):
        at = offset
        offset += len(line)
        line = line.rstrip("\n")
        fb = FALLBACK.match(line)
        if fb:
            if at >= begin and (since is None or fb["ts"] >= since):
                reason, summary = classify(last_fail.get(fb["tag"]))
                out.append({"ts": fb["ts"], "tag": fb["tag"] or "", "old": fb["old"], "new": fb["new"],
                            "reason": reason, "summary": summary})
            continue
        if "API call failed" in line:
            m = FAILED.search(line)
            if m:
                last_fail[m["tag"]] = (m["etype"] or "", (m["summary"] or "").strip())
    return out


def job_names(home):
    try:
        d = json.loads((home / "cron/jobs.json").read_text(encoding="utf-8"))
        jobs = d.get("jobs", []) if isinstance(d, dict) else d
        return {j.get("id"): j.get("name") or j.get("id") for j in jobs if isinstance(j, dict)}
    except (OSError, ValueError):
        return {}


def where(tag, names):
    m = re.match(r"cron_([0-9a-f]+)_", tag)
    if m:
        return f"定时任务「{names.get(m.group(1), m.group(1))}」"
    return f"会话 {tag}" if tag else "未标会话"


def proxy():
    raw = (os.environ.get("DT_FALLBACK_PROXY") or os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
           or "http://127.0.0.1:8086")
    u = urlsplit(raw if "://" in raw else "http://" + raw)
    return u.hostname or "127.0.0.1", u.port or 80   # 只用主机和端口，不碰里面可能带的账号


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
    return "原因没认出来，详见 ~/.hermes/logs/agent.log（亚古兽在 profiles/agumon/logs/）。"


def render(found, names):
    """found: {bot: [回退...]} → 消息文本；没有回退返回空串。"""
    parts = []
    for bot, items in found.items():
        if not items:
            continue
        groups = {}
        for it in items:
            groups.setdefault((it["reason"], it["old"], it["new"]), []).append(it)
        for (reason, old, new), its in groups.items():
            head = f"⚠️ {bot}从 {old} 退到备用模型 {new}：{TITLE[reason]}，{len(its)} 次"
            rows = []
            for it in its[-MAX_LINES:]:
                why = f"（{it['summary'][:120]}）" if reason == "other" and it["summary"] else ""
                rows.append(f"- {it['ts'][5:]} {where(it['tag'], names[bot])}{why}")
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
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        state["auth_error"] = f"{type(e).__name__}"
        return ""
    state.pop("auth_error", None)
    msg = ""
    if not info.get("loggedIn"):
        msg = "⚠️ 猛鬼兽用的本机 Claude 没登录，Opus 会退到备用模型。"
    else:
        raw = info.get("loginExpiresAt")
        try:
            exp = dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
        except ValueError:
            exp = None
        if exp and exp - t < EXPIRY_WARN:
            msg = f"⏰ 猛鬼兽用的本机 Claude 登录 {exp:%m-%d %H:%M} 到期，到期后 Opus 会退到备用模型。"
    if not msg or state.get("auth_reminded_on") == t.date().isoformat():
        return ""
    state["auth_reminded_on"] = t.date().isoformat()
    return msg + "\n处理：" + advice("login", "claude", "猛鬼兽")


def main(argv=None):
    ap = argparse.ArgumentParser(description="主模型回退提醒：两只机器人退到备用模型、Claude 登录快到期时私信常浩（#519）")
    ap.add_argument("--dry-run", action="store_true", help="照常判断并打印，不记状态")
    ap.add_argument("--replay-since", metavar="时间", help="从这个时间（YYYY-MM-DD HH:MM）起重读日志打印，不看也不改状态")
    args = ap.parse_args(argv)
    t = now()
    names = {bot: job_names(HERMES / sub if sub else HERMES) for bot, sub in BOTS}
    if args.replay_since:
        found = {}
        for bot, sub in BOTS:
            log = (HERMES / sub if sub else HERMES) / "logs/agent.log"
            text = ""
            for p in (log.with_name(log.name + ".1"), log):
                if p.exists():
                    text += p.read_text(encoding="utf-8", errors="replace")
            found[bot] = find_fallbacks(text, since=args.replay_since)
        out = render(found, names)
        if out:
            print(out)
        return 0
    state = read_state()
    if not isinstance(state.get("logs"), dict):   # 损坏的状态当成第一次运行：只记末尾，不补报
        state["logs"] = {}
    logs = state["logs"]
    found = {}
    for bot, sub in BOTS:
        log = (HERMES / sub if sub else HERMES) / "logs/agent.log"
        pos = logs.get(bot)
        text, begin, here = new_text(log, pos if isinstance(pos, dict) else None)
        found[bot] = find_fallbacks(text, begin) if text else []
        if here:
            logs[bot] = here
    msgs = [m for m in (render(found, names), check_auth(state, t)) if m]
    if msgs:
        print("\n\n".join(msgs))
    if not args.dry_run:
        write_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
