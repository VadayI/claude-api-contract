# Family core — versioned source

This directory is the shared-core source in the API-contract repository. Django
and React vendor it by exact commit through `scripts/ai/core_sync.py`; the
contract repository delivers it from the local source by content digest. The
delivery decision is [ADR 0001](docs/ai/decisions/0001-portable-family-core.md).
Integrated so far: P04 production structure, P05 detector/exact-candidate runner
([runner.md](docs/ai/runner.md)), P06 CI mode/hooks and the P09 readiness
resolver with the P11 readiness agent ([readiness.md](docs/ai/readiness.md): evidence, run CLI, report), the P07 project-state migration
([project-state-migration.md](docs/ai/project-state-migration.md)) and session
continuity ([session-continuity.md](docs/ai/session-continuity.md): start context,
documentation map, per-session records), with the D17 working-directory gate
(`scripts/ai/workdir.py`; move checklist in [wsl-ext4-migration.md](docs/ai/wsl-ext4-migration.md)). The Q02 hook standard (D18: absolute hook paths, `AI_PYTHON`, fail-closed `onFailure`; D26: anchored path rules) is checked by `scripts/ai/hook_check.py`, see [hooks.md](docs/ai/hooks.md). The P08 Git lifecycle G0-G9
([git-lifecycle.md](docs/ai/git-lifecycle.md): inspect, commit task paths, verify,
share, merge on the user's command, evidence-based cleanup) is in progress; P08b added
the G9 release (`scripts/ai/git_release.py`), one working branch per repository (D13)
and the D14 guard for template-delivered files (`scripts/ai/template_guard.py`).
P10 adds the onboarding of a foreign project, one that is not derived from a template
(`scripts/ai/onboarding.py`, [onboarding.md](docs/ai/onboarding.md), [ADR 0002](docs/ai/decisions/0002-project-onboarding.md)):
read-only inventory through hardened Git, a controlled export, a Docker isolation plan
the user runs (create → inspect → check → start), an English `REPORT.md` with script-owned
blocks and a receipt, and `apply --plan`, the only write into the target.
The 55-step workflow inventory is the static P05 record of the upstream
workflows at that time; it is not re-derived from current workflow files.

Project configuration and instruction catalog schemas now have an offline
standard-library validator; see [machine contracts](docs/ai/schemas.md) for its
supported vocabulary, policy checks and CLI. This does not create project settings
or claim operational evidence. Shared [launchers](docs/ai/launchers.md) now provide
explicit environment initialization and PowerShell/Bash wrappers; existing stack
entry-point migration remains pending. The [runtime compatibility matrix](docs/ai/runtime-compatibility.md)
records measured support, optional MCP mappings and unverified capabilities.
The [shared adapter generator](docs/ai/adapter-generation.md) preserves full source
rules and checks ownership before updating outputs, including explicit legacy
pilot migration. Stack installer integration remains a separate acceptance step.

Python 3.13+ is required; only its standard library is used. This adds no runtime
dependency to a React, Django or contract application.

```text
python -m unittest discover -s template-core/tests -p "test_*.py"
python template-core/scripts/ai/detector.py --repository .
python template-core/scripts/ai/session_context.py --root . --check
python template-core/scripts/ai/workdir.py --root .
python template-core/scripts/ai/hook_check.py --root . settings
python template-core/scripts/ai/hook_check.py version
python template-core/scripts/ai/git_lifecycle.py --root . inspect --fetch
python template-core/scripts/ai/git_lifecycle.py --root . release --version 1.0.0 --dry-run
python template-core/scripts/ai/template_guard.py --root . status
python template-core/scripts/ai/runner.py --repository . --candidate FULL_SHA --base FULL_SHA --catalog template-core/templates/ai/checks/contract.json --output .ai-runtime/results/full.json
python template-core/scripts/ai/readiness.py profile.json
python template-core/scripts/ai/readiness.py profile.json --evidence evidence.json
python template-core/scripts/ai/readiness_run.py plan --profile staging --phase pre_deploy
python template-core/scripts/ai/readiness_run.py verdict --run <run>
python template-core/scripts/ai/onboarding.py inventory --target ~/src/foreign
python template-core/scripts/ai/onboarding.py report --run-dir <run> --ci-mode local --maturity mvp
python template-core/scripts/ai/onboarding.py apply --plan <run>/onboarding-plan.json
```

The first readiness form prints a deterministic checklist, not a readiness verdict.
The evidence form returns 0 for READY/READY_WITH_LIMITATIONS, 1 for NOT_READY,
and 2 for NOT_VERIFIED or invalid configuration; a post-deploy run also takes
`--predeploy <pre-deploy verdict.json>`. Neither form deploys or starts services.
Inputs and referenced proof paths must be non-secret. The agent entry point is the
`deployment-readiness` workflow and role ([readiness.md](docs/ai/readiness.md),
[ADR 0003](docs/ai/decisions/0003-deployment-readiness.md)).

`readiness_run.py` orchestrates a run in `.ai-runtime/readiness/<run>/` (never
committed): `plan` composes the run profile for the clean checked-out revision,
the artifact (`git-tree`, `file:`, `dir:` or `image:sha256:`) and the digest of
the saved profile's `config_files`, writes the checklist and renders
`commands.sh`/`commands.ps1` for the user (evidence commands stay commented
templates); `ingest-runner` accepts one schema-valid runner result for the exact
commit, tree and bound check catalog (`--source local|github`) and maps it through
the stack's `templates/ai/readiness-bindings.json` (all bound checks PASS → PASS,
any FAIL → FAIL, otherwise NOT_VERIFIED); `add-evidence` records a manual or
target note kept under `docs/deploy/evidence/` or `.ai-runtime/readiness/` after a
secret scan that never prints the match; `verdict` resolves and stores
`verdict.json` (post-deploy reads the matching pre-deploy run automatically);
`save-profile` shows the `project.json` diff and writes only with `--yes`;
`migrate-maturity` only proposes `maturity` with its `legacy` floor from an old
`PROJECT.md` stage; `report` writes `docs/deploy/readiness/<profile>.md` with its
receipt (`readiness_report.py`, block ownership as in onboarding). Exit codes as
above; a report conflict is 1; STOP and invalid input are 2.

