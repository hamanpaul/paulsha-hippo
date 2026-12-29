from __future__ import annotations

import tempfile
import sys
import unittest
from pathlib import Path
from unittest import mock

from paulsha_hippo.agent_profiles import AgentProfile, ExternalAgentRouter
from paulsha_hippo.atomizer import agent_exec
from paulsha_hippo.atomizer import llm_promoter
from paulsha_hippo.atomizer.agent_exec import FakeAgentClient
from paulsha_hippo.atomizer.config import AtomizerConfig
from paulsha_hippo.atomizer.splitter import Fragment

CFG = AtomizerConfig(
    schema_version="1",
    boundary_patterns=(r"^#{1,6}\s",),
    max_fragment_chars=8000,
    artifact_kind_map={},
    phase_map={},
    default_artifact_kind="report",
    default_phase="review",
)

_TWO = (
    '[{"title":"a","artifact_kind":"report","project":"paulshaclaw","tags":["x"],'
    '"body":"body a","source_fragment_indices":[0],"relations":[]},'
    '{"title":"b","artifact_kind":"plan","project":"paulshaclaw","tags":[],'
    '"body":"body b","source_fragment_indices":[1],"relations":[]}]'
)
_MERGE = (
    '[{"title":"m","artifact_kind":"report","project":"paulshaclaw","tags":[],'
    '"body":"merged body","source_fragment_indices":[0,1],"relations":[]}]'
)


_WITH_RELATIONS = (
    '[{"title":"a","artifact_kind":"report","project":"paulshaclaw","tags":["x"],'
    '"body":"body a","source_fragment_indices":[0],"relations":'
    '[{"type":"mentions","entity":"MTK"}]},'
    '{"title":"b","artifact_kind":"plan","project":"paulshaclaw","tags":[],'
    '"body":"body b","source_fragment_indices":[1],"relations":'
    '[{"type":"relates_to","target_title":"a"}]}]'
)
_OUT_OF_RANGE = (
    '[{"title":"a","artifact_kind":"report","project":"paulshaclaw","tags":[],'
    '"body":"body a","source_fragment_indices":[99],"relations":[]}]'
)


def _frag(index: int) -> Fragment:
    return Fragment(
        project="paulshaclaw",
        source_agent="claude",
        source_session="s1",
        source_artifact="research",
        captured_at="2026-06-02T00:00:00Z",
        provenance={"repo": "r", "commit": "c", "path": "p"},
        fragment_index=index,
        body=f"body {chr(ord('a') + index)}",
    )


def _frag_with(**overrides: object) -> Fragment:
    base = _frag(0)
    data = {
        "project": base.project,
        "source_agent": base.source_agent,
        "source_session": base.source_session,
        "source_artifact": base.source_artifact,
        "captured_at": base.captured_at,
        "provenance": dict(base.provenance),
        "fragment_index": base.fragment_index,
        "body": base.body,
    }
    data.update(overrides)
    return Fragment(**data)


def _promoter(canned: str) -> llm_promoter.LLMPromoter:
    return llm_promoter.LLMPromoter(
        FakeAgentClient(canned),
        skill_text="SKILL",
        known_projects=["paulshaclaw"],
    )


