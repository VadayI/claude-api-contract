"""Read-only inventory of a foreign project (P10, plan §11.1).

Collects the committed revision (through the hardened Git access of
``onboarding_git``), the work-tree differences and untracked files, or, without
Git, a filesystem walk. From that snapshot it derives stack profiles, the
fourteen inventory zones, execution risks (lifecycle scripts, agent/IDE/Git
hooks) and secret findings. Nothing in the target is executed or written:
contents are read as bounded bytes, ignored files are named but never opened,
matched secret values never leave this module, and an unverifiable fact is
reported as NOT_VERIFIED instead of being guessed.
"""

from __future__ import annotations

import os
from pathlib import Path
import posixpath
import re
import stat

import onboarding_git as og
import onboarding_markers as mk
import workdir

SCHEMA_VERSION = 1
LIMITS = {"max_files": 50000, "max_read_bytes": 1 << 20, "max_scan_bytes": 64 << 20}
AUTH_SETTING = re.compile(rb"\b(AUTH_USER_MODEL|AUTHENTICATION_BACKENDS|DEFAULT_AUTHENTICATION_CLASSES|"
                          rb"DEFAULT_PERMISSION_CLASSES|LOGIN_URL|SIMPLE_JWT|OAUTH2_PROVIDER)\b")
AUTH_CLASS = re.compile(rb"\b((?:rest_framework|rest_framework_simplejwt|oauth2_provider|knox|allauth)"
                        rb"(?:\.\w+)*\.\w*(?:Authentication|Backend))\b")


class Snapshot:
    """Files of the target as seen by the inventory, with bounded reads.

    ``items`` maps root-relative POSIX paths to dicts with ``origin``
    (revision, worktree, filesystem), ``kind`` (file, symlink, submodule,
    special), ``size`` and ``tracked``; revision items also carry ``oid``.
    """

    def __init__(self, target: Path, limits: dict):
        self.target = Path(target)
        self.limits = limits
        self.items: dict[str, dict] = {}
        self.ignored: list[str] = []
        self.changes = {"modified": [], "deleted": [], "type_changed": []}
        self.limitations: list[str] = []
        self.pruned: set[str] = set()
        self.reader: og.BlobReader | None = None
        self.scanned = 0

    def paths(self) -> list[str]:
        """Return detection-relevant paths, skipping vendored/heavy directories."""
        return sorted(path for path in self.items
                      if not mk.HEAVY_DIRS.intersection(path.split("/")[:-1]))

    def read(self, path: str, limit: int | None = None) -> bytes | None:
        """Read bounded bytes of a regular file item, or None when unavailable.

        Side effects: Reads a blob through the batch reader or a regular work-tree
            file without following links; never opens ignored files.
        """
        item = self.items.get(path)
        if not item or item["kind"] != "file":
            return None
        limit = self.limits["max_read_bytes"] if limit is None else limit
        try:
            if item["origin"] == "revision":
                data = self.reader.read(item["oid"]) if self.reader else None
                return None if data is None else data[:limit]
            return og.read_regular(self.target / path, limit)
        except (OSError, og.GitUnavailable):
            return None


def kind_of(info: os.stat_result) -> str:
    """Classify an lstat result as file, symlink or special (FIFO, socket, device)."""
    if stat.S_ISREG(info.st_mode):
        return "file"
    if stat.S_ISLNK(info.st_mode):
        return "symlink"
    return "special"


def add_worktree(snapshot: Snapshot, path: str, origin: str, tracked: bool | None) -> None:
    """Record one work-tree or filesystem entry from its lstat metadata."""
    try:
        info = (snapshot.target / path).lstat()
    except OSError:
        return
    kind = kind_of(info)
    item = {"origin": origin, "kind": kind, "size": info.st_size if kind == "file" else None,
            "tracked": tracked}
    if kind == "file" and info.st_nlink > 1:
        item["hardlink"] = True
    if kind == "symlink":
        try:
            item["link"] = os.readlink(snapshot.target / path)
        except OSError:
            item["link"] = None
    snapshot.items[path] = item


