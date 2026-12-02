"""check_auth_paths.sh: auth endpoints scale with the declared auth profile (P11 Q4)."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/check_auth_paths.sh"
# Na natywnym Windows tylko Git Bash: `bash` z PATH bywa powłoką WSL, która nie widzi ścieżek Windows.
GIT_BASH = Path("C:/Program Files/Git/bin/bash.exe")
BASH = (str(GIT_BASH) if GIT_BASH.is_file() else None) if os.name == "nt" else shutil.which("bash")
AUTH = ("  /api/v1/auth/login:\n    post: {}\n  /api/v1/auth/refresh:\n    post: {}\n"
        "  /api/v1/auth/token:\n    post: {}\n")


@unittest.skipUnless(BASH, "bash (Git Bash on Windows) is required")
class AuthPathTests(unittest.TestCase):
    """Run the gate against disposable projects; no network, npm or Docker."""

    def setUp(self):
        """Create an empty project root with a minimal OpenAPI document."""
        self.temp = tempfile.TemporaryDirectory(prefix="auth paths ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.openapi("")

    def openapi(self, paths: str) -> None:
        """Write openapi.yml with the given path entries."""
        (self.root / "openapi.yml").write_text("openapi: 3.1.0\npaths:\n" + paths, encoding="utf-8")

    def write(self, name: str, text: str) -> None:
        """Write a UTF-8 file below the project root."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def run_gate(self) -> subprocess.CompletedProcess:
        """Run the gate with the project root override and this interpreter."""
        environment = os.environ | {"CHECK_READY_ROOT": str(self.root), "AI_PYTHON": sys.executable}
        return subprocess.run([BASH, str(SCRIPT)], capture_output=True, text=True,
                              env=environment, timeout=60)

    def project_json(self, features: list[str]) -> None:
        """Write docs/project-state/project.json with the given features."""
        self.write("docs/project-state/project.json", json.dumps({"features": features}))

    def test_admin_only_passes_without_auth_paths(self):
        """admin-only from project.json or PROJECT.md needs no end-user auth endpoints."""
        self.project_json([])
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("auth profile: admin-only", result.stdout)
        (self.root / "docs/project-state/project.json").unlink()
        self.write("docs/PROJECT.md", "## 3. Auth profile\n- **User auth:** admin-only <!-- note -->\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("docs/PROJECT.md User auth", result.stdout)

    def test_user_auth_requires_every_auth_path(self):
        """user-auth fails per missing path and passes when all three exist."""
        self.project_json(["auth"])
        result = self.run_gate()
        self.assertEqual(result.returncode, 3, result.stdout)
        self.openapi(AUTH)
        self.assertEqual(self.run_gate().returncode, 0)

    def test_project_json_wins_over_project_md_and_undeclared_is_strict(self):
        """project.json features decide; an undeclared profile keeps the strict rule."""
        self.write("PROJECT.md", "- **User auth:** admin-only\n")
        self.project_json(["auth"])
        self.assertEqual(self.run_gate().returncode, 3)
        (self.root / "docs/project-state/project.json").unlink()
        self.write("PROJECT.md", "- **User auth:** <user-auth | admin-only>\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 3)
        self.assertIn("auth profile not declared", result.stdout)
        (self.root / "openapi.yml").unlink()
        self.assertEqual(self.run_gate().returncode, 1)


if __name__ == "__main__":
    unittest.main()
