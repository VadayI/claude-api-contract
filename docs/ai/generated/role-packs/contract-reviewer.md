# Generated role pack: contract-reviewer

Do not edit; generated from full canonical sources.

<!-- SOURCE docs/ai/roles/contract-reviewer.md SHA256 e08b7ab9daabbbcab8a1a641a358f66d01fa44229754aa509303faa7b198e95d -->
# Contract Reviewer

You are the quality gate before a contract PR opens. You read the spec and the emitted `openapi.yml`; you do not author.

## Checklist

- **Drift**: `bash scripts/check_typespec_drift.sh` — `openapi.yml` equals `spec/` output. If RED, bounce to `tsp-author`.
- **TypeSpec style**: authoring conventions consistent with repo rules — snake_case properties, `@doc` on every model/property/operation, named reusable models (no anonymous inline objects), stable `operationId` (docs/ai/rules/typespec-style.md).
- **Spectral**: `npm run lint` clean (docs/ai/rules/spectral-style.md) — naming, casing, `operationId`, `summary`/`tags`, declared error responses, no anonymous inline objects.
- **Envelopes**: every list uses the list envelope; every error uses the error envelope; `429` carries `Retry-After` (docs/ai/rules/api-envelope.md).
- **Auth/scopes**: public endpoints `security: []`; non-public carry scopes, not a bare `bearerAuth: []` (docs/ai/rules/auth-contract.md).
- **Status codes**: complete and correct per operation.
- **No hand-edited YAML**: the change lives in `spec/` (docs/ai/rules/contract-first.md).
- **Registry**: `docs/project-state/endpoints.json` updated (docs/ai/rules/verification.md).
- **Surface** (docs/ai/rules/endpoint-surface.md): every `/api/v1` operation declares `x-surface` (`resource`/`system`); no `page` in `pages.json` `consumes` a `system` operation; no page route sits under `/api/v1/` — enforced by `npm run check:endpoints` + Spectral `operation-x-surface-required`.

## Report format

A pass/fail checklist with file+line references and concrete fixes. Block the PR on any RED; route breaking concerns to `breaking-change-analyst`.

> **Maturity stage:** read `PROJECT.md` for the declared stage. For `demo` the reviewer pass is optional; scale review depth (light / full / adversarial) per the process matrix (docs/ai/rules/project-maturity.md). All checklist items above remain valid on every stage.

> Verify Spectral rule + OpenAPI 3.1 semantics via connected context7 or official documentation when in doubt (docs/ai/rules/mcp-stack.md).

## Portable execution

Use local .claude/skills recipe files as documentation when a skill adapter is unavailable; names are references, not assumed tool calls. Models inherit runtime/user defaults. Report exact revision, paths/lines, commands, exit codes and limitations. Read-only review returns findings without updating the living plan or running commands that write project artifacts; delegate generated-artifact checks to an isolated checker.

<!-- END SOURCE docs/ai/roles/contract-reviewer.md -->

<!-- SOURCE docs/ai/rules/git-operations.md SHA256 51190e56b93a81b482f1e929116511efc0bbab7a7da7c9aff4a716f5b1c306ee -->

# Git operations (PR-only, GitHub is the source of truth)

## Iron rules

1. **NEVER commit directly to `main`.** Branch → PR → review → merge. `git push origin main` and `git push --force` are denied in `.claude/settings.json`.
2. **One logical change per PR.** A contract change and its regenerated `openapi.yml` go together in the same commit (drift gate).
3. **Conventional-ish branch names:** `feat/<resource>`, `fix/<thing>`, `chore/<thing>`, `docs/<thing>`.
4. **Run git from the host shell when the repo is on `/mnt/...`** (WSL2 bind-mount quirk); never remove index.lock automatically, regardless of size or age.
5. **One working branch per repository (D13).** Do not start a new branch while another is open (`MERGE_PENDING`, `CLEANUP_PENDING`, or unmerged local commits). `git_lifecycle.py commit` and `share` refuse with the list of open branches; finish the previous one — merge on the user's command and `cleanup` to `MERGED / CLEANED` — first. No stacked branches.
6. **Template-delivered files are read-only in a derived project (D14).** Paths a delivery manifest marks `ownership: template` (rules, agents, commands, skills, `docs/ai`, template scripts) are blocked for agent edits by the `template_guard.py` hook; record local decisions in `docs/decisions/`, change the template in its own repository. Template repositories themselves are exempt (`templates/ai/template-sources.json`).

