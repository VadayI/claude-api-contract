---
paths:
  - ".spectral.yaml"
  - "spec/**/*.tsp"
---

<!-- Generated path-scoped rule — do not edit. SOURCE docs/ai/rules/spectral-style.md SHA256 f0a3797168aeba3be4d40c27251572892f098cbb8bd4a39648e0981701915512 -->

# Spectral linting (layered ruleset, enforced)

> Loaded by `contract-reviewer` (agent) and `/validate-contract`, `/review-pr`, `/fix-ci` (commands). Gate: `npm run lint`.
> **Norms live here; rule-crafting recipes live in the `spectral-lint` skill.**

`.spectral.yaml` is a **layered** ruleset — not a copy of someone else's. It `extends: [[spectral:oas, all]]` — intentionally minimal, so extending it is mandatory, not optional — and adds custom rules for this repo's naming / codes / envelope. Custom rules may stage a gradual rollout in derived projects via `recommended: true/false`.

## What the layer must enforce (beyond the minimal `spectral:oas`)

- **Property casing** — snake_case (or the chosen repo convention), consistently.
- **`operationId` present, unique, and casing-consistent** (it becomes a consumer symbol).
- **`summary` + `description` + at least one `tag`** on every operation.
- **`x-surface` on every operation** — `resource` or `system`; the frontend page-vs-system separation, gate `operation-x-surface-required` (`docs/ai/rules/endpoint-surface.md`).
- **Error responses declared** — every operation lists the error envelope responses it can return (`docs/ai/rules/api-envelope.md`).
- **No anonymous inline objects** in schemas — named components only.
- **`example`/`examples` validate against schema** (built-in `oas3-valid-schema-example`, `oas3-valid-media-type-examples`) — this is also the examples gate (`scripts/check_examples.sh`).

> Activate the `spectral-lint` skill for crafting order, rule syntax, run commands, and borrowed-rule sources (Zalando / DigitalOcean).

<!-- END SOURCE docs/ai/rules/spectral-style.md -->
