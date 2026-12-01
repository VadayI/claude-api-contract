"""Static markers for onboarding a foreign project (P10, plan §11.1).

Pure functions over root-relative POSIX paths and bounded file bytes: stack
profiles (Django, frontend, API contract, other ecosystems), the fourteen
inventory zones, execution risks that must never run outside isolation, and
secret detection by path and by narrow content patterns. Nothing here reads the
file system, runs a command or stores a secret value; callers pass content in.
Every fact carries the paths it was derived from, so a reviewer can check it.
"""

from __future__ import annotations

import fnmatch
import json
import posixpath
import re
import tomllib

SOURCES_LIMIT = 20
TEXT_SNIFF = 8192

# Ścieżki z sekretami: nazwa pliku (małe litery) albo dowolny katalog "secrets".
SECRET_NAMES = (".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.kdbx",
                "*.keystore", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", ".npmrc", ".pypirc",
                ".netrc", ".git-credentials", "*.tfstate", "*.tfstate.*", "credentials", "credentials.*",
                "secrets.*", "service-account*.json")
EXAMPLE_SUFFIXES = (".example", ".sample", ".template", ".dist", ".pub")
CONTENT_PATTERNS = {
    "private-key": re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"),
    "aws-access-key": re.compile(rb"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "github-token": re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,})\b"),
    "api-key-sk": re.compile(rb"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}"),
    "slack-token": re.compile(rb"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
}

NPM_AUTO_SCRIPTS = {"preinstall", "install", "postinstall", "prepare", "preprepare", "postprepare",
                    "prepack", "postpack", "prepublish", "dependencies"}
GIT_EXEC_CONFIG = re.compile(r"^(core\.(fsmonitor|hookspath|sshcommand|pager|editor|askpass|gitproxy)"
                             r"|filter\..+\.(clean|smudge|process)|diff\..+\.(textconv|command)"
                             r"|merge\..+\.driver|include\.path|includeif\..+|credential\..*helper"
                             r"|sequence\.editor|gpg\.program|uploadpack\..+|remote\..+\.(uploadpack|receivepack))$")

HEAVY_DIRS = {"node_modules", "venv", ".venv", "env", "__pycache__", ".tox", ".nox", ".mypy_cache",
              ".pytest_cache", ".ruff_cache", ".next", ".nuxt", ".cache", ".gradle", "target",
              "bower_components", ".history", ".idea"}

VENDORED_PARTS = {"static", "staticfiles", "vendor", "vendors", "dist", "build", "migrations",
                  "fixtures", "locale", "node_modules"}
OTHER_ECOSYSTEMS = {"go.mod": "go", "Cargo.toml": "rust", "pom.xml": "java-maven",
                    "build.gradle": "java-gradle", "build.gradle.kts": "java-gradle",
                    "composer.json": "php", "Gemfile": "ruby", "mix.exs": "elixir",
                    "deno.json": "deno", "pubspec.yaml": "dart"}
PY_MANIFESTS = {"requirements.txt", "pyproject.toml", "setup.py", "setup.cfg", "Pipfile"}
PY_LOCKS = {"poetry.lock", "uv.lock", "pdm.lock", "Pipfile.lock"}
NODE_LOCKS = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "npm-shrinkwrap.json")

