# Release candidate readiness

The authoritative machine-readable gate list is
[`reports/verify/release-readiness-matrix.json`](../reports/verify/release-readiness-matrix.json).
A fresh candidate always starts with every gate `pending`, with no candidate
commit or wheel hash, until the main agent runs the artifact-bound and live
checks. See below for the currently bound candidate; the 0.1.1 section further
down is kept as historical record of that release's readiness process.

## 1.0.4 release candidate readiness

**目前狀態（2026-12-31）：1.0.4 已發布，16 項驗收全部通過。**

| | |
|---|---|
| candidate commit | `8c1ead164c68b5b09cde69a2fe3d574fae1b9e31` |
| tag | `v1.0.4`（annotated，解參考為 candidate） |
| wheel sha256 | `41e7dcf9b203283414de049db0bf39734d21302709a759f932349df116500bdc` |
| manifest sha256 | `e662ab71912ca23439d08b65919700c413e4a8bba9644937a3567a9b6835d1b1` |
| gates | 16/16 `passed` |

逐項證據在 `reports/verify/release-readiness-matrix.json`，議題結案表在
`reports/verify/release-1.0.4-closeout.md`。兩者都在 tag 之後提交，`v1.0.4`
的原始碼內仍是驗收前的敘述。

AR-11 要求 3 個合格輪各有不同的新 session。部署後 11 輪 dream 皆為 `ok`，其中 4 輪有發布筆記，但有兩輪來自
同一個 session，只計一輪，所以合格輪為 3。計算時要核對來源 session，不能只數有發布筆記的輪次。

本版只修正發布未完成時遺失筆記的三個問題（議題 223），都自 `v0.1.1` 起存在：復原會刪掉沿用的舊筆記；
提交失敗後重試同一個發布時，session 標為完成但新筆記沒有寫出；提交紀錄寫入後才發生錯誤時，已提交的筆記被刪除。
帳本格式與設定不變，不需遷移。

修正以注入錯誤與中斷的測試驗證；驗收環境沒有發生過復原。跨電腦共用筆記與 1.0.3 相同，尚未在兩台實際電腦之間使用。

## 1.0.3 release candidate readiness

**目前狀態（2026-12-30）：1.0.3 已發布，16 項驗收通過，另有一個會遺失資料的已知缺陷（議題 223）。**

| | |
|---|---|
| candidate commit | `200f0ae35ef8868f1d6db47fbf2a323ac8089ca2` |
| tag | `v1.0.3`（annotated，解參考為 candidate） |
| wheel sha256 | `8c9bd8de9e9fc4078fe1a13c9823d231e62d02ddcf334e3c9dcb3f55c82a153b` |
| manifest sha256 | `e4675c71fbefd6a4e5ad9475766e9ae5485b9d26f52fe6b9f10641fdb2bccc37` |
| gates | 16/16 `passed` |

逐項證據在 `reports/verify/release-readiness-matrix.json`，議題結案表在
`reports/verify/release-1.0.3-closeout.md`。兩者都在 tag 之後提交，`v1.0.3`
的原始碼內仍是驗收前的敘述。

議題 223 不在 AR-07 的判準與測試範圍內：重新蒸餾同一個 session 時若發布沒有完成，復原會刪掉沿用的舊筆記。
該段程式自 `v0.1.1` 起未變，驗收環境 860 次發布全部提交，沒有發生過復原。Release 說明已列為已知問題。

AR-11 依規格的窗口語意計算：同一個窗口內 14 輪排程 dream 皆為 `ok`，且退步指標沒有增加；其中 3 輪各有不同的新 session。
其餘 11 輪沒有新 session，屬中性輪，不累計也不歸零。

主要變更：跨電腦共用筆記（預設不啟用）、筆記淡出期限改為 360 天並從專案最後開啟日往前算、
封存保留規則、標題誤判修正、讀取歸因修正。完整清單見 [CHANGELOG](../CHANGELOG.md)。

升級後第一輪 dream 會把先前到期淡出、依新規則未到期的筆記恢復為可推薦，數量可能達數千則，
比較升級前後的採用率時要以這個時間點分段。驗收環境恢復了 5,650 則，可推薦的由 6,087 則增為 11,134 則。

