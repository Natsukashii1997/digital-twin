"""巡视的回归只在隔离目录和假 gh 中执行。"""
import _isolation  # noqa: F401
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import merge_officer as mo
import merge_policy as mp
import test_merge_auto as auto
from test_merge_act import Fixture, OFFICER


class Patrol(Fixture, unittest.TestCase):
    sign = auto.Auto.sign
    rules_now = auto.Auto.rules_now
    book = auto.Auto.book
    gh_fails = auto.Auto.gh_fails

    def setUp(self):
        super().setUp()
        self.dir = self.tmp / "merge"
        self.sign()

    def status(self):
        return json.loads((self.shadow / "patrol.json").read_text())

    def test_gap_before_first_scan_is_audited_once(self):
        self.update_pr(state="MERGED", mergedAt="2026-11-07T01:31:00Z")
        self.scan()
        self.scan()
        self.assertEqual([(x["event"], x["pr"], x["tier"]) for x in self.book()], [("bypass", "5", "未判定")])
        self.assertNotIn("5", [x["pr"] for x in self.ledger()])
        self.assertEqual(self.status()["status"], "complete")
        self.assertFalse(any("-X" in a for a in self.calls()))

    def test_partial_failure_preserves_only_failed_repo_watermark(self):
        self.scan()
        before = self.status()["complete"]
        gh = self.fake / "gh"
        gh.write_text(gh.read_text().replace('if args[:2] == ["pr", "list"]:',
                      'if "merged" in args and "o/app" in args: sys.exit(1)\nif args[:2] == ["pr", "list"]:'))
        result = self.cli(OFFICER, "scan", env={"DT_NOW": "2026-11-07T10:30:00+08:00"})
        self.assertEqual(result.returncode, 1)
        after = self.status()
        self.assertEqual(after["status"], "partial")
        self.assertEqual(before["o/app"], after["complete"]["o/app"])
        self.assertNotEqual(before["o/other"], after["complete"]["o/other"])

    def test_existing_card_merge_is_not_bypass(self):
        self.scan()
        rows = self.ledger()
        for r in rows:
            if r["repo"] == "o/app":
                r["owner"] = "合并"
        with patch.object(mo, "SHADOW", self.shadow), patch.object(mo, "LEDGER", self.shadow / "agreement.csv"):
            mo.write_rows(rows)
        self.update_pr(state="MERGED", mergedAt="2026-11-07T01:31:00Z")
        self.scan()
        self.assertEqual(self.book(), [])

    def test_return_is_not_a_merge_receipt(self):
        self.scan()
        rows = self.ledger()
        for r in rows:
            if r["repo"] == "o/app":
                r["owner"] = "退回"
        with patch.object(mo, "SHADOW", self.shadow), patch.object(mo, "LEDGER", self.shadow / "agreement.csv"):
            mo.write_rows(rows)
        self.update_pr(state="MERGED", mergedAt="2026-11-07T01:31:00Z")
        self.scan()
        self.assertEqual([e["event"] for e in self.book()], ["bypass"])

    def test_unresolved_request_blocks_attribution_and_progress(self):
        auto.Auto.unsettled_pr(self, 7, "m-7", "2026-11-07T09:00:00+08:00", state="MERGED",
                               mergedAt="2026-11-07T01:31:00Z", mergeCommit={"oid": "c" * 40})
        self.gh_fails(view={"n": 20, "msg": "unexpected EOF"})
        self.scan()
        self.assertEqual([e["event"] for e in self.book()], ["intent"])
        self.assertNotIn("o/app", self.status()["complete"])
        self.gh_fails(view={"n": 0, "msg": ""})
        self.scan()
        self.assertEqual([e["event"] for e in self.book()], ["intent", "merged_unknown"])

    def test_missing_timestamp_can_be_rechecked_for_same_version(self):
        self.update_pr(state="MERGED")
        self.scan()
        self.assertEqual(self.status()["status"], "partial")
        self.update_pr(mergedAt="2026-11-07T01:31:00Z")
        self.scan()
        self.scan()
        self.assertEqual([e["event"] for e in self.book()], ["bypass_unknown", "bypass"])
        self.assertEqual(self.status()["status"], "complete")

    def test_silent_network_skip_is_recorded(self):
        with patch.dict(os.environ, self.env()), patch.object(mo, "SHADOW", self.shadow), \
                patch.object(mo.netwait, "guard", side_effect=SystemExit(0)), patch.object(mo, "gh_json") as gh:
            with self.assertRaises(SystemExit):
                mo.main(["scan"])
            gh.assert_not_called()
            self.assertEqual(self.status()["status"], "not_started")
            self.assertFalse(self.status()["complete"])


