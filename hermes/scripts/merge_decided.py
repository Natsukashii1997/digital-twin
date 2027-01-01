#!/usr/bin/env python3
"""已定内容登记表（docs/DECIDED.md）的改动要不要问常浩（#488，常浩 2027-01-02 定）。只做文字比对，不联网、不读写文件。

三种改法直接合：
  新增行；
  旧行原文一个字不动，只在某一格（分节写的登记表，是那一条）末尾补一句「被哪行取代」「以哪行为准」。是哪一行要写得认得出
  （日期、#号、「标题」、上一行下一行），而且新版登记表里真有那一行、不比这一行早；补的原话记进账本和日报；
  旧行备注栏开头写着「档位：默认值」的，改它的内容（日期、格数、默认值标记都还在）。
其余一律要问：改写锁定行、没写档位的行，删掉任何一行，把行挪了位置，改说明文字和表头，认不出是哪一行。拿不准就当要问。

档位的认法和 agent-kit tools/decided-triage.mjs 的 explicitTier 一致：只认备注栏开头的「档位：锁定 / 默认值」，
备注里每一处档位说法都一样才生效。改那边要一起改这里。分节写的登记表（数字分身自己的）没有备注栏，旧内容一律按锁定。
"""
import difflib
import re

DECLARED = re.compile(r"档位\s*[：:]\s*([^\s，,。．.；;、（(）)]*)")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# 「被…取代」「以…为准」中间只许写是哪一行，别的字一个都不许有（#539 审查 P0-01：原来整句里有日期、有「为准」就算，
# 「首页改成彩色，以 #488 为准」「不用问，以 AI 判断为准」都能混过去）
SAYS = re.compile(r"取代|为准")
POINTER = re.compile(r"(?:被|以)\s*(?P<where>(?:「[^」]*」|[^「」，。；;、以被])+?)\s*(?:取代|为准)")
WHERE = re.compile(r"(?P<date>\d{4}-\d{2}-\d{2}|同日)?\s*的?\s*(?P<num>#\d+)?\s*(?:「(?P<title>[^」]+)」)?\s*"
                   r"(?:(?P<which>[那这]一?|[上下]一|各|[两三四五])[行条])?\s*(?P<word>[A-Za-z][\w ]{0,20})?")
DENIED = re.compile(r"[不没未非别无][^，。；;、]{0,3}$")
ITEM = re.compile(r"\s*(?:[-*+]|\d+\.)\s")
# git 和 GitHub 只认换行符；别的分隔符、控制符、改文字方向的字符，看着是一行、读出来是另一回事
ODD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x85\u2028\u2029\u200e\u200f\u202a-\u202e\u2060-\u2069]|\r(?!$)")
NOTE_MAX = 300         # 补一句指向够用；再长多半是在改内容


def cells(line):
    """表格行切成格；不是表格行返回 None。带转义竖线的不切（切错了会认错列），返回 None。"""
    t = line.rstrip()
    return [c.strip() for c in t[1:-1].split("|")] if len(t) > 1 and t[0] == "|" == t[-1] and "\\|" not in t else None


def _entries(lines):
    """登记表里能被指到的每一条：{行下标: (日期, 全文)}。表格行看第一格的日期；分节写的，条目带上它那一节标题的日期。"""
    out, title = {}, ""
    for i, line in enumerate(lines):
        row = cells(line)
        if row is not None:
            if DATE.match(row[0]):
                out[i] = (row[0][:10], line)
        elif line.startswith("#"):
            title = line
        elif ITEM.match(line) and DATE.search(title):
            out[i] = (DATE.search(title).group(), title + line)
    return out


def _found(where, at, rows):
    """where 说的那一行，在新版登记表里有没有：不是这一行自己，也不比它早。"""
    m = WHERE.fullmatch(where)
    if not m or at not in rows:
        return False
    own, which = rows[at][0], m["which"] or ""
    if which[:1] in ("上", "下"):
        near = at + (1 if which[0] == "下" else -1)
        return not any(m[k] for k in ("date", "num", "title", "word")) and near in rows and rows[near][0] >= own
    if not (m["date"] or m["num"] or m["title"]):
        return False
    flat = lambda t: re.sub(r"[\s`*]", "", t)  # noqa: E731
    return any(k != at and day >= own and (not m["date"] or day == (own if m["date"] == "同日" else m["date"]))
               and (not m["num"] or re.search(re.escape(m["num"]) + r"(?!\d)", text))
               and all(flat(m[w]) in flat(text) for w in ("title", "word") if m[w]) for k, (day, text) in rows.items())