## Profile

A run profile is composed per run (`readiness.compose`) from
`docs/project-state/project.json` — kind, `maturity.stage`, `features`,
`maturity.legacy` — one saved profile `deployment.<name>` (target, exposure,
data, `contract_mode` for contracts, `config_files`) and the run identities:

```json
{
  "stage": "poc",
  "target": "vps_smoke",
  "kind": "react",
  "exposure": "private",
  "data": "synthetic",
  "features": [],
  "phase": "pre_deploy",
  "revision": "<40 or 64 hex commit>",
  "artifact": "git-tree:<tree sha> | sha256:<64 hex> | image:sha256:<64 hex>",
  "config": "sha256:<digest of the declared non-secret config files>"
}
```

Stages: experiment, poc, prototype, mvp, beta, production. Targets: vps_smoke,
demo, staging, live. Exposure: local/private/public. Data: synthetic/real/sensitive.
Features must explicitly list verified persistence/workers/auth/schema/frontend/
integrations capabilities. Contract profiles also select `contract_mode` artifact
or mock; artifact readiness never proves a backend. Adopted stacks need an
explicit mapping of their inherited checks. Unknown/missing settings fail closed.
Saved profiles never hold `revision`, `artifact`, `config` or `phase`.

## Evidence and verdicts

Catalog v2 names, for every rule, its phase in each applicability predicate and
the evidence sources it accepts (`runner`, `manual`, `target`; `derived` only for
`predeploy_verdict`). Each record has `id`, `status`, `source`, `artifact`,
`config`, `phase`, `revision`, `profile_digest`, `catalog_digest`, integer Unix
`observed_at`, a sanitized relative `evidence` path and optionally `recorded_by`
(schema `templates/ai/schemas/readiness-evidence.schema.json`). The resolver
binds records to the entire profile and catalog, rejects duplicate IDs, unknown
fields and unsafe paths, ignores a source the rule does not accept, and expires
evidence according to each rule's TTL. Records from another revision, target,
artifact, config or phase cannot satisfy this run.

The resolver checks structure/binding, not the truth of self-reported proof. P05
runner artifacts and P11 reviewed manual evidence must provide that provenance.
A valid JSON saying PASS by itself is not operational evidence. Mandatory FAIL
wins over missing proof; missing/expired evidence and mandatory NOT_APPLICABLE
mean NOT_VERIFIED. Only optional deficiencies become READY_WITH_LIMITATIONS.