FRONTEND_DEPS = {
    "framework": ("react", "react-dom", "vue", "@angular/core", "svelte", "next", "nuxt", "solid-js", "preact"),
    "router": ("react-router", "react-router-dom", "@tanstack/react-router", "vue-router", "@angular/router"),
    "state": ("redux", "@reduxjs/toolkit", "zustand", "mobx", "pinia", "vuex", "recoil", "jotai",
              "@tanstack/react-query", "swr"),
    "api_client": ("axios", "ky", "@tanstack/react-query", "swr", "openapi-fetch", "graphql-request",
                   "@apollo/client"),
    "auth": ("next-auth", "@auth0/auth0-react", "oidc-client-ts", "keycloak-js", "firebase"),
    "build": ("vite", "webpack", "rollup", "parcel", "esbuild", "@babel/core", "typescript", "turbo"),
    "tests": ("jest", "vitest", "@playwright/test", "cypress", "@testing-library/react", "mocha"),
}
PY_DEPS = {
    "database": ("psycopg", "psycopg2", "psycopg2-binary", "mysqlclient", "pymysql", "pymssql", "pyodbc",
                 "mssql-django", "django-mssql-backend", "sqlalchemy", "asyncpg", "pymongo", "redis",
                 "django-redis", "cx-oracle", "oracledb"),
    "api_schema": ("djangorestframework", "drf-spectacular", "drf-yasg", "graphene-django", "strawberry-graphql",
                   "django-ninja", "fastapi", "flask", "flask-restful"),
    "auth": ("djangorestframework-simplejwt", "django-allauth", "dj-rest-auth", "django-oauth-toolkit",
             "social-auth-app-django", "django-rest-knox", "authlib", "python-jose", "pyjwt"),
    "integrations": ("requests", "httpx", "aiohttp", "boto3", "zeep", "suds", "paramiko", "stripe",
                     "google-api-python-client", "slack-sdk", "twilio", "sendgrid"),
    "background": ("celery", "django-celery-beat", "django-celery-results", "rq", "django-rq", "dramatiq",
                   "huey", "apscheduler", "django-q", "django-q2"),
}
DJANGO_ZONES = {
    "apps": ("apps.py",), "models": ("models.py", "*/models/__init__.py"), "views": ("views.py", "*/views/*.py"),
    "serializers": ("serializers.py", "*/serializers/*.py"), "forms": ("forms.py",),
    "services": ("services.py", "*/services/*.py"), "selectors": ("selectors.py", "*/selectors/*.py"),
    "tasks": ("tasks.py", "*/tasks/*.py"), "urls": ("urls.py",), "admin": ("admin.py", "*/admin/*.py"),
    "tests": ("tests.py", "test_*.py", "*/tests/*.py"), "management_commands": ("*/management/commands/*.py",),
}
ZONES = ("structure", "stack_entry_points", "dependencies", "config_profiles", "database", "api_schema",
         "auth", "integrations", "background", "deployment", "ci", "tests", "git", "docs_agent_rules")
DOC_ROLES = {
    "readme": ("readme", "readme.*"),
    "project": ("project.md", "brief*.md", "docs/project.md", "docs/brief*"),
    "architecture": ("architecture*", "docs/architecture*", "docs/design*"),
    "handoff": ("handoff*", "docs/handoff*"),
    "backlog": ("todo*", "docs/todo*", "backlog*", "roadmap*", "docs/roadmap*"),
    "lessons": ("lessons*", "docs/lessons*"),
    "worklog": ("worklog*", "docs/worklog*"),
    "notes": ("notes*", "docs/notes*"),
    "changelog": ("changelog*", "history.md"),
}
DOC_DIR_ROLES = {"decisions": ("adr", "adrs", "decisions", "docs/adr", "docs/adrs", "docs/decisions"),
                 "sessions": ("docs/sessions",)}
AGENT_RULE_FILES = ("AGENTS.md", "CLAUDE.md", "CLAUDE.local.md", ".github/copilot-instructions.md",
                    ".windsurfrules", ".cursorrules", "GEMINI.md")


def name_of(path: str) -> str:
    """Return the last component of a root-relative POSIX path."""
    return path.rsplit("/", 1)[-1]


def match_any(path: str, patterns: tuple[str, ...]) -> bool:
    """Match a path's basename (and the whole path) case-insensitively."""
    lower, base = path.lower(), name_of(path).lower()
    return any(fnmatch.fnmatchcase(base, pattern.lower()) or fnmatch.fnmatchcase(lower, pattern.lower())
               for pattern in patterns)


