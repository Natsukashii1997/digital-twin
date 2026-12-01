"""五要素任务说明的核对（#358，docs/技能架构.md 第 9 节 5b-1）。

派单前确定性地核一遍任务说明写没写全，写法见技能参考库 hermes/skills/dt-shared-reference/references/task-brief.md：
目标、交付物、验收、边界、交给谁五项，每项一行「名字：内容」，内容不能空。认这几种写法：
  目标：…   /   目标: …   /   - **目标**：…   /   # 目标：…   /   标题「## 目标」下面一行写内容
别名：「验收标准」算验收，「范围」算边界（两份旧技能的写法）。

两个入口共用：dispatch.py new（旧车间开单）核五要素和「交给谁」是否就是实际派的那家；autoloop_grants.propose（新底座，
任务单给 dt-worker 看）另核不许夹带受限内容（疑似密钥、Vault 路径、sensitivity 标记），门卫点卡批准时（_decide）再核一遍，
升级前登记的旧提议也过这道检查。受限内容只认得出明显的写法，挡的是误抄，不是完整的敏感信息识别。
只用标准库、不 import 本仓库别的模块；autoloop_grants 导入它，所以它在门卫的导入链上，dt-gate-hub update 换门卫目录时按 gatekeeper_deps 一起换。
"""
import re
import unicodedata

FIELDS = ("目标", "交付物", "验收", "边界", "交给谁")
ALIASES = {"验收标准": "验收", "范围": "边界"}
_NAMES = "|".join(sorted([*FIELDS, *ALIASES], key=len, reverse=True))
_LINE = re.compile(rf"^\s*(?:[-*>]\s*)?(?:#{{1,6}}\s*)?\**\s*({_NAMES})\s*\**\s*[：:]\s*\**\s*(.*?)\s*$")
_HEADING = re.compile(rf"^\s*#{{1,6}}\s*({_NAMES})\s*$")
_BARE = re.compile(rf"^\s*(?:[-*>]\s*)?\**\s*({_NAMES})\s*\**\s*[：:]?\s*$")   # 只写了名字的一行（「**交付物**」）
_SECRET = re.compile(r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|gho_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,}"
                     r"|xox[abpr]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----")
_RESTRICTED = re.compile(r"Obsidian\s*Vault|^\s*(?:[-*>]\s*)?\**\s*sensitivity\s*\**\s*[:：]", re.M | re.I)
_WORKERS = {"claude": "Claude", "codex": "Codex"}


def fields(text):
    """{名字: 内容}，只收内容不空的；同一项写了几次取第一次。"""
    out, lines = {}, (text or "").splitlines()
    for i, line in enumerate(lines):
        m = _LINE.match(line)
        if m:
            name, value = m.groups()
        else:
            h = _HEADING.match(line)
            if not h:
                continue
            name = h.group(1)
            nxt = next((x for x in lines[i + 1:] if x.strip()), "")
            # 标题下面紧跟的是另一个标题、或另一项（「交付物：…」「**交付物**」）：这一项算空，不拿下一项冒充（#405 审查 P1-01）
            value = "" if nxt.strip().startswith("#") or _LINE.match(nxt) or _BARE.match(nxt) else nxt.strip()
        name = ALIASES.get(name, name)
        if value and name not in out:
            out[name] = value
    return out


def missing(text):
    """缺了（或写了但内容空）的要素，按固定顺序。"""
    got = fields(text)
    return [f for f in FIELDS if f not in got]


# 看不见、不占位的字符：除了格式字符（Cf）和组合符号（Mn、Me，含变体选择符、组合字素连接符），
# 还有几个显示成空白的填充字（韩文、高棉文、盲文空白），它们看着像空格，换成空格。换行、制表这些控制字符（Cc）不动，按行匹配要用。
# 高棉文两个填充字本身归 Mn，所以必须先换空格、再删 Mn（#405 第 6 轮 P2-01：原来顺序反了，它们被直接删掉）。
_FILLERS = {0x115F, 0x1160, 0x3164, 0xFFA0, 0x17B4, 0x17B5, 0x2800}


