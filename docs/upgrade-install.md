# 安裝與升級

## 一般升級

```bash
systemctl --user stop paulsha-hippo-dream.timer      # 不再觸發新的一輪
flock ~/.agents/memory/runtime/locks/dream.lock true # 等進行中的 dream 結束
pipx install --force git+https://github.com/hamanpaul/paulsha-hippo@v1.0.4
hippo install hooks
hippo install service --enable                       # 更新服務檔並重新啟用排程
hippo doctor
```

- 只執行 `pipx install` 不會更新 hooks 與服務，`hippo doctor` 會報 `build mismatch`。
- hooks 更新後，Codex CLI 要在 `/hooks` 重新信任。
- `hippo install all --force` 以單一交易完成 hooks、服務與設定遷移，失敗時自動回復；加 `--dry-run` 可先看範圍。
  它需要 systemd user service、沒有其他 hippo 程序在執行，並會實際呼叫每個啟用中的蒸餾 CLI，任何一個失敗就中止。
- 升級或回到舊版前，先看[各版 Release 說明](https://github.com/hamanpaul/paulsha-hippo/releases)的注意事項。

以下是安裝與升級交易的詳細規則。

## Ownership-manifest install boundary

The release package ships `paulsha_hippo/install-manifest.json`, which declares
what `hippo install all` may touch. `config.yaml` is create-only: an existing
file is kept, then migrated and given absolute backend paths by the install
flow. Hooks, service, timer, and registry producer are updated by the runtime
plan. If a manifest lists exclusive files, drift that is not explained by the
previous Hippo state blocks the transaction, even when `--force` is present.

```text
hippo install all --force --dry-run
hippo install all --force
```

The transaction writes `.hippo-install-state.json` below the target. The
write-ahead journal and backups live in a separate transaction root, by default
`hippo-install-<random>` in the system temporary directory; `--transaction-root`
overrides it. Exclusive files receive Hippo-only preimages. Shared JSON files never
receive a whole-file backup: only the declared owned entries and their inverse
patch are recorded. Rollback first checks that each owned key still has the
expected post-apply value; a concurrent operator edit returns
`rollback-blocked` and is preserved.

Protected paths include memory/raw/archive/knowledge, processing and dream
ledgers, retrieval indexes, recovery manifests, generated project registry,
shell startup files, external launcher/config roots, and credential stores.
Unknown stale-looking files are preserved.

Without `--runtime-plan`, the packaged `install-runtime-plan.json` is used. It
is bound to the packaged manifest and applies only to the canonical config root
(`~/.config/paulsha-hippo` by default); any other `--target-root` is dry-run
only.  A custom `--manifest` or target needs a reviewed runtime plan with
tokenized commands for every writer/service phase and every compensation
phase.  The plan is validated without a shell, inherited manager
environment, or command interpolation; doctor and enabled-profile probes are
mandatory post-apply gates.

## Artifact upgrade transaction

The independent artifact runner is a staged, resumable transaction.  A plan
must include tokenized, allowlisted argv for every deployment phase and for
both rollback surface restores.  Missing phases are rejected before the
artifact is switched; a plan without these commands is safe for dry-run only.

The internal `artifact_switch` is only an atomic archive copy into the
transaction target.  It is not a package deployment and must not be reported
as one.  A release-ready command plan therefore has to include the reviewed,
tokenized package switch itself, for example
`pipx install --force <candidate-wheel>`, in the `artifact_switch` phase (and
an equivalent old-wheel package switch in the rollback surface).  A plan that
only copies an archive or restarts a service remains incomplete for a real
release, even when its local artifact hash is correct.

The apply phase order is fixed and journaled:

```text
stop_drain
artifact_switch
hook_reinstall
service_reinstall
daemon_reload
service_restart
project_registry_producer_wiring
doctor
effective_profile_verification
```

The injected runner receives one phase at a time with a bounded timeout,
profile ID, transaction-root working directory, and a minimal environment.
It never receives inherited credentials, a shell command, or shell startup
files.  The default subprocess adapter uses `shell=False`; tests and a
release orchestrator can inject a runner to perform the environment-specific
fence, hook, service, and producer-wiring operations.

The default adapter accepts empty stdout or exactly one UTF-8 JSON object no
larger than 16 KiB.  The object may contain only scalar, allowlisted evidence
keys; raw text, invalid JSON, nested values, unsupported fields, protected
credential-shaped content, and oversized output fail closed.  The actual
process return code is always retained as `returncode`, including when output
validation fails.  Stderr is discarded and is never journaled.

`project_registry_producer_wiring` is not permission to edit registry data.
Its successful result must attest both that producer wiring was installed and
that the atomizer consumed the generated registry contract.  The final
effective-profile result must attest the requested profile ID and candidate
artifact SHA-256.  Mismatches fail closed.

```text
hippo upgrade plan --candidate <wheel> --target-root <artifact-root> \
  --command-plan <reviewed-commands.json> --out <plan.json>
hippo upgrade prepare --plan <plan.json> --transaction-root <tx>
hippo upgrade apply --manifest <tx>/upgrade.json --force
hippo upgrade rollback --manifest <tx>/upgrade.json
```

The CLI-generated `plan` is intentionally a commandless skeleton because
environment-specific deployment argv is not guessed.  It is valid for plan,
prepare, and dry-run inspection only; a release orchestrator must enrich it
with every `phase_commands` and `rollback_commands` entry before a real
`apply --force`.  The complete-plan gate rejects the skeleton before any
artifact mutation.

`plan` and `prepare` are non-deploying stages.  `apply --dry-run` validates the
prepared candidate and reports the fixed phase order without invoking a
runner or mutating the target.  A successful apply can be called again: the
second call returns `already-applied` without rerunning commands.  A failed
post-switch phase automatically restores the hash-pinned old artifact and
attempts `rollback_hook_restore` followed by `rollback_service_restore`.
The write-ahead manifest retains every phase attempt, command argv, bounded
result metadata, failure, rollback state, and artifact hash; a failed restore
is recorded as `rollback-blocked` rather than hidden.

The runner deliberately does not receive permission to touch memory/raw,
knowledge, append-only ledgers, indexes, project-registry data, credentials,
or shell rc files.  Those paths are outside the artifact transaction.
