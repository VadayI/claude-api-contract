---
model: haiku
description: "[claude-api-contract] Manage the plugin baseline (install/verify enabled plugins)."
---

Manage the committed plugin baseline (@.claude/rules/environment.md Scope 2).

## Log
```bash
node scripts/log-cmd.mjs /plugins "$ARGUMENTS"
```

## Steps
1. Compare installed plugins vs `.claude/settings.json` `enabledPlugins` (ADR 0012): `github@claude-plugins-official`, `context7@claude-plugins-official`. Personal plugins (`superpowers` and similar) belong to user settings and are reported as personal, not missing.
2. Report missing/extra. Propose `/plugin install ...` for missing ones; apply only after the user confirms.
3. Note: do NOT enable both a plugin and the `.mcp.json` fallback for the same MCP (github/context7). The fallback servers are pinned (`github-mcp-server:v2.3.0`, `@upstash/context7-mcp@4.9.8`); context7 reads `CONTEXT7_API_KEY` from the environment.