def walk(snapshot: Snapshot) -> None:
    """Collect files by a filesystem walk that never follows links.

    Side effects: Lists directories; ``.git`` and heavy vendored directories are
        pruned and named in ``snapshot.pruned``.
    """
    root = snapshot.target
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        relative = Path(current).relative_to(root).as_posix()
        prefix = "" if relative == "." else f"{relative}/"
        kept = []
        for name in sorted(dirs):
            if name == ".git" or name in mk.HEAVY_DIRS:
                snapshot.pruned.add(prefix + name + "/")
            elif (Path(current) / name).is_symlink():
                files.append(name)
            else:
                kept.append(name)
        dirs[:] = kept
        for name in sorted(files):
            if len(snapshot.items) >= snapshot.limits["max_files"]:
                snapshot.limitations.append("file limit reached: inventory is partial")
                return
            add_worktree(snapshot, prefix + name, "filesystem", None)


def collect(target: Path, repository: dict, limits: dict) -> Snapshot:
    """Build the snapshot from Git (revision + work tree) or the filesystem.

    Args: target is the project root; repository is ``onboarding_git.repository``;
        limits bounds counts and reads.
    Returns: A snapshot whose ``reader`` must be opened by the caller for
        revision reads (see :func:`inventory`).
    Side effects: Read-only Git queries and work-tree ``lstat`` calls.
    """
    snapshot = Snapshot(target, limits)
    if repository["status"] != "AVAILABLE":
        if repository["status"] == "NOT_VERIFIED":
            snapshot.limitations.append(f"git NOT_VERIFIED: {repository.get('reason', '')}")
        walk(snapshot)
        return snapshot
    try:
        if repository.get("head"):
            entries = og.tree(target, repository["head"])
            for entry in entries[: limits["max_files"]]:
                kind = {og.MODE_SYMLINK: "symlink", og.MODE_SUBMODULE: "submodule"}.get(entry["mode"], "file")
                snapshot.items[entry["path"]] = {"origin": "revision", "kind": kind, "size": entry["size"],
                                                 "oid": entry["oid"], "tracked": True}
            if len(entries) > limits["max_files"]:
                snapshot.limitations.append("file limit reached: inventory is partial")
            snapshot.changes = og.worktree_changes(target, entries, repository["object_format"])
        else:
            for path in og.split_z(og.run(target, "ls-files", "-z", "--cached")):
                add_worktree(snapshot, path, "worktree", True)
        for path in og.untracked(target)[: limits["max_files"]]:
            add_worktree(snapshot, path, "worktree", False)
        snapshot.ignored, truncated = og.ignored(target)
        if truncated:
            snapshot.limitations.append("ignored entries truncated")
    except og.GitUnavailable as error:
        snapshot.limitations.append(f"git query failed: {error}")
    return snapshot


def link_target(snapshot: Snapshot, path: str) -> str | None:
    """Return a symlink's stored target (revision blob or work-tree readlink)."""
    item = snapshot.items[path]
    if item["origin"] == "revision" and snapshot.reader:
        try:
            data = snapshot.reader.read(item["oid"])
        except og.GitUnavailable:
            return None
        return None if data is None else data.decode("utf-8", "replace")
    return item.get("link")


def outside(path: str, link: str | None) -> bool:
    """Tell whether a symlink target escapes the project root (or is unknown)."""
    if link is None:
        return True
    if link.startswith(("/", "\\")) or (len(link) > 1 and link[1] == ":"):
        return True
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), link.replace("\\", "/")))
    return resolved == ".." or resolved.startswith("../")


def structure_risks(snapshot: Snapshot) -> dict:
    """List symlinks, submodules, special files and hard links of the snapshot."""
    links, special, hardlinks, submodules = [], [], [], []
    for path, item in sorted(snapshot.items.items()):
        if item["kind"] == "symlink":
            link = link_target(snapshot, path)
            links.append({"path": path, "tracked": bool(item["tracked"]), "target": (link or "")[:200],
                          "outside": outside(path, link)})
        elif item["kind"] == "special":
            special.append(path)
        elif item["kind"] == "submodule":
            submodules.append(path)
        elif item.get("hardlink"):
            hardlinks.append(path)
    return {"symlinks": links, "special_files": special, "hardlinks": hardlinks, "submodules": submodules}


