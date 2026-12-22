"""Exercise policy rejection and catalog routing using isolated non-secret fixtures."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ai"))
import schema


class SchemaTests(unittest.TestCase):
    """Validate schemas, policy invariants and reference integrity without a DB."""

    def setUp(self):
        """Load bundled schemas and create temporary paths; return None, no network/DB."""
        self.temp = tempfile.TemporaryDirectory(prefix="schema paths ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project_schema = schema.load_json(ROOT / "templates/ai/schemas/project.schema.json")
        self.catalog_schema = schema.load_json(ROOT / "templates/ai/schemas/catalog.schema.json")
        self.project = {
            "schema_version": 1, "template": {"kind": "react", "is_scaffold": False},
            "ci": {"execution": "local"}, "git": {"merge_policy": "user_command"},
            "orchestration": {"coordinator_read": "reported_files_only"},
            "maturity": {"stage": "poc"}, "features": ["frontend"], "deployment": {},
            "documentation": {"handoff": "docs/HANDOFF.md"},
            "contract": {"source": "repo_pin", "url": "https://example.invalid/openapi.yml",
                         "pin": "v1.0.0", "digest": "sha256:" + "a" * 64, "artifact": "vendor/openapi.yml"}}

    def test_schema_and_valid_project(self):
        """Valid explicit configuration passes without creating referenced project files."""
        for document in (self.project_schema, self.catalog_schema):
            schema.check_schema(document)
        schema.validate(self.project, self.project_schema)
        schema.project_links(self.project, self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_missing_choice_unknown_stage_and_permission_escalation_rejected(self):
        """Missing CI, unknown maturity and merge/coordinator bypass all fail closed."""
        for section, key, value in (("ci", "execution", "automatic"),
                                     ("maturity", "stage", "unknown"),
                                     ("git", "merge_policy", "auto"),
                                     ("orchestration", "coordinator_read", "all"),
                                     ("template", "is_scaffold", 1)):
            candidate = copy.deepcopy(self.project)
            candidate[section][key] = value
            with self.subTest(section=section), self.assertRaises(ValueError):
                schema.validate(candidate, self.project_schema)
        del self.project["ci"]
        with self.assertRaises(ValueError):
            schema.validate(self.project, self.project_schema)

    def test_contract_provenance_and_secret_paths(self):
        """Missing provenance, URL credentials and escaping/secret paths never validate."""
        for key, value in (("pin", ""), ("digest", ""), ("url", "https://user:secret@example.invalid/x"),
                           ("url", "https://example.invalid/x?token=secret"),
                           ("artifact", "../outside"), ("artifact", ".env.local")):
            candidate = copy.deepcopy(self.project)
            candidate["contract"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                schema.project_links(candidate, self.root)

    def test_duplicate_keys_nonfinite_and_unsupported_keyword(self):
        """Ambiguous JSON and ignored validation constructs are rejected explicitly."""
        path = self.root / "input.json"
        for text in ('{"ci": 1, "ci": 2}', '{"number": NaN}'):
            path.write_text(text, encoding="utf-8")
            with self.assertRaises(ValueError):
                schema.load_json(path)
        for value in ({"type": "object", "$ref": "https://example.invalid/schema"},
                      {"type": "object", "properties": {"x": {"type": "string", "format": "uri"}}},
                      {"type": "object", "minLength": 2},
                      {"type": "object", "required": ["missing"], "additionalProperties": False}):
            with self.assertRaises(ValueError):
                schema.check_schema(value)

    def test_catalog_dependency_closure_and_coordinator_scope(self):
        """Workers need all worker dependencies, while D02 excludes coordinator inheritance."""
        (self.root / "rule.md").write_text("Full rule\n", encoding="utf-8")
        catalog = {"schema_version": 1, "rules": [
            {"id": name, "path": "rule.md", "scope": scope, "dependencies": dependencies,
             "explicit_consumers": [], "declared_consumers": []}
            for name, scope, dependencies in (("first", "role", ["second", "workflow"]),
                                               ("second", "role", []), ("workflow", "coordinator", []))],
            "roles": {"worker": {"path": "rule.md", "rules": ["first"], "delivery": "role-pack"}},
            "workflows": {"orchestrate": "rule.md"}}
        schema.validate(catalog, self.catalog_schema)
        with self.assertRaisesRegex(ValueError, "closure"):
            schema.catalog_links(catalog, self.root)
        catalog["roles"]["worker"]["rules"].append("second")
        schema.catalog_links(catalog, self.root)
        catalog["rules"].append(copy.deepcopy(catalog["rules"][0]))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            schema.catalog_links(catalog, self.root)

    def test_catalog_v2_core_closure_fields_and_skill_sources(self):
        """P12-3: v2 core rules close every role; unknown enums and missing skills fail."""
        (self.root / "rule.md").write_text("Full rule\n", encoding="utf-8")
        catalog = {"schema_version": 2, "rules": [
            {"id": "first", "path": "rule.md", "scope": "role", "dependencies": ["base"],
             "explicit_consumers": [], "declared_consumers": [], "paths": ["src/**/*.py"]},
            {"id": "base", "path": "rule.md", "scope": "all", "dependencies": [],
             "explicit_consumers": [], "declared_consumers": [], "core": True}],
            "roles": {"worker": {"path": "rule.md", "rules": ["first"], "delivery": "role-pack",
                                 "effort": "medium", "color": "blue", "tools_extra": ["WebSearch"]}},
            "workflows": {"orchestrate": "rule.md"}, "budgets": {"role_pack_kb": 31},
            "workflow_meta": {}, "skills": {"lint": "rule.md"}}
        schema.validate(catalog, self.catalog_schema)
        schema.catalog_links(catalog, self.root)
        for field, value in (("effort", "extreme"), ("color", "gray"), ("model", "gpt")):
            broken = copy.deepcopy(catalog)
            broken["roles"]["worker"][field] = value
            with self.assertRaisesRegex(ValueError, "unknown value"):
                schema.validate(broken, self.catalog_schema)
        broken = copy.deepcopy(catalog)
        broken["schema_version"] = 3
        with self.assertRaisesRegex(ValueError, "unknown value"):
            schema.validate(broken, self.catalog_schema)
        catalog["skills"]["lint"] = "missing.md"
        with self.assertRaisesRegex(ValueError, "Missing catalog source"):
            schema.catalog_links(catalog, self.root)
        catalog["skills"] = {}
        catalog["rules"][1]["core"] = False
        with self.assertRaisesRegex(ValueError, "closure"):
            schema.catalog_links(catalog, self.root)

    def test_unknown_feature_and_altered_legacy_floor(self):
        """Capabilities and historical check floors cannot be silently weakened."""
        import readiness
        self.project["features"] = ["imaginary"]
        with self.assertRaises(ValueError):
            schema.project_links(self.project, self.root)
        self.project["features"] = []
        self.project["template"]["kind"] = "django"
        self.project["maturity"]["legacy"] = readiness.migrate_stage("MVP", "django")["legacy"]
        schema.project_links(self.project, self.root)
        self.project["maturity"]["legacy"]["required_checks"] = []
        with self.assertRaisesRegex(ValueError, "floor"):
            schema.project_links(self.project, self.root)

    def test_documentation_directories_allowed_but_artifact_must_be_file(self):
        """ADR/session directories are valid map entries; a directory artifact is not."""
        (self.root / "docs/decisions").mkdir(parents=True)
        self.project["documentation"] = {"decisions": "docs/decisions", "sessions": "docs/sessions"}
        schema.project_links(self.project, self.root)
        self.project["contract"]["artifact"] = "docs/decisions"
        with self.assertRaisesRegex(ValueError, "Invalid destination"):
            schema.project_links(self.project, self.root)
        self.project["contract"]["artifact"] = "vendor/openapi.yml"
        for unsafe in (".ai-runtime/sessions", ".npmrc", "config/secrets.json", "docs/settings.json"):
            self.project["documentation"]["sessions"] = unsafe
            with self.subTest(path=unsafe), self.assertRaises(ValueError):
                schema.project_links(self.project, self.root)

    def test_saved_deployment_profiles(self):
        """P11-3: saved profiles hold target/exposure/data/config files, never run identities."""
        saved = {"target": "staging", "exposure": "private", "data": "synthetic",
                 "config_files": ["deploy/nginx.conf", ".env.example"], "description": "Staging VPS"}
        self.project["deployment"] = {"staging": saved}
        schema.validate(self.project, self.project_schema)
        schema.project_links(self.project, self.root)
        self.assertEqual(list(self.root.iterdir()), [])
        for change in ({"artifact": "sha256:" + "a" * 64}, {"revision": "a" * 40}, {"phase": "pre_deploy"},
                       {"target": "production"}):
            self.project["deployment"] = {"staging": saved | change}
            with self.subTest(change=change), self.assertRaises(ValueError):
                schema.validate(self.project, self.project_schema)
        for name, profile in (("Staging", saved), ("staging", saved | {"config_files": [".env"]}),
                              ("staging", saved | {"config_files": ["../outside.yml"]}),
                              ("staging", saved | {"contract_mode": "mock"})):
            self.project["deployment"] = {name: profile}
            with self.subTest(name=name, profile=profile), self.assertRaises(ValueError):
                schema.project_links(self.project, self.root)
        self.project["template"]["kind"] = "contract"
        self.project["deployment"] = {"mock": saved}
        with self.assertRaisesRegex(ValueError, "artifact/mock"):
            schema.project_links(self.project, self.root)
        self.project["deployment"] = {"mock": saved | {"contract_mode": "mock"}}
        schema.project_links(self.project, self.root)

    def test_contract_optional_only_for_adopted(self):
        """P10-7: an adopted project may omit contract; every other kind still requires it."""
        schema.check_schema(self.project_schema)
        adopted = copy.deepcopy(self.project)
        del adopted["contract"]
        adopted["template"] = {"kind": "adopted", "is_scaffold": False}
        adopted["features"] = []
        schema.validate(adopted, self.project_schema)
        schema.project_links(adopted, self.root)
        for kind in ("react", "django", "contract"):
            candidate = copy.deepcopy(adopted)
            candidate["template"]["kind"] = kind
            with self.subTest(kind=kind):
                with self.assertRaises(ValueError):
                    schema.validate(candidate, self.project_schema)
                # Strażnik w project_links działa także bez walidacji schematu.
                with self.assertRaisesRegex(ValueError, "unless template kind is adopted"):
                    schema.project_links(candidate, self.root)
        # Kontrakt obecny w projekcie "adopted" jest sprawdzany jak dla innych rodzajów.
        adopted["contract"] = copy.deepcopy(self.project["contract"])
        schema.validate(adopted, self.project_schema)
        schema.project_links(adopted, self.root)
        adopted["contract"]["url"] = "https://user:secret@example.invalid/x"
        with self.assertRaises(ValueError):
            schema.project_links(adopted, self.root)


if __name__ == "__main__":
    unittest.main()
