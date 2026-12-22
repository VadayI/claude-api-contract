# ADR 0004: model and effort policy for roles and procedures

Status: accepted, 2026-12-10 (P12 W1, plan v2; the user accepted Q1–Q16).
Scope of this version: D22 for catalog roles and procedures, and its drift check.
The Haiku task list (D22.5) and the advisor split (D23) are recorded here as
decisions. Their roles (`context-scout`, `solution-researcher`) arrive in P12 W2
(M5), and this ADR is completed then.

## Context

Before P12 the generator wrote neither `model` nor `effort`. Hand-written legacy
agents and commands pinned models freely: `fable` in several agents and in one
contract command, `sonnet` in 44 of 45 legacy commands, and the Django session
had `opusplan` in `.claude/settings.json`. Codex agents had no reasoning effort.
Nothing detected drift.

## Decision

| № | Decision |
|---|---|
| D22.1 | Every catalog role declares `effort` (`low`, `medium`, `high`, `xhigh`, `max`). Architect, reviewer and devil roles use `high`; developer and tester roles use `medium`; docs-writer uses `low`. Other roles follow the table in `docs/ai/` of each stack (plan P12 §6). |
| D22.2 | Models are inherited unless the catalog records a decision. `fable` is allowed only with `model_decision` (today: `devil`, `security-scanner`); `ba` (three repos) and contract `api-architect` use `opus` + `high`. |
| D22.3 | Templates never set a session model: `.claude/settings.json` has no `model`. |
| D22.4 | A procedure may pin a model only when it is mechanical: `preflight`, `check-config`/`config-check`, `plugins`. `wrap-up`, `verify`, `audit`, `handoff` and every other procedure inherit the session model. |
| D22.5 | Haiku (`model: haiku`) serves mechanical procedures and read-only search and context gathering (`auditor`, `context-scout`). Text drafts are never given to Haiku. |
| D22.6 | Codex agents get `model_reasoning_effort` from the same table; `max` maps to `xhigh` (Codex has no `max`). The model is the user's choice in Codex. |
| D23 | (a) The built-in Claude Code advisor (`advisorModel`, `/advisor`) is documented in `runtime-compatibility.md` and `/doctor`, never enabled in template settings. (b) The research role with web search is a template role (`solution-researcher`, `opus` + `high`, read-only); in Codex it states its limits when search is unavailable. |

Mechanism (P12 C1):

- `catalog.schema.json` v2: role `effort`, `model`, `model_decision`, `tools_extra`, `description`, `color`; procedure `workflow_meta.<id>.model`. A v1 catalog may not use these fields.
- `adapters.py` writes `effort:` (always), `model:` (only when set) and `color:` into `.claude/agents/<role>.md`, and `model_reasoning_effort` into `.codex/agents/<role>.toml`.
- `model_policy.py` reports errors for `model` in settings, a role without `effort`, `fable` without `model_decision`, and a non-mechanical procedure with a model. Hand-written legacy files are warnings in P12 W1 (`--legacy warn`, the default) and errors from P12 W2 (`--legacy error`).

## Consequences

- **+** One policy in three repositories; drift becomes visible in CI and in `/doctor`.
- **+** Codex agents get a reasoning effort that matches the Claude role.
- **−** Fable on cybersecurity-classified requests may be re-run on Opus 4.8 (plan §21.7 item 5). The `security-scanner` role text says so, and in `-p` mode Fable spends usage credits without confirmation.
- **NOT_VERIFIED:** Claude Code shows `effort` in `/agents`, and Codex accepts `model_reasoning_effort` in an agent file — manual acceptance W1 (a), (b).