def secrets(snapshot: Snapshot) -> dict:
    """Find secret paths and narrow secret content patterns (values never kept).

    Returns: ``{"findings": [...], "not_scanned": {...}, "content_scan": ...}``.
    Side effects: Reads text files up to the per-file and total byte limits;
        ignored files are judged by name only.
    """
    findings, skipped = [], {"binary": 0, "too_large": 0, "budget": 0}
    for path, item in sorted(snapshot.items.items()):
        if item["kind"] != "file":
            continue
        tracked = bool(item["tracked"])
        code = mk.secret_path(path)
        if code:
            findings.append({"path": path, "kind": "path", "code": code, "tracked": tracked})
        findings.extend(_scan(snapshot, path, item, tracked, False, skipped))
    for path in snapshot.changes["modified"]:
        item = snapshot.items.get(path)
        if item and item["kind"] == "file" and item["origin"] == "revision":
            # Zmieniony plik: skanuj także jego wersję z drzewa roboczego.
            findings.extend(_scan(snapshot, path, item, True, True, skipped))
    for name in snapshot.ignored:
        if not name.endswith("/") and mk.secret_path(name):
            findings.append({"path": name, "kind": "path", "code": mk.secret_path(name), "tracked": False,
                             "ignored": True})
    unique = {(f["path"], f["kind"], f["code"], f.get("origin", "")): f for f in findings}
    return {"findings": list(unique.values()), "not_scanned": skipped,
            "content_scan": "patterns only; absence of findings does not prove absence of secrets"}


def _scan(snapshot: Snapshot, path: str, item: dict, tracked: bool, from_worktree: bool,
          skipped: dict) -> list[dict]:
    """Scan one file's bounded content for secret patterns (helper of secrets).

    Args: from_worktree selects the work-tree bytes of a tracked file instead of
        the revision blob.
    Returns: Content findings (code and line only).
    """
    limit = snapshot.limits["max_read_bytes"]
    if not from_worktree and item.get("size") is not None and item["size"] > limit:
        skipped["too_large"] += 1
        return []
    if snapshot.scanned >= snapshot.limits["max_scan_bytes"]:
        skipped["budget"] += 1
        return []
    try:
        data = (og.read_regular(snapshot.target / path, limit + 1) if from_worktree
                else snapshot.read(path, limit + 1))
    except OSError:
        return []
    if data is None:
        return []
    if len(data) > limit:
        skipped["too_large"] += 1
        return []
    snapshot.scanned += len(data)
    if not mk.is_text(data):
        skipped["binary"] += 1
        return []
    origin = "worktree" if from_worktree or item["origin"] != "revision" else "revision"
    return [{"path": path, "kind": "content", "code": hit["code"], "line": hit["line"], "tracked": tracked,
             "origin": origin} for hit in mk.secret_content(data)]


