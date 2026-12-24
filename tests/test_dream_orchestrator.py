"""Tests for dream orchestrator (Stage 2 Task 4).

These tests assert the *plan-shaped* contract for Task 4.
"""

from __future__ import annotations

import json
import os
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from paulsha_hippo.dream import orchestrator
from paulsha_hippo.ledger import dream


@contextmanager
def _global_disable_rules_override(rule_ids):
    """模擬使用者 policy.override.yaml 的全域 disable_rules 生效（Codex 複驗情境）。"""
    with TemporaryDirectory() as tmp:
        config_dir = Path(tmp) / ".config" / "paulshaclaw"
        config_dir.mkdir(parents=True)
        (config_dir / "policy.override.yaml").write_text(
            json.dumps({"disable_rules": list(rule_ids)}), encoding="utf-8"
        )
        with mock.patch.dict(
            os.environ, {"HOME": str(tmp), "PSC_CONFIG_ROOT": str(config_dir)}
        ):
            yield


class TestDreamOrchestrator(unittest.TestCase):
    def test_runs_passes_in_order_and_persists_ok(self):
        calls: list[str] = []

        def atomize_fn():
            calls.append("a")
            return {"summary": {"skipped": 0}, "warnings": []}

        def janitor_fn():
            calls.append("j")
            return {"summary": {"skipped": 0}, "warnings": []}

        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            orchestrator.run_dream(
                root,
                atomize_fn=atomize_fn,
                janitor_fn=janitor_fn,
                now="2026-06-02T00:00:00Z",
                config_hash="cfg",
            )

            self.assertEqual(calls, ["a", "j"])
            record = dream.last_run(root)
            self.assertIsNotNone(record)
            self.assertEqual(record["run_id"], "dream-2026-06-02T00:00:00Z")
            self.assertEqual(record["passes"]["atomize"], {"skipped": 0})
            self.assertEqual(record["passes"]["janitor"], {"skipped": 0})
            self.assertEqual(record["status"], "ok")

    def test_janitor_runs_even_if_atomize_raises(self):
        calls: list[str] = []

        def atomize_fn():
            calls.append("a")
            raise RuntimeError("boom")

        def janitor_fn():
            calls.append("j")
            return {"summary": {"skipped": 0}, "warnings": []}

        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            orchestrator.run_dream(
                root,
                atomize_fn=atomize_fn,
                janitor_fn=janitor_fn,
                now="2026-06-02T00:00:00Z",
                config_hash="cfg",
            )

            self.assertEqual(calls, ["a", "j"])
            record = dream.last_run(root)
            self.assertEqual(
                record["passes"]["atomize"],
                {"error": "RuntimeError", "error_message": "boom", "errno": None},
            )
            self.assertEqual(record["errors"], ["atomize:RuntimeError"])

    def test_warnings_produce_partial(self):
        def atomize_fn():
            return {"summary": {"skipped": 0}, "warnings": ["warn"]}

        def janitor_fn():
            return {"summary": {"skipped": 0}, "warnings": []}

        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            orchestrator.run_dream(
                root,
                atomize_fn=atomize_fn,
                janitor_fn=janitor_fn,
                now="2026-06-02T00:00:00Z",
                config_hash="cfg",
            )

            self.assertEqual(dream.last_run(root)["status"], "partial")

    def test_already_processed_skips_alone_stay_ok(self):
        """已處理過的文件每輪都會再被略過，不得讓 dream 永久 partial；多一筆其他警告才算。"""
        for extra, expected in ((0, "ok"), (1, "partial")):
            with self.subTest(extra=extra), TemporaryDirectory() as tmpdir:
                warnings = ["already processed"] * 2 + ["real problem"] * extra
                record = orchestrator.run_dream(
                    Path(tmpdir),
                    atomize_fn=lambda: {
                        "summary": {"skipped": len(warnings), "skipped_already_processed": 2},
                        "warnings": warnings,
                    },
                    janitor_fn=lambda: {"warnings": []},
                    now="2026-12-24T00:00:00Z",
                )
                self.assertEqual(record["status"], expected)
                self.assertEqual(record["passes"]["atomize"]["warnings_total"], len(warnings))

    def test_pass_warnings_are_recorded_in_dream_record(self):
        warning_text = "claude:s1: llm promote failed: x; session claude:s1 left in split"

        def atomize_fn():
            return {"summary": {"skipped": 1}, "warnings": [warning_text]}

        def janitor_fn():
            return {"summary": {"skipped": 0}, "warnings": []}

        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            orchestrator.run_dream(
                root,
                atomize_fn=atomize_fn,
                janitor_fn=janitor_fn,
                now="2026-07-02T00:00:00Z",
                config_hash="cfg",
            )

            record = dream.last_run(root)
            self.assertEqual(record["status"], "partial")
            atomize = record["passes"]["atomize"]
            self.assertEqual(atomize["warnings"], [warning_text])
            self.assertEqual(atomize["warnings_total"], 1)
            self.assertEqual(record["passes"]["janitor"], {"skipped": 0})

    def test_pass_warnings_overflow_truncated_but_counted(self):
        all_warnings = [f"w{i}" for i in range(45)]

        def atomize_fn():
            return {"summary": {"skipped": 45}, "warnings": list(all_warnings)}

        def janitor_fn():
            return {"summary": {"skipped": 0}, "warnings": []}

        with TemporaryDirectory() as tmpdir:
            record = orchestrator.run_dream(
                Path(tmpdir),
                atomize_fn=atomize_fn,
                janitor_fn=janitor_fn,
                now="2026-07-02T00:00:00Z",
                config_hash="cfg",
            )

            atomize = record["passes"]["atomize"]
            self.assertEqual(atomize["warnings"], all_warnings[:10])
            self.assertEqual(atomize["warnings_total"], 45)

    def test_long_warning_strings_are_truncated(self):
        def atomize_fn():
            return {"summary": {"skipped": 1}, "warnings": ["x" * 2000]}

        def janitor_fn():
            return {"summary": {"skipped": 0}, "warnings": []}

        with TemporaryDirectory() as tmpdir:
            record = orchestrator.run_dream(
                Path(tmpdir),
                atomize_fn=atomize_fn,
                janitor_fn=janitor_fn,
                now="2026-07-02T00:00:00Z",
                config_hash="cfg",
            )

            self.assertEqual(record["passes"]["atomize"]["warnings"], ["x" * 500])

    def test_summary_dict_is_not_mutated_by_warning_recording(self):
        source_summary = {"skipped": 1}

        def atomize_fn():
            return {"summary": source_summary, "warnings": ["warn"]}

        def janitor_fn():
            return {"summary": {"skipped": 0}, "warnings": []}

        with TemporaryDirectory() as tmpdir:
            orchestrator.run_dream(
                Path(tmpdir),
                atomize_fn=atomize_fn,
                janitor_fn=janitor_fn,
                now="2026-07-02T00:00:00Z",
                config_hash="cfg",
            )

            self.assertNotIn("warnings", source_summary)
            self.assertNotIn("warnings_total", source_summary)

    def test_failure_record_keeps_bounded_error_message_and_errno(self):
        def atomize_fn():
            raise OSError(36, "File name too long: " + "x" * 600)

        def janitor_fn():
            return {"summary": {"skipped": 0}, "warnings": []}

        with TemporaryDirectory() as tmpdir:
            record = orchestrator.run_dream(
                Path(tmpdir),
                atomize_fn=atomize_fn,
                janitor_fn=janitor_fn,
                now="2026-07-10T00:00:00Z",
                config_hash="cfg",
            )

            atomize = record["passes"]["atomize"]
            self.assertEqual(atomize["error"], "OSError")
            self.assertEqual(atomize["errno"], 36)
            self.assertIn("File name too long", atomize["error_message"])
            self.assertLessEqual(len(atomize["error_message"]), 500)
            self.assertEqual(record["errors"], ["atomize:OSError"])

    def test_errno_extracted_from_cause_chain(self):
        def atomize_fn():
            try:
                raise OSError(2, "No such file or directory")
            except OSError as exc:
                raise RuntimeError("wrapper") from exc

        def janitor_fn():
            return {"summary": {"skipped": 0}, "warnings": []}

        with TemporaryDirectory() as tmpdir:
            record = orchestrator.run_dream(
                Path(tmpdir),
                atomize_fn=atomize_fn,
                janitor_fn=janitor_fn,
                now="2026-07-10T00:00:00Z",
                config_hash="cfg",
            )

            atomize = record["passes"]["atomize"]
            self.assertEqual(atomize["error"], "RuntimeError")
            self.assertEqual(atomize["errno"], 2)

    def test_dry_run_writes_no_ledger(self):
        def atomize_fn():
            return {"summary": {"skipped": 0}, "warnings": []}

        def janitor_fn():
            return {"summary": {"skipped": 0}, "warnings": []}

        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            orchestrator.run_dream(
                root,
                atomize_fn=atomize_fn,
                janitor_fn=janitor_fn,
                now="2026-06-02T00:00:00Z",
                config_hash="cfg",
                dry_run=True,
            )

            self.assertIsNone(dream.last_run(root))

    def test_moc_warnings_produce_partial(self):
        def atomize_fn():
            return {"summary": {"skipped": 0}, "warnings": []}

        def janitor_fn():
            return {"summary": {"skipped": 0}, "warnings": []}

        def moc_fn():
            return {"indexed": True, "renamed": True, "warnings": ["moc warn"]}

        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            record = orchestrator.run_dream(
                root, atomize_fn=atomize_fn, janitor_fn=janitor_fn,
                moc_fn=moc_fn, now="2026-06-02T00:00:00Z", config_hash="cfg")

            self.assertEqual(record["status"], "partial")
            self.assertIn("indexed", record["passes"]["moc"])

    def test_followups_pass_runs_between_janitor_and_moc_and_is_optional(self):
        calls: list[str] = []
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            res = orchestrator.run_dream(
                root, atomize_fn=lambda: (calls.append("a") or {}), janitor_fn=lambda: (calls.append("j") or {}),
                followups_fn=lambda: (calls.append("f") or {"summary": {"checked": 0}, "warnings": []}),
                moc_fn=lambda: (calls.append("m") or {}), now="2026-08-25T00:00:00Z")
            self.assertEqual(calls, ["a", "j", "f", "m"])
            self.assertEqual(res["status"], "ok")
            self.assertIn("followups", res["passes"])
            res2 = orchestrator.run_dream(root, atomize_fn=lambda: {}, janitor_fn=lambda: {}, now="2026-08-25T00:00:01Z")
            self.assertNotIn("followups", res2["passes"])

    def test_global_disable_rules_override_cannot_weaken_dream_ledger(self):
        """Codex 複驗 blocking：override 全域 disable_rules 停用規則後，dream ledger
        的 error_message／warnings 強制 scrub 不得弱化——credential 原文不得落
        dream.jsonl。"""
        secret_err = "ghp_" + "A1b2C3d4" * 5
        secret_warn = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJlLXBhcnQ"

        def atomize_fn():
            raise RuntimeError(f"HTTP 401: token {secret_err} rejected")

        def janitor_fn():
            return {"summary": {"skipped": 0},
                    "warnings": [f"jwt observed: {secret_warn}"]}

        with _global_disable_rules_override(["github_pat", "jwt"]):
            with TemporaryDirectory() as tmpdir:
                root = Path(tmpdir)
                orchestrator.run_dream(
                    root, atomize_fn=atomize_fn, janitor_fn=janitor_fn,
                    now="2026-07-10T00:00:00Z", config_hash="cfg",
                )

                blob = dream.dream_path(root).read_text(encoding="utf-8")
                self.assertNotIn(secret_err, blob)
                self.assertNotIn(secret_warn, blob)
                self.assertIn("REDACTED", blob)


if __name__ == "__main__":
    unittest.main()
