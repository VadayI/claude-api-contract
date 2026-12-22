"""Catalog v2 fixtures: role packs by role, path scope, effort/model, skills (P12 C1)."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE / "scripts/ai"))
import adapters
import generate_adapters as generator


def rule(identifier, **extra):
    """Return a minimal v2 catalog rule; no I/O."""
    return {"id": identifier, "path": extra.pop("path", f"docs/ai/rules/{identifier}.md"),
            "scope": extra.pop("scope", "role"),
            "dependencies": extra.pop("dependencies", []), "explicit_consumers": [],
            "declared_consumers": [], **extra}


class AdapterV2Tests(unittest.TestCase):
    """Isolated v2 source trees; no agent/model runs, remote, credentials or database."""

    def setUp(self):
        """Create a v2 fixture with core, scoped and unscoped rules; temporary writes only."""
        self.temp = tempfile.TemporaryDirectory(prefix="adapter v2 ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.catalog = {
            "schema_version": 2,
            "budgets": {"role_pack_kb": 40},
            "rules": [
                rule("git", core=True, legacy_path=".claude/rules/git.md"),
                rule("style", paths=["spec/**/*.tsp"], legacy_path=".claude/rules/style.md"),
                rule("review-only", dependencies=["git"]),
                rule("workflow", scope="coordinator", legacy_path=".claude/rules/workflow.md"),
            ],
            "roles": {
                "author": {"path": "docs/ai/roles/author.md", "rules": ["style"], "delivery": "role-pack",
                           "effort": "medium", "description": "Writes TypeSpec sources", "color": "blue"},
                "critic": {"path": "docs/ai/roles/critic.md", "rules": ["review-only"], "delivery": "role-pack",
                           "read_only": True, "effort": "max", "model": "fable", "model_decision": "D22.2",
                           "tools_extra": ["WebSearch", "WebFetch"]},
            },
            "workflows": {"orchestrate": "docs/ai/rules/workflow.md", "preflight": "docs/ai/workflows/preflight.md",
                          "adopt": "docs/ai/workflows/adopt.md", "verify": "docs/ai/workflows/verify.md"},
            "workflow_meta": {"preflight": {"model": "haiku", "description": "Check toolchain and access"},
                              "adopt": {"entry": "skill", "description": "Adopt a foreign project"}},
            "skills": {"spectral-lint": "docs/ai/skills/spectral-lint/SKILL.md"},
        }
        self.write("AGENTS.md", "Shared invariants\n")
        for item in self.catalog["rules"]:
            self.write(item["path"], f"Rule {item['id']} body\n")
        self.write("docs/ai/roles/author.md", "Author role.\n")
        self.write("docs/ai/roles/critic.md", "Critic role.\n")
        for name in ("preflight", "adopt", "verify"):
            self.write(f"docs/ai/workflows/{name}.md", f"{name} steps\n")
        self.write("docs/ai/skills/spectral-lint/SKILL.md",
                   "---\nname: spectral-lint\ndescription: Lint OpenAPI with Spectral\n---\n\nRun spectral.\n")
        self.write("templates/spec/main.tsp", "model A {}\n")
        self.save()

    def write(self, name, content):
        """Write UTF-8 fixture text under the temporary root; no external effects."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")

    def save(self):
        """Serialize the fixture catalog; temporary writes only."""
        self.write("docs/ai/catalog.json", json.dumps(self.catalog))

    def test_pack_by_role_with_core_and_scoped_pointer(self):
        """P12-4/5: core in full, scoped rule as pointer, full scoped Claude rule file."""
        out = adapters.outputs(self.root)
        author = out["docs/ai/generated/role-packs/author.md"]
        self.assertIn("Rule git body", author)
        self.assertNotIn("Rule style body", author)
        self.assertIn("- `docs/ai/rules/style.md` — `spec/**/*.tsp`", author)
        self.assertNotIn("Rule review-only body", author)
        critic = out["docs/ai/generated/role-packs/critic.md"]
        self.assertIn("Rule review-only body", critic)
        self.assertIn("Rule git body", critic)
        self.assertNotEqual(author, critic)
        scoped = out[".claude/rules/style.md"]
        self.assertTrue(scoped.startswith('---\npaths:\n  - "spec/**/*.tsp"\n---\n'))
        self.assertIn("Rule style body", scoped)
        self.assertIn("Canonical rule: `docs/ai/rules/git.md`", out[".claude/rules/git.md"])
        self.assertIn("Path-scoped rules", out[".claude/agents/author.md"])
        self.assertIn("docs/ai/rules/style.md", json.loads(
            '"' + out[".codex/agents/author.toml"].split('developer_instructions = "')[1].rsplit('"', 1)[0] + '"'))
        self.assertIn("Roles declare effort", out["CLAUDE.md"])

    def test_effort_model_description_tools_and_color(self):
        """P12-7: Claude gets effort/model/color; Codex gets mapped reasoning effort only."""
        out = adapters.outputs(self.root)
        author = out[".claude/agents/author.md"]
        self.assertIn("description: Writes TypeSpec sources\n", author)
        self.assertIn("effort: medium\n", author)
        self.assertIn("color: blue\n", author)
        self.assertNotIn("model:", author)
        critic = out[".claude/agents/critic.md"]
        self.assertIn("tools: [Read, Glob, Grep, WebSearch, WebFetch]\n", critic)
        self.assertIn("model: fable\n", critic)
        self.assertIn("effort: max\n", critic)
        codex = tomllib.loads(out[".codex/agents/critic.toml"])
        self.assertEqual(codex["model_reasoning_effort"], "xhigh")
        self.assertNotIn("model", codex)
        self.assertIn("Requested capabilities: WebSearch, WebFetch", codex["developer_instructions"])
        self.assertIn("launch.py codex --read-only", codex["developer_instructions"])
        self.assertEqual(tomllib.loads(out[".codex/agents/author.toml"])["model_reasoning_effort"], "medium")

    def test_workflow_entries_and_knowledge_skills(self):
        """P12-9/10: skill entry has no Claude command; mechanical model; skills in both runtimes."""
        out = adapters.outputs(self.root)
        self.assertNotIn(".claude/commands/adopt.md", out)
        self.assertIn("name: adopt\ndescription: Adopt a foreign project\n---", out[".claude/skills/adopt/SKILL.md"])
        self.assertIn(".agents/skills/adopt/SKILL.md", out)
        self.assertTrue(out[".claude/commands/preflight.md"].startswith(
            "---\ndescription: Check toolchain and access\nmodel: haiku\n---\n"))
        self.assertNotIn("model:", out[".agents/skills/preflight/SKILL.md"])
        self.assertTrue(out[".claude/commands/verify.md"].startswith("# Generated verify entry point"))
        self.assertEqual(out[".claude/skills/spectral-lint/SKILL.md"], out[".agents/skills/spectral-lint/SKILL.md"])
        self.assertIn("Generated from docs/ai/skills/spectral-lint/SKILL.md", out[".agents/skills/spectral-lint/SKILL.md"])
        self.assertNotIn(".claude/commands/orchestrate.md", out)

    def test_v2_policy_violations_rejected(self):
        """Missing effort, undocumented Fable, write tools on read-only, collisions, reachability."""
        cases = [
            (lambda c: c["roles"]["author"].pop("effort"), "effort"),
            (lambda c: c["roles"]["critic"].pop("model_decision"), "model_decision"),
            (lambda c: c["roles"]["critic"]["tools_extra"].append("Bash"), "Tool not allowed"),
            (lambda c: c["skills"].update({"verify": "docs/ai/skills/spectral-lint/SKILL.md"}), "collides"),
            (lambda c: c["rules"].append(rule("orphan")), "unreachable"),
            (lambda c: c["rules"][0].update({"paths": ["x/*"]}), "Core rule cannot be path-scoped"),
            (lambda c: c["workflow_meta"].update({"orchestrate": {"entry": "skill"}}), "unknown workflow"),
            (lambda c: c["roles"]["author"].update({"description": "Bad: colon"}), "scalar"),
            (lambda c: c["rules"][1].update({"paths": ["../outside/*"]}), "Unsafe path glob"),
            (lambda c: (c["rules"].extend([rule("x", paths=["x/*"], path="docs/ai/rules/git.md"),
                                           rule("y", legacy_path=".claude/rules/X.md", path="docs/ai/rules/git.md")]),
                        c["roles"]["author"]["rules"].extend(["x", "y"])), "Duplicate Claude rule path"),
        ]
        for mutate, message in cases:
            with self.subTest(message=message):
                self.setUp()
                if message == "unreachable":
                    self.write("docs/ai/rules/orphan.md", "orphan\n")
                mutate(self.catalog)
                self.save()
                with self.assertRaisesRegex(ValueError, message):
                    adapters.outputs(self.root)

    def test_v1_catalog_rejects_v2_fields(self):
        """P12-3: v1 readers stay strict; a v1 catalog cannot smuggle v2 fields."""
        self.catalog["schema_version"] = 1
        self.save()
        with self.assertRaisesRegex(ValueError, "v1 uses v2 fields"):
            adapters.outputs(self.root)

    def test_skill_frontmatter_must_match(self):
        """Knowledge skill sources need name/description only, matching the catalog ID."""
        self.write("docs/ai/skills/spectral-lint/SKILL.md", "---\nname: other\ndescription: x\n---\nBody\n")
        with self.assertRaisesRegex(ValueError, "frontmatter"):
            adapters.outputs(self.root)
        self.write("docs/ai/skills/spectral-lint/SKILL.md", "No frontmatter\n")
        with self.assertRaisesRegex(ValueError, "frontmatter"):
            adapters.outputs(self.root)

    def test_budget_and_glob_warnings_do_not_fail_check(self):
        """P12-4/6: over-budget packs and dead globs are warnings; exit code stays 0."""
        self.catalog["budgets"]["role_pack_kb"] = 1
        self.write("docs/ai/rules/git.md", "Long core rule\n" * 200)
        self.catalog["rules"][1]["paths"].append("nowhere/**/*.zzz")
        self.catalog["rules"].append(rule("dead", paths=["missing/**"]))
        self.write("docs/ai/rules/dead.md", "dead\n")
        self.catalog["roles"]["author"]["rules"].append("dead")
        self.save()
        packs, warnings = adapters.pack_report(self.root)
        self.assertFalse(packs["author"]["within"])
        self.assertEqual(packs["author"]["budget_kb"], 1)
        self.assertTrue(any("author" in item and "> budget 1 KB" in item and "git.md" in item for item in warnings))
        self.assertTrue(any("dead matches no" in item for item in warnings))
        self.assertFalse(any("style matches no" in item for item in warnings), "template match counts")
        pending, conflicts = generator.plan(self.root)
        self.assertEqual(conflicts, [])
        for name, text in pending.items():
            self.write(name, text)
        result = subprocess.run([sys.executable, str(CORE / "scripts/ai/generate_adapters.py"), "--root",
                                 str(self.root), "--check"], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["writes"], [])
        self.assertTrue(report["warnings"])
        self.assertIn("author", report["packs"])

    def test_glob_semantics(self):
        """``**/`` matches zero or more directories; ``*`` never crosses a slash."""
        for pattern, name, expected in (("spec/**/*.tsp", "spec/main.tsp", True),
                                        ("spec/**/*.tsp", "spec/a/b.tsp", True),
                                        ("spec/**/*.tsp", "specs/a.tsp", False),
                                        ("src/*.py", "src/a/b.py", False),
                                        ("scripts/**", "scripts/x/y.sh", True)):
            self.assertEqual(bool(adapters.glob_regex(pattern).fullmatch(name)), expected, (pattern, name))

    def test_generated_skill_sources_tracked_by_manifest(self):
        """Skill sources are recorded and cannot collide with generated outputs."""
        pending, _ = generator.plan(self.root)
        manifest = json.loads(pending[generator.MANIFEST])
        self.assertIn("docs/ai/skills/spectral-lint/SKILL.md", manifest["sources"])
        self.assertIn(".claude/skills/spectral-lint/SKILL.md", manifest["files"])
        self.catalog["skills"]["spectral-lint"] = ".agents/skills/adopt/SKILL.md"
        self.write(".agents/skills/adopt/SKILL.md", "---\nname: spectral-lint\ndescription: x\n---\n")
        self.save()
        with self.assertRaisesRegex(ValueError, "collides with canonical source"):
            generator.plan(self.root)


if __name__ == "__main__":
    unittest.main()