def is_pointer(tail, at, rows):
    """第 at 行补的这句 tail 是不是在说「被哪行取代、以哪行为准」：每一处「取代」「为准」都指到新版里真有的一行，
    前面没有「不」。带档位说法的不算：那是在改这一行的档位。rows 见 _entries。"""
    t = tail.strip()
    if not 0 < len(t) <= NOTE_MAX or "档位" in t or "|" in t:
        return False
    said = list(POINTER.finditer(t))
    bare = re.sub(r"「[^」]*」", "", t)                                   # 标题里的「取代」「为准」不算说法
    return (bool(said) and len(said) == len(SAYS.findall(bare))
            and all(_found(m["where"].strip(), at, rows) and not DENIED.search(re.sub(r"「[^」]*」", "」", t[:m.start()])) for m in said))


def _tail(old, new):
    """new 是在 old 末尾补了一句的话，返回补的那句；不是返回 None。旧格子是空的（备注栏常空着），整格都是补的。"""
    old = old.rstrip()
    return new[len(old):] if new.startswith(old) else None


def _defaults(lines):
    """哪些行是「档位：默认值」的表格行：{行下标: 备注是第几格}。"""
    out, note = {}, None
    for i, line in enumerate(lines):
        row = cells(line)
        if row is None:
            if not line.startswith("|") or "定了什么" in line:
                note = None                            # 表格断了，或切不了的表头：下一张表要有自己认得出的表头
            continue
        if any(c.startswith("定了什么") for c in row):
            note = next((k for k, c in enumerate(row) if c.startswith("备注")), None)
        elif note is not None and note < len(row) and DATE.match(row[0]) and is_default(row[note]):
            out[i] = note
    return out


def is_default(note):
    said = DECLARED.findall(note)
    return bool(re.match(r"档位\s*[：:]", note)) and bool(said) and all(v == "默认值" for v in said)


def _kept(old, new, note, at, rows):
    """旧行 old 变成新版第 at 行 new，是不是允许的改法：不是返回 None，是就返回一句说明（只动了行尾空白的是空串）。
    note：默认值行的备注在第几格；不是默认值行给 None。"""
    if old.rstrip() == new.rstrip():
        return ""
    if ODD.search(new):
        return None
    name = old.strip().strip("|- ")[:40]
    a, b = cells(old), cells(new)
    if a is None or b is None:
        if not ITEM.match(old) or "档位" in old:          # 说明文字、标题、切不了的表格行、写档位的那一条：一个字都不许动
            return None
        tail = _tail(old, new.rstrip())
    elif len(a) != len(b) or a[0] != b[0] or not DATE.match(a[0]):        # 表头、分隔行也走到这里
        return None
    elif note is not None:                             # 默认值行：日期还在、还标着默认值，别的随便改
        return f"改了默认值行：{name}" if is_default(b[note]) else None
    else:
        diff = [(x, y) for x, y in zip(a, b) if x != y]
        tail = _tail(*diff[0]) if len(diff) == 1 else None
    return f"补了指向：{name} → {tail.strip()}" if tail and is_pointer(tail, at, rows) else None


def problems(old, new):
    """(要问的旧行, 直接合的改法)。两个都是给人看的短句列表；第一个空才算不用问。"""
    a, b = old.split("\n"), new.split("\n")            # 只认 \n，和 git 一样（#539 审查 P1-01：splitlines 会在 U+2028 等处断行）
    default, rows, ask, fine = _defaults(a), _entries(b), [], []
    had = set(a)
    ask += [f"新写的一行里有看不见的控制符：{line.strip()[:40]!r}" for line in b if line not in had and ODD.search(line)]
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op in ("equal", "insert"):
            continue
        j = j1
        for i in range(i1, i2):                        # 每一条旧行按顺序在这一段新行里找它改成了哪一行；多出来的新行就是新增
            if not a[i].strip():
                continue
            hit, said = next(((k, t) for k in range(j, j2) for t in [_kept(a[i], b[k], default.get(i), k, rows)] if t is not None), (None, None))
            if hit is None:
                ask.append(a[i].strip().strip("| ")[:60])
                continue
            j = hit + 1
            if said:
                fine.append(said)
    return ask, fine
