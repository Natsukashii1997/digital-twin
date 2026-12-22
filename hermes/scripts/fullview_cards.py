"""双端功能全景卡片（销售、班主任）：直接从飞书多维表格「✨ 产品功能排期」取数渲染并私发常浩。

唯一数据源：飞书多维表格 XTPpbsyWza4rixsRuCwcALI8nOh / tblsfV4mKschNic4（每天由亚古兽同步更新）。
版式沿用 2026-11-26 常浩定稿的方案 B「功能树」+ 2026-12-03 定下的口径：
  - 销售：10-27 起全部推进；模块固定：学情分析、今日待办、用户路径、AI助手（原案例话术）、销售工作台
  - 班主任：11-25 起全部推进；模块固定：学情分析、今日待办、用户路径、学生课节、AI助手（原案例话术）、班主任工作台
  - 状态映射：已上线 → on（绿点+实际上线日期）；开发中 → doing（蓝点）；未开始/待定 → plan（空心圈）；不通过 → 不上卡
  - 只记功能，不记 bug 和小卡点；没有真实计划日期就不写日期

用法：
  python3 fullview_cards.py dump                      读多维表并打印结构化功能树摘要
  python3 fullview_cards.py render [--out-dir DIR]    读多维表并生成两张卡片 JSON（不发）
  python3 fullview_cards.py send   [--patch]          读多维表 → 渲染 → 亚古兽私发常浩两张卡 → 读回验证 → 存档
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import memdaily_data as md  # noqa: E402
import netwait  # noqa: E402

BASE_TOKEN = os.environ.get("DT_SIDEBAR_BASE", "XTPpbsyWza4rixsRuCwcALI8nOh")
TABLE_ID = os.environ.get("DT_SIDEBAR_TABLE", "tblsfV4mKschNic4")
VIEW_ID = os.environ.get("DT_SIDEBAR_VIEW", "vewAyJdzsm")
URL_ROADMAP = f"https://vm94j8bzy7.feishu.cn/base/{BASE_TOKEN}?table={TABLE_ID}&view={VIEW_ID}"
OWNER = "ou_6fac84a8164f84c0c591a9b3a98b462c"  # 常浩（亚古兽应用下的 open_id）
ARCHIVE_DIR = Path(os.environ.get("DT_SIDEBAR_HOME", md.DT_HOME / "sidebar")) / "fullview"

PORTS = {
    "sales": {
        "role": "销售",
        "title": "销售侧边栏｜功能全景",
        "template": "blue",
        "since": "10-27",
        "stage": "11-12 起全员试用",
        "modules": ["学情分析", "今日待办", "用户路径", "AI助手（原案例话术）", "销售工作台"],
    },
    "ht": {
        "role": "班主任",
        "title": "班主任侧边栏｜功能全景",
        "template": "turquoise",
        "since": "11-25",
        "stage": "11-25 起试测",
        "modules": ["学情分析", "今日待办", "用户路径", "学生课节", "AI助手（原案例话术）", "班主任工作台"],
    },
}

MOD_ALIAS = {
    "AI助手": "AI助手（原案例话术）",
}

STATUS_MAP = {
    "已上线": "on",
    "开发中": "doing",
    "未开始": "plan",
    "待定": "plan",
}


def clean_env():
    return {k: v for k, v in os.environ.items() if not k.lstrip("_").startswith(md.AGENT_ENV)}


def fetch_base_records(base_token=BASE_TOKEN, table_id=TABLE_ID, sleep=time.sleep, clock=time.monotonic):
    """翻到底读取多维表全部记录（--as user，带网络重试），返回 list[dict]。"""
    records = []
    offset = 0
    limit = 200
    env = clean_env()
    for _page in range(50):
        with tempfile.TemporaryDirectory(prefix="fv_base_") as tmpdir:
            # lark-cli 只许 --output 落在当前目录等几处，系统临时目录会被拒（#503）：在临时目录里运行，只传文件名
            out_name = f"page_{_page}.ndjson"
            tmp_path = Path(tmpdir) / out_name
            args = [
                md.LARK, "--profile", md.PROFILE,
                "base", "+record-list",
                "--base-token", base_token,
                "--table-id", table_id,
                "--limit", str(limit),
                "--format", "ndjson",
                "--output", out_name,
                "--as", "user",
            ]
            if offset:
                args += ["--offset", str(offset)]

            budget = netwait.Budget(None, sleep=sleep, clock=clock)
            while True:
                tmp_path.unlink(missing_ok=True)
                r = subprocess.run(args, capture_output=True, text=True, timeout=180, env=env, cwd=tmpdir)
                raw = (r.stdout or "").strip() or (r.stderr or "").strip()
                try:
                    meta = json.loads(raw)
                except ValueError:
                    if not netwait.is_net_error(raw) or not budget.retry():
                        raise md.Fail(f"读功能清单多维表失败（输出不是 JSON）：{raw[:200]}")
                    continue
                if meta.get("ok") is False:
                    err = meta.get("error") or {}
                    msg = str(err.get("message", "未知错误"))
                    if not (err.get("retryable") or netwait.is_net_error(msg)) or not budget.retry():
                        raise md.Fail(f"读功能清单多维表失败：{msg[:200]}")
                    continue
                break

            page_rows = [json.loads(line) for line in tmp_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            records.extend(page_rows)
            if not meta.get("has_more"):
                return records
            if not page_rows:
                raise md.Fail("读功能清单多维表分页异常：has_more=true 但本页为空")
            offset += len(page_rows)
    raise md.Fail("读功能清单多维表超过 50 页未结束，终止")


def natural_key(code, fallback=""):
    parts = re.split(r"(\d+)", str(code or ""))
    return ([int(p) if p.isdigit() else p for p in parts], str(fallback or ""))


def fmt_mmdd(val):
    """把多维表 datetime（ISO 字符串或毫秒时间戳）转成 M-DD / MM-DD（如 10-27、12-02、1-05）。"""
    if val is None or val == "":
        return ""
    if isinstance(val, (int, float)):
        d = dt.datetime.fromtimestamp(val / 1000, tz=dt.timezone(dt.timedelta(hours=8)))
        return f"{d.month}-{d.day:02d}"
    s = str(val).strip()
    m = re.match(r"^\d{4}-(\d{2})-(\d{2})", s)
    if m:
        return f"{int(m.group(1))}-{m.group(2)}"
    return ""


def first_opt(val):
    if isinstance(val, list):
        return str(val[0]) if val else ""
    return str(val or "")


def build_data(records, asof=None):
    """把多维表记录整理成与功能全景 JSON 同构的双端数据。"""
    asof = asof or dt.date.today().strftime("%m-%d")
    out = {"asof": asof, "_source": f"feishu-base:{BASE_TOKEN}/{TABLE_ID}"}
    for port, cfg in PORTS.items():
        role = cfg["role"]
        mods_out = []
        for mname in cfg["modules"]:
            # 筛本端本模块且状态有效的记录
            mine = []
            for r in records:
                roles = r.get("角色") or []
                if isinstance(roles, str):
                    roles = [roles]
                if role not in roles:
                    continue
                raw_mod = first_opt(r.get("所属模块"))
                if MOD_ALIAS.get(raw_mod, raw_mod) != mname:
                    continue
                st_cn = first_opt(r.get("开发状态"))
                st = STATUS_MAP.get(st_cn)
                if not st:
                    continue
                name = str(r.get("功能点") or "").strip()
                if not name:
                    continue
                mine.append(r)

            by_id = {r["record_id"]: r for r in mine if r.get("record_id")}
            children_of = {}
            tops = []
            for r in mine:
                parents = r.get("父记录") or []
                pid = None
                for p in parents:
                    cand = p.get("id") if isinstance(p, dict) else p
                    if cand in by_id and cand != r.get("record_id"):
                        pid = cand
                        break
                if pid:
                    children_of.setdefault(pid, []).append(r)
                else:
                    tops.append(r)

            tops.sort(key=lambda r: natural_key(r.get("编号"), r.get("功能点")))
            feats = []
            for r in tops:
                node = _row_to_node(r)
                kids_rows = sorted(children_of.get(r.get("record_id"), []),
                                   key=lambda x: natural_key(x.get("编号"), x.get("功能点")))
                if kids_rows:
                    node["kids"] = [_row_to_node(k) for k in kids_rows]
                feats.append(node)
            mods_out.append({"name": mname, "feats": feats})
        out[port] = {"since": cfg["since"], "stage": cfg["stage"], "modules": mods_out}
    return out


def _row_to_node(r):
    st = STATUS_MAP[first_opt(r.get("开发状态"))]
    node = {"n": str(r.get("功能点") or "").strip(), "s": st}
    if st == "on":
        d = fmt_mmdd(r.get("实际上线日期"))
        if d:
            node["d"] = d
    elif st == "plan":
        d = fmt_mmdd(r.get("计划上线"))
        if d:
            node["d"] = d
    nt = str(r.get("备注") or "").strip()
    if nt:
        node["note"] = nt
    return node


# ---------- 飞书卡片 2.0 渲染（11-26 B 版「功能树」定稿 + 12-03 口径） ----------
def md_(content, **kw):
    return {"tag": "markdown", "content": content, **kw}


def g(s):
    return f"<font color='grey'>{s}</font>"


def box(elements, bg="grey-50", margin="0px", padding="10px 12px 10px 12px", spacing="6px"):
    return {"tag": "interactive_container", "width": "fill", "background_style": bg, "corner_radius": "8px",
            "padding": padding, "vertical_spacing": spacing, "margin": margin, "elements": elements}


def tags(x):
    if x["s"] == "on":
        return g(x.get("d", "")) if x.get("d") else ""
    out = []
    if x.get("d"):
        out.append(g(x["d"]))
    elif x["s"] == "plan" and not x.get("note"):
        out.append(g("待排期"))
    return " ".join(out)


def note(x):
    return " " + g(x["note"]) if x.get("note") else ""


def nodes(D):
    for m in D["modules"]:
        for f in m["feats"]:
            yield {**f, "mod": m["name"], "lvl": 1}
            for k in f.get("kids") or []:
                yield {**k, "mod": m["name"], "parent": f["n"], "lvl": 2}


def counts(items):
    c = {"on": 0, "doing": 0, "plan": 0}
    for x in items:
        c[x["s"]] += 1
    return c


def metric(num, label, color):
    return {"tag": "column", "width": "weighted", "weight": 1, "elements": [box(
        [md_(f"**<font color='{color}'>{num}</font>**", text_align="center", text_size="heading-0"),
         md_(g(label), text_align="center", text_size="notation")], padding="10px 4px 10px 4px", spacing="2px")]}


def summary(c):
    return {"tag": "column_set", "flex_mode": "none", "horizontal_spacing": "8px", "margin": "0px 0px 4px 0px",
            "columns": [metric(c["on"], "已上线", "green"), metric(c["doing"], "正在上", "blue"),
                        metric(c["plan"], "打算上", "grey")]}


def panel(title, elements, expanded=False):
    return {"tag": "collapsible_panel", "expanded": expanded,
            "header": {"title": md_(title), "vertical_align": "center", "padding": "4px 0px 4px 8px",
                       "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined", "size": "16px 16px"},
                       "icon_position": "right", "icon_expanded_angle": -180},
            "border": {"color": "grey", "corner_radius": "6px"}, "vertical_spacing": "8px",
            "padding": "8px 12px 10px 12px", "elements": elements}


def tree_lines(kids, render_fn):
    return [f"{'└' if i == len(kids) - 1 else '├'} {render_fn(k)}" for i, k in enumerate(kids)]


def bar(mc, total, n=12):
    if total <= 0:
        return f"<font color='grey'>{'■' * n}</font>"
    seg = {s: round(mc[s] * n / total) for s in ("on", "doing")}
    seg["plan"] = max(0, n - seg["on"] - seg["doing"])
    return "".join(f"<font color='{col}'>{'■' * seg[s]}</font>"
                   for s, col in (("on", "green"), ("doing", "blue"), ("plan", "grey")) if seg[s])


def dot(s):
    return {"on": "<font color='green'>●</font>", "doing": "<font color='blue'>●</font>",
            "plan": "<font color='grey'>○</font>"}[s]


def fmt_line(prefix, x, bold=False):
    name = f"**{x['n']}**" if bold else x["n"]
    t = tags(x)
    nt = note(x)
    tail = (f" {t}" if t else "") + nt
    return f"{prefix} {name}{tail}"


def render_card(D, port, asof):
    cfg = PORTS[port]
    allx = list(nodes(D))
    c = counts(allx)
    els = [summary(c), md_(g("<font color='green'>●</font> 已上线　<font color='blue'>●</font> 正在上　○ 打算上"),
                           text_size="notation")]
    for m in D["modules"]:
        mine = [x for x in allx if x["mod"] == m["name"]]
        mc = counts(mine)
        lines = []
        for f in m["feats"]:
            lines.append(fmt_line(dot(f["s"]), f, bold=True))
            lines += ["　" + ln for ln in tree_lines(f.get("kids") or [], lambda k: fmt_line(dot(k["s"]), k, bold=False))]
        done = f"{mc['on']}/{len(mine)} 已上线"
        title = f"**{m['name']}**　{bar(mc, len(mine), 12)}　{g(done)}"
        body_text = "\n".join(lines) if lines else g("暂无功能记录")
        els.append(panel(title, [md_(body_text)], expanded=False))

    els += [
        {"tag": "hr", "margin": "4px 0px 0px 0px"},
        md_(g("功能和小需求都计入条数；已上线写上线日期，正在上、打算上只写有出处的说明，没定日期的不写日期。不含 bug 修复和小卡点。"),
            text_size="notation"),
        {"tag": "button", "text": {"tag": "plain_text", "content": "打开功能清单"}, "type": "default", "width": "fill",
         "behaviors": [{"type": "open_url", "default_url": URL_ROADMAP}]},
    ]
    title = cfg["title"]
    return {
        "schema": "2.0",
        "config": {
            "update_multi": True,
            "width_mode": "default",
            "summary": {"content": f"{title}｜已上线 {c['on']} · 正在上 {c['doing']} · 打算上 {c['plan']}"},
        },
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "subtitle": {"tag": "plain_text", "content": f"{D['since']} 起全部推进 · 截至 {asof} · {D['stage']}"},
            "template": cfg["template"],
            "icon": {"tag": "standard_icon", "token": "wiki-bitable_colorful"},
        },
        "body": {"direction": "vertical", "padding": "12px 12px 16px 12px", "vertical_spacing": "8px", "elements": els},
    }


def render_all(asof=None, out_dir=None):
    records = fetch_base_records()
    if not records:
        raise md.Fail("功能清单多维表读到 0 条记录，取消生成卡片")
    data = build_data(records, asof=asof)
    cards = {}
    for port in ("sales", "ht"):
        allx = list(nodes(data[port]))
        if not allx:
            raise md.Fail(f"功能清单多维表里「{PORTS[port]['role']}」有效记录为 0 条，请检查角色和所属模块字段")
        cards[port] = render_card(data[port], port, data["asof"])
    if out_dir:
        d = Path(out_dir)
        d.mkdir(parents=True, exist_ok=True)
        (d / "data.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        for port, c in cards.items():
            (d / f"B-{port}.json").write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    return data, cards


def send_cards(asof=None, patch_same_day=False, run=md.lark):
    today = dt.date.today().isoformat()
    asof = asof or today[5:]
    data, cards = render_all(asof=asof)

    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    arch_path = ARCHIVE_DIR / f"{today}.json"
    old = json.loads(arch_path.read_text(encoding="utf-8")) if arch_path.exists() else {}
    old_mids = old.get("message_ids") or {}

    result = {}
    new_mids = dict(old_mids)
    for port in ("sales", "ht"):
        content = json.dumps(cards[port], ensure_ascii=False)
        mid = old_mids.get(port) if patch_same_day else None
        if mid:
            run("im", "messages", "patch", "--params", json.dumps({"message_id": mid}),
                "--data", json.dumps({"content": content}, ensure_ascii=False), identity="bot", tries=1)
        else:
            resp = run("im", "+messages-send", "--user-id", OWNER, "--msg-type", "interactive",
                       "--content", content, identity="bot", tries=1)
            mid = resp["message_id"]
        msgs = (run("im", "+messages-mget", "--message-ids", mid, identity="bot") or {}).get("messages") or []
        back = msgs[0].get("content", "") if msgs else ""
        if PORTS[port]["title"] not in back:
            raise md.Fail(f"读回 {port} 卡片（{mid}）没看到标题，请去飞书私聊核对")
        new_mids[port] = mid
        c = counts(nodes(data[port]))
        result[port] = {"message_id": mid, "patched": bool(patch_same_day and old_mids.get(port)), "counts": c}

    archive_obj = {
        "date": today,
        "asof": asof,
        "sent_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "source": data["_source"],
        "message_ids": new_mids,
        "counts": {p: result[p]["counts"] for p in ("sales", "ht")},
        "data": data,
    }
    tmp = arch_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(archive_obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(arch_path)
    return {"date": today, "archive": str(arch_path), "cards": result}


def main(argv=None):
    ap = argparse.ArgumentParser(description="企微侧边栏双端功能全景卡片（从多维表生成并私发常浩）")
    ap.add_argument("action", choices=["dump", "render", "send"])
    ap.add_argument("--asof", help="截至日期 MM-DD，默认今天")
    ap.add_argument("--out-dir", help="render 输出目录")
    ap.add_argument("--patch", action="store_true", help="send 时若今天已发过则原地更新")
    a = ap.parse_args(argv)
    try:
        if a.action == "dump":
            records = fetch_base_records()
            data = build_data(records, asof=a.asof)
            summary_out = {
                "asof": data["asof"],
                "records_total": len(records),
                "sales": {
                    "counts": counts(nodes(data["sales"])),
                    "modules": {m["name"]: len(list(nodes({"modules": [m]}))) for m in data["sales"]["modules"]},
                },
                "ht": {
                    "counts": counts(nodes(data["ht"])),
                    "modules": {m["name"]: len(list(nodes({"modules": [m]}))) for m in data["ht"]["modules"]},
                },
            }
            print(json.dumps(summary_out, ensure_ascii=False, indent=2))
        elif a.action == "render":
            data, cards = render_all(asof=a.asof, out_dir=a.out_dir)
            print(json.dumps({
                "asof": data["asof"],
                "sales_len": len(json.dumps(cards["sales"], ensure_ascii=False)),
                "ht_len": len(json.dumps(cards["ht"], ensure_ascii=False)),
                "sales_counts": counts(nodes(data["sales"])),
                "ht_counts": counts(nodes(data["ht"])),
                "out_dir": a.out_dir,
            }, ensure_ascii=False, indent=2))
        else:
            out = send_cards(asof=a.asof, patch_same_day=a.patch)
            print(json.dumps(out, ensure_ascii=False, indent=2))
    except (md.Fail, KeyError, OSError, ValueError) as e:
        print(f"失败：{e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
