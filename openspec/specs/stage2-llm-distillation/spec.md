# stage2-llm-distillation Specification

## Purpose
定義單一工作階段的內容如何經外部代理蒸餾為知識切片，涵蓋代理選擇、資源預算、輸出驗證、來源追蹤與失敗復原。

## Requirements
### Requirement: Per-session LLM atomic distillation

When the atomizer runs with `promoter: llm`, the system SHALL distill one session's fragments into one or more knowledge atoms via the canonical configured backend, allowing cross-fragment merge and single-fragment split, and SHALL attach per-batch `relates_to` and `mentions` relations and `tags`. Promotion MUST be per-session logically all-or-nothing: every produced atom MUST pass the semantic, title, project, provenance, and `slice_frontmatter.validate` gates before publication begins.

#### Scenario: Recoverable session publication
- **WHEN** a session is ready for publication
- **THEN** Publication SHALL use a recoverable transaction journal and commit marker so a crash or I/O failure cannot make a partially published session eligible for MOC/index; the next run SHALL deterministically finish or roll back the prepared transaction before new work. Each atom's `slice_id` MUST be content-derived so identical content yields a stable ID across re-runs. The processing ledger record MUST carry `promoter="llm"` and the verifiable provenance defined by this change, including `skill_hash`.

#### Scenario: Session distilled into multiple atoms
- **WHEN** a session with multiple concepts is promoted with `promoter: llm`
- **THEN** the backend output is parsed into one or more knowledge atoms written under `knowledge/`, each with content-derived `slice_id`, canonical title, authoritative project, tags, per-batch relations, and distillation provenance, and one committed processing record identifies the complete session publication

#### Scenario: Validation failure aborts the whole session
- **WHEN** any produced atom fails a semantic or frontmatter validation gate
- **THEN** no atom for that session becomes publication-eligible, the session follows bounded retry/park handling, and failure evidence excludes raw backend output and session content

#### Scenario: Mid-publication failure is recovered atomically
- **WHEN** writing or relation materialization fails after some prepared atom files exist but before the session commit marker
- **THEN** those files remain ineligible for MOC/index and the next run uses the transaction journal to finish or roll back the complete session without duplicating atoms or edges

#### Scenario: Rollback preserves reused notes
- **WHEN** an uncommitted publication that reuses unchanged existing notes is rolled back, whether by a failed commit or by recovery on the next run
- **THEN** only notes written by that publication, identified by the `publication_id` in their frontmatter, SHALL be removed, and reused notes SHALL remain byte-identical

#### Scenario: Retrying a failed publication writes its notes again
- **WHEN** the same publication is retried after a failed attempt removed its files
- **THEN** every atom file SHALL exist with the prepared content before the commit marker is written, regardless of journal events left by the failed attempt

#### Scenario: Error after the commit marker is written
- **WHEN** an error occurs after the journal contains the publication's commit marker, during either publication or recovery
- **THEN** the publication SHALL be treated as committed, its atom files SHALL remain, and the next recovery SHALL append the missing processing state

### Requirement: Bounded distillation output window

The atomize LLM call SHALL set the agent subprocess output-token ceiling from configuration so multi-atom JSON is not truncated. The `AgentExecClient` MUST support an environment override and pass `CLAUDE_CODE_MAX_OUTPUT_TOKENS` derived from `agent_exec.max_output_tokens` (default 8192). When no override is configured the client MUST inherit the parent environment unchanged (backward compatible).

#### Scenario: Output ceiling raised for atomize
- **WHEN** the LLM promoter invokes the agent subprocess
- **THEN** the subprocess environment contains `CLAUDE_CODE_MAX_OUTPUT_TOKENS` equal to the configured `agent_exec.max_output_tokens` (default 8192)

#### Scenario: No override preserves inherited environment
- **WHEN** `AgentExecClient` is constructed without an env override
- **THEN** the subprocess runs with the parent environment unchanged

### Requirement: Fail-closed distillation under agent unavailability

LLM distillation MUST be fail-closed across the configured external-agent chain. When one profile is missing, ineligible, rate-limited, unavailable, times out, exits non-zero, returns empty output, or returns unparseable/invalid JSON, no atom for that attempt SHALL be published and no source data SHALL be lost. Only an explicitly allowlisted retryable category MAY advance to the next profile within the global fallback budget.

#### Scenario: Retry and exhaustion limits
- **WHEN** the router handles a failed attempt
- **THEN** The complete session SHALL restart from its frozen input with one profile pinned for that attempt; staged chunks from different profiles MUST NOT be combined. After the acyclic chain or global deadline/attempt/call budget is exhausted, the session SHALL enter `parked` once with sanitized attempt-chain evidence and SHALL NOT be retried automatically until an explicit gated requeue. Input-contract, policy, unsafe, invalid configuration, and context-budget failures MUST stop without fallback. Logs and evidence MUST NOT contain raw backend output, prompts, session content, credentials, credential env names, or secret paths.