def vendored(path: str) -> bool:
    """Tell whether a path lies in collected/vendored assets or migrations.

    Business rule: Name heuristics (integrations, docs, auth) ignore these
        folders; database facts still use migrations explicitly.
    """
    return bool(VENDORED_PARTS.intersection(part.lower() for part in path.split("/")[:-1]))


def sources(paths) -> dict:
    """Bound a list of evidence paths for the report."""
    ordered = sorted(set(paths))
    return {"sources": ordered[:SOURCES_LIMIT], "count": len(ordered),
            "truncated": len(ordered) > SOURCES_LIMIT}


def is_text(data: bytes) -> bool:
    """Treat content as text when its first bytes contain no NUL."""
    return b"\0" not in data[:TEXT_SNIFF]


def secret_path(path: str) -> str | None:
    """Classify a path that must be treated as secret by name alone.

    Args: path is root-relative.
    Returns: ``"secret-path"``, ``"secret-dir"`` or None; example/template files
        (``*.example``, ``*.sample`` …) and public keys are not secret by name.
    """
    base = name_of(path).lower()
    if base.endswith(EXAMPLE_SUFFIXES):
        return None
    if "secrets" in [part.lower() for part in path.split("/")[:-1]]:
        return "secret-dir"
    return "secret-path" if any(fnmatch.fnmatchcase(base, pattern) for pattern in SECRET_NAMES) else None


def secret_content(data: bytes) -> list[dict]:
    """Find narrow secret patterns in text content without returning matches.

    Args: data is bounded text content.
    Returns: ``[{"code", "line"}]`` (1-based line of the first match per code).
    Business rule: The matched value is never copied into the result.
    """
    findings = []
    for code, pattern in CONTENT_PATTERNS.items():
        match = pattern.search(data)
        if match:
            findings.append({"code": code, "line": data.count(b"\n", 0, match.start()) + 1})
    return findings


def load_json(data: bytes | None) -> dict | None:
    """Parse JSON bytes into a dict, or None when absent or invalid."""
    if not data:
        return None
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def load_toml(data: bytes | None) -> dict | None:
    """Parse TOML bytes into a dict, or None when absent or invalid."""
    if not data:
        return None
    try:
        return tomllib.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None


def requirement_names(data: bytes | None) -> set[str]:
    """Extract normalized distribution names from a requirements-style file.

    Returns: Lower-case names with ``_``/``.`` normalized to ``-``; options,
        URLs and includes are ignored.
    """
    names = set()
    for raw in (data or b"").decode("utf-8", "replace").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "git+", "http:", "https:")):
            continue
        match = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", line)
        if match:
            names.add(re.sub(r"[_.]+", "-", match.group(0).lower()))
    return names


def pyproject_names(document: dict | None) -> set[str]:
    """Extract dependency names from PEP 621 and Poetry sections of pyproject."""
    if not document:
        return set()
    entries = list(document.get("project", {}).get("dependencies", []) or [])
    for group in (document.get("project", {}).get("optional-dependencies", {}) or {}).values():
        entries.extend(group or [])
    poetry = document.get("tool", {}).get("poetry", {})
    entries.extend((poetry.get("dependencies", {}) or {}).keys())
    for group in (poetry.get("group", {}) or {}).values():
        entries.extend((group.get("dependencies", {}) or {}).keys())
    return requirement_names("\n".join(str(item) for item in entries).encode())


def package_names(document: dict | None) -> set[str]:
    """Return dependency names of a package.json (all dependency sections)."""
    names = set()
    for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        section = (document or {}).get(key)
        if isinstance(section, dict):
            names.update(section)
    return names


def npm_lifecycle(document: dict | None) -> list[str]:
    """Return package.json scripts that npm/yarn/pnpm run automatically.

    Business rule: ``pre*``/``post*`` hooks of any script also run implicitly
        when their script runs, so they are listed too.
    """
    scripts = (document or {}).get("scripts")
    if not isinstance(scripts, dict):
        return []
    return sorted(name for name in scripts
                  if name in NPM_AUTO_SCRIPTS or (name.startswith(("pre", "post")) and len(name) > 4))


