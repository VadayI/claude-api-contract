"""Disposable Git projects for readiness run/evidence tests (P11 R2).

The fixture builds a synthetic React-kind project with ``project.json``, one
saved deployment profile, non-secret config files, a tiny runner check catalog
and readiness bindings, commits it, and can produce a genuine runner result for
the commit with ``runner.run``. No network, database, Docker or user files.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/ai"))
import readiness_run  # noqa: E402
import runner  # noqa: E402

PROJECT = {
    "schema_version": 1, "template": {"kind": "react", "is_scaffold": False},
    "ci": {"execution": "local"}, "git": {"merge_policy": "user_command"},
    "orchestration": {"coordinator_read": "reported_files_only"},
    "maturity": {"stage": "experiment"}, "features": ["frontend"],
    "documentation": {"handoff": "docs/HANDOFF.md"},
    "contract": {"source": "repo_pin", "url": "https://example.invalid/openapi.yml", "pin": "v1.0.0",
                 "digest": "sha256:" + "a" * 64, "artifact": "vendor/openapi.yml"},
    "deployment": {"sandbox": {"target": "vps_smoke", "exposure": "private", "data": "synthetic",
                               "config_files": ["deploy/compose.yml", ".env.example"]}}}
CHECK = ("from pathlib import Path\n"
         "raise SystemExit(0 if Path('marker.txt').read_text().strip() == 'ok' else 7)\n")
BINDINGS = {"schema_version": 1, "kind": "react",
            "bindings": {"full_profile": {"catalog": "checks/fixture.json", "checks": ["fixture.ok", "fixture.marker"]},
                         "react_bundle_secrets": {"catalog": "checks/fixture.json", "checks": ["fixture.marker"]},
                         "react_critical_e2e": {"catalog": "checks/fixture.json", "checks": ["fixture.ok"]}}}


def check(identifier: str, script: str) -> dict:
    """Return one complete synthetic runner check record (no I/O)."""
    return {"id": identifier, "description": "Synthetic readiness fixture", "argv": ["{python}", script],
            "cwd": ".", "mandatory": True, "timeout_seconds": 20, "prerequisites": ["python"],
            "applicability": {"path_exists": script, "missing_status": "NOT_VERIFIED"},
            "expected_artifacts": [], "dependencies": [], "allowed_side_effects": ["evidence"]}


def link(source: Path, destination: Path) -> bool:
    """Create a symbolic link; False when the host forbids it (Windows without privilege)."""
    try:
        destination.symlink_to(source)
    except OSError:
        return False
    return True


class Project:
    """A committed synthetic project in a temporary directory with a non-ASCII path."""

    def __init__(self, test, *, project: dict | None = None, bindings: dict | None = BINDINGS):
        self.temp = tempfile.TemporaryDirectory(prefix="readiness fixture ")
        test.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "проєкт"
        self.root.mkdir()
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        files = {"docs/project-state/project.json": json.dumps(project or PROJECT, indent=2) + "\n",
                 "deploy/compose.yml": "services: {}\n", ".env.example": "API_URL=http://localhost\n",
                 "marker.txt": "ok\n", "ok.py": "raise SystemExit(0)\n", "marker.py": CHECK,
                 ".gitignore": ".ai-runtime/\n",
                 "checks/fixture.json": json.dumps({
                     "schema_version": 1, "catalog_id": "fixture.readiness", "profile": "full",
                     "policy": {"allow_mandatory_not_applicable": False}, "invalidation_paths": ["marker.txt"],
                     "checks": [check("fixture.ok", "ok.py"), check("fixture.marker", "marker.py")]}, indent=2)}
        if bindings is not None:
            files["templates/ai/readiness-bindings.json"] = json.dumps(bindings, indent=2)
        for name, text in files.items():
            self.write(name, text)
        self.commit("fixture")

    def write(self, name: str, text: str) -> Path:
        """Write a UTF-8 file below the project root (LF)."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def git(self, *args: str) -> str:
        """Run a fixture-local Git command and return stdout."""
        return subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True,
                              check=True, timeout=20).stdout.strip()

    def commit(self, message: str) -> str:
        """Stage everything (ignored files excluded) and commit; return the commit ID."""
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        self.head = self.git("rev-parse", "HEAD")
        return self.head

    def cli(self, *argv: str) -> tuple[int, object]:
        """Run ``readiness_run.main`` with ``--root``; return (exit code, JSON or stderr text)."""
        command, *rest = argv
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = readiness_run.main([command, "--root", str(self.root), *rest])
        text = out.getvalue()
        return code, (json.loads(text) if text.strip() else err.getvalue())

    def runner_result(self, name: str = "full.json") -> Path:
        """Produce a genuine runner result for HEAD (both fixture checks)."""
        output = self.root / ".ai-runtime/results" / name
        runner.run(self.root, self.head, self.head, self.root / "checks/fixture.json", output)
        return output

    def plan(self, phase: str = "pre_deploy", *extra: str) -> dict:
        """Plan the ``sandbox`` profile and return the summary (asserts success)."""
        code, summary = self.cli("plan", "--profile", "sandbox", "--phase", phase, *extra)
        if code != 0:
            raise AssertionError(summary)
        return summary