def execution_risks(snapshot: Snapshot, repository: dict) -> list[dict]:
    """List everything that would execute code if a tool touched the project.

    Covers package-manager lifecycle, Python startup/build hooks, task runners,
    containers, Git attribute drivers and the target's own Git config/hooks,
    agent configuration (Claude, Codex, MCP, Cursor) and IDE/devcontainer tasks.
    Nothing is executed; each finding names its source path.
    """
    found: dict[tuple[str, str], dict] = {}

    def add(path: str, cls: str, kind: str, detail: dict | None = None) -> None:
        record = {"class": cls, "kind": kind, "path": path}
        if detail:
            record["detail"] = {key: value for key, value in detail.items() if value is not None}
        found.setdefault((path, kind), record)

    for path in snapshot.paths():
        base, lower = mk.name_of(path), path.lower()
        top = path.split("/", 1)[0]
        if base == "package.json":
            scripts = mk.npm_lifecycle(mk.load_json(snapshot.read(path)))
            if scripts:
                add(path, "lifecycle", "npm-lifecycle", {"scripts": scripts})
        elif base in (".yarnrc.yml", ".yarnrc"):
            data = snapshot.read(path) or b""
            add(path, "lifecycle", "yarn-path" if b"yarnPath" in data else "package-manager-config")
        elif base == ".npmrc":
            add(path, "lifecycle", "package-manager-config")
        elif base == ".pnpmfile.cjs":
            add(path, "lifecycle", "pnpm-hook")
        elif base == "setup.py":
            add(path, "lifecycle", "python-setup")
        elif base == "pyproject.toml":
            system = (mk.load_toml(snapshot.read(path)) or {}).get("build-system", {})
            if system:
                add(path, "lifecycle", "python-build-backend",
                    {"backend": system.get("build-backend"), "in_tree": bool(system.get("backend-path"))})
        elif base == "conftest.py":
            add(path, "lifecycle", "pytest-conftest")
        elif base in ("sitecustomize.py", "usercustomize.py") or lower.endswith(".pth"):
            add(path, "lifecycle", "python-startup")
        elif base in ("tox.ini", "noxfile.py"):
            add(path, "lifecycle", base.split(".")[0])
        elif base in ("Makefile", "makefile", "GNUmakefile", "justfile", "Justfile", "Taskfile.yml",
                      "Taskfile.yaml", "Procfile"):
            add(path, "lifecycle", "task-runner", {"file": base})
        elif base.startswith("Dockerfile") or lower.endswith(".dockerfile"):
            add(path, "container", "dockerfile")
        elif mk.match_any(path, ("docker-compose*.yml", "docker-compose*.yaml", "compose.yml", "compose.yaml",
                                 "compose.*.yml", "compose.*.yaml")):
            add(path, "container", "compose")
        elif base == ".gitattributes":
            drivers = sorted({token for token in (snapshot.read(path) or b"").decode("utf-8", "replace").split()
                              if token.startswith(("filter=", "diff=", "merge="))})
            if drivers:
                add(path, "git", "git-attribute-driver", {"drivers": drivers})
        elif base == ".pre-commit-config.yaml" or base in ("lefthook.yml", ".lefthook.yml"):
            add(path, "git", "git-hook-manager", {"tool": base})
        elif top == ".husky":
            add(".husky/", "git", "git-hook-manager", {"tool": "husky"})
        elif top == ".claude":
            data = snapshot.read(path) if base.startswith("settings") else None
            add(path if data is not None else ".claude/", "agent", "agent-claude",
                {"hooks": b'"hooks"' in data} if data is not None else None)
        elif base == ".mcp.json":
            servers = (mk.load_json(snapshot.read(path)) or {}).get("mcpServers", {})
            add(path, "agent", "agent-mcp", {"servers": sorted(servers)} if isinstance(servers, dict) else None)
        elif top == ".codex":
            add(path if base in ("hooks.json", "config.toml") else ".codex/", "agent", "agent-codex")
        elif top in (".agents", ".cursor"):
            add(f"{top}/", "agent", f"agent-{top[1:]}")
        elif lower == ".vscode/tasks.json":
            data = snapshot.read(path) or b""
            add(path, "ide", "ide-tasks", {"run_on_folder_open": b"folderOpen" in data})
        elif top == ".devcontainer":
            add(".devcontainer/", "ide", "devcontainer")
        elif base == ".envrc":
            add(path, "ide", "direnv")
    risks = list(found.values())
    if repository.get("status") == "AVAILABLE":
        try:
            risks.extend(mk.git_risks(og.config_names(snapshot.target), og.hook_files(snapshot.target)))
        except og.GitUnavailable as error:
            snapshot.limitations.append(f"git config not inspected: {error}")
    return sorted(risks, key=lambda risk: (risk["class"], risk["path"], risk["kind"]))


def python_deps(snapshot: Snapshot) -> set[str]:
    """Union of Python dependency names from requirements, pyproject and Pipfile."""
    names: set[str] = set()
    for path in snapshot.paths():
        base = mk.name_of(path)
        if mk.match_any(path, ("requirements*.txt", "requirements/*.txt")):
            names |= mk.requirement_names(snapshot.read(path))
        elif base == "pyproject.toml":
            names |= mk.pyproject_names(mk.load_toml(snapshot.read(path)))
        elif base == "Pipfile":
            document = mk.load_toml(snapshot.read(path)) or {}
            for section in ("packages", "dev-packages"):
                names |= mk.requirement_names("\n".join(document.get(section, {})).encode())
    return names


def django_settings(snapshot: Snapshot, root: str, manage: bytes, known: set[str]) -> dict:
    """Resolve Django settings from manage.py and its sibling entry points.

    Args: root is the directory of manage.py; manage is its content; known is
        the set of snapshot paths.
    Returns: ``{"module", "layout", "path", "declared", "unresolved"}`` where
        declared lists every default module found in manage/wsgi/asgi/celery
        and unresolved those without a matching file (an adaptation note).
    """
    declared = mk.django_settings_modules(manage)
    for path in sorted(known):
        if posixpath.dirname(posixpath.dirname(path)) == root and mk.name_of(path) in ("wsgi.py", "asgi.py", "celery.py"):
            for module in mk.django_settings_modules(snapshot.read(path)):
                if module not in declared:
                    declared.append(module)
    layouts = [mk.settings_layout(root, module, known) for module in declared]
    resolved = next((layout for layout in layouts if layout["path"]), None)
    result = dict(resolved or {"module": declared[0] if declared else None, "layout": "NOT_VERIFIED", "path": None})
    result["declared"] = declared
    result["unresolved"] = [layout["module"] for layout in layouts if not layout["path"]]
    return result


