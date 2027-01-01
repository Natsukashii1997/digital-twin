#!/usr/bin/env python3
"""在临时的安装布局中检查 Hermes 脚本；只用 Python 标准库，不访问网络。"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SOURCE = REPO / "hermes" / "scripts"
SOURCE_PATHS = {"check_repos.py": REPO / "ops" / "check_repos.py",
                "self_check.py": REPO / "ops" / "self_check.py"}

# 主账号 ~/.hermes/scripts/ 的安装清单（2026-12-10 按实际安装目录核对）。新装一个脚本要同步加进来，不然导入它的脚本在冒烟里会报找不到模块。来源不存在或 install_hold.txt 排除的文件不复制。
INSTALLED = """actions.py ai_access.py aihot_hot.py automation_checkup.py autoloop_config.py autoloop_exits.py autoloop_grants.py autoloop_readonly.py autoloop_recovery.py away_sheet.py brief_data.py card_parts.py check_repos.py dispatch.py failure_triage.py fallback_alert.py feishu_home.py gate_intake.py groupdigest.py groupdigest_build_job.py groupdigest_send_job.py hub_listener.py lark_pages.py merge_act.py merge_decided.py merge_officer.py merge_policy.py merge_rules.json multica_night.py multica_night_tick.py netwait.py openloop.py openloop_ask.py openloop_ask_job.py openloop_job.py openloop_slip.py pdaily_act.py pdaily_build_job.py pdaily_data.py pdaily_facts.py pdaily_publish.py pdaily_send_job.py progress_data.py proposal_digest.py proposal_digest_draft.py report_daily.py report_data.py report_publish.py report_weekly.py run_worker.py self_check.py skill_health.py task_brief.py tidings_weekly.py twin_events.py twin_identity.py twin_scheduler.py twin_state.py unmerged_fixes.py""".split()

# 每项只跑不会改外部状态的入口。检查要求同时核对退出码和有意义的输出。
SMOKE_CHECKS = [
    ("actions.py", ["--help"], "统计日"),
    ("ai_access.py", ["--help"], "AI 接入"),
    ("aihot_hot.py", ["--help"], "dry-run"),
    ("autoloop_config.py", ["--help"], "plan"),
    ("autoloop_exits.py", ["--help"], "show"),
    ("autoloop_grants.py", ["--help"], "show"),
    ("autoloop_readonly.py", ["--help"], "show"),
    ("autoloop_recovery.py", ["--help"], "status"),
    ("away_sheet.py", ["--help"], "show"),
    ("dispatch.py", ["--help"], "usage:"),
    ("failure_triage.py", ["--help"], "diagnose"),
    ("fallback_alert.py", ["--help"], "dry-run"),
    ("gate_intake.py", ["--help"], "usage:"),
    ("groupdigest.py", ["--help"], "统计日"),
    ("merge_act.py", ["--help"], "usage:"),
    ("merge_officer.py", ["--help"], "report"),
    ("merge_policy.py", ["--help"], "usage:"),
    ("multica_night.py", ["--help"], "usage:"),
    ("openloop.py", ["--help"], "show"),
    ("openloop_ask.py", ["--help"], "usage:"),
    ("openloop_slip.py", ["--help"], "usage:"),
    ("pdaily_act.py", ["--help"], "todos"),
    ("pdaily_data.py", ["--help"], "--date"),
    ("pdaily_facts.py", ["--help"], "--dry-run"),
    ("pdaily_publish.py", ["--help"], "material"),
    ("progress_data.py", ["--help"], "usage:"),
    ("proposal_digest.py", ["--help"], "draft"),
    ("report_data.py", ["--help"], "daily"),
    ("run_worker.py", ["--help"], "usage:"),
    ("tidings_weekly.py", ["--help"], "dry-run"),
]
IMPORT_CHECKS = [("automation_checkup.py", "automation_checkup"), ("check_repos.py", "check_repos"),
                 ("self_check.py", "self_check")]
TIME_CHECK = "pdaily_data.py"
RESOURCE_CHECK = "merge_officer.py 同目录规则文件"
RESOURCE_PROBE = "import merge_officer; print(merge_officer.RULES.is_file())"
TIME_PROBE = r'''import datetime as dt, pdaily_data
day_30 = dt.date(2026, 11, 30)
day_01 = dt.date(2026, 12, 1)
window_30 = pdaily_data.window(day_30)
window_01 = pdaily_data.window(day_01)
at_0330 = pdaily_data.parse_ts("2026-11-30T19:30:00Z")
at_0430 = pdaily_data.parse_ts("2026-11-30T20:30:00Z")
if not (pdaily_data.inside(at_0330, window_30) and not pdaily_data.inside(at_0330, window_01)):
    raise SystemExit("window/inside 错误：北京时间 12-01 03:30 应只在统计日 11-30")
if not (pdaily_data.inside(at_0430, window_01) and not pdaily_data.inside(at_0430, window_30)):
    raise SystemExit("window/inside 错误：北京时间 12-01 04:30 应只在统计日 12-01")
now_0830 = pdaily_data.parse_ts("2026-12-01T00:30:00Z")
now_0330 = pdaily_data.parse_ts("2026-11-30T19:30:00Z")
if pdaily_data.default_day(now_0830) != day_30:
    raise SystemExit("default_day 错误：北京时间 12-01 08:30 应为 11-30")
if pdaily_data.default_day(now_0330) != dt.date(2026, 11, 29):
    raise SystemExit("default_day 错误：北京时间 12-01 03:30 应为 11-29")
print("window/inside: 通过")
print("default_day: 通过")
'''
PROXIES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
           "http_proxy", "https_proxy", "all_proxy", "no_proxy")


def layout_paths(root):
    """构造真实且足够长的中文安装路径和 HOME 数据路径。"""
    home = (Path(root) / "Application Support" / "数字 分身" / "安装 冒烟 测试" /
            "隔离 数据目录" / "应用程序数据与用户配置隔离存储" / "自动化运行环境基线" /
            "安装冒烟长路径固定前缀与隔离数据" / "用户数据存储目录" / "用户 主目录")
    scripts = home / ".hermes" / "scripts"
    cwd = home / "独立 工作目录"
    return home, scripts, cwd


def child_environment(home, base=None):
    env = (os.environ if base is None else base).copy()
    for key in PROXIES:
        env.pop(key, None)
    env = {key: value for key, value in env.items() if not key.startswith("PYTHON")}
    env.update({"HOME": str(home), "TZ": "UTC", "DT_NET_WAIT_SECONDS": "0"})
    return env


def judge(name, returncode, stdout, stderr=""):
    expected = next((word for script, _args, word in SMOKE_CHECKS if script == name), None)
    if expected is None:
        return False, "检查表中没有该脚本"
    if returncode != 0:
        return False, "退出码 {}，输出：{}".format(returncode, (stderr or stdout).strip()[:300])
    if expected.casefold() not in stdout.casefold():
        return False, "输出缺少 {!r}，实际输出：{}".format(expected, stdout.strip()[:300])
    return True, "退出码为 0，输出含 {!r}".format(expected)


def result_code(results):
    return 0 if results and all(ok for _name, ok, _detail in results) else 1


def stage_install(scripts_dir, prompt_dir):
    scripts_dir.mkdir(parents=True)
    prompt_dir.mkdir(parents=True)
    hold = (REPO / "hermes" / "install_hold.txt").read_text(encoding="utf-8")
    held = set()
    for line in hold.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            held.add(Path(line.split(" @", 1)[0]).name)
    copied = []
    for name in INSTALLED:
        source = SOURCE_PATHS.get(name, SOURCE / name)
        if not source.is_file() or (name in held and source.suffix == ".py"):      # 规则文件钉住旧版只是在等常浩重签（#488）：它一直装着，照拷
            continue
        shutil.copy2(source, scripts_dir / name)
        copied.append(name)
    assets = SOURCE / "assets"
    if assets.is_dir():
        shutil.copytree(assets, scripts_dir / "assets")
    # 已安装清单中引用的提示词，按 ~/.hermes/prompts/ 的布局复制。
    prompt_names = {"pdaily_report.md", "memdaily_report.md"}
    prompt_source = REPO / "hermes" / "prompts"
    for name in prompt_names:
        src = prompt_source / name
        if src.is_file():
            shutil.copy2(src, prompt_dir / name)
    return copied


def run_one(py, script, args, cwd, env, timeout=60):
    try:
        return subprocess.run([py, "-E", "-B", str(script), *args], cwd=str(cwd), env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        return subprocess.CompletedProcess([], 124, out, "命令超过 {} 秒".format(timeout))
    except OSError as exc:
        return subprocess.CompletedProcess([], 127, "", str(exc))


def run_python_code(py, code, cwd, env, timeout=60):
    try:
        return subprocess.run([py, "-E", "-B", "-c", code], cwd=str(cwd), env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        return subprocess.CompletedProcess([], 124, out, "命令超过 {} 秒".format(timeout))
    except OSError as exc:
        return subprocess.CompletedProcess([], 127, "", str(exc))


def main(argv=None):
    parser = argparse.ArgumentParser(description="隔离安装布局的只读冒烟检查")
    parser.add_argument("--root", help="临时根目录；默认 RUNNER_TEMP 或系统临时目录")
    parser.add_argument("--python", default=sys.executable, help="子进程 Python，默认当前解释器")
    args = parser.parse_args(argv)
    temp_context = None
    if args.root:
        root = Path(args.root).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
    elif os.environ.get("RUNNER_TEMP"):
        runner_temp = Path(os.environ["RUNNER_TEMP"]).resolve()
        runner_temp.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix="install-smoke-", dir=str(runner_temp))).resolve()
    else:
        temp_context = tempfile.TemporaryDirectory(prefix="install-smoke-")
        root = Path(temp_context.name)
    home, scripts_dir, cwd = layout_paths(root)
    cwd.mkdir(parents=True, exist_ok=True)
    prompt_dir = home / ".hermes" / "prompts"
    copied = stage_install(scripts_dir, prompt_dir)
    env = child_environment(home)
    print("安装路径：{}".format(scripts_dir), flush=True)
    print("数据路径（HOME）：{}".format(home), flush=True)
    print("TZ：{}".format(env["TZ"]), flush=True)
    print("代理变量：{}".format(", ".join("{}={}".format(k, env.get(k, "")) for k in PROXIES)), flush=True)
    python_variables = sorted(key for key in os.environ if key.startswith("PYTHON"))
    print("子进程 Python 隔离：启动参数 -E -B；已清除 PYTHON* 变量：{}".format(
        ", ".join(python_variables) if python_variables else "无"), flush=True)
    print("路径长度：安装目录 {} 字符，数据目录 {} 字符；工作目录：{}".format(
        len(str(scripts_dir)), len(str(home)), cwd), flush=True)
    results = []
    for name, command, _expected in SMOKE_CHECKS:
        if name not in copied:
            results.append((name, False, "安装副本不存在或被 install_hold 排除"))
            continue
        proc = run_one(args.python, scripts_dir / name, command, cwd, env)
        ok, detail = judge(name, proc.returncode, proc.stdout, proc.stderr)
        results.append((name, ok, detail))
    for name, module in IMPORT_CHECKS:
        if name not in copied:
            results.append((name, False, "安装副本不存在或被 install_hold 排除"))
            continue
        probe = "import sys; sys.path.insert(0, {!r}); import {}; print('导入完成')".format(
            str(scripts_dir), module)
        proc = run_python_code(args.python, probe, cwd, env)
        ok = proc.returncode == 0 and proc.stdout.strip() == "导入完成"
        results.append((name, ok, "只读导入检查：退出码 {}，输出 {!r}（预期 导入完成）{}".format(
            proc.returncode, proc.stdout.strip(), "; 错误输出：{}".format(proc.stderr.strip()[:300]) if proc.stderr else "")))
    if "merge_officer.py" in copied:
        probe = "import sys; sys.path.insert(0, {!r}); {}".format(str(scripts_dir), RESOURCE_PROBE)
        proc = run_python_code(args.python, probe, cwd, env)
        ok = proc.returncode == 0 and proc.stdout.strip() == "True"
        results.append((RESOURCE_CHECK, ok, "退出码 {}，同目录规则文件存在性输出 {!r}（预期 True）{}".format(
            proc.returncode, proc.stdout.strip(), "; 错误输出：{}".format(proc.stderr.strip()[:300]) if proc.stderr else "")))
    else:
        results.append((RESOURCE_CHECK, False, "merge_officer.py 安装副本不存在"))
    if TIME_CHECK in copied:
        proc = run_python_code(args.python, TIME_PROBE, scripts_dir, env)
        expected = "window/inside: 通过\ndefault_day: 通过"
        ok = proc.returncode == 0 and proc.stdout.strip() == expected
        results.append(("pdaily_data.py UTC 统计日", ok,
                        "调用 window()/inside()/default_day()；输出 {!r}，预期 {!r}；退出码 {}{}".format(
                            proc.stdout.strip(), expected, proc.returncode,
                            "; 错误输出：{}".format(proc.stderr.strip()[:300]) if proc.stderr else "")))
    else:
        results.append(("pdaily_data.py UTC 统计日", False, "安装副本不存在"))
    for name, ok, detail in results:
        print("{} {}：{}".format("通过" if ok else "不过", name, detail), flush=True)
    passed = sum(1 for _, ok, _ in results if ok)
    print("汇总：{}/{} 条通过".format(passed, len(results)), flush=True)
    if temp_context:
        temp_context.cleanup()
    return result_code(results)


if __name__ == "__main__":
    sys.exit(main())
