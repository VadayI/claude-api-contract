# Deployment readiness (P11)

`scripts/ai/readiness_run.py` decides whether one exact revision, artifact and
configuration may be deployed to one saved deployment profile, and afterwards
whether the deployed state holds. It **never deploys**: it does not run Docker,
SSH, `curl` or the full runner itself, never reads a real `.env` and never prints
secret values. The decision record is
[ADR 0003](decisions/0003-deployment-readiness.md); the agent entry point is the
`deployment-readiness` workflow and role of each template repository. The pure
resolver (`readiness.py`) and its catalog are described in the core README
(`template-core/README.md` of the contract repository, sections *Profile* and
*Evidence and verdicts*).

Python 3.13+ standard library only. Exit codes (P10-16): 0 — done, READY or
READY_WITH_LIMITATIONS; 1 — FAIL, NOT_READY or a report ownership conflict;
2 — NOT_VERIFIED, STOP or invalid input. NOT_VERIFIED is never 0.

## Topology

- The session runs in the project (template repository or derived project).
  The deployment target (a VPS, Docker Desktop used as a target, a registry) is
  an external environment: the agent renders commands, **the user runs them**
  and pastes or saves the output; the agent records it as evidence.
- The full runner is expensive (D12): the user starts it, or downloads the
  GitHub Actions artifact of the same commit (`gh run download`).
- Codex: run in an ordinary clone with `--no-daemon` launchers (D17 as usual).

## Profiles

`docs/project-state/project.json` holds the project facts (`template.kind`,
`maturity.stage`, `maturity.legacy`, `features`) and **saved** profiles:

```json
"deployment": {
  "staging": {"target": "staging", "exposure": "private", "data": "synthetic",
              "config_files": ["docker-compose.yml", "deploy/nginx.conf", ".env.example"],
              "description": "Hetzner staging"}
}
```

`contract_mode` (`artifact` | `mock`) is required for contract projects only.
Saved profiles never hold `revision`, `artifact`, `config` or `phase`; those
identify a run. `config_files` are POSIX paths of non-secret files; `.env*`
(except `*.example`), `secrets/`, credentials and key files are refused.
`save-profile` shows the diff and writes only with `--yes` after the user agreed.

Maturity comes only from `project.json` (P11-13). When `maturity.stage` is
missing, `plan` stops; `migrate-maturity` proposes `maturity` with the auditable
`legacy` floor mapped from the old `PROJECT.md` stage (`**Maturity stage:**`)
and writes nothing.

## Run

```bash
python scripts/ai/readiness_run.py plan --profile staging --phase pre_deploy [--artifact git-tree|file:<path>|dir:<path>|image:sha256:<hex>]
python scripts/ai/runner.py --repository . --candidate <rev> --base <parent> --catalog <catalog> --output .ai-runtime/results/<name>.json   # the user
python scripts/ai/readiness_run.py ingest-runner --run <run> --result .ai-runtime/results/<name>.json --source local|github
python scripts/ai/readiness_run.py add-evidence --run <run> --rule <id> --source manual|target --status PASS|FAIL|NOT_APPLICABLE \
    --note docs/deploy/evidence/<profile>/<id>.md --recorded-by deployment-readiness
python scripts/ai/readiness_run.py verdict --run <run>
python scripts/ai/readiness_run.py report --run <run>
```

- **plan** requires the checked-out `HEAD` with no modified tracked files and
  writes `.ai-runtime/readiness/<profile>-<phase>-<12 hex>/` (never committed):
  `run.json`, `profile.json`, `checklist.json`, `commands.sh`, `commands.ps1`.
  The hex is the start of the run profile digest: identical inputs reuse the
  run and its evidence; a new revision, artifact, config file byte, target or
  maturity opens a new run, so old proof cannot satisfy it.
- **Identities** (P11-5): `artifact` is `git-tree:<tree>` by default (the target
  builds from the revision), `sha256:` of a file (contract `openapi.yml`) or of a
  directory manifest (React `dist/`, same algorithm as the runner; links,
  special and secret-named files refused), or `image:sha256:` given by the user.
  `config` is the SHA-256 of the manifest of `config_files`.
- **Rendered commands**: only the runner, `ingest-runner`, `verdict` and
  `report` lines execute; every `add-evidence` line is a commented template with
  `<PASS|FAIL|NOT_APPLICABLE>`. The agent fills it in only from output the user
  showed.

## Evidence sources