def django_settings_modules(source: bytes | None) -> list[str]:
    """Read every DJANGO_SETTINGS_MODULE default from Python source text.

    Returns: Dotted module names in order of appearance, without duplicates;
        the source is never executed.
    """
    found = []
    for match in re.finditer(rb"DJANGO_SETTINGS_MODULE['\"]\s*,\s*['\"]([\w.]+)['\"]", source or b""):
        name = match.group(1).decode("ascii")
        if name not in found:
            found.append(name)
    return found


def settings_layout(root: str, module: str | None, paths: set[str]) -> dict:
    """Locate the Django settings for a settings module string.

    Args: root is the directory of manage.py ("" for the project root); module
        is the dotted settings module; paths is the set of known file paths.
    Returns: ``{"module", "layout": "file"|"package"|"NOT_VERIFIED", "path"}``.
    """
    if not module:
        return {"module": None, "layout": "NOT_VERIFIED", "path": None}
    base = posixpath.join(root, *module.split(".")) if root else posixpath.join(*module.split("."))
    if f"{base}.py" in paths:
        parent = posixpath.dirname(base)
        # Moduł typu config.settings.dev wskazuje plik wewnątrz pakietu settings/.
        if posixpath.basename(parent) == "settings" and f"{parent}/__init__.py" in paths:
            return {"module": module, "layout": "package", "path": f"{parent}/"}
        return {"module": module, "layout": "file", "path": f"{base}.py"}
    if f"{base}/__init__.py" in paths:
        return {"module": module, "layout": "package", "path": f"{base}/"}
    return {"module": module, "layout": "NOT_VERIFIED", "path": None}


DATABASE_ENGINE = re.compile(rb"django\.db\.backends\.(\w+)|['\"](mssql|sql_server\.pyodbc|djongo)['\"]")


def database_engines(settings: bytes | None) -> list[str]:
    """Name database engines referenced in Django settings text (no values)."""
    engines = set()
    for match in DATABASE_ENGINE.finditer(settings or b""):
        engines.add((match.group(1) or match.group(2)).decode("ascii"))
    return sorted(engines)


def doc_roles(paths: list[str]) -> dict[str, list[str]]:
    """Map existing documentation files and folders to session-continuity roles.

    Returns: Role → sorted root-relative paths; empty roles are omitted.
    """
    roles: dict[str, set[str]] = {}
    dirs = {posixpath.dirname(path) for path in paths}
    for path in paths:
        lower = path.lower()
        if not lower.endswith((".md", ".markdown", ".txt", ".rst", ".adoc")) and "readme" not in lower:
            continue
        for role, patterns in DOC_ROLES.items():
            if any(fnmatch.fnmatchcase(lower, pattern) for pattern in patterns):
                roles.setdefault(role, set()).add(path)
    for role, folders in DOC_DIR_ROLES.items():
        for folder in sorted(dirs):
            if folder.lower() in folders or folder.lower().endswith(tuple(f"/{name}" for name in folders)):
                roles.setdefault(role, set()).add(f"{folder}/")
    return {role: sorted(found) for role, found in sorted(roles.items())}


def git_risks(config_names: list[str], hooks: list[str]) -> list[dict]:
    """Classify executable settings in the target's own Git configuration.

    Returns: Findings with names only; the configured commands are not read.
    """
    findings = []
    executable = sorted(name for name in config_names if GIT_EXEC_CONFIG.match(name))
    if executable:
        findings.append({"class": "git", "kind": "git-config-exec", "path": ".git/config",
                         "detail": {"keys": executable}})
    if hooks:
        findings.append({"class": "git", "kind": "git-hooks", "path": ".git/hooks/", "detail": {"hooks": hooks}})
    return findings