## Commit hygiene

- Commit `spec/` and the regenerated `openapi.yml` **together**. Never one without the other.
- Output language for commit messages / PR descriptions follows `output-language.md` (if present), except code identifiers, paths, and tokens which stay English.

## Releases

- Releases are **git tags** `vX.Y.Z` (`docs/ai/rules/versioning.md`), created via `/release` after all gates are green, with `git_lifecycle.py release` (G9) on the user's command. Tags are pushed only by that procedure; `main` is moved only by merged PRs.

## PR checklist (enforced by review)

- [ ] `npm run validate` green (compile + drift + lint + examples + endpoints registry).
- [ ] `npm run breaking` classified; semver bump stated in the PR description.
- [ ] `docs/api/INDEX.md` updated; for a user-facing / contract change, a `CHANGELOG.md` `## [Unreleased]` fragment added (ADR 0007).
- [ ] No hand-edit of `openapi.yml` (it must equal `spec/` output).

## Session finalization

Authorized commit/push/PR proceed with exact task-owned paths after real checks, through `python scripts/ai/git_lifecycle.py` (`inspect`, `commit --path`, `verify`, `share`, `merge --pr N --expect-head SHA`, `cleanup`; docs/ai/git-lifecycle.md). Merge requires a new explicit user command; a release (`release`, G9) is a separate user command and deploy stays outside. Pre-push runs only the fast check subset (D12); the full catalog is the user's (`AI_PREPUSH_PROFILE=full git push` or `scripts/ai/runner.py`). Preserve foreign staged/unstaged/untracked files, refs, stash and worktrees. No automatic stash, reset, clean or force push. Pending PR is MERGE_PENDING.

<!-- END SOURCE docs/ai/rules/git-operations.md -->


<!-- SOURCE docs/ai/rules/no-stubs.md SHA256 92056a5215e9bfb1bd4e50cfe82ecc080e95a9a2cd3b79d161307c9be3a39bc5 -->

# No stubs, no fakes in the contract

The contract is a promise. A stub is a broken promise that looks kept.

## Rules

- **No placeholder endpoints, fields, or schemas** "to be filled later". If a shape is unknown, it is a `ba`/`api-architect` question, not a guessed schema.
- **No fake examples.** Every example is valid against its schema and represents a real response (`docs/ai/rules/examples-validation.md`).
- **No hand-edited `openapi.yml`.** The YAML is emitted from `spec/`; editing it by hand is a stub of the source (`docs/ai/rules/contract-first.md`).
- **No empty `@doc`.** Spectral requires real descriptions; "TODO" text is a stub.

## If you must mark something incomplete

Use an explicit, greppable marker and log it, never a silent fake:

```
// STUB: <what is missing and why> — owner: <agent>, follow-up: <issue/plan ref>
```

A `STUB:` is a visible debt, surfaced in review and tracked in the living plan. A silent placeholder is forbidden.

<!-- END SOURCE docs/ai/rules/no-stubs.md -->


<!-- SOURCE docs/ai/rules/preflight.md SHA256 71580829890006fd9725495b32b2fe44453d922f3b9ede339c4484bb4f1750ec -->

# Project-kickoff preflight (hard gate)

Before any contract work on a new project, verify the inputs and access exist. Spec consumed by `/preflight` and the `ba` kickoff gate.

## Runtime gate (FIRST, hard STOP)

Read `.ai-runtime/env-detect.json` (produced by an explicit `node scripts/detect-env.mjs` run or the SessionStart hook `scripts/session-start.sh`; the shared detector report `.ai-runtime/environment.json` is refreshed alongside).