class ScanUnit(unittest.TestCase):
    def test_merge_during_listing_wins_over_stale_open(self):
        pr = dict(number=1, headRefOid="a" * 40)
        with patch.object(mo, "gh_json", side_effect=[[dict(pr, state="OPEN")],
                          [dict(pr, state="MERGED", mergedAt="2026-11-07T02:00:00Z")]]):
            opened, merged = mo._discover("o/app", mo.netwait.Budget(0), "2026-11-07T01:00:00Z")
            self.assertFalse(opened)
            self.assertEqual(len(merged), 1)

    def test_merged_cap_splits_window_and_overlaps_no_rows(self):
        def item(i):
            return dict(number=i, headRefOid=str(i) * 40, state="MERGED", mergedAt=f"2026-11-07T0{i}:00:00Z")
        with patch.object(mo, "OPEN_LIMIT", 2), patch.object(mo, "now", return_value="2026-11-07T03:00:00Z"), \
                patch.object(mo, "gh_json", side_effect=[[], [item(1), item(2)], [item(1)], [item(2)]]) as gh:
            _, merged = mo._discover("o/app", mo.netwait.Budget(0), "2026-11-07T00:00:00Z")
            self.assertEqual([p["number"] for p in merged], [1, 2])
            self.assertIn("..", gh.call_args_list[-1].args[0][-1])

    def test_no_notification_probe_when_already_sent(self):
        import merge_act as ma
        sent = {"repo": "o/app", "pr": "1", "head": "a" * 40}
        with patch.object(mo, "trusted_roster"), patch.object(mo, "coverage_gap", return_value=None), \
                patch.object(ma, "read_cards", return_value={"cards": [sent]}), patch.object(mo.netwait, "gate") as gate:
            self.assertEqual(ma.send_cards([{**sent, "head_sha": sent["head"]}], {}), [])
            gate.assert_not_called()

    def test_transient_only_and_bounded(self):
        budget = mo.netwait.Budget(5, 1, sleep=lambda _: None)
        with patch.object(mo, "gh_json", side_effect=[mo.GhError("unexpected EOF"), []]) as gh:
            self.assertEqual(mo.patrol_read(["pr", "list"], "读取", budget), [])
            self.assertEqual(gh.call_count, 2)
        for why, count in [("HTTP 403", 1), ("TLS handshake timeout", 3)]:
            with patch.object(mo, "gh_json", side_effect=mo.GhError(why)) as gh:
                with self.assertRaises(mo.GhError):
                    mo.patrol_read(["pr", "list"], "读取", budget)
                self.assertEqual(gh.call_count, count)

    def test_history_ignores_unrelated_pre_policy_schema(self):
        def commit(day):
            return {"sha": str(day) * 40, "commit": {"committer": {"date": "2026-11-0%dT00:00:00Z" % day}}}
        projects = {"projects": [{"github": "o/app", "category": "活跃"}]}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, DT_MERGE_DIR=tmp), \
                patch.object(mo, "roster_source", return_value=("o/app", "projects.json", "")), \
                patch.object(mo, "gh_json", return_value=[commit(4), commit(2), commit(1)]), \
                patch.object(mo, "roster_on_github", side_effect=lambda repo, path, sha:
                             json.dumps({"projects": [{}]} if sha.startswith("1") else projects)):
            timeline, why = mp.coverage_timeline({"act": {"owner": "o"}}, "2026-11-03T00:00:00Z")
            self.assertEqual(why, "")
            self.assertEqual(len(timeline), 2)

