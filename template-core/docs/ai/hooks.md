# Hooks: Claude Code standard (D18), Codex parity (D19), anchored path rules (D26)

Every template keeps its hooks by hand in `.claude/settings.json` and
`.codex/hooks.json`; the core does not generate them. `scripts/ai/hook_check.py
settings` checks the Claude file against the rules below, `hook_check.py codex` checks
the Codex file and its parity with Claude, and `hook_check.py version` reports whether
the installed Claude Code honours fail-closed hooks. `/doctor` runs all three.

## Why

- Claude Code runs a command hook in the session's **current** directory, and that
  directory moves after `cd`. A hook written as `node scripts/policy/guard.mjs` then
  points at a file that does not exist.
- A hook that exits with any code other than 0 or 2 (including "command not found")
  is a **non-blocking error**: the action goes ahead. Only `"onFailure": "block"`
  (Claude Code 2.1.295+) turns such a failure into a block.
- Exit code 2 *is* a block. `python3 missing.py` exits 2, so a relative Python hook
  blocks every action after `cd`; `node missing.mjs` (exit 1) and `bash missing.sh`
  (exit 127) let every action through. Both are wrong.
- `python` is not on PATH in many WSL/Linux installations; `python3` is.

## Standard

| Rule | Form |
|---|---|
| Script path | `"$CLAUDE_PROJECT_DIR/scripts/..."` in double quotes (shell form) or `"${CLAUDE_PROJECT_DIR}/scripts/..."` as an `args` element (exec form) |
| Python | shell form only: `"${AI_PYTHON:-python3}" "$CLAUDE_PROJECT_DIR/scripts/....py"`; the default needs a shell, so never the exec form and never bare `python`/`python3`/`py` |
| Node | exec form: `"command": "node", "args": ["${CLAUDE_PROJECT_DIR}/scripts/....mjs"]` (no shell involved) |
| `onFailure` | every handler on `PreToolUse`, `UserPromptSubmit` and `UserPromptExpansion` declares it: `"block"` for a policy, `"continue"` for a log; other values are rejected |
| No false guarantees | `"onFailure": "block"` is not allowed on `Stop`, `SubagentStop`, `TaskCompleted`, `TeammateIdle` or background (`async`, `asyncRewake`) hooks, where it has no effect |
| Shell tools | a `PreToolUse` matcher that lists `Bash` also lists `PowerShell`; `MultiEdit` no longer exists and is not listed |
| Path rules (D26) | `Read(...)`/`Edit(...)` patterns in `allow`, `ask` and `deny` start with `/` (primary working directory, i.e. the project root), `//` (filesystem root) or `~/` (home) |

Hooks are not subject to the Claude Code sandbox. `SessionStart` cannot stop a session
(exit 2 only shows stderr), so it gets no `onFailure`; the working-directory gate (D17)
therefore sits on `UserPromptSubmit` and `PreToolUse`.

### PowerShell

The protected-file guards treat a `PowerShell` call exactly like `Bash`: they only
recognise an `apply_patch` command and check its file headers. Arbitrary writes from a
shell are out of a hook's reach by design; deny rules and, where enabled, the sandbox
cover them.

### Why `/` in path rules

A relative pattern such as `Read(.env)` or `Read(**/.env)` means "at or under the
current directory". After `cd backend/` the root `.env` is no longer covered. A pattern
with one leading `/` in the project settings is anchored on the session's primary
working directory, which is the project root when Claude Code is started there (the
project settings file is only read from that directory). `Read(/**/.env)` covers `.env`
at any depth of the project; `Read(/**/secrets/**)` covers every `secrets/` directory.
Deny rules are a usability guard, not a security boundary (D20).

## Template-delivered files (D14)

In a project created from a template, agents do not change what the template
delivered. `scripts/ai/template_guard.py --hook` reads every delivery manifest present
(`docs/ai/production-manifest.json`, `templates/ai/instruction-delivery.json`,
`docs/ai/delivery-manifest.json`, the core pin `docs/ai/core-source.json`) and blocks a
`Write`/`Edit`/`NotebookEdit` or `apply_patch` on any path marked
`"ownership": "template"`, on the manifests themselves and on
`templates/ai/template-sources.json`. `mixed` and `project` entries (settings,
`CLAUDE.md`, `AGENTS.md`, Makefile) and seed inputs stay editable. Local decisions go to
`docs/decisions/`. Template updates run through the delivery scripts, which the hook
does not see. An unreadable manifest blocks edits (fail-closed) but not other tools.

