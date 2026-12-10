---
paths:
  - ".claude/settings.json"
  - ".mcp.json"
  - "scripts/setup-wsl.sh"
  - "scripts/detect-env.mjs"
  - "scripts/session-start.sh"
---

<!-- Generated path-scoped rule — do not edit. SOURCE docs/ai/rules/environment.md SHA256 337f7e0badb71f1063c4995363d7bc8171b42d81b4e48c5adb10022de3dc83d0 -->

# Environment specification (source of truth)

Defines the **expected local environment** for a `claude-api-contract` project. `/doctor` checks the live machine against this and proposes fixes.

> Philosophy: detect → report → propose → **fix only after the user confirms**. `/doctor` reads `.ai-runtime/env-detect.json`, never auto-fixes risky things, never pushes to `main`, never prints secrets.

## Scope 1 — System tools

Bash on Linux / macOS / WSL2 Ubuntu — the **tested/recommended** path. Native Windows is **best-effort**: Claude Code runs the Bash tool through **Git Bash** (Git for Windows), so the `.sh` gate scripts execute, but there is no OS-level Bash-tool sandbox and the path is less tested (`docs/decisions/0001-drop-windows-native-shell.md`, superseded by `docs/decisions/0009-allow-best-effort-windows-git-bash.md`). Windows-native **PowerShell/cmd** remain unsupported — they cannot run the bash gates. Prefer WSL2 when you need sandboxing or Docker parity.

| Requirement | Expected | Check |
|---|---|---|
| **Node.js (HARD)** | 20.19+ (22 LTS recommended) on PATH | `node --version`; runs the hook, gate helpers, TypeSpec/Spectral/Prism |
| **npm (HARD)** | bundled with Node; matching the chosen runtime | `npm --version` |
| git | present | `git --version` |
| GitHub CLI | present in the chosen host runtime | `gh --version` |
| **Claude Code CLI** | WSL2/Linux/macOS → `which claude` is `/home/...` or `/usr/...` (never `/mnt/c/...`); native Windows → Windows-native install, Git Bash on PATH | install: `npm i -g @anthropic-ai/claude-code`, or the native Windows installer |
| Codex CLI (OPTIONAL) | when Codex is used: installed in the same environment as the checkout (native Windows or WSL), project hooks trusted with `/hooks` | `codex --version`; `python scripts/ai/hook_check.py codex` |
| Sandbox dependencies (Linux/WSL2) | `bubblewrap` and `socat` when the Claude Code sandbox is used (D20) | `command -v bwrap`, `command -v socat` |
| **oasdiff** | on PATH (breaking-change gate) | `oasdiff --version` |
| Docker (OPTIONAL) | only for containerized Prism / proxy parity | `docker info` |

`.ai-runtime/env-detect.json` is the source of truth for `platform_supported` / `node_supported` / `gh.*`. It is rewritten by `scripts/detect-env.mjs` on every session (SessionStart runs `scripts/session-start.sh`, which also refreshes the shared detector report `.ai-runtime/environment.json` via `python scripts/ai/detector.py --repository . --write`). A legacy `.claude/memory/env-detect.json` is moved to `.ai-runtime/` automatically; two differing copies are reported, never merged. **Never hand-write either file** to skip a blocker.

## Scope 2 — Claude config & access

| Requirement | Expected | Check |
|---|---|---|
| Plugins baseline | `github@claude-plugins-official`, `context7@claude-plugins-official` (committed in `.claude/settings.json` `enabledPlugins`, ADR 0012). `superpowers` and other workflow plugins are personal (user settings), never committed. The pinned `.mcp.json` servers are an alternative to a plugin, never both | `/plugins` compares installed plugins with `enabledPlugins` |
| `GITHUB_PERSONAL_ACCESS_TOKEN` | set (push/PR/release) | `[ -n "$GITHUB_PERSONAL_ACCESS_TOKEN" ]` (never print) |
| `CONTEXT7_API_KEY` | set (doc lookups) | `[ -n "$CONTEXT7_API_KEY" ]` (never print) |
| GitHub auth & repo | authenticated; repo reachable (fine-grained PAT: Contents RW, Metadata RO, Pull requests RW, Workflows RW, Administration RW) | `gh auth status`; `gh repo view <owner>/<repo>` |