class LLMPromoterTests(unittest.TestCase):
    def test_two_slices(self):
        slices = _promoter(_TWO).promote([_frag(0), _frag(1)], CFG)
        self.assertEqual(len(slices), 2)

    def test_merge_two_fragments_into_one_slice(self):
        slices = _promoter(_MERGE).promote([_frag(0), _frag(1)], CFG)
        self.assertEqual(len(slices), 1)
        self.assertEqual(slices[0].frontmatter["source_fragments"], [0, 1])

    def _promote_with_titles(self, first: str, *repairs: str):
        replies = [_MERGE.replace('"title":"m"', f'"title":"{first}"'), *repairs]
        prompts: list[str] = []

        class ScriptedAgent(FakeAgentClient):
            def run(self, prompt: str) -> str:
                prompts.append(prompt)
                return replies[len(prompts) - 1]

        promoter = llm_promoter.LLMPromoter(
            ScriptedAgent(""), skill_text="SKILL", known_projects=["paulshaclaw"])
        return promoter, prompts

    def test_specific_title_starting_with_task_is_kept_without_repair(self):
        title = "Task Memory 跨卡重複交付無關筆記"
        promoter, prompts = self._promote_with_titles(title)
        slices = promoter.promote([_frag(0), _frag(1)], CFG)
        self.assertEqual([s.frontmatter["title"] for s in slices], [title])
        self.assertEqual(len(prompts), 1)

    def test_generic_title_accepts_repair_that_starts_with_task(self):
        promoter, prompts = self._promote_with_titles("overview", "Task 邊界越界回退")
        slices = promoter.promote([_frag(0), _frag(1)], CFG)
        self.assertEqual([s.frontmatter["title"] for s in slices], ["Task 邊界越界回退"])
        self.assertEqual(len(prompts), 2)

    def test_repair_that_stays_generic_still_fails_closed(self):
        promoter, _ = self._promote_with_titles("overview", "task-cockpit-swap")
        with self.assertRaisesRegex(llm_promoter.PromoteError, "did not produce a specific title"):
            promoter.promote([_frag(0), _frag(1)], CFG)

    def test_no_findings_chunk_plus_only_bad_titles_is_not_no_findings(self):
        replies = iter([
            '{"schema_version":1,"disposition":"no_findings",'
            '"reason":"only acknowledgements","findings":[]}',
            _MERGE.replace('"title":"m"', '"title":"overview"').replace("merged body", "body b"),
            "report",
        ])

        class ScriptedAgent(FakeAgentClient):
            def run(self, prompt: str) -> str:
                return next(replies)

        promoter = llm_promoter.LLMPromoter(
            ScriptedAgent(""), skill_text="SKILL", known_projects=["paulshaclaw"])
        with mock.patch.object(
            llm_promoter.budget, "pack_prompt_chunks", return_value=self._two_chunks()
        ):
            with self.assertRaisesRegex(llm_promoter.PromoteError, "did not produce a specific title"):
                promoter.promote([_frag(0), _frag(1)], CFG)
        self.assertEqual(promoter.last_disposition, "findings")

    def test_bad_title_in_one_chunk_keeps_the_other_chunk(self):
        replies = iter([
            _MERGE.replace('"title":"m"', '"title":"overview"').replace("merged body", "body a"),
            _MERGE.replace("merged body", "body b"),
            "report",
        ])

        class ScriptedAgent(FakeAgentClient):
            def run(self, prompt: str) -> str:
                return next(replies)

        promoter = llm_promoter.LLMPromoter(
            ScriptedAgent(""), skill_text="SKILL", known_projects=["paulshaclaw"])
        with mock.patch.object(
            llm_promoter.budget, "pack_prompt_chunks", return_value=self._two_chunks()
        ):
            slices = promoter.promote([_frag(0), _frag(1)], CFG)
        self.assertEqual([s.title for s in slices], ["m"])
        self.assertEqual([d["title"] for d in promoter.dropped_findings], ["overview"])

    def test_relations_are_preserved(self):
        slices = _promoter(_WITH_RELATIONS).promote([_frag(0), _frag(1)], CFG)
        self.assertEqual(slices[0].relations, ({"type": "mentions", "entity": "MTK"},))
        self.assertEqual(slices[1].relations, ({"type": "relates_to", "target_title": "a"},))

    def test_known_source_project_overrides_model_rehoming(self):
        response = (
            '[{"title":"a","artifact_kind":"report","project":"other-project",'
            '"tags":[],"body":"body a","source_fragment_indices":[0],"relations":[]}]'
        )
        promoter = llm_promoter.LLMPromoter(
            FakeAgentClient(response),
            skill_text="SKILL",
            known_projects=["paulshaclaw", "other-project"],
        )

        slices = promoter.promote([_frag(0)], CFG)

        self.assertEqual(slices[0].frontmatter["project"], "paulshaclaw")

    def test_invalid_output_fails_closed(self):
        with self.assertRaises(llm_promoter.PromoteError):
            _promoter("garbage not json").promote([_frag(0)], CFG)

    def test_empty_legacy_array_fails_closed(self):
        with self.assertRaises(llm_promoter.PromoteError):
            _promoter("[]").promote([_frag(0)], CFG)

    def test_explicit_no_findings_returns_no_slices(self):
        promoter = _promoter(
            '{"schema_version":1,"disposition":"no_findings",'
            '"reason":"only acknowledgements","findings":[]}'
        )
        self.assertEqual(promoter.promote([_frag(0)], CFG), [])
        self.assertEqual(promoter.last_disposition, "no_findings")

    def test_bad_artifact_kind_fails_closed(self):
        bad = (
            '[{"title":"a","artifact_kind":"nope","project":"paulshaclaw","tags":[],'
            '"body":"b","source_fragment_indices":[0],"relations":[]}]'
        )
        with self.assertRaises(llm_promoter.PromoteError):
            _promoter(bad).promote([_frag(0)], CFG)

    def test_out_of_range_source_fragment_index_falls_back_to_whole_session(self):
        # gemma4 stochastically references indices that do not exist; intersect with
        # the valid set rather than nuking the whole (otherwise good) session. When
        # every reference is bogus, attribute to the whole session (a slice needs >=1).
        slices = _promoter(_OUT_OF_RANGE).promote([_frag(0)], CFG)
        self.assertEqual(len(slices), 1)
        self.assertEqual(slices[0].frontmatter["source_fragments"], [0])

    def test_partial_out_of_range_indices_intersected(self):
        partial = (
            '[{"title":"a","artifact_kind":"report","project":"paulshaclaw","tags":[],'
            '"body":"body a","source_fragment_indices":[0,99],"relations":[]}]'
        )
        slices = _promoter(partial).promote([_frag(0), _frag(1)], CFG)
        self.assertEqual(slices[0].frontmatter["source_fragments"], [0])

    def test_mixed_session_input_fails_closed(self):
        fragments = [_frag(0), _frag_with(fragment_index=1, source_session="s2")]
        with self.assertRaises(llm_promoter.PromoteError):
            _promoter(_TWO).promote(fragments, CFG)

    def test_cached_output_is_bound_to_complete_prompt_contract(self):
        calls = {"n": 0}

        class Counting(agent_exec.AgentClient):
            def run(self, prompt: str) -> str:
                calls["n"] += 1
                return _TWO

        with tempfile.TemporaryDirectory() as tmp:
            cached = agent_exec.CachingAgentClient(Counting(), Path(tmp))
            fragments = [_frag(0), _frag(1)]

            llm_promoter.LLMPromoter(
                cached,
                skill_text="SKILL-A",
                known_projects=["paulshaclaw"],
            ).promote(fragments, CFG)
            llm_promoter.LLMPromoter(
                cached,
                skill_text="SKILL-B",
                known_projects=["paulshaclaw", "other-project"],
            ).promote(fragments, CFG)

        self.assertEqual(calls["n"], 2)

    def test_cache_key_changes_when_fragment_index_mapping_changes(self):
        fragments_a = [
            _frag_with(fragment_index=0, body="alpha"),
            _frag_with(fragment_index=1, body="beta"),
        ]
        fragments_b = [
            _frag_with(fragment_index=0, body="beta"),
            _frag_with(fragment_index=1, body="alpha"),
        ]

        self.assertNotEqual(
            llm_promoter.LLMPromoter.cache_key_for_fragments(fragments_a),
            llm_promoter.LLMPromoter.cache_key_for_fragments(fragments_b),
        )

    def test_non_session_input_fails_closed(self):
        with self.assertRaises(llm_promoter.PromoteError):
            _promoter(_TWO).promote(_frag(0), CFG)

    def test_agent_unavailable_maps_to_backend_unavailable_category(self):
        class Unavailable(agent_exec.AgentClient):
            def run(self, prompt: str) -> str:
                raise agent_exec.AgentUnavailableError("agent command not found: claude")

        promoter = llm_promoter.LLMPromoter(
            Unavailable(), skill_text="SKILL", known_projects=["paulshaclaw"]
        )
        with self.assertRaises(llm_promoter.PromoteError) as ctx:
            promoter.promote([_frag(0)], CFG)
        self.assertEqual(ctx.exception.category, "backend_unavailable")

    def test_agent_timeout_maps_to_transient_category(self):
        class Timeout(agent_exec.AgentClient):
            def run(self, prompt: str) -> str:
                raise agent_exec.AgentTransientError("agent timed out after 600s")

        promoter = llm_promoter.LLMPromoter(
            Timeout(), skill_text="SKILL", known_projects=["paulshaclaw"]
        )
        with self.assertRaises(llm_promoter.PromoteError) as ctx:
            promoter.promote([_frag(0)], CFG)
        self.assertEqual(ctx.exception.category, "transient")

    def test_invalid_output_maps_to_invalid_output_category(self):
        with self.assertRaises(llm_promoter.PromoteError) as ctx:
            _promoter("garbage not json").promote([_frag(0)], CFG)
        self.assertEqual(ctx.exception.category, "invalid_output")

    def test_failed_chunk_clears_previous_raw_output_before_backend_call(self):
        class Sequence(agent_exec.AgentClient):
            def __init__(self) -> None:
                self.calls = 0

            def run(self, prompt: str) -> str:
                self.calls += 1
                if self.calls == 1:
                    return "private echoed prompt"
                raise agent_exec.AgentUnavailableError("backend unavailable")

        promoter = llm_promoter.LLMPromoter(
            Sequence(), skill_text="SKILL", known_projects=["paulshaclaw"]
        )
        with self.assertRaises(llm_promoter.PromoteError):
            promoter._run_chunk("first", [_frag(0)], 1)
        self.assertEqual(promoter.last_raw_output, "private echoed prompt")

        with self.assertRaises(llm_promoter.PromoteError):
            promoter._run_chunk("second", [_frag(0)], 1)

        self.assertEqual(promoter.last_raw_output, "")

    @staticmethod
    def _two_chunk_profile(profile_id: str, tier: int) -> AgentProfile:
        return AgentProfile.from_mapping(
            {
                "id": profile_id,
                "tier": tier,
                "priority": 1,
                "traits": ["test"],
                "task_classes": ["atomization"],
                "model": "test-model",
                "effort": "medium",
                "supported_efforts": ["medium"],
                "argv": [sys.executable, "-c", "pass"],
            }
        )

    @staticmethod
    def _two_chunks():
        parts = []
        for index in (0, 1):
            fragment = _frag(index)
            parts.append(
                llm_promoter.budget.FragmentPart(
                    original_fragment_index=index,
                    part_index=1,
                    part_count=1,
                    body=fragment.body,
                    fragment=fragment,
                )
            )
        return [
            llm_promoter.budget.PromptChunk(
                index=index,
                count=2,
                prompt=f"chunk-{index}",
                estimated_tokens=1,
                parts=(parts[index],),
            )
            for index in (0, 1)
        ]

    def test_router_session_schema_failure_resumes_from_unvalidated_chunk(self):
        """Issue #86 / D3: a validated prefix survives a profile transition all
        the way through promote() -- the retained chunk is not re-requested,
        and the session-level distiller honestly records the mixed profiles
        that produced it (per-chunk provenance + degraded-success), even
        though the session-completing ``profile_id`` stays the profile that
        finished the session."""
        valid_0 = (
            '[{"title":"specific finding zero","artifact_kind":"report",'
            '"project":"paulshaclaw","tags":[],"body":"body a",'
            '"source_fragment_indices":[0],"relations":[]}]'
        )
        valid_1 = (
            '[{"title":"specific finding one","artifact_kind":"report",'
            '"project":"paulshaclaw","tags":[],"body":"body b",'
            '"source_fragment_indices":[1],"relations":[]}]'
        )
        calls: list[tuple[str, str]] = []

        def execute(agent, prompt, attempt):
            calls.append((agent.id, prompt))
            if agent.id == "first" and prompt == "chunk-1":
                return "not schema", "", 0
            return valid_0 if prompt == "chunk-0" else valid_1, "", 0

        chunks = self._two_chunks()
        router = ExternalAgentRouter(
            (self._two_chunk_profile("first", 1), self._two_chunk_profile("second", 2)),
            executor=execute,
        )
        promoter = llm_promoter.LLMPromoter(
            router,
            skill_text="SKILL",
            known_projects=["paulshaclaw"],
        )
        with mock.patch.object(llm_promoter.budget, "pack_prompt_chunks", return_value=chunks):
            slices = promoter.promote([_frag(0), _frag(1)], CFG)

        self.assertEqual(len(slices), 2)
        # chunk-0 is retained from "first"; only chunk-1 is re-tried by "second".
        self.assertEqual(calls, [
            ("first", "chunk-0"),
            ("first", "chunk-1"),
            ("second", "chunk-1"),
        ])
        self.assertEqual(promoter.last_provenance["profile_id"], "second")
        self.assertEqual(promoter.last_provenance["fallback_reason"], "degraded-success")
        self.assertEqual(len(promoter.last_provenance["attempts"]), 2)
        self.assertEqual(promoter.last_provenance["attempts"][0]["failure_category"], "invalid_output")
        chunk_provenance = promoter.last_provenance["chunk_provenance"]
        self.assertEqual(
            [entry["profile_id"] for entry in chunk_provenance],
            ["first", "second"],
        )
        self.assertEqual([entry["chunk_index"] for entry in chunk_provenance], [0, 1])

    def test_router_session_exhaustion_after_partial_retention_raises_and_publishes_nothing(self):
        """Issue #86 redline: even with a retained validated prefix, exhaustion
        (no profile can complete the remaining chunk) still fails closed --
        ``PromoteError`` is raised and no slices are ever produced from the
        chunks that did validate."""
        calls: list[tuple[str, str]] = []

        def execute(agent, prompt, attempt):
            calls.append((agent.id, prompt))
            if prompt == "chunk-1":
                return "not schema", "", 0
            return (
                '[{"title":"specific finding zero","artifact_kind":"report",'
                '"project":"paulshaclaw","tags":[],"body":"body a",'
                '"source_fragment_indices":[0],"relations":[]}]'
            ), "", 0

        chunks = self._two_chunks()
        router = ExternalAgentRouter(
            (self._two_chunk_profile("first", 1), self._two_chunk_profile("second", 2)),
            executor=execute,
        )
        promoter = llm_promoter.LLMPromoter(
            router,
            skill_text="SKILL",
            known_projects=["paulshaclaw"],
        )
        with mock.patch.object(llm_promoter.budget, "pack_prompt_chunks", return_value=chunks):
            with self.assertRaises(llm_promoter.PromoteError) as ctx:
                promoter.promote([_frag(0), _frag(1)], CFG)

        self.assertEqual(ctx.exception.category, "invalid_output")
        # chunk-0 validated under both profiles, but chunk-1 never did: no
        # partial publication -- the exception path never reaches slice
        # construction.
        self.assertEqual(calls, [
            ("first", "chunk-0"),
            ("first", "chunk-1"),
            ("second", "chunk-1"),
        ])

    def test_park_path_clears_landed_chunk_cache_after_real_router_exhaustion(self):
        """Issue #86 review blocking finding: _park_session's own docstring
        promises "進 parked 即淘汰 LLM output cache＋retry sidecar" -- but when
        the real ``ExternalAgentRouter`` (wrapped by ``CachingAgentClient``,
        not a scripted fake) exhausts every profile on a later chunk,
        ``_run_session`` re-raises the router's ``AgentRunError`` as
        ``PromoteError`` *before* ``promote()`` ever reaches
        ``self._last_chunk_cache_keys = tuple(chunk_cache_keys)``. That leaves
        ``_last_chunk_cache_keys`` at its empty ``__init__`` default, so
        ``clear_last_chunk_caches()`` -- called by pipeline._handle_promote_
        failure right before ``_park_session`` -- is a no-op, and the
        chunk-0 envelope that ``on_chunk_validated`` already landed on disk
        survives the park forever (a different hash namespace than
        ``clear_cache_for_fragments``'s session-level bound key, so that
        sibling call can't reach it either). This test mirrors
        ``_handle_promote_failure``'s exact cleanup call order against a
        real router/CachingAgentClient pair (not the ``ScriptedAgentClient``
        used by the existing park-recovery tests, which never exercises this
        interaction at all)."""
        calls: list[tuple[str, str]] = []

        def execute(agent, prompt, attempt):
            calls.append((agent.id, prompt))
            if prompt == "chunk-1":
                return "not schema", "", 0
            return (
                '[{"title":"specific finding zero","artifact_kind":"report",'
                '"project":"paulshaclaw","tags":[],"body":"body a",'
                '"source_fragment_indices":[0],"relations":[]}]'
            ), "", 0

        chunks = self._two_chunks()
        router = ExternalAgentRouter(
            (self._two_chunk_profile("first", 1), self._two_chunk_profile("second", 2)),
            executor=execute,
        )
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            cached = agent_exec.CachingAgentClient(router, cache_dir)
            promoter = llm_promoter.LLMPromoter(
                cached, skill_text="SKILL", known_projects=["paulshaclaw"],
            )
            fragments = [_frag(0), _frag(1)]
            with mock.patch.object(llm_promoter.budget, "pack_prompt_chunks", return_value=chunks):
                with self.assertRaises(llm_promoter.PromoteError):
                    promoter.promote(fragments, CFG)

            # chunk-0 validated under "first" and landed on disk the instant
            # it did (issue #86 / D3 on_chunk_validated contract), before
            # chunk-1 exhausted every profile and the session raised.
            self.assertEqual(len(list(cache_dir.glob("*.json"))), 1)

            # Mirror pipeline._handle_promote_failure's exact cleanup order.
            promoter.clear_last_chunk_caches()
            promoter.clear_cache_for_fragments(fragments)

            self.assertEqual(list(cache_dir.glob("*.json")), [])


if __name__ == "__main__":
    unittest.main()
