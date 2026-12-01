# Onboarding of a foreign project (P10)

`scripts/ai/onboarding.py` audits a project that is **not** derived from this
template family and, only on request, adapts it with a reviewed plan. A project
that already derives from a template (it has
`docs/project-state/template-lineage.json`) is updated with
`/update-from-template` instead. The decision record is
[ADR 0002](decisions/0002-project-onboarding.md); the agent entry point is the
`project-onboarding` workflow of each template repository.

The core is Python 3.13+ standard library only. It never runs code of the
target, never uses a shell, never touches the network and never runs Git write
operations.

## Topology: never start the session in the target

- The agent session (Claude Code or Codex) starts in a checkout that already has
  this core: a template repository or a derived project, on ext4 or native
  Windows. **Never in the target.** Opening a session in the target would load
  its `.claude/settings.json` hooks, `.mcp.json`, `.codex/` and skills before
  anything was checked.
- **Audit-only.** The target is not added to the session. Only `onboarding.py`
  reads it, through hardened Git (`GIT_OPTIONAL_LOCKS=0`, no system/global
  configuration, `core.fsmonitor=false`, an empty `core.hooksPath`; content via
  `ls-tree`/`cat-file`, never `status`, `archive` or `checkout`). The agent
  works on the export copy in the run directory, where the target's agent
  configuration (`.claude/`, `.codex/`, `.agents/`, `.mcp.json`) lies under a
  neutral name. Instruction files of the target are quoted in the report as
  data.
- **Adapt.** Writes into the target happen only through
  `onboarding.py apply --plan <run>/onboarding-plan.json`. For Claude with the
  sandbox (React), add the target to `permissions.additionalDirectories` in
  `.claude/settings.local.json` together with a session rule
  `Read(//<absolute target path>/**/.env*)` in `deny`; for Codex use
  `--add-dir <target>`. Do not open a session in the target until the audit is
  finished.

## Modes and write boundaries

| Mode | Writes into the target | Results |
|---|---|---|
| audit-only | nothing, including `.git` | a private run directory (`mkdtemp`, 0700) whose path is printed |
| adapt (`apply --plan`) | exactly the planned files, each with its expected hash | `docs/onboarding/REPORT.md`, `docs/onboarding/.receipt.json`, `docs/project-state/project.json`; a conflict goes to `*.onboarding-proposed` |
| export / isolation | nothing | the run directory and one Docker volume of this run |

`apply` writes only these paths: `docs/onboarding/REPORT.md`, its receipt,
`REPORT.md.onboarding-proposed`, `docs/project-state/project.json` and
`project.json.onboarding-proposed`. An existing `project.json` is never
replaced. Documents for documentation roles that no existing document fills
are listed in the report backlog; the agent writes them later in a normal
session in the adapted project.

## Target on a Windows drive mounted into WSL (D17, P10-6)

`inventory`, `export-plan` and `isolation-*` work on a copy (run directory,
Docker volume), so they are allowed with a ⚠️ in the report and the ext4 move
checklist as the first backlog item. `apply` (and Django `/adopt`) stop with
the `workdir.message()` blocker unless the agent process has
`ALLOW_MNT_SESSION=1`. The session's own path is checked by the existing D17
hook, unchanged.

## Sequence

```text
python scripts/ai/onboarding.py inventory --target <path>            # prints the run directory
python scripts/ai/onboarding.py export-plan --run-dir <run> [--mode worktree] --materialize
python scripts/ai/onboarding.py isolation-plan --run-dir <run>        # only if something must run
#   user: <run>/isolation/prepare.sh  (or .ps1): volume, loader, docker cp, runner create, inspect
python scripts/ai/onboarding.py isolation-check --run-dir <run>       # PASS writes the start gate
#   user: <run>/isolation/run.sh  — refuses without the gate or if the container changed
python scripts/ai/onboarding.py isolation-check --run-dir <run> --probe <run>/docker/probe.json
#   user: <run>/isolation/cleanup.sh
python scripts/ai/onboarding.py report --run-dir <run> --ci-mode local|github --maturity <stage>
python scripts/ai/onboarding.py apply --plan <run>/onboarding-plan.json   # adapt only
```

In the source repository use `template-core/scripts/ai/onboarding.py`.