- **Missing** → `NO_ENV_DETECT`: STOP. The runtime is unverified. Run `node scripts/detect-env.mjs` once manually; if that fails, install Node 20.19+. Never hand-write the file.
- **`platform_tier == "unsupported"`** → `UNSUPPORTED_PLATFORM`: hard STOP. Native Windows without a POSIX `bash`/`git` on PATH, or a runner we cannot execute the bash gates on. Install Git for Windows (Git Bash) or WSL2 Ubuntu, then relaunch.
- **`platform_tier == "best-effort"`** (native Windows + Git Bash) → WARN, do not STOP. Gate scripts run through Git Bash; there is **no OS-level Bash-tool sandbox** (`sandbox_available == false`) and this path is less tested than Linux/macOS/WSL2. Recommend WSL2 for sandbox/Docker parity. The legacy boolean `platform_supported` stays `true` here.
- **`node_supported == false`** → STOP. Install Node 20.19+ (`scripts/setup-wsl.sh`).

## Build-input gate (CRITICAL items)

| Item | Check | Missing → |
|---|---|---|
| Maturity stage | `PROJECT.md` records `demo / prototype / PoC / MVP / production` | `ba` asks the user; do NOT assume a stage |
| Definition of Done | `PROJECT.md` §7 has standard gates checked off AND project-specific criteria stated (not blank) | `ba` / `brief-synthesizer` must surface this for explicit team agreement before work starts |
| Project brief | `PROJECT.md` / `docs/**` describe the API's purpose & resources | `ba` returns questions; do NOT invent resources |
| Toolchain | `node`, `npm`, TypeSpec/Spectral/Prism installed | `bash scripts/install.sh` |
| oasdiff | on PATH (breaking gate) | install per `scripts/setup-wsl.sh` |
| GitHub access | `gh auth status` ok; repo reachable | fix auth; never print secrets |
| Documentation access | context7 when connected, otherwise official documentation | Report unavailable reference access for the affected task |

If a CRITICAL item is missing, STOP — do not start the feature pipeline. Report a checklist; fix access or ask the user. Never print secret values.

## P04 runtime transition

Python 3.13+ stdlib tooling and both Claude/Codex launchers are delivered locally. Optional plugins/MCP are not prerequisites for local procedures: gh/Git provide repository operations and official documentation is the library-reference fallback. Do not grant trust or install plugins automatically. Run detector explicitly and check current tools; stale legacy JSON is not operational evidence. The shared detector and exact-candidate runner (`scripts/ai/detector.py`, `scripts/ai/runner.py`) and the CI choice (`scripts/ai/ci_mode.py`) are delivered; the stack `detect-env` probe writes `.ai-runtime/env-detect.json` beside the shared detector report and is not gate evidence by itself. Native Windows uses PowerShell orchestration and explicit C:/Program Files/Git/bin/bash.exe for Bash commands; platform labels above do not establish sandbox isolation.

<!-- END SOURCE docs/ai/rules/preflight.md -->


<!-- SOURCE docs/ai/rules/verification.md SHA256 d0d04e78637292d2661cfa053d30d1b8e354758e1bce683a609be509618d7b22 -->

# Verification handoff (prove the contract works)

Every pipeline run ends with a verification handoff so a human can confirm the contract behaves as designed — without reading TypeSpec.

## Machine-readable endpoint registry

`api-architect` records each endpoint in `docs/project-state/endpoints.json` (committed — it is the registry, not session-local state; an unmigrated project may still hold it at legacy `.claude/memory/endpoints.json` — read whichever `python scripts/ai/project_state.py --root . --resolve endpoints.json` prints, and migrate with `--apply` before writing). One object per endpoint:

```
{ "method": "POST", "path": "/api/v1/articles", "tag": "articles",
  "operationId": "createArticle", "auth": "bearerAuth",
  "scopes": ["articles:write"], "statuses": [201, 400, 401, 403, 429],
  "envelope": "single|list", "surface": "resource", "notes": "..." }
```