def profiles(snapshot: Snapshot, py_names: set[str]) -> list[dict]:
    """Detect stack profiles (Django, Node/frontend, contract, other, Python).

    Returns: Profiles with ``id``, ``root``, ``family`` (django, react,
        contract or None) and evidence paths; empty when the stack is unknown.
    Business rule: No command is ever attached to a profile; an unfamiliar
        stack yields facts only.
    """
    paths = snapshot.paths()
    known = set(paths)
    result = []
    for path in paths:
        base, root = mk.name_of(path), posixpath.dirname(path)
        if base == "manage.py":
            data = snapshot.read(path) or b""
            if b"django" in data.lower():
                result.append({"id": "django", "root": root or ".", "family": "django",
                               "evidence": [path], "settings": django_settings(snapshot, root, data, known)})
        elif base == "package.json":
            names = mk.package_names(mk.load_json(snapshot.read(path)))
            frameworks = sorted(names.intersection(mk.FRONTEND_DEPS["framework"]))
            family = "react" if {"react", "react-dom"} & names else "none"
            result.append({"id": "node", "root": root or ".", "family": family, "evidence": [path],
                           "frameworks": frameworks,
                           "lock": next((lock for lock in mk.NODE_LOCKS if posixpath.join(root, lock) in known), None)})
        elif base in mk.OTHER_ECOSYSTEMS:
            result.append({"id": mk.OTHER_ECOSYSTEMS[base], "root": root or ".", "family": "none", "evidence": [path]})
    contract = [p for p in paths if p.endswith(".tsp") or mk.match_any(p, ("tspconfig.yaml", "openapi*.y*ml",
                                                                         "openapi*.json", "swagger*.y*ml",
                                                                         "swagger*.json"))]
    if contract:
        result.append({"id": "api-contract", "root": ".", "family": "contract", **mk.sources(contract)})
    has_python = any(mk.name_of(p) in mk.PY_MANIFESTS or mk.match_any(p, ("requirements*.txt",)) for p in paths)
    if has_python and not any(profile["id"] == "django" for profile in result):
        result.append({"id": "python", "root": ".", "family": "none",
                       "evidence": sorted(p for p in paths if mk.name_of(p) in mk.PY_MANIFESTS)[:mk.SOURCES_LIMIT]})
    if "django" in py_names and not any(profile["id"] == "django" for profile in result):
        result.append({"id": "django", "root": ".", "family": "django", "evidence": [],
                       "settings": {"module": None, "layout": "NOT_VERIFIED", "path": None,
                                    "declared": [], "unresolved": []}})
    return result


def zone(found, facts: dict | None = None, absent_status: str = "ABSENT") -> dict:
    """Build one inventory zone record from evidence paths and extra facts."""
    record = {"status": "FOUND" if found else absent_status, **mk.sources(found)}
    if facts:
        record["facts"] = facts
    return record


