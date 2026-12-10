"""自动化体检推送（#501）：纯脚本、不调用模型。

用法：python3 automation_checkup.py
由 Hermes 无模型定时任务每周一 11:00 调用：stdout 原样发到常浩飞书私聊；退出码非 0 算任务失败，由 Hermes 发失败通知。
做的事：跑 my-skills 的 automation-checkup（只读检查本机 launchd 任务、Hermes 定时任务、crontab），完整报告照旧写进
~/Documents/自动化体检/；这里只挑「需要处理」的和这次新冒出来的「注意」发出来，其余只报数。一切正常也发一句，没收到就说明没跑。
只读：不启动、停止、修改任何任务。判档归 checkup.py，这里不重判。安装在 ~/.hermes/scripts/。
环境变量：AUTOMATION_CHECKUP_SCRIPT 改体检脚本路径，自测用。
"""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import netwait  # noqa: E402  唤醒后先等网络（P9）

SCRIPT = Path(os.environ.get(
    "AUTOMATION_CHECKUP_SCRIPT",
    "~/Documents/ChatGPT/个人/work/my-skills/skills/automation-checkup/scripts/checkup.py")).expanduser()
TIMEOUT = 180
TITLE = "自动化体检"
ACT, WARN, OK = "需要处理", "注意", "正常"
FOOTER = "要处理哪一条，在 Claude 里说「体检一下自动化」，再点名那一条。"


def lines_of(item, severity, only_new=False):
    """一个任务里某一档的问题，每个一条：任务名、问题、怎么办。"""
    found = [f for f in item["findings"] if f["severity"] == severity and (f["new"] or not only_new)]
    return [f"- **{item['name']}**：{f['problem']}\n  怎么办：{f['advice']}" for f in found]


def to_message(data, report):
    items = data["items"]
    count = {tier: sum(i["tier"] == tier for i in items) for tier in (ACT, WARN, OK)}
    out = [f"**{TITLE}（{data['now'][:10]}）**", "",
           f"需要处理 {count[ACT]} 项，注意 {count[WARN]} 项，正常 {count[OK]} 项。"]
    act = [line for i in items for line in lines_of(i, ACT)]
    fresh = [line for i in items for line in lines_of(i, WARN, only_new=True)]
    if act:
        out += ["", "**需要处理**", *act]
    if fresh:
        out += ["", "**这次新出现、留意一下**", *fresh]
    if not act and not fresh:
        out += ["", "没有要处理的，也没有新问题。"]
    out += ["", f"完整报告：{report}"]
    if act or fresh:
        out.append(FOOTER)
    return "\n".join(out)


def fail(why):
    print(f"{TITLE}{why}", file=sys.stderr)
    return 1


def main():
    netwait.guard("automation-checkup", ("feishu",), TITLE)   # 结果要经飞书发出，先等网络（P9）
    try:
        r = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return fail(f"没跑完：{TIMEOUT} 秒超时（{SCRIPT}）")
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).strip().splitlines()[-1:] or [f"退出码 {r.returncode}，没有输出"]
        return fail(f"失败：{tail[0][:200]}")
    report = next((l[len("报告："):].strip() for l in r.stdout.splitlines() if l.startswith("报告：")), "")
    try:
        message = to_message(json.loads(Path(report).with_suffix(".json").read_text(encoding="utf-8")), report)
    except (OSError, ValueError, KeyError, TypeError) as e:
        return fail(f"跑完了但读不懂结果：{type(e).__name__} {e}（报告 {report or '没给路径'}）")
    print(message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