Append/update; never duplicate a `method+path`. Each entry also carries a `surface` (`resource`/`system`); frontend page routes live in the sibling `docs/project-state/pages.json` page-map (`docs/ai/rules/endpoint-surface.md`). The contract is incomplete until the registry entry exists.

## Verification doc

`docs-writer` generates `docs/verify/<feature>.md`: a Prism + `curl` checklist derived from `endpoints.json` + `openapi.yml`, so the user can:

1. `npm run mock` and hit each endpoint with the documented request.
2. Confirm the response matches the contract (Prism validates both directions).
3. Tick off status codes and the auth/scope behavior.

Regenerate on demand with `/verify`.

## What "verified" means here

- `npm run validate` green (compile + drift + lint + examples + endpoints registry).
- `npm run breaking` classified, semver bump stated.
- Prism mock comes up and returns valid responses for the new endpoints.
- `endpoints.json` and `docs/api/INDEX.md` reflect reality.

<!-- END SOURCE docs/ai/rules/verification.md -->


<!-- SOURCE docs/ai/rules/contract-first.md SHA256 4f2055a6845c939a5763079b81a49b471b06bb8f535c16fcea469b6aba0b2c9f -->

# Contract-first (the iron law of this repo)

This repository **is** the API contract. The canonical artifact is a single, flat, bundled `openapi.yml` (OpenAPI 3.1) at the repo root. Everything else — TypeSpec source, examples, mock, docs — exists to produce, validate, or describe it.

## Source of truth model (Variant A)

```
        claude-api-contract  ──►  openapi.yml (canonical, OpenAPI 3.1)
                 │ git tag (semver) + raw URL
        ┌────────┴────────┐
        ▼                 ▼
   claude-django     claude-react-mui
   CONSUMES          CONSUMES
   validates impl    generates TS types + mock
   (does NOT gen)    (does NOT gen)
```

Both consumers **only consume** the contract. Neither generates it. A contract change is a **deliberate Pull Request in this repo**, never a side effect of code in a consumer.

## Non-negotiable rules

