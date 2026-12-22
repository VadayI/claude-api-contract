"""D22 drift check fixtures for model_policy.py (P12-8)."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE / "scripts/ai"))
import model_policy


class ModelPolicyTests(unittest.TestCase):
    """Isolated project trees; read-only checks, no runtime, network or database."""

    def setUp(self):
        """Create a compliant v2 project skeleton; temporary writes only."""
        self.temp = tempfile.TemporaryDirectory(prefix="model policy ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.catalog = {"schema_version": 2, "rules": [], "workflows": {},
                        "roles": {"devil": {"path": "r.md", "rules": [], "delivery": "role-pack",
                                            "effort": "high", "model": "fable", "model_decision": "D22.2"}},
                        "workflow_meta": {"preflight": {"model": "haiku"}}}
        self.write(".claude/settings.json", json.dumps({"permissions": {}}))
        self.write(".claude/agents/devil.md", "---\nname: devil\nmodel: fable\neffort: high\n---\n")
        self.write("docs/ai/generated/adapters-manifest.json",
                   json.dumps({"schema_version": 1, "files": {".claude/agents/devil.md": {}}}))
        self.save()

    def write(self, name, text):
        """Write fixture text; no external effects."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def save(self):
        """Serialize the catalog fixture; temporary writes only."""
        self.write("docs/ai/catalog.json", json.dumps(self.catalog))

    def test_compliant_project_passes(self):
        """Generated Fable role with a decision and a mechanical model pin pass."""
        self.assertEqual(model_policy.check(self.root), ([], []))

    def test_policy_errors(self):
        """Settings model, missing effort/decision, non-mechanical pins and v1 catalogs fail."""
        self.write(".claude/settings.json", json.dumps({"model": "opusplan"}))
        self.catalog["roles"]["devil"].pop("model_decision")
        self.catalog["roles"]["ba"] = {"path": "r.md", "rules": [], "delivery": "role-pack"}
        self.catalog["workflow_meta"]["wrap-up"] = {"model": "sonnet"}
        self.save()
        errors, _ = model_policy.check(self.root)
        joined = "\n".join(errors)
        for needle in ("D22.3", "role devil: model fable without model_decision", "role ba: effort missing",
                       "workflow wrap-up"):
            self.assertIn(needle, joined)
        self.catalog = {"schema_version": 1, "rules": [], "roles": {}, "workflows": {}}
        self.save()
        self.assertTrue(any("catalog v1" in item for item in model_policy.check(self.root)[0]))

    def test_legacy_files_warn_in_w1_and_fail_in_w2(self):
        """Hand-written agents/commands are legacy: warnings by default, errors with --legacy error."""
        self.write(".claude/agents/ba.md", "---\nname: ba\nmodel: fable\n---\nbody\n")
        self.write(".claude/commands/review-pr.md", "---\nmodel: sonnet\ndescription: x\n---\n")
        self.write(".claude/commands/preflight.md", "---\nmodel: sonnet\n---\n")
        self.write(".claude/skills/lint/SKILL.md", "---\nname: lint\nmodel: opus\n---\n")
        errors, warnings = model_policy.check(self.root)
        self.assertEqual(errors, [])
        joined = "\n".join(warnings)
        self.assertIn(".claude/agents/ba.md: model fable", joined)
        self.assertIn(".claude/agents/ba.md: legacy agent without effort", joined)
        self.assertIn(".claude/commands/review-pr.md: model sonnet", joined)
        self.assertIn(".claude/skills/lint/SKILL.md", joined)
        self.assertNotIn("preflight", joined)
        errors, warnings = model_policy.check(self.root, "error")
        self.assertEqual(len(errors), 4)
        self.assertEqual(warnings, [])

    def test_cli_exit_codes(self):
        """CLI: 0 for PASS (warnings allowed), 1 for errors, 2 for invalid JSON."""
        script = str(CORE / "scripts/ai/model_policy.py")
        run = lambda *extra: subprocess.run([sys.executable, script, "--root", str(self.root), *extra],
                                            capture_output=True, text=True, check=False)
        self.write(".claude/commands/fix-ci.md", "---\nmodel: sonnet\n---\n")
        result = run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "PASS")
        self.assertEqual(run("--legacy", "error").returncode, 1)
        self.write("docs/ai/catalog.json", "{broken")
        self.assertEqual(run().returncode, 2)


if __name__ == "__main__":
    unittest.main()
