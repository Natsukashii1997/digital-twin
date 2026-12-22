#!/usr/bin/env python3
"""每周提案收口（#61，《工程流程》第 8 节第 2 条）：把新的待决提案打包成选择题发到常浩私聊，常浩回复后写回结论。

只发新的（#524）：以前哪张卡片都没编过号的才算新，按 key 认（同一条坑以后又再犯，还是那一条提案）。没有新提案的那周不发；
有新的就只列新的，旧的只写一句「还有 N 条旧的没定」和查看命令。没提到的、回「延期」的都不再重列，随时能引用原来那张卡片定。
归档（archive）给旧的标上「<日期> 归档，不再推送」：原来的记录不删，list --old 能查，也照样能定，只是不推送、不计入旧的几条。
没有新提案也会发的只有一种情况：「再犯与待提升」没取到，不知道有没有新的，照发一张写明原因。
期号状态读不出来时停下报错，不当成空的：那样会把旧的全当新的重发，还会盖掉归档。

四类来源，各自的结论写回它原来的位置：
  会话复盘   ~/session-retro/*/提案.md 里的「### A1 …」条目；结论写成条目标题下一行「- 结论：采纳（日期，说明）」
  牛马之家   每周整理目录里最新一期（YYYY-MM-DD.md）的「### W…」条目和「上次未决」；结论按该目录 decisions.md
             自己的约定追加一行「- 编号　采纳/否决/待定　日期　说明」。被新条目「取代」的旧编号不单列，新条目定了一并记上
  LESSONS    默认不列（常浩 2026-11-07：hook 命中只是关键词匹配，太吵）。设 DT_LESSONS_MIN_PROJECTS=N 才列：agent-kit
             LESSONS.md 里「升级：未升级」、近 7 天被 hook 在 N 个以上名册项目碰到的全局坑（只是候选）；
             结论记在影子目录 lessons-decisions.md（同上格式）
  再犯与待提升（#216，常浩 2026-11-18 定）：调 agent-kit 每周汇总 `node tools/weekly-review.mjs --json`（agent-kit#80，
             从 agent-kit 主目录跑；怎么认条目只在那边做一份，这里只消费结果），只列两种：写了「再犯：G-xx」的全局坑
             （按坑汇总，〔文字〕〔提醒〕层又再犯的「升级首选」最前）和升级行明确写了「提议提升」的项目坑（〔提议〕）；
             每期最多 7 条，超出的在卡片上写「另有 N 条」，全部记在期号状态里、`list` 打印。取不到（没有 node、
             脚本不在、出错、超时、格式不对）时卡片照常发其他来源，并写一句这一类本期没取到及原因；只有这句也照发。
             结论记在影子目录 guards-decisions.md（同上格式），不替常浩落地、不改各项目的坑记录
卡片末尾另有一栏「已修未合并」（复盘 N3，常浩 2026-11-20 批，unmerged_fixes.py）：名册里写了 github 的仓库，开着超过 3 天的
修复类 PR，和多个开着的 PR 里重复的同一处改动。只提醒、不编号、不用回复，Hermes 不写推荐；每次汇总都调 gh（只读）。
没查到的仓库写明原因，不当成 0 条；这一栏只跟着要发的卡片走，自己有内容也不单独发（#524）。
「延期」记成「待定」，没提到的编号保持待决。采纳只记结论，不替常浩落地那条规则。

用法：
  proposal_digest.py [send] [--dry-run] [--force] 汇总并发卡片（不带子命令就是 send；没有新提案或本期已发时不输出，--dry-run 会说「这周不发」）
  proposal_digest.py draft                        打印本期新提案和原文摘录（JSON），给 Hermes 写推荐；没有新提案时不输出
  proposal_digest.py send --recommend 推荐.json    卡片每条带上 Hermes 的推荐（{提案 key: {verdict, why}}），常浩可回「按推荐」
  proposal_digest.py list [--issue N]             打印最近一期（或第 N 期）的编号、推荐和回复次数（Hermes 技能核对用）
  proposal_digest.py list --old                   打印旧的没定的和已归档的，每条带「第几期第几条」
  proposal_digest.py apply "采纳 1 3，否 2，延期 其余" [--issue N] [--dry-run]   写回结论，默认记最近一期（只在常浩本人私聊回复后由 Hermes 调用）
  proposal_digest.py archive [--dry-run]          把现在旧的没定的（含超出 7 条没列上的）标成归档；先备份期号状态，跑第二次不再改

回复的写法（脚本只认这一种，Hermes 技能先把常浩的话整理成这样）：动词后跟编号，动词有 采纳 / 否（否决）/ 延期（待定）；
编号用空格、逗号或顿号隔开，可写范围「4-6」，「其余」指这一期还没点到的全部编号。
以「按推荐」开头表示先全部照卡片上的推荐，后面写的覆盖推荐，如「按推荐，2 改否」；没推荐的编号保持待决。

环境变量：DT_RETRO_ROOT、DT_NIUMA_REVIEW、DT_LESSONS、AGENT_KIT_STATE_DIR（读 lessons-hits.jsonl）、DT_ROSTER、
DT_PROPOSAL_DIR（期号状态）、DT_SHADOW_DIR（lessons-decisions.md）、FEISHU_HOME_CHANNEL（私聊 chat_id；没有时只从
DT_HERMES_ENV，默认 ~/.hermes/.env，读这一项）、
DT_LARK_CLI（换 lark-cli，自测用）、DT_NOW（ISO 时间），DT_LESSONS_MIN_PROJECTS（默认 0 = 不列 LESSONS 候选）、
DT_WEEKLY_REVIEW（agent-kit 每周汇总脚本；node 先找 PATH，再找 /opt/homebrew/bin、/usr/local/bin、~/.nvm，
Hermes 定时任务的 PATH 里没有 nvm）、DT_GH（已修未合并用的 gh，自测用；默认先找 PATH，再找 /opt/homebrew/bin、/usr/local/bin）。
"""
import argparse
import datetime as dt
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