#### Scenario: Backend unavailable follows bounded retry then park
- **WHEN** the service-effective backend is unavailable for a session attempt
- **THEN** the session remains unpublished, advances only through the bounded eligible profile chain, then enters `parked` once with per-attempt failure categories and safe evidence until an explicit requeue

#### Scenario: Backend recovery permits explicit requeue
- **WHEN** deployment/config attestation and a service-effective backend probe pass after a session was parked
- **THEN** an operator MAY explicitly requeue a bounded batch without deleting the original raw session or prior failure evidence

### Requirement: Forward-only canary rollout

Switching the dream loop to `promoter: llm` SHALL apply LLM distillation to newly imported sessions only; existing `identity` slices SHALL remain untouched until backfill. The system MUST tolerate a mixed knowledge layer of `identity` and `llm` slices during the canary period without error.

#### Scenario: New session uses LLM while old slices remain
- **WHEN** the dream loop runs with `promoter: llm` after the switch
- **THEN** newly imported sessions produce LLM atoms while previously promoted `identity` slices are left in place, and the pipeline completes without error

### Requirement: Two-layer MOC rendering of distilled atoms

The MOC builder SHALL group a project's active knowledge slices by their agent-qualified session key (`distilled_from`, falling back to `source_session`) and render each session's per-session title as the navigational spine with that session's slices nested beneath it. A slice lacking a session title SHALL degrade to its basename label (or a neutral spine when no session key is present).

#### Scenario: Mixed knowledge layers
- **WHEN** the builder enumerates active slices
- **THEN** Rendering MUST remain deterministic and MUST NOT fail on a mixed `identity`/`llm` knowledge layer. (Only active knowledge slices are enumerated; a session with no slice is not listed.)

#### Scenario: Session with atoms renders hierarchically
- **WHEN** the MOC builder renders a session that has distilled atoms
- **THEN** the session title appears as the parent entry with its atoms listed beneath, linked by wikilink

#### Scenario: Slice without a session title degrades without error
- **WHEN** the MOC builder renders an active slice that has no session title
- **THEN** it is rendered under its basename (or a neutral spine when no session key is present) and no error occurs

### Requirement: External CLI-only credential boundary

Hippo SHALL invoke distillation agents only as external headless CLI processes. Hippo MUST NOT accept, resolve, persist, log, or attest provider API-key values, credential env names, OAuth state, secret-file paths, provider base URLs, or direct provider HTTP/SDK configuration.

#### Scenario: Removing legacy provider routes
- **WHEN** Hippo loads or migrates legacy settings
- **THEN** Legacy `openai-compatible`, `base_url`, `api_key_env`, direct HTTP clients, provider proxy environment wiring, and direct Gemma TCP routes SHALL be removed from runtime and either rejected or explicitly removed by migration.

#### Scenario: External redaction before migration
- **WHEN** migration encounters a direct-provider field
- **THEN** Any prohibited direct-provider field containing a non-empty value—including a credential, credential env name, OAuth state, secret path, or provider URL—SHALL block migration as `operator-redaction-required`; Hippo SHALL report only the field/path and MUST NOT copy, back up, apply, resolve, or log the value. The operator MUST sanitize it outside Hippo before migration can continue.

#### Scenario: Router consistency
- **WHEN** a supported task invokes an agent
- **THEN** Atomization, importer title generation, and SkillOpt SHALL use the same external-agent router so no provider-specific side channel bypasses the profile and provenance contract.

#### Scenario: Legacy direct-provider configuration is rejected
- **WHEN** runtime or migration input contains a provider base URL, API-key field/env-name, or direct HTTP backend
- **THEN** normal processing SHALL fail before agent invocation and migration SHALL report the retired field without reading or copying any credential value

#### Scenario: External CLI owns authentication
- **WHEN** a selected CLI requires login or OAuth refresh
- **THEN** the CLI SHALL perform that lifecycle outside Hippo, and Hippo SHALL expose only a sanitized auth failure category eligible for policy-controlled fallback

### Requirement: Declarative external-agent profiles

Each profile SHALL declare at least `id`, `tier`, `priority`, typed `traits`, allowed `task_classes`, `model`, `effort`, `supported_efforts`, `argv`, `timeout`, eligibility constraints, and fallback policy. Dream SHALL select only profiles whose `task_classes` include `atomization` and whose zero-tool/no-MCP/no-custom-instructions/no-ask-user/no-remote restrictions are verifiably effective.

