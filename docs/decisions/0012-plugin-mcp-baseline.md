# ADR 0012 — Plugin and MCP baseline (D24)

**Status:** accepted · **Date:** 2026-12-10 (P12 W1, plan v2) · **Changes:** ADR 0011 (the family-core plugin is no longer part of the baseline; ADR 0011 stays as history)

## Context

ADR 0011 planned a `family-core` plugin from a separate marketplace. The family took a different route: the shared core is vendored into every repository (`template-core`, `scripts/ai/`, ADR core 0001) and works without any plugin. The texts still described the old baseline: `rules/environment.md` Scope 2 listed `superpowers`, `family-core` and `extraKnownMarketplaces`; `/plugins` listed `engineering@knowledge-work-plugins`; `.claude/settings.json` had no `enabledPlugins` at all, while the `.mcp.json` note referred to it. The MCP servers in `.mcp.json` had no version pins, and context7 received its key as a command-line argument.

The family decision D24 (implementation plan §21.1, variant B) sets one plugin and MCP policy for all three templates.

## Decision

1. **Committed baseline:** `github@claude-plugins-official` and `context7@claude-plugins-official` in `.claude/settings.json` `enabledPlugins`. The contract has no browser E2E, so `playwright` is not part of its baseline (Django and React decide it in their own ADRs).
2. **Personal plugins:** `superpowers` and other workflow plugins belong to user settings. They are never committed, and `/plugins` reports them as personal, not as missing.
3. **`.mcp.json` is a pinned fallback, never enabled together with the plugin for the same MCP:** `ghcr.io/github/github-mcp-server:v2.3.0`, `@upstash/context7-mcp@4.9.8`. Pins move only with a template release (reviewed diff).
4. **Secrets through the environment:** `GITHUB_PERSONAL_ACCESS_TOKEN` and `CONTEXT7_API_KEY` come from the environment (`.env`, gitignored). Context7 reads `CONTEXT7_API_KEY` from env, so the key is no longer a command-line argument (it would be visible in process listings and logs). The Codex example `template-core/templates/ai/mcp/codex.optional.toml` already follows this rule.
5. **Local plugin-independent core:** every gate, workflow and role works without any plugin (GP §13.3). The plugins add MCP tools only.

## Consequences

- **+** One baseline in three repositories; texts, settings and `.mcp.json` agree.
- **+** Reproducible MCP servers; no key in process arguments.
- **−** Pins age; they are refreshed with template releases (`/plugins` shows the pinned versions).
- **NOT_VERIFIED:** a fresh derived project shows the D24 baseline in `/plugin`, and context7 starts with the key from `env` — manual acceptance W1 (e).