def zones(snapshot: Snapshot, found_profiles: list[dict], py_names: set[str], repository: dict) -> dict:
    """Derive the fourteen inventory zones of plan §11.1 from the snapshot.

    Returns: Zone id → ``{"status", "sources", "count", "truncated", "facts"?}``.
        Static evidence never proves runtime behaviour; reachability of
        databases and integrations is always NOT_VERIFIED.
    """
    paths = snapshot.paths()
    node = set()
    for profile in found_profiles:
        if profile["id"] == "node":
            node |= mk.package_names(mk.load_json(snapshot.read(profile["evidence"][0])))

    def pick(*patterns: str) -> list[str]:
        return [path for path in paths if not mk.vendored(path) and mk.match_any(path, patterns)]

    def deps(group: str) -> list[str]:
        return sorted(py_names.intersection(mk.PY_DEPS.get(group, ())) | node.intersection(mk.FRONTEND_DEPS.get(group, ())))

    top: dict[str, int] = {}
    for path in snapshot.items:
        head = path.split("/", 1)[0] + ("/" if "/" in path else "")
        top[head] = top.get(head, 0) + 1
    settings_paths = [p["settings"]["path"] for p in found_profiles if p["id"] == "django" and p["settings"]["path"]]
    settings_text = b"".join(snapshot.read(path) or b"" for path in settings_paths if not path.endswith("/"))
    for path in settings_paths:
        if path.endswith("/"):
            settings_text += b"".join(snapshot.read(p) or b"" for p in paths if p.startswith(path) and p.endswith(".py"))
    manifests = []
    for path in paths:
        base, root = mk.name_of(path), posixpath.dirname(path)
        if base in mk.PY_MANIFESTS or mk.match_any(path, ("requirements*.txt",)):
            lock = next((lock for lock in mk.PY_LOCKS if posixpath.join(root, lock) in snapshot.items), None)
            manifests.append({"path": path, "lock": lock})
        elif base == "package.json":
            lock = next((lock for lock in mk.NODE_LOCKS if posixpath.join(root, lock) in snapshot.items), None)
            manifests.append({"path": path, "lock": lock})
    engines = mk.database_engines(settings_text)
    auth_settings = sorted({m.decode() for m in AUTH_SETTING.findall(settings_text)})
    migrations = [path for path in paths if mk.match_any(path, ("*/migrations/0*.py",))]
    tests = pick("test_*.py", "*_test.py", "tests.py", "*.test.ts", "*.test.tsx", "*.test.js", "*.test.jsx",
                 "*.spec.ts", "*.spec.tsx", "*.spec.js", "pytest.ini", "conftest.py", "jest.config.*",
                 "vitest.config.*", "playwright.config.*", "cypress.config.*")
    django_files = {}
    if any(profile["id"] == "django" for profile in found_profiles):
        django_files = {name: mk.sources(pick(*patterns)) for name, patterns in mk.DJANGO_ZONES.items()}
        django_files["migrations"] = mk.sources(migrations)
    frontend = {} if not node else {
        "router": sorted(node.intersection(mk.FRONTEND_DEPS["router"])) + pick("*/router*", "*/routes*")[:5],
        "features": sorted({p.split("/features/")[0] + "/features/" for p in paths if "/features/" in f"/{p}"}),
        "state": sorted(node.intersection(mk.FRONTEND_DEPS["state"])) + pick("*/store/*", "*/stores/*")[:5],
        "api_client": sorted(node.intersection(mk.FRONTEND_DEPS["api_client"])) + pick("*/api/*.ts", "*/api/*.js")[:5],
        "build": pick("vite.config.*", "webpack.config.*", "rollup.config.*", "babel.config.*", ".babelrc",
                      "tsconfig.json"),
    }
    result = {
        "structure": zone(sorted(top), {"top_level": dict(sorted(top.items())),
                                                     "pruned": sorted(snapshot.pruned)}),
        "stack_entry_points": zone(pick("manage.py", "wsgi.py", "asgi.py", "main.py", "app.py", "server.js",
                                        "src/main.*", "src/index.*", "index.html"),
                                   {"profiles": [p["id"] for p in found_profiles], "django": django_files,
                                    "frontend": frontend}),
        "dependencies": zone([m["path"] for m in manifests], {"manifests": manifests}),
        "config_profiles": zone(settings_paths + pick("*.env.example", ".env.example", ".env.*.example", "config/*",
                                                      "docker-compose.*.yml", "*.ini", "settings/*.py"),
                                {"django_settings": [p["settings"] for p in found_profiles if p["id"] == "django"]}),
        "database": zone(pick("alembic.ini", "schema.prisma") + migrations + (settings_paths if engines else []),
                         {"engines": engines, "client_libraries": deps("database"), "reachability": "NOT_VERIFIED"}),
        "api_schema": zone(pick("serializers.py", "*/serializers/*.py", "openapi*.y*ml", "openapi*.json",
                                "swagger*.*", "schema.graphql", "*.tsp"), {"libraries": deps("api_schema")}),
        "auth": zone(pick("*/auth/*", "*/accounts/*", "*/authentication/*", "*/permissions.py") +
                     (settings_paths if auth_settings else []),
                     {"libraries": deps("auth"), "settings": auth_settings,
                      "classes": sorted({m.decode() for m in AUTH_CLASS.findall(settings_text)})}),
        "integrations": zone(pick("*integration*", "*client*.py", "*sync*", "*webhook*", "*erp*", "*connector*",
                                  "*gateway*"), {"libraries": deps("integrations"), "reachability": "NOT_VERIFIED"}),
        "background": zone(pick("celery.py", "tasks.py", "*/tasks/*.py", "*/management/commands/*.py", "crontab*",
                                "*.cron"), {"libraries": deps("background")}),
        "deployment": zone(pick("Dockerfile*", "*.dockerfile", "docker-compose*.y*ml", "compose*.y*ml", "Procfile",
                                "Chart.yaml", "kustomization.yaml", "nginx*.conf", "fly.toml", "render.yaml",
                                "vercel.json", "netlify.toml", "*.tf", "gunicorn*.py", "uwsgi*.ini",
                                "supervisord*.conf", "*.service", "deploy*.sh", "ansible*")),
        "ci": zone(pick(".github/workflows/*.yml", ".github/workflows/*.yaml", ".gitlab-ci.yml", "azure-pipelines.yml",
                        "jenkinsfile", ".circleci/config.yml", "bitbucket-pipelines.yml", ".travis.yml", ".drone.yml")),
        "tests": zone(tests, {"test_files": len([t for t in tests if not mk.match_any(t, ("*.ini", "*config.*"))])}),
        "git": zone([".git/"] if repository["status"] == "AVAILABLE" else [],
                    {"status": repository["status"], **{key: len(value) for key, value in snapshot.changes.items()},
                     "untracked": sum(1 for item in snapshot.items.values() if item["tracked"] is False)},
                    absent_status="NOT_VERIFIED" if repository["status"] == "NOT_VERIFIED" else "ABSENT"),
        "docs_agent_rules": zone([p for p in paths if p in mk.AGENT_RULE_FILES or (
                                     p.lower().endswith((".md", ".rst")) and not mk.vendored(p))],
                                 {"roles": mk.doc_roles([p for p in paths if not mk.vendored(p)]),
                                  "agent_rules": [p for p in paths if p in mk.AGENT_RULE_FILES or
                                                  p.startswith((".claude/", ".cursor/rules/", ".codex/"))][:mk.SOURCES_LIMIT]}),
    }
    return {name: result[name] for name in mk.ZONES}