#### Scenario: Command rendering
- **WHEN** the router prepares a profile invocation
- **THEN** `argv` SHALL be a token list executed with `shell=False`; aliases, shell functions, `bash -c`, `sh -c`, shell interpolation, permission bypass, `--yolo`, `--autopilot`, and tool-enabled execution are forbidden. The prompt SHALL be supplied only through stdin and `{PROMPT}` SHALL be invalid in command templates. Only complete-token `{MODEL}` and `{EFFORT}` placeholders MAY be rendered, after profile-specific allowlist validation.

#### Scenario: Service environment
- **WHEN** the service launches a profile
- **THEN** The executable SHALL resolve in the service environment; a `.bashrc` alias such as `cg` is insufficient and requires a real external launcher executable. Child processes SHALL receive a fixed minimal non-secret environment allowlist instead of inherited `os.environ`; provider credential variables and configurable credential pass-through are forbidden. A CLI that needs env-based authentication SHALL use an external launcher that obtains and injects credentials outside Hippo.

#### Scenario: Interactive shell alias is not deployable
- **WHEN** a profile command resolves only because an interactive shell defines an alias or function
- **THEN** service-effective validation SHALL mark the profile ineligible without invoking a shell

#### Scenario: Prompt in argv is rejected
- **WHEN** an agent template contains `{PROMPT}`, shell interpolation, or a prompt argument
- **THEN** configuration validation SHALL fail before any session content reaches a process argument or process list

#### Scenario: Built-in commands accept the prompt from stdin
- **WHEN** Hippo ships a built-in profile or backend preset
- **THEN** its `argv` MUST NOT end with a flag that requires a value. A built-in profile whose executable is a launcher that Hippo does not install SHALL ship disabled, and the matching preset SHALL be reported as unavailable by `hippo doctor` and rejected by `hippo init --backend`

#### Scenario: Operator-defined profile reuses a built-in id
- **WHEN** the canonical config defines a profile with the same `id` as a built-in one
- **THEN** Hippo SHALL use that profile exactly as declared and MUST NOT merge, rewrite, or disable it based on the built-in definition

#### Scenario: Unsupported effort is rejected
- **WHEN** configured effort is not in that profile's `supported_efforts`
- **THEN** configuration validation SHALL fail rather than passing a guessed flag or silently changing effort

#### Scenario: Child environment is minimized
- **WHEN** the systemd manager environment contains provider tokens or unrelated secrets
- **THEN** the selected agent SHALL receive only the fixed non-secret child-environment allowlist and no provider credential variable from Hippo

### Requirement: Deterministic tiered fallback

The default ordered groups SHALL be Tier 1 `claude` and `codex` as difficult-decision judges, Tier 2 `agy` and `cg` as fast-response/heavy-work agents, and Tier 3 `co-gem`, `claude-gem`, and custom local profiles as low-cost fallback. Exact order within a tier SHALL use explicit numeric priority. Traits SHALL be reviewable routing metadata, not free-form instructions that permit the model to choose its successor.

#### Scenario: Routing and retry authority
- **WHEN** the router builds a chain
- **THEN** The fallback graph SHALL be acyclic and constrained by a global deadline, maximum attempts, maximum agent calls, and per-profile circuit breaker/cooldown. Dream profiles SHALL disable CLI-native model fallback/retry; a CLI for which preflight cannot prove native fallback is disabled SHALL be ineligible, so Hippo remains the sole routing and budget authority.

#### Scenario: Session and call bounds
- **WHEN** the session has been packed into chunks
- **THEN** The global deadline SHALL scale with the number of prompt chunks the session was packed into, bounded by a fixed floor and a fixed ceiling, so that a session's chain budget bears a defined relationship to the work it contains. The per-call timeout SHALL remain a separate fixed bound and MUST NOT be widened by this scaling; hang protection is not negotiable. A profile MAY declare a maximum session size it is suited for; when a session exceeds that declaration the profile SHALL be ineligible for that session, SHALL be recorded in attempt provenance, and MUST NOT consume an agent call.

#### Scenario: Routing after a response
- **WHEN** the router evaluates an attempt outcome
- **THEN** A valid `no_findings` response SHALL be success and MUST NOT trigger fallback. Allowlisted profile-ineligible, auth, rate-limit, capacity, timeout, transport/process, empty-output, and invalid-output categories MAY advance; deterministic input-contract, policy/config, unsafe, or context-budget failures MUST NOT. Success after one or more failed profiles SHALL be reported as `degraded-success`, retaining every prior failure and the fallback reason. Exhaustion SHALL park the session once.