| Source | Producer | Accepted when |
|---|---|---|
| `runner` | `ingest-runner` | the result validates against `check-result.schema.json`, `candidate.commit` equals the revision (and `candidate.tree` the `git-tree` artifact), its `catalog_id` and catalog SHA-256 match a catalog named in the stack bindings; a rule is PASS only when every bound check is PASS, FAIL when any is FAIL, otherwise NOT_VERIFIED (also for a bound NOT_APPLICABLE check). `observed_at` is the result's `finished_at`; `local`/`github` names the stored copy. |
| `manual` | `add-evidence` | a reviewed note under `docs/deploy/evidence/` or `.ai-runtime/readiness/`, UTF-8 text up to 64 KiB, no secret path and no secret pattern (the refusal names the pattern code and line, never the match). `--recorded-by` names the role. The record pins the note's SHA-256 (`note_sha256`, P12-16): at `verdict` a changed, moved or deleted note gives NOT_VERIFIED `note_changed`, and a record written before P12 (no digest) gives NOT_VERIFIED `note_unpinned`. Re-record the note with `add-evidence`. |
| `target` | `add-evidence` | as `manual`, for output of a command the user ran on the target with its real environment (Django `check --deploy`, database check, TLS, target smoke). Without host access the rule stays NOT_VERIFIED with the commands. |
| `derived` | resolver | only `predeploy_verdict` in post-deploy runs. |

**Stack bindings** (`templates/ai/readiness-bindings.json`, P11-8) map readiness
rules to runner check IDs of a check catalog; the file belongs to the stack (or,
for `kind: adopted`, to the project). Validation fails on an unknown rule, a rule
that does not accept `runner` proof and a check ID missing from the named
catalog. Bind only checks expected to run for the profile.

Bindings version 2 (P12-16) may add `target_commands`: for a rule that accepts
`manual` or `target` proof, the stack's own commands for bash (`sh`) and
PowerShell (`ps1`), for example Django `check --deploy`, a `curl` health check
or the contract Prism smoke. `plan` writes them into `commands.sh` /
`commands.ps1` under that rule as commented steps (`#   > …`) with
`<PLACEHOLDERS>`; nothing runs them automatically, and the user records the
non-secret output with `add-evidence`. A version 1 file with `target_commands`,
an unknown rule or a runner-only rule fails validation.

The resolver checks binding and freshness, **not truth**: manual and target
evidence is self-reported. The report marks it separately from runner proof.

## Phases

- `pre_deploy`: local requirements plus target checks possible before the
  start. The verdict must be READY or READY_WITH_LIMITATIONS before devops
  deploys this exact revision and config (P11-12).
- `post_deploy`: the deployed state (`target_smoke` with a one-hour TTL,
  `tls_ingress`, `consumer_artifact`, `react_auth_cors`) plus `predeploy_verdict`.
  `verdict` reads the matching pre-deploy run's `verdict.json` automatically
  (`--predeploy` overrides). A pre-deploy NOT_READY fails the post-deploy run.
  Target smoke must show the deployed revision (a health endpoint with the
  version or `git rev-parse HEAD` on the target).

## Report

`report` writes `docs/deploy/readiness/<profile>.md` and the shared
`docs/deploy/readiness/.receipt.json` (English, deterministic: times come only
from verdicts and evidence). Script blocks between
`<!-- readiness:begin <id> -->` / `<!-- readiness:end <id> -->` — summary and
next action, identity, pre-deploy and post-deploy checklists, blockers, not
verified (hint and commands file), limitations — are refreshed only while
unchanged against the receipt. Edited, removed or broken blocks are kept and
the full new version goes to `<profile>.md.readiness-proposed` (exit 1). The
sections *Run, stop and rollback*, *Risks* and *Recommendations* belong to the
agent and the user and are never rewritten. Raw JSON stays in `.ai-runtime/`.

## Devops handoff (P11-12)

Before an ordered deployment, devops (Django/React) and `/ship-contract` require
a `pre_deploy` report with READY or READY_WITH_LIMITATIONS for the same revision
and config; otherwise they STOP and point to the `deployment-readiness`
workflow. After the deployment devops gives the user the post-deploy smoke
commands; the readiness agent records them and resolves `post_deploy`.

## Manual acceptance (P11 plan §8)

- (a) React sandbox (`vps_smoke`/`private`/`synthetic`, pre-deploy): plan → user
  runs the runner → ingest → run/stop notes → verdict; a changed config file
  opens a new run with NOT_VERIFIED.
- (b) Django sandbox (`mvp`, `persistence`, `staging`): target rules stay
  NOT_VERIFIED with commands; a deliberately broken check gives NOT_READY.
- (c) Contract: `artifact` and `mock` profiles; an admin-only contract passes
  `check_ready.sh`.
- (d) Post-deploy with local Docker Desktop as the target (the user runs it):
  `target_smoke` → post-deploy verdict; the report shows both phases.
- (e) The workflow ran at least once in Claude Code and once in Codex (skill).

## Limits

- Self-reported evidence is not authenticated; the TTL, the note file, the role
  and the secret scan only constrain it.
- A catalog change invalidates every stored record (`catalog_digest`).
- `git-tree` does not prove what was built on the target; target smoke must
  show the revision.
- Native Windows paths in notes are normalized to POSIX; Windows acceptance is
  the user's `Test` step.
