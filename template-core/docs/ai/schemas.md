# Shared machine contracts

Python 3.13+ with the standard library validates the shipped, deliberately small
JSON Schema vocabulary. No pip package, marketplace, agent CLI or network access
is required. Schema references are never fetched. This is not a general-purpose
JSON Schema implementation: unsupported keywords, including nested ones, fail.

```text
python scripts/ai/schema.py project docs/project-state/project.json --root .
python scripts/ai/schema.py catalog docs/ai/catalog.json --root .
```

In the source repository use `template-core/scripts/ai/schema.py` instead.
Exit 0 means structural and relationship validation passed; exit 2 means invalid
input, schema or filesystem access. Neither command repairs files or proves that
declared capabilities or checks have actually run. The caller selects a reviewed,
non-secret input; the validator does not discover or read real env/credential files.

## Project configuration

`templates/ai/schemas/project.schema.json` requires explicit template kind/scaffold,
CI choice, user-command merge policy (with an optional `git.merge_method`: `merge`,
`squash` or `rebase`, used by the P08 Git lifecycle), reported-file coordinator policy, maturity,
contract provenance, documentation map, capabilities and saved deployment map.
Contract provenance is optional only for `template.kind: adopted` (a foreign
project taken over by onboarding, P10-7): the schema uses `if`/`else`, and
`project_links` repeats the rule, so every other kind still fails without it. A
contract section that is present is checked the same way for every kind.
There is no default CI selection. Unknown policy keys and enum values fail.
Project extensions belong in `extensions`; they never grant runtime permissions.

Contract sources require an HTTP(S) URL, sha256 digest, repository-relative artifact
path and, for `repo_pin`, an explicit pin. URLs cannot contain credentials, query
parameters or fragments. A digest is a declared identity until the integrity runner
verifies it. This schema does not fetch URLs or certify reachability. Artifact and
documentation paths may refer to future files, but cannot traverse outside the
project or through links. The artifact is a file; documentation entries may also
name directories (ADRs, session records). The documentation roles and their
defaults are defined in `session-continuity.md`. P06 materializes an explicit CI choice in project
settings. P07 migrates legacy settings and registries with the procedures in
`project-state-migration.md`; installing these schemas does not create or
overwrite project settings.

Legacy maturity data is checked against the existing P09 resolver's historical
floors. `deployment` maps lowercase profile names to saved profiles: `target`,
`exposure`, `data`, `config_files` (contained POSIX paths, never a real `.env`,
`secrets/` or `credentials/`; `*.example` allowed), `contract_mode` for contract
projects only and an optional `description`. Saved profiles never hold run
identities (`revision`, `artifact`, `config`, `phase`) or the project's own
stage, kind, features or legacy floor: `readiness.compose` takes those from the
project for each run (P11-3). Empty deployment maps are allowed before selecting
a deployment target; they are not readiness evidence.

Readiness documents (P11): `readiness-evidence.schema.json` (records bound to one
run profile and catalog), `readiness-verdict.schema.json` (verdict v2) and
`readiness-bindings.schema.json` (stack-owned map from rule IDs to runner check
IDs). The bundled vocabulary has no `number` type, so timestamps are integer
Unix seconds; absent facts are omitted rather than `null`. P12-16 adds the
optional record field `note_sha256` (older records are still read and resolve
to NOT_VERIFIED `note_unpinned`), the verdict reasons `note_unpinned` and
`note_changed`, and bindings version 2 with optional `target_commands`
(version 1 is still accepted).

## Instruction catalog

`templates/ai/schemas/catalog.schema.json` accepts the integrated React pilot
catalog without rewriting its full sources. In addition to shape validation,
the CLI checks unique rule IDs, real contained source files, role/consumer IDs
and dependency closure. A dependency pointing to a coordinator-only rule does
not make that rule mandatory for a worker (D02). Cyclic worker references are
allowed only when all referenced worker rules are delivered. Legacy inventory
and hidden-rule metadata remain available for the broader P12 migration.

Catalog version 2 (P12-3; version 1 is still read and generates the same
output as before) adds: rule `paths` (globs for path-scoped Claude rules) and
`core` (the shared D21 core that every role receives); role `description`,
`effort` (required in v2), `model`, `model_decision` (required with `fable`),
`tools_extra` and `color` (D25.1 set); top-level `budgets.role_pack_kb`,
`workflow_meta` (`entry: command|skill`, `model`, `description` for a workflow
ID) and `skills` (knowledge skill ID → `docs/ai/skills/<id>/SKILL.md`). In v2
the core rules join every role's dependency closure, and skill sources must
exist. A v1 catalog that uses any v2 field fails.

The supported vocabulary is `type`, `const`, `enum`, `required`, `properties`,
`additionalProperties`, `items`, `minItems`, `maxItems`, `uniqueItems`,
`minProperties`, `minLength`, `pattern`, `minimum`, `maximum`, `oneOf`, `anyOf`,
`allOf`, `not` and `if`/`then`/`else`, with `$schema`, `title` and `description`
annotations. There is no `$ref`; every schema is self-contained. Only JSON
object/array/string/integer/boolean/null types are supported. Duplicate keys,
NaN/Infinity, booleans used as integers, and keywords on incompatible types fail.

## Onboarding (P10)

The onboarding of a foreign project ([onboarding.md](onboarding.md)) writes four
documents into its private run directory; none of them is committed except the
files an `apply` plan names:

| Schema | Document | Written by |
|---|---|---|
| `onboarding-inventory.schema.json` | `inventory.json`: revision, working tree, stack profiles, 14 zones with sources, execution risks, secret findings (paths only) | `onboarding.py inventory` |
| `onboarding-export-plan.schema.json` | `export-plan-<mode>.json`: copied entries, exclusions with reasons, quarantined agent configuration, `plan_digest` | `onboarding.py export-plan` |
| `isolation-report.schema.json` | `isolation-report.json` (pre-start) and `isolation-report-run.json` (post-run): verdict, per-condition status and code, Engine version, input SHA-256, env **names** only | `onboarding.py isolation-check` |
| `onboarding-plan.schema.json` | `onboarding-plan.json`: each write with the expected target state (`absent` or `sha256:…`), content SHA-256 and run-relative source, sealed by `plan_digest` | `onboarding.py report`, consumed by `apply` |

The schemas have no nullable values (the validator has no union types): an
absent fact is an omitted field. `apply` additionally restricts paths to a fixed
allowlist, so a re-sealed plan still cannot write elsewhere.

Check/runner result schemas, launcher integration and downstream delivery are
integrated (P04/P05/P06); the P07 project-state migration below is in progress.
These contracts alone do not complete family acceptance (P13).