import unmerged_fixes
from feishu_home import home_chat
from tidings_weekly import SendError, send

HOME = Path.home()
RETRO_ROOT = Path(os.environ.get("DT_RETRO_ROOT", "~/session-retro")).expanduser()
NIUMA = Path(os.environ.get("DT_NIUMA_REVIEW", "~/Library/Application Support/NiumaHome/evidence/weekly-review")).expanduser()
LESSONS = Path(os.environ.get("DT_LESSONS", "~/Documents/ChatGPT/个人/work/agent-kit/LESSONS.md")).expanduser()
KIT_STATE = Path(os.environ.get("AGENT_KIT_STATE_DIR", "~/Library/Application Support/agent-kit")).expanduser()
ROSTER = Path(os.environ.get("DT_ROSTER", "~/Documents/ChatGPT/个人/work/digital-twin/projects.json")).expanduser()
STATE_DIR = Path(os.environ.get("DT_PROPOSAL_DIR", "~/Library/Application Support/DigitalTwin/proposals")).expanduser()
SHADOW = Path(os.environ.get("DT_SHADOW_DIR", "~/Library/Application Support/DigitalTwin/shadow")).expanduser()
STATE = STATE_DIR / "digest.json"
LESSONS_LEDGER = SHADOW / "lessons-decisions.md"
MIN_PROJECTS = int(os.environ.get("DT_LESSONS_MIN_PROJECTS", "0"))   # 0 = 不列
WEEKLY_REVIEW = Path(os.environ.get("DT_WEEKLY_REVIEW",
                                    "~/Documents/ChatGPT/个人/work/agent-kit/tools/weekly-review.mjs")).expanduser()
GUARDS_LEDGER = SHADOW / "guards-decisions.md"
GUARDS_MAX = 7          # 常浩 2026-11-18 定：再犯与待提升每期最多 7 条
GUARDS_SCHEMA = 1       # agent-kit weekly-review.mjs --json 的 schema
GUARDS_TIMEOUT = 60
GUARDS_GROUP = "再犯与待提升"
OLD_CMD = "/usr/bin/python3 ~/.hermes/scripts/proposal_digest.py list --old"
BJ = dt.timezone(dt.timedelta(hours=8))
OVERDUE_DAYS = 7
TITLE_MAX = 48
ADOPT, REJECT, DEFER = "采纳", "否决", "待定"
SEP = "　"   # 全角空格，decisions.md 的分隔符

RETRO_HEAD = re.compile(r"^### ([A-Z]\d+) (.+?)(?: · (.+))?\s*$")
NIUMA_HEAD = re.compile(r"^### (W\d{4}-\d{2}-\d{2}-\d+)\s*$")
NIUMA_OPEN = re.compile(r"^- (W\d{4}-\d{2}-\d{2}-\d+)\s+(.+)$")
DECISION = re.compile(r"^- (\S+)[\s　]+(采纳|否决|待定)[\s　]+(\S+)[\s　]*(.*)$")
SUPERSEDE = re.compile(r"取代 ?(W\d{4}-\d{2}-\d{2}-\d+)")
LESSON_HEAD = re.compile(r"^## (G-\d+) (.+?)\s*$")


class ReplyError(ValueError):
    """回复看不懂，或编号不对；一条都不写。"""


def today():
    v = os.environ.get("DT_NOW")
    t = dt.datetime.fromisoformat(v) if v else dt.datetime.now(BJ)
    return (t if t.tzinfo else t.replace(tzinfo=BJ)).astimezone(BJ)


def short(s):
    s = re.sub(r"\*\*|`", "", s).strip()
    s = re.split(r"[。；]", s)[0]
    return s if len(s) <= TITLE_MAX else s[:TITLE_MAX - 1] + "…"


def atomic_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + "-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def read_decisions(path):
    """{编号: 最后一次的结论}（后写的覆盖先写的，同 decisions.md 的约定）。"""
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            m = DECISION.match(line.strip())
            if m:
                out[m.group(1)] = m.group(2)
    return out


def append_decision(path, pid, verdict, day, note, header=None):
    text = path.read_text(encoding="utf-8") if path.exists() else (header or "")
    if text and not text.endswith("\n"):
        text += "\n"
    atomic_write(path, text + f"- {pid}{SEP}{verdict}{SEP}{day}{SEP}{note}\n")


# ---------- 三类来源 ----------

def collect_retro():
    items = []
    for f in sorted(RETRO_ROOT.glob("*/提案.md")):
        run = f.parent.name
        day = run.split("_")[-1]
        section_ok, cur = True, None
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                section_ok = not any(w in line for w in ("已覆盖", "筛掉"))
                cur = None
                continue
            m = RETRO_HEAD.match(line)
            if m and section_ok:
                cur = {"key": f"retro:{run}:{m.group(1)}", "source": "retro", "group": f"会话复盘（{run.replace('_', ' 至 ')}）",
                       "id": m.group(1), "title": short(m.group(2)) + (f" · {m.group(3)}" if m.group(3) else ""),
                       "date": day, "file": str(f), "decided": False, "body": [line]}
                items.append(cur)
            elif line.startswith("#"):
                cur = None
            elif cur and line.startswith("- 结论："):
                cur["decided"] = line[len("- 结论："):].startswith((ADOPT, REJECT))   # 延期的仍算没定
            elif cur:
                cur["body"].append(line)
    return [i for i in items if not i["decided"]]


