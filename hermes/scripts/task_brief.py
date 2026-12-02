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
_RESTRICTED = re.compile(r"Obsidian[ \t]+Vault|^\s*(?:[-*>]\s*)?\**\s*sensitivity\s*\**\s*[:：]", re.M | re.I)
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


# 看不见、不占位的字符分两种处理：
# 1. Unicode 的 Default_Ignorable_Code_Point（零宽、方向控制、变体选择符、标签字符和 U+2065、U+FFF0–FFF8、U+E0000 起的未分配码位等）：
#    下表照 Unicode 15 的 DerivedCoreProperties.txt 抄全（#405 第 7 轮 P2-01）。删掉，或在「换成空格」那一份里换成空格。
# 2. 其余的格式字符（Cf）、组合符号（Mn、Me）：只删，不换空格；屏幕上看得见的组合符号（如 U+20DD 圆圈、U+0338 斜线）
#    不当空格，免得把连着写的词拆开（第 8 轮 P3-02）。
#    分类按固定的 Unicode 版本，不随 Python 变：系统自带的 3.9 只认得 Unicode 13，之后新加的 Cf / Mn 它当成未分配（Cn）。
#    这些码位列在 _NEW_MARKS（由 Python 3.14 的 unicodedata 16.0 生成：16.0 里归 Cf / Mn / Me、13.0 里是 Cn 的，192 个），照样删；
#    其余 Cn 不删——之后新加的也有真文字（如 U+1E4D0 那格蒙达文字母），删了会把真字当成不存在（第 9 轮 P2-01）。
# 另有几个显示成空白的填充字（韩文、高棉文、盲文空白），看着像空格，换成空格。换行、制表这些控制字符（Cc）不动，按行匹配要用。
# 填充字要最先换（高棉文两个本身归 Mn，第 6 轮 P2-01）。
_FILLERS = {0x115F, 0x1160, 0x3164, 0xFFA0, 0x17B4, 0x17B5, 0x2800}
_IGNORABLE = ((0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F),
              (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF),
              (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF))
_NEW_MARKS = ((0x0890, 0x0891), (0x0897, 0x089F), (0x08CA, 0x08D2), (0x0C3C, 0x0C3C), (0x0ECE, 0x0ECE), (0x180F, 0x180F),
              (0x1AC1, 0x1ACE), (0x1DFA, 0x1DFA), (0x10D69, 0x10D6D), (0x10EFC, 0x10EFF), (0x10F82, 0x10F85), (0x11070, 0x11070),
              (0x11073, 0x11074), (0x110C2, 0x110C2), (0x11241, 0x11241), (0x113BB, 0x113C0), (0x113CE, 0x113CE), (0x113D0, 0x113D0),
              (0x113D2, 0x113D2), (0x113E1, 0x113E2), (0x11F00, 0x11F01), (0x11F36, 0x11F3A), (0x11F40, 0x11F40), (0x11F42, 0x11F42),
              (0x11F5A, 0x11F5A), (0x13439, 0x13440), (0x13447, 0x13455), (0x1611E, 0x16129), (0x1612D, 0x1612F), (0x1CF00, 0x1CF2D),
              (0x1CF30, 0x1CF46), (0x1E08F, 0x1E08F), (0x1E2AE, 0x1E2AE), (0x1E4EC, 0x1E4EF), (0x1E5EE, 0x1E5EF))
_DROP = ("Cf", "Mn", "Me")


def _within(c, table):
    o = ord(c)
    return any(a <= o <= b for a, b in table)


def _plain(s, gap=""):
    """比对前先归一：全角 / 兼容字符折成普通写法（NFKC），看不见的字符删掉；
    给了 gap 时，默认不可见字符换成 gap，其余照样删（#405 第 4～9 轮 P2-01、P3-02）。"""
    s = unicodedata.normalize("NFKC", s or "")
    s = "".join(" " if ord(c) in _FILLERS else c for c in s)
    return "".join(gap if _within(c, _IGNORABLE) else "" if unicodedata.category(c) in _DROP or _within(c, _NEW_MARKS) else c
                   for c in s)


def leaks(text):
    """夹带的受限内容，给出一句说明（不回显原文）。原文、删掉看不见字符的、把默认不可见字符换成空格的三种都查：
    「sensi<零宽>tivity」删掉才认得出，「Obsidian<零宽>Vault」换成空格才认得出；
    本来就连着写的「ObsidianVault」（比如类名）、中间夹看得见的组合符号的不算 Vault 路径，不拦（#405 第 7、8 轮 P3-02）。"""
    out, texts = [], (text or "", _plain(text), _plain(text, " "))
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
