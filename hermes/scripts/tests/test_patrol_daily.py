"""日报合并候选只依据当前版本和可回读的证据，不执行任何动作。"""
import _isolation  # noqa: F401
import datetime as dt
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import actions
import merge_act as ma
import merge_officer as mo
import pdaily_data as data
import pdaily_facts as facts
import pdaily_act as act

W = data.window(dt.date(2026, 12, 15))


class Daily(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        for mod, attr in ((act, "DAILY"), (actions, "SHADOW"), (mo, "SHADOW")):
            p = patch.object(mod, attr, self.folder)
            p.start()
            self.addCleanup(p.stop)
        self.p = dict(number=7, title="任务", state="OPEN", baseRefName="main", isDraft=False,
                      headRefOid="a" * 40, baseRefOid="b" * 40, mergeable="MERGEABLE", mergeStateStatus="CLEAN",
                      labels=[{"name": "needs-info"}], changedFiles=1, files=[{"path": "x.py"}],
                      isCrossRepository=False, headRepository={"name": "app"}, headRepositoryOwner={"login": "o"},
                      statusCheckRollup=[{"conclusion": "SUCCESS"}], body="Closes #1", createdAt="2026-11-01T00:00:00Z")

    def project(self, **kw):
        hub = data.GitHub(W)
        with patch.object(hub, "_run", return_value=[dict(self.p, **kw)]):
            prs = hub.open_prs("o/app")
        self.assertNotIn("body", prs[0])
        return dict(project_id="app", current_state={"open_prs": prs}, freshness={})

    def queue(self, *recs):
        notes = []
        return facts.merge_candidates(W, recs, notes), notes

    def test_fresh_and_same_head_label_change(self):
        (item,), _ = self.queue(self.project())
        self.assertIn("needs-info", str(item))
        self.assertFalse(self.queue(self.project(labels=[]))[0])
        self.assertFalse(self.queue(self.project(isDraft=True))[0])
        self.assertFalse(self.queue(self.project(mergeStateStatus="HAS_HOOKS"))[0])
        self.assertFalse(self.queue(self.project(body="Closes #1 先不送审、不合并"))[0])

    def test_conflict_goes_back_with_exception_trace(self):
        r = self.project(mergeable="CONFLICTING")
        self.assertFalse(self.queue(r)[0])
        risks = facts.risks(W, [r], [], {"actions": {}, "projects": {"errors": {}}})
        self.assertIn("原任务", str(risks))
        self.assertIn("冲突", str(risks))
        self.assertIn("needs-info", str(risks))

    def test_uncertain_pause_is_a_clue_and_cannot_hide_exception(self):
        self.assertTrue(self.queue(self.project(body="Closes #1，原来暂不合并，现已恢复"))[0])
        quoted = "Closes #1\n> 先不送审、不合并。\n现已恢复，请核准"
        self.assertTrue(self.queue(self.project(body=quoted))[0])
        for note in ("依赖已恢复，先不送审、不合并。", "先不送审、不合并。CI 已恢复，但仍待验收。"):
            self.assertFalse(self.queue(self.project(body="Closes #1 " + note))[0])
        self.assertTrue(self.queue(self.project(body="Closes #1 先不送审、不合并。现已恢复，请核准"))[0])
        r = self.project(body="Closes #1 先不送审、不合并")
        risks = facts.risks(W, [r], [], {"actions": {}, "projects": {"errors": {}}})
        self.assertIn("needs-info", str(risks))
        got, notes = self.queue(r)
        self.assertFalse(got)
        self.assertIn("暂缓", str(notes))
        self.assertIn("needs-info", str(notes))

    def test_formatted_status_notice_is_not_a_historical_quote(self):
        for note, blocked in (
            ("> **作者写，未送审**：先不送审、不合并。", "正文注明暂缓"),
            ("> **合并前还差一步（本期）**：清单尚未审。", "核对独立审查回执"),
            ("先不送审、不合并。尚未恢复送审。", "正文注明暂缓"),
            ("先不送审、不合并。现已恢复，请核准。", ""),
            ("> 先不送审、不合并。\n现已恢复，请核准。", ""),
        ):
            r = self.project(body="Closes #1\n\n" + note)
            self.assertEqual(r["current_state"]["open_prs"][0]["merge"]["blocked"], blocked, note)

    def test_corrupt_agreement_preserves_exceptions(self):
        (self.folder / "agreement.csv").write_bytes(b"\xff")
        got, notes = self.queue(self.project())
        self.assertIn("needs-info", str(got))
        self.assertIn("未核实", str(notes))

    def test_history_does_not_override_live_or_missing(self):
        old = {"action_id": "shadow:o/app#7@aaaaaaaaaaaa", "project_id": "app", "request": "旧判断",
               "verification": "旧证据", "ts": "2026-12-10", "follow_up": "常浩决定合不合并"}
        with patch.object(actions, "merge_officer", return_value=[(old, None)]):
            self.assertFalse(self.queue(self.project(headRefOid="d" * 40, labels=[]))[0])
            r = self.project()
            r["current_state"]["open_prs"] = None
            got, notes = self.queue(r)
            self.assertFalse(got)
            self.assertIn("未核实", str(notes))

    def test_same_head_new_evidence_after_return(self):
        # 从实际发卡缓存格式到日报，不向飞书发请求。
        path = self.folder / "cards.json"
        row = dict(repo="o/app", pr="7", head_sha=self.p["headRefOid"], tier="L1", suggestion="问常浩", title="任务")
        key = ("o/app", "7", row["head_sha"])
        (self.folder / "agreement.csv").write_text("repo,pr,head_sha,owner,owner_at\n" +
            ",".join(key) + ",退回,2026-12-14T10:00:00+08:00\n")
        self.assertTrue(self.queue(self.project())[0])    # 旧卡没有证据，不能压掉
        with patch.object(ma, "CARDS", path), patch.object(mo, "trusted_roster"), \
                patch.object(mo, "coverage_gap", return_value=None), patch.object(mo.netwait, "gate"), \
                patch.object(ma, "build_card"), patch.object(ma, "send", return_value="msg"), \
                patch.object(mo, "now", return_value="2026-12-14T09:00:00+08:00"):
            self.assertFalse(ma.send_cards([row], {key: mo.facts_of("o/app", self.p)}, "oc_test"))
        self.assertFalse(self.queue(self.project())[0])   # 完全相同
        with patch.object(mo, "load_rules", return_value=dict(mo.load_rules(), ask_labels=["needs-info", "ask"])):
            self.assertTrue(self.queue(self.project(labels=[{"name": "needs-info"}, {"name": "ask"}]))[0])
        self.assertTrue(self.queue(self.project(statusCheckRollup=[{"name": "new", "conclusion": "SUCCESS"}]))[0])

    def test_previous_delivery_two_days_ago_uses_actual_time(self):
        (c,), _ = self.queue(self.project())
        item = dict(sources=[c], keys=[act.cand_key(c)])
        clock = dt.datetime(2026, 12, 16, 8, tzinfo=data.TZ)
        for age, expected in [(47, False), (48, True), (49, True)]:
            rec = {"at": (clock - dt.timedelta(hours=age)).isoformat()}
            with patch.object(act, "now", return_value=clock), patch.object(act, "state_of", return_value={}), \
                    patch.object(act, "delivered", side_effect=lambda d: (d, rec) if d == "2026-12-13" else (None, None)), \
                    patch.object(act, "card_decisions", return_value=[item]):
                self.assertEqual(bool(self.queue(self.project())[0]), expected, age)

    @patch.object(act, "now", return_value=dt.datetime(2026, 12, 16, 8, tzinfo=data.TZ))
    def test_only_verified_delivery_deduplicates(self, clock):
        (item,), _ = self.queue(self.project())
        day = "2026-12-14"
        snap = {"day": day, "decisions": [{"keys": [act.cand_key(item)], "sources": [item]}]}
        text = json.dumps(snap, ensure_ascii=False, sort_keys=True)
        (self.folder / (day + ".decisions.sent.json")).write_text(text)
        f = self.folder / (day + ".delivery.json")
        rec = dict(stat_day=day, sent=True, at="2026-12-15T08:00:00+08:00", message_id="example", decisions_sha=hashlib.sha256(text.encode()).hexdigest())
        f.write_text(json.dumps(rec))
        self.assertTrue(self.queue(self.project())[0])
        f.write_text(json.dumps(dict(rec, read_back=True)))
        got, notes = self.queue(self.project())
        self.assertFalse(got)
        self.assertIn("未决", str(notes))
        self.assertTrue(self.queue(self.project(headRefOid="c" * 40))[0])
        self.assertTrue(self.queue(self.project(isCrossRepository=True))[0])
        with patch.object(act, "state_of", return_value={1: {"choice": "按推荐", "results": [{"result": "没办"}]}}):
            self.assertTrue(self.queue(self.project())[0])
        f.write_text(json.dumps(dict(rec, read_back=True, decisions_sha="invalid")))
        self.assertTrue(self.queue(self.project())[0])

    def test_patrol_records_quiet_gaps(self):
        p = self.folder / "patrol.jsonl"
        p.write_text(json.dumps({"at": W[0].isoformat(), "status": "not_started"}) + "\n")
        self.assertIn("未开始", str(facts.patrol_risks(W)))
