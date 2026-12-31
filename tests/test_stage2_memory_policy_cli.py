from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


REPO_ROOT = Path(__file__).resolve().parents[1]
TEMP_ROOT = Path(__file__).resolve().parent
SECRET = "ghp_1234567890abcdefghijklmnopqrstuv"


def temporary_directory():
    return TemporaryDirectory(dir=TEMP_ROOT)


class MemoryPolicyCliTests(unittest.TestCase):
    def run_memory(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "paulsha_hippo", *args],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
            env=env,
        )

    def fake_gitleaks_env(
        self,
        root: Path,
        *,
        report: list[object] | None = None,
        exit_code: int = 0,
        report_mode: str = "json",
        stdout: str = "",
    ) -> dict[str, str]:
        # report_mode: "json" 寫入 report；"missing" 不寫報告檔；"empty" 寫出空檔。
        script = root / "gitleaks"
        script.write_text(
            "\n".join(
                [
                    "#!/usr/bin/env python3",
                    "import json",
                    "import os",
                    "import sys",
                    "",
                    "args = sys.argv[1:]",
                    'report_path = args[args.index("--report-path") + 1]',
                    'mode = os.environ.get("PSC_TEST_GITLEAKS_REPORT_MODE", "json")',
                    'if mode == "json":',
                    '    payload = json.loads(os.environ.get("PSC_TEST_GITLEAKS_REPORT", "[]"))',
                    '    with open(report_path, "w", encoding="utf-8") as handle:',
                    "        json.dump(payload, handle)",
                    'elif mode == "empty":',
                    '    open(report_path, "w", encoding="utf-8").close()',
                    'sys.stdout.write(os.environ.get("PSC_TEST_GITLEAKS_STDOUT", ""))',
                    'sys.exit(int(os.environ.get("PSC_TEST_GITLEAKS_EXIT", "0")))',
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        env = os.environ.copy()
        env["PSC_CONFIG_ROOT"] = str(root)  # 不讀這台機器真正的 policy.override.yaml
        env["PATH"] = f"{root}:{env.get('PATH', '')}"
        env["PSC_TEST_GITLEAKS_REPORT"] = json.dumps(report or [])
        env["PSC_TEST_GITLEAKS_REPORT_MODE"] = report_mode
        env["PSC_TEST_GITLEAKS_STDOUT"] = stdout
        env["PSC_TEST_GITLEAKS_EXIT"] = str(exit_code)
        return env

    def test_dry_run_policy_prints_safe_json_without_writing_artifact(self):
        with temporary_directory() as tmp:
            root = Path(tmp)
            payload = root / "payload.txt"
            inbox = root / "inbox.md"
            original_line = f"token={SECRET}"
            payload.write_text(f"safe line\n{original_line}\n", encoding="utf-8")
            env = self.fake_gitleaks_env(root)

            completed = self.run_memory(
                "dry-run-policy",
                "s1",
                "--payload-file",
                str(payload),
                "--project",
                "paulshaclaw",
                env=env,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            summary = json.loads(completed.stdout)
            self.assertEqual(summary["boundary"], "raw_to_distilled")
            self.assertEqual(summary["classification_level"], "private")
            self.assertEqual(summary["policy_version"], "0.1.0")
            self.assertIn("effective_policy_hash", summary)
            self.assertEqual(summary["hits"][0]["rule_id"], "github_pat")
            self.assertEqual(summary["hits"][0]["detector"], "regex")
            self.assertEqual(summary["hits"][0]["line_no"], 2)
            self.assertEqual(summary["hits"][0]["action"], "redact")
            self.assertEqual(summary["hits"][0]["boundary"], "raw_to_distilled")
            self.assertFalse(inbox.exists())
            self.assertEqual(list(root.glob("*.policy-audit.jsonl")), [])
            self.assertNotIn(SECRET, completed.stdout)
            self.assertNotIn(original_line, completed.stdout)

    def test_dry_run_policy_reports_skipped_override_entries(self):
        with temporary_directory() as tmp:
            root = Path(tmp)
            payload = root / "payload.txt"
            override = root / "policy.override.yaml"
            payload.write_text(f"token={SECRET}\n", encoding="utf-8")
            override.write_text(
                json.dumps({"disable_rules_for_session": {"s1": ["github_pat"]}}),
                encoding="utf-8",
            )
            env = self.fake_gitleaks_env(root)

            completed = self.run_memory(
                "dry-run-policy",
                "s1",
                "--payload-file",
                str(payload),
                "--project",
                "paulshaclaw",
                "--override",
                str(override),
                env=env,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            summary = json.loads(completed.stdout)
            self.assertEqual(summary["hits"], [])
            self.assertEqual(summary["classification_level"], "public")
            skipped = summary["skipped_overrides"]
            self.assertEqual(skipped[0]["rule_id"], "github_pat")
            self.assertEqual(skipped[0]["detector"], "regex")
            self.assertEqual(skipped[0]["line_no"], 1)
            self.assertEqual(skipped[0]["action"], "skipped")
            self.assertEqual(skipped[0]["boundary"], "raw_to_distilled")
            self.assertNotIn(SECRET, completed.stdout)

    def test_dry_run_policy_reports_override_path_only_when_override_is_loaded(self):
        with temporary_directory() as tmp:
            root = Path(tmp)
            payload = root / "payload.txt"
            payload.write_text("safe line\n", encoding="utf-8")
            config = root / ".config" / "paulshaclaw"
            config.mkdir(parents=True)
            default_override = config / "policy.override.yaml"
            explicit = root / "explicit.yaml"
            env = self.fake_gitleaks_env(root)
            env["PSC_CONFIG_ROOT"] = str(config)

            def override_path(*extra: str) -> object:
                completed = self.run_memory(
                    "dry-run-policy", "s1", "--payload-file", str(payload), *extra, env=env
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                return json.loads(completed.stdout)["override_path"]

            self.assertIsNone(override_path())
            self.assertIsNone(override_path("--override", str(explicit)))

            for path in (default_override, explicit):
                path.write_text(json.dumps({"disable_rules": ["jwt"]}), encoding="utf-8")

            self.assertEqual(override_path(), str(default_override))
            self.assertEqual(override_path("--override", str(explicit)), str(explicit))

    def test_dry_run_policy_reports_non_utf8_payload_cleanly(self):
        with temporary_directory() as tmp:
            root = Path(tmp)
            payload = root / "payload.txt"
            payload.write_bytes(b"\xff\xfe")
            env = self.fake_gitleaks_env(root)

            completed = self.run_memory(
                "dry-run-policy",
                "s1",
                "--payload-file",
                str(payload),
                "--project",
                "paulshaclaw",
                env=env,
            )

            self.assertNotEqual(completed.returncode, 0)
            self.assertEqual(completed.stdout, "")
            self.assertIn(str(payload), completed.stderr)
            self.assertIn("utf-8", completed.stderr.lower())
            self.assertNotIn("Traceback", completed.stderr)

    def test_replay_writes_redacted_frontmatter_artifact_and_summary(self):
        with temporary_directory() as tmp:
            root = Path(tmp)
            payload = root / "payload.txt"
            out = root / "inbox.md"
            payload.write_text(f"safe line\ntoken={SECRET}\n", encoding="utf-8")
            env = self.fake_gitleaks_env(root)

            completed = self.run_memory(
                "replay",
                "--session",
                "s1",
                "--payload-file",
                str(payload),
                "--project",
                "paulshaclaw",
                "--out",
                str(out),
                env=env,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            artifact = out.read_text(encoding="utf-8")
            self.assertTrue(artifact.startswith("---\n"))
            self.assertIn("classification_level: private", artifact)
            self.assertIn("classification_reason: redaction hits present", artifact)
            self.assertIn("classification_policy_hash:", artifact)
            self.assertIn("classification_source: default_rule", artifact)
            self.assertIn("safe line", artifact)
            self.assertIn("[REDACTED LINE: github_pat x1]", artifact)
            self.assertNotIn(SECRET, artifact)
            summary = json.loads(completed.stdout)
            self.assertEqual(summary["out"], str(out))
            self.assertEqual(summary["classification_level"], "private")
            self.assertEqual(summary["redaction_hits"], 1)
            self.assertEqual(summary["redaction_types"], ["github_pat"])
            self.assertIn("effective_policy_hash", summary)
            self.assertEqual(summary["policy_version"], "0.1.0")
            self.assertNotIn(SECRET, completed.stdout)

    def test_replay_quotes_frontmatter_values_that_need_yaml_escaping(self):
        with temporary_directory() as tmp:
            root = Path(tmp)
            payload = root / "payload.txt"
            out = root / "inbox.md"
            override = root / "policy.override.yaml"
            payload.write_text("safe line\n", encoding="utf-8")
            override.write_text(
                json.dumps(
                    {
                        "project_defaults": [
                            {
                                "project": "client",
                                "level": "private",
                                "reason": "needs: review # keep quoted",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            env = self.fake_gitleaks_env(root)

            completed = self.run_memory(
                "replay",
                "--session",
                "s1",
                "--payload-file",
                str(payload),
                "--project",
                "client",
                "--override",
                str(override),
                "--out",
                str(out),
                env=env,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            artifact = out.read_text(encoding="utf-8")
            self.assertRegex(artifact, r"classification_reason: [\"']needs: review # keep quoted[\"']")

    def test_replay_writes_safe_audit_log_for_redaction_hit(self):
        with temporary_directory() as tmp:
            root = Path(tmp)
            payload = root / "payload.txt"
            out = root / "inbox.md"
            audit = root / "inbox.policy-audit.jsonl"
            original_line = f"token={SECRET}"
            payload.write_text(f"safe line\n{original_line}\n", encoding="utf-8")
            env = self.fake_gitleaks_env(root)

            completed = self.run_memory(
                "replay",
                "--session",
                "s1",
                "--payload-file",
                str(payload),
                "--project",
                "paulshaclaw",
                "--out",
                str(out),
                env=env,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            records = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(records), 1)
            record = records[0]
            self.assertEqual(
                set(record),
                {
                    "action",
                    "boundary",
                    "component",
                    "detector",
                    "effective_policy_hash",
                    "line_no",
                    "policy_version",
                    "rule_id",
                    "session_ref",
                    "ts",
                },
            )
            self.assertEqual(record["boundary"], "raw_to_distilled")
            self.assertEqual(record["component"], "importer")
            self.assertEqual(record["session_ref"], "s1")
            self.assertEqual(record["rule_id"], "github_pat")
            self.assertEqual(record["detector"], "regex")
            self.assertEqual(record["line_no"], 2)
            self.assertEqual(record["action"], "redact")
            audit_text = audit.read_text(encoding="utf-8")
            self.assertNotIn(SECRET, audit_text)
            self.assertNotIn(original_line, audit_text)
            self.assertNotIn("safe line", audit_text)

    def test_replay_uses_gitleaks_path_for_gitleaks_only_hit(self):
        with temporary_directory() as tmp:
            root = Path(tmp)
            payload = root / "payload.txt"
            out = root / "inbox.md"
            payload.write_text("safe line\ngitleaks only marker\n", encoding="utf-8")
            env = self.fake_gitleaks_env(
                root,
                report=[{"RuleID": "gitleaks_custom", "StartLine": 2, "EndLine": 2}],
                exit_code=10,
            )

            completed = self.run_memory(
                "replay",
                "--session",
                "s1",
                "--payload-file",
                str(payload),
                "--project",
                "paulshaclaw",
                "--out",
                str(out),
                env=env,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            artifact = out.read_text(encoding="utf-8")
            self.assertIn("[REDACTED LINE: gitleaks_custom x1]", artifact)
            summary = json.loads(completed.stdout)
            self.assertEqual(summary["hits"][0]["rule_id"], "gitleaks_custom")
            self.assertEqual(summary["hits"][0]["detector"], "gitleaks")
            self.assertEqual(summary["hits"][0]["line_no"], 2)

    def assert_clean_policy_failure(self, completed, *, out: Path | None = None) -> str:
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(completed.stdout, "")
        self.assertNotIn("Traceback", completed.stderr)
        lines = completed.stderr.strip().splitlines()
        self.assertEqual(len(lines), 1, completed.stderr)
        self.assertTrue(lines[0].startswith("hippo: error: "), lines[0])
        if out is not None:
            self.assertFalse(out.exists())
        return lines[0]

    def run_policy_command(self, command: str, root: Path, payload: Path, env, *extra: str):
        out = root / "out.md"
        if command == "dry-run-policy":
            args = ["dry-run-policy", "s1"]
        else:
            args = ["replay", "--session", "s1", "--out", str(out)]
        args += ["--payload-file", str(payload), "--project", "paulshaclaw", *extra]
        return self.run_memory(*args, env=env), out

    def test_policy_failures_print_one_line_without_traceback_or_override_content(self):
        marker = "MARKER_" + "ZQ" + "7731"
        cases = {
            "yaml_syntax": f"append_regex_rules: [unclosed {marker}\n",
            "not_mapping": f"- {marker}\n- second\n",
            "unknown_field": json.dumps({f"unknown\n{marker}": marker}),
            "unsupported_detector": json.dumps(
                {"append_regex_rules": [{
                    "id": f"rule\n{marker}", "detector": marker, "severity": "high",
                    "action": "redact", "description": "d", "pattern": "x",
                }]}
            ),
            "rule_missing_field": json.dumps(
                {"append_regex_rules": [{"id": "custom_rule", "detector": "regex", "pattern": marker}]}
            ),
            "session_disable_is_list": json.dumps({"disable_rules_for_session": [marker]}),
        }
        for name, text in cases.items():
            for command in ("dry-run-policy", "replay"):
                with self.subTest(case=name, command=command), temporary_directory() as tmp:
                    root = Path(tmp)
                    payload = root / "payload.txt"
                    override = root / "policy.override.yaml"
                    payload.write_text("safe line\n", encoding="utf-8")
                    override.write_text(text, encoding="utf-8")
                    env = self.fake_gitleaks_env(root)

                    completed, out = self.run_policy_command(
                        command, root, payload, env, "--override", str(override)
                    )

                    line = self.assert_clean_policy_failure(
                        completed, out=out if command == "replay" else None
                    )
                    self.assertIn(str(override), line)
                    self.assertNotIn(marker, completed.stderr)

    def test_policy_failure_reports_non_utf8_override_cleanly(self):
        marker = "MARKER_" + "ZQ" + "7732"
        for command in ("dry-run-policy", "replay"):
            with self.subTest(command=command), temporary_directory() as tmp:
                root = Path(tmp)
                payload = root / "payload.txt"
                override = root / "policy.override.yaml"
                payload.write_text("safe line\n", encoding="utf-8")
                override.write_bytes(b"\xff\xfe" + marker.encode("ascii"))
                env = self.fake_gitleaks_env(root)

                completed, out = self.run_policy_command(
                    command, root, payload, env, "--override", str(override)
                )

                line = self.assert_clean_policy_failure(
                    completed, out=out if command == "replay" else None
                )
                self.assertIn(str(override), line)
                self.assertNotIn(marker, completed.stderr)

    def test_policy_failure_without_gitleaks_on_path_explains_install(self):
        for command in ("dry-run-policy", "replay"):
            with self.subTest(command=command), temporary_directory() as tmp:
                root = Path(tmp)
                payload = root / "payload.txt"
                payload.write_text("safe line\n", encoding="utf-8")
                env = os.environ.copy()
                env["PSC_CONFIG_ROOT"] = str(root)
                env["PATH"] = str(root)  # 空目錄：PATH 上沒有 gitleaks

                completed, out = self.run_policy_command(command, root, payload, env)

                line = self.assert_clean_policy_failure(
                    completed, out=out if command == "replay" else None
                )
                self.assertIn("gitleaks", line)
                self.assertIn("PATH", line)

    def test_policy_failure_with_malformed_gitleaks_report_is_clean(self):
        marker = "MARKER_" + "ZQ" + "7733"
        for start_line in (None, marker):
            for command in ("dry-run-policy", "replay"):
                with self.subTest(start_line=start_line, command=command), temporary_directory() as tmp:
                    root = Path(tmp)
                    payload = root / "payload.txt"
                    payload.write_text("safe line\n", encoding="utf-8")
                    env = self.fake_gitleaks_env(root, report=[{"StartLine": start_line}], exit_code=10)

                    completed, out = self.run_policy_command(command, root, payload, env)

                    line = self.assert_clean_policy_failure(
                        completed, out=out if command == "replay" else None
                    )
                    self.assertIn("gitleaks", line)
                    self.assertNotIn(marker, line)

    def test_policy_failure_with_gitleaks_unexpected_exit_code_reports_code(self):
        for command in ("dry-run-policy", "replay"):
            with self.subTest(command=command), temporary_directory() as tmp:
                root = Path(tmp)
                payload = root / "payload.txt"
                payload.write_text("safe line\n", encoding="utf-8")
                env = self.fake_gitleaks_env(root, exit_code=2)

                completed, out = self.run_policy_command(command, root, payload, env)

                line = self.assert_clean_policy_failure(
                    completed, out=out if command == "replay" else None
                )
                self.assertIn("exit code 2", line)
                self.assertIn("PATH", line)


    def test_gitleaks_stdout_report_is_used_when_report_file_is_missing(self):
        for command in ("dry-run-policy", "replay"):
            with self.subTest(command=command), temporary_directory() as tmp:
                root = Path(tmp)
                payload = root / "payload.txt"
                payload.write_text("safe line\ngitleaks only marker\n", encoding="utf-8")
                stdout_report = json.dumps([{"RuleID": "gitleaks_custom", "StartLine": 2}])
                env = self.fake_gitleaks_env(
                    root, exit_code=10, report_mode="missing", stdout=stdout_report
                )

                completed, out = self.run_policy_command(command, root, payload, env)

                self.assertEqual(completed.returncode, 0, completed.stderr)
                summary = json.loads(completed.stdout)
                self.assertEqual(summary["hits"][0]["rule_id"], "gitleaks_custom")
                self.assertEqual(summary["hits"][0]["line_no"], 2)

    def test_gitleaks_unusable_results_fail_cleanly_for_both_commands(self):
        marker = "MARKER_" + "ZQ" + "7734"
        hit = [{"RuleID": "gitleaks_custom", "StartLine": 2}]
        cases = {
            "exit10_report_missing": {"exit_code": 10, "report_mode": "missing"},
            "exit10_report_empty_file": {"exit_code": 10, "report_mode": "empty"},
            "exit10_report_empty_list": {"exit_code": 10, "report": []},
            "exit10_item_not_object": {"exit_code": 10, "report": [marker]},
            "exit10_missing_start_line": {"exit_code": 10, "report": [{"RuleID": marker}]},
            "exit1_with_findings": {"exit_code": 1, "report": hit},
            "exit1_without_report": {"exit_code": 1, "report_mode": "missing"},
            "exit0_report_missing": {"exit_code": 0, "report_mode": "missing"},
            "exit0_with_findings": {"exit_code": 0, "report": hit},
        }
        for name, options in cases.items():
            for command in ("dry-run-policy", "replay"):
                with self.subTest(case=name, command=command), temporary_directory() as tmp:
                    root = Path(tmp)
                    payload = root / "payload.txt"
                    payload.write_text("safe line\n", encoding="utf-8")
                    env = self.fake_gitleaks_env(root, **options)

                    completed, out = self.run_policy_command(command, root, payload, env)

                    self.assert_clean_policy_failure(
                        completed, out=out if command == "replay" else None
                    )
                    self.assertNotIn(marker, completed.stderr)


if __name__ == "__main__":
    unittest.main()