#### Scenario: Resuming a partial session
- **WHEN** the router advances to another profile
- **THEN** Chunk outputs that already passed response validation SHALL be retained across profile transitions: the next eligible profile SHALL resume from the first chunk that has no validated output rather than repeating validated work. The prompt sequence SHALL remain frozen and every chunk SHALL still be validated individually. Retention MUST NOT weaken exhaustion semantics: when no profile can complete the remaining chunks the session SHALL still be parked exactly once with no partial publication.

#### Scenario: Primary auth failure falls back deterministically
- **WHEN** the first Tier 1 profile returns a sanitized auth failure and policy allows fallback
- **THEN** the next eligible profile in explicit priority order SHALL continue the session from the first chunk without a validated output and successful output SHALL be marked `degraded-success`

#### Scenario: Chain budget scales with session size
- **WHEN** a session is packed into more chunks than the fixed floor budget can cover
- **THEN** the chain deadline SHALL scale with the chunk count up to the fixed ceiling, and each individual agent call SHALL still be bounded by the unchanged per-call timeout

#### Scenario: Oversized session skips an unsuited profile without cost
- **WHEN** a session's chunk count exceeds a profile's declared maximum session size
- **THEN** that profile SHALL be ineligible for the session, SHALL appear in attempt provenance, and SHALL consume no agent call

#### Scenario: Validated chunks survive a profile transition
- **WHEN** a profile validates the first chunks of a session and then fails on a later chunk
- **THEN** the next eligible profile SHALL be asked only for the chunks that have no validated output, and the validated outputs SHALL be reused rather than regenerated

#### Scenario: Safety failure does not fallback
- **WHEN** a profile attempt detects an input-contract, policy, unsafe, invalid-config, or context-budget failure
- **THEN** the session SHALL fail closed immediately without invoking another agent

#### Scenario: Entire chain is exhausted
- **WHEN** every allowed profile fails within the global budgets or is circuit-open/ineligible
- **THEN** the session SHALL be parked exactly once with the ordered attempt chain and no partial publication

#### Scenario: Native fallback cannot be disabled
- **WHEN** profile preflight cannot prove that the external CLI's own model fallback/retry is disabled
- **THEN** that profile SHALL be ineligible for Dream and MUST NOT consume a session attempt

### Requirement: Profile-bound cache and attempt provenance

Distillation cache identity SHALL include task class/operation, response-schema hash/version, router-contract version, profile ID/revision, tier, requested model, requested effort, rendered command fingerprint, effective config hash, skill hash, and prompt hash.

#### Scenario: Attempt identity and cache isolation
- **WHEN** the router records or reuses a result
- **THEN** Processing records and atoms SHALL retain the selected profile/tier, attempt index, requested model/effort, observed model when verifiable, model-verification status, elapsed time, sanitized failure category, fallback reason, and command/config/skill/build identities. A cache entry or staged output from one operation, schema, profile, or profile revision MUST NOT satisfy another.

#### Scenario: Mixed-profile provenance
- **WHEN** several profiles contribute validated chunks
- **THEN** When more than one profile contributed validated chunks to a single session, provenance SHALL identify the producing profile for each chunk, and the session-level record SHALL report `degraded-success`. A session completed by multiple profiles MUST NOT be recorded as the product of a single profile.

#### Scenario: Eligibility changes
- **WHEN** a routing declaration changes
- **THEN** Routing declarations that change which profile is eligible for a session SHALL participate in cache-namespace identity so that a routing change cannot replay outputs produced under different routing, while leaving the rendered command fingerprint unchanged when the command itself is unchanged.

#### Scenario: Agent configuration change invalidates cache
- **WHEN** task class, response schema, router contract, profile, model, effort, command template, config, skill, or prompt changes
- **THEN** the previous cache entry SHALL not be reused and provenance SHALL identify the new request independently

#### Scenario: Mixed-profile session records a producer per chunk
- **WHEN** one profile validates some chunks of a session and another profile validates the rest
- **THEN** provenance SHALL record which profile produced each chunk and the session SHALL be reported as `degraded-success`

### Requirement: Session semantic content preservation

The importer SHALL represent the generated session title separately from all adapter-provided assistant outcomes. A normalized session SHALL preserve every ordered, complete assistant output in `assistant_messages`; `assistant_summary` SHALL remain a compatibility field equal to the final non-empty assistant message. Neither field MAY be truncated by the importer. Title generation MUST NOT overwrite or replace either semantic field.

#### Scenario: Inbox and snapshot identity
- **WHEN** the importer renders a captured session
- **THEN** The rendered inbox artifact SHALL use the generated `session_title` for title metadata and SHALL preserve the original assistant outcomes in the semantic body consumed by atomization. Each snapshot SHALL carry a unique `capture_id`; an explicit `parent_session_id` SHALL be retained only when supported by source evidence. Legacy payloads SHALL derive `capture_id` from the byte-preserved raw payload SHA-256.

