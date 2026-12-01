# ADR 0002: onboarding of a foreign project

Status: accepted, 2026-12-01 (P10). Implemented in the core; the Django and
React workflows and Django `/adopt --report` follow in the same P10 change.

## Context

A project that was not created from a template has no lineage, no core, its own
agent configuration and its own tooling. Auditing it with the ordinary family
tools is unsafe: `detector.repository_report` runs `git status`, which executes
`core.fsmonitor` and clean filters from the target's `.git/config` and rewrites
`.git/index`; `runner.export_candidate` uses `git archive`, which silently drops
`export-ignore` files and stops at the first symlink or `.env`. Opening an agent
session in the target would activate its hooks, MCP servers and skills before
anything is checked. Running any of its code needs a verified isolation.

## Decision

| № | Decision |
|---|---|
| P10-1 | The logic lives in the core (`onboarding*.py`). Each template repository has a thin `project-onboarding` workflow; the Codex skill and Claude command are generated. Stack markers for Django, frontend and contract are in the core, so any template checkout can audit any stack, and a monorepo gets several profiles. |
| P10-2 | Isolation backend: Docker Desktop (WSL2). The agent never runs `docker` on the user's machine; it writes scripts the user runs. Golden `docker inspect` fixtures come from a real Engine. |
| P10-3 | No adopt for React and contract in P10 (P12). Django `/adopt` consumes the onboarding report; `/adopt` stays Claude-only until P12 (Django ADR 0029). |
| P10-4 | Synthetic fixtures in temporary directories plus manual acceptance on a real project (fresh clones on ext4 and on `/mnt/d`, no real `.env`). |
| P10-5 | Topology: the session never starts in the target. Audit-only does not add the target to the session; adapt writes only through `apply`. |
| P10-6 | Target on a Windows mount: inventory, export and isolation work on copies and are allowed with a ⚠️ and the ext4 move checklist as the first backlog item; `apply` and `/adopt` stop without `ALLOW_MNT_SESSION=1` (`workdir.message()`). The session path keeps the existing D17 hook. |
| P10-7 | `project.json` of an adopted project: `contract` is optional only for `template.kind: adopted` (`if`/`else` in the schema, guard in `schema.project_links`). The proposal has `is_scaffold: false`, no features and a documentation map of actual documents. CI mode and maturity are user inputs without defaults. |
| P10-8 | Audit-only writes only into a unique `mkdtemp` run directory (0700) whose path is printed; there is no `--output`. `/adopt` takes `--report <path>`. |
| P10-9 | `isolation-report.json` is never committed; `REPORT.md` carries its verdict, condition codes, Engine version and SHA-256. |
| P10-10 | Dependency installation, a network with a test database and running the target's tests are out of scope; any network mode other than `none` never passes. |
| P10-11 | Probe image `python:3.13-slim` pinned by digest in `templates/ai/onboarding/runtime.json` (loader `busybox` by digest). |
| P10-12 | Env allowlist: image variables plus `HOME`, `HOSTNAME`, `LANG`, `LC_ALL`, `TZ`, `TMPDIR`, `PYTHONDONTWRITEBYTECODE`, `PYTHONUNBUFFERED`, `PYTHONPYCACHEPREFIX`, with literal values; `-e NAME` without a value and `--env-file` are forbidden; values are stripped on input and never stored. |
| P10-13 | Secrets: paths always; content only by narrow patterns in text files under a size limit; the report has path, line and pattern code, never the match; a matching file is excluded from export; the rest is NOT_VERIFIED. |
| P10-14 | Identifier `project-onboarding` for the workflow, skill and command, delivered to every derived project. |
| P10-15 | `REPORT.md` in English without timestamps; the chat summary in the user's language. |
| P10-16 | Exit codes as in `readiness.py`: 0 OK, 1 FAIL/findings/STOP, 2 NOT_VERIFIED or invalid input; NOT_VERIFIED is never 0. |

### Separate, hardened implementations

- `onboarding_git.py` wraps every Git call on the target: `GIT_OPTIONAL_LOCKS=0`,
  no system/global configuration, `core.fsmonitor=false`, an empty
  `core.hooksPath`, `protocol.allow=never`, discovery fenced at the target's
  parent, no shell, a timeout. Content comes from `ls-tree -rz` and `cat-file`;
  dirty state from `ls-files` and `diff-index`; symlinks are recognised by mode
  `120000`, independent of `core.symlinks`.
- `onboarding_export.py` is a second export implementation, not
  `runner.export_candidate`: it must exclude and report (links, special files,
  secrets, submodules, unportable names, limits) instead of failing, must ignore
  the target's `export-ignore` and filters, and must copy working-tree files only
  after `lstat`. `runner.py` is already above the 1200-line limit (D15).
  Moving `runner` to the hardened export is left for after P10.
- `onboarding_report.py` uses the ownership model of `generate_adapters`: script
  blocks are refreshed only while unchanged against a receipt; edits are kept
  and the new version goes to one `REPORT.md.onboarding-proposed`.
- `onboarding_apply.py` is the only writer into the target. It binds the writes
  to the reviewed plan (`plan_digest`, content SHA-256, expected target state),
  creates with `O_EXCL`, replaces after a final hash check, resolves paths with
  `core_paths.contained`, writes only an allowlist of paths, and never runs Git.

## Boundaries

- No code of the target runs on the host. Only the probe runs, and only in the
  checked container.
- No Git writes in the target; the user commits.
- A target with `template-lineage.json`, a template source repository, or the
  checkout that runs the core is refused by `apply` (use `/update-from-template`).
- Not in P10: adopt for React/contract, other isolation backends, host runs
  with undefined side effects, a Codex permission profile, `/adopt` for Codex,
  the hardened export inside `runner`.

## Consequences

- One more schema change for every core consumer: `contract` became optional for
  `adopted`; tests keep it required for the other kinds. Django `ci_mode.py`
  only writes `ci.execution` and keeps the other fields, so it is unaffected.
- The core grows by nine onboarding modules (CLI, git, markers, inventory, export,
  isolation, probe, report, apply), each below 1200 lines.
- Docker Desktop defaults (cgroup v2, AppArmor) and the PowerShell scripts are
  confirmed only by the user's manual acceptance.
