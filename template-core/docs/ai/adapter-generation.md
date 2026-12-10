# Reproducible adapter generation

Canonical sources remain the project's full `docs/ai/catalog.json`, rules, roles
and workflows. The shared `scripts/ai/adapters.py` renderer delivers complete role
packs with each role/rule source path, SHA-256 and end marker. It also renders
Claude/Codex role entry points and every catalog workflow except coordinator-only
`orchestrate`. Native Codex role activation remains subject to the measured runtime
limitations; generated TOML validity alone is not activation evidence.

```text
python scripts/ai/generate_adapters.py --root .
python scripts/ai/generate_adapters.py --root . --apply
python scripts/ai/generate_adapters.py --root . --check
```

The default is a read-only preview. `--check` fails on drift without repair.
`--apply` preflights all outputs before writing. Exit 1 means drift/conflicts;
exit 2 means invalid input. The manifest at
`docs/ai/generated/adapters-manifest.json` records source and generated digests.
Run one writer at a time. Writes interrupted after preflight can be repeated;
this component does not claim full transactional rollback (P13).

Fresh missing outputs are created; identical files are adopted without changing
bytes; only unchanged previously template-owned outputs update automatically.
Customized generated files and removed catalog outputs cause explicit conflicts,
with zero writes. `CLAUDE.md` has mixed ownership: existing different content is
never replaced automatically. Reconcile that root entry point explicitly while
preserving project instructions. No settings/model/trust files are generated.

For the integrated React pilot, one explicit `--import-legacy` transition can use
the old `docs/ai/delivery-manifest.json` digests to recognize unchanged template
outputs. Local edits still conflict. The old manifest's unrelated source records
are not treated as stale generated files. After migration, normal commands use
the new adapter manifest. Stack installers still own their complete delivery
manifest and must include shared core payload and generated receipt.

Role IDs and workflow IDs must be lowercase ASCII identifiers. Roles may declare
`read_only: true`; existing `reviewer` retains its compatible read-only default.
Coordinator-only rules are excluded from worker packs even when shared rules link
to them; direct inclusion fails. Sources are never shortened to fit packs.
All stack-specific procedures remain in their own canonical Markdown files.

## Catalog v2: packs by role, path scope, effort and skills (P12 W1)

A v1 catalog renders exactly as before. A v2 catalog (`schema_version: 2`)
changes four things (D21, D22, D25.6; plan P12-3 … P12-10):

- **Role pack by role (D21 step 1).** A pack holds the role text, the rules
  marked `core: true` (the shared core: git, no-stubs, verification, preflight)
  and the role's rules without `paths`, each in full with its SHA-256 and end
  marker. A role rule with `paths` appears only as a pointer line with its
  globs. Sources are never shortened.
- **Path-scoped rules (D21 step 2, Claude only).** A rule with `paths` is
  generated as `.claude/rules/<id>.md` (or its `legacy_path`) with `paths:`
  frontmatter and the full text. Claude loads it when a matching file is read;
  it does not load when a new file is created, so the pointer stays in the
  pack for both runtimes. Rules without `paths` keep the short pointer file.
- **Effort and model (D22, ADR core 0004).** Every v2 role declares `effort`;
  Claude agents get `effort:`, plus `model:` and `color:` only when set; Codex
  agents get `model_reasoning_effort` (`max` → `xhigh`) and no model. `fable`
  needs `model_decision`. `description` comes from the catalog. `tools_extra`
  adds `WebSearch`, `WebFetch` or `mcp__…` tools (never write tools for a
  read-only role); the Codex agent text names them as capabilities to use only
  when the session provides them.
- **Skills (D25.6).** `workflow_meta.<id>.entry: skill` renders
  `.claude/skills/<id>/SKILL.md` instead of a Claude command (the Codex skill
  is rendered for every workflow as before); `workflow_meta.<id>.model` is
  written only for mechanical procedures (`model_policy.py` enforces D22.4).
  `skills` maps knowledge skill IDs to `docs/ai/skills/<id>/SKILL.md`; the same
  text is rendered into `.claude/skills/<id>/` and `.agents/skills/<id>/`. The
  source frontmatter holds only `name` (equal to the ID) and `description`; an
  ID equal to a workflow ID fails.

Every non-coordinator rule must be reachable through a role, the core or its
own path scope. The JSON report of `generate_adapters.py` adds `packs` (size in
KB of 1000 bytes, budget, `within`) and `warnings` for packs over
`budgets.role_pack_kb` (default 40) with the largest sources, and for path
globs that match no existing file (also checked without the `templates/`
prefix). Warnings never change the exit code.

`model_policy.py --root . [--legacy warn|error]` checks D22 without repairs:
`model` in `.claude/settings.json`, a v1 catalog, a role without `effort`,
`fable` without `model_decision` and a model on a non-mechanical procedure are
errors; hand-written agents, commands and skills outside the adapter manifest
are legacy findings (warnings in P12 W1, errors from W2). Exit 0 means no
errors, 1 errors, 2 invalid input.

`CLAUDE.md` is mixed-ownership: when the generated wording changes (v1 → v2),
an existing file is a conflict and is reconciled by hand, as before.