#### Scenario: Missing original outcomes
- **WHEN** a legacy session is migrated
- **THEN** When old source data no longer contains the original outcome, migration MUST report that evidence as unavailable and MUST NOT substitute a generated title as if it were the original outcome.

#### Scenario: Generated title does not replace assistant outcome
- **WHEN** an adapter supplies an assistant summary and title generation produces a different session title
- **THEN** the inbox title metadata SHALL contain the generated title and the body summary SHALL retain the adapter-provided outcome byte-for-byte after normalization

#### Scenario: Irrecoverable historical summary is not invented
- **WHEN** a historical inbox artifact contains only the generated title and its source archive cannot reconstruct the original summary
- **THEN** migration SHALL leave the unavailable summary explicitly unresolved and MUST NOT copy the title into the summary field

#### Scenario: Multiple full assistant outcomes survive normalization
- **WHEN** a transcript contains multiple assistant text messages including one longer than 2,000 characters
- **THEN** `assistant_messages` SHALL preserve all messages in source order without truncation and `assistant_summary` SHALL equal the final non-empty message

#### Scenario: Capture identity does not collapse changed content
- **WHEN** two snapshots share tool and session ID but have different capture IDs or different ordered semantic content
- **THEN** both raw snapshots SHALL be archived and the newer semantic content SHALL not be discarded by a coarse completeness comparison; when both snapshots carry comparable capture timestamps, an older late-arriving snapshot SHALL NOT replace the newer canonical inbox artifact

### Requirement: Bounded zero-tool distillation with a 32K minimum provider context

Every eligible Dream external-agent profile SHALL declare a provider context of at least 32,768 tokens, while retaining fixed limits of at most 12,000 deterministically estimated input tokens, 2,048 output tokens, a 10 percent input safety margin, and an independent 48 KiB UTF-8 prompt-transport gate. A larger provider context MUST NOT raise these fixed execution limits. Fixed skill, schema, and project-registry prompt content SHALL be charged before session fragments.

#### Scenario: Chunk packing and execution
- **WHEN** the distiller processes session fragments
- **THEN** Fragments SHALL be packed in source order; an oversized individual fragment SHALL be split deterministically at paragraph boundaries, labeled `part n/m`, and fully covered without tail truncation. Chunks SHALL execute sequentially with parallelism one, each agent call SHALL be bounded by a 600-second per-call timeout, and each profile SHALL be called at most once per chunk per attempt: a failed profile ends its attempt and the next eligible profile resumes from the first chunk without a validated output, with at most six attempts per session and an agent-call budget of `min(20, max(6, chunk_count + 2))` only when `max_agent_calls` is the default 6 (a configured value of 5 or less is used as-is, not scaled). All chunk outputs SHALL remain staged until every chunk succeeds; the system SHALL use only deterministic local deduplication and MUST NOT invoke a reducer model. A budget that cannot be satisfied SHALL fail closed as `context_budget_exceeded`.

#### Scenario: Profile isolation
- **WHEN** Dream verifies an external CLI
- **THEN** Each profile SHALL use its CLI-specific flags or isolation mechanism to enforce the equivalent of no available tools, no builtin MCPs, no custom instructions, no user interaction, and no remote export; inability to prove the restriction SHALL make that profile ineligible rather than silently falling back to a tool-enabled mode.

#### Scenario: Large session is fully covered by ordered chunks
- **WHEN** a session is approximately 53K estimated tokens
- **THEN** the atomizer SHALL produce multiple ordered stdin prompts whose fragment-part coverage is complete and non-overlapping, each within both token and prompt-transport budgets

#### Scenario: Provider boundary is explicit
- **WHEN** operator-declared provider context is 32,767, 32,768, 32,769, or 262,144 tokens
- **THEN** only values at least 32,768 satisfy the provider gate and all accepted prompts still satisfy the stricter 12,000-token and 48 KiB gates

### Requirement: Explicit canonical LLM disposition

The canonical response SHALL be exactly an object with fields `schema_version`, `disposition`, `reason`, and `findings`. `schema_version` SHALL equal `1`; `disposition` SHALL be either `findings` or `no_findings`; unknown fields on the canonical wrapper object and surrounding non-whitespace noise SHALL be invalid. `findings` SHALL contain one or more valid proposals and use `reason=null`.