跨電腦共用筆記只在單機模擬兩台電腦驗證過，尚未在兩台實際電腦之間使用。未重新驗證的範圍
（copilot 收集端、grok）見 `docs/cross-cli-capability-matrix.md`。

## 1.0.2 release candidate readiness

**目前狀態（2026-12-28）：1.0.2 已發布，16 項驗收通過 15 項，AR-11 為 `pending`。**

| | |
|---|---|
| candidate commit | `f96223a3583ac0d828b3626573a3ebb43ed17bd7` |
| tag | `v1.0.2`（annotated，解參考為 candidate） |
| wheel sha256 | `506a4a02b18977a8fff028f60661d2cfb3b06deac4239ab3c661f50b8002ffba` |
| manifest sha256 | `c0576a39dbc418477a9f2676e6ee7a787ff92f5678cee1b4f1fb26b93677dabd` |
| gates | 15/16 `passed`，AR-11 `pending` |

逐項證據在 `reports/verify/release-readiness-matrix.json`，議題結案表在
`reports/verify/release-1.0.2-closeout.md`。兩者都在 tag 之後提交，`v1.0.2`
的原始碼內仍是驗收前的敘述。

AR-11 要求以 candidate wheel 連續三輪排程 dream 正常，而且每輪各有不同的新 session。
repo owner 於 2026-12-28 決定不等待這一項即發布，其餘檢查仍須全部通過。Release 說明已寫明此項尚未完成。
這是單次例外，下一版仍適用「全部通過才發布」。

部署後第一輪（2026-12-28T12:00:03Z）為 `partial`：一個 session 的標題被誤判為空泛而擱置（議題 210），相關程式與 1.0.0 相同。
之後四輪皆為 `ok`，但沒有湊滿三輪各有新 session 的條件，截至 16:00Z 仍為 0/3。

本版以 decision model 排序短清單，BM25 為 fallback；離線評估結果與限制見 Release 說明。
未重新驗證的範圍（copilot 收集端、grok）見 `docs/cross-cli-capability-matrix.md`。

## 1.0.1 release candidate readiness

**目前狀態（2026-12-28）：Release 已收回，由 1.0.2 取代。** `v1.0.1` tag 指向
`bec6704441dac7312aa6dc1316ce7bc5616ed4b5`，保留不動。

Release 曾於 2026-12-28 短暫公開，之後收回成草稿。原因是 AR-11 誤判為通過，複查有兩項不符規格：

- 連續三輪正常的 dream 跑在 build `bd004f9`，不是 candidate 的 wheel。兩者只有
  `_build.json` 的 commit 標記與 `RECORD` 不同，但規格要求以 candidate wheel 本身執行。
- 前兩輪處理的是同一個持續增長的 session，不符合每輪各有新 session 的要求。

以下為驗收前的紀錄。

2026-12-17 建立 1.0.1 候選版。以發版提交、wheel 和 manifest 的 SHA-256 對照實際安裝。
本版的 16 項驗收從 pending 起算，既有矩陣綁定舊候選，不沿用先前結果。
依既有流程在建置後另以 `readiness.bind_candidate()` 綁定新版，部署後核對正常排程的連續執行結果。
只有全部通過才可發布正式 GitHub Release。離線合成試驗不代表現場成效。

2026-12-28 將原候選（`296966d`）與 1.0.0（`97b1515`）整合，原候選不再作為發版對象。
同一份記憶庫副本、斷網、停用模型，各跑兩輪冷、暖 dream，整合版沒有退化：
CPU 冷跑 50.3／40.2 s（1.0.0 為 45.1／40.3 s）、暖跑 31.7／29.3 s（31.1／29.2 s），峰值 278 MB（277 MB），
寫出的筆記檔逐一相同。40 個提問的推薦清單也與 1.0.0 相同。

## 1.0.0 release candidate readiness

**Current state (2026-12-24) — 1.0.0 SHIPPED. All 16 gates passed against
candidate `896fed4e`; `v1.0.0` is tagged and released.** The MAJOR bump from
`0.1.2` was approved by the repo owner on 2026-09-26.

