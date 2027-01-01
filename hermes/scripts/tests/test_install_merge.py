"""scripts/install_merge.py 自测（#537）：真 git 临时仓库、临时安装目录，不碰 ~/.hermes。"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent.parent
NAMES = ("netwait.py", "merge_officer.py", "merge_policy.py", "merge_rules.json")


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dt-install-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo, self.dest = self.tmp / "repo", self.tmp / "dest"
        self.src = self.repo / "hermes/scripts"
        self.src.mkdir(parents=True)
        (self.repo / "scripts").mkdir()
        shutil.copy(REPO / "scripts/install_merge.py", self.repo / "scripts")
        for f in (*NAMES, "merge_decided.py"):
            if (HERE.parent / f).exists():
                shutil.copy(HERE.parent / f, self.src)
        self.git("init", "-q", "-b", "main")
        self.commit("初版")
        shutil.copytree(self.src, self.dest)

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, msg):
        self.git("add", ".")
        self.git("commit", "-qm", msg)
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def run_it(self, *a, **env):
        return subprocess.run([sys.executable, "-B", str(self.repo / "scripts/install_merge.py"), "--ref", "main", *a], capture_output=True, text=True,
                              env={**os.environ, "DT_INSTALL_DIR": str(self.dest), "DT_MERGE_DIR": str(self.tmp / "merge"),
                                   "DT_BACKUP_DIR": str(self.tmp / "bak"), **env})

    def change(self, name, text):
        p = self.src / name
        p.write_text(p.read_text(encoding="utf-8") + text, encoding="utf-8")
        self.commit(name)

    def test_looks_then_applies_then_restores(self):
        self.assertIn("一致，不用装", self.run_it().stdout)
        before = (self.dest / "merge_officer.py").read_bytes()
        self.change("merge_officer.py", "\n# 新的一行\n")
        r = self.run_it()
        self.assertIn("merge_officer.py", r.stdout)
        self.assertEqual((self.dest / "merge_officer.py").read_bytes(), before)            # 只看不装
        r = self.run_it("--apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.dest / "merge_officer.py").read_bytes(), (self.src / "merge_officer.py").read_bytes())
        saved = next((self.tmp / "bak").iterdir())
        self.assertEqual((saved / "merge_officer.py").read_bytes(), before)
        r = self.run_it("--restore", str(saved))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.dest / "merge_officer.py").read_bytes(), before)
        self.assertEqual([p.name for p in self.dest.iterdir() if ".install" in p.name], [])

    def test_broken_version_rolls_back(self):
        """装上去跑不起来：全部换回原样，报错。"""
        before = {p.name: p.read_bytes() for p in self.dest.iterdir()}
        self.change("merge_policy.py", "\n# 好的改动\n")
        self.change("merge_officer.py", "\nraise RuntimeError('坏了')\n")
        r = self.run_it("--apply")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("已全部退回", r.stderr)
        self.assertEqual({p.name: p.read_bytes() for p in self.dest.iterdir()}, before)

    def test_empty_source_and_running_merge_stop_everything(self):
        before = (self.dest / "merge_policy.py").read_bytes()
        self.change("merge_policy.py", "\n# 改\n")
        (self.tmp / "merge").mkdir()
        with open(self.tmp / "merge/auto.lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            r = self.run_it("--apply", DT_MERGE_LOCK_WAIT="0.3")
        self.assertIn("有合并正在跑", r.stderr)
        (self.src / "merge_policy.py").write_text("")
        self.commit("空了")
        r = self.run_it("--apply")
        self.assertIn("是空的，不装", r.stderr)
        self.assertEqual((self.dest / "merge_policy.py").read_bytes(), before)

    def test_new_scope_is_staged_not_replaced(self):
        """规则改了授权范围：只放成待签的那份；只改说明文字的直接装。"""
        old = (self.dest / "merge_rules.json").read_bytes()
        rules = json.loads(old)
        rules["l1_max_files"] += 1
        (self.src / "merge_rules.json").write_text(json.dumps(rules, ensure_ascii=False))
        self.commit("放宽")
        r = self.run_it("--apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.dest / "merge_rules.json").read_bytes(), old)
        self.assertEqual((self.dest / "merge_rules.next.json").read_bytes(), (self.src / "merge_rules.json").read_bytes())
        self.assertIn("等常浩发口令换上", r.stdout)
        self.assertIn("一致，不用装", self.run_it().stdout)                                 # 已经放好的不重复装
        self.assertNotIn("merge_rules.next.json", self.run_it("--ref", "HEAD~1").stdout)      # 指到旧提交看一眼：main 上还待签，不说撤回（#540 审查 P3-04）
        (self.src / "merge_rules.json").write_bytes(old)                                   # 仓库里撤回了：待签的那份也清掉（#538 审查 P2-03）
        self.commit("撤回")
        r = self.run_it("--apply")
        self.assertIn("已经撤回", r.stdout)
        self.assertFalse((self.dest / "merge_rules.next.json").exists(), r.stdout + r.stderr)
        self.assertIn("一致，不用装", self.run_it().stdout)
        rules = dict(json.loads(old), note="只改说明")
        (self.src / "merge_rules.json").write_text(json.dumps(rules, ensure_ascii=False))
        self.commit("说明")
        self.assertEqual(self.run_it("--apply").returncode, 0)
        self.assertEqual(json.loads((self.dest / "merge_rules.json").read_text())["note"], "只改说明")


if __name__ == "__main__":
    unittest.main()