#### Scenario: Invalid proposals and extra fields
- **WHEN** a proposed finding is validated
- **THEN** A proposal with a hard schema violation — missing or blank `title`, invalid `artifact_kind`, wrong field type, empty `body`, or empty `source_fragment_indices` — SHALL invalidate the entire response rather than publish a salvageable subset, because retrying a partially published response would non-deterministically lose findings. An unknown field on an individual proposal SHALL instead be a soft violation: the field SHALL be dropped deterministically, a warning naming the proposal index and the dropped field names SHALL be recorded for observability, the remaining fields of that proposal and every other proposal SHALL still be validated and produced, and the drop MUST NOT consume a retry or trigger fallback.

#### Scenario: Source project and response compatibility
- **WHEN** the distiller decodes a session response
- **THEN** When the source session has a known project, that pinned source project SHALL override model re-homing. `no_findings` SHALL contain an empty findings list and a non-empty reason. During one compatibility version, a non-empty legacy proposal array MAY be accepted. A legacy empty array, empty wrapper, empty stdout, malformed type, or unknown wrapper field SHALL be invalid and MUST NOT produce `promoted`.

#### Scenario: Terminal session status
- **WHEN** all chunk results have been evaluated
- **THEN** `promoted` SHALL require `accepted_slices >= 1`. Only explicit successful `no_findings` responses from every chunk MAY terminate with zero slices, using the distinct terminal state `no-findings` and retaining the reasons.

#### Scenario: Failed attempt evidence
- **WHEN** a chunk is retried or the session is parked
- **THEN** Parked evidence SHALL retain only structured failure metadata plus the byte count and SHA-256 of invalid model stdout; it MUST NOT persist the stdout text because a backend can echo private prompt content. Each chunk attempt SHALL clear any previous chunk's in-memory stdout before execution.

#### Scenario: Empty legacy array is invalid
- **WHEN** the backend returns `[]` or a wrapper containing an empty findings array without an explicit `no_findings` disposition and reason
- **THEN** the attempt SHALL consume the bounded invalid-output retry path and MUST NOT record `promoted`

#### Scenario: Explicit no-findings terminates without a slice
- **WHEN** every chunk returns a valid `no_findings` response with a non-empty reason
- **THEN** the session SHALL enter terminal `no-findings`, delete its fragments, and never create a zero-slice promoted record

#### Scenario: Unknown proposal field is soft-repaired without killing the response
- **WHEN** a response contains valid proposals plus one proposal that carries a schema-unknown field such as `tags2`
- **THEN** the unknown field SHALL be dropped deterministically with a warning naming the proposal index and the dropped field names, and every proposal — including the repaired one — SHALL be produced without invalidating the response

#### Scenario: Hard proposal violation still invalidates the entire response
- **WHEN** any proposal in a response is missing `title`, has an invalid `artifact_kind`, an empty `body`, or an empty `source_fragment_indices`
- **THEN** the entire response SHALL be invalid, no proposal from that response SHALL be published, and the attempt SHALL follow the bounded retry/park path

### Requirement: Canonical semantic atom title before publication

Each LLM proposal title SHALL be persisted as canonical `title` and MAY also be mirrored to `atom_title` for compatibility. Every published atom title MUST pass the same generic-title predicate used by retrieval-pool classification. The system MAY perform one bounded repair per proposal through the same canonical distiller; if the repaired title is blank or still generic, only that finding SHALL be withheld. A session with no acceptable title SHALL follow the bounded retry/park path.

#### Scenario: Title selection in the MOC
- **WHEN** the MOC builder labels a published atom
- **THEN** MOC naming MUST prefer canonical `title`, then compatibility `atom_title`, and MUST NOT replace a valid semantic title with an artifact/project fallback.

#### Scenario: Proposal title survives write, link, and index
- **WHEN** the LLM returns a specific valid title for an atom
- **THEN** that exact semantic title SHALL remain canonical through note write, MOC naming/linking, and retrieval indexing

#### Scenario: Only the finding with an unrepairable title is withheld
- **WHEN** a session yields several findings and the bounded repair of one of them is blank or still fails the generic-title predicate
- **THEN** that finding SHALL NOT be published, every other finding SHALL proceed through the remaining publication gates, and the session SHALL be recorded as `promoted` with `accepted_slices` counting only the published atoms
- **AND** the `promoted` ledger event SHALL list each withheld finding in `dropped_findings` with its original `title`, `repaired_title`, `reason`, and `source_fragments`; titles SHALL be redacted and length-bounded, and the finding body MUST NOT be recorded. The field SHALL be absent when nothing was withheld
- **AND** the run summary SHALL count withheld findings in `title_dropped` and emit one warning per affected session, so the run reports `partial`; unlike noise filtering, withholding a finding loses distilled content

#### Scenario: Relation to a withheld finding
- **WHEN** a published finding has a `relates_to` target that was withheld
- **THEN** no edge to the withheld finding SHALL be written, and the relation SHALL be skipped with a warning like any other unresolved target

