---
model: sonnet
description: "[claude-api-contract] Cut a release — rebuild openapi.yml, run all gates, update CHANGELOG, tag vX.Y.Z, push the tag."
---

Cut a versioned contract release. A tag is the delivery unit consumers pin (@.claude/rules/versioning.md). **Never tag a RED contract.**

## Log
```bash
node scripts/log-cmd.mjs /release "$ARGUMENTS"
```

## Input
Optional `$ARGUMENTS`: the target version `vX.Y.Z`. If empty, derive it from the breaking-change classification (major/minor/patch off the latest tag) and confirm via `AskUserQuestion`.

## Steps

0. **Runtime gate** (env-detect.json) + **branch gate**: release tags are cut from a clean, merged `main`; confirm working tree clean and on the intended ref. Never `git push origin main`.

1. **Rebuild + validate (hard gate).**
   ```bash
   npm run api:compile && npm run api:bundle
   npm run validate          # drift + lint + examples
   ```
   Any RED → STOP.

2. **Breaking classification.** `npm run breaking`; dispatch `breaking-change-analyst`. Confirm the version bump matches (breaking ⇒ major).

3. **Changelog (ADR 0007 — fragments + stamp).** Dispatch `docs-writer`:
   - rename `## [Unreleased]` → `## [vX.Y.Z] — <date>` (the per-PR human fragments);
   - run `oasdiff changelog <prev-tag> openapi.yml` to **verify/augment** — add any wire change the fragments missed, flag breaking items + the bump (`oasdiff` is the safety net, not the sole source);
   - open a fresh empty `## [Unreleased]`.
   Update `docs/api/INDEX.md` if endpoints changed. These edits land through a normal
   PR; the release itself tags only the merged, pushed `main`.

4. **Tag + GitHub release (G9, user command only).** First the plan, then — after the
   user confirms the version — the release:
   ```bash
   python scripts/ai/git_lifecycle.py release --version X.Y.Z --dry-run
   python scripts/ai/git_lifecycle.py release --version X.Y.Z
   ```
   It refuses unless `main` equals the remote tip, the tree has no tracked changes
   and the tip's checks PASS; the tag must be a semver above the latest `vX.Y.Z`.
   Notes default to the commits since the previous tag. Never `git tag` + `git push`
   by hand: pre-push accepts a tag only from this procedure.

5. Report the tag, the raw URL consumers will pin, and the bump rationale.
