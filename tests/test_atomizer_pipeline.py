from __future__ import annotations

import hashlib
import json
import os
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from paulsha_hippo import requeue
from paulsha_hippo.atomizer import config as atomizer_config
from paulsha_hippo.atomizer import agent_exec
from paulsha_hippo.atomizer import llm_promoter, pipeline, slice_frontmatter
from paulsha_hippo.atomizer.agent_exec import FakeAgentClient
from paulsha_hippo.atomizer.promoter import Promoter
from paulsha_hippo.atomizer.splitter import Fragment
from paulsha_hippo.ledger import processing, relations
from paulsha_hippo.moc import frontmatter_io as fio

_RAW = """---
memory_layer: inbox
project: paulshaclaw
source_agent: claude
source_session: s1
source_artifact: research
captured_at: "2026-05-31T00:00:00Z"
provenance:
  repo: paulshaclaw
  commit: c
  path: docs/x.md
---
# Topic A
alpha body
# Topic B
beta body
"""


def _seed_raw(root: Path) -> Path:
    raw = root / "inbox" / "research" / "claude" / "2026-05-31" / "s1.md"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text(_RAW, encoding="utf-8")
    return raw


_RAW_S2 = """---
memory_layer: inbox
project: paulshaclaw
source_agent: claude
source_session: s2
source_artifact: research
captured_at: "2026-05-31T00:00:00Z"
provenance:
  repo: paulshaclaw
  commit: c
  path: docs/y.md
---
# Topic C
gamma body
# Topic D
delta body
"""


def _seed_raw_s2(root: Path) -> Path:
    raw = root / "inbox" / "research" / "claude" / "2026-05-31" / "s2.md"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text(_RAW_S2, encoding="utf-8")
    return raw


class FailingPromoter(Promoter):
    """Promoter that makes fragment_index==1 of s1 fail validation."""

    def __init__(self, fail_session: str = "s1", fail_index: int = 1):
        self.fail_session = fail_session
        self.fail_index = fail_index

    def promote(
        self, fragments: list[Fragment], config: atomizer_config.AtomizerConfig
    ) -> list[slice_frontmatter.Slice]:
        promoted = []
        for fragment in fragments:
            slice_ = slice_frontmatter.build(fragment, config)
            if (
                fragment.source_session == self.fail_session
                and fragment.fragment_index == self.fail_index
            ):
                bad_fm = dict(slice_.frontmatter)
                del bad_fm["memory_layer"]  # This will fail T4 validation
                slice_ = slice_frontmatter.Slice(
                    slice_id=slice_.slice_id,
                    frontmatter=bad_fm,
                    body=slice_.body,
                )
            promoted.append(slice_)
        return promoted


class BrokenReferencePromoter(Promoter):
    """Promoter that returns one valid slice and one slice without source refs."""

    def promote(
        self, fragments: list[Fragment], config: atomizer_config.AtomizerConfig
    ) -> list[slice_frontmatter.Slice]:
        good = slice_frontmatter.build(fragments[0], config)
        bad = slice_frontmatter.build(fragments[1], config)
        bad_frontmatter = dict(bad.frontmatter)
        bad_frontmatter.pop("fragment_ref", None)
        return [
            good,
            slice_frontmatter.Slice(
                slice_id=bad.slice_id,
                frontmatter=bad_frontmatter,
                body=bad.body,
            ),
        ]


class UnsupportedRelationPromoter(Promoter):
    """Promoter that injects an unsupported semantic relation."""

    def promote(
        self, fragments: list[Fragment], config: atomizer_config.AtomizerConfig
    ) -> list[slice_frontmatter.Slice]:
        base = slice_frontmatter.build(fragments[0], config)
        return [
            slice_frontmatter.Slice(
                slice_id=base.slice_id,
                frontmatter=dict(base.frontmatter),
                body=base.body,
                relations=({"type": "supersedes", "target_title": "x"},),
            )
        ]


class ExplodingPromoter(Promoter):
    """Promoter that raises an unexpected exception for one session."""

    def __init__(self, fail_session: str = "s1") -> None:
        self.fail_session = fail_session

    def promote(
        self, fragments: list[Fragment], config: atomizer_config.AtomizerConfig
    ) -> list[slice_frontmatter.Slice]:
        if fragments and fragments[0].source_session == self.fail_session:
            raise RuntimeError("boom")
        return [slice_frontmatter.build(fragment, config) for fragment in fragments]


class ScriptedAgentClient(agent_exec.AgentClient):
    """Return scripted outputs or raise scripted exceptions in order."""

    def __init__(self, outputs: list[str | Exception]) -> None:
        self._outputs = list(outputs)
        self.calls = 0

    def run(self, prompt: str) -> str:
        del prompt
        output = self._outputs[min(self.calls, len(self._outputs) - 1)]
        self.calls += 1
        if isinstance(output, Exception):
            raise output
        return output


_VALID_ONE_SLICE = (
    '[{"title":"alpha","artifact_kind":"report","project":"paulshaclaw","tags":[],'
    '"body":"body a","source_fragment_indices":[0,1],"relations":[]}]'
)


