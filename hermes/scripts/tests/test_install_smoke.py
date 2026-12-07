"""安装冒烟脚本 scripts/install_smoke.py 的单测（#414）。"""
import _isolation  # noqa: F401  必须先设置测试隔离
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import install_smoke


class InstallSmokeTests(unittest.TestCase):
    def test_layout_uses_long_chinese_paths_with_spaces(self):
        home, scripts, cwd = install_smoke.layout_paths(Path("/tmp"))
        self.assertGreater(len(str(home)), 100)
        self.assertGreater(len(str(scripts)), 100)
        for path in (str(home), str(scripts), str(cwd)):
            self.assertIn(" ", path)
            self.assertIn("数字 分身", path)

    def test_child_environment_removes_proxies_and_uses_utc(self):
        overrides = {name: "http://proxy.invalid:1234" for name in install_smoke.PROXIES}
        overrides.update({"PYTHONPATH": "/repo/hermes/scripts", "PYTHONHOME": "/python/home",
                          "PYTHONSTARTUP": "/tmp/startup.py"})
        env = install_smoke.child_environment(Path("/tmp/数据 主目录"), overrides)
        self.assertEqual(env["TZ"], "UTC")
        self.assertEqual(env["DT_NET_WAIT_SECONDS"], "0")
        self.assertEqual(env["HOME"], "/tmp/数据 主目录")
        self.assertTrue(all(name not in env for name in install_smoke.PROXIES))
        self.assertFalse(any(name.startswith("PYTHON") for name in env))

    def test_child_interpreters_ignore_python_environment(self):
        with patch.object(install_smoke.subprocess, "run", return_value=None) as run:
            install_smoke.run_one("python", Path("/installed/example.py"), [], Path("/work"), {})
            install_smoke.run_python_code("python", "pass", Path("/work"), {})
        self.assertEqual(run.call_args_list[0].args[0][1:3], ["-E", "-B"])
        self.assertEqual(run.call_args_list[1].args[0][1:3], ["-E", "-B"])

    def test_mismatched_output_fails_the_whole_run(self):
        ok, detail = install_smoke.judge("pdaily_data.py", 0, "无关输出")
        self.assertFalse(ok, detail)
        self.assertEqual(install_smoke.result_code([("pdaily_data.py", ok, detail)]), 1)


if __name__ == "__main__":
    unittest.main()