Isolation order is always **create → inspect → check → start**: the runner is
created but not started, `docker inspect` is judged against the conditions
(privileges, namespaces, mounts, network `none`, resources, identity, env
allowlist, daemon, state), and only a PASS writes the gate that `run` needs.
The agent never runs Docker on the user's machine (P10-2); the user runs the
generated scripts. Installing dependencies, a network with a test database and
running the target's tests are outside P10 (P10-10): any network mode other
than `none` never passes.

## Report and ownership

`report` writes into `<run>/report/` and `<run>/onboarding-plan.json`, never
into the target. `REPORT.md` is English and has no timestamps, so the same
inputs give the same bytes.

- **Script blocks** sit between `<!-- onboarding:begin <id> -->` and
  `<!-- onboarding:end <id> -->`: summary, revision, coverage of the 14 zones,
  stack facts, not verified, risks, isolation, documentation map and the
  required backlog items. `docs/onboarding/.receipt.json` stores the SHA-256 of
  each block as last generated.
- **Agent/user sections** are everything else: architecture map, problems,
  priorities and backlog items below the generated list. The script never
  rewrites them.
- On a re-run the previous report is taken from the run directory's draft,
  otherwise from the target. A block still equal to its receipt digest is
  refreshed. An edited, removed or broken block is kept as it is. The complete
  new version then goes to one overwritable `REPORT.md.onboarding-proposed`,
  and `report` exits 1. A report in the target without a receipt is treated
  the same way and is never overwritten.
- The *not verified* block is always present: code was not run, reachability of
  databases and integrations, the limits of the pattern-based secret scan,
  isolation not run or NOT_VERIFIED conditions, inventory limitations.
- The isolation block carries only the verdict, FAIL/NOT_VERIFIED condition
  codes, the Engine version and the SHA-256 of `isolation-report.json`; the JSON
  stays in the run directory and is never committed (P10-9).

With `--ci-mode` and `--maturity` (both or neither; there are no defaults) the
report also proposes `docs/project-state/project.json`: `template.kind:
adopted`, `is_scaffold: false`, no `contract` section (optional for `adopted`
only, P10-7), no features, and `documentation` naming the actual documents found
for the roles of [session-continuity.md](session-continuity.md) plus
`onboarding: docs/onboarding/REPORT.md`.

## Apply

The plan lists every write with the target's state when the plan was made
(`absent` or `sha256:…`), the SHA-256 of the content and its run-relative
source, sealed by `plan_digest`. `apply`:

1. checks the plan schema and digest and that the run directory belongs to the
   same target;
2. stops when the target is this checkout, a template source repository (origin
   listed in `templates/ai/template-sources.json` or `template-core/core.json`),
   has `template-lineage.json`, or is blocked by D17;
3. verifies every entry before the first write: allowlisted path, contained
   without links (`core_paths.contained`), source bytes and current target state
   as planned — any difference stops everything;
4. creates new files with `O_EXCL` and replaces through a temporary file and
   `os.replace` after a final hash check;
5. runs no Git and prints the written paths for the user to review and commit.

## Statuses and exit codes

As in `readiness.py` (P10-16): 0 — done/PASS; 1 — FAIL, findings (report
conflicts) or an apply STOP; 2 — NOT_VERIFIED or invalid input. NOT_VERIFIED is
never 0. Facts carry their source paths; a missing proof is NOT_VERIFIED, never
an assumption.

## Manual acceptance (before Round 1)

On a fresh clone of the acceptance project without a real `.env`:

1. Audit-only through Claude Code and through Codex (a normal clone, not a
   publish worktree): the hash of the target tree **and** `.git` is unchanged
   after the live session, and `REPORT.md` is complete.
2. Docker Desktop (WSL2): one positive run (check PASS → start → probe: no
   network, no engine sockets, `/` and `/work` read-only, env names from the
   allowlist) and one real negative run (check FAIL, start refused). Compare
   `CgroupnsMode`/`AppArmorProfile` on cgroup v2.
3. A copy of the target on `/mnt/d`: `inventory` with ⚠️, `apply` STOP.
4. Django `/adopt --dry-run --report <path>`.

PowerShell scripts are checked as text only in the container; Docker Desktop
defaults are confirmed by step 2.