#### Scenario: Session without any acceptable title is not marked promoted
- **WHEN** every finding of a session still has a blank or generic title after the bounded repair
- **THEN** no atom from that session SHALL be published, the session SHALL be recorded as neither `promoted` nor `no-findings`, and the failure SHALL enter bounded retry/park evidence

#### Scenario: Failed repair call is not a bad title
- **WHEN** the repair call for one finding raises an agent error or times out while other findings already have acceptable titles
- **THEN** the failure is retryable and MUST NOT be treated as an unacceptable title: the session SHALL be parked with the failure category of that error and no atom from the session SHALL be published

#### Scenario: Schema violations still invalidate the whole response
- **WHEN** a response contains a proposal with a hard schema violation
- **THEN** the entire response SHALL remain invalid; withholding a single finding applies only to titles, which are judged after the response has been accepted

#### Scenario: Rerun reaches the same title decisions
- **WHEN** a session is processed again with the same distiller output and cached repair results
- **THEN** the same findings SHALL be published and withheld without issuing another repair call

### Requirement: Rich project identity is distinct from filesystem placement

The atomizer SHALL treat a validated project-registry ID as authoritative metadata even when the ID is not a safe single path component. Filesystem placement SHALL derive a collision-resistant stable directory key from a readable normalized prefix plus a canonical-ID hash at the path boundary, without changing the canonical project ID stored in frontmatter and ledgers.

#### Scenario: Project inheritance
- **WHEN** the atomizer assigns a project to a finding
- **THEN** A known source project SHALL be inherited by all atoms by default and MUST NOT be silently changed by the LLM. Only a source project that is explicitly `_unknown` MAY be resolved from the union of legacy and generated project registries.

#### Scenario: Remote-form project remains canonical
- **WHEN** an imported session carries a registry-valid remote-form project ID
- **THEN** the atom frontmatter and ledgers SHALL preserve that exact ID while the knowledge path uses its safe derived directory key

#### Scenario: LLM cannot re-home a known source project
- **WHEN** a session has a known source project but the LLM returns another project
- **THEN** the system SHALL retain the source project and record the proposal mismatch without publishing under the returned project

#### Scenario: Sanitizer collision does not merge projects
- **WHEN** two canonical project IDs would produce the same legacy sanitized path component
- **THEN** their hashed directory keys SHALL remain distinct and migration SHALL record any old-path-to-new-path mapping before moving knowledge

### Requirement: Verifiable and honest distillation provenance

Every promoted processing record and atom SHALL carry distillation provenance sufficient to identify the profile revision, tier, attempt index, requested model and effort, observed model when verifiable, model-verification status, command fingerprint, fallback reason, config hash, skill hash, Hippo version, and build commit. Secrets, credential env names, secret paths, raw credentials, provider URLs, and personal executable paths MUST NOT be persisted.

#### Scenario: Unverified model identity
- **WHEN** the CLI provides no authenticated model identity
- **THEN** An external CLI that does not return authenticated model identity MUST record the observed model as unknown/unverified; a configured label MUST NOT be represented as the observed model.

#### Scenario: Custom argv model cannot be proven
- **WHEN** a custom argv backend succeeds but returns no verifiable model identity
- **THEN** the atom SHALL record the requested model separately, observed model as null/unknown, and verification status as unverified

#### Scenario: Backend failure preserves safe diagnostics
- **WHEN** an agent process exits non-zero
- **THEN** retry/park evidence SHALL include a bounded sanitized stderr excerpt and exit code without storing the prompt, raw model output, credential-like values, or control sequences

### Requirement: Promotion and run-level publication integrity

Per-session promotion SHALL require every published atom to have valid semantic content, canonical non-generic title, authoritative project identity, valid frontmatter, and valid checksum before the processing ledger records `promoted`. The atomizer SHALL accept a dream `run_id`, return the exact `produced_slice_ids`, and persist their correlation so dream can reconcile them after MOC/index publication across disk metadata and both metadata/FTS retrieval surfaces.

#### Scenario: Publication discrepancy
- **WHEN** an expected atom is missing or excluded
- **THEN** A missing or excluded atom SHALL make the run degraded or failed with an explicit reason; process exit success alone MUST NOT be interpreted as publication success.

#### Scenario: Written atom missing from index degrades run
- **WHEN** a session is promoted to a valid knowledge file but the run-level index reconciliation cannot find that atom
- **THEN** dream SHALL NOT report `ok` and SHALL expose the missing slice ID and reason in machine-readable health output

