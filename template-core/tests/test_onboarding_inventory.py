"""P10: read-only inventory of foreign projects (plan §11.1, §11.3 cases)."""

import json
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ai"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import onboarding_fixtures as fx
import onboarding_inventory as oi
from schema import check_schema, load_json, validate

SCHEMA = load_json(ROOT / "templates/ai/schemas/onboarding-inventory.schema.json")


def run(root: Path, **kwargs) -> dict:
    """Inventory a fixture and validate the document against its schema."""
    document = oi.inventory(root, **kwargs)
    check_schema(SCHEMA)
    validate(document, SCHEMA)
    return document


def kinds(document: dict) -> set[tuple[str, str]]:
    """Return (path, kind) pairs of execution risks."""
    return {(risk["path"], risk["kind"]) for risk in document["risks"]["execution"]}


class InventoryTests(unittest.TestCase):
    """Stack profiles, zones, risks and secrets of synthetic foreign projects."""

    def setUp(self):
        self.roots = []

    def tearDown(self):
        for root in self.roots:
            fx.cleanup(root)

    def make(self, files, commit=True, git=True):
        """Create and remember a fixture for cleanup."""
        root = fx.repo(files, commit) if git else fx.plain(files)
        self.roots.append(root)
        return root

    def test_root_manage_with_settings_file_celery_and_frontend_app(self):
        """Django at the root, a settings file, Celery and a webpack app are found.

        Side effects: Temporary repository; read-only inventory.
        """
        document = run(self.make(fx.SUBLIX_LIKE))
        self.assertEqual(document["family"], ["django", "react"])
        django = next(p for p in document["profiles"] if p["id"] == "django")
        self.assertEqual(django["root"], ".")
        self.assertEqual(django["settings"]["layout"], "file")
        self.assertEqual(django["settings"]["path"], "Shop/settings.py")
        self.assertEqual(django["settings"]["unresolved"], ["Legacy.settings"])
        node = next(p for p in document["profiles"] if p["id"] == "node")
        self.assertEqual((node["root"], node["lock"]), ("frontend", "package-lock.json"))
        zones = document["zones"]
        self.assertEqual(zones["database"]["facts"]["engines"], ["postgresql"])
        self.assertEqual(zones["database"]["facts"]["reachability"], "NOT_VERIFIED")
        self.assertIn("celery", zones["background"]["facts"]["libraries"])
        self.assertIn("api/erp_client.py", zones["integrations"]["sources"])
        self.assertNotIn("api/migrations/0001_initial.py", zones["integrations"]["sources"])
        self.assertEqual(zones["auth"]["facts"]["classes"], ["rest_framework.authentication.TokenAuthentication"])
        self.assertEqual(zones["ci"]["status"], "ABSENT")
        self.assertEqual(zones["docs_agent_rules"]["status"], "ABSENT")
        self.assertIn(("frontend/package.json", "npm-lifecycle"), kinds(document))
        self.assertIn(("Dockerfile", "dockerfile"), kinds(document))
        self.assertIn(("docker-compose.yml", "compose"), kinds(document))
        manifests = {m["path"]: m["lock"] for m in zones["dependencies"]["facts"]["manifests"]}
        self.assertEqual(manifests, {"frontend/package.json": "package-lock.json", "requirements.txt": None})

    def test_settings_package_in_nested_layout(self):
        """``src/server/manage.py`` with a ``config/settings/`` package.

        Side effects: Temporary repository.
        """
        document = run(self.make(fx.DJANGO_PACKAGE_SETTINGS))
        django = next(p for p in document["profiles"] if p["id"] == "django")
        self.assertEqual(django["root"], "src/server")
        self.assertEqual(django["settings"]["layout"], "package")
        self.assertEqual(django["settings"]["path"], "src/server/config/settings/")
        self.assertIn(("pyproject.toml", "python-build-backend"), kinds(document))

    def test_frontend_zones_and_hooks(self):
        """Router, features, state, API client, build, tests; husky and IDE tasks.

        Side effects: Temporary repository.
        """
        document = run(self.make(fx.FRONTEND))
        self.assertEqual(document["family"], ["react"])
        frontend = document["zones"]["stack_entry_points"]["facts"]["frontend"]
        self.assertIn("react-router-dom", frontend["router"])
        self.assertEqual(frontend["features"], ["src/features/"])
        self.assertIn("zustand", frontend["state"])
        self.assertIn("axios", frontend["api_client"])
        self.assertIn("vite.config.ts", frontend["build"])
        self.assertEqual(document["zones"]["tests"]["facts"]["test_files"], 1)
        risks = {r["kind"]: r for r in document["risks"]["execution"]}
        self.assertEqual(risks["npm-lifecycle"]["detail"], {"scripts": ["prepare"]})
        self.assertEqual(risks["ide-tasks"]["detail"], {"run_on_folder_open": True})
        self.assertIn("git-hook-manager", risks)

    def test_monorepo_unknown_and_contract(self):
        """Several profiles in one repo; an unknown stack yields facts only.

        Side effects: Temporary repositories.
        """
        mono = {**{f"backend/{k}": v for k, v in fx.DJANGO_PACKAGE_SETTINGS.items()},
                **{f"web/{k}": v for k, v in fx.FRONTEND.items()}}
        self.assertEqual(run(self.make(mono))["family"], ["django", "react"])
        unknown = run(self.make(fx.UNKNOWN))
        self.assertEqual((unknown["family"], unknown["profiles"]), (["unknown"], []))
        text = json.dumps(unknown)
        for command in ("manage.py test", "npm test", "npm run", "pytest"):
            self.assertNotIn(command, text)
        self.assertEqual(run(self.make(fx.CONTRACT))["family"], ["contract"])

    def test_secrets_by_path_and_content_without_values(self):
        """Tracked env, content patterns, ignored env by name only, examples allowed.

        Side effects: Temporary repository; ignored file content is never read.
        """
        root = self.make({".env": f"AWS_KEY={fx.FAKE_AWS}\n", "app/settings.py": f"\n\nTOKEN = '{fx.FAKE_GITHUB}'\n",
                          ".env.example": "AWS_KEY=\n", ".gitignore": ".env.local\n"})
        (root / ".env.local").write_text(f"KEY={fx.FAKE_AWS}\n", encoding="utf-8")
        document = run(root)
        findings = {(f["path"], f["kind"], f["code"]): f for f in document["secrets"]["findings"]}
        self.assertIn((".env", "path", "secret-path"), findings)
        self.assertIn((".env", "content", "aws-access-key"), findings)
        self.assertEqual(findings[("app/settings.py", "content", "github-token")]["line"], 3)
        self.assertTrue(findings[(".env.local", "path", "secret-path")]["ignored"])
        self.assertNotIn((".env.local", "content", "aws-access-key"), findings)
        self.assertFalse(any(path == ".env.example" for path, _, _ in findings))
        text = json.dumps(document)
        self.assertNotIn(fx.FAKE_AWS, text)
        self.assertNotIn(fx.FAKE_GITHUB, text)

    def test_dirty_tree_reports_revision_and_worktree_separately(self):
        """Modified, deleted and untracked files; edited content is scanned too.

        Side effects: Temporary repository with local edits.
        """
        root = self.make({"a.py": "x = 1\n", "b.py": "y = 2\n"})
        (root / "a.py").write_text(f"KEY = '{fx.FAKE_AWS}'\n", encoding="utf-8")
        (root / "b.py").unlink()
        (root / "Опис проєкту.md").write_text("# Опис\n", encoding="utf-8")
        (root / "my app").mkdir()
        (root / "my app" / "main.py").write_text("print()\n", encoding="utf-8")
        document = run(root)
        self.assertEqual(document["worktree"]["modified"], ["a.py"])
        self.assertEqual(document["worktree"]["deleted"], ["b.py"])
        self.assertEqual(document["worktree"]["untracked"], ["my app/main.py", "Опис проєкту.md"])
        hit = [f for f in document["secrets"]["findings"] if f["path"] == "a.py"]
        self.assertEqual([(f["code"], f["origin"]) for f in hit], [("aws-access-key", "worktree")])

    def test_links_submodules_and_hostile_git_config(self):
        """Symlinks inside/outside, submodule, Git exec config — nothing runs.

        Side effects: Temporary repository with index-only entries and a hostile config.
        """
        root = self.make({"docs/a.md": "a\n"})
        fx.add_index_entry(root, "120000", "escape", content=b"../../etc/passwd")
        fx.add_index_entry(root, "120000", "docs/b.md", content=b"a.md")
        fx.add_index_entry(root, "160000", "vendor/lib", oid="2" * 40)
        marker = root.parent / "marker"
        fx.git(root, "config", "core.fsmonitor", f"touch '{marker.as_posix()}'; false")
        before = fx.tree_digest(root)
        document = run(root)
        links = {link["path"]: link["outside"] for link in document["risks"]["symlinks"]}
        self.assertEqual(links, {"docs/b.md": False, "escape": True})
        self.assertEqual(document["risks"]["submodules"], ["vendor/lib"])
        git_risk = next(r for r in document["risks"]["execution"] if r["kind"] == "git-config-exec")
        self.assertIn("core.fsmonitor", git_risk["detail"]["keys"])
        self.assertFalse(marker.exists())
        self.assertEqual(fx.tree_digest(root), before)

    @unittest.skipUnless(hasattr(os, "mkfifo") and hasattr(os, "link"), "needs POSIX special files")
    def test_special_files_and_hardlinks(self):
        """FIFOs are never opened: Git does not list them, a walk names them.

        Side effects: Temporary repository and directory with FIFOs and hard links.
        """
        root = self.make({"a.txt": "a\n"})
        os.mkfifo(root / "pipe")
        os.link(root / "a.txt", root / "same.txt")
        document = run(root)
        self.assertNotIn("pipe", document["worktree"]["untracked"])
        self.assertIn("same.txt", document["risks"]["hardlinks"])
        plain = self.make({"a.txt": "a\n"}, git=False)
        os.mkfifo(plain / "pipe")
        self.assertEqual(run(plain)["risks"]["special_files"], ["pipe"])

    def test_without_git_walks_and_prunes_vendored_dirs(self):
        """A plain directory is walked without links; node_modules is pruned.

        Side effects: Temporary directory.
        """
        root = self.make({"manage.py": "# django\n", "node_modules/x/index.js": "", "app/models.py": ""}, git=False)
        document = run(root)
        self.assertEqual(document["revision"], {"status": "NO_GIT"})
        self.assertEqual(document["zones"]["structure"]["facts"]["pruned"], ["node_modules/"])
        self.assertEqual(document["family"], ["django"])

    def test_limits_are_reported_and_audit_changes_nothing(self):
        """Hitting the file limit is a visible limitation; the tree is untouched.

        Side effects: Temporary repository; byte comparison before and after.
        """
        root = self.make(fx.SUBLIX_LIKE)
        before = fx.tree_digest(root)
        document = run(root, limits={"max_files": 3})
        self.assertIn("file limit reached: inventory is partial", document["limitations"])
        self.assertEqual(fx.tree_digest(root), before)

    def test_invalid_target(self):
        """A missing directory is refused before any probe."""
        with self.assertRaises(ValueError):
            oi.inventory(Path("/nonexistent/onboarding/target"))


if __name__ == "__main__":
    unittest.main()