def niuma_latest():
    files = sorted(p for p in NIUMA.glob("*.md") if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.md", p.name))
    return files[-1] if files else None


def collect_niuma():
    latest = niuma_latest()
    if latest is None:
        return []
    decided = read_decisions(NIUMA / "decisions.md")
    items, supersede, cur, section = [], {}, None, ""
    for line in latest.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            section, cur = line[3:], None
            continue
        m = NIUMA_HEAD.match(line)
        if m:
            cur = {"key": f"niuma:{m.group(1)}", "source": "niuma", "group": f"牛马之家每周整理（{latest.stem}）",
                   "id": m.group(1), "title": "", "date": m.group(1)[1:11], "file": str(NIUMA / "decisions.md"),
                   "body": [line]}
            items.append(cur)
            continue
        m = NIUMA_OPEN.match(line)
        if m and "上次未决" in section:
            items.append({"key": f"niuma:{m.group(1)}", "source": "niuma", "group": "牛马之家上次未决",
                          "id": m.group(1), "title": short(m.group(2)), "date": m.group(1)[1:11],
                          "file": str(NIUMA / "decisions.md"), "body": [line]})
            continue
        if cur:
            cur["body"].append(line)
            if not cur["title"] and line.startswith("- **建议**："):
                cur["title"] = short(line.split("：", 1)[1])
            for old in SUPERSEDE.findall(line):
                if old != cur["id"]:
                    supersede[old] = cur["id"]
    for i in items:
        i["absorbs"] = sorted(o for o, n in supersede.items() if n == i["id"] and decided.get(o) not in (ADOPT, REJECT))
    return [i for i in items if i["id"] not in supersede and decided.get(i["id"]) not in (ADOPT, REJECT)]


def roster_paths():
    try:
        projects = json.loads(ROSTER.read_text(encoding="utf-8"))["projects"]
    except (OSError, ValueError, KeyError):
        return []
    return sorted(((str(Path(p["path"]).expanduser()), p["id"]) for p in projects if p.get("path")), key=lambda x: -len(x[0]))


UPGRADE_STATUSES = ("未升级", "不升级", "部分升级")


def parse_upgrade(text):
    """解析「- 升级：」后面的内容，返回 (层级, 状态)。

    开头可能带层级标签，如「〔提醒〕未升级」（agent-kit#57），没有标签时层级为 None。
    状态是「未升级 / 不升级 / 部分升级 / 已升级」之一：以前三个词开头的照词取，其余（「已升级：…」「机器拦截…」）算已升级。
    """
    text = text.strip()
    m = re.match(r"〔([^〕]*)〕", text)
    level = m.group(1) if m else None
    rest = text[m.end():] if m else text
    status = next((s for s in UPGRADE_STATUSES if rest.startswith(s)), "已升级")
    return level, status


def collect_lessons(now):
    if MIN_PROJECTS <= 0 or not LESSONS.exists():
        return []
    lessons, cur = {}, None
    for line in LESSONS.read_text(encoding="utf-8").splitlines():
        m = LESSON_HEAD.match(line)
        if m:
            cur = m.group(1)
            lessons[cur] = {"title": re.sub(r"（\d{4}-\d{2}-\d{2}.*?）$", "", m.group(2)), "level": None, "status": "已升级", "upgraded": True}
        elif line.startswith("## "):
            cur = None
        elif cur and line.startswith("- 升级："):
            level, status = parse_upgrade(line[len("- 升级："):])
            # 只有「未升级」进候选；「不升级」是常浩定过的，按 LESSONS 等新的跨项目再犯再评估，不凭命中重提
            lessons[cur].update(level=level, status=status, upgraded=status != "未升级")
    hits_file = KIT_STATE / "lessons-hits.jsonl"
    if not hits_file.exists():
        return []
    paths, since, by = roster_paths(), now - dt.timedelta(days=7), {}
    for line in hits_file.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
            t = dt.datetime.fromisoformat(row["time"].replace("Z", "+00:00"))
        except (ValueError, KeyError, TypeError):
            continue
        if t < since:
            continue
        cwd = row.get("cwd") or ""
        pid = next((i for p, i in paths if cwd == p or cwd.startswith(p + "/")), None)
        if pid is None:
            continue
        for gid in row.get("ids") or []:
            by.setdefault(gid, set()).add(pid)
    decided = read_decisions(LESSONS_LEDGER)
    out = []
    for gid, projects in sorted(by.items(), key=lambda x: (-len(x[1]), x[0])):
        info = lessons.get(gid)
        if not info or info["upgraded"] or len(projects) < MIN_PROJECTS or decided.get(gid) in (ADOPT, REJECT):
            continue
        out.append({"key": f"lessons:{gid}", "source": "lessons", "group": "LESSONS 升级候选（hook 命中，不等于真出过事）",
                    "id": gid, "title": short(info["title"]) + f"（{len(projects)} 个项目：{'、'.join(sorted(projects))}）",
                    "date": now.date().isoformat(), "file": str(LESSONS_LEDGER),
                    "body": [f"## {gid} {info['title']}", f"近 7 天被 hook 碰到的名册项目：{'、'.join(sorted(projects))}"]})
    return out


def find_node():
    extra = ["/opt/homebrew/bin", "/usr/local/bin", *sorted(glob.glob(str(HOME / ".nvm/versions/node/*/bin")), reverse=True)]
    return shutil.which("node", path=os.pathsep.join([*os.environ.get("PATH", "").split(os.pathsep), *extra]))


def weekly_review():
    """跑 agent-kit 每周汇总的 --json，返回 (数据, 取不到的原因)。"""
    if not WEEKLY_REVIEW.is_file():
        return None, f"找不到 agent-kit 每周汇总脚本 {WEEKLY_REVIEW}"
    node = find_node()
    if not node:
        return None, "找不到 node"
    try:
        r = subprocess.run([node, str(WEEKLY_REVIEW), "--json"], cwd=WEEKLY_REVIEW.parent, capture_output=True,
                           text=True, timeout=GUARDS_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, f"每周汇总超过 {GUARDS_TIMEOUT} 秒没跑完"
    except OSError as e:
        return None, f"每周汇总启动不了（{e.strerror or e}）"
    if r.returncode != 0:
        why = (r.stderr.strip().splitlines() or ["没有说明"])[-1][:80]
        return None, f"每周汇总出错（退出码 {r.returncode}：{why}）"
    try:
        data = json.loads(r.stdout)
    except ValueError:
        return None, "每周汇总的输出不是 JSON（agent-kit 主目录可能还没有 --json，见 agent-kit#80）"
    if not isinstance(data, dict) or data.get("schema") != GUARDS_SCHEMA:
        return None, f"每周汇总的 schema 不是 {GUARDS_SCHEMA}（{data.get('schema') if isinstance(data, dict) else '不是对象'}），两边要一起改"
    if not isinstance(data.get("recurrences"), list) or not isinstance(data.get("promotions"), list):
        return None, "每周汇总的输出缺 recurrences / promotions"
    return data, None


def collect_guards(now):
    """再犯与待提升：返回 (全部还没定的, 取不到的原因)。每期最多 7 条在 pick 里分完新旧再截。"""
    data, err = weekly_review()
    if err:
        return [], err
    decided = read_decisions(GUARDS_LEDGER)
    day = now.date().isoformat()
    items = []
    try:
        # 升级首选（〔文字〕〔提醒〕层又再犯）最前，其余按再犯条目数；agent-kit 那边已这样排，这里再排一次不依赖顺序
        for r in sorted(data["recurrences"], key=lambda r: (not r.get("prime"), -int(r.get("count") or 0), r["id"])):
            gid = r["id"]
            if decided.get(gid) in (ADOPT, REJECT):
                continue
            level = f"〔{r['level']}〕" if r.get("level") else "层级未标"
            projects = "、".join(r.get("projects") or [])
            title = (f"{short(r.get('title') or '')} · {level}又再犯 {r.get('count')} 次（{projects}）"
                     + (" · 升级首选" if r.get("prime") else ""))
            items.append({"key": f"recur:{gid}", "source": "guards", "group": GUARDS_GROUP, "id": gid, "title": title,
                          "date": day, "file": str(GUARDS_LEDGER), "body": [
                              f"再犯：{gid} {r.get('title') or ''}",
                              f"现在的层级：{level}，状态：{r.get('status') or '未知'}",
                              f"项目坑记录 / 交接里写了「再犯：{gid}」的条目 {r.get('count')} 处，项目：{projects}",
                              "升级首选：是（〔文字〕〔提醒〕层又再犯，按 LESSONS「怎么升级」从〔结构〕往下找第一个做得到的层）"
                              if r.get("prime") else "升级首选：否（〔结构〕〔机检〕〔体检〕层还在再犯，说明那一层没拦住，要改检查或换层）"]})
        for p in data["promotions"]:
            if not p.get("proposed"):
                continue                                   # 只写「未升级」没提议的不列（常浩 11-18 定的口径）
            pid = re.sub(r"\s+", "_", f"{p['project']}/{p['id']}")
            if decided.get(pid) in (ADOPT, REJECT):
                continue
            items.append({"key": f"promo:{pid}", "source": "guards", "group": GUARDS_GROUP, "id": pid,
                          "title": f"{short(p.get('title') or '')} · 提议提升为全局坑", "date": day,
                          "file": str(GUARDS_LEDGER), "body": [
                              f"项目 {p['project']} 的 {p.get('file') or 'LESSONS'}：{p['id']} {p.get('title') or ''}",
                              f"升级行：{p.get('upgrade') or '（没带原文）'}",
                              "还没提升为全局 G-xx。采纳 = 同意提议提升，落地另开单。"]})
    except (KeyError, TypeError, ValueError) as e:
        return [], f"每周汇总的条目格式不对（{type(e).__name__}：{e}）"
    return items, None


def collect(now):
    """返回 (全部还没定的提案, 「再犯与待提升」取不到的原因)。不分新旧，也不截断。"""
    guards, err = collect_guards(now)
    return collect_retro() + collect_niuma() + collect_lessons(now) + guards, err


def places(state, skip_day=None):
    """{key: (期号, 当时的记录)}：每条提案最近一次列在哪一期。只进过「超出没列」的，记录里没有编号 n。skip_day 那天的期不看。"""
    out = {}
    for issue in state["issues"]:
        if issue["date"] == skip_day:
            continue
        for i in [*(issue.get("more") or []), *issue["items"]]:
            if "n" in i or "n" not in out.get(i["key"], (0, {}))[1]:      # 编过号的，不被后来「超出没列」的盖掉
                out[i["key"]] = (issue["no"], i)
    return out


def split(items, state, day):
    """把还没定的分成 (新的, 旧的)。以前的卡片上编过号的是旧的，超出没列的不算列过；归档的两边都不进。
    day 当天那期不算「以前」：同一天先 draft 再 send、或 --force 重发，结果一样。"""
    archived = state.get("archived") or {}
    listed = {key for key, (_, i) in places(state, day).items() if "n" in i}
    live = [i for i in items if i["key"] not in archived]
    return [i for i in live if i["key"] not in listed], [i for i in live if i["key"] in listed]


def pick(now, state):
    """这一期：返回 (要列的新提案, 再犯与待提升超出没列的, 卡片上的提示, 要不要发)。"""
    items, err = collect(now)
    new, old = split(items, state, now.date().isoformat())
    guards = [i for i in new if i["source"] == "guards"]     # 先分新旧再截 7 条：反过来旧的会占满名额，新的永远列不出来
    more = guards[GUARDS_MAX:]
    new = [i for i in new if i["source"] != "guards"] + guards[:GUARDS_MAX]
    notes = []
    if err:
        notes.append(f"⚠️ {GUARDS_GROUP}本期没取到：{err}。其他来源照常；这一类有没有新的、旧的还有几条，这期都不知道。")
    elif more:
        notes.append(f"{GUARDS_GROUP}另有 {len(more)} 条没列（每期最多 {GUARDS_MAX} 条），清单在 DigitalTwin/proposals/digest.json "
                     "本期的 more，问 Hermes「其余待提升」可列出；下期接着列。")
    if old:
        notes.append(f"还有 {len(old)} 条旧的没定，以前的卡片列过，这里不重复。要看就问 Hermes「旧提案」，或在电脑上运行 `{OLD_CMD}`。")
    return new, more, notes, bool(new or err)


def collect_unmerged(now):
    """已修未合并（复盘 N3）：返回 (卡片末尾这一栏的行, 有没有要看的, 给草稿用的条数)。
    意外错误也只算这一栏没查到、卡片照发，不让 GitHub 那边的问题拖垮整张周卡（全局坑 G-39）。"""
    try:
        res = unmerged_fixes.collect(ROSTER, now)
        return (*unmerged_fixes.render(res), unmerged_fixes.counts(res))
    except Exception as e:  # noqa: BLE001  兜底：已知的失败在 unmerged_fixes 里归类，这里接没想到的
        traceback.print_exc(file=sys.stderr)
        return [f"**{unmerged_fixes.GROUP}**（只提醒，不用回复）",
                f"⚠️ 本期没查到（不是 0 条）：意外错误（{type(e).__name__}：{unmerged_fixes.clip(e, 60)}）。"], True, \
            unmerged_fixes.counts({"error": True})


# ---------- 卡片 ----------

def number(items):
    return [{**i, "n": k} for k, i in enumerate(items, 1)]


def overdue(item, now):
    try:
        return (now.date() - dt.date.fromisoformat(item["date"])).days > OVERDUE_DAYS
    except ValueError:
        return False


def build_card(issue_no, items, now, notes=(), unmerged=()):
    lines = card_lines(items, now, notes) if items else ["这期没查到新提案。", "", *notes]   # 没有新的也发，只会是有来源没取到
    if unmerged:
        lines += ["", *unmerged]                         # 已修未合并放最后：只提醒，不和要回复的编号混在一起
    return {"schema": "2.0",
            "header": {"title": {"tag": "plain_text", "content": f"📮 待决提案 · 第 {issue_no} 期（{now:%m/%d}）"},
                       "template": "blue"},
            "body": {"elements": [{"tag": "markdown", "content": "\n".join(lines).strip()}]}}


def card_lines(items, now, notes):
    n_over = sum(1 for i in items if overdue(i, now))
    lines = [f"新提案 {len(items)} 条{f'，其中 {n_over} 条已超过 7 天（⏰）' if n_over else ''}。《工程流程》第 8 节第 2 条：提案 7 天内要有结论。"]
    group = None
    for i in items:
        if i["group"] != group:
            group = i["group"]
            lines += ["", f"**{group}**"]
        lines.append(f"{i['n']}. {'⏰ ' if overdue(i, now) else ''}{i['id']} {i['title']}")
        if i.get("rec"):
            lines.append(f"　→ 推荐**{verb_label(i['rec'])}**：{i.get('why', '')}")
    if notes:
        lines += ["", *notes]
    if any(i.get("rec") for i in items):
        lines += ["", "**直接回「按推荐」**就全部照推荐记；要改个别的：「按推荐，2 改否」；也可以逐条：「采纳 1 3，否 2，延期 其余」。"]
    else:
        lines += ["", "回复写法：**采纳 1 3，否 2，延期 4**（可写范围 4-6、「其余」）。"]
    lines.append("请长按这张卡片选「回复」，Hermes 才知道你在回哪一期。没提到的编号以后不再重复列，想定时引用这张卡片回复就行；采纳只记结论，落地另开单。")
    return lines


# ---------- 状态 ----------

def read_state():
    """没有这个文件 = 还没发过。有但读不出来就抛 OSError 停下，不当成空的（见文件头）。"""
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"issues": []}
    except ValueError as e:                                  # JSON 坏了，或不是 UTF-8
        raise OSError(f"期号状态 {STATE} 读不出来（{e}），没发也没写，先把它恢复好") from e
    if not isinstance(state, dict) or not isinstance(state.get("issues"), list):
        raise OSError(f"期号状态 {STATE} 里没有 issues 列表，没发也没写，先把它恢复好")
    return state


def find_issue(state, no=None):
    """第 no 期；不写 no 就是最近一期。没有返回 None。"""
    return next((i for i in reversed(state["issues"]) if no in (None, i["no"])), None)


def write_state(state):
    atomic_write(STATE, json.dumps(state, ensure_ascii=False, indent=2) + "\n")


# ---------- 回复解析 ----------

VERBS = [("不采纳", REJECT), ("采纳", ADOPT), ("同意", ADOPT), ("通过", ADOPT), ("否决", REJECT), ("驳回", REJECT),
         ("否", REJECT), ("延期", DEFER), ("待定", DEFER), ("暂缓", DEFER)]
TOKEN = re.compile(r"(?P<verb>" + "|".join(v for v, _ in VERBS) + r")|(?P<a>\d+)\s*(?:-|~|～|到|至)\s*(?P<b>\d+)"
                   r"|(?P<num>\d+)|(?P<rest>其余|其他|剩下的|剩下)|(?P<sep>[\s,，、;；。.第号条]+)")


FOLLOW = re.compile(r"^\s*(?:全部|都|全)?\s*按照?\s*(?:你的|你)?\s*推荐\s*(?:完成|执行|来|办|记)?")
CHANGE = re.compile(r"(\d+)\s*(?:号|条)?\s*改(?:成|为)?\s*(" + "|".join(v for v, _ in VERBS) + ")")


def parse_reply(text, total, recs=None):
    """「采纳 1 3，否 2，延期 其余」→ {1: 采纳, 3: 采纳, 2: 否决, ...}。看不懂或编号不对抛 ReplyError。
    以「按推荐」开头时先套用 recs（{编号: 结论}），后面写的编号覆盖推荐，如「按推荐，2 改否」。"""
    text = (text or "").strip()
    base = {}
    m = FOLLOW.match(text)
    if m:
        if not recs:
            raise ReplyError("这一期卡片上没有推荐，请按编号回复")
        base, text = dict(recs), text[m.end():]
        text = CHANGE.sub(r"\2 \1", text)
        if not re.sub(r"[\s,，、;；。.!！]+", "", text):
            return base
    out, rest_verb = _parse_numbers(text, total)
    merged = {**base, **out}
    if rest_verb:
        for n in range(1, total + 1):
            merged.setdefault(n, rest_verb)
    if not merged:
        raise ReplyError("没写任何编号")
    return merged


def _parse_numbers(text, total):
    verb, out, pos, rest_verb, verb_used = None, {}, 0, None, True

    def put(n, v):
        if not 1 <= n <= total:
            raise ReplyError(f"没有第 {n} 条（这一期是 1–{total}）")
        if out.get(n, v) != v:
            raise ReplyError(f"第 {n} 条既写了{out[n]}又写了{v}")
        out[n] = v

    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            raise ReplyError(f"看不懂「{text[pos:pos + 8]}」")
        pos = m.end()
        if m.group("sep"):
            continue
        if m.group("verb"):
            if not verb_used:
                raise ReplyError(f"「{verb_label(verb)}」后面没写编号")
            verb, verb_used = dict(VERBS)[m.group("verb")], False
            continue
        if verb is None:
            raise ReplyError("编号前面要先写 采纳 / 否 / 延期")
        verb_used = True
        if m.group("rest"):
            if rest_verb not in (None, verb):
                raise ReplyError("「其余」只能用一次")
            rest_verb = verb
        elif m.group("num"):
            put(int(m.group("num")), verb)
        else:
            a, b = int(m.group("a")), int(m.group("b"))
            if a > b:
                raise ReplyError(f"范围 {a}-{b} 写反了")
            for n in range(a, b + 1):
                put(n, verb)
    if verb is not None and not verb_used:
        raise ReplyError(f"「{verb_label(verb)}」后面没写编号")
    return out, rest_verb


def load_recommend(path, items):
    """推荐文件：{提案 key: {"verdict": 采纳/否/延期, "why": 一句理由}}。返回带上 rec/why 的 items；格式不对抛 ValueError。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("推荐文件不是 JSON 对象")
    words = {**dict(VERBS), "延期": DEFER}
    keys = {i["key"] for i in items}
    unknown = sorted(k for k in data if k not in keys)
    if unknown:
        raise ValueError("推荐里有本期没有的提案：" + "、".join(unknown[:3]))
    out = []
    for i in items:
        r = data.get(i["key"])
        if r is None:
            out.append(i)
            continue
        v = words.get(str(r.get("verdict", "")).strip()) if isinstance(r, dict) else None
        why = str(r.get("why", "")).strip() if isinstance(r, dict) else ""
        if v is None or not why:
            raise ValueError(f"{i['key']} 的推荐要有 verdict（采纳 / 否 / 延期）和 why")
        out.append({**i, "rec": v, "why": why[:60]})
    return out


def verb_label(v):
    return {ADOPT: "采纳", REJECT: "否", DEFER: "延期"}.get(v, v)


# ---------- 写回 ----------

def write_retro(item, verdict, day, note):
    path = Path(item["file"])
    lines = path.read_text(encoding="utf-8").split("\n")
    at = next((k for k, l in enumerate(lines) if (m := RETRO_HEAD.match(l)) and m.group(1) == item["id"]), None)
    if at is None:
        raise OSError(f"{path.name} 里找不到 {item['id']}")
    word = "延期" if verdict == DEFER else verdict
    new = f"- 结论：{word}（{day}，{note}）"
    end = next((k for k in range(at + 1, len(lines)) if lines[k].startswith("#")), len(lines))
    old = next((k for k in range(at + 1, end) if lines[k].startswith("- 结论：")), None)
    if old is None:
        lines.insert(at + 1, new)
    else:
        lines[old] = new
    atomic_write(path, "\n".join(lines))


def write_item(item, verdict, day, note):
    if item["source"] == "retro":
        write_retro(item, verdict, day, note)
    elif item["source"] == "niuma":
        path = Path(item["file"])
        append_decision(path, item["id"], verdict, day, note)
        for old in item.get("absorbs") or []:
            append_decision(path, old, verdict, day, f"随 {item['id']}（已被它取代）")
    elif item["source"] == "guards":
        append_decision(Path(item["file"]), item["id"], verdict, day, note,
                        header="# 再犯与待提升的结论\n\n由 proposal_digest.py 按常浩私聊回复写入，格式同牛马之家 decisions.md。"
                               "编号：G-xx 是再犯的全局坑，<项目>/L-xx 是提议提升的项目坑。只记结论，不改 LESSONS。\n\n")
    else:
        append_decision(Path(item["file"]), item["id"], verdict, day, note,
                        header="# LESSONS 升级候选的结论\n\n由 proposal_digest.py 按常浩私聊回复写入，格式同牛马之家 decisions.md。\n\n")


# ---------- 命令 ----------

def cmd_draft():
    """给 Hermes 写推荐用：打印本期新提案（含原文摘录）、卡片提示和已修未合并的条数（JSON）；这周不用发时不输出，也不去查 GitHub。
    已修未合并只给条数：PR 标题、路径、改动内容外人可写，不放进 Hermes 的提示，原文只在卡片上。"""
    now = today()
    items, more, notes, due = pick(now, read_state())
    if not due:
        return 0
    _, has_unmerged, counts = collect_unmerged(now)
    items = number(items)
    print(json.dumps({"date": now.date().isoformat(), "items": [
        {"n": i["n"], "key": i["key"], "group": i["group"], "id": i["id"], "title": i["title"],
         "overdue": overdue(i, now), "body": "\n".join(i.get("body") or [])[:1500]} for i in items],
        "more": len(more), "notes": notes, "unmerged": {"has": has_unmerged, **counts}},
        ensure_ascii=False, indent=2))
    return 0


def cmd_send(dry_run=False, force=False, recommend=None):
    now = today()
    state = read_state()
    day = now.date().isoformat()
    issues = state["issues"]
    if issues and issues[-1]["date"] == day and issues[-1].get("message_id") and not (force or dry_run):
        return 0
    items, more, notes, due = pick(now, state)
    if not due:
        if dry_run:
            n = len(state.get("archived") or {})
            print("\n".join(["没有新提案，这周不发。", *notes, *([f"已归档 {n} 条，不再推送。看清单：{OLD_CMD}"] if n else [])]))
        return 0
    unmerged, _, _ = collect_unmerged(now)
    items = number(items)
    if recommend:
        try:
            items = load_recommend(recommend, items)
        except (OSError, ValueError) as e:
            print(f"待决提案没发出：推荐文件不对（{e}）。")
            return 1
    items = [{k: v for k, v in i.items() if k != "body"} for i in items]
    no = issues[-1]["no"] if issues and issues[-1]["date"] == day else len(issues) + 1
    card = build_card(no, items, now, notes, unmerged)
    if dry_run:
        print(json.dumps({"msg_type": "interactive", "content": card}, ensure_ascii=False, indent=2))
        return 0
    chat = home_chat()
    if not chat.startswith("oc_"):
        print("待决提案没发出：没有私聊 chat_id（FEISHU_HOME_CHANNEL，环境变量和 ~/.hermes/.env 里都没有）。")
        return 1
    idem = f"proposal-digest-{day}" + (f"-{int(now.timestamp())}" if force else "")
    try:
        mid = send(chat, "interactive", card, idem)
    except SendError as e:
        print(f"待决提案没发出：{e}")
        return 1
    issue = {"no": no, "date": day, "message_id": mid, "items": items, "answers": [],
             "more": [{"key": i["key"], "id": i["id"], "title": i["title"]} for i in more], "notes": notes,
             "unmerged": unmerged}
    if issues and issues[-1]["date"] == day:
        issues[-1] = {**issue, "answers": issues[-1].get("answers", [])}
    else:
        issues.append(issue)
    try:
        write_state(state)
    except OSError as e:
        print(f"待决提案已发出，但期号状态没写进（{e.strerror or type(e).__name__}），常浩回复后要先重发一期再记。")
        return 1
    return 0


def rec_text(i):
    return f"  → 推荐{verb_label(i['rec'])}：{i.get('why', '')}" if i.get("rec") else ""


def cmd_list(no=None):
    state = read_state()
    issue = find_issue(state, no)
    if not issue:
        print(f"没有第 {no} 期。" if state["issues"] else "还没发过待决提案。")
        return 1
    archived = sum(1 for i in issue["items"] if i["key"] in (state.get("archived") or {}))
    print(f"第 {issue['no']} 期（{issue['date']}），共 {len(issue['items'])} 条{f'，其中 {archived} 条已归档' if archived else ''}：")
    for i in issue["items"]:
        print(f"{i['n']}. [{i['source']}] {i['id']} {i['title']}{rec_text(i)}")
    for note in issue.get("notes") or []:
        print(note)
    if issue.get("more"):
        print(f"{GUARDS_GROUP}超出没列的 {len(issue['more'])} 条（不带编号，没归档的下期接着列）：")
        for i in issue["more"]:
            print(f"- {i['id']} {i['title']}")
    for line in issue.get("unmerged") or []:
        print(line)
    answers = issue.get("answers") or []
    print(f"已回复 {len(answers)} 次" + (f"，最近一次：{answers[-1]['reply']}" if answers else "") + "。")
    return 0


def cmd_list_old():
    """旧提案：列过还没定的，和已归档的。每条写明第几期第几条，要定就 apply --issue。"""
    now, state = today(), read_state()
    items, err = collect(now)
    old = {i["key"] for i in split(items, state, now.date().isoformat())[1]}
    pending, archived, where = {i["key"] for i in items}, state.get("archived") or {}, places(state)
    order = sorted(where, key=lambda k: (where[k][0], where[k][1].get("n", 1000)))     # 没编号的排在那一期最后

    def line(key):
        no, i = where[key]
        return f"- 第 {no} 期{'第 %d 条' % i['n'] if 'n' in i else '超出没列、没有编号'}：{i['id']} {i['title']}{rec_text(i)}"

    if err:
        print(f"⚠️ {GUARDS_GROUP}没取到：{err}。这一类旧的还有几条不知道，没算在下面。")
    print(f"旧的没定 {len(old)} 条。")
    for k in order:
        if k in old:
            print(line(k))
    for mark in sorted(set(archived.values())):
        keys = [k for k in order if archived.get(k) == mark]
        print(f"{mark}：{len(keys)} 条。")
        for k in keys:
            print(line(k) + ("" if err or k in pending else "（已经定了，或来源里没有了）"))
    print("要定哪条，写明期号和编号：apply --issue 期号 \"采纳 编号\"。没有编号的记不了。")
    return 0


def cmd_archive(dry_run=False):
    """把旧的没定的标成归档。连超出 7 条没列上的一起，不然它们下周一会当新提案冒出来。各期记录原样不动。"""
    now, state = today(), read_state()
    items, err = collect(now)
    if err:
        print(f"没归档：{GUARDS_GROUP}没取到（{err}），分不清哪些还没定。一条都没标。")
        return 1
    archived, where = state.get("archived") or {}, places(state)
    todo = [i["key"] for i in items if i["key"] in where and i["key"] not in archived]
    if not todo:
        print(f"没有要归档的。已归档 {len(archived)} 条。")
        return 0
    mark = f"{now.date().isoformat()} 归档，不再推送"
    if dry_run:
        print(f"将归档 {len(todo)} 条（{mark}）：" + "、".join(todo))
        return 0
    backup = STATE.with_name(f"digest.before-archive-{now:%Y%m%d-%H%M%S}.json")
    shutil.copy2(STATE, backup)
    write_state({**state, "archived": {**archived, **{k: mark for k in todo}}})
    print(f"已归档 {len(todo)} 条（{mark}）。原来的期号状态备份在 {backup}。看清单：{OLD_CMD}")
    return 0


def cmd_apply(reply, dry_run=False, no=None):
    state = read_state()
    issue = find_issue(state, no)
    if not issue:
        print("没记下：" + (f"没有第 {no} 期。一条都没写。" if state["issues"] else "还没发过待决提案，不知道编号对应哪条。"))
        return 1
    items = {i["n"]: i for i in issue["items"]}
    try:
        picks = parse_reply(reply, len(items), {n: i["rec"] for n, i in items.items() if i.get("rec")})
    except ReplyError as e:
        print(f"没记下：{e}。一条都没写，请按「采纳 1 3，否 2」重说。")
        return 1
    day = today().date().isoformat()
    note = f"常浩飞书回复（提案收口第 {issue['no']} 期）"
    done, failed = [], []
    for n in sorted(picks):
        item, v = items[n], picks[n]
        if dry_run:
            done.append((n, item, v))
            continue
        try:
            write_item(item, v, day, note)
            done.append((n, item, v))
        except OSError as e:
            failed.append((n, item, str(e)))
    by = {}
    for n, item, v in done:
        by.setdefault(v, []).append(f"{n}（{item['id']}）")
    head = "将记下" if dry_run else "已记下"
    print(f"{head}第 {issue['no']} 期：" + "；".join(f"{verb_label(v)} " + "、".join(xs) for v, xs in by.items()) + "。")
    left = [n for n in items if n not in picks]
    if left:
        print(f"没提到的 {len(left)} 条没动，以后的卡片不再重复列：" + "、".join(map(str, left)) + "。想定时引用这张卡片回复。")
    for n, item, why in failed:
        print(f"第 {n} 条（{item['id']}）没写进：{why}")
    if not dry_run:
        issue.setdefault("answers", []).append({"at": today().isoformat(timespec="seconds"), "reply": reply,
                                                 "applied": {str(n): v for n, _, v in done}})
        write_state(state)
    return 1 if failed else 0


def main(argv=None):
    a = argparse.ArgumentParser(description="每周提案收口：汇总待决提案发到常浩私聊，按回复写回结论")
    a.add_argument("--dry-run", action="store_true")
    a.add_argument("--force", action="store_true")
    sub = a.add_subparsers(dest="cmd")
    s = sub.add_parser("send")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--force", action="store_true")
    s.add_argument("--recommend", help="Hermes 写的推荐文件（JSON）")
    sub.add_parser("draft")
    p = sub.add_parser("list")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--issue", type=int, help="看第几期，默认最近一期")
    g.add_argument("--old", action="store_true", help="看旧的没定的和已归档的")
    p = sub.add_parser("apply")
    p.add_argument("reply")
    p.add_argument("--issue", type=int, help="记到第几期，默认最近一期")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("archive")
    p.add_argument("--dry-run", action="store_true")
    a = a.parse_args(argv)
    try:
        if a.cmd in (None, "send"):
            return cmd_send(a.dry_run, a.force, getattr(a, "recommend", None))
        if a.cmd == "draft":
            return cmd_draft()
        if a.cmd == "list":
            return cmd_list_old() if a.old else cmd_list(a.issue)
        if a.cmd == "archive":
            return cmd_archive(a.dry_run)
        return cmd_apply(a.reply, a.dry_run, a.issue)
    except OSError as e:
        print(f"提案收口没跑成：{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
