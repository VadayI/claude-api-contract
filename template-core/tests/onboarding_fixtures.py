"""Synthetic foreign projects for the P10 onboarding tests.

Every fixture is built in a temporary directory with Git isolated from the
developer's configuration. Symbolic links and submodules are recorded straight
in the index (``update-index --cacheinfo``), so the tests do not depend on the
host's ability to create links (Windows ``core.symlinks=false``). Git for
Windows rejects Win32-invalid names (``aux.txt``, ``ab:c.txt``, ``<``/``>``) even
in the index while ``core.protectNTFS`` is on, so fixture Git turns it off; a
colon at index 1 (``a:b``) reads as a drive prefix and is rejected regardless,
so fixtures avoid it. The code under test keeps the default and reads such
entries only through ``ls-tree``/``ls-files``/``cat-file``, which do not verify
paths. Secrets are
obviously fake values assembled at runtime, never real credentials.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

# Fałszywe wartości składane w locie, żeby skanery repozytorium nie brały ich za prawdziwe.
FAKE_AWS = "AKIA" + "FAKEONBOARDING01"
FAKE_GITHUB = "ghp_" + "f" * 36
ENV = {**{key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "TEMP", "TMP") if key in os.environ},
       "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "Fixture",
       "GIT_AUTHOR_EMAIL": "fixture@example.invalid", "GIT_COMMITTER_NAME": "Fixture",
       "GIT_COMMITTER_EMAIL": "fixture@example.invalid", "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
       "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
       # Git for Windows odrzuca nazwy niedozwolone w Win32 nawet w indeksie (verify_path);
       # tylko fikstury wyłączają ochronę, kod testowany działa z ustawieniem domyślnym.
       "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.protectNTFS", "GIT_CONFIG_VALUE_0": "false"}


def git(repo: Path, *args: str, stdin: bytes | None = None) -> str:
    """Run Git for fixture construction (never used on the code under test)."""
    result = subprocess.run(["git", "-C", str(repo), *args], input=stdin, capture_output=True, env=ENV,
                            check=True)
    return result.stdout.decode("utf-8", "replace").strip()


def write(root: Path, files: dict[str, bytes | str]) -> None:
    """Write files (creating parents) under root."""
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)


def repo(files: dict[str, bytes | str], commit: bool = True) -> Path:
    """Create a fresh repository in a temporary directory with the given files.

    Returns: The repository root (the caller removes it with ``cleanup``).
    """
    root = Path(tempfile.mkdtemp(prefix="onb fixture ")) / "project"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "core.autocrlf", "false")
    write(root, files)
    if commit:
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "fixture")
    return root


def plain(files: dict[str, bytes | str]) -> Path:
    """Create a project directory without Git."""
    root = Path(tempfile.mkdtemp(prefix="onb fixture ")) / "project"
    root.mkdir()
    write(root, files)
    return root


def cleanup(root: Path) -> None:
    """Remove a fixture created by :func:`repo` or :func:`plain`."""
    import shutil
    shutil.rmtree(root.parent, ignore_errors=True)


def add_index_entry(root: Path, mode: str, path: str, content: bytes | None = None, oid: str | None = None) -> None:
    """Record a symlink/file/submodule entry directly in the index and commit it."""
    if content is not None:
        oid = git(root, "hash-object", "-w", "--stdin", stdin=content)
    git(root, "update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}")
    git(root, "commit", "-q", "-m", f"index entry {path}")


def tree_digest(root: Path) -> str:
    """Hash every file under root (including ``.git``) by path and content."""
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*")):
        relative = path.relative_to(root).as_posix().encode("utf-8", "surrogateescape")
        if path.is_symlink():
            digest.update(b"L" + relative + os.fsencode(os.readlink(path)))
        elif path.is_file():
            digest.update(b"F" + relative + path.read_bytes())
        else:
            digest.update(b"D" + relative)
    return digest.hexdigest()


SUBLIX_LIKE = {
    "manage.py": "import os\n\ndef main():\n    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'Legacy.settings')\n"
                 "    from django.core.management import execute_from_command_line\n\n"
                 "if __name__ == '__main__':\n    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'Shop.settings')\n",
    "Shop/__init__.py": "",
    "Shop/settings.py": "INSTALLED_APPS = ['django.contrib.auth', 'rest_framework']\n"
                        "DATABASES = {'default': {'ENGINE': 'django.db.backends.postgresql'}}\n"
                        "REST_FRAMEWORK = {'DEFAULT_AUTHENTICATION_CLASSES': "
                        "('rest_framework.authentication.TokenAuthentication',)}\n",
    "Shop/celery.py": "import os\nos.environ.setdefault('DJANGO_SETTINGS_MODULE', 'Shop.settings')\n",
    "Shop/wsgi.py": "import os\nos.environ.setdefault('DJANGO_SETTINGS_MODULE', 'Shop.settings')\n",
    "api/apps.py": "", "api/models/__init__.py": "", "api/views/core.py": "", "api/serializers/x.py": "",
    "api/tasks/sync.py": "", "api/erp_client.py": "", "api/migrations/0001_initial.py": "",
    "api/tests.py": "",
    "frontend/apps.py": "",
    "frontend/package.json": '{"scripts": {"build": "webpack", "postinstall": "node setup.js"},'
                             ' "dependencies": {"react": "18", "react-dom": "18"},'
                             ' "devDependencies": {"webpack": "5", "@babel/core": "7"}}',
    "frontend/package-lock.json": "{}",
    "frontend/webpack.config.js": "module.exports = {};\n",
    "frontend/static/vendor/LICENSE.md": "vendor licence\n",
    "requirements.txt": "Django==5.0\ndjangorestframework\npsycopg2-binary\ncelery\nrequests\n",
    "Dockerfile": "FROM python:3.13-slim\n",
    "docker-compose.yml": "services: {}\n",
}

DJANGO_PACKAGE_SETTINGS = {
    "src/server/manage.py": "import os\nos.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')\n"
                            "# django\n",
    "src/server/config/__init__.py": "",
    "src/server/config/settings/__init__.py": "",
    "src/server/config/settings/base.py": "",
    "src/server/config/settings/dev.py": "from .base import *\n",
    "pyproject.toml": '[project]\nname = "x"\ndependencies = ["django>=5", "celery"]\n'
                      '[build-system]\nrequires = ["setuptools"]\nbuild-backend = "setuptools.build_meta"\n',
}

FRONTEND = {
    "package.json": '{"scripts": {"prepare": "husky", "dev": "vite"}, "dependencies": {"react": "19", '
                    '"react-dom": "19", "react-router-dom": "7", "zustand": "5", "axios": "1"}, '
                    '"devDependencies": {"vite": "7", "vitest": "3"}}',
    "pnpm-lock.yaml": "lockfileVersion: 9\n",
    "vite.config.ts": "export default {}\n",
    "src/router.tsx": "", "src/features/orders/index.ts": "", "src/store/cart.ts": "", "src/api/client.ts": "",
    "src/App.test.tsx": "",
    ".husky/pre-commit": "npm test\n",
    ".vscode/tasks.json": '{"tasks": [{"runOptions": {"runOn": "folderOpen"}}]}',
}

UNKNOWN = {"main.zig": "pub fn main() void {}\n", "notes/plan.txt": "plan\n"}
CONTRACT = {"main.tsp": "namespace Shop;\n", "tspconfig.yaml": "emit: []\n", "README.md": "# Shop API\n"}
