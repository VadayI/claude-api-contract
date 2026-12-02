# ADR 0003: deployment readiness agent

Status: accepted, 2026-12-02 (P11, plan v2; the user accepted Q1–Q8).
Implemented in the core (resolver, evidence, run CLI, report); the contract
workflow and role follow in the same change, Django and React at the
development repin (R4).

## Context

P09 delivered a pure readiness resolver and a catalog whose every rule said
`manual_or_runner_artifact`: nothing produced evidence, nothing bound it to a
commit, the deployment profile in `project.json` had to carry run identities,
and a post-deploy run had to collect every pre-deploy proof again. Devops agents
deployed without a readiness gate, and the contract `check_ready.sh` demanded
login endpoints even for admin-only contracts (Q01b).

## Decision

| № | Decision |
|---|---|
| P11-1 | Logic in the core; each repository has a thin `deployment-readiness` workflow, the `deployment-readiness` role (D04) and a stack-owned `templates/ai/readiness-bindings.json`. |
| P11-2 | The resolver stays pure; orchestration lives in `readiness_evidence.py`, `readiness_run.py`, `readiness_report.py` (each below the D15 limit). |
| P11-3 | Saved profile (`deployment.<name>`: target, exposure, data, `contract_mode`, `config_files`, description) is distinct from the run profile composed per run. |
| P11-4 | The run profile carries the full `revision`; a runner result counts only for the same commit. |
| P11-5 | `artifact` = `git-tree:` (default), `sha256:` of a file or directory manifest, or `image:sha256:`; `config` = SHA-256 of the `config_files` manifest; secret paths refused; any change gives new identities. |
| P11-6 | Phases are explicit in every rule predicate. Deployed-state rules are post-deploy only; post-deploy derives `predeploy_verdict` from the stored pre-deploy verdict (same profile and catalog, fresh, READY/READY_WITH_LIMITATIONS; NOT_READY fails). |
| P11-7 | Catalog v2: `proof.sources`, mandatory ⇔ blocker, stack aggregates split (React 7, Django 6, contract 4, mock 3); no v1 requirement disappears (test). |
| P11-8 | Runner bindings: a rule passes only when all bound checks pass; any FAIL fails; otherwise NOT_VERIFIED. New runnable check only React `react.bundle-secrets`; Django `check --deploy` is target evidence. |
| P11-9 | Any schema-valid result for the exact revision: local `.ai-runtime/results` or a downloaded GitHub artifact; the user runs the full runner (D12). |
| P11-10 | Manual/target evidence through `add-evidence` only: note under `docs/deploy/evidence/` or `.ai-runtime/readiness/`, size limit, secret scan without printing matches, `recorded_by`. Rendered evidence commands are commented templates. |
| P11-11 | Report `docs/deploy/readiness/<profile>.md` + `.receipt.json`, English, deterministic, block ownership model as in onboarding with its own markers (`readiness:begin/end`) and `*.readiness-proposed`. Raw JSON stays in `.ai-runtime/readiness/<run>/`. |
| P11-12 | Devops and `/ship-contract` require a pre-deploy READY/RWL report for the same revision and config; readiness never deploys; the agent runs no `docker`/`ssh` on the user's machine. |
| P11-13 | Maturity only from `project.json`; legacy-only → STOP with a proposal (`migrate-maturity`), written after consent. Rule rewrites → P12. |
| P11-14 | `adopted`: shared rules + `adopted_stack` NOT_VERIFIED until the project has its own bindings. |

Exit codes follow P10-16.

### Run identity

The run directory is `.ai-runtime/readiness/<profile>-<phase>-<12 hex>` with the
hex taken from the run profile digest. The same inputs reuse a run, every input
change opens a new one, and the post-deploy run finds its pre-deploy run without
any state outside the inputs.

## Consequences

- Readiness is evidence bookkeeping, not proof of truth: runner results carry
  provenance, manual and target notes are self-reported and are marked so.
- A first public deployment is possible: pre-deploy has no deployed-state rule.
- Bindings must name checks that run for the profile; a bound
  NOT_APPLICABLE check keeps the rule NOT_VERIFIED.
- Changing the readiness catalog invalidates stored evidence.
- Outside P11: rewriting `project-maturity.md`, `ba`/`brief-synthesizer` and a
  React maturity rule; full adopted-stack mapping; a runnable Django
  `check --deploy` with a synthetic environment; agent access to a VPS; a shared
  report-block module for onboarding and readiness (P13).

## References

`docs/ai/readiness.md`; core `README.md` (resolver, catalog v2);
`docs/ai/maturity-migration.md`; `templates/ai/schemas/readiness-*.schema.json`.
