#!/usr/bin/env python3
"""已定内容登记表（docs/DECIDED.md）的改动要不要问常浩（#488，常浩 2027-01-02 定）。只做文字比对，不联网、不读写文件。

三种改法直接合：
  新增行；
  旧行原文一个字不动，只在某一格（不是表格的，在那一行）末尾补一句「被哪行取代」「以哪行为准」；
  旧行备注栏开头写着「档位：默认值」的，改它的内容（日期、格数、默认值标记都还在）。
其余一律要问：改写锁定行、没写档位的行，删掉任何一行，把行挪了位置，认不出是哪一行。拿不准就当要问。

档位的认法和 agent-kit tools/decided-triage.mjs 的 explicitTier 一致：只认备注栏开头的「档位：锁定 / 默认值」，
备注里每一处档位说法都一样才生效。改那边要一起改这里。分节写的登记表（数字分身自己的）没有备注栏，旧内容一律按锁定。
"""
import difflib
import re

DECLARED = re.compile(r"档位\s*[：:]\s*([^\s，,。．.；;、（(）)]*)")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
REPLACED = re.compile(r"取代|为准")
POINTS = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}-\d{2}|#\d+|[那上下]一?[行条]|「[^」]+」")
NOTE_MAX = 300         # 补一句指向够用；再长多半是在改内容


def cells(line):
    """表格行切成格；不是表格行返回 None。带转义竖线的不切（切错了会认错列），返回 None，按普通一行处理。"""
    t = line.strip()
    return [c.strip() for c in t[1:-1].split("|")] if len(t) > 1 and t[0] == "|" == t[-1] and "\\|" not in t else None


def is_pointer(tail):
    """补的这句是不是只在说「被哪行取代、以哪行为准」。带档位说法的不算：那是在改这一行的档位。"""
    t = tail.strip()
    return 0 < len(t) <= NOTE_MAX and bool(REPLACED.search(t) and POINTS.search(t)) and "档位" not in t and "|" not in t


def _appended(old, new):
    old = old.rstrip()                                 # 旧格子是空的（备注栏常空着），写进去的整句都得是指向
    return new.startswith(old) and is_pointer(new[len(old):])


def _defaults(lines):
    """哪些行是「档位：默认值」的表格行：{行下标: 备注是第几格}。"""
    out, note = {}, None
    for i, line in enumerate(lines):
        row = cells(line)
        if row is None:
            if not line.strip().startswith("|"):
                note = None                            # 表格断了：下一张表要有自己的表头
            continue
        if any(c.startswith("定了什么") for c in row):
            note = next((k for k, c in enumerate(row) if c.startswith("备注")), None)
        elif note is not None and note < len(row) and DATE.match(row[0]) and is_default(row[note]):
            out[i] = note
    return out


def is_default(note):
    said = DECLARED.findall(note)
    return bool(re.match(r"档位\s*[：:]", note)) and bool(said) and all(v == "默认值" for v in said)


def _kept(old, new, note):
    """旧行 old 变成新行 new，是不是允许的改法。note：默认值行的备注在第几格；不是默认值行给 None。"""
    if old.rstrip() == new.rstrip():
        return True
    a, b = cells(old), cells(new)
    if a is None or b is None:
        return not old.strip().startswith("|") and _appended(old, new)
    if len(a) != len(b):
        return False
    if note is not None:                               # 默认值行：日期还在、还标着默认值，别的随便改
        return a[0] == b[0] and is_default(b[note])
    diff = [(x, y) for x, y in zip(a, b) if x != y]
    return len(diff) == 1 and _appended(*diff[0])


def problems(old, new):
    """(要问的旧行, 直接合的改法)。两个都是给人看的短句列表；第一个空才算不用问。"""
    a, b = old.splitlines(), new.splitlines()
    default, ask, fine = _defaults(a), [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op in ("equal", "insert"):
            continue
        j = j1
        for i in range(i1, i2):                        # 每一条旧行按顺序在这一段新行里找它改成了哪一行；多出来的新行就是新增
            if not a[i].strip():
                continue
            hit = next((k for k in range(j, j2) if _kept(a[i], b[k], default.get(i))), None)
            if hit is None:
                ask.append(a[i].strip().strip("| ")[:60])
                continue
            j = hit + 1
            if a[i].rstrip() != b[hit].rstrip():
                fine.append(("改了默认值行：" if i in default else "补了指向：") + a[i].strip().strip("| ")[:40])
    return ask, fine
