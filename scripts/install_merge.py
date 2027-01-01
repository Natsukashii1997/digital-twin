#!/usr/bin/env python3
"""把合并执行器这一组文件从仓库的已提交版本装到 ~/.hermes/scripts（#537）。

手敲 `git show 版本:路径 > 安装位置` 装机，两次把文件写空（11-07、11-22：zsh 把 `$C:hermes` 的 `:h` 当修饰符）。
  install_merge.py                     只看：哪些和 main 不一样
  install_merge.py --apply             备份 → 拿合并锁 → 逐个原子替换 → 逐字节核对 → 导入并跑一遍 status；哪步不对就全部退回
  install_merge.py --restore <备份目录>  退回那次装机之前
  --ref <版本>                         从哪个提交装，默认 origin/main（先 git fetch）
merge_rules.json 的授权范围和装着的不一样时，不覆盖：装成 merge_rules.next.json，等常浩发口令换上（ADR-016 修订 9 第 8 条）。
技能、插件不归它装。
"""
import argparse
import datetime as dt
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = "hermes/scripts/"
# 被别人 import 的在前：装到一半时，新脚本不会去找还没装的模块
FILES = ("merge_decided.py", "merge_officer.py", "merge_policy.py", "merge_act.py", "actions.py", "pdaily_data.py", "pdaily_publish.py")
RULES, NEXT = "merge_rules.json", "merge_rules.next.json"
DEST = Path(os.environ.get("DT_INSTALL_DIR", "~/.hermes/scripts")).expanduser()
HOME = Path(os.environ.get("DT_MERGE_DIR", "~/Library/Application Support/DigitalTwin/merge")).expanduser()
BACKUPS = Path(os.environ.get("DT_BACKUP_DIR", "~/Library/Application Support/DigitalTwin/backups")).expanduser()
PY = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable     # 装着的脚本由它跑（3.9），试跑也用它
LOCK_WAIT = float(os.environ.get("DT_MERGE_LOCK_WAIT", "180"))


def blob(ref, name):
    """ref 上这个文件的原文；那一版没有它返回 None。空文件当出错：这一组里没有一个该是空的。"""
    r = subprocess.run(["git", "-C", str(ROOT), "show", f"{ref}:{SRC}{name}"], capture_output=True)
    if r.returncode:
        if b"does not exist" in r.stderr or b"exists on disk, but not in" in r.stderr:
            return None
        raise SystemExit(f"读不到 {ref}:{SRC}{name}：{r.stderr.decode(errors='replace').strip()}")
    if not r.stdout.strip():
        raise SystemExit(f"{ref}:{SRC}{name} 是空的，不装")
    return r.stdout


def current(name):
    p = DEST / name
    return p.read_bytes() if p.exists() else None


def scope(policy_dir, text):
    """用 policy_dir 里的 merge_policy 算这份规则的授权范围哈希；它用到、又不归这里装的模块从工作树里找。"""
    code = ("import json,sys;sys.dont_write_bytecode=True;sys.path[:0]=sys.argv[1:];import merge_policy as m;"
            "print(m.scope_sha(json.load(sys.stdin)))")
    r = subprocess.run([PY, "-B", "-c", code, str(policy_dir), str(ROOT / SRC)], input=text, capture_output=True)
    if r.returncode:
        raise SystemExit(f"算不出规则的授权范围：{r.stderr.decode(errors='replace').strip().splitlines()[-1]}")
    return r.stdout.decode().strip()


def put(name, data):
    """data 为 None 就是删掉（退回时，装之前没有它）。"""
    p = DEST / name
    if data is None:
        p.unlink(missing_ok=True)
        return
    tmp = p.with_name(f".{name}.install{os.getpid()}")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    shutil.copymode(p, tmp) if p.exists() else os.chmod(tmp, 0o644)
    os.replace(tmp, p)