The guard is inactive in the template repositories themselves: when the `origin`
remote is listed in `templates/ai/template-sources.json` (an `upstream` remote pointing
at the template does not count). Because `.claude/settings.json` is delivered to
derived projects unchanged, D14 uses this hook and no `Edit(...)` deny rules: a deny
rule in the shared settings would also block template development, and deny cannot be
lifted by a local settings file.

```json
{"type": "command",
 "command": "\"${AI_PYTHON:-python3}\" \"$CLAUDE_PROJECT_DIR/scripts/ai/template_guard.py\" --hook",
 "onFailure": "block", "statusMessage": "Checking template-owned files (D14)..."}
```

It sits on the `PreToolUse` matcher `Write|Edit|NotebookEdit|Bash|PowerShell`.
`python scripts/ai/template_guard.py status` reports template/derived mode and the
protected paths; `check PATH...` answers for single paths.

## Known limits

- **`Stop` / `SubagentStop` stay fail-open.** `onFailure` does not apply there, so the
  living-plan execution-log reminder (`check_plan_execution_log`) is advisory: if its
  script cannot start, nothing is reported. Do not present it as a guarantee.
- **Claude Code older than 2.1.295** ignores `onFailure`; every protective hook then
  fails open again. `/doctor` warns (`hook_check.py version`). How older versions treat
  the unknown field was not verified.
- **Codex** has no `onFailure` equivalent; see the next section for what replaces it
  and what stays open.

## Codex CLI (D19)

`.codex/hooks.json` runs the same policy scripts as the Claude hooks of `PreToolUse`
and `UserPromptSubmit`: the D17 working-directory gate, the D14 template guard and the
stack's protected-file guard. Facts measured with Codex CLI 0.172.0 (P08c, 2026-11-30):

- Codex starts a hook in the session cwd and has no project-root variable; scripts are
  addressed as `"$(git rev-parse --show-toplevel)/scripts/..."`, which works in the
  POSIX shell (Linux, WSL) and in PowerShell.
- On **native Windows** hooks run through **PowerShell 7** (`codex.exe → pwsh.exe`).
  PowerShell reports a native exit 2 as 1, and Codex lets every code other than 2
  through, so a plain "exit 2" guard **never blocks** there. On Linux/WSL exit 2 blocks.
- The shell tool is reported as `Bash` on every platform (on Windows it runs
  PowerShell commands); patches come as the separate tool `apply_patch` with the patch
  text in `tool_input.command` and paths relative to the session cwd.
- The payload is UTF-8; Python on Windows reads stdin in the console code page unless
  told otherwise, so scripts read bytes and decode UTF-8.

Hence the Codex form (`scripts/ai/hook_output.py`):

| Rule | Form |
|---|---|
| Protocol | the script runs with `--runtime codex` and blocks with a JSON decision and exit 0: `hookSpecificOutput.permissionDecision: "deny"` for `PreToolUse`, `decision: "block"` for `UserPromptSubmit`. An internal error is also a JSON block. `continue`/`stopReason`/`suppressOutput` are never sent on `PreToolUse` (Codex would mark the hook failed and run the tool) |
| POSIX `command` | `"${AI_PYTHON:-python3}" "$(git rev-parse --show-toplevel)/scripts/....py" --hook --runtime codex \|\| exit 2` (Node: `node "…mjs" --runtime codex \|\| exit 2`) |
| Windows `commandWindows` | `python3 "$(git rev-parse --show-toplevel)/scripts/....py" --hook --runtime codex; if (-not $?) { exit 2 }`; no `${...}` or `\|\|` (PowerShell) |
| Failed start | the tails turn a missing script, a missing interpreter or a crash before the JSON into exit 2, i.e. a block (fail-closed) |
| Matchers | the file guards on `^(Bash\|apply_patch)$`; the D17 gate on `*` and on `UserPromptSubmit` |
| Timeout | every handler sets `timeout` (seconds) |
| Parity | every Claude `PreToolUse`/`UserPromptSubmit` handler with `"onFailure": "block"` has a Codex handler for the same script (`hook_check.py codex`) |

```json
{"type": "command", "timeout": 30, "statusMessage": "Checking template-owned files (D14)...",
 "command": "\"${AI_PYTHON:-python3}\" \"$(git rev-parse --show-toplevel)/scripts/ai/template_guard.py\" --hook --runtime codex || exit 2",
 "commandWindows": "python3 \"$(git rev-parse --show-toplevel)/scripts/ai/template_guard.py\" --hook --runtime codex; if (-not $?) { exit 2 }"}
```

