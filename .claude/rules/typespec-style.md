---
paths:
  - "spec/**/*.tsp"
  - "tspconfig.yaml"
---

<!-- Generated path-scoped rule — do not edit. SOURCE docs/ai/rules/typespec-style.md SHA256 17609cd734d19f798ef3eb1add0e24c1121af832390cbf8f56fec4b7d46eecf9 -->

# TypeSpec authoring style (source of openapi.yml)

> Loaded per-agent by `tsp-author` and `contract-reviewer` (not in the global import block).
> **Norms live here; syntax recipes live in the `typespec-authoring` skill.**

`spec/**/*.tsp` is the source. `openapi.yml` is its emitted output. Author the spec well and the YAML is clean by construction.

## Layout

- `spec/main.tsp` — entry point (analogous to `index.ts`): the `@service` decorator, global `@server`, security, and `import`s of the other files. Roughly one `import` per resource file.
- `spec/auth.tsp` — auth endpoints (`docs/ai/rules/auth-contract.md`).
- `spec/models/` — shared, reusable models and the envelopes (list / error — `docs/ai/rules/api-envelope.md`). Lift anything shared to this folder (Azure approach: shared shapes live as library-level units).
- One file per resource (`spec/articles.tsp`, ...). Keep files focused; split when a file grows past ~300 lines.

## Conventions

- **OpenAPI 3.1 output** (decision D4).
- **`@route` plural nouns** under a versioned prefix: `/api/v1/articles`. Action = HTTP method, never a verb in the path.
- **Stable `operationId`** for every operation — it becomes a consumer symbol; renaming it is breaking (`docs/ai/rules/breaking-changes.md`).
- **`@doc` everywhere** — every model, property, and operation gets a description (Spectral enforces it).
- **`@summary` + tags** on operations; group by resource tag.
- **`x-surface` on every operation** (`resource` / `system`), emitted via `@extension` (`docs/ai/rules/endpoint-surface.md`).
- **camelCase OR snake_case for JSON properties — pick one repo-wide and never mix.** Default: snake_case (matches the DRF consumer's default and reduces backend adaptation).
- **Reusable models, not inline anonymous objects** — inline objects produce unusable nested types downstream. Name every shape.
- **Named enums** → map to clean TS unions.
- **Explicit status codes & error responses** on every operation (`@error`, the shared error envelope).

## Versioning in TypeSpec

TypeSpec has built-in version annotations. On a breaking reset you can rebase the spec to a base version and continue numbering — but the **delivery** version is still the git tag (`docs/ai/rules/versioning.md`). Keep TypeSpec versioning and the git-tag semver consistent.

## After editing

Recompile and bundle (commands: `docs/ai/rules/node-commands.md` or the skill), then commit `spec/` **and** the regenerated `openapi.yml` together. Never one without the other (drift gate — `docs/ai/rules/contract-first.md`).

> Activate the `typespec-authoring` skill for concrete syntax. Verify current TypeSpec/emitter APIs via context7 before writing (`docs/ai/rules/mcp-stack.md`).

<!-- END SOURCE docs/ai/rules/typespec-style.md -->