Pre-deploy covers the local requirements and target checks possible before the
start (for example Django `check --deploy` on the target). Post-deploy covers the
deployed state (target smoke, TLS/ingress, consumer artifact, React auth/CORS)
plus `predeploy_verdict`, which the resolver derives itself: a fresh READY or
READY_WITH_LIMITATIONS pre-deploy verdict for exactly the same profile and
catalog passes, a bound NOT_READY fails, anything else is NOT_VERIFIED. An
inaccessible host cannot be declared verified from a build. Verdict v2 adds
`phase`, integer `evaluated_at` and per-check `reason`
(`templates/ai/schemas/readiness-verdict.schema.json`).

## Historical floors

`migrate_stage` maps demo/prototype to prototype, PoC to poc, MVP to mvp,
production to production, and explicit other to mvp. Unknown values stay
unresolved. The migration retains original value, stack, mapped floor and
mandatory historical check IDs. Resolution unions the new profile with that
floor, and rejects an altered/stripped legacy record. See the migration report.

Every profile retains applicable full-stack gates, contract integrity and
secret/permission checks. Public exposure or real persistent data adds access,
TLS and restore requirements even for a PoC. A private synthetic experiment
does not inherit production load/restore infrastructure without an applicable
condition. The JSON catalog is the reviewable source for these predicates.

## Draft delivery

Generate/check ownership with `python template-core/scripts/ai/generate_core.py`
and `--check`. Preview an isolated delivery using
`python template-core/scripts/ai/install_core.py --target "../core scratch"`;
add `--apply` to write after a conflict-free preflight. Repeated delivery is empty;
customized files are preserved through explicit conflicts. Production project
integration and downstream pins are handled by each template's `core_sync.py`
(`--development-pin` for unmerged source, `--integrated-pin` after merge).
No stale file deletion or overwrite-on-conflict is performed.

Validation: Windows Python 3.14 and Linux Python 3.13 passed all 13 fixtures,
including the 24-profile matrix. Fresh/repeat Unicode-path delivery also passed.

## Exact-commit development delivery

`core_sync.py` reads committed Git blobs, verifies the source manifest, and
previews the complete update before writing. Dirty source files do not affect
the selected revision. It delivers only `scripts/ai`, `templates/ai` and `docs/ai`
payloads, excluding source-only `generate_core.py` and `install_core.py`; it never
replaces the project's README, tests, notes or settings. Runtime delivery uses
`core_sync.py` with `core_paths.py`, not the standalone source-draft installer.

```text
python template-core/scripts/ai/core_sync.py --source . --commit FULL_SOURCE_SHA --target "../derived project" --development-pin
python template-core/scripts/ai/core_sync.py --source . --commit FULL_SOURCE_SHA --target "../derived project" --development-pin --apply
python ../derived-project/scripts/ai/core_sync.py --target ../derived-project --check
```

The source commit must already contain the generated manifest and `core.json`.
Preview/apply requires an explicit development or integrated label. Installed checks need no
source checkout or network. A check with `--source` also compares the installed
payload and pin to that exact source. Customized files cause conflicts and zero
writes; removed source files remain in the project and require reconciliation.
Interrupted writes can be retried. There is no automatic deletion or rollback.

Use `--integrated-pin` after the source PR is merged: it reads remote `main`
with `git ls-remote` and requires the selected commit to be its ancestor using
locally available Git objects. A missing remote/object or unintegrated commit
fails; it never falls back to a development pin, fetches, or merges. After a
squash merge, select the actual integrated commit and verify its content digest.
This check uses normal Git authentication and does not change trust/config.
React has an integrated pin to the merged core source. Per-file hashes
establish drift, not authenticity or successful stack validation.

## Owning repository delivery

The contract owner uses `python template-core/scripts/ai/core_sync.py --local-source`
to preview its local source delivery; add `--apply` to write or `--check` to
compare without repairs. Source is always `TARGET/template-core`, and cannot be
combined with a commit or another source. First regenerate the source manifest.
The receipt records `source_kind: local`, the manifest digest and per-file hashes,
without a future SHA. The same ownership preflight preserves customized files.
Source README/tests and source-only installers never overwrite project files.
An installed `core_sync.py --check` validates payload drift autonomously;
`--local-source --check` additionally checks canonical source and receipt drift.
Downstream React/Django delivery continues to use exact committed source pins.