**Trust.** Codex loads the project `.codex/` layer (config, hooks) only for a trusted
project, and runs a project hook only after the user reviewed it with `/hooks` in a
Codex session. Trust is tied to a hash of the hook definition: a template update that
changes `.codex/hooks.json` needs a new review, and an unreviewed hook is skipped
silently. `/doctor` and `/bootstrap` ask the user to confirm that `PreToolUse` and
`UserPromptSubmit` show **Active** in `/hooks`. Because an untrusted project loads no
hooks, `scripts/ai/launch.py` checks D17 itself before it starts either runtime.

**Background server.** Codex 0.172 runs sessions in a shared background server
("Disconnected from this task. Any running work continues."). Hooks run in that server
and see **its** environment, not the environment of the `codex` command that opened the
session. `ALLOW_MNT_SESSION=1 codex` therefore does not reach the D17 hook while a
server is running, and a server started with the variable would carry the allowance into
every later session. Use `ALLOW_MNT_SESSION=1 codex --no-daemon` (accepted on WSL);
`scripts/ai/launch.py codex` adds `--no-daemon` to interactive sessions. The same applies
to `AI_PYTHON`.

**Linked worktrees.** In a linked Git worktree (`.git` is a file) Codex loaded no
project hooks (`/hooks`: Installed 0), while a regular clone of the same branch loaded
all of them — D14/D17 are then inactive in Codex. Run Codex in a regular clone;
`launch.py codex` warns when started in a linked worktree.

**Limits.** Hooks are a policy aid; the hard boundary in Codex is its sandbox
(`launch.py codex --read-only` → `--sandbox read-only`). `sandbox_mode` in
`.codex/agents/*.toml` has no effect and is not generated; a read-only role is
read-only only under that launcher or a read-only parent session. `.claude/settings.json`
deny rules do not apply to Codex. Recovery when a Codex hook blocks everything (for
example `python3` missing): fix `PATH`/the interpreter from a terminal, or disable the
project hooks in `/hooks` for the repair and review them again afterwards.

## Recovery after fail-closed

Fail-closed means: if the hook cannot run, the action is blocked. When the interpreter
is missing, **every** tool call and every prompt is blocked with a message such as
`failed; blocking because onFailure is "block"`. Recover from a terminal, not from
inside the blocked session:

1. Check the interpreter the hooks use: `"${AI_PYTHON:-python3}" --version` (and `node
   --version` for Node hooks) in the same shell that starts `claude`.
2. Fix it: install Python 3 so that `python3` resolves, or point at an existing one
   with `export AI_PYTHON=/path/to/python3` (PowerShell: `$env:AI_PYTHON = 'C:/.../python.exe'`),
   then start `claude` again from that shell in the project root.
3. **Native Windows:** shell-form hooks run in Git Bash; without Git for Windows Claude
   Code falls back to PowerShell, which cannot expand `"${AI_PYTHON:-python3}"`, so all
   gated actions are blocked. Install Git for Windows (Git Bash) and set `AI_PYTHON` to
   the full path of `python.exe`.
4. Emergency only, one session, knowing that every guard (D17 included) is off:
   `claude --settings '{"disableAllHooks": true}'`. Use it to repair the environment,
   then restart normally. Setting it in user settings is not enough, because project
   settings take precedence.

Claude Code reloads edited settings files in a running session, so a fixed
`.claude/settings.json` takes effect without a restart; a fixed `PATH` or `AI_PYTHON`
does not — the hooks inherit the environment of the `claude` process.

## Commands

| Command | Exit |
|---|---|
| `python scripts/ai/hook_check.py settings` | 0 compliant; 1 findings (listed); 2 unreadable settings |
| `python scripts/ai/hook_check.py codex` | 0 compliant with D19 and in parity with the Claude policy hooks; 1 findings; 2 unreadable `.codex/hooks.json` |
| `python scripts/ai/hook_check.py version` | 0 Claude Code ≥ 2.1.295; 1 older (warning); 3 version unknown. Also prints the Codex CLI version (no minimum) |

Sources: https://code.claude.com/docs/en/hooks · https://code.claude.com/docs/en/permissions ·
https://code.claude.com/docs/en/settings · https://learn.chatgpt.com/codex/hooks ·
P08c probe logs (`.implementation/p08c-codex-parity-2026-11-30/probe/` in the template workspace)