class Lock:
    """和合并执行器同一把锁：装的时候没有合并在跑。"""

    def __enter__(self):
        HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.fd = os.open(str(HOME / "auto.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        end = time.monotonic() + LOCK_WAIT
        while True:
            try:
                return fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise SystemExit(f"有合并正在跑（等锁超过 {LOCK_WAIT:g} 秒），什么都没装")
                time.sleep(0.2)

    def __exit__(self, *_):
        os.close(self.fd)


def check():
    """装好以后能不能用：装着的每个模块都导入一遍，再跑一次 status（都只读）。"""
    names = [f[:-3] for f in FILES if (DEST / f).exists()]
    load = "import sys;sys.path.insert(0,sys.argv[1]);[__import__(n) for n in sys.argv[2:]]"
    for cmd in (["-c", load, str(DEST), *names], [str(DEST / "merge_policy.py"), "status"]):
        r = subprocess.run([PY, "-B", *cmd], capture_output=True, text=True)
        if r.returncode:
            break
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def swap(new, save):
    """持锁：先把现在的存进 save，再逐个换上、核对、试跑；任何一步不对，全部换回去。"""
    with Lock():
        old = {n: current(n) for n in new}
        save.mkdir(parents=True, mode=0o700)
        for n, data in old.items():
            if data is not None:
                (save / n).write_bytes(data)
        (save / "manifest.json").write_text(json.dumps({n: data is not None for n, data in old.items()}, indent=2) + "\n")
        try:
            for n, data in new.items():
                put(n, data)
            bad = [n for n, data in new.items() if current(n) != data]
            good, said = check()
            if bad or not good:
                raise RuntimeError(f"和仓库不一致：{'、'.join(bad)}" if bad else f"装上跑不起来：{said[-300:]}")
        except BaseException as e:
            for n, data in old.items():
                put(n, data)
            raise SystemExit(f"装机没成，已全部退回：{e}")
    return said


def plan(ref):
    new = {n: blob(ref, n) for n in FILES}
    todo = {n: d for n, d in new.items() if d is not None and d != current(n)}
    rules, have = blob(ref, RULES), current(RULES)
    staged = False
    if rules is not None and rules != have:
        if have is not None:
            with tempfile.TemporaryDirectory(prefix="dt-install-") as tmp:      # 用要装的那一版算，不用工作树里的
                for n, d in new.items():
                    if d is not None:
                        Path(tmp, n).write_bytes(d)
                staged = scope(tmp, rules) != scope(tmp, have)
        name = NEXT if staged else RULES
        if rules != current(name):
            todo[name] = rules
    if rules is not None and not staged and current(NEXT) is not None and current(NEXT) != blob("origin/main", RULES):
        todo[NEXT] = None                                   # main 上还是待签的这一版，就只是 --ref 指到了旧提交，不删（#540 审查 P3-04）。仓库里的规则和装着的范围一样了：待签的那份已经撤回，不能再让常浩去签
    return todo


def main(argv=None):
    a = argparse.ArgumentParser(description="装合并执行器这一组文件")
    a.add_argument("--ref", default="origin/main")
    a.add_argument("--apply", action="store_true")
    a.add_argument("--restore")
    a = a.parse_args(argv)
    save = BACKUPS / f"merge-{dt.datetime.now():%Y%m%d-%H%M%S-%f}"
    if a.restore:
        src = Path(a.restore)
        had = json.loads((src / "manifest.json").read_text())
        said = swap({n: (src / n).read_bytes() if was else None for n, was in had.items()}, save)
        print(f"已退回 {src.name} 之前的样子（{len(had)} 个文件）。这次退回之前的另存在 {save}\n{said}")
        return 0
    if a.ref.startswith("origin/"):
        subprocess.run(["git", "-C", str(ROOT), "fetch", "-q", "origin"], check=True)
    at = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", f"{a.ref}^{{commit}}"], capture_output=True, text=True, check=True).stdout.strip()
    todo = plan(at)
    if not todo:
        print(f"装着的和 {a.ref}（{at[:7]}）一致，不用装")
        return 0
    print(f"和 {a.ref}（{at[:7]}）不同：" + "、".join(todo))
    if NEXT in todo and todo[NEXT] is None:
        print(f"待签的 {NEXT} 在仓库里已经撤回：删掉，不再请常浩签")
    elif NEXT in todo:
        print(f"{RULES} 改了授权范围：只装成 {NEXT}，旧规则照常有效，等常浩发口令换上")
    if not a.apply:
        return 0
    said = swap(todo, save)
    print(f"装好 {len(todo)} 个，逐字节核对过。备份在 {save}，退回：scripts/install_merge.py --restore '{save}'\n{said}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
