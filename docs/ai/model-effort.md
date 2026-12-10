# Role effort and models (D22) — claude-api-contract

Source of truth: `docs/ai/catalog.json` (`effort`, `model`, `model_decision` of each
role). The generator writes them into `.claude/agents/<role>.md` (`effort:`,
`model:` only when set) and `.codex/agents/<role>.toml`
(`model_reasoning_effort`; `max` → `xhigh`, no model). Policy: ADR core
`docs/ai/decisions/0004-model-effort-policy.md`; drift check:
`python scripts/ai/model_policy.py --root .`.

| Role | Model | Effort | Basis |
|---|---|---|---|
| `contract-reviewer` | inherited | high | D22.1 (reviewer) |
| `tsp-author` | inherited | medium | D22.1 (developer) |
| `deployment-readiness` | inherited | medium | plan P12 §6 |
| `project-onboarding` | inherited | medium | plan P12 §6 |

The session model is never set in `.claude/settings.json` (D22.3). Procedures
inherit the session model; only mechanical procedures (`preflight`,
`check-config`, `plugins`) may pin `haiku` (D22.4–D22.5).

Legacy agents and commands in `.claude/agents/` and `.claude/commands/` that are
not generated from the catalog still carry their old `model:` lines. They move to
the catalog in P12 W2 with the table of plan P12 §6 (`ba` and `api-architect` —
`opus` + `high`; `devil` — `fable` with `model_decision: D22.2`; others —
inherited model with the effort from the table). Until then `model_policy.py`
reports them as warnings.
