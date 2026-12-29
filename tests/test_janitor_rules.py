from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from paulsha_hippo.janitor import record_source
from paulsha_hippo.janitor import rules
from paulsha_hippo.janitor.config import JanitorConfig
from paulsha_hippo.janitor.record_source import KnowledgeRecord

CFG = JanitorConfig(schema_version="1", default_decay_age_days=90, by_artifact_kind={},
                    check_provenance_path=True, check_provenance_commit=False, decay_superseded=True)
CFG_COMMIT = JanitorConfig(schema_version="1", default_decay_age_days=90, by_artifact_kind={},
                           check_provenance_path=True, check_provenance_commit=True, decay_superseded=True)
HASH = "cfg-hash"
NOW = "2026-05-31T00:00:00Z"


def _rec(rid="sl-1", supersedes=(), source="claude:s1", captured="2026-01-01T00:00:00Z", path="docs/x.md"):
    return KnowledgeRecord(record_id=rid, supersedes=tuple(supersedes), source_key=source,
                           captured_at=captured, provenance={"repo": "r", "commit": "c", "path": path}, path=Path("/tmp/x.md"))


# default: path exists, so source_invalid never fires unless overridden
_PATH_OK = lambda rec: True


class DecayRuleTests(unittest.TestCase):
    def test_ttl_expired_decays(self):
        events = rules.plan_scan([_rec(captured="2020-01-01T00:00:00Z")], {}, {}, CFG, NOW, HASH,
                                 source_path_exists=_PATH_OK, project_last_opened={"": NOW})
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "decayed")
        self.assertEqual(events[0]["reason"], "ttl_expired")
        self.assertEqual(events[0]["ts"], NOW)

    def test_fresh_record_stays_active(self):
        events = rules.plan_scan([_rec(captured="2026-05-30T00:00:00Z")], {}, {}, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        self.assertEqual(events, [])

    def test_superseded_beats_ttl(self):
        # sl-1 is old (would TTL) AND superseded by sl-7 -> reason must be superseded
        recs = [_rec(rid="sl-1", captured="2020-01-01T00:00:00Z"),
                _rec(rid="sl-7", supersedes=("sl-1",), captured="2026-05-30T00:00:00Z")]
        events = rules.plan_scan(recs, {}, {}, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        decayed = [e for e in events if e["record_id"] == "sl-1"]
        self.assertEqual(decayed[0]["reason"], "superseded")
        self.assertEqual(decayed[0]["detail"]["superseded_by"], "sl-7")

    def test_source_invalid_when_path_missing(self):
        events = rules.plan_scan([_rec(captured="2026-05-30T00:00:00Z")], {}, {}, CFG, NOW, HASH,
                                 source_path_exists=lambda rec: False)
        self.assertEqual(events[0]["reason"], "source_invalid")

    def test_source_unknown_does_not_decay_source(self):
        # path unknown (None) -> fail-safe, no source_invalid; record is fresh -> stays active
        events = rules.plan_scan([_rec(captured="2026-05-30T00:00:00Z")], {}, {}, CFG, NOW, HASH,
                                 source_path_exists=lambda rec: None)
        self.assertEqual(events, [])

    def test_self_supersession_does_not_decay_record(self):
        rec = _rec(rid="sl-1", supersedes=("sl-1",), captured="2026-05-30T00:00:00Z")
        events = rules.plan_scan([rec], {}, {}, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        self.assertEqual(events, [])

    def test_already_decayed_record_not_redecayed(self):
        lc_state = {"sl-1": {"state": "decayed", "since_ts": "2026-04-01T00:00:00Z"}}
        events = rules.plan_scan([_rec(captured="2020-01-01T00:00:00Z")], {}, lc_state, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        self.assertEqual(events, [])  # decayed records only evaluate reactivation

    def test_decayed_event_carries_original_ref(self):
        events = rules.plan_scan([_rec(captured="2020-01-01T00:00:00Z")], {}, {}, CFG, NOW, HASH,
                                 source_path_exists=_PATH_OK, project_last_opened={"": NOW})
        self.assertEqual(events[0]["original_ref"]["slice_id"], "sl-1")
        self.assertEqual(events[0]["original_ref"]["source_key"], "claude:s1")


class ProvenanceCommitTests(unittest.TestCase):
    def test_dangling_commit_decays_when_enabled(self):
        ev = rules.plan_scan([_rec(captured="2026-05-30T00:00:00Z")], {}, {}, CFG_COMMIT, NOW, HASH,
                             source_path_exists=_PATH_OK, source_commit_exists=lambda r: False)
        self.assertEqual(ev[0]["reason"], "source_invalid"); self.assertEqual(ev[0]["detail"]["check"], "provenance_commit")

    def test_unknown_or_disabled_never_decays(self):
        self.assertEqual(rules.plan_scan([_rec(captured="2026-05-30T00:00:00Z")], {}, {}, CFG_COMMIT, NOW, HASH,
                                         source_path_exists=_PATH_OK, source_commit_exists=lambda r: None), [])
        self.assertEqual(rules.plan_scan([_rec(captured="2026-05-30T00:00:00Z")], {}, {}, CFG, NOW, HASH,
                                         source_path_exists=_PATH_OK, source_commit_exists=lambda r: False), [])


class ReactivationRuleTests(unittest.TestCase):
    def test_reimport_after_decay_reactivates(self):
        lc_state = {"sl-1": {"state": "decayed", "since_ts": "2026-03-01T00:00:00Z"}}
        import_index = {"claude:s1": [{"status": "updated", "recorded_at": "2026-04-01T00:00:00Z"}]}
        events = rules.plan_scan([_rec()], import_index, lc_state, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        self.assertEqual(events[0]["event_type"], "reactivation")
        self.assertEqual(events[0]["agent_ref"], "claude:s1")
        self.assertEqual(events[0]["detail"]["import_ts"], "2026-04-01T00:00:00Z")

    def test_reimport_does_not_restore_superseded_or_sourceless_notes(self):
        # 恢復後下一輪就會再淡出，中間還會被推薦出去。
        lc_state = {"sl-1": {"state": "decayed", "since_ts": "2026-03-01T00:00:00Z", "reason": "ttl_expired"}}
        import_index = {"claude:s1": [{"status": "updated", "recorded_at": "2026-04-01T00:00:00Z"}]}
        newer = _rec(rid="sl-7", supersedes=("sl-1",), source="claude:s7")
        for name, records, path_exists in (("superseded", [_rec(), newer], _PATH_OK),
                                           ("source_invalid", [_rec()], lambda record: False)):
            with self.subTest(name):
                events = rules.plan_scan(records, import_index, lc_state, CFG, NOW, HASH,
                                         source_path_exists=path_exists)
                self.assertEqual([e for e in events if e["event_type"] == "reactivation"], [])

    def test_reimport_before_decay_does_not_reactivate(self):
        lc_state = {"sl-1": {"state": "decayed", "since_ts": "2026-05-01T00:00:00Z"}}
        import_index = {"claude:s1": [{"status": "written", "recorded_at": "2026-01-01T00:00:00Z"}]}
        events = rules.plan_scan([_rec()], import_index, lc_state, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        self.assertEqual(events, [])

    def test_no_import_does_not_reactivate(self):
        lc_state = {"sl-1": {"state": "decayed", "since_ts": "2026-03-01T00:00:00Z"}}
        events = rules.plan_scan([_rec()], {}, lc_state, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        self.assertEqual(events, [])

    def test_same_instant_mixed_timestamp_formats_do_not_reactivate(self):
        lc_state = {"sl-1": {"state": "decayed", "since_ts": "2026-03-01T00:00:00.123456+00:00"}}
        import_index = {"claude:s1": [{"status": "updated", "recorded_at": "2026-03-01T00:00:00Z"}]}
        events = rules.plan_scan([_rec()], import_index, lc_state, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        self.assertEqual(events, [])

    def test_unknown_source_key_does_not_reactivate(self):
        lc_state = {"sl-1": {"state": "decayed", "since_ts": "2026-03-01T00:00:00Z"}}
        import_index = {"claude:_unknown": [{"status": "updated", "recorded_at": "2026-04-01T00:00:00Z"}]}
        events = rules.plan_scan([_rec(source="claude:_unknown")], import_index, lc_state, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        self.assertEqual(events, [])

    def test_anti_flap_reactivated_record_not_immediately_redecayed(self):
        # old captured_at, but reactivated yesterday -> TTL base = reactivation ts -> stays active
        lc_state = {"sl-1": {"state": "active", "since_ts": "2026-05-30T00:00:00Z"}}
        events = rules.plan_scan([_rec(captured="2020-01-01T00:00:00Z")], {}, lc_state, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        self.assertEqual(events, [])

    def test_malformed_import_index_does_not_crash_or_reactivate(self):
        lc_state = {"sl-1": {"state": "decayed", "since_ts": "2026-03-01T00:00:00Z"}}
        import_index = {"claude:s1": "not-a-list"}
        events = rules.plan_scan([_rec()], import_index, lc_state, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        self.assertEqual(events, [])


class DeterminismTests(unittest.TestCase):
    def test_same_inputs_same_plan(self):
        recs = [_rec(captured="2020-01-01T00:00:00Z")]
        a = rules.plan_scan(recs, {}, {}, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        b = rules.plan_scan(recs, {}, {}, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        self.assertEqual(a, b)

    def test_multiple_supersessions_are_input_order_independent(self):
        old = _rec(rid="sl-1", captured="2020-01-01T00:00:00Z")
        newer_a = _rec(rid="sl-7", supersedes=("sl-1",), captured="2026-05-30T00:00:00Z")
        newer_b = _rec(rid="sl-8", supersedes=("sl-1",), captured="2026-05-30T00:00:00Z")
        a = rules.plan_scan([newer_b, old, newer_a], {}, {}, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        b = rules.plan_scan([newer_a, old, newer_b], {}, {}, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        self.assertEqual(a, b)
        self.assertEqual(a[0]["detail"]["superseded_by"], "sl-7")

    def test_malformed_lifecycle_state_does_not_crash(self):
        events = rules.plan_scan([_rec(captured="2026-05-30T00:00:00Z")], {}, {"sl-1": "not-a-dict"}, CFG, NOW, HASH, source_path_exists=_PATH_OK)
        self.assertEqual(events, [])


def _lint_rec(rid="sl-1", title="真標題", project="paulshaclaw"):
    return KnowledgeRecord(
        record_id=rid,
        supersedes=(),
        source_key="claude:s1",
        captured_at="2026-06-01T00:00:00Z",
        provenance={"repo": "r", "commit": "c", "path": "docs/x.md"},
        path=Path("/tmp/x.md"),
        title=title,
        project=project,
    )


class LintRuleTests(unittest.TestCase):
    def test_untitled_title_is_flagged(self):
        findings = rules.plan_lint([_lint_rec(rid="sl-u1", title="untitled")])
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["rule"], "title-untitled")
        self.assertEqual(findings[0]["record_id"], "sl-u1")

    def test_remote_form_project_id_is_not_flagged(self):
        findings = rules.plan_lint([_lint_rec(rid="sl-r1", project="github.com/hamanpaul/testpilot")])
        self.assertEqual(findings, [])

    def test_clean_record_yields_no_findings(self):
        self.assertEqual(rules.plan_lint([_lint_rec()]), [])

    def test_remote_form_project_with_untitled_only_flags_title(self):
        findings = rules.plan_lint([_lint_rec(title="untitled", project="a/b")])
        self.assertEqual({finding["rule"] for finding in findings}, {"title-untitled"})

    def test_findings_are_deterministic_and_sorted(self):
        first = _lint_rec(rid="sl-2", title="untitled")
        second = _lint_rec(rid="sl-1", title="untitled")
        findings_a = rules.plan_lint([first, second])
        findings_b = rules.plan_lint([second, first])
        self.assertEqual(findings_a, findings_b)
        self.assertEqual([finding["record_id"] for finding in findings_a], ["sl-1", "sl-2"])


class LintFieldExtractionTests(unittest.TestCase):
    def test_iter_records_extracts_title_and_project(self):
        with TemporaryDirectory() as tmp:
            kroot = Path(tmp) / "knowledge"
            kroot.mkdir(parents=True)
            (kroot / "untitled--sl-1.md").write_text(
                "---\nmemory_layer: knowledge\nslice_id: sl-1\ntitle: untitled\n"
                "project: github.com/hamanpaul/testpilot\nsource_agent: claude\n"
                'source_session: s1\ncaptured_at: "2026-06-22T00:00:00Z"\n---\nbody\n',
                encoding="utf-8",
            )

            records, warnings = record_source.iter_records(kroot)

            self.assertEqual(warnings, [])
            self.assertEqual(records[0].title, "untitled")
            self.assertEqual(records[0].project, "github.com/hamanpaul/testpilot")

    def test_missing_fields_default_to_empty(self):
        record = _rec()
        self.assertEqual(record.title, "")
        self.assertEqual(record.project, "")
        self.assertEqual(rules.plan_lint([record]), [])


class ProjectClockRuleTests(unittest.TestCase):
    """到期日由專案最後一次開啟往前推算，不是由今天。"""

    TTL_DECAYED = {"sl-1": {"state": "decayed", "since_ts": "2026-05-01T00:00:00Z", "reason": "ttl_expired"}}

    def _scan(self, records, lc_state=None, **kwargs):
        return rules.plan_scan(records, {}, lc_state or {}, CFG, NOW, HASH,
                               source_path_exists=_PATH_OK, **kwargs)

    def test_notes_of_an_idle_project_do_not_expire(self):
        old = _rec(captured="2020-01-01T00:00:00Z")
        self.assertEqual(self._scan([old], project_last_opened={"": "2020-02-01T00:00:00Z"}), [])

    def test_note_expires_once_the_project_is_opened_past_the_threshold(self):
        old = _rec(captured="2020-01-01T00:00:00Z")
        events = self._scan([old], project_last_opened={"": "2020-06-01T00:00:00Z"})
        self.assertEqual([e["reason"] for e in events], ["ttl_expired"])
        self.assertEqual(events[0]["detail"]["project_last_opened"], "2020-06-01T00:00:00+00:00")

    def test_newest_note_counts_as_opening_the_project(self):
        # 別台電腦的 session 不在本機帳本，但它的筆記會同步過來。
        records = [_rec(rid="sl-1", captured="2020-01-01T00:00:00Z"),
                   _rec(rid="sl-2", captured="2020-06-01T00:00:00Z")]
        events = self._scan(records, project_last_opened={"": "2020-01-15T00:00:00Z"})
        self.assertEqual([e["record_id"] for e in events], ["sl-1"])

    def test_future_dates_do_not_count_as_opening_the_project(self):
        records = [_rec(rid="sl-1", captured="2026-05-01T00:00:00Z"),
                   _rec(rid="sl-2", captured="2099-01-01T00:00:00Z")]
        self.assertEqual(self._scan(records, project_last_opened={"": "2098-01-01T00:00:00Z"}), [])

    def test_ttl_decayed_note_returns_when_it_is_no_longer_expired(self):
        events = self._scan([_rec(captured="2026-04-01T00:00:00Z")], self.TTL_DECAYED, project_last_opened={})
        self.assertEqual([(e["event_type"], e["reason"]) for e in events],
                         [("reactivation", "ttl_reevaluated")])

    def test_ttl_decayed_note_stays_decayed_when_superseded_or_only_read(self):
        old = _rec(captured="2020-01-01T00:00:00Z")
        read = self._scan([old], self.TTL_DECAYED, project_last_opened={"": NOW},
                          last_read_map={"sl-1": "2026-05-30T00:00:00Z"})
        superseded = self._scan([_rec(captured="2026-04-01T00:00:00Z"),
                                 _rec(rid="sl-7", supersedes=("sl-1",), captured="2026-05-30T00:00:00Z")],
                                self.TTL_DECAYED, project_last_opened={})
        self.assertEqual((read, superseded), ([], []))

    def test_other_decay_reasons_are_not_reevaluated(self):
        lc = {"sl-1": {"state": "decayed", "since_ts": "2026-05-01T00:00:00Z", "reason": "superseded"}}
        self.assertEqual(self._scan([_rec(captured="2026-04-01T00:00:00Z")], lc, project_last_opened={}), [])

    def test_reevaluated_note_keeps_its_original_date(self):
        # 恢復不是新證據，不能讓筆記從恢復那天重新起算。
        lc = {"sl-1": {"state": "active", "since_ts": "2026-05-30T00:00:00Z", "reason": "ttl_reevaluated"}}
        events = self._scan([_rec(captured="2020-01-01T00:00:00Z")], lc, project_last_opened={"": NOW})
        self.assertEqual([e["reason"] for e in events], ["ttl_expired"])


class UsageRetentionRuleTests(unittest.TestCase):
    """v5 requirement #9: ttl_base = max(captured_at, active_since_ts, valid last_read_at)."""

    def test_ttl_base_prefers_last_read_at_over_captured_at(self):
        rec = _rec(captured="2020-01-01T00:00:00Z")
        base_dt, source = rules._ttl_base(rec, {}, last_read_at="2026-06-01T00:00:00Z")
        self.assertEqual(source, "last_read_at")
        self.assertEqual(base_dt.isoformat(), "2026-06-01T00:00:00+00:00")

    def test_ttl_base_ignores_stale_last_read_at(self):
        rec = _rec(captured="2026-05-01T00:00:00Z")
        base_dt, source = rules._ttl_base(rec, {}, last_read_at="2020-01-01T00:00:00Z")
        self.assertEqual(source, "captured_at")
        self.assertEqual(base_dt.isoformat(), "2026-05-01T00:00:00+00:00")

    def test_future_last_read_at_cannot_extend_ttl(self):
        events = rules.plan_scan(
            [_rec(captured="2020-01-01T00:00:00Z")],
            {},
            {},
            CFG,
            NOW,
            HASH,
            source_path_exists=_PATH_OK,
            last_read_map={"sl-1": "2027-01-01T00:00:00Z"},
            project_last_opened={"": NOW},
        )

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["reason"], "ttl_expired")
        self.assertEqual(events[0]["detail"]["source"], "captured_at")

    def test_recent_read_keeps_active_record_from_decaying(self):
        # captured_at is ancient, but a read three days ago (< 90d threshold)
        # extends the retention clock so the record must not decay.
        events = rules.plan_scan(
            [_rec(captured="2020-01-01T00:00:00Z")], {}, {}, CFG, NOW, HASH,
            source_path_exists=_PATH_OK, last_read_map={"sl-1": "2026-05-28T00:00:00Z"},
        )
        self.assertEqual(events, [])

    def test_ttl_expired_detail_records_ttl_base_and_source(self):
        events = rules.plan_scan(
            [_rec(captured="2020-01-01T00:00:00Z")], {}, {}, CFG, NOW, HASH,
            project_last_opened={"": NOW}, source_path_exists=_PATH_OK, last_read_map={"sl-1": "2020-06-01T00:00:00Z"},
        )
        self.assertEqual(len(events), 1)
        detail = events[0]["detail"]
        self.assertEqual(detail["source"], "last_read_at")
        self.assertEqual(detail["ttl_base"], "2020-06-01T00:00:00+00:00")

    def test_read_does_not_reactivate_a_decayed_record(self):
        # v5 requirement #9: a fresh last_read_at must never reactivate an
        # already-decayed slice; only a reimport or a ttl re-evaluation that ignores reads
        # may do that. plan_scan only consults last_read_map for active
        # records, so a decayed record stays decayed regardless of reads.
        lc_state = {"sl-1": {"state": "decayed", "since_ts": "2026-03-01T00:00:00Z"}}
        events = rules.plan_scan(
            [_rec()], {}, lc_state, CFG, NOW, HASH, source_path_exists=_PATH_OK,
            last_read_map={"sl-1": "2026-05-30T00:00:00Z"},
        )
        self.assertEqual(events, [])

    def test_superseded_still_wins_over_fresh_last_read_at(self):
        # Priority order (superseded > source_invalid > ttl) must not change
        # just because the record has a recent read.
        old = _rec(rid="sl-old", captured="2026-05-30T00:00:00Z")
        new = _rec(rid="sl-new", supersedes=("sl-old",), captured="2026-05-30T00:00:00Z", source="claude:s2")
        events = rules.plan_scan(
            [old, new], {}, {}, CFG, NOW, HASH, source_path_exists=_PATH_OK,
            last_read_map={"sl-old": "2026-05-30T00:00:00Z"},
        )
        decayed = [e for e in events if e["record_id"] == "sl-old"]
        self.assertEqual(len(decayed), 1)
        self.assertEqual(decayed[0]["reason"], "superseded")


if __name__ == "__main__":
    unittest.main()