def inventory(target: Path, limits: dict | None = None, environ: dict | None = None) -> dict:
    """Produce the complete read-only inventory document of a foreign project.

    Args: target is the project root; limits overrides :data:`LIMITS`;
        environ is passed to the D17 location check (tests).
    Returns: Schema ``onboarding-inventory`` document (JSON-serializable).
    Raises: ValueError when the target is not an existing directory.
    Side effects: Read-only Git queries, ``lstat`` and bounded file reads in the
        target; one ``git cat-file --batch`` process. No writes, no network,
        no execution of project code, no secret values in the result.
    """
    target = Path(target)
    if not target.is_dir() or target.is_symlink():
        raise ValueError("target must be an existing, non-linked directory")
    limits = {**LIMITS, **(limits or {})}
    repository = og.repository(target)
    snapshot = collect(target, repository, limits)
    location = workdir.state(target, environ)
    with og.BlobReader(target) if repository["status"] == "AVAILABLE" else _NullReader() as reader:
        snapshot.reader = reader if isinstance(reader, og.BlobReader) else None
        py_names = python_deps(snapshot)
        found = profiles(snapshot, py_names)
        document = {
            "schema_version": SCHEMA_VERSION,
            "target": {"name": target.resolve().name, "location": location["location"],
                       "apply_blocked_d17": location["blocked"]},
            "revision": {key: repository[key] for key in
                         ("status", "head", "tree", "branch", "object_format", "git_dir_external", "shallow", "reason")
                         if repository.get(key) is not None},
            "worktree": {**snapshot.changes,
                         "untracked": sorted(p for p, i in snapshot.items.items() if i["tracked"] is False),
                         "ignored": snapshot.ignored},
            "files": {"count": len(snapshot.items),
                      "bytes": sum(item["size"] or 0 for item in snapshot.items.values())},
            "profiles": found,
            "family": sorted({p["family"] for p in found if p["family"] != "none"}) or ["unknown"],
            "zones": zones(snapshot, found, py_names, repository),
            "risks": {"execution": execution_risks(snapshot, repository), **structure_risks(snapshot)},
            "secrets": secrets(snapshot),
            "limitations": sorted(set(snapshot.limitations)),
        }
    if location["location"] == "windows-mount":
        document["limitations"].append("target on a Windows drive mounted into WSL (D17): audit only; "
                                       "apply requires ALLOW_MNT_SESSION=1; move checklist is the first backlog item")
    return document


class _NullReader:
    """Context manager standing in for a blob reader when Git is unavailable."""

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None