| | |
|---|---|
| candidate commit | `896fed4ef8f4edee184e7540fdca5d61ba28d885` |
| tag | `v1.0.0` (annotated, dereferences to the candidate) |
| wheel sha256 | `1a4acbcdfaea5de1bd525f5083b1e144901be765ca13da7378fa3e8b702c3b6c` |
| manifest sha256 | `3bdf846a43ebbc5d69e32818e802feaf20435599d61823870bf21aacc078fbb6` |
| gates | 16/16 `passed` |

Per-gate evidence lives in `reports/verify/release-readiness-matrix.json`; the
issue closeout in `reports/verify/release-1.0.0-closeout.md`. Both were
committed after the tag, so the `v1.0.0` tree itself still carries the pending
wording. What this release did not verify — copilot capture and any real grok
session — is recorded in `docs/cross-cli-capability-matrix.md`.

AR-11 for 1.0.0 was computed only from this host's dream ledger. The ledger does
not contain the 0.1.2 soak build `4d2b1f2`, so that evidence was not reused.

**History below, up to the 0.1.2 section.** On 2026-12-24, before this release,
the repo owner withdrew the earlier `v1.0.0` (`f75ffa1a`) and `v1.0.1`
(`3837db1d`) tags. Neither ever had a published GitHub release, and neither
could pass AR-11: every scheduled dream cycle since 2026-08-04 reported
`partial`. Their content ships as 1.0.0.

Order of work, as planned while the gates were pending and then followed:

1. Merge the fix for the permanent `partial` status and deploy that build.
2. Soak it until one window holds three qualifying cycles.
3. Rebind the matrix with `bind_candidate()` and attest every gate.
4. Tag the exact tested commit `v1.0.0` and publish the GitHub release.

While the tag did not exist, `VERSION` was ahead of the latest tag (`v0.1.2`),
so pull requests needed the `release:1.0.0` label to satisfy `policy_check`
R-07. That is no longer the case.

## 0.1.2 release candidate readiness

**Current state (2026-08-08) — 0.1.2 SHIPPED. All 16 gates passed against
candidate `ddeba3a3`; `v0.1.2` is tagged and released.** Everything below this
block is history, kept for the rebind/attestation trail. Read this block first:
several statements further down (notably "`wheel_sha256` is `null`", the
13-of-16 attestation, the "binding is stale" paragraph, and the 2026-08-07
"soak 0/3" state) were true when written and are no longer.

| | |
|---|---|
| candidate commit | `ddeba3a3fc3aa5cceb500adfab158d76f69ab9ef` |
| tag | `v0.1.2` (annotated, dereferences to the candidate) |
| wheel sha256 | `919d685de88a35fc2dbee54c95c7341edd26737075a8942819d25bb633e857b5` |
| manifest sha256 | `27da0183f0c14ff7570b8b7921daf643276c34567d95ed9a98352a56d5588728` |
| gates | 16/16 `passed` |

Per-gate evidence for 0.1.2 is the version of
`reports/verify/release-readiness-matrix.json` at commit `79e5420`; the file has
since been rebound to 1.0.0. The batch issue closeout (both batches) is in
`reports/verify/release-0.1.2-closeout.md`.

