"""自动化体检推送（#501）：纯脚本、不调用模型。

用法：python3 automation_checkup.py
由 Hermes 无模型定时任务每周一 11:00 调用：stdout 原样发到常浩飞书私聊；退出码非 0 算任务失败，由 Hermes 发失败通知。
做的事：跑 my-skills 的 automation-checkup（只读检查本机 launchd 任务、Hermes 定时任务、crontab），完整报告照旧写进
~/Documents/自动化体检/；这里只挑「需要处理」的和这次新冒出来的「注意」发出来，其余只报数；没有上次报告可比时「注意」全列。
没查到的范围一定写出来，有没查到的就不说「一切正常」。没问题也发一句，没收到就说明没跑。
只读：不启动、停止、修改任何任务。判档归 checkup.py，这里不重判。安装在 ~/.hermes/scripts/。
环境变量：AUTOMATION_CHECKUP_SCRIPT 改体检脚本路径，自测用。
"""
import contextlib
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import netwait  # noqa: E402  唤醒后先等网络（P9）

SCRIPT = Path(os.environ.get(
    "AUTOMATION_CHECKUP_SCRIPT",
    "~/Documents/ChatGPT/个人/work/my-skills/skills/automation-checkup/scripts/checkup.py")).expanduser()
TIMEOUT = 600   # checkup.py 读睡眠记录自己最多等 300 秒，外层要更长
TITLE = "自动化体检"
ACT, WARN = "需要处理", "注意"
SCOPES = {"launchagents": "launchd 任务", "hermes": "Hermes 定时任务", "crontab": "crontab"}
FOOTER = "要处理哪一条，在 Claude 里说「体检一下自动化」，再点名那一条。"


def lines_of(item, severity, only_new=False):
    """一个任务里某一档的问题，每个一条：任务名、问题、怎么办。new 为 None 是没有上次报告可比，不能当成旧问题略过。"""
    found = [f for f in item["findings"] if f["severity"] == severity and (f["new"] is not False or not only_new)]
    return [f"- **{item['name']}**：{f['problem']}\n  怎么办：{f['advice']}" for f in found]


def gaps_of(data):
    """这次没查到的：checkup.py 自己记下的盲区，加上整块没查的范围。"""
    status = {"hermes": data["hermes_status"], "crontab": data["crontab_status"]}
    skipped = [f"{name}没查：{status.get(key, '原因没写')}" for key, name in SCOPES.items() if key not in data["checked"]]
    return [f"- {g}" for g in [*data["notes"], *skipped]]


def to_message(data, report, counts):
    """counts 是 checkup.py 打印的三档计数那一行，原样用，和完整报告同一个算法。"""
    items, gaps = data["items"], gaps_of(data)
    act = [line for i in items for line in lines_of(i, ACT)]
    fresh = [line for i in items for line in lines_of(i, WARN, only_new=True)]
    out = [f"**{TITLE}（{data['now'][:10]}）**", "", counts]
    if act:
        out += ["", "**需要处理**", *act]
    if fresh:
        title = "这次新出现、留意一下" if data["previous"] else "留意一下（没有上次报告可比，全部列出）"
        out += ["", f"**{title}**", *fresh]
    if not act and not fresh:
        out += ["", "查到的部分没有要处理的，也没有新问题。" if gaps else "没有要处理的，也没有新问题。"]
    if gaps:
        out += ["", "**这次没查到，不代表正常**", *gaps]
    out += ["", f"完整报告：{report}"]
    if act or fresh:
        out.append(FOOTER)
    return "\n".join(out)


def run_checkup():
    """跑体检，返回（退出码, stdout, stderr）。超时连它起的子进程（pmset、launchctl）一起停掉。"""
    p = subprocess.Popen([sys.executable, str(SCRIPT)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         start_new_session=True)
    try:
        out, err = p.communicate(timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):   # 正好在这时自己结束了
            os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        raise
    return p.returncode, out, err


def fail(why):
    print(f"{TITLE}{why}", file=sys.stderr)
    return 1


def main():
    netwait.guard("automation-checkup", ("feishu",), TITLE)   # 结果要经飞书发出，先等网络（P9）
    try:
        code, out, err = run_checkup()
    except subprocess.TimeoutExpired:
        return fail(f"没跑完：{TIMEOUT} 秒超时（{SCRIPT}）")
    if code != 0:
        tail = (err or out).strip().splitlines()[-1:] or [f"退出码 {code}，没有输出"]
        return fail(f"失败：{tail[0][:200]}")
    lines = out.splitlines()
    report = next((l[len("报告："):].strip() for l in lines if l.startswith("报告：")), "")
    counts = next((l.strip() for l in lines if l.startswith(ACT)), "")
    if not report or not counts:
        return fail(f"跑完了但读不懂结果：没给报告路径或计数（{out.strip()[:200]}）")
    try:
        message = to_message(json.loads(Path(report).with_suffix(".json").read_text(encoding="utf-8")), report, counts)
    except (OSError, ValueError, KeyError, TypeError) as e:
        return fail(f"跑完了但读不懂结果：{type(e).__name__} {e}（报告 {report}）")
    print(message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
