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
