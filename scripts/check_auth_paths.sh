#!/usr/bin/env bash
# scripts/check_auth_paths.sh
#
# GATE (part of check_ready.sh, step 5): auth endpoint presence in openapi.yml,
# scaled to the declared auth profile (Q01b, P11 Q4).
#
#   user-auth  — /api/v1/auth/login, /api/v1/auth/refresh, /api/v1/auth/token required.
#   admin-only — no end-user auth endpoints are required (Django admin only).
#
# Source of the profile: docs/project-state/project.json `features` (contains
# "auth" → user-auth, otherwise admin-only); without project.json, the
# `**User auth:**` line of docs/PROJECT.md or PROJECT.md. An undeclared profile
# keeps the strict user-auth requirement (fail closed).
#
# Prints [ready] lines; exit status = number of failed checks (0 = pass).
# Usage: bash scripts/check_auth_paths.sh   (from any directory inside the repo)
set -uo pipefail

SCRIPTS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${CHECK_READY_ROOT:-$(cd "$SCRIPTS/.." && pwd)}"
cd "$ROOT" || exit 1

FAILS=0
ok()   { echo "[ready] OK: $*"; }
fail() { echo "[ready] FAIL: $*"; FAILS=$((FAILS + 1)); }
warn() { echo "[ready] WARN: $*"; }

# Profil auth: project.json (features) ma pierwszeństwo; bez niego PROJECT.md.
AI_PY="${AI_PYTHON:-python}"
PROFILE=""
SOURCE=""
if PROJECT_JSON="$("$AI_PY" "$SCRIPTS/ai/project_state.py" --root . --resolve project.json 2>/dev/null)" \
    && [[ -f "$PROJECT_JSON" ]]; then
  if PROFILE="$("$AI_PY" -c 'import json, sys
document = json.load(open(sys.argv[1], encoding="utf-8"))
features = document.get("features")
if not isinstance(features, list):
    raise SystemExit(2)
print("user-auth" if "auth" in features else "admin-only")' "$PROJECT_JSON" 2>/dev/null)"; then
    SOURCE="$PROJECT_JSON features"
  else
    PROFILE=""
    warn "cannot read features from $PROJECT_JSON; falling back to PROJECT.md."
  fi
fi
if [[ -z "$PROFILE" ]]; then
  for doc in docs/PROJECT.md PROJECT.md; do
    if [[ -f "$doc" ]]; then
      value="$(grep -oE '\*\*User auth:\*\*[[:space:]]*(user-auth|admin-only)' "$doc" | head -n 1 | grep -oE '(user-auth|admin-only)$' || true)"
      if [[ -n "$value" ]]; then
        PROFILE="$value"
        SOURCE="$doc User auth"
      fi
      break
    fi
  done
fi
if [[ -z "$PROFILE" ]]; then
  PROFILE="user-auth"
  SOURCE="undeclared"
  warn "auth profile not declared (project.json features or PROJECT.md 'User auth:'); requiring user-auth endpoints."
fi
echo "[ready] auth profile: $PROFILE ($SOURCE)"

if [[ ! -f openapi.yml ]]; then
  fail "openapi.yml missing — auth path check skipped."
  exit "$FAILS"
fi
if [[ "$PROFILE" == "admin-only" ]]; then
  ok "admin-only profile: no end-user auth endpoints required (docs/ai/rules/auth-contract.md)."
  exit 0
fi
for path in "/api/v1/auth/login" "/api/v1/auth/refresh" "/api/v1/auth/token"; do
  if grep -qE "^\s+${path}\s*:" openapi.yml; then
    ok "auth path $path found."
  else
    fail "auth path $path missing from openapi.yml. The mock cannot issue tokens without it. Fix spec/auth.tsp and recompile."
  fi
done
exit "$FAILS"