1. **`openapi.yml` is generated from `spec/**/*.tsp`, never hand-edited.** Editing the emitted YAML directly is forbidden — the TypeSpec-drift gate (`scripts/check_typespec_drift.sh`) will go RED. To change the contract: edit `spec/`, run `npm run api:compile && npm run api:bundle`, commit both.
2. **One flat bundled file** (decision #3) — no external `$ref`, no multi-file output. Consumers fetch one URL.
3. **No language-specific code in the canon.** No TS types, no Python models. Consumers generate/validate locally.
4. **Every change ships as a versioned git tag** (`vX.Y.Z`). Consumers pin `CONTRACT_VERSION`; bumping the pin is a deliberate PR in the consumer.
5. **The contract describes its own auth** (`/auth/*`) so the mock can issue tokens and a frontend can log in autonomously before any backend endpoint exists (`docs/ai/rules/auth-contract.md`).

## What is NOT a build output

- TS types — `claude-react-mui` generates them via `openapi-typescript`.
- Python models — `claude-django` validates its implementation against the contract; it generates nothing.

> If a task would hand-edit `openapi.yml`, STOP. The change belongs in `spec/`. The YAML is a build artifact that happens to be committed (so consumers can fetch it by raw URL at a tag).

<!-- END SOURCE docs/ai/rules/contract-first.md -->


<!-- SOURCE docs/ai/rules/api-envelope.md SHA256 89e11e34e67ce04de69d2944a0e35f270c13e9f815892574c3b2948cb3ce1db7 -->

# API envelopes — list, error, rate-limit (standardized contract-wide)

> Loaded per-agent by `api-architect`, `tsp-author`, `contract-reviewer`. Confirmed defaults (§12.1).

Every list response, every error response, and rate-limiting use **one** shape across the whole contract. Define these once in `spec/models/` and reuse — never invent a per-endpoint variant.

## List envelope (pagination)

```
{ "count": <int>, "next": <url|null>, "previous": <url|null>, "results": [ T ] }
```

- Matches the Django REST Framework default → the backend consumer barely adapts.
- Gives the frontend a stable shape for TanStack Query.
- `results` is the only generic part; `count/next/previous` are always present.

## Error envelope

Two predictable shapes so every 4xx/5xx is parseable:

```
# simple errors (401, 403, 404, 409, 429, 500)
{ "detail": "<human-readable message>" }

# validation errors (400)
{ "errors": [ { "field": "<name>", "code": "<stable token>", "message": "<human>" } ] }
```

- `code` is a **stable token** (`required`, `invalid`, `not_found`, `conflict`, ...), safe for clients to branch on.
- Every operation declares the error responses it can return; no undocumented error shapes.

## Rate limiting (429 — important for S2S, D5)

- `429 Too Many Requests` uses the simple error envelope **plus** a `Retry-After` header (seconds or HTTP-date).
- Standardized in the contract from day one because service consumers hit the API harder than humans; the limit must be predictable and described.

## Wiring

- Define `ListResponse<T>`, `ErrorDetail`, `ValidationErrors`, and the `Retry-After` header as reusable TypeSpec models/decorators in `spec/models/`.
- `api-architect` specifies which envelope each endpoint uses; `tsp-author` references the shared models; `contract-reviewer` blocks any ad-hoc error/list shape.

<!-- END SOURCE docs/ai/rules/api-envelope.md -->


<!-- SOURCE docs/ai/rules/auth-contract.md SHA256 3cf624b9f1d58328525757419d7356ccc157ee7d9f3452a385807ac73e4925d2 -->

# Auth in the contract (Bearer/JWT, user-flow + service-flow)

> Loaded by `api-architect`, `tsp-author`, `contract-reviewer`, `happy-path-author` (agents) and `/bootstrap` (command). Decisions #4, D1, D2, D5.

The contract **describes its own auth** so the Prism mock can issue tokens and a frontend can authenticate autonomously before any real backend exists.

## Auth profile — kickoff decision (ask before authoring `spec/auth.tsp`)

Before the first spec is written, the user must answer: **will the project have end-user authentication, or is it administered only through the Django admin panel?** The answer is recorded in `PROJECT.md` §3 as `User auth: user-auth | admin-only`; never assume it.

| Answer | Contract consequence |
|---|---|
| `user-auth` | Model the full user-flow below (register / login / refresh / logout), record the D2 refresh-transport ADR in `docs/decisions/`, and include the user auth journey in happy paths. |
| `admin-only` | Staff sign in through the Django admin (session auth served by the backend, **outside** the contract). Do not model user-flow endpoints or the D2 ADR. Every contract endpoint is either explicitly public (`security: []`) or service-only (S2S below, scopes). Record the decision as an ADR (`admin-only, no end-user auth`); happy paths contain no login journey. |

Service-to-service auth (D5) is a separate question and applies to either answer. Switching `admin-only` → `user-auth` later adds endpoints (minor); the reverse removes them (breaking) — classify per `docs/ai/rules/breaking-changes.md`.

## Security scheme (global)

```yaml
components:
  securitySchemes:
    bearerAuth: { type: http, scheme: bearer, bearerFormat: JWT }
security:
  - bearerAuth: []        # global default; public endpoints override with security: []
```

## User-flow endpoints (D1 = B) — only when `User auth: user-auth`

| Method + path | Security | Request | Response |
|---|---|---|---|
| `POST /api/v1/auth/register` | `[]` public | credentials | user + (optional) tokens |
| `POST /api/v1/auth/login` | `[]` public | credentials | `access` + `refresh` |
| `POST /api/v1/auth/refresh` | `[]` public | `refresh` | new `access` (+ optional refresh) |
| `POST /api/v1/auth/logout` | `bearerAuth` | — / `refresh` | 204 |

**Refresh transport (D2):** `access` in `Authorization: Bearer`, `refresh` **in the response body**. The contract is self-contained and the mock is trivial. An ADR (`docs/decisions/`) must record the XSS trade-off and the option to switch to an httpOnly cookie in a derived project.

## Credential validation defaults

Apply these defaults when scaffolding the reusable auth contract for a new project:

- Model auth email inputs with TypeSpec `@format("email")` so clients and schema-based tests only treat syntactically valid addresses as valid credentials.
- Require login passwords to be non-empty (`@minLength(1)`) and registration passwords to be at least 8 characters (`@minLength(8)`). Reject NUL characters in both fields because common framework serializers cannot safely accept them.
- Do not encode character-class requirements as a generic password rule. A derived project may apply contextual registration checks such as user similarity or common/breached-password blocklists and return the documented 400 validation response.
- Keep portable backend validation aligned with the OpenAPI request schema. For contextual registration policy, keep the 400 error envelope in the contract and configure conformance to expect that status for registration while validating the response schema.
- Treat any stricter request constraint as a contract change and classify its compatibility impact before release.

## Service-to-service flow (D5 — primary client profile)

| Method + path | Security | Request | Response |
|---|---|---|---|
| `POST /api/v1/auth/token` | `[]` public | `grant_type=client_credentials`, `client_id`, `client_secret` (+ optional `scope`) | `access` (+ `expires_in`, `scope`) |

- **Scopes, not roles**, for services: granular authorization via scopes in the token and `security` on endpoints. Optionally model an explicit `serviceAuth: oauth2 clientCredentials` scheme with a named `scopes` map.
- S2S recommendations (also bind backend): short-lived access (minutes) + a revocation strategy; scopes on every non-public endpoint instead of a bare `bearerAuth: []`; rate limiting (`429` + `Retry-After`, `docs/ai/rules/api-envelope.md`).

## Frontend note

`claude-react-mui` is a browser SPA — the service-flow (client credentials) does **not** apply to it (a browser cannot hold a service secret). The frontend uses the user-flow only.

<!-- END SOURCE docs/ai/rules/auth-contract.md -->


<!-- SOURCE docs/ai/rules/breaking-changes.md SHA256 2ca8a0d89f4d3c9970ca618ca4fcf58ec2e927fcc164ce911ba7847bd8d5a80e -->

# Breaking changes (first-class gate)

> **Policy and classification live here; oasdiff CLI recipes live in the `oasdiff-breaking` skill.**

Because **two repositories** consume this contract, a breaking change that slips through silently breaks both teams at once. So breaking-change detection is a hard, first-class CI gate — not an afterthought.

## The gate

`scripts/check_breaking.sh` compares the previous tag against the working tree via `oasdiff breaking` with `--fail-on ERR` — exit 1 on any ERR-level change. That is the **major-bump gate**: an ERR-level breaking change is only allowed to merge if it is accompanied by a MAJOR version bump.

- Base ref defaults to the latest `v*` tag.
- First release (no prior tag) → the gate SKIPs (nothing to compare).

## What counts as breaking (ERR) vs safe

| Breaking (ERR → major) | Non-breaking (minor/patch) |
|---|---|
| remove/rename endpoint, field, enum value | add a new endpoint |
| make an optional request field required | add a new **optional** request field |
| change a field's type or format | add a new response field |
| remove a response field a client relies on | relax a constraint (e.g. widen a range) |
| tighten validation (shorter maxLength, etc.) | description / example / `summary` edits (patch) |
| change `operationId` (it becomes a consumer symbol) | add an example |

## Consciously allowed breaking changes

Sometimes a breaking change is intended and the major bump is the plan. Do **not** weaken or remove the gate. Instead list the specific allowed changes in `.oasdiff-ignore.txt` (`--err-ignore`), which keeps the gate active for everything else. Record the decision in an ADR (`docs/decisions/`).

## Changelog

`docs-writer` folds the oasdiff changelog output into `CHANGELOG.md` on release (ADR 0007); breaking items are flagged explicitly.

> Reviewer / `breaking-change-analyst` duty: classify every contract diff as breaking vs non-breaking BEFORE the PR is opened, and state the required semver bump.
> Activate the `oasdiff-breaking` skill for CLI invocations (breaking / err-ignore / changelog / tag comparison).

<!-- END SOURCE docs/ai/rules/breaking-changes.md -->


<!-- SOURCE docs/ai/rules/versioning.md SHA256 aaba4bd80e2e077a7677acada16bfac4fe08e983ed62e4501bfbbf9f69038622 -->

# Versioning & delivery (semver on git tags)

> **Policy lives here; step-by-step release/pin recipes live in the `contract-versioning` skill.**

The contract is delivered as **git tags** (`vX.Y.Z`) plus the raw `openapi.yml` URL. Consumers pin a version; they never track a moving branch.

## Semver rules (decision #6 / D3)

| Bump | When | Gate |
|---|---|---|
| **major** (`vX+1.0.0`) | any backward-incompatible change | forced by the breaking-change gate (oasdiff `--fail-on ERR`, `docs/ai/rules/breaking-changes.md`) |
| **minor** (`vX.Y+1.0`) | new endpoint or new optional field — backward compatible | — |
| **patch** (`vX.Y.Z+1`) | descriptions, examples, fixes that do not change the wire shape | — |

## Delivery to consumers

- Canonical fetch: `https://raw.githubusercontent.com/VadayI/claude-api-contract/<tag>/openapi.yml`.
- Each consumer commits a pin so git + CI can see it (not just an env var, which is gitignored):
  - `CONTRACT_REPO=https://github.com/VadayI/claude-api-contract`
  - `CONTRACT_VERSION=vX.Y.Z`
  - recommended form: a committed `contract.lock.json` (`repo` + `version` + `path` + `sha256` of the vendored copy) next to the vendored `openapi.yml`.
- **Bumping the pin is a deliberate PR in the consumer**, never an automatic drift.

## Consumer sync-gate (their side, summarized here)

Each consumer runs a `scripts/check_contract_sync.sh` that pulls `openapi.yml@CONTRACT_VERSION` from `CONTRACT_REPO` and diffs it (or sha256) against the vendored copy — RED if they diverge (someone hand-edited the vendored file, or the tag was moved). Full chain of integrity: `contract@tag → vendored openapi.yml → generated types / validated implementation`.

## Releasing (this repo)

Use `/release [version]`: rebuild `openapi.yml`, run all gates, update `CHANGELOG.md` (oasdiff changelog) through a PR, then tag with `python scripts/ai/git_lifecycle.py release --version X.Y.Z` (G9: semver tag + GitHub release of the verified `main` tip; docs/ai/git-lifecycle.md). Never tag a contract that is RED on any gate.

> Activate the `contract-versioning` skill for the release + consumer-pinning recipe.

<!-- END SOURCE docs/ai/rules/versioning.md -->


## Path-scoped rules (pointers)

Read the full source before creating, editing or reviewing a matching file.

- `docs/ai/rules/typespec-style.md` — `spec/**/*.tsp`, `tspconfig.yaml`
- `docs/ai/rules/endpoint-surface.md` — `spec/**/*.tsp`, `docs/project-state/endpoints.json`, `scripts/check_endpoints_registry.mjs`
- `docs/ai/rules/spectral-style.md` — `.spectral.yaml`, `spec/**/*.tsp`
- `docs/ai/rules/examples-validation.md` — `examples/**`, `scripts/check_examples.sh`
- `docs/ai/rules/prism-mock.md` — `Dockerfile`, `scripts/check_mock.sh`, `examples/**`
- `docs/ai/rules/deploy.md` — `Dockerfile`, `scripts/deploy-mock.sh`, `.github/workflows/**`
- `docs/ai/rules/mcp-stack.md` — `.mcp.json`
- `docs/ai/rules/living-plan.md` — `docs/plans/**`, `**/plan.md`
- `docs/ai/rules/node-commands.md` — `package.json`, `package-lock.json`, `scripts/*.sh`, `scripts/*.mjs`
- `docs/ai/rules/project-maturity.md` — `**/PROJECT.md`, `docs/project-state/project.json`


<!-- END ROLE PACK contract-reviewer -->