class PipelineTests(unittest.TestCase):
    _RAW_DOC_FRAGMENT = (
        "---\nmemory_layer: inbox\nproject: paulshaclaw\nsource_agent: claude\n"
        "source_session: sdoc\nsource_artifact: research\ncaptured_at: \"2026-05-31T00:00:00Z\"\n"
        "provenance:\n  repo: paulshaclaw\n  commit: c\n  path: AGENTS.md\n---\n"
        "## 動工前\n- [ ] 確認當前分支不是 `main`\n- [ ] 跨多子項先用 `git worktree` 拆開\n"
    )

    def _seed_doc_fragment(self, root: Path) -> None:
        raw = root / "inbox" / "research" / "claude" / "2026-05-31" / "sdoc.md"
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text(self._RAW_DOC_FRAGMENT, encoding="utf-8")

    def test_doc_fragment_dropped_at_produce_time_with_corpus(self):
        from paulsha_hippo.noise import build_corpus
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._seed_doc_fragment(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            corpus = build_corpus([
                "## 動工前\n- [ ] 確認當前分支不是 `main`\n- [ ] 跨多子項先用 `git worktree` 拆開\n"])
            result = pipeline.run(root, config=cfg, config_hash=h,
                                  now="2026-05-31T03:00:00Z", doc_corpus=corpus)
            self.assertEqual(result["summary"]["noise_dropped"], 1)
            self.assertEqual(list((root / "knowledge").rglob("*.md")), [])
            # Noise rejection is not an explicit LLM no-findings decision.
            self.assertEqual(len(list((root / "inbox" / "_slices").rglob("*.md"))), 1)
            self.assertEqual(processing.state_of(root, "claude:sdoc"), "split")

    def test_doc_fragment_kept_without_corpus(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._seed_doc_fragment(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            result = pipeline.run(root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z")
            self.assertEqual(result["summary"]["noise_dropped"], 0)
            self.assertEqual(len(list((root / "knowledge").rglob("*.md"))), 1)

    def test_split_pass_creates_fragments_and_archives_raw(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            pipeline.run(root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z")
            self.assertFalse(raw.exists())  # raw archived out of raw layer
            self.assertTrue(list((root / "archive" / "sessions").rglob("*.md")))
            self.assertTrue(list((root / "knowledge").rglob("*.md")))
            self.assertEqual(processing.state_of(root, "claude:s1"), "promoted")

    def test_split_and_promote_preserve_six_key_provenance(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "inbox" / "research" / "claude" / "2026-06-02" / "s1.md"
            raw.parent.mkdir(parents=True)
            raw.write_text(_RAW.replace(
                "  path: docs/x.md\n",
                "  path: docs/x.md\n  commit_source: hook\n  branch: main\n  dirty: \"true\"\n"),
                encoding="utf-8")
            cfg, h = atomizer_config.load_config(override_path=None)
            pipeline.run(root, config=cfg, config_hash=h, now="2026-06-03T00:00:00Z",
                         promoter=pipeline.IdentityPromoter())
            # A successful identity-promote run archives fragments out of
            # inbox/_slices (see test_flow_through_empties_working_layers);
            # the rendered fragment content survives the move unchanged, so
            # this is where _render_fragment's output can still be inspected.
            frag = next((root / "archive" / "fragments").rglob("*.md"))
            ffm, _ = pipeline._parse_frontmatter(frag.read_text(encoding="utf-8"))
            self.assertEqual(ffm["provenance"]["branch"], "main")
            note = next((root / "knowledge" / "paulshaclaw").glob("*.md"))
            nfm, _ = pipeline._parse_frontmatter(note.read_text(encoding="utf-8"))
            self.assertEqual(nfm["provenance"]["commit_source"], "hook")
            self.assertEqual(nfm["provenance"]["dirty"], "true")

    def test_one_to_one_slice_count_matches_fragments(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            result = pipeline.run(root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z")
            self.assertEqual(result["summary"]["slices"], 2)  # two headings -> two slices

    def test_idempotent_second_run(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            kwargs = dict(config=cfg, config_hash=h, now="2026-05-31T03:00:00Z")
            pipeline.run(root, **kwargs)
            before = len(list((root / "knowledge").rglob("*.md")))
            result2 = pipeline.run(root, **kwargs)
            self.assertEqual(result2["summary"]["slices"], 0)
            self.assertEqual(len(list((root / "knowledge").rglob("*.md"))), before)

    def test_redispatch_with_existing_split_state_is_observable_not_silent(self):
        """#142: re-dispatching a doc whose session_key already has processing
        state (e.g. the session's own hook import ran first) must not be
        silently swallowed -- the skip is correct, but it has to show up in
        warnings and a dedicated counter instead of leaving
        slices/skipped/warnings all zero, indistinguishable from an empty
        inbox."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            processing.append_state(root, session_key="claude:s1", state="split",
                                    now="2026-05-31T02:00:00Z", config_hash=h,
                                    fragments=260)

            result = pipeline.run(root, config=cfg, config_hash=h,
                                  now="2026-05-31T03:00:00Z")

            self.assertEqual(result["summary"]["slices"], 0)
            self.assertEqual(result["summary"]["skipped_already_processed"], 1)
            self.assertTrue(any(
                str(raw) in warning and "claude:s1" in warning and "split" in warning
                for warning in result["warnings"]
            ), result["warnings"])
            self.assertTrue(raw.exists())
            self.assertEqual(processing.state_of(root, "claude:s1"), "split")

    def test_redispatch_with_unchanged_promoted_content_is_observable_not_silent(self):
        """Same observability requirement (#142) for the other silent-skip
        branch: an already-promoted session_key whose inbox content hash is
        unchanged."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = _seed_raw(root)
            raw_hash = hashlib.sha256(raw.read_bytes()).hexdigest()
            cfg, h = atomizer_config.load_config(override_path=None)
            processing.append_state(root, session_key="claude:s1", state="promoted",
                                    now="2026-05-31T02:00:00Z", config_hash=h,
                                    source_inbox_hash=raw_hash, slices=2)

            result = pipeline.run(root, config=cfg, config_hash=h,
                                  now="2026-05-31T03:00:00Z")

            self.assertEqual(result["summary"]["slices"], 0)
            self.assertEqual(result["summary"]["skipped_already_processed"], 1)
            self.assertTrue(any(
                str(raw) in warning and "claude:s1" in warning and "promoted" in warning
                for warning in result["warnings"]
            ), result["warnings"])
            self.assertTrue(raw.exists())

    def test_flow_through_empties_working_layers(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            pipeline.run(root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z")
            self.assertEqual(list((root / "inbox" / "_slices").rglob("*.md")), [])
            self.assertTrue(list((root / "archive" / "fragments").rglob("*.md")))

    def test_identity_pipeline_uses_fragment_ref_fallback_and_records_metadata(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)

            result = pipeline.run(root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z")

            self.assertEqual(result["summary"]["slices"], 2)
            edges = relations.read_edges(root)
            promoted = [edge for edge in edges if edge["type"] == "promoted_to"]
            self.assertEqual(
                {edge["from"] for edge in promoted},
                {
                    "fragment:claude__s1__000",
                    "fragment:claude__s1__001",
                },
            )
            self.assertEqual(len({edge["to"] for edge in promoted}), 2)
            promoted_event = processing.read_events(root)[-1]
            self.assertEqual(promoted_event["promoter"], "identity")

    def test_dry_run_writes_nothing(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            result = pipeline.run(root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z", dry_run=True)
            self.assertTrue(raw.exists())
            self.assertEqual(list((root / "knowledge").rglob("*.md")), [])
            self.assertGreater(result["summary"]["slices"], 0)

    def test_dry_run_llm_merge_uses_per_session_promoter(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            promoter = llm_promoter.LLMPromoter(
                FakeAgentClient(
                    '[{"title":"merged","artifact_kind":"report","project":"paulshaclaw","tags":["x"],'
                    '"body":"merged body","source_fragment_indices":[0,1],"relations":[]}]'
                ),
                skill_text="MERGE-SKILL",
                known_projects=["paulshaclaw"],
            )

            result = pipeline.run(
                root,
                config=cfg,
                config_hash=h,
                now="2026-05-31T03:00:00Z",
                dry_run=True,
                promoter=promoter,
            )

            self.assertTrue(raw.exists())
            self.assertEqual(result["summary"]["slices"], 1)
            self.assertEqual(list((root / "knowledge").rglob("*.md")), [])

    def test_traversal_project_is_sanitized_without_writing_outside_root(self):
        with TemporaryDirectory() as tmp:
            parent = Path(tmp)
            root = parent / "memory"
            escaped = parent / "escaped"
            raw = root / "inbox" / "research" / "claude" / "2026-05-31" / "s1.md"
            raw.parent.mkdir(parents=True, exist_ok=True)
            raw.write_text(_RAW.replace("project: paulshaclaw", "project: ../../../escaped"),
                           encoding="utf-8")
            cfg, h = atomizer_config.load_config(override_path=None)
            result = pipeline.run(root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z")

            # Security: a traversal-style project MUST NOT write anything outside the root.
            self.assertFalse(escaped.exists())
            root_prefix = str(root.resolve())
            for path in parent.rglob("*"):
                if path.is_file():
                    self.assertTrue(
                        str(path.resolve()).startswith(root_prefix),
                        msg=f"wrote outside memory root: {path}",
                    )
            # New behavior: project is sanitized (not skipped); the session is processed.
            self.assertGreaterEqual(result["summary"]["split_sessions"], 1)
            self.assertFalse(any("unsafe path field" in w for w in result["warnings"]))

    def test_oversize_raw_inbox_file_is_skipped_and_recorded(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = _seed_raw(root)
            raw.write_text(_RAW + ("X" * 200), encoding="utf-8")
            cfg, h = atomizer_config.load_config(override_path=None)

            with (
                mock.patch.object(pipeline, "_ATOMIZER_INBOX_FILE_MAX_BYTES", 64, create=True),
                self.assertLogs("paulsha_hippo.atomizer.pipeline", level="WARNING") as captured,
            ):
                result = pipeline.run(root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z")

            self.assertTrue(raw.exists())
            self.assertEqual(processing.state_of(root, "claude:s1"), "skipped")
            self.assertGreater(result["summary"]["skipped"], 0)
            self.assertTrue(any("exceeds 64 bytes" in warning for warning in result["warnings"]))
            latest_event = processing.read_events(root)[-1]
            self.assertEqual(latest_event["state"], "skipped")
            self.assertIn("file too large", latest_event["skip_reason"])
            self.assertIn("exceeds 64 bytes", "\n".join(captured.output))

    def test_oversize_raw_inbox_file_is_silently_skipped_after_first_run(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = _seed_raw(root)
            raw.write_text(_RAW + ("X" * 200), encoding="utf-8")
            cfg, h = atomizer_config.load_config(override_path=None)

            with mock.patch.object(
                pipeline,
                "_ATOMIZER_INBOX_FILE_MAX_BYTES",
                64,
                create=True,
            ):
                pipeline.run(root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z")
                first_events = processing.read_events(root)

                with self.assertNoLogs(
                    "paulsha_hippo.atomizer.pipeline",
                    level="WARNING",
                ):
                    second = pipeline.run(
                        root,
                        config=cfg,
                        config_hash=h,
                        now="2026-05-31T04:00:00Z",
                    )

            second_events = processing.read_events(root)
            self.assertEqual(len(second_events), len(first_events))
            self.assertEqual(processing.state_of(root, "claude:s1"), "skipped")
            self.assertEqual(second["warnings"], [])
            self.assertEqual(second["summary"]["skipped"], 0)

    def test_llm_merge_path_writes_one_slice_and_semantic_edges(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            skill_text = "MERGE-SKILL"
            promoter = llm_promoter.LLMPromoter(
                FakeAgentClient(
                    '[{"title":"merged","artifact_kind":"report","project":"paulshaclaw","tags":["alpha"],'
                    '"body":"merged body","source_fragment_indices":[0,1],'
                    '"relations":[{"type":"mentions","entity":"MTK"}]}]'
                ),
                skill_text=skill_text,
                known_projects=["paulshaclaw"],
                model="fake-llm",
            )

            result = pipeline.run(
                root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z", promoter=promoter
            )

            self.assertEqual(result["summary"]["slices"], 1)
            self.assertEqual(processing.state_of(root, "claude:s1"), "promoted")
            written = list((root / "knowledge" / "paulshaclaw").rglob("*.md"))
            self.assertEqual(len(written), 1)

            edges = relations.read_edges(root)
            promoted = [e for e in edges if e["type"] == "promoted_to"]
            mentions = [e for e in edges if e["type"] == "mentions"]
            self.assertEqual(len(promoted), 2)
            self.assertEqual(len(mentions), 1)
            self.assertEqual(mentions[0]["to"], "entity:MTK")
            self.assertEqual({e["from"] for e in promoted}, {"fragment:claude__s1__000", "fragment:claude__s1__001"})
            promoted_event = processing.read_events(root)[-1]
            self.assertEqual(promoted_event["promoter"], "llm")
            self.assertEqual(promoted_event["model"], "fake-llm")
            self.assertEqual(
                promoted_event["skill_hash"],
                hashlib.sha256(skill_text.encode("utf-8")).hexdigest(),
            )

    def test_llm_empty_output_is_parked_invalid_output(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            cache_dir = root / "runtime" / "cache" / "atomize"
            cached_client = agent_exec.CachingAgentClient(FakeAgentClient("[]"), cache_dir)
            promoter = llm_promoter.LLMPromoter(
                cached_client,
                skill_text="EMPTY-SKILL",
                known_projects=["paulshaclaw"],
                model="fake-llm",
            )

            result = pipeline.run(
                root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z", promoter=promoter
            )

            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            event = processing.read_events(root)[-1]
            self.assertEqual(event["state"], "parked")
            self.assertEqual(event["failure_category"], "invalid_output")
            self.assertEqual(result["summary"]["slices"], 0)
            self.assertEqual(list((root / "knowledge").rglob("*.md")), [])
            self.assertEqual(len(list((root / "inbox" / "_slices").rglob("*.md"))), 2)
            self.assertEqual(len(list((root / "archive" / "fragments").rglob("*.md"))), 0)
            self.assertEqual(list(cache_dir.glob("*.json")), [])
            self.assertTrue(any("parked" in warning for warning in result["warnings"]))

    def test_no_findings_keeps_archived_inputs_of_an_earlier_promoted_capture(self):
        """同 session 先前寫成筆記的封存不受影響，只刪這次沒有產出的輸入。"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            pipeline.run(root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z")
            self.assertEqual(processing.state_of(root, "claude:s1"), "promoted")
            earlier = {
                path: path.read_bytes() for path in (root / "archive").rglob("*.md")
            }
            self.assertTrue(earlier)

            _seed_raw(root)
            raw = next(path for path in (root / "inbox").rglob("*.md") if "_slices" not in path.parts)
            raw.write_text(raw.read_text(encoding="utf-8") + "\nlater capture\n", encoding="utf-8")
            promoter = llm_promoter.LLMPromoter(
                FakeAgentClient(
                    '{"schema_version":1,"disposition":"no_findings",'
                    '"reason":"session contains no durable finding","findings":[]}'
                ),
                skill_text="EMPTY-SKILL",
                known_projects=["paulshaclaw"],
                model="fake-llm",
            )
            pipeline.run(
                root, config=cfg, config_hash=h, now="2026-06-01T03:00:00Z", promoter=promoter
            )

            self.assertEqual(processing.state_of(root, "claude:s1"), "no-findings")
            self.assertEqual(
                {path: path.read_bytes() for path in (root / "archive").rglob("*.md")}, earlier
            )

    def test_no_findings_cleanup_never_follows_symlinked_archive_directories(self):
        body = b"same capture"
        digest = hashlib.sha256(body).hexdigest()
        for linked in ("archive", "archive/sessions", "archive/sessions/2026-05"):
            with self.subTest(linked=linked), TemporaryDirectory() as tmp:
                root, outside = Path(tmp) / "memory", Path(tmp) / "outside"
                link = root / linked
                victim = outside / Path("archive/sessions/2026-05").relative_to(linked) / "claude__s1.md"
                victim.parent.mkdir(parents=True)
                victim.write_bytes(body)
                link.parent.mkdir(parents=True)
                link.symlink_to(outside, target_is_directory=True)

                pipeline._discard_no_findings_inputs(root, "claude:s1", [], digest)

                self.assertEqual(victim.read_bytes(), body)

    def test_llm_explicit_no_findings_reaches_distinct_terminal_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            cache_dir = root / "runtime" / "cache" / "atomize"
            cached_client = agent_exec.CachingAgentClient(
                FakeAgentClient(
                    '{"schema_version":1,"disposition":"no_findings",'
                    '"reason":"session contains no durable finding","findings":[]}'
                ),
                cache_dir,
            )
            promoter = llm_promoter.LLMPromoter(
                cached_client,
                skill_text="EMPTY-SKILL",
                known_projects=["paulshaclaw"],
                model="fake-llm",
            )

            result = pipeline.run(
                root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z", promoter=promoter
            )

            self.assertEqual(processing.state_of(root, "claude:s1"), "no-findings")
            event = processing.read_events(root)[-1]
            self.assertEqual(event["state"], "no-findings")
            self.assertEqual(event["slices"], 0)
            self.assertEqual(event["accepted_slices"], 0)
            self.assertEqual(
                event["no_findings_reasons"], ["session contains no durable finding"]
            )
            self.assertEqual(result["summary"]["slices"], 0)
            self.assertEqual(list((root / "knowledge").rglob("*.md")), [])
            self.assertEqual(list((root / "inbox" / "_slices").rglob("*.md")), [])
            # 沒有值得留的內容：這次的輸入直接刪除，不進 archive。
            self.assertEqual(list((root / "archive").rglob("*.md")), [])
            self.assertEqual(list(cache_dir.glob("*.retries")), [])
            self.assertEqual(list(cache_dir.glob("*.json")), [])
            split_or_retry_warnings = [
                warning
                for warning in result["warnings"]
                if "left in split" in warning or "retry " in warning
            ]
            self.assertEqual(split_or_retry_warnings, [])

    def test_llm_promotion_archives_unreferenced_fragments(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            promoter = llm_promoter.LLMPromoter(
                FakeAgentClient(
                    '[{"title":"alpha","artifact_kind":"report","project":"paulshaclaw","tags":[],"body":"body a",'
                    '"source_fragment_indices":[0],"relations":[]}]'
                ),
                skill_text="SUBSET-SKILL",
                known_projects=["paulshaclaw"],
                model="fake-llm",
            )

            result = pipeline.run(
                root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z", promoter=promoter
            )

            self.assertEqual(result["summary"]["slices"], 1)
            self.assertEqual(processing.state_of(root, "claude:s1"), "promoted")
            self.assertEqual(list((root / "inbox" / "_slices").rglob("*.md")), [])
            self.assertEqual(len(list((root / "archive" / "fragments").rglob("*.md"))), 2)
            promoted = [e for e in relations.read_edges(root) if e["type"] == "promoted_to"]
            self.assertEqual(len(promoted), 1)
            self.assertEqual(promoted[0]["from"], "fragment:claude__s1__000")

    def test_llm_garbage_leaves_session_split_without_knowledge_files(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            promoter = llm_promoter.LLMPromoter(
                FakeAgentClient("not json"),
                skill_text="BROKEN-SKILL",
                known_projects=["paulshaclaw"],
                model="fake-llm",
            )

            result = pipeline.run(
                root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z", promoter=promoter
            )

            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            self.assertEqual(list((root / "knowledge").rglob("*.md")), [])
            edges = relations.read_edges(root)
            self.assertEqual([e["type"] for e in edges], ["fragment_of", "fragment_of"])
            self.assertTrue(any("parked" in warning for warning in result["warnings"]))

    def test_llm_relates_to_emits_slice_edge_by_runtime_title(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            promoter = llm_promoter.LLMPromoter(
                FakeAgentClient(
                    '[{"title":"alpha","artifact_kind":"report","project":"paulshaclaw","tags":[],"body":"body a",'
                    '"source_fragment_indices":[0],"relations":[]},'
                    '{"title":"beta","artifact_kind":"report","project":"paulshaclaw","tags":[],"body":"body b",'
                    '"source_fragment_indices":[1],"relations":[{"type":"relates_to","target_title":"alpha"}]}]'
                ),
                skill_text="RELATES-SKILL",
                known_projects=["paulshaclaw"],
                model="fake-llm",
            )

            result = pipeline.run(
                root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z", promoter=promoter
            )

            self.assertEqual(result["summary"]["slices"], 2)
            relate_edges = [e for e in relations.read_edges(root) if e["type"] == "relates_to"]
            self.assertEqual(len(relate_edges), 1)
            self.assertTrue(relate_edges[0]["from"].startswith("slice:sl-"))
            self.assertTrue(relate_edges[0]["to"].startswith("slice:sl-"))

    def test_changed_llm_finding_with_unique_identity_supersedes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)

            def canned(body: str) -> str:
                return json.dumps(
                    [{
                        "title": "stable canonical title",
                        "artifact_kind": "report",
                        "project": "paulshaclaw",
                        "tags": [],
                        "body": body,
                        "source_fragment_indices": [0, 1],
                        "relations": [],
                    }]
                )

            first = llm_promoter.LLMPromoter(
                FakeAgentClient(canned("body version one")),
                skill_text="SKILL",
                known_projects=["paulshaclaw"],
            )
            pipeline.run(
                root, config=cfg, config_hash=h,
                now="2026-07-16T01:00:00Z", promoter=first,
            )
            old_slice = next((root / "knowledge" / "paulshaclaw").glob("*.md"))
            old_id = old_slice.stem

            _seed_raw(root)
            processing.processing_path(root).unlink()
            second = llm_promoter.LLMPromoter(
                FakeAgentClient(canned("body version two")),
                skill_text="SKILL",
                known_projects=["paulshaclaw"],
            )
            pipeline.run(
                root, config=cfg, config_hash=h,
                now="2026-07-16T02:00:00Z", promoter=second,
            )

            notes = sorted((root / "knowledge" / "paulshaclaw").glob("*.md"))
            self.assertEqual(len(notes), 2)
            new_note = next(path for path in notes if path != old_slice)
            frontmatter, _ = pipeline._parse_frontmatter(
                new_note.read_text(encoding="utf-8")
            )
            self.assertEqual(frontmatter["supersedes"], [old_id])
            supersedes = [
                edge for edge in relations.read_edges(root) if edge["type"] == "supersedes"
            ]
            self.assertEqual(len(supersedes), 1)
            self.assertEqual(supersedes[0]["to"], f"slice:{old_id}")

    def test_cross_session_same_title_supersedes_at_publish(self):
        """fix 2b：不同 session 蒸餾出的同專案同 canonical title note 也要連 supersedes。

        舊條件要求 ``distilled_from`` 相等，等於只有「同一場 session 重蒸」才連；
        跨 session 的更新版永遠與舊版平行存在，janitor 的 decay_superseded 因此
        永遠不會觸發。這裡兩輪用不同 inbox session（s1/s2）但同一個 canonical
        title、不同 body（checksum 不同），第二輪必須把第一輪的 slice 標成前身。
        """
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)

            def canned(body: str) -> str:
                return json.dumps(
                    [{
                        "title": "stable canonical title",
                        "artifact_kind": "report",
                        "project": "paulshaclaw",
                        "tags": [],
                        "body": body,
                        "source_fragment_indices": [0, 1],
                        "relations": [],
                    }]
                )

            pipeline.run(
                root, config=cfg, config_hash=h, now="2026-07-16T01:00:00Z",
                promoter=llm_promoter.LLMPromoter(
                    FakeAgentClient(canned("body version one")),
                    skill_text="SKILL", known_projects=["paulshaclaw"],
                ),
            )
            old_slice = next((root / "knowledge" / "paulshaclaw").glob("*.md"))
            old_fm, _ = pipeline._parse_frontmatter(old_slice.read_text(encoding="utf-8"))
            old_id = str(old_fm["slice_id"])
            self.assertEqual(old_fm["distilled_from"], "claude:s1")

            # 第二輪用另一個 inbox session（s2 -> distilled_from: claude:s2）。
            _seed_raw_s2(root)
            pipeline.run(
                root, config=cfg, config_hash=h, now="2026-07-16T02:00:00Z",
                promoter=llm_promoter.LLMPromoter(
                    FakeAgentClient(canned("body version two")),
                    skill_text="SKILL", known_projects=["paulshaclaw"],
                ),
            )

            notes = sorted((root / "knowledge" / "paulshaclaw").glob("*.md"))
            self.assertEqual(len(notes), 2)
            new_note = next(path for path in notes if path != old_slice)
            frontmatter, _ = pipeline._parse_frontmatter(new_note.read_text(encoding="utf-8"))
            self.assertEqual(frontmatter["distilled_from"], "claude:s2")
            self.assertEqual(frontmatter["supersedes"], [old_id])

    def test_mixed_offset_captured_at_still_supersedes_at_publish(self):
        """captured_at 的新舊比較必須先 parse：字串序會被時區偏移騙倒。

        既存 note 的 ``2026-05-31T07:00:00+08:00`` 換算成 UTC 是
        ``2026-05-30T23:00:00Z``，確實比新 slice 的 captured_at 舊；但字串序把它
        判成「比較新」而整個漏掉。真實記憶庫同時混用 ``Z``、``+08:00``，以及
        fragment YAML round-trip 之後的空白分隔寫法，三者字串序互不可比。
        """
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            existing = root / "knowledge" / "paulshaclaw"
            existing.mkdir(parents=True)
            (existing / "n--sl-offset.md").write_text(
                "---\nslice_id: sl-offset\nmemory_layer: knowledge\nproject: paulshaclaw\n"
                "title: \"stable canonical title\"\natom_title: \"stable canonical title\"\n"
                "captured_at: \"2026-05-31T07:00:00+08:00\"\nchecksum: offset\nsupersedes: []\n---\nx\n",
                encoding="utf-8",
            )
            pipeline.run(
                root, config=cfg, config_hash=h, now="2026-07-16T01:00:00Z",
                promoter=llm_promoter.LLMPromoter(
                    FakeAgentClient(json.dumps([{
                        "title": "stable canonical title", "artifact_kind": "report",
                        "project": "paulshaclaw", "tags": [], "body": "body one",
                        "source_fragment_indices": [0, 1], "relations": [],
                    }])),
                    skill_text="SKILL", known_projects=["paulshaclaw"],
                ),
            )
            note = next(path for path in sorted(existing.glob("*.md"))
                        if path.name != "n--sl-offset.md")
            frontmatter, _ = pipeline._parse_frontmatter(note.read_text(encoding="utf-8"))
            # 前提：這一組值在字串序下是「舊者比較新」，parse 之後才是對的。
            self.assertFalse("2026-05-31T07:00:00+08:00" <= str(frontmatter["captured_at"]))
            self.assertEqual(frontmatter["supersedes"], ["sl-offset"])

    def test_two_older_same_title_notes_stay_parallel(self):
        """同專案同標題有兩個較舊候選時不自動連：歧義交給 link-supersedes 的 review tier。"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            existing = root / "knowledge" / "paulshaclaw"
            existing.mkdir(parents=True)
            for sid, checksum in (("sl-amb-1", "amb1"), ("sl-amb-2", "amb2")):
                (existing / f"n--{sid}.md").write_text(
                    f"---\nslice_id: {sid}\nmemory_layer: knowledge\nproject: paulshaclaw\n"
                    "title: \"stable canonical title\"\natom_title: \"stable canonical title\"\n"
                    f"captured_at: \"2026-01-01T00:00:00Z\"\nchecksum: {checksum}\nsupersedes: []\n---\nx\n",
                    encoding="utf-8",
                )
            pipeline.run(
                root, config=cfg, config_hash=h, now="2026-07-16T01:00:00Z",
                promoter=llm_promoter.LLMPromoter(
                    FakeAgentClient(json.dumps([{
                        "title": "stable canonical title", "artifact_kind": "report",
                        "project": "paulshaclaw", "tags": [], "body": "body one",
                        "source_fragment_indices": [0, 1], "relations": [],
                    }])),
                    skill_text="SKILL", known_projects=["paulshaclaw"],
                ),
            )
            note = next(path for path in sorted(existing.glob("*.md"))
                        if not path.name.startswith("n--sl-amb-"))
            frontmatter, _ = pipeline._parse_frontmatter(note.read_text(encoding="utf-8"))
            self.assertEqual(frontmatter["supersedes"], [])

    def test_cross_project_same_title_stays_parallel(self):
        """跨專案同標題不得自動連結：immediate path 只認同一個 project。"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            existing = root / "knowledge" / "other-project"
            existing.mkdir(parents=True)
            (existing / "n--sl-foreign.md").write_text(
                "---\nslice_id: sl-foreign\nmemory_layer: knowledge\nproject: other-project\n"
                "title: \"stable canonical title\"\natom_title: \"stable canonical title\"\n"
                "captured_at: \"2026-01-01T00:00:00Z\"\nchecksum: foreign\nsupersedes: []\n---\nx\n",
                encoding="utf-8",
            )
            pipeline.run(
                root, config=cfg, config_hash=h, now="2026-07-16T01:00:00Z",
                promoter=llm_promoter.LLMPromoter(
                    FakeAgentClient(json.dumps([{
                        "title": "stable canonical title", "artifact_kind": "report",
                        "project": "paulshaclaw", "tags": [], "body": "body one",
                        "source_fragment_indices": [0, 1], "relations": [],
                    }])),
                    skill_text="SKILL", known_projects=["paulshaclaw"],
                ),
            )
            note = next((root / "knowledge" / "paulshaclaw").glob("*.md"))
            frontmatter, _ = pipeline._parse_frontmatter(note.read_text(encoding="utf-8"))
            self.assertEqual(frontmatter["supersedes"], [])

    def test_llm_dangling_relates_to_warns_and_promotes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            promoter = llm_promoter.LLMPromoter(
                FakeAgentClient(
                    '[{"title":"alpha","artifact_kind":"report","project":"paulshaclaw","tags":[],"body":"body a",'
                    '"source_fragment_indices":[0],"relations":[{"type":"relates_to","target_title":"missing"}]}]'
                ),
                skill_text="DANGLING-RELATES-SKILL",
                known_projects=["paulshaclaw"],
                model="fake-llm",
            )

            result = pipeline.run(
                root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z", promoter=promoter
            )

            self.assertEqual(processing.state_of(root, "claude:s1"), "promoted")
            self.assertEqual(result["summary"]["slices"], 1)
            relate_edges = [e for e in relations.read_edges(root) if e["type"] == "relates_to"]
            self.assertEqual(relate_edges, [])
            self.assertTrue(any("relates_to target_title" in warning for warning in result["warnings"]))

    def test_promoted_sessions_archive_leftover_fragments_on_resume(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            warnings: list[str] = []
            dry_run_split, _, _ = pipeline._split_pass(root, cfg, h, "2026-05-31T03:00:00Z", False, warnings)
            self.assertEqual(dry_run_split, 1)
            cached_client = agent_exec.CachingAgentClient(
                FakeAgentClient(
                    '[{"title":"alpha","artifact_kind":"report","project":"paulshaclaw","tags":[],"body":"body a",'
                    '"source_fragment_indices":[0],"relations":[]}]'
                ),
                root / "runtime" / "cache" / "atomize",
            )
            fragments = [
                pipeline._read_fragment(path)
                for path in sorted((root / "inbox" / "_slices").rglob("*.md"))
            ]
            fragments = [fragment for fragment in fragments if fragment is not None]
            promoter = llm_promoter.LLMPromoter(
                cached_client,
                skill_text="RESUME-SKILL",
                known_projects=["paulshaclaw"],
                model="fake-llm",
            )
            promoter.promote(fragments, cfg)
            self.assertTrue(list((root / "runtime" / "cache" / "atomize").glob("*.json")))
            cache_key = promoter.cache_key_for_fragments(fragments)
            processing.append_state(
                root,
                session_key="claude:s1",
                state="promoted",
                now="2026-05-31T03:01:00Z",
                config_hash=h,
                cache_key=cache_key,
                slices=1,
                promoter="llm",
                model="fake-llm",
                skill_hash="abc123",
            )

            result = pipeline.run(
                root,
                config=cfg,
                config_hash=h,
                now="2026-05-31T03:02:00Z",
                promoter=promoter,
            )

            self.assertEqual(result["summary"]["slices"], 0)
            self.assertEqual(processing.state_of(root, "claude:s1"), "promoted")
            self.assertEqual(list((root / "inbox" / "_slices").rglob("*.md")), [])
            self.assertEqual(len(list((root / "archive" / "fragments").rglob("*.md"))), 2)
            self.assertEqual(list((root / "runtime" / "cache" / "atomize").glob("*.json")), [])

    def test_promoted_session_without_leftover_fragments_still_clears_cache_by_ledger_key(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg, h = atomizer_config.load_config(override_path=None)
            cache_key = f"claude:s1__{'a' * 64}"
            cache_path = root / "runtime" / "cache" / "atomize" / f"{cache_key}.json"
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text("cached", encoding="utf-8")
            processing.append_state(
                root,
                session_key="claude:s1",
                state="promoted",
                now="2026-05-31T03:01:00Z",
                config_hash=h,
                cache_key=cache_key,
                slices=1,
                promoter="llm",
                model="fake-llm",
                skill_hash="abc123",
            )

            result = pipeline.run(root, config=cfg, config_hash=h, now="2026-05-31T03:02:00Z")

            self.assertEqual(result["summary"]["slices"], 0)
            self.assertFalse(cache_path.exists())

    def test_hostile_ledger_cache_key_does_not_delete_outside_cache_root(self):
        with TemporaryDirectory() as tmp:
            parent = Path(tmp)
            root = parent / "memory"
            cfg, h = atomizer_config.load_config(override_path=None)
            outside = parent / "outside.json"
            outside.write_text("keep", encoding="utf-8")
            processing.append_state(
                root,
                session_key="claude:s1",
                state="promoted",
                now="2026-05-31T03:01:00Z",
                config_hash=h,
                cache_key="../../outside",
                slices=1,
                promoter="llm",
                model="fake-llm",
                skill_hash="abc123",
            )

            result = pipeline.run(root, config=cfg, config_hash=h, now="2026-05-31T03:02:00Z")

            self.assertEqual(result["summary"]["slices"], 0)
            self.assertTrue(outside.exists())

    def test_successful_llm_promotion_clears_session_cache(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            cached_client = agent_exec.CachingAgentClient(
                FakeAgentClient(
                    '[{"title":"merged","artifact_kind":"report","project":"paulshaclaw","tags":["alpha"],'
                    '"body":"merged body","source_fragment_indices":[0,1],"relations":[]}]'
                ),
                root / "runtime" / "cache" / "atomize",
            )
            promoter = llm_promoter.LLMPromoter(
                cached_client,
                skill_text="CACHE-CLEAR-SKILL",
                known_projects=["paulshaclaw"],
                model="fake-llm",
            )

            result = pipeline.run(
                root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z", promoter=promoter
            )

            self.assertEqual(result["summary"]["slices"], 1)
            self.assertEqual(list((root / "runtime" / "cache" / "atomize").glob("*.json")), [])

    def test_unexpected_promoter_error_leaves_session_split_and_allows_later_sessions(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            _seed_raw_s2(root)
            cfg, h = atomizer_config.load_config(override_path=None)

            result = pipeline.run(
                root,
                config=cfg,
                config_hash=h,
                now="2026-05-31T03:00:00Z",
                promoter=ExplodingPromoter(fail_session="s1"),
            )

            self.assertEqual(processing.state_of(root, "claude:s1"), "split")
            self.assertEqual(processing.state_of(root, "claude:s2"), "promoted")
            self.assertTrue(any("unexpected promoter failure" in warning for warning in result["warnings"]))

    def test_retry_after_phase3_edge_crash_does_not_duplicate_relations(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            warnings: list[str] = []
            pipeline._split_pass(root, cfg, h, "2026-05-31T03:00:00Z", False, warnings)
            original_append = relations.append_edges
            crashed = {"done": False}

            def flaky_append(*args, **kwargs):
                result = original_append(*args, **kwargs)
                if not crashed["done"]:
                    crashed["done"] = True
                    raise OSError("simulated crash after first promoted_to edge")
                return result

            with mock.patch.object(relations, "append_edges", side_effect=flaky_append):
                with self.assertRaises(OSError):
                    pipeline._promote_pass(
                        root,
                        cfg,
                        h,
                        "2026-05-31T03:01:00Z",
                        False,
                        pipeline.IdentityPromoter(),
                        [],
                        {},
                    )

            self.assertEqual(processing.state_of(root, "claude:s1"), "split")
            self.assertEqual(list((root / "knowledge").rglob("*.md")), [])
            publication_events = [
                json.loads(line)
                for line in (root / "runtime" / "ledger" / "publication.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            self.assertEqual(
                [event["event"] for event in publication_events],
                ["publish_prepare", "publish_materialized"],
            )
            result = pipeline.run(root, config=cfg, config_hash=h, now="2026-05-31T03:02:00Z")

            self.assertEqual(result["summary"]["slices"], 2)
            edges = relations.read_edges(root)
            edge_triples = [(edge["type"], edge["from"], edge["to"]) for edge in edges]
            self.assertEqual(len(edge_triples), len(set(edge_triples)))
            publication_events = [
                json.loads(line)
                for line in (root / "runtime" / "ledger" / "publication.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            self.assertEqual(publication_events[-1]["event"], "publish_commit")

    def test_bad_fragment_references_leave_session_split_without_partial_writes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)

            result = pipeline.run(
                root,
                config=cfg,
                config_hash=h,
                now="2026-05-31T03:00:00Z",
                promoter=BrokenReferencePromoter(),
            )

            self.assertEqual(processing.state_of(root, "claude:s1"), "split")
            self.assertEqual(list((root / "knowledge").rglob("*.md")), [])
            edges = relations.read_edges(root)
            self.assertEqual([e["type"] for e in edges], ["fragment_of", "fragment_of"])
            self.assertTrue(any("left in split" in warning for warning in result["warnings"]))

    def test_unsupported_semantic_relation_leaves_session_split_without_partial_writes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)

            result = pipeline.run(
                root,
                config=cfg,
                config_hash=h,
                now="2026-05-31T03:00:00Z",
                promoter=UnsupportedRelationPromoter(),
            )

            self.assertEqual(processing.state_of(root, "claude:s1"), "split")
            self.assertEqual(list((root / "knowledge").rglob("*.md")), [])
            edges = relations.read_edges(root)
            self.assertEqual([e["type"] for e in edges], ["fragment_of", "fragment_of"])
            self.assertTrue(any("unsupported semantic relation type" in w for w in result["warnings"]))

    def test_partial_promote_failure_then_retry(self):
        """
        Regression test for Task 7 review findings:
        1. If fragment N fails validation, fragments 0..N-1 should not have written slices/relations
        2. One bad split session should not block later split sessions
        """
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)  # claude:s1
            _seed_raw_s2(root)  # claude:s2
            cfg, h = atomizer_config.load_config(override_path=None)

            # First run: split+promote with failing promoter that breaks s1 fragment 1
            # This should split both, but only promote s2 (s1 fails validation and stays split)
            kwargs = dict(config=cfg, config_hash=h, now="2026-05-31T03:00:00Z")
            failing_promoter = FailingPromoter(fail_session="s1", fail_index=1)
            result = pipeline.run(root, **kwargs, promoter=failing_promoter)

            # Verify s1 is still split (failed validation)
            self.assertEqual(processing.state_of(root, "claude:s1"), "split")

            # Verify s2 is promoted (should not be blocked by s1 failure)
            self.assertEqual(processing.state_of(root, "claude:s2"), "promoted")

            # Verify no knowledge slices for s1
            s1_slices = [
                p
                for p in (root / "knowledge" / "paulshaclaw").rglob("*.md")
                if "s1" in p.read_text()
            ]
            self.assertEqual(len(s1_slices), 0, "s1 should not have any knowledge slices after failed promotion")

            # Verify s2 has knowledge slices
            s2_slices = [
                p
                for p in (root / "knowledge" / "paulshaclaw").rglob("*.md")
                if "s2" in p.read_text()
            ]
            self.assertGreater(len(s2_slices), 0, "s2 should have knowledge slices")

            # Verify no promoted_to or distilled_from edges for s1
            edges = relations.read_edges(root)
            s1_promoted_edges = [e for e in edges if e["type"] == "promoted_to" and "__s1__" in e["from"]]
            s1_distilled_edges = [e for e in edges if e["type"] == "distilled_from" and "claude:s1" in e["to"]]
            self.assertEqual(len(s1_promoted_edges), 0, "s1 should not have promoted_to edges after failed promotion")
            self.assertEqual(len(s1_distilled_edges), 0, "s1 should not have distilled_from edges after failed promotion")

            # Verify warning was issued
            self.assertGreater(len(result["warnings"]), 0, "should have warning about failed validation")
            self.assertTrue(
                any("left in split" in w for w in result["warnings"]),
                "warning should mention leaving session in split",
            )

            # Second run: retry with normal promoter (should promote s1 without duplicates)
            result2 = pipeline.run(root, **kwargs)

            # Verify s1 is now promoted
            self.assertEqual(processing.state_of(root, "claude:s1"), "promoted")

            # Verify no duplicate edges: check that (type, from, to) triples are unique
            edges = relations.read_edges(root)
            edge_triples = [(e["type"], e["from"], e["to"]) for e in edges]
            self.assertEqual(
                len(edge_triples),
                len(set(edge_triples)),
                f"duplicate relation edges detected: {len(edge_triples)} total, {len(set(edge_triples))} unique",
            )


    def test_structural_echo_slice_is_dropped_as_noise(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "inbox" / "sessions" / "claude" / "2026-06-25" / "s9.md"
            raw.parent.mkdir(parents=True, exist_ok=True)
            raw.write_text(
                "---\nmemory_layer: inbox\nproject: paulshaclaw\nsource_agent: claude\n"
                "source_session: s9\nsource_artifact: session\n"
                'captured_at: "2026-06-25T00:00:00Z"\n'
                "provenance:\n  repo: r\n  commit: c\n  path: p\n---\n"
                "## Summary\n使用者招呼與啟動 session\n"
                "## Real Topic\n這是一段足夠長的真實技術內容，描述某個具體結論與其理由說明。\n",
                encoding="utf-8")
            cfg, h = atomizer_config.load_config(override_path=None)
            result = pipeline.run(root, config=cfg, config_hash=h, now="2026-06-25T03:00:00Z")
            # The ## Summary fragment is structural-echo noise → dropped; ## Real Topic kept.
            # (atomize writes by slice_id; the title-- prefix is added later by the moc rename
            # pass, so assert on body content, not filename.)
            self.assertEqual(result["summary"]["noise_dropped"], 1)
            self.assertEqual(result["summary"]["slices"], 1)
            kept = list((root / "knowledge").rglob("*.md"))
            self.assertEqual(len(kept), 1)
            kept_body = kept[0].read_text(encoding="utf-8")
            self.assertIn("真實技術內容", kept_body)
            self.assertNotIn("使用者招呼與啟動 session", kept_body)

    def test_noise_drops_do_not_inflate_skipped_or_warnings(self):
        # #139 finding 1: intentional noise drops must NOT count as health-affecting
        # `skipped`/`warnings`, else a normal noise-filtering run looks degraded (partial).
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "inbox" / "sessions" / "claude" / "2026-06-25" / "s11.md"
            raw.parent.mkdir(parents=True, exist_ok=True)
            raw.write_text(
                "---\nmemory_layer: inbox\nproject: paulshaclaw\nsource_agent: claude\n"
                "source_session: s11\nsource_artifact: session\n"
                'captured_at: "2026-06-25T00:00:00Z"\n'
                "provenance:\n  repo: r\n  commit: c\n  path: p\n---\n"
                "## CWD\n/home/paul_chen\n## Touched files\n- (none)\n",
                encoding="utf-8")
            cfg, h = atomizer_config.load_config(override_path=None)
            result = pipeline.run(root, config=cfg, config_hash=h, now="2026-06-25T03:00:00Z")
            self.assertGreaterEqual(result["summary"]["noise_dropped"], 1)
            self.assertEqual(result["summary"]["skipped"], 1)
            self.assertTrue(any("rejected" in w for w in result["warnings"]))

    def test_dry_run_counts_noise_without_writing(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "inbox" / "sessions" / "claude" / "2026-06-25" / "s10.md"
            raw.parent.mkdir(parents=True, exist_ok=True)
            raw.write_text(
                "---\nmemory_layer: inbox\nproject: paulshaclaw\nsource_agent: claude\n"
                "source_session: s10\nsource_artifact: session\n"
                'captured_at: "2026-06-25T00:00:00Z"\n'
                "provenance:\n  repo: r\n  commit: c\n  path: p\n---\n"
                "## CWD\n/home/paul_chen\n"
                "## Real Topic\n這是一段足夠長的真實技術內容，描述某個具體結論與其理由說明。\n",
                encoding="utf-8")
            cfg, h = atomizer_config.load_config(override_path=None)
            result = pipeline.run(root, config=cfg, config_hash=h, now="2026-06-25T03:00:00Z", dry_run=True)
            self.assertEqual(result["summary"]["noise_dropped"], 1)   # ## CWD structural-echo
            self.assertEqual(result["summary"]["slices"], 1)          # ## Real Topic kept
            self.assertFalse(list((root / "knowledge").rglob("*.md")))  # dry-run writes nothing

    def test_session_state_finding_publishes_as_episodic_and_stays_out_of_index(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp); _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            promoter = llm_promoter.LLMPromoter(FakeAgentClient(json.dumps([{
                "title": "session-handoff-2026-08-12", "artifact_kind": "report", "project": "paulshaclaw",
                "tags": [], "body": "本次修改僅限 README（alpha）。\nsession 結束時尚未 commit。\n",
                "source_fragment_indices": [0], "relations": []}])), skill_text="SKILL", known_projects=["paulshaclaw"])
            pipeline.run(root, config=cfg, config_hash=h, now="2026-08-25T00:00:00Z", promoter=promoter)
            note = next((root / "knowledge" / "paulshaclaw").glob("*.md"))
            fm, _ = pipeline._parse_frontmatter(note.read_text(encoding="utf-8"))
            self.assertEqual(fm["memory_layer"], "episodic")
            self.assertEqual(fm["episodic_reason"], "title:session-state")
            from paulsha_hippo.moc import search as S
            cov = S.build_index(root, link_weights={})
            self.assertEqual(cov["pool_excluded"].get("non-knowledge-layer:episodic"), 1)

    def test_episodic_filter_flag_off_keeps_knowledge_layer(self):
        from dataclasses import replace as _replace
        with TemporaryDirectory() as tmp:
            root = Path(tmp); _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            cfg = _replace(cfg, episodic_filter=False)
            promoter = llm_promoter.LLMPromoter(FakeAgentClient(json.dumps([{
                "title": "session-handoff-2026-08-12", "artifact_kind": "report", "project": "paulshaclaw",
                "tags": [], "body": "本次修改僅限 README（alpha）。\nsession 結束時尚未 commit。\n",
                "source_fragment_indices": [0], "relations": []}])), skill_text="SKILL", known_projects=["paulshaclaw"])
            pipeline.run(root, config=cfg, config_hash=h, now="2026-08-25T00:00:00Z", promoter=promoter)
            note = next((root / "knowledge" / "paulshaclaw").glob("*.md"))
            fm, _ = pipeline._parse_frontmatter(note.read_text(encoding="utf-8"))
            self.assertEqual(fm["memory_layer"], "knowledge")
            self.assertNotIn("episodic_reason", fm)


_RAW_TITLED = """---
memory_layer: inbox
project: paulshaclaw
source_agent: claude
source_session: s1
source_artifact: research
captured_at: "2026-05-31T00:00:00Z"
title: "修正啟動鏈"
provenance:
  repo: paulshaclaw
  commit: c
  path: docs/x.md
---
# Topic A
alpha body
# Topic B
beta body
"""


def _seed_raw_titled(root: Path) -> Path:
    raw = root / "inbox" / "research" / "claude" / "2026-05-31" / "s1.md"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text(_RAW_TITLED, encoding="utf-8")
    return raw


class LLMPromoteEndToEndTests(unittest.TestCase):
    def test_llm_promote_persists_titles_in_frontmatter(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw_titled(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            skill_text = "TITLE-SKILL"
            promoter = llm_promoter.LLMPromoter(
                FakeAgentClient(
                    '[{"title":"OOM 風險","artifact_kind":"report","project":"paulshaclaw",'
                    '"tags":["oom"],"body":"distilled body","source_fragment_indices":[0,1],'
                    '"relations":[]}]'
                ),
                skill_text=skill_text,
                known_projects=["paulshaclaw"],
                model="fake-llm",
            )

            result = pipeline.run(
                root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z", promoter=promoter
            )

            self.assertEqual(result["summary"]["slices"], 1)
            self.assertEqual(processing.state_of(root, "claude:s1"), "promoted")
            written = list((root / "knowledge" / "paulshaclaw").rglob("*.md"))
            self.assertEqual(len(written), 1)
            fm, _ = fio.read(written[0].read_text(encoding="utf-8"))
            self.assertEqual(fm["session_title"], "修正啟動鏈")
            self.assertEqual(fm["atom_title"], "OOM 風險")
            self.assertEqual(fm["distilled_from"], "claude:s1")

            promoted_event = processing.read_events(root)[-1]
            self.assertEqual(promoted_event["promoter"], "llm")
            self.assertEqual(promoted_event["model"], "fake-llm")
            self.assertEqual(
                promoted_event["skill_hash"],
                hashlib.sha256(skill_text.encode("utf-8")).hexdigest(),
            )

    def test_llm_promote_fail_closed_leaves_session_split_and_writes_no_slices(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw_titled(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            promoter = llm_promoter.LLMPromoter(
                FakeAgentClient("not valid json at all"),
                skill_text="BROKEN-SKILL",
                known_projects=["paulshaclaw"],
                model="fake-llm",
            )

            result = pipeline.run(
                root, config=cfg, config_hash=h, now="2026-05-31T03:00:00Z", promoter=promoter
            )

            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            self.assertEqual(list((root / "knowledge").rglob("*.md")), [])
            self.assertEqual(result["summary"]["slices"], 0)
            self.assertTrue(any("parked" in warning for warning in result["warnings"]))


class TitleRepairAgent(agent_exec.AgentClient):
    """依 prompt 內容回應：標題修正回 repairs[原標題]，其餘回該 session 的 findings。

    值為 Exception 時丟出，模擬呼叫模型失敗。
    """

    def __init__(self, findings: dict[str, list[dict]], repairs: dict[str, str | Exception]) -> None:
        self.findings = findings
        self.repairs = repairs
        self.calls = 0

    def run(self, prompt: str) -> str:
        self.calls += 1
        if prompt.startswith("只輸出一個具體的繁體中文知識原子標題"):
            original = prompt.split("原標題：", 1)[1].split("\n", 1)[0]
            reply = self.repairs[original]
        else:
            reply = json.dumps(next(v for marker, v in self.findings.items() if marker in prompt))
        if isinstance(reply, Exception):
            raise reply
        return reply


def _finding(title: str, body: str, *, index: int = 0, relates_to: tuple[str, ...] = ()) -> dict:
    return {
        "title": title, "artifact_kind": "report", "project": "paulshaclaw", "tags": [],
        "body": body, "source_fragment_indices": [index],
        "relations": [{"type": "relates_to", "target_title": target} for target in relates_to],
    }


class DropUnrepairableTitleTests(unittest.TestCase):
    """議題 210：標題修正後仍不合格時只丟那一則，不擱置整個 session。"""

    def _promoter(self, root: Path, agent: TitleRepairAgent) -> llm_promoter.LLMPromoter:
        return llm_promoter.LLMPromoter(
            agent_exec.CachingAgentClient(agent, root / "runtime" / "cache" / "atomize"),
            skill_text="DROP-TITLE-SKILL", known_projects=["paulshaclaw"], model="fake-llm",
        )

    def _run(self, root: Path, promoter, *, now: str = "2026-05-31T03:00:00Z", dry_run: bool = False):
        cfg, h = atomizer_config.load_config(override_path=None)
        return pipeline.run(
            root, config=cfg, config_hash=h, now=now, promoter=promoter, dry_run=dry_run)

    def _titles(self, root: Path) -> list[str]:
        return sorted(
            fio.read(path.read_text(encoding="utf-8"))[0]["title"]
            for path in (root / "knowledge").rglob("*.md")
        )

    def test_only_the_bad_title_is_dropped_and_recorded(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            agent = TitleRepairAgent(
                {"alpha body": [
                    _finding("第一則具體標題", "alpha body one"),
                    _finding("overview", "beta body dropped", index=1),
                    _finding("todo", "beta body repaired", index=1),
                ]},
                {"overview": "task-cockpit-swap", "todo": "修正後的具體標題"},
            )

            result = self._run(root, self._promoter(root, agent))

            self.assertEqual(self._titles(root), ["修正後的具體標題", "第一則具體標題"])
            event = processing.fold_events(root)["claude:s1"]
            self.assertEqual(event["state"], "promoted")
            self.assertEqual(event["accepted_slices"], 2)
            self.assertEqual(event["dropped_findings"], [{
                "title": "overview", "repaired_title": "task-cockpit-swap",
                "reason": "generic-title", "source_fragments": [1],
            }])
            self.assertNotIn("beta body dropped", processing.processing_path(root).read_text(encoding="utf-8"))
            self.assertEqual(result["summary"]["slices"], 2)
            self.assertEqual(result["summary"]["title_dropped"], 1)
            self.assertEqual(len(result["warnings"]), 1)
            self.assertIn("claude:s1: dropped 1 finding(s)", result["warnings"][0])
            self.assertEqual(list((root / "inbox" / "_slices").rglob("*.md")), [])

    def test_blank_repair_is_dropped_too(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            agent = TitleRepairAgent(
                {"alpha body": [_finding("具體標題", "alpha body"), _finding("overview", "beta body")]},
                {"overview": '{"name":"no title field"}'},
            )

            self._run(root, self._promoter(root, agent))

            self.assertEqual(self._titles(root), ["具體標題"])
            event = processing.fold_events(root)["claude:s1"]
            self.assertEqual([d["repaired_title"] for d in event["dropped_findings"]], [""])

    def test_clean_session_event_has_no_dropped_field(self):
        """同一個 promoter 會處理多個 session，前一個的紀錄不得帶到下一個。"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            _seed_raw_s2(root)
            agent = TitleRepairAgent(
                {"alpha body": [_finding("具體標題", "alpha body"), _finding("overview", "beta body")],
                 "gamma body": [_finding("另一則標題", "gamma body")]},
                {"overview": "task"},
            )

            result = self._run(root, self._promoter(root, agent))

            events = processing.fold_events(root)
            self.assertEqual(len(events["claude:s1"]["dropped_findings"]), 1)
            self.assertEqual(events["claude:s2"]["state"], "promoted")
            self.assertNotIn("dropped_findings", events["claude:s2"])
            self.assertEqual(result["summary"]["title_dropped"], 1)

    def test_relation_to_dropped_finding_leaves_no_edge(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            agent = TitleRepairAgent(
                {"alpha body": [
                    _finding("甲筆記", "alpha body one", relates_to=("overview", "乙筆記")),
                    _finding("overview", "beta body dropped", index=1, relates_to=("甲筆記",)),
                    _finding("乙筆記", "beta body two", index=1),
                ]},
                {"overview": "report"},
            )

            self._run(root, self._promoter(root, agent))

            self.assertEqual(processing.state_of(root, "claude:s1"), "promoted")
            published = {
                f"slice:{fio.read(path.read_text(encoding='utf-8'))[0]['slice_id']}"
                for path in (root / "knowledge").rglob("*.md")
            }
            edges = relations.read_edges(root)
            self.assertEqual(len([e for e in edges if e["type"] == "relates_to"]), 1)
            slice_nodes = {
                node for e in edges for node in (e["from"], e["to"]) if node.startswith("slice:")}
            self.assertEqual(slice_nodes, published)

    def test_session_with_only_bad_titles_is_parked(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            agent = TitleRepairAgent(
                {"alpha body": [_finding("overview", "alpha body"), _finding("todo", "beta body")]},
                {"overview": "report", "todo": "task"},
            )

            result = self._run(root, self._promoter(root, agent))

            event = processing.fold_events(root)["claude:s1"]
            self.assertEqual(event["state"], "parked")
            self.assertEqual(event["failure_category"], "invalid_output")
            self.assertEqual(event["error"], "generic title repair did not produce a specific title")
            self.assertEqual(self._titles(root), [])
            self.assertEqual(len(list((root / "inbox" / "_slices").rglob("*.md"))), 2)
            self.assertEqual(result["summary"]["title_dropped"], 0)

    def test_repair_call_failure_parks_then_requeue_publishes(self):
        """呼叫模型失敗可重試，不得當成標題不合格；requeue 後已判定的那一則結果不變。"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            agent = TitleRepairAgent(
                {"alpha body": [
                    _finding("overview", "alpha body dropped"),
                    _finding("todo", "beta body repaired", index=1),
                    _finding("具體標題", "beta body fine", index=1),
                ]},
                {"overview": "report", "todo": agent_exec.AgentTransientError("agent timed out")},
            )
            promoter = self._promoter(root, agent)

            result = self._run(root, promoter)

            event = processing.fold_events(root)["claude:s1"]
            self.assertEqual(event["state"], "parked")
            self.assertEqual(event["failure_category"], "transient")
            self.assertEqual(event["error"], "generic title repair failed: AgentTransientError")
            self.assertEqual(self._titles(root), [])
            self.assertEqual(result["summary"]["title_dropped"], 0)

            agent.repairs = {"overview": "不應再問一次", "todo": "修正後的具體標題"}
            requeue.requeue(root, session_key="claude:s1", now="2026-05-31T04:00:00Z")
            self._run(root, promoter, now="2026-05-31T05:00:00Z")

            event = processing.fold_events(root)["claude:s1"]
            self.assertEqual(event["state"], "promoted")
            self.assertEqual(
                [(d["title"], d["repaired_title"]) for d in event["dropped_findings"]],
                [("overview", "report")])
            self.assertEqual(self._titles(root), ["修正後的具體標題", "具體標題"])

    def test_rerun_from_cache_gives_the_same_result(self):
        """發布前中斷後重跑：全部命中快取，丟棄與修正結果都相同。"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            agent = TitleRepairAgent(
                {"alpha body": [
                    _finding("overview", "alpha body dropped"),
                    _finding("todo", "beta body repaired", index=1),
                    _finding("report", "beta body dropped", index=1),
                ]},
                {"overview": "task", "todo": "修正後的具體標題", "report": "untitled"},
            )
            with mock.patch.object(pipeline, "_publish_session", side_effect=RuntimeError("crash")):
                with self.assertRaises(RuntimeError):
                    self._run(root, self._promoter(root, agent))
            calls = agent.calls
            self.assertEqual(calls, 4)

            result = self._run(root, self._promoter(root, agent), now="2026-05-31T04:00:00Z")

            self.assertEqual(agent.calls, calls)
            self.assertEqual(self._titles(root), ["修正後的具體標題"])
            self.assertEqual(
                [(d["title"], d["repaired_title"]) for d in
                 processing.fold_events(root)["claude:s1"]["dropped_findings"]],
                [("overview", "task"), ("report", "untitled")])
            self.assertEqual(result["summary"]["title_dropped"], 2)

    def test_dry_run_counts_without_writing_ledger(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            agent = TitleRepairAgent(
                {"alpha body": [_finding("具體標題", "alpha body"), _finding("overview", "beta body")]},
                {"overview": "report"},
            )

            result = self._run(root, self._promoter(root, agent), dry_run=True)

            self.assertEqual(result["summary"]["slices"], 1)
            self.assertEqual(result["summary"]["title_dropped"], 1)
            self.assertFalse(processing.processing_path(root).exists())
            # 有內容損失就要有警告，dream 才會判為 partial；預覽沒寫 ledger，不得叫人去查 ledger
            dropped = [w for w in result["warnings"] if "stayed generic after repair" in w]
            self.assertEqual(len(dropped), 1)
            self.assertTrue(dropped[0].startswith("dry_run "))
            self.assertNotIn("ledger", dropped[0])

    def test_dropped_titles_are_redacted_in_ledgers(self):
        secret = "ghp_" + "A1b2C3d4" * 5
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            title = f"task-{secret}"
            agent = TitleRepairAgent(
                {"alpha body": [_finding("具體標題", "alpha body"), _finding(title, "beta body")]},
                {title: "report"},
            )

            result = self._run(root, self._promoter(root, agent))

            self.assertEqual(result["summary"]["title_dropped"], 1)
            for ledger in (root / "runtime" / "ledger").glob("*.jsonl"):
                self.assertNotIn(secret, ledger.read_text(encoding="utf-8"), ledger.name)
            self.assertNotIn(secret, "".join(result["warnings"]))


class ReimportOverwriteTests(unittest.TestCase):
    def test_reimport_overwrites_renamed_file_no_duplicate(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            kdir = root / "knowledge" / "paulshaclaw"
            kdir.mkdir(parents=True)
            # simulate a moc-renamed existing slice
            existing = kdir / "alpha--sl-xyz.md"
            existing.write_text("---\nslice_id: sl-xyz\nmemory_layer: knowledge\nproject: paulshaclaw\n---\nOLD\n", encoding="utf-8")
            # atomize must resolve the write path for slice_id sl-xyz to the existing renamed file
            from paulsha_hippo.atomizer import pipeline
            resolved = pipeline._knowledge_path_for(root, "paulshaclaw", "sl-xyz")
            self.assertEqual(resolved, existing)
            # and for a brand-new slice_id it falls back to <slice_id>.md
            fresh = pipeline._knowledge_path_for(root, "paulshaclaw", "sl-new")
            self.assertEqual(fresh.name, "sl-new.md")


class PromoteFailureCacheRecoveryTests(unittest.TestCase):
    """#174: failed LLM promotion must not leave a replayable poisoned cache behind."""

    def _cached_llm_promoter(
        self, root: Path, outputs: list[str | Exception]
    ) -> tuple[ScriptedAgentClient, llm_promoter.LLMPromoter]:
        inner = ScriptedAgentClient(outputs)
        cached = agent_exec.CachingAgentClient(
            inner,
            root / "runtime" / "cache" / "atomize",
        )
        promoter = llm_promoter.LLMPromoter(
            cached,
            skill_text="RECOVERY-SKILL",
            known_projects=["paulshaclaw"],
            model="fake-llm",
        )
        return inner, promoter

    def _split_and_cache_key(self, root: Path, cfg, h) -> str:
        split_warnings: list[str] = []
        pipeline._split_pass(root, cfg, h, "2026-07-02T02:00:00Z", False, split_warnings)
        fragments = [
            pipeline._read_fragment(path)
            for path in sorted((root / "inbox" / "_slices").rglob("*.md"))
        ]
        fragments = [fragment for fragment in fragments if fragment is not None]
        return llm_promoter.LLMPromoter.cache_key_for_fragments(fragments)

    def test_promote_error_clears_poisoned_cache(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            inner, promoter = self._cached_llm_promoter(root, ["chatter, not json"])

            result = pipeline.run(
                root,
                config=cfg,
                config_hash=h,
                now="2026-07-02T03:00:00Z",
                promoter=promoter,
            )

            self.assertEqual(inner.calls, 2)
            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            self.assertTrue(any("parked" in warning for warning in result["warnings"]))
            self.assertEqual(
                list((root / "runtime" / "cache" / "atomize").glob("*.json")),
                [],
            )

    def test_promote_retry_reinvokes_llm_and_recovers(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            inner, promoter = self._cached_llm_promoter(
                root,
                ["chatter, not json", _VALID_ONE_SLICE],
            )

            result1 = pipeline.run(
                root,
                config=cfg,
                config_hash=h,
                now="2026-07-02T03:00:00Z",
                promoter=promoter,
            )

            result2 = pipeline.run(
                root,
                config=cfg,
                config_hash=h,
                now="2026-07-02T04:00:00Z",
                promoter=promoter,
            )

            self.assertEqual(inner.calls, 2)
            self.assertEqual(processing.state_of(root, "claude:s1"), "promoted")
            self.assertEqual(result1["summary"]["slices"], 1)
            self.assertEqual(result2["summary"]["slices"], 0)

    def test_non_llm_promoter_failure_does_not_touch_cache_dir(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            cache_dir = root / "runtime" / "cache" / "atomize"
            cache_dir.mkdir(parents=True)
            sentinel = cache_dir / "keep.json"
            sentinel.write_text("keep", encoding="utf-8")

            pipeline.run(
                root,
                config=cfg,
                config_hash=h,
                now="2026-07-02T03:00:00Z",
                promoter=ExplodingPromoter(fail_session="s1"),
            )

            self.assertEqual(processing.state_of(root, "claude:s1"), "split")
            self.assertTrue(sentinel.exists())
            self.assertEqual(sorted(path.name for path in cache_dir.iterdir()), ["keep.json"])

    def test_transient_failures_consume_budget_and_park_after_limit(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            inner, promoter = self._cached_llm_promoter(
                root,
                [agent_exec.AgentTransientError("agent timed out after 600s")] * 7,
            )

            result = pipeline.run(
                root,
                config=cfg,
                config_hash=h,
                now="2026-07-10T00:00:00Z",
                promoter=promoter,
            )

            cache_dir = root / "runtime" / "cache" / "atomize"
            self.assertIsNotNone(result)
            self.assertEqual(inner.calls, 2)
            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            self.assertEqual(list(cache_dir.glob("*.retries")), [])
            self.assertEqual(list(cache_dir.glob("*.json")), [])
            self.assertTrue(any("parked" in warning for warning in result["warnings"]))
            evidence = root / "runtime" / "queue" / "_failed" / "claude__s1.json"
            self.assertTrue(evidence.exists())
            payload = json.loads(evidence.read_text(encoding="utf-8"))
            self.assertEqual(payload["failure_category"], "transient")
            self.assertEqual(payload["attempts"], 2)
            # split fragments 保留（requeue 重試素材）
            self.assertEqual(len(list((root / "inbox" / "_slices").rglob("*.md"))), 2)

            # parked 不再佔下一輪預算：不重呼叫 LLM、無新警告
            result2 = pipeline.run(
                root, config=cfg, config_hash=h,
                now="2026-07-10T06:00:00Z", promoter=promoter,
            )
            self.assertEqual(inner.calls, 2)
            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            self.assertFalse(any("claude:s1" in w for w in result2["warnings"]))

    def test_transient_then_invalid_then_valid_recovers_within_budget(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            inner, promoter = self._cached_llm_promoter(
                root,
                [agent_exec.AgentTransientError("agent timed out after 600s")] * 2
                + ["chatter, not json", _VALID_ONE_SLICE],
            )

            cache_dir = root / "runtime" / "cache" / "atomize"
            result3 = pipeline.run(
                root, config=cfg, config_hash=h,
                now="2026-07-10T00:00:00Z", promoter=promoter,
            )
            retries = list(cache_dir.glob("*.retries"))
            self.assertEqual(inner.calls, 2)
            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            self.assertEqual(retries, [])
            self.assertEqual(list(cache_dir.glob("*.json")), [])
            self.assertTrue(any("parked" in warning for warning in result3["warnings"]))

            result4 = pipeline.run(
                root, config=cfg, config_hash=h,
                now="2026-07-10T03:00:00Z", promoter=promoter,
            )
            self.assertEqual(inner.calls, 2)
            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            self.assertEqual(result4["summary"]["slices"], 0)
            self.assertEqual(list(cache_dir.glob("*.retries")), [])

    def test_retry_counter_increments_and_cache_cleared_within_budget(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            inner, promoter = self._cached_llm_promoter(root, ["chatter, not json"])

            pipeline.run(
                root,
                config=cfg,
                config_hash=h,
                now="2026-07-02T03:00:00Z",
                promoter=promoter,
            )

            cache_dir = root / "runtime" / "cache" / "atomize"
            retries = list(cache_dir.glob("*.retries"))
            self.assertEqual(inner.calls, 2)
            self.assertEqual(retries, [])
            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            self.assertEqual(list(cache_dir.glob("*.json")), [])

    def test_exhausted_budget_evicts_cache_and_parks_session(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            cache_dir = root / "runtime" / "cache" / "atomize"
            cache_dir.mkdir(parents=True)
            cache_key = self._split_and_cache_key(root, cfg, h)
            (cache_dir / f"{cache_key}.retries").write_text("5", encoding="utf-8")
            inner, promoter = self._cached_llm_promoter(root, ["chatter, not json"])

            result = pipeline.run(
                root, config=cfg, config_hash=h,
                now="2026-07-10T04:00:00Z", promoter=promoter,
            )

            self.assertEqual(inner.calls, 2)
            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            self.assertEqual(list(cache_dir.glob("*.json")), [])
            self.assertEqual(list(cache_dir.glob("*.retries")), [])
            self.assertTrue(any("parked" in warning for warning in result["warnings"]))
            evidence = root / "runtime" / "queue" / "_failed" / "claude__s1.json"
            payload = json.loads(evidence.read_text(encoding="utf-8"))
            self.assertEqual(payload["failure_category"], "invalid_output")
            self.assertEqual(payload["attempts"], 2)
            self.assertEqual(payload["cache_key"], cache_key)
            # 原始模型輸出可能回顯 private prompt；證據只留不可逆摘要。
            self.assertNotIn("last_output_excerpt", payload)
            self.assertEqual(payload["last_output_bytes"], len("chatter, not json".encode()))
            self.assertEqual(len(payload["last_output_sha256"]), 64)
            # split fragments 保留
            self.assertEqual(len(list((root / "inbox" / "_slices").rglob("*.md"))), 2)

            result2 = pipeline.run(
                root, config=cfg, config_hash=h,
                now="2026-07-10T05:00:00Z", promoter=promoter,
            )
            self.assertEqual(inner.calls, 2)
            self.assertFalse(any("claude:s1" in w for w in result2["warnings"]))

    def test_successful_promotion_removes_retry_sidecar(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            cache_dir = root / "runtime" / "cache" / "atomize"
            cache_dir.mkdir(parents=True)
            cache_key = self._split_and_cache_key(root, cfg, h)
            sidecar = cache_dir / f"{cache_key}.retries"
            sidecar.write_text("3", encoding="utf-8")
            inner, promoter = self._cached_llm_promoter(root, [_VALID_ONE_SLICE])

            result = pipeline.run(
                root,
                config=cfg,
                config_hash=h,
                now="2026-07-02T04:00:00Z",
                promoter=promoter,
            )

            self.assertEqual(inner.calls, 1)
            self.assertEqual(processing.state_of(root, "claude:s1"), "promoted")
            self.assertEqual(result["summary"]["slices"], 1)
            self.assertFalse(sidecar.exists())
            self.assertEqual(list(cache_dir.glob("*.json")), [])

    def test_dry_run_existing_split_session_leaves_retry_budget_and_cache_untouched(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            cache_dir = root / "runtime" / "cache" / "atomize"
            cache_dir.mkdir(parents=True)
            cache_key = self._split_and_cache_key(root, cfg, h)
            cache_path = cache_dir / f"{cache_key}.json"
            sidecar = cache_dir / f"{cache_key}.retries"
            cache_path.write_text("chatter, not json", encoding="utf-8")
            sidecar.write_text("1", encoding="utf-8")
            inner, promoter = self._cached_llm_promoter(root, [_VALID_ONE_SLICE])

            pipeline.run(
                root,
                config=cfg,
                config_hash=h,
                now="2026-07-02T05:00:00Z",
                promoter=promoter,
                dry_run=True,
            )

            self.assertEqual(inner.calls, 0)
            self.assertTrue(cache_path.exists())
            self.assertEqual(sidecar.read_text(encoding="utf-8").strip(), "1")
            self.assertEqual(processing.state_of(root, "claude:s1"), "split")

    def test_backend_unavailable_parks_immediately_without_retry(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            inner, promoter = self._cached_llm_promoter(
                root,
                [agent_exec.AgentUnavailableError("agent command not found: claude")] * 2,
            )

            result = pipeline.run(
                root, config=cfg, config_hash=h,
                now="2026-07-10T00:00:00Z", promoter=promoter,
            )

            self.assertEqual(inner.calls, 1)
            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            self.assertTrue(any("parked" in warning for warning in result["warnings"]))
            event = processing.read_events(root)[-1]
            self.assertEqual(event["failure_category"], "backend_unavailable")
            evidence = root / "runtime" / "queue" / "_failed" / "claude__s1.json"
            payload = json.loads(evidence.read_text(encoding="utf-8"))
            self.assertEqual(payload["failure_category"], "backend_unavailable")
            self.assertEqual(len(list((root / "inbox" / "_slices").rglob("*.md"))), 2)

            pipeline.run(
                root, config=cfg, config_hash=h,
                now="2026-07-10T01:00:00Z", promoter=promoter,
            )
            self.assertEqual(inner.calls, 1)  # parked 不佔下一輪預算

    def test_parked_session_raw_reappearance_is_not_resplit(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            inner, promoter = self._cached_llm_promoter(
                root,
                [agent_exec.AgentUnavailableError("agent command not found: claude")],
            )
            pipeline.run(
                root, config=cfg, config_hash=h,
                now="2026-07-10T00:00:00Z", promoter=promoter,
            )
            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")

            raw = _seed_raw(root)  # 模擬同 session 重複 import
            result = pipeline.run(
                root, config=cfg, config_hash=h,
                now="2026-07-10T01:00:00Z", promoter=promoter,
            )
            self.assertTrue(raw.exists())  # 未被 re-split／archive
            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            self.assertEqual(result["summary"]["split_sessions"], 0)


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


class ParkEvidenceRedactionTests(unittest.TestCase):
    """#15 review F1：parked 證據與 processing ledger 不得留 credential 副本。"""

    def test_park_session_redacts_error_and_withholds_raw_model_output(self):
        secret_err = "ghp_" + "A1b2C3d4" * 5
        secret_out = "sk-ant-" + "a1B2c3D4" * 4
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_key = "claude:s1__" + "a" * 64
            cache_dir = root / "runtime" / "cache" / "atomize"
            cache_dir.mkdir(parents=True)
            (cache_dir / f"{cache_key}.json").write_text(
                f"model chatter\napi_key = {secret_out}\ntail line",
                encoding="utf-8",
            )

            pipeline._park_session(
                root, session_key="claude:s1", category="backend_unavailable",
                attempts=0, cache_key=cache_key,
                error_text=f"HTTP 401: Authorization: Bearer {secret_err}",
                now="2026-07-10T00:00:00Z", config_hash="h",
            )

            evidence_path = root / "runtime" / "queue" / "_failed" / "claude__s1.json"
            evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
            self.assertNotIn(secret_err, evidence["error"])
            self.assertIn("REDACTED", evidence["error"])
            self.assertNotIn("last_output_excerpt", evidence)
            self.assertEqual(len(evidence["last_output_sha256"]), 64)
            self.assertGreater(evidence["last_output_bytes"], 0)

            ledger_blob = processing.processing_path(root).read_text(encoding="utf-8")
            self.assertNotIn(secret_err, ledger_blob)
            self.assertNotIn(secret_out, ledger_blob)

    def test_global_disable_rules_override_cannot_weaken_park_evidence(self):
        """Codex 複驗 blocking：override 全域 disable_rules 停用規則後，parked 證據
        與 processing ledger 的強制 scrub 不得弱化——credential 原文仍不得落
        _failed/*.json 與 processing.jsonl。"""
        secret_err = "ghp_" + "A1b2C3d4" * 5
        secret_out = "sk-ant-" + "a1B2c3D4" * 4
        rule_ids = ["github_pat", "openai_key", "anthropic_key", "bearer_token", "jwt"]
        with _global_disable_rules_override(rule_ids), TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_key = "claude:s1__" + "a" * 64
            cache_dir = root / "runtime" / "cache" / "atomize"
            cache_dir.mkdir(parents=True)
            (cache_dir / f"{cache_key}.json").write_text(
                f"api_key = {secret_out}", encoding="utf-8"
            )

            pipeline._park_session(
                root, session_key="claude:s1", category="backend_unavailable",
                attempts=0, cache_key=cache_key,
                error_text=f"HTTP 401: Authorization: Bearer {secret_err}",
                now="2026-07-10T00:00:00Z", config_hash="h",
            )

            evidence_blob = (
                root / "runtime" / "queue" / "_failed" / "claude__s1.json"
            ).read_text(encoding="utf-8")
            self.assertNotIn(secret_err, evidence_blob)
            self.assertNotIn(secret_out, evidence_blob)
            self.assertIn("REDACTED", evidence_blob)

            ledger_blob = processing.processing_path(root).read_text(encoding="utf-8")
            self.assertNotIn(secret_err, ledger_blob)
            self.assertNotIn(secret_out, ledger_blob)

    def test_promote_failure_with_credential_never_lands_anywhere(self):
        secret = "ghp_" + "Q9w8E7r6" * 5
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            inner = ScriptedAgentClient([
                agent_exec.AgentUnavailableError(
                    f"backend rejected: Authorization: Bearer {secret}"
                ),
            ])
            cached = agent_exec.CachingAgentClient(
                inner, root / "runtime" / "cache" / "atomize"
            )
            promoter = llm_promoter.LLMPromoter(
                cached, skill_text="REDACT-SKILL",
                known_projects=["paulshaclaw"], model="fake-llm",
            )

            result = pipeline.run(root, config=cfg, config_hash=h,
                                  now="2026-07-10T00:00:00Z", promoter=promoter)

            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            ledger_blob = processing.processing_path(root).read_text(encoding="utf-8")
            self.assertNotIn(secret, ledger_blob)
            evidence_path = root / "runtime" / "queue" / "_failed" / "claude__s1.json"
            self.assertNotIn(secret, evidence_path.read_text(encoding="utf-8"))
            # pipeline warnings 進 dream ledger／journald：同樣不得殘留
            self.assertFalse(any(secret in warning for warning in result["warnings"]))


class ParkSplitSessionsTests(unittest.TestCase):
    """#15 review F2：atomizer 初始化失敗時 eligible split sessions 立即 park。"""

    def test_parks_only_split_sessions_with_evidence(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            processing.append_state(root, session_key="claude:a", state="split",
                                    now="2026-07-10T00:00:00Z", config_hash="h")
            processing.append_state(root, session_key="claude:b", state="promoted",
                                    now="2026-07-10T00:00:01Z", config_hash="h")
            processing.append_state(root, session_key="codex:c", state="split",
                                    now="2026-07-10T00:00:02Z", config_hash="h")
            processing.append_state(root, session_key="claude:d", state="parked",
                                    now="2026-07-10T00:00:03Z", config_hash="h",
                                    failure_category="transient", attempts=6,
                                    cache_key="", error="old")

            parked = pipeline.park_split_sessions(
                root, error_text="atomizer config invalid: agent_exec.command must be list",
                now="2026-07-10T01:00:00Z", config_hash="unavailable",
            )

            self.assertEqual(parked, ["claude:a", "codex:c"])
            self.assertEqual(processing.state_of(root, "claude:a"), "parked")
            self.assertEqual(processing.state_of(root, "codex:c"), "parked")
            self.assertEqual(processing.state_of(root, "claude:b"), "promoted")
            event = processing.fold_events(root)["claude:a"]
            self.assertEqual(event["failure_category"], "backend_unavailable")
            self.assertEqual(event["attempts"], 0)
            self.assertIn("agent_exec.command must be list", event["error"])
            for name in ("claude__a.json", "codex__c.json"):
                self.assertTrue(
                    (root / "runtime" / "queue" / "_failed" / name).exists()
                )

    def test_park_clears_residual_cache_and_retry_sidecar_with_real_attempts(self):
        """#15 review blocking：init 失敗 park 路徑必須清除 session 殘留的
        LLM cache／retry sidecar，且證據記真實 cache_key／attempts（spec §3.1
        「進 parked 即淘汰」無條件成立）——否則 requeue 後繼承過期 retry 計數，
        殘留 attempts=5 時再 1 次失敗即重新 park。"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            processing.append_state(root, session_key="claude:a", state="split",
                                    now="2026-07-10T00:00:00Z", config_hash="h")
            cache_key = "claude:a__" + "a" * 64
            cache_dir = root / "runtime" / "cache" / "atomize"
            cache_dir.mkdir(parents=True)
            (cache_dir / f"{cache_key}.json").write_text("poison output", encoding="utf-8")
            (cache_dir / f"{cache_key}.retries").write_text("5", encoding="utf-8")

            parked = pipeline.park_split_sessions(
                root, error_text="promoter init failed",
                now="2026-07-10T01:00:00Z", config_hash="unavailable",
            )

            self.assertEqual(parked, ["claude:a"])
            self.assertFalse((cache_dir / f"{cache_key}.json").exists())
            self.assertFalse((cache_dir / f"{cache_key}.retries").exists())
            event = processing.fold_events(root)["claude:a"]
            self.assertEqual(event["cache_key"], cache_key)
            self.assertEqual(event["attempts"], 5)
            evidence = json.loads(
                (root / "runtime" / "queue" / "_failed" / "claude__a.json")
                .read_text(encoding="utf-8")
            )
            self.assertEqual(evidence["cache_key"], cache_key)
            self.assertEqual(evidence["attempts"], 5)
            self.assertNotIn("last_output_excerpt", evidence)
            self.assertEqual(evidence["last_output_bytes"], len("poison output".encode()))
            self.assertEqual(len(evidence["last_output_sha256"]), 64)

    def test_park_clears_all_cache_key_variants_but_not_other_sessions(self):
        """殘留多個 cache_key 變體時全數清除（主變體取 attempts 最大者落證據）；
        session 名含 `__` 的鄰居 sidecar 不得被 prefix glob 誤刪。"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            processing.append_state(root, session_key="claude:a", state="split",
                                    now="2026-07-10T00:00:00Z", config_hash="h")
            cache_dir = root / "runtime" / "cache" / "atomize"
            cache_dir.mkdir(parents=True)
            stale = "claude:a__" + "b" * 64    # 只剩毒快取、無 retry 計數的舊變體
            active = "claude:a__" + "c" * 64   # 帶 retry 計數的變體
            (cache_dir / f"{stale}.json").write_text("old", encoding="utf-8")
            (cache_dir / f"{active}.json").write_text("new", encoding="utf-8")
            (cache_dir / f"{active}.retries").write_text("3", encoding="utf-8")
            neighbor = "claude:a__b__" + "d" * 64  # 別的 session（名為 a__b）
            (cache_dir / f"{neighbor}.retries").write_text("2", encoding="utf-8")

            pipeline.park_split_sessions(
                root, error_text="boom", now="2026-07-10T01:00:00Z",
                config_hash="unavailable",
            )

            for name in (f"{stale}.json", f"{active}.json", f"{active}.retries"):
                self.assertFalse((cache_dir / name).exists(), name)
            self.assertTrue((cache_dir / f"{neighbor}.retries").exists())
            event = processing.fold_events(root)["claude:a"]
            self.assertEqual(event["cache_key"], active)
            self.assertEqual(event["attempts"], 3)

    def test_requeued_session_gets_fresh_retry_budget_after_init_failure_park(self):
        """park → requeue 後使用全新的 bounded two-attempt budget。"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_raw(root)
            cfg, h = atomizer_config.load_config(override_path=None)
            promoter = llm_promoter.LLMPromoter(
                ScriptedAgentClient(
                    [agent_exec.AgentExecError("boom")] * 2
                ),
                skill_text="SKILL", known_projects=["paulshaclaw"], model="fake-llm",
            )
            pipeline.run(root, config=cfg, config_hash=h,
                         now="2026-07-10T00:00:00Z", promoter=promoter)
            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            event = processing.fold_events(root)["claude:s1"]
            self.assertEqual(event["attempts"], 2)

            # 修復後 requeue 回 split，再遇 1 次 transient 失敗
            processing.append_state(root, session_key="claude:s1", state="split",
                                    now="2026-07-10T02:00:00Z", config_hash=h,
                                    requeued_from="parked")
            retry_promoter = llm_promoter.LLMPromoter(
                ScriptedAgentClient([agent_exec.AgentExecError("boom again")] * 2),
                skill_text="SKILL", known_projects=["paulshaclaw"], model="fake-llm",
            )
            pipeline.run(root, config=cfg, config_hash=h,
                         now="2026-07-10T03:00:00Z", promoter=retry_promoter)

            self.assertEqual(processing.state_of(root, "claude:s1"), "parked")
            event = processing.fold_events(root)["claude:s1"]
            self.assertEqual(event["attempts"], 2)

    def test_second_call_is_noop_for_already_parked(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            processing.append_state(root, session_key="claude:a", state="split",
                                    now="2026-07-10T00:00:00Z", config_hash="h")
            first = pipeline.park_split_sessions(
                root, error_text="boom", now="2026-07-10T01:00:00Z",
                config_hash="unavailable",
            )
            second = pipeline.park_split_sessions(
                root, error_text="boom", now="2026-07-10T02:00:00Z",
                config_hash="unavailable",
            )
            self.assertEqual(first, ["claude:a"])
            self.assertEqual(second, [])
            parked_events = [
                event for event in processing.read_events(root)
                if event.get("state") == "parked"
            ]
            self.assertEqual(len(parked_events), 1)


if __name__ == "__main__":
    unittest.main()
