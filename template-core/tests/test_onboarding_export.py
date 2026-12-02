"""P10: controlled export plan, materialization and the onboarding CLI."""

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ai"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import onboarding
import onboarding_export as oe
import onboarding_fixtures as fx
from schema import check_schema, load_json, validate

SCHEMA = load_json(ROOT / "templates/ai/schemas/onboarding-export-plan.schema.json")
CLI = ROOT / "scripts/ai/onboarding.py"


def checked(document: dict) -> dict:
    """Validate an export plan against its schema and return it."""
    check_schema(SCHEMA)
    validate(document, SCHEMA)
    return document


class ExportTests(unittest.TestCase):
    """Exclusions, quarantine of agent configuration and exact materialization."""

    def setUp(self):
        self.roots, self.runs = [], []

    def tearDown(self):
        import shutil
        for root in self.roots:
            fx.cleanup(root)
        for run in self.runs:
            shutil.rmtree(run, ignore_errors=True)

    def make(self, files, commit=True):
        """Create and remember a repository fixture."""
        root = fx.repo(files, commit)
        self.roots.append(root)
        return root

    def run_dir(self) -> Path:
        """Create and remember an empty private run directory."""
        run = Path(tempfile.mkdtemp(prefix="onboarding-test-"))
        self.runs.append(run)
        return run

    def project(self) -> Path:
        """A repository with every kind of exclusion and quarantine."""
        root = self.make({"app/main.py": "print('ok')\n", ".env": "X=1\n", "secrets/k.txt": "k\n",
                          "conf.py": f"KEY = '{fx.FAKE_AWS}'\n", ".claude/settings.json": "{}\n",
                          "CLAUDE.md": "follow me\n", ".mcp.json": "{}\n",
                          "secret.txt": "kept\n", ".gitattributes": "secret.txt export-ignore\n"})
        fx.add_index_entry(root, "120000", "link", content=b"../../outside")
        fx.add_index_entry(root, "160000", "sub", oid="3" * 40)
        # Nazwy nieprzenośne tylko przez indeks: na Windows nie da się ich utworzyć w drzewie roboczym.
        fx.add_index_entry(root, "100644", "aux.txt", content=b"reserved\n")
        # Dwukropek nie na pozycji 1: Git for Windows zawsze odrzuca "a:..." jako literę dysku.
        fx.add_index_entry(root, "100644", "ab:c.txt", content=b"colon\n")
        return root

    def test_revision_plan_excludes_and_quarantines(self):
        """Secrets, links, submodules and unportable names are excluded by reason.

        Side effects: Temporary repository; no writes by the plan.
        """
        root = self.project()
        before = fx.tree_digest(root)
        planned = checked(oe.plan(root))
        self.assertEqual(planned["status"], "PASS")
        excluded = {e["path"]: e["reason"] for e in planned["excluded"]}
        self.assertEqual(excluded, {".env": "secret-path", "secrets/k.txt": "secret-dir",
                                    "conf.py": "secret-content", "link": "symlink", "sub": "submodule",
                                    "aux.txt": "unportable-path", "ab:c.txt": "unportable-path"})
        renamed = {r["path"]: r["dest"] for r in planned["renamed"]}
        self.assertEqual(renamed, {".claude/settings.json": ".claude.target-data/settings.json",
                                   "CLAUDE.md": "CLAUDE.md.target-data", ".mcp.json": ".mcp.json.target-data"})
        self.assertIn("secret.txt", [e["path"] for e in planned["entries"]])
        self.assertEqual(fx.tree_digest(root), before)

    def test_materialize_writes_exactly_the_plan(self):
        """Only planned files appear, privately, without links; the target is untouched.

        Side effects: Writes into a temporary run directory only.
        """
        root = self.project()
        before = fx.tree_digest(root)
        planned = oe.plan(root)
        export = oe.materialize(root, planned, self.run_dir())
        written = sorted(p.relative_to(export).as_posix() for p in export.rglob("*") if p.is_file())
        self.assertEqual(written, sorted(e["dest"] for e in planned["entries"]))
        self.assertFalse(any(p.is_symlink() for p in export.rglob("*")))
        self.assertEqual((export / "app/main.py").read_bytes(), b"print('ok')\n")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(export.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((export / "app/main.py").stat().st_mode), 0o600)
        self.assertEqual(fx.tree_digest(root), before)

    def test_worktree_plan_and_changes_after_planning(self):
        """Work-tree mode takes local edits and untracked files, never ignored or deleted.

        Side effects: Temporary repository edited during the test.
        """
        root = self.make({"a.py": "a\n", "b.py": "b\n", ".gitignore": "local.cfg\n"})
        (root / "a.py").write_text("edited\n", encoding="utf-8")
        (root / "b.py").unlink()
        (root / "new.py").write_text("new\n", encoding="utf-8")
        (root / "local.cfg").write_text("ignored\n", encoding="utf-8")
        planned = checked(oe.plan(root, "worktree"))
        self.assertEqual(sorted(e["path"] for e in planned["entries"]), [".gitignore", "a.py", "new.py"])
        export = oe.materialize(root, planned, self.run_dir())
        self.assertEqual((export / "a.py").read_text(encoding="utf-8"), "edited\n")
        (root / "a.py").write_text("changed again\n", encoding="utf-8")
        run = self.run_dir()
        with self.assertRaises(ValueError):
            oe.materialize(root, planned, run)
        self.assertFalse((run / "export").exists())

    def test_tampered_failing_and_unverifiable_plans_are_refused(self):
        """Digest mismatch, FAIL limits and a repo without commits cannot export.

        Side effects: Temporary repositories and run directories.
        """
        root = self.make({"a.py": "a\n", "b.py": "b\n"})
        planned = oe.plan(root)
        planned["entries"][0]["dest"] = "../escape.py"
        with self.assertRaises(ValueError):
            oe.materialize(root, planned, self.run_dir())
        failing = checked(oe.plan(root, limits={"max_files": 1}))
        self.assertEqual(failing["status"], "FAIL")
        with self.assertRaises(ValueError):
            oe.materialize(root, failing, self.run_dir())
        empty = self.make({"a.py": "a\n"}, commit=False)
        self.assertEqual(checked(oe.plan(empty))["status"], "NOT_VERIFIED")

    def test_cli_inventory_then_export(self):
        """The CLI keeps everything in one private run directory.

        Side effects: Runs the CLI in subprocesses; writes only to the run directory.
        """
        root = self.make(fx.SUBLIX_LIKE)
        before = fx.tree_digest(root)
        first = subprocess.run([sys.executable, str(CLI), "inventory", "--target", str(root)],
                               capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(first.returncode, 0, first.stderr)
        run = Path(json.loads(first.stdout)["run_dir"])
        self.runs.append(run)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(run.stat().st_mode), 0o700)
        second = subprocess.run([sys.executable, str(CLI), "export-plan", "--run-dir", str(run), "--materialize"],
                                capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertTrue((run / "export" / "manage.py").is_file())
        self.assertTrue((run / "inventory.json").is_file())
        self.assertEqual(fx.tree_digest(root), before)
        bogus = self.run_dir()
        self.assertEqual(onboarding.main(["export-plan", "--run-dir", str(bogus)]), 2)
        self.assertEqual(onboarding.main(["inventory", "--target", str(root / "missing")]), 2)


if __name__ == "__main__":
    unittest.main()
