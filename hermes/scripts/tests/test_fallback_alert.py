"""fallback_alert.py（#519）：回退当场提醒、日志轮转、原因分类、登录到期提醒。"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fallback_alert as fa  # noqa: E402

LOGGED_OUT = ("2026-12-07 10:01:35,815 WARNING [20261207_100133_16863c] agent.conversation_loop: API call failed "
              "(attempt 1/3, not retryable) error_type=ClaudeCodeLoggedOut thread=MainThread:1 provider=p base_url=b "
              "model=claude-opus-5-5[1m] summary=HTTP 401: Claude Code is installed but has no usable login\n")
FB_LOGIN = ("2026-12-07 10:01:35,830 INFO [20261207_100133_16863c] agent.chat_completion_helpers: Fallback activated: "
            "claude-opus-5-5[1m] → deepseek-flash (deepseek)\n")
REFUSED = ("2026-12-14 10:00:25,437 WARNING [cron_4fece1545136_20261214_100014] agent.conversation_loop: API call failed "
           "(attempt 3/3) error_type=ClaudeAPIError thread=T provider=p base_url=b model=claude-opus-5-5[1m] "
           "summary=Incomplete upstream response (first upstream attempt: status None, capture incomplete, "
           "relay failure ConnectionRefusedError, native retries denied: 0)\n")
FB_CRON = ("2026-12-14 10:00:25,762 INFO [cron_4fece1545136_20261214_100014] agent.chat_completion_helpers: "
           "Fallback activated: claude-opus-5-5[1m] → deepseek-flash (deepseek)\n")
NOISE = "2026-12-14 10:00:26,000 INFO run_agent: something else 中文\n"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home = root / "hermes"
        self.log = self.home / "logs/agent.log"
        self.agu = self.home / "profiles/agumon/logs/agent.log"
        for p in (self.log, self.agu):
            p.parent.mkdir(parents=True)
            p.write_text(NOISE, encoding="utf-8")
        (self.home / "cron").mkdir()
        (self.home / "cron/jobs.json").write_text(json.dumps({"jobs": [{"id": "4fece1545136", "name": "待决提案"}]}),
                                                  encoding="utf-8")
        self.fake = root / "claude"
        self.set_auth({"loggedIn": True, "loginExpiresAt": "2027-01-15T16:38:00.063Z"})
        self.patch = {"HERMES": self.home, "STATE": root / "state.json", "CLAUDE": str(self.fake)}
        self.saved = {k: getattr(fa, k) for k in self.patch}
        for k, v in self.patch.items():
            setattr(fa, k, v)
        self.env = {k: os.environ.get(k) for k in ("DT_NOW", "DT_FALLBACK_PROXY", "TZ")}
        os.environ["TZ"] = "Asia/Shanghai"   # 到期时间按本地时区显示；CI 是 UTC
        time.tzset()
        os.environ["DT_NOW"] = "2026-12-18T10:00:00"
        os.environ["DT_FALLBACK_PROXY"] = f"http://127.0.0.1:{free_port()}"

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(fa, k, v)
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        time.tzset()
        self.tmp.cleanup()

    def set_auth(self, info, code=0):
        self.fake.write_text(f"#!/bin/sh\necho '{json.dumps(info)}'\nexit {code}\n", encoding="utf-8")
        self.fake.chmod(0o755)

    def run_once(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(fa.main(list(argv)), 0)
        return buf.getvalue()

    def append(self, path, text):
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)

    def state(self):
        return json.loads(fa.STATE.read_text(encoding="utf-8"))


class FallbackTest(Base):
    def test_first_run_does_not_replay_history(self):
        self.append(self.log, LOGGED_OUT + FB_LOGIN)
        self.assertEqual(self.run_once(), "")
        self.assertEqual(self.state()["logs"]["猛鬼兽"]["offset"], self.log.stat().st_size)

    def test_new_login_fallback_is_reported_once_with_login_command(self):
        self.run_once()
        self.append(self.log, LOGGED_OUT + NOISE + FB_LOGIN)
        out = self.run_once()
        self.assertIn("猛鬼兽从 claude-opus-5-5[1m] 退到备用模型 deepseek-flash：登录失效，1 次", out)
        self.assertIn("12-07 10:01 会话 20261207_100133_16863c", out)
        self.assertIn("claude auth login", out)
        self.assertIn("HTTPS_PROXY=http://127.0.0.1:8086", out)
        self.assertEqual(self.run_once(), "")

    def test_reason_found_when_failure_was_read_in_an_earlier_run(self):
        self.run_once()
        self.append(self.log, REFUSED)
        self.assertEqual(self.run_once(), "")
        self.append(self.log, FB_CRON)
        out = self.run_once()
        self.assertIn("网络或代理断了", out)
        self.assertIn("定时任务「待决提案」", out)
        self.assertIn("没在听", out)

    def test_proxy_listening_is_reported(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)
        os.environ["DT_FALLBACK_PROXY"] = f"http://user:pw@127.0.0.1:{srv.getsockname()[1]}"
        self.run_once()
        self.append(self.log, REFUSED + FB_CRON)
        out = self.run_once()
        self.assertIn("现在在听", out)
        self.assertNotIn("pw", out)

    def test_rotation_reads_rest_of_old_file_then_new_file(self):
        self.run_once()
        self.append(self.log, LOGGED_OUT + FB_LOGIN)
        self.log.rename(self.log.with_name("agent.log.1"))
        self.log.write_text(REFUSED + FB_CRON, encoding="utf-8")
        out = self.run_once()
        self.assertIn("登录失效，1 次", out)
        self.assertIn("网络或代理断了，1 次", out)

    def test_truncated_log_is_read_from_start(self):
        self.append(self.log, NOISE * 50)
        self.run_once()
        self.log.write_text(REFUSED + FB_CRON, encoding="utf-8")
        self.assertIn("网络或代理断了", self.run_once())

    def test_agumon_and_other_reasons(self):
        self.run_once()
        fail = ("2026-12-18 18:15:01,000 WARNING [cron_ab12_x] agent.conversation_loop: API call failed (attempt 3/3) "
                "error_type=WeirdError summary=something odd happened\n")
        fb = ("2026-12-18 18:15:02,000 INFO [cron_ab12_x] agent.chat_completion_helpers: Fallback activated: "
              "gpt-6.2-sol → deepseek-flash (deepseek)\n")
        self.append(self.agu, fail + fb)
        out = self.run_once()
        self.assertIn("亚古兽从 gpt-6.2-sol 退到备用模型 deepseek-flash：其他错误，1 次", out)
        self.assertIn("something odd happened", out)
        self.assertIn("定时任务「ab12」", out)

    def test_dry_run_keeps_state(self):
        self.run_once()
        before = self.state()
        self.append(self.log, LOGGED_OUT + FB_LOGIN)
        self.assertIn("登录失效", self.run_once("--dry-run"))
        self.assertEqual(self.state(), before)

    def test_replay_does_not_touch_state(self):
        self.append(self.log, LOGGED_OUT + FB_LOGIN + REFUSED + FB_CRON)
        out = self.run_once("--replay-since", "2026-12-10 00:00")
        self.assertIn("网络或代理断了", out)
        self.assertNotIn("登录失效", out)
        self.assertFalse(fa.STATE.exists())

    def test_half_written_line_waits_for_newline(self):
        self.run_once()
        self.append(self.log, LOGGED_OUT + FB_LOGIN[:60])
        self.assertEqual(self.run_once(), "")
        self.append(self.log, FB_LOGIN[60:])
        self.assertIn("登录失效，1 次", self.run_once())
        self.assertEqual(self.run_once(), "")

    def test_billing_fallback_is_reported_as_quota(self):
        self.run_once()
        line = ("2026-12-19 09:00:01,000 WARNING [20261219_090000_aaaaaa] agent.chat_completion_helpers: Profile default: "
                "claude-opus-5-5[1m] via claude-subscription-directsdk-experimental refused for billing/credits — "
                "using fallback deepseek-flash via deepseek. Top up credits, or run `hermes model` to pick a model.\n")
        self.append(self.log, line)
        out = self.run_once()
        self.assertIn("猛鬼兽从 claude-opus-5-5[1m] 退到备用模型 deepseek-flash：额度或限流，1 次", out)

    def test_double_rotation_reads_both_backups_in_order(self):
        self.run_once()
        self.append(self.log, LOGGED_OUT + FB_LOGIN)
        self.log.rename(self.log.with_name("agent.log.1"))
        self.log.write_text(REFUSED + FB_CRON, encoding="utf-8")
        self.log.with_name("agent.log.1").rename(self.log.with_name("agent.log.2"))
        self.log.rename(self.log.with_name("agent.log.1"))
        self.log.write_text(NOISE, encoding="utf-8")
        out = self.run_once()
        self.assertIn("登录失效，1 次", out)
        self.assertIn("网络或代理断了，1 次", out)
        self.assertEqual(self.run_once(), "")

    def test_old_file_without_final_newline_does_not_glue(self):
        self.run_once()
        self.append(self.log, "2026-12-14 09:00:00,000 INFO run_agent: last line without newline")
        self.log.rename(self.log.with_name("agent.log.1"))
        self.log.write_text(REFUSED + FB_CRON, encoding="utf-8")
        self.assertIn("网络或代理断了，1 次", self.run_once())

    def test_position_without_inode_does_not_replay_history(self):
        self.append(self.log, LOGGED_OUT + FB_LOGIN)
        fa.STATE.write_text(json.dumps({"logs": {"猛鬼兽": {"offset": 0}, "亚古兽": {"inode": "x", "offset": 1}}}),
                            encoding="utf-8")
        self.assertEqual(self.run_once(), "")
        self.assertEqual(self.state()["logs"]["猛鬼兽"]["offset"], self.log.stat().st_size)

    def test_failure_from_other_model_or_long_ago_is_not_the_cause(self):
        self.run_once()
        other = REFUSED.replace("model=claude-opus-5-5[1m]", "model=deepseek-flash")
        self.append(self.log, other + FB_CRON)
        self.assertIn("其他错误", self.run_once())
        old = REFUSED.replace("2026-12-14 10:00:25", "2026-12-14 09:30:25")
        self.append(self.log, old + FB_CRON)
        self.assertIn("其他错误", self.run_once())

    def test_stalled_stream_is_not_called_network(self):
        self.run_once()
        fail = ("2026-11-16 14:46:36,991 WARNING [s1] agent.conversation_loop: API call failed (attempt 3/3) "
                "error_type=TimeoutError thread=T provider=openai-codex base_url=b model=gpt-6.2-sol "
                "summary=Codex stream produced no parsed stream event within 307s (TTFB threshold: 300s)\n")
        fb = ("2026-11-16 14:46:40,000 INFO [s1] agent.chat_completion_helpers: Fallback activated: "
              "gpt-6.2-sol → deepseek-flash (deepseek)\n")
        self.append(self.agu, fail + fb)
        out = self.run_once()
        self.assertIn("模型长时间没输出", out)
        self.assertNotIn("闪电猫", out)

    def test_bad_inputs_never_exit_nonzero_and_report_once_a_day(self):
        (self.home / "cron/jobs.json").write_text('{"jobs": null}', encoding="utf-8")
        self.set_auth(None)
        self.run_once()
        self.append(self.log, LOGGED_OUT + FB_LOGIN)
        self.assertIn("登录失效", self.run_once())
        with mock.patch.object(fa, "find_fallbacks", side_effect=RuntimeError("boom")):
            self.append(self.log, NOISE)
            first = self.run_once()
            self.assertIn("回退提醒脚本自己出错了（猛鬼兽：RuntimeError: boom", first)
            self.append(self.log, NOISE)
            self.assertEqual(self.run_once(), "")
        self.assertEqual(self.state()["auth_error"], "ValueError")

    def test_one_bot_failing_does_not_swallow_the_other(self):
        self.run_once()
        self.append(self.log, LOGGED_OUT + FB_LOGIN)
        real = fa.new_text

        def flaky(log, pos):
            if "agumon" in str(log):
                raise FileNotFoundError("rotating")
            return real(log, pos)
        with mock.patch.object(fa, "new_text", side_effect=flaky):
            out = self.run_once()
        self.assertIn("登录失效，1 次", out)
        self.assertIn("亚古兽：FileNotFoundError", out)
        with mock.patch.object(fa, "render", side_effect=RuntimeError("x")):
            self.append(self.log, LOGGED_OUT + FB_LOGIN)
            self.run_once()
        self.assertIn("登录失效，1 次", self.run_once())

    def test_bad_proxy_port_falls_back_to_default(self):
        os.environ["DT_FALLBACK_PROXY"] = "http://127.0.0.1:abc"
        self.assertEqual(fa.proxy(), ("127.0.0.1", 8086))

    def test_many_entries_are_capped(self):
        self.run_once()
        self.append(self.log, (LOGGED_OUT + FB_LOGIN) * 8)
        out = self.run_once()
        self.assertIn("登录失效，8 次", out)
        self.assertIn("另有 3 次更早的", out)


class AuthTest(Base):
    def test_expiring_soon_reminds_once_per_day(self):
        self.set_auth({"loggedIn": True, "loginExpiresAt": "2026-12-20T02:00:00.000Z"})
        out = self.run_once()
        self.assertIn("12-20 10:00 到期", out)
        self.assertIn("claude auth login", out)
        os.environ["DT_NOW"] = "2026-12-18T12:00:00"
        self.assertEqual(self.run_once(), "")
        os.environ["DT_NOW"] = "2026-12-19T09:00:00"
        self.assertIn("到期", self.run_once())

    def test_checks_at_most_hourly(self):
        self.run_once()
        self.set_auth({"loggedIn": False})
        os.environ["DT_NOW"] = "2026-12-18T10:30:00"
        self.assertEqual(self.run_once(), "")
        os.environ["DT_NOW"] = "2026-12-18T11:01:00"
        self.assertIn("没登录", self.run_once())

    def test_far_expiry_is_silent(self):
        self.assertEqual(self.run_once(), "")
        self.assertNotIn("auth_reminded_on", self.state())

    def test_corrupt_check_time_does_not_crash(self):
        fa.STATE.write_text(json.dumps({"auth_checked_at": "坏的", "logs": []}), encoding="utf-8")
        self.assertEqual(self.run_once(), "")

    def test_status_failure_is_silent_but_recorded(self):
        self.fake.write_text("#!/bin/sh\necho not json\nexit 1\n", encoding="utf-8")
        self.assertEqual(self.run_once(), "")
        self.assertEqual(self.state()["auth_error"], "JSONDecodeError")


if __name__ == "__main__":
    unittest.main()
