"""仓库里的 shell 脚本：$变量 后面不许紧跟中文等非 ASCII 字符。

macOS 自带的 bash 3.2 会把「（」「，」这类全角字符的头一个字节当成变量名的一部分，
set -u 下直接报 unbound variable 退出（2026-11-30 setup-dt-worker.sh 存完令牌后在这一行退出）。
要紧跟中文时写成 ${变量}。
"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BAD = re.compile(rb"\$[A-Za-z_][A-Za-z0-9_]*[\x80-\xff]")


class ShellVarNames(unittest.TestCase):
    def test_no_bare_var_before_non_ascii(self):
        files = subprocess.run(["git", "ls-files", "*.sh"], cwd=ROOT, capture_output=True, check=True).stdout.decode().split()
        hits = []
        for f in files:
            for n, line in enumerate((ROOT / f).read_bytes().splitlines(), 1):
                if BAD.search(line):
                    hits.append(f"{f}:{n}")
        self.assertEqual(hits, [], "这些行的 $变量 后面紧跟非 ASCII 字符，改成 ${变量}：\n" + "\n".join(hits))


if __name__ == "__main__":
    unittest.main()