#### Scenario: Fully closed atomization run is ok
- **WHEN** all produced atoms pass semantic and integrity gates and appear in both metadata and FTS index surfaces
- **THEN** dream SHALL report `ok` with the reconciled produced/indexed counts

### Requirement: Local-harness pass-2 input slicing by fragment indices

The contrib local-vllm harness's second map-reduce pass (per-concept write) SHALL slice the rendered prompt down to the fragment blocks named by the concept's `fragment_indices`, expanded by a ±1 neighbor window, and SHALL preserve the prompt preamble and the `## Output` instruction block verbatim, instead of resending the full fragment payload for every concept.

#### Scenario: Slicing and fallback rules
- **WHEN** the harness selects fragments from a rendered prompt
- **THEN** Slicing SHALL be a pure string transformation over the existing `[fragment N]` markers and MUST NOT require any change to the prompt contract produced by the atomizer prompt builder.
- **AND** When slicing cannot be trusted — no fragment markers are found, the index set is empty, or every index is out of range — the harness SHALL fall back to the unmodified full prompt and SHALL emit a warning; a slicing failure MUST NOT cause the concept write itself to fail.

#### Scenario: Concept write sends only its fragment neighborhood
- **WHEN** pass 2 writes a concept whose `fragment_indices` cover a strict subset of the session's fragments
- **THEN** the request payload SHALL contain only the selected fragment blocks (±1 neighbor) plus the preamble and the `## Output` block, and SHALL be smaller than the full prompt

#### Scenario: Untrusted slicing falls back to the full prompt
- **WHEN** slicing finds no `[fragment N]` markers, or the concept's index set is empty or entirely out of range
- **THEN** the harness SHALL send the unmodified full prompt, SHALL log a warning, and the concept write SHALL proceed without failing

### Requirement: Skipped-profile provenance on chain-budget exhaustion

Before breaking on budget exhaustion, the router SHALL record one attempt per remaining enabled, task-class-matching profile except those with an open circuit. Use `failure_category="ineligible"`, zero elapsed time and no agent call. Use `session_deadline` for expiry before an attempt and `session_budget` when the deadline or call budget triggers a non-fallback `budget` error mid-attempt. Open circuits SHALL remain silent because they would also be skipped with sufficient budget.

#### Scenario: Parking preserves the terminal attempt
- **WHEN** the router appends provenance after exhausting the chain budget
- **THEN** Skipped-profile records MUST NOT alter dispatch order, deadline arithmetic, fallback semantics, or park behavior, and neither reason string may be added to the fallback-category allowlist. In particular, the exhausted-chain error raised for parking SHALL take its `category`, `profile_id`, `exit_code`, and `stderr` from the terminal attempt that actually ran (or was recorded by the pre-existing ineligible path), never from an appended skip record.

#### Scenario: Attempt counts after a budget break
- **WHEN** the router serializes a chain with skipped profiles
- **THEN** Because skip records are appended only after the loop has already decided to break, the attempts list MAY exceed `max_attempts`; the records are provenance-only, park attempt counts derived from the list length therefore include never-executed profiles, and serialization stays bounded by the existing provenance attempt cap. The ordered attempt chain handed to parking SHALL therefore account for every enabled, task-class-matching, non-circuit-open profile, so a profile can no longer vanish from provenance because the chain budget was exhausted before its eligibility was evaluated.

#### Scenario: Deadline break records the profiles it skipped
- **WHEN** earlier profile attempts consume the entire chain deadline before the router reaches later enabled, task-class-matching profiles
- **THEN** each skipped profile SHALL appear in attempt provenance as `ineligible` with reason `session_deadline`, consuming no agent call, and the session SHALL otherwise park exactly as before — the raised error's `category` / `profile_id` / `stderr` SHALL come from the last profile that actually ran

#### Scenario: Mid-attempt budget exhaustion records the profiles it skipped
- **WHEN** the deadline or agent-call budget runs out inside an attempt (e.g. a multi-chunk session whose earlier chunks consume the whole budget), so the chunk loop raises the non-fallback `budget` category and the router breaks
- **THEN** each remaining enabled, task-class-matching profile SHALL appear in attempt provenance as `ineligible` with reason `session_budget`, consuming no agent call, and the raised error SHALL report the terminal real attempt (`category="budget"`, the failing profile's id)

#### Scenario: Open circuit at the chain-budget break
- **WHEN** a chain-budget break occurs while a remaining profile's circuit breaker is open
- **THEN** that profile SHALL NOT receive a skip record, matching the main loop's silent skip of circuit-open profiles

#### Scenario: Sufficient budget leaves provenance unchanged
- **WHEN** the chain budget is not exhausted and the router walks the full profile chain
- **THEN** attempt records SHALL be identical to the pre-change behavior with no skipped-profile records appended