## Scope 3 — Project state

| Requirement | Expected | Check |
|---|---|---|
| Skeleton | `spec/`, `examples/`, `docs/decisions/`, `.claude/` exist | `test -d` |
| Config | `CLAUDE.md`, `package.json`, `.spectral.yaml`, `.env.example` | `test -f` |
| Deps | `node_modules/` present | `test -d node_modules` / `npm ci` |
| Contract builds | `spec/` compiles and matches `openapi.yml` | `npm run validate` |

> A brand-new repo before `/bootstrap` legitimately lacks `spec/`/deps — `/doctor` reports these as "not set up yet" (info), not failures.

## Scope 4 — Git hygiene

| Requirement | Expected | Check |
|---|---|---|
| Branch | a feature branch, not `main` | `git branch --show-current` |
| Branch protection | `main` protected (PR + status checks) | `gh api repos/{owner}/{repo}/branches/main/protection` |
| Working tree | clean or only intended changes | `git status -sb` |
| No secrets tracked | `.env` ignored | `git ls-files \| grep -E '(^\|/)\.env$'` (empty = good) |

## Remediation policy

- **Propose-then-apply (after confirm):** `npm ci`, `cp .env.example .env`, create skeleton dirs, `/plugins install`, `nvm install`, install oasdiff, create a feature branch off fresh `main`.
- **Ask explicitly:** writing secrets, force ops, deleting files, enabling branch protection, pushing.
- **Forbidden in `/doctor`:** committing, `git push`, pushing to `main`, printing secrets, editing `spec/`.

## Protection layers (D19, D20)

- **Deny rules are UX protection, not a security boundary.** `permissions.deny` in
  `.claude/settings.json` (`Read(/**/.env)` …) stops Claude's built-in file tools; a
  shell command (`cat`, `node -e "require('fs').readFileSync('.env')"`) is outside
  them, and Codex does not read them at all. Never describe a secret as protected
  because a deny rule exists.
- **The boundary is the OS sandbox.** Claude Code: the Bash/PowerShell sandbox on
  Linux/WSL2 needs `bubblewrap` and `socat`; without them commands run unsandboxed
  unless `sandbox.failIfUnavailable` is set. Docker does not run inside it. The
  contract template keeps it opt-in until its own pilot (Prism mock on localhost,
  oasdiff, TypeSpec; P08c decision, D20); enable it per project in
  `.claude/settings.local.json`. Native
  Windows has no Claude Code sandbox. Codex: `--sandbox read-only|workspace-write`
  (`scripts/ai/launch.py`).
- **Hooks are policy, in both runtimes.** D14/D17 and the protected-file guard run as
  Claude hooks (`.claude/settings.json`) and Codex hooks (`.codex/hooks.json`, active
  only after `/hooks` review); see `docs/ai/hooks.md`.

## P04 runtime transition

Python 3.13+ stdlib tooling and both Claude/Codex launchers are delivered locally. Optional plugins/MCP are not prerequisites for local procedures: gh/Git provide repository operations and official documentation is the library-reference fallback. Do not grant trust or install plugins automatically. Run detector explicitly and check current tools; stale legacy JSON is not operational evidence. The shared detector and exact-candidate runner (`scripts/ai/detector.py`, `scripts/ai/runner.py`) and the CI choice (`scripts/ai/ci_mode.py`) are delivered; the stack `detect-env` probe writes `.ai-runtime/env-detect.json` beside the shared detector report and is not gate evidence by itself. Native Windows uses PowerShell orchestration and explicit C:/Program Files/Git/bin/bash.exe for Bash commands; platform labels above do not establish sandbox isolation.

<!-- END SOURCE docs/ai/rules/environment.md -->