def _plain(s):
    """比对前先归一：全角 / 兼容字符折成普通写法（NFKC），去掉看不见的字符（#405 第 4、5 轮 P2-01）。"""
    s = unicodedata.normalize("NFKC", s or "")
    s = "".join(" " if ord(c) in _FILLERS else c for c in s)
    return "".join(c for c in s if unicodedata.category(c) not in ("Cf", "Mn", "Me"))


def leaks(text):
    """夹带的受限内容，给出一句说明（不回显原文）。原文和归一后的都查，全角、夹零宽字符的写法也认得出。"""
    out, texts = [], (text or "", _plain(text))
    if any(_SECRET.search(t) for t in texts):
        out.append("有疑似密钥或令牌")
    if any(_RESTRICTED.search(t) for t in texts):
        out.append("有 Vault 路径或 sensitivity 标记（受限内容不进工人的任务单）")
    return out


# 「交给谁」只认这几种写法（#405 审查第 3 轮 P2-01：自由文本里的否定、未定、先后顺序正则补不全，收成固定写法）。
# 值是派给谁：claude / codex；None = 不限哪家，按派单参数（新底座 --executor）或车间默认执行方。
WHO = {"claude": "claude", "claude code": "claude", "codex": "codex",
       "跟随默认执行方": None, "车间默认执行方": None, "按派单参数里的执行方": None, "claude 或 codex": None}
WHO_FORMS = "Claude、Claude Code、Codex、跟随默认执行方、车间默认执行方、按派单参数里的执行方、Claude 或 Codex"
_NOTE = re.compile(r"\s*[（(]([^（）()]*)[）)]\s*$")   # 结尾可以带一段括号说明，比如「Claude（常浩点名）」
# 括号说明只许写中文、数字、空格和常见标点（#405 第 5 轮 P2-01）：里面有任何字母（拉丁、希腊、西里尔……）
# 或 Markdown 符号都不认（# 可以写，比如「#405 返修」），不再猜括号里是不是换了个写法提执行方。判的是 NFKC 之后的样子（全角标点已成半角）。
_NOTE_OK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff0-9 、。“”‘’《》〈〉「」『』【】—·,.:;!?'\"/#-]*")


def who_of(value):
    """「交给谁」的值 → (认得, 派给谁)。认得时派给谁是 claude / codex / None（不限）；认不得返回 (False, None)。"""
    v = _plain(value).strip().rstrip("。.；;，, ")   # 归一后全角句号、括号也成了半角
    note = _NOTE.search(v)
    if note:
        if not _NOTE_OK.fullmatch(note.group(1)):
            return False, None                      # 括号里有字母或格式符号：可能又提了执行方，说法不唯一
        v = v[:note.start()]
    key = " ".join(v.casefold().split())
    return (True, WHO[key]) if key in WHO else (False, None)


def mismatch(text, executor):
    """「交给谁」不是固定写法、或点名的那家不是实际要派的（executor：claude / codex）：返回一句说明；对得上返回 None。"""
    if executor not in _WORKERS:
        return None
    value = fields(text).get("交给谁")
    if not value:
        return None                                  # 缺这一项由 missing 报
    known, who = who_of(value)
    if not known:
        shown = value if len(value) <= 30 else value[:30] + "…"
        return f"任务说明的交给谁只能写 {WHO_FORMS} 之一（后面可以加一段括号说明，括号里只写中文、数字和标点），现在是「{shown}」"
    if who and who != executor:
        return f"任务说明写交给 {_WORKERS[who]}，实际要派给 {_WORKERS[executor]}"
    return None


def problems(text, worker=False, executor=None):
    """一句一个问题；空列表 = 可以派。worker=True 时另核受限内容（新底座的任务单 dt-worker 读得到）；
    给了 executor（claude / codex）时另核「交给谁」和它对不对得上。"""
    out = []
    lack = missing(text)
    if lack:
        out.append("任务说明缺" + "、".join(lack) + "（五要素：目标、交付物、验收、边界、交给谁，每项一行「名字：内容」）")
    if worker:
        out += leaks(text)
    if executor and mismatch(text, executor):
        out.append(mismatch(text, executor))
    return out