*What "freeze" freezes (resolves #125, item 1).* The freeze target is the
**code state**, not `main`'s HEAD pointer. `.project-policy.yml` puts
`**/*.md` inside `code_paths`, so any release bookkeeping commit — a changelog
mirror, a handoff doc, this paragraph — is literally a `code_paths` change; the
previous wording ("no further `code_paths` changes land until 0.1.2 ships")
was falsified by the very commit that wrote it (#124). Stated correctly: after
the freeze commit, only commits whose diff touches no runtime code are
accepted; behavioural fixes go to 0.1.3.

*Candidate ⟷ deployed build (resolves #125, item 2).* Evidence gathered on a
deployed build applies to a candidate commit when
`git diff --name-only <deployed>..<candidate>` contains **only** paths that
cannot change runtime behaviour, namely: `CHANGELOG.md`, `changelog.d/**`,
`docs/**`, `reports/**`, plus — for a release commit — the version-identity
strings (`VERSION`, `pyproject.toml`'s `version`, `__version__` in
`paulsha_hippo/` and `paulsha_hippo/importer/`, the manifest default in
`scripts/build_release_artifact.py`) and the tests that assert those literals.
Any other path under `paulsha_hippo/**` or `scripts/**` is runtime code: the
evidence does not carry, and the candidate must be deployed and re-soaked. The
test is mechanical — run the `git diff` and read the file list — so the
`VERSION` bump needs no fresh judgement call each release. This is why the
0.1.2 candidate is cut from `38ee2f2` rather than from `main`: see below.

*Freeze breach and what it cost.* The freeze commit is
`4d2b1f230a0160d6fe9d9d453bd47235ec9b5f93` (#121), and `38ee2f2` (#124) sits on
top of it with a CHANGELOG/changelog.d/docs-only diff — same code state, so
either commit is an equally valid base. But `96513bc` (#126, lifecycle
vocabulary union) then landed on `main` **after** the freeze and changed
`paulsha_hippo/lib/lifecycle/schema.py`. Under the criterion above that is
runtime code, so `main` is no longer a valid 0.1.2 candidate. Rather than
redeploy and spend another soak window on it, the 0.1.2 candidate branches
from `38ee2f2` and **excludes #126**, which ships in 0.1.3 instead. This costs
nothing downstream: paulshaclaw pins hippo by commit SHA
(`paulsha-hippo @ git+…@96513bc…`), not by release version, so it already has
the fix. Open at freeze time and deferred: #96, #117, #118 (0.1.3), plus #99
which stays open for the outstanding copilot large-payload root-cause
measurement (its fail-fast half shipped in #112).

*The matrix binding is stale, deliberately.*
`reports/verify/release-readiness-matrix.json` still binds
`f5df39496de17c8b4fb3aa88dfa698b7c547aaf4` with `wheel_sha256`
`b942feb2296a8eff2d161fab76e82c0be8ad05eac1ec8a7510f14d3756f1f1a4`. **Fourteen
commits have landed since** (#95, #97, #100, #103, #104, #108, #111, #112,
#113, #114, #115, #116, #110, #121). Under `readiness.bind_candidate()`'s drift
rule, every `passed` gate in that file — including the 13-of-16 attestation
recorded below — is therefore **zombie evidence attesting a code state that is
no longer the candidate**, and the wheel hash is the wheel of a superseded
commit. The rebind was deliberately deferred rather than done earlier:
rebinding drops all evidence and forces a full re-attestation pass, which is
only worth paying once, after AR-11 soak completes on the deployed build.
**That bill was paid in this release** — the paragraph above describes the
outcome; this one is kept only to explain why the JSON sat stale for so long.
The rebind necessarily lands in a **post-tag evidence commit** rather than in
the candidate itself, because the matrix records the candidate's own SHA and
the hash of the wheel built from it, neither of which exists until the
candidate is committed. That ordering is what the spec prescribes: "Release
evidence SHALL then be recorded ... in a post-tag metadata commit that does not
rebuild the artifact."

*What the re-attestation actually cost.* Ten gates could not simply carry over.
Artifact-bound ones (AR-02/AR-03/AR-14) were rerun against the new wheel by
definition. For the rest the spec allows "source-only baseline evidence MAY
remain passed only after applicability is revalidated", so each was checked
against the actual drift (`f5df394..ddeba3a3` touched `agent_profiles.py`,
`cli.py`, `tags_migration.py`, `atomizer/{config,llm_output,slice_frontmatter}`,
`atomizer.yaml`, `moc/{entity_hub,frontmatter_io,runner,search}` and the
local-harness). AR-04/06/07/09/10/12/13 and IC-01/IC-02 were rerun outright.
Only one gate leaned on revalidation rather than a fresh run: **AR-08**, whose
codex and copilot-cli halves had no session in the window — justified by the
mechanical fact that `paulsha_hippo/hooks/**` is byte-identical across the
drift, `importer/**` differs only in its version string, and the `cli.py` delta
is purely two additive subcommands that hooks never call. Its claude-code half
does have fresh end-to-end evidence on the deployed build.

*Deployment.* `4d2b1f2` was deployed on 2026-08-07 and verified:
`HIPPO_BUILD_COMMIT` matches repo HEAD, `hippo doctor` reports no FAIL/WARN,
and the deployed copy (not the repo checkout) was read back directly for
`FIXED_TIMEOUT_SECONDS=600`, `FIXED_SESSION_DEADLINE_SECONDS=1200` and cg
`eligible(chunk_count=7) -> (False, "session_size")`. A complete deployment has
**four independent sync points**, only the first of which `pipx install
--force` covers: (1) the package itself; (2) the live config
`~/.config/paulsha-hippo/config.yaml` — `external_agents.deadline_seconds` must
equal `FIXED_SESSION_DEADLINE_SECONDS` exactly or config load fails closed on
*every* cycle, and cg's `max_session_chunks` from #112 is not refreshed from the
template because user values win; (3) the local-vllm harness at
`~/.local/bin/local-vllm`, a symlink to a standalone copy of
`contrib/local-harness/harness.py` that ships outside the wheel — it still
carried the pre-#110 version until this deployment; (4) `hippo install hooks`,
because hook scripts also carry the build commit and are not updated by `pipx
install` (missing this surfaces only as `hippo doctor`'s
`FAIL hooks build mismatch`).

*AR-11 soak — passed 3/3 on `4d2b1f2`.* The deployment opened a new window at
`2026-08-07T05:00:05Z` (the 3/3 that build `1299fa1` had completed in the
`2026-08-04T03:00Z` → `2026-08-06T01:00Z` window is **not transferable** — same
rule that voided the `76edb93` attestation, so this window genuinely started at
0/3). It reached 3/3 at `2026-08-08T04:00:30Z`, with **no window break in
between**: all 24 executed cycles since the build change reported `ok` and no
regression marker grew. The three qualifying cycles:

| cycle | `split_sessions` | `slices` |
|---|---|---|
| `2026-08-07T08:00:05Z` | 1 | 22 |
| `2026-08-07T12:00:06Z` | 1 | 5 |
| `2026-08-08T04:00:30Z` | 1 | 23 |

`~/.local/share/hippo-ops/soak-check.py` reproduces this window analysis from
the append-only ledger at any time and is the rerun command of record.

*AR-05 — passed.* Re-probed on 2026-08-08 against the deployed `4d2b1f2` copy.
`hippo doctor --probe-profiles`: both tier-1 profiles green (`claude` and
`codex` — the codex provider quota that blocked this gate on 2026-07-31 reset on
2026-08-05), `cg` (tier-2) green, `local-vllm` (tier-3) green, `agy`
`ineligible=task_class` and `claude-gem` `ineligible=disabled`, both by design.
`hippo doctor --probe-live`: the selected distiller backend (`claude`) smoke
probe exits 0 with a single JSON response. Two honest notes. First, the tier-3
probe FAILed on the first attempt that day (`60s` timeout, fail-closed) purely
because the operator-side vLLM host `192.168.199.199` was off the network
(`ping` 100% loss); it passed on retry once the host was back, so the FAIL was
an environment condition, never a candidate defect. Second, the `codex-headless`
*backend preset* probe reports `rc=127: /usr/bin/env: 'node': No such file or
directory` — that is the service-effective `PATH` for an unselected distiller
preset, not the `codex` external-agent profile (which is green) and not the
selected distiller backend; recorded here rather than omitted.

*Watch item.* `02:00Z` has been a recurring `partial` slot (2026-07-31, 08-03,
08-04, 08-06 — each one `parked` +1, every time the whole fallback chain
exhausted). #110, #112 and #121 all target that failure shape. The first
`02:00Z` cycle on the new build — `2026-08-08T02:00:30Z` — came back `ok` with
`parked` static at 14. That is one clean data point, not a proof. #119 was
closed by #121 on 2026-08-07; if `02:00Z` parks again on this build, reopen it
rather than treating the fix as settled. The open issues at release time are
#96, #99, #117 and #118, all deferred to 0.1.3.

---

**History below.** The matrix was rebound to the 0.1.2 candidate at commit
`f5df39496de17c8b4fb3aa88dfa698b7c547aaf4` (main HEAD, chosen by the
maintainer on 2026-07-30). *As of that rebind* `wheel_sha256` was `null`
because the 0.1.2 wheel had not been built yet; the 2026-07-31 attestation pass
below then built it. See the current-state block above for what supersedes
this.

**Rebind history.** The candidate was previously
`2f3dc981e6c283fbe3f85ccc9fbd7cb79c8ae809`; eight merges landed after it
(#85 chunk-scaled chain budget, #88 `window_older` STAT_KEYS, #90 chunk
retention/provenance, #91 AR-11 soak window semantics, #92 idle-gate
`max-load` 4.0, #93 shortlist offer early-stop, #94 importer trivial-session
gate, plus the #87 issue-close bookkeeping), so that binding — and the AR-01
evidence attached to it — went stale. Before that, the candidate was
`c147218353bdc1e06f6a2f1cbc59a3a61130ceb6`; three merges landed after it
(#75 session budget, #76 policy v1.0.15, #78 tier-1 plan-mode contract fix),
so that binding — and the AR-01 evidence attached to it — went stale.
`readiness.bind_candidate()` encodes exactly this rule: on candidate drift,
every `passed` gate reverts to `pending` and its evidence is dropped. AR-01 was
therefore re-run from scratch against the new candidate rather than carried
over. (The helper itself requires a non-empty `wheel_sha256` and cannot be
called while the wheel is unbuilt, so the rebind is applied by hand under the
same semantics, then re-validated through `readiness.load_matrix()`.)

Of the 16 gates, only **AR-01** (full test suite) carries a real `passed`
verdict, attested from two independent clean environments that agree exactly:
the candidate commit's own GitHub Actions `Tests` run (conclusion `success`,
`1700 passed, 4 skipped, 158 subtests passed in 105.69s`), and a local
non-nested sibling worktree where `python3 -m pytest -q` reported `1700
passed, 4 skipped, 158 subtests passed in 125.31s, 0 failed`. (The growth
from the previous binding's 1646 tests is exactly the test surface added by
this batch of merges.)

Note on measurement environment: running the suite from a worktree nested
*under* the repo directory (`.claude/worktrees/*`) produces 2 failures in
`tests/test_project_resolver.py::ResolveAutoDetectTests`, because
`resolve_project()` detects the outer repo's git toplevel instead of a clean
non-repo folder. That is a false signal from the measurement environment, not
a candidate defect — attestation must therefore always be taken from a
non-nested checkout. All other 15 gates (AR-02–AR-14, IC-01, IC-02) are
honestly `pending`: no build, publication, upgrade, recovery, timer-soak,
external-profile-probe, or consumer-hook evidence has been captured for this
candidate. Each gate's `evidence` field states what 0.1.2-specific evidence is
still needed, and `rerun` records the exact command to (re)produce it.

One environment note has changed since the previous rebind: AR-05 used to
record that this machine had no probeable external CLI. It now does — `claude`
2.1.220, `codex` 0.145.0 and `cg` are all on `PATH` and were exercised on
2026-07-28 — so AR-05 is runnable; it is `pending` only because no probe output
has been captured for *this* candidate. Most of the remaining gates are gated
on one missing artifact rather than on defects: AR-02/AR-03/AR-07/AR-14 all
wait on a built wheel (`wheel_sha256` is still `null`), and AR-05/AR-06/AR-08/
IC-01 wait on that wheel being installed into a clean environment.

**Gate attestation run (2026-07-31) — 13 of 16 gates passed for candidate
`f5df394`.** A full local gate-execution pass (build, clean-venv install,
config migration, live doctor probes, natural degraded-path corpus evidence,
publication/rollback test families, three-client hook ledger evidence,
staged-upgrade fail-closed drill on isolated targets, recovery CLI full-cycle
drill on an isolated mini-root plus a read-only independent index census of the
live root, policy/openspec/diff validation, and a batch closeout report at
`reports/verify/release-0.1.2-closeout.md`) moved AR-02/03/04/06/07/08/09/10/
12/13 and IC-01/02 to `passed` — each entry in
`reports/verify/release-readiness-matrix.json` carries the verbatim numbers,
hashes and honest caveats. The three remaining gates: **AR-05** stays pending
solely because the codex tier-1 probe is blocked by the provider usage limit
(resets 2026-08-05; claude, cg and local-vllm all probed green); **AR-11** soak
stands at 1/3 in a healthy window (the qualifying `19:00:42Z` cycle also
contains the AR-06 degraded-path publications); **AR-14** is deferred by
maintainer decision. Known follow-ups recorded, none release-blocking: the
`hippo search` CLI errors with `no such column: build` against the current
retrieval index; `build_release_artifact.py`'s version field is env-driven and
decoupled from `pyproject.toml`; three OpenSpec changes (issue-41/64/80) remain
unarchived with unmaintained task checklists; and the version-bump commit at
release time will change the candidate, requiring a wheel rebuild, matrix
rebind, and (if redeployed) a fresh soak window.

**AR-11 note (2026-07-30, this rebind) — window semantics codified; 3/3
achieved on the *previous* deployed build; count restarts for this candidate.**
PR #91 (`ed1ea37`, in this candidate) codified the soak counting semantics the
earlier notes below had to leave open: soak counting uses *window semantics* —
a neutral cycle (idle-gate skip, absent timer slot, zero-ingress or
zero-accepted-atom executed cycle with `ok` status and no regression-marker
growth) neither increments nor resets the count; a non-`ok` executed cycle,
regression-marker growth relative to the previous executed cycle (including
invalid-checksum backlog), or **a change of the deployed candidate build**
closes the window and resets the count; a window expires after seven calendar
days without a new qualifying cycle. Under those semantics the deployed build
`76edb93…` completed a full **3/3 soak** on 2026-07-30 (window opened
`03:00:32Z` by the #90 deployment build-change; qualifying cycles `03:00:32Z`
split=3/slices=47, `10:00:42Z` 1/5, `11:00:42Z` 2/9; nine executed cycles all
`ok`; parked=9, generic_title=1, unknown_project=6, invalid_checksum=18 static
throughout; the `02:00Z` idle skip is neutral; no manual runs). That evidence
lives in the append-only dream ledger and stands for `76edb93…` — **it does
not transfer to this candidate**: `f5df394…` was deployed at
`2026-07-30T11:24Z`, which under the same build-change rule opened a fresh
window (first cycle `12:00:42Z`, `ok`, zero-ingress, neutral). AR-11 for this
candidate therefore remains `pending` at 0/3, with the path to 3/3 now
demonstrated rather than conjectured.

**AR-11 note (2026-07-28) — 13 clean timer cycles that do *not* count.**
From `2026-07-27T13:00:42Z` to `2026-07-28T01:00:42Z` the dream service ran 13
consecutive systemd-timer cycles: hourly with no gaps, zero
`system busy`/`low memory`/lock skips, every run `status: ok` with `errors: 0`
and zero warnings across all three passes, all on `build_commit c147218…`, and
`index_coverage.eligible == indexed == 933` throughout.

**None of those 13 cycles count toward the AR-11 soak.** The canonical
requirement (`openspec/specs/atomization-release-integrity/spec.md`, "Release
canary, rollback, and issue closure") is *"at least three consecutive
systemd-timer-triggered scheduled cycles, each with a unique new ingress
session and at least one accepted atom"*, and states explicitly that *"a
skipped, zero-ingress, or zero-accepted-atom cycle MUST NOT count toward the
soak"* and that *"direct service invocation, manual pipeline execution, and
isolated canaries MUST NOT count as scheduled cycles."* All 13 cycles had
`health.eligible = 0`, `atomize.slices = 0`, `atomize.produced_slice_ids = []`
and `atomize.split_sessions = 0` — every one is a zero-ingress,
zero-accepted-atom cycle. AR-11 therefore stands at **0/3**, and remains
`pending`.

This matters as a worked example: the 13 cycles are genuinely healthy and every
number above was independently verified against the raw ledger. The error to
avoid is not fabricated data — it is drawing a pass verdict from real data that
does not meet the actual pass condition.

**AR-11 update (2026-07-28, this rebind) — the blocker moved, the count did
not.** The reason no cycle could produce an accepted atom was that the tier-1
`claude` profile carried `--permission-mode plan`, so a real atomization
payload came back as prose asking how to proceed rather than a single JSON
document (issue #77, fixed in PR #78 — i.e. in this very candidate). The
`05:00:42Z` timer cycle parked session `claude-code:7d35853a…` with
`failure_kind: invalid_output`, 606 bytes, 86.4s; re-running that same
session's chunk 0 after the fix, through the deployed runtime and deployed
config, returned exit 0, 190.5s, 15,858 bytes of valid schema-1 JSON accepted
by `llm_output.parse_response()`.

**AR-11 nonetheless stays 0/3.** No qualifying timer cycle has occurred since
the fix, and one structural obstacle remains: a single chunk costs ~190–244s
while a 47-fragment session packs into 7 chunks, against a 600s chain budget
and a 300s per-call cap — so a large session still times out and parks. "A
cycle with ingress will produce an accepted atom" is therefore not yet true,
and the soak cannot be assumed to accrue simply by waiting.

A correctness note for whoever attests this gate next: `health.eligible` is
assigned from `notes_created` (`dream/orchestrator.py:112`) and is therefore
the count of atoms produced in that cycle — **not** an ingress signal. Use
`passes.atomize.split_sessions > 0` for "a new ingress session", together with
`passes.atomize.slices > 0` for "at least one accepted atom". The index-coverage
`eligible` figure is a different number entirely
(`runtime/indexes/retrieval.coverage.json`, currently 946/946).

This rebind exists specifically to avoid repeating the AR-11 mistake from
0.1.1: that gate's evidence once read "three consecutive systemd timer runs
... were ok," but the dream ledger later showed all three runs were actually
`partial`. No gate in this matrix may be marked `passed` without an agent
having actually executed the check and read its output in this run of events.

## 0.1.1 release candidate readiness

This repository contains the implementation side of Issue #34/#39. The
authoritative machine-readable gate list is
[`reports/verify/release-readiness-matrix.json`](../reports/verify/release-readiness-matrix.json).
It intentionally starts with every gate `pending`, with no candidate commit or
wheel hash, until the main agent runs the artifact-bound and live checks.

## Implemented local contract

- Distillation uses the canonical external headless profile router. Hippo does
  not own HTTP/TCP provider clients, API keys, OAuth, provider URLs, or secret
  stores.
- `hippo install all --force --dry-run` plans only manifest-owned changes;
  real apply additionally requires a reviewed `--runtime-plan` covering writer/
  service fencing, compensation, doctor, and enabled-profile probes. Protected
  memory, ledger, index, recovery, project-registry, shell-rc, launcher, and
  credential paths are rejected. Shared JSON uses owned-entry compensation.
- `hippo upgrade plan|prepare|apply|rollback` stages one hash-bound artifact
  with a write-ahead manifest and writer fence. Real apply requires a complete
  reviewed `--command-plan`, including the pipx package switch, rollback switch,
  registry producer/consumer attestation, doctor, and effective profile/hash.
- Publication journals keep targets and relation edges invisible until a
  matching commit marker. Incomplete journals are recovered before the next
  atomization pass.
- Atomization treats a valid non-`_unknown` source project as authoritative even
  when the generated registry is stale. Every proposal must also retain a
  deterministic textual anchor to its declared source fragments; prompt/output
  contract leakage rejects the complete response before publication. The
  packaged atomization skill and runtime prompt use the same canonical response
  object contract.
- `hippo recovery plan --source-manifest <prior-manifest>` 沿用先前已審查的
  frozen source set，但以目前安裝候選版重新產生 code/config/registry pins 與
  planned artifacts；live archive 後續新增的 active session 不會擴張既定
  recovery scope，authority manifest 自身漂移則 fail closed。

## Evidence boundary

The following are not claimed by local tests: installed systemd hook/service
chains, service-effective profile probes, live fallback against real CLIs,
production recovery, the 53-session disposition, three timer-triggered soak
cycles, consumer `offered → Read`, release tag, wheel publication, or Issue
#34 closure. The main agent must attach rerunnable evidence for those gates to
the readiness matrix using the exact candidate commit and wheel SHA-256.

The timer/load gate remains unchanged: this implementation does not alter the
hourly timer or its load/memory eligibility behavior.
