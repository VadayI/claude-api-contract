"""Behavioral acceptance fixtures for maturity and deployment readiness (catalog v2)."""

import copy
import hashlib
import itertools
import json
import subprocess
import sys
from pathlib import Path
import unittest
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/ai"))
from readiness import (CATALOG, PHASES, checklist, compose, load_catalog, matches, migrate_stage,
                       profile_digest, validate_saved, verdict)

ROOT = Path(__file__).resolve().parents[1]
CATALOG_V1 = ROOT / "tests/fixtures/readiness/catalog-v1.json"
REVISION = "a" * 40
ARTIFACT = "git-tree:" + "b" * 40
CONFIG = "sha256:" + "c" * 64
STAGES = ("experiment", "poc", "prototype", "mvp", "beta", "production")
TARGETS = ("vps_smoke", "demo", "staging", "live")
# Mapowanie v1 → v2: zbiorcze reguły stosów rozbito na reguły szczegółowe (P11-7).
SPLIT = {"react_ui": {"react_bundle_secrets", "react_critical_e2e", "react_api_target", "react_spa_routing",
                      "react_cache_assets", "react_previous_build", "react_auth_cors"},
         "django_deploy": {"django_check_deploy", "django_app_server", "django_database",
                           "django_static_media", "django_permissions", "django_conformance"},
         "contract_examples": {"contract_drift", "contract_lint_examples", "contract_registry", "contract_breaking_pin"},
         "mock_safety": {"mock_image_health", "mock_access_control", "mock_safe_examples"}}


class ReadinessTests(unittest.TestCase):
    """Resolve all profiles and prevent missing or stale evidence becoming ready."""

    def profile(self, **overrides):
        """Return an isolated valid run profile; kwargs override fields, no I/O or DB."""
        return dict(stage="experiment", target="vps_smoke", kind="react",
                    exposure="private", data="synthetic", features=[], phase="pre_deploy",
                    revision=REVISION, artifact=ARTIFACT, config=CONFIG) | overrides

    def evidence(self, profile, observed_at=1000):
        """Create bound PASS records for non-derived rules; returns records, no I/O/DB."""
        return [{"id": item["id"], "status": "PASS", "source": item["proof"]["sources"][0],
                 "artifact": profile["artifact"], "config": profile["config"],
                 "phase": profile["phase"], "revision": profile["revision"],
                 "observed_at": observed_at, "profile_digest": profile_digest(profile),
                 "catalog_digest": hashlib.sha256(CATALOG.read_bytes()).hexdigest(),
                 "evidence": "docs/deploy/evidence/check.md"}
                for item in checklist(profile) if item["proof"]["sources"] != ["derived"]]

    def predeploy(self, post, now=1000, **changes):
        """Return the pre-deploy verdict for a post-deploy profile; catalog read only."""
        before = post | {"phase": "pre_deploy"} | changes
        return verdict(before, self.evidence(before, now), now=now)

    def ids(self, profile):
        """Return applicable rule IDs; catalog read only, no DB."""
        return {row["id"] for row in checklist(profile)}

    def test_all_profiles_in_both_phases_are_deterministic(self):
        """Check 6 x 4 x 2 phases without deployments; no side effects or DB access."""
        for stage, target in itertools.product(STAGES, TARGETS):
            with self.subTest(stage=stage, target=target):
                before = self.profile(stage=stage, target=target)
                rows = checklist(before)
                self.assertEqual(rows, checklist(copy.deepcopy(before)))
                ids = {row["id"] for row in rows}
                self.assertTrue({"full_profile", "contract_integrity", "secrets_config", "build",
                                 "startup_health", "run_stop", "review"} <= ids)
                self.assertFalse({"target_smoke", "predeploy_verdict", "tls_ingress"} & ids)
                self.assertEqual(verdict(before, self.evidence(before), now=1000)["verdict"], "READY")
                after = before | {"phase": "post_deploy"}
                post_ids = self.ids(after)
                self.assertTrue({"predeploy_verdict", "target_smoke", "react_auth_cors"} <= post_ids)
                self.assertNotIn("full_profile", post_ids)
                result = verdict(after, self.evidence(after), predeploy=self.predeploy(after), now=1000)
                self.assertEqual(result["verdict"], "READY")

    def test_failure_precedes_missing_evidence(self):
        """Known mandatory failure wins over missing evidence; no I/O or DB use."""
        profile = self.profile()
        evidence = self.evidence(profile)[:1]
        evidence[0]["status"] = "FAIL"
        self.assertEqual(verdict(profile, evidence, now=1000)["verdict"], "NOT_READY")
        self.assertEqual(verdict(profile, [], now=1000)["verdict"], "NOT_VERIFIED")

    def test_changed_identity_phase_or_expired_evidence_is_missing(self):
        """Reject stale bindings/timestamps; no side effects or DB interaction."""
        profile = self.profile()
        for field, value in (("artifact", "sha256:" + "d" * 64), ("config", "sha256:" + "e" * 64),
                             ("revision", "f" * 40), ("phase", "post_deploy"), ("observed_at", 9999999)):
            records = self.evidence(profile)
            records[0][field] = value
            with self.subTest(field=field):
                self.assertEqual(verdict(profile, records, now=1000)["verdict"], "NOT_VERIFIED")
        self.assertEqual(verdict(profile, self.evidence(profile), now=1000000)["verdict"], "NOT_VERIFIED")
        for change in ({"revision": "f" * 40}, {"artifact": "image:sha256:" + "d" * 64}, {"config": "sha256:" + "e" * 64}):
            with self.subTest(change=change):
                self.assertEqual(verdict(profile | change, self.evidence(profile), now=1000)["verdict"], "NOT_VERIFIED")

    def test_public_real_poc_with_database_requires_access_and_restore(self):
        """Exposure/data activate protection regardless of stage; no I/O or DB."""
        risky = self.profile(stage="poc", exposure="public", data="real", features=["persistence"])
        self.assertTrue({"access_control", "backup_restore", "data_handling", "migration_plan"} <= self.ids(risky))
        self.assertIn("tls_ingress", self.ids(risky | {"phase": "post_deploy"}))
        smoke_ids = self.ids(self.profile())
        self.assertFalse({"load_failures", "backup_restore", "access_control"} & smoke_ids)

    def test_unknown_or_incomplete_profiles_never_pass(self):
        """Reject unknown settings instead of skipping checks; no I/O or DB use."""
        for field, value in (("stage", "unknown"), ("target", "unknown"), ("kind", "unknown"),
                             ("exposure", ""), ("data", ""), ("features", ["imagined"]),
                             ("artifact", ""), ("artifact", "sha256:fixture"), ("config", ""),
                             ("config", "git-tree:" + "b" * 40), ("revision", ""), ("revision", "abc"),
                             ("contract_mode", "mock"), ("unexpected", "x")):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                checklist(self.profile(**{field: value}))
        with self.assertRaises(ValueError):
            checklist({key: value for key, value in self.profile().items() if key != "revision"})

    def test_legacy_mapping_preserves_floor_and_unknown_is_unresolved(self):
        """Preserve old taxonomy and required checks; no filesystem or DB effects."""
        for legacy, stage in (("demo", "prototype"), ("prototype", "prototype"),
                              ("PoC", "poc"), ("MVP", "mvp"), ("production", "production"), ("other", "mvp")):
            with self.subTest(legacy=legacy):
                migration = migrate_stage(legacy, "django")
                self.assertEqual(migration["stage"], stage)
                profile = self.profile(kind="django", stage=stage, legacy=migration["legacy"])
                self.assertTrue(set(migration["legacy"]["required_checks"]) <= self.ids(profile))
        self.assertIsNone(migrate_stage("mystery", "django")["stage"])

    def test_legacy_floor_cannot_be_silently_removed(self):
        """Assert a claimed migration cannot strip required checks; no I/O or DB."""
        migration = migrate_stage("production", "django")
        migration["legacy"]["required_checks"] = []
        with self.assertRaises(ValueError):
            checklist(self.profile(kind="django", stage="experiment", legacy=migration["legacy"]))

    def test_post_deploy_requires_target_smoke_and_bound_predeploy_verdict(self):
        """Local or pre-deploy evidence cannot prove the deployed host; no network or DB."""
        before = self.profile()
        after = self.profile(phase="post_deploy")
        self.assertNotIn("target_smoke", self.ids(before))
        self.assertIn("target_smoke", self.ids(after))
        self.assertEqual(verdict(after, self.evidence(before), predeploy=self.predeploy(after), now=1000)["verdict"], "NOT_VERIFIED")
        missing = verdict(after, self.evidence(after), now=1000)
        self.assertEqual(missing["verdict"], "NOT_VERIFIED")
        self.assertIn({"id": "predeploy_verdict", "reason": "predeploy_missing"},
                      [{"id": row["id"], "reason": row["reason"]} for row in missing["checks"]])

    def test_predeploy_verdict_binding_freshness_and_outcome(self):
        """Only a fresh READY pre-deploy verdict of the same run passes; no I/O or DB."""
        after = self.profile(phase="post_deploy")
        records = self.evidence(after)
        def outcome(predeploy, now=1000):
            return {row["id"]: row for row in verdict(after, records, predeploy=predeploy, now=now)["checks"]}["predeploy_verdict"]
        self.assertEqual(outcome(self.predeploy(after))["status"], "PASS")
        self.assertEqual(outcome(self.predeploy(after, config="sha256:" + "e" * 64))["reason"], "predeploy_binding")
        self.assertEqual(outcome(self.predeploy(after, target="live"))["reason"], "predeploy_binding")
        self.assertEqual(outcome(self.predeploy(after), now=1000 + 86401)["reason"], "predeploy_stale")
        failing = self.predeploy(after)
        failing["verdict"] = "NOT_READY"
        self.assertEqual(outcome(failing)["status"], "FAIL")
        self.assertEqual(verdict(after, records, predeploy=failing, now=1000)["verdict"], "NOT_READY")
        unverified = verdict(after | {"phase": "pre_deploy"}, [], now=1000)
        self.assertEqual(outcome(unverified)["reason"], "predeploy_not_verified")
        forged = self.predeploy(after) | {"deployment_performed": True}
        self.assertEqual(outcome(forged)["reason"], "predeploy_binding")
        with self.assertRaises(ValueError):
            verdict(after, records, predeploy={"verdict": "READY"}, now=1000)
        record = dict(records[0], id="predeploy_verdict")
        with self.assertRaises(ValueError):
            verdict(after, records + [record], predeploy=self.predeploy(after), now=1000)

    def test_optional_limitation_cannot_hide_mandatory_skip(self):
        """Only optional failure becomes a limitation; no side effects or DB access."""
        profile = self.profile(stage="mvp")
        records = self.evidence(profile)
        for record in records:
            if record["id"] == "risk_review":
                record["status"] = "NOT_VERIFIED"
        self.assertEqual(verdict(profile, records, now=1000)["verdict"], "READY_WITH_LIMITATIONS")
        records[0]["status"] = "NOT_APPLICABLE"
        self.assertEqual(verdict(profile, records, now=1000)["verdict"], "NOT_VERIFIED")

    def test_wrong_evidence_source_is_not_proof(self):
        """A manual note cannot replace a runner-only requirement; no I/O or DB."""
        profile = self.profile()
        records = self.evidence(profile)
        for record in records:
            if record["id"] == "full_profile":
                record["source"] = "manual"
        rows = {row["id"]: row for row in verdict(profile, records, now=1000)["checks"]}
        self.assertEqual((rows["full_profile"]["status"], rows["full_profile"]["reason"]), ("NOT_VERIFIED", "source"))
        with self.assertRaises(ValueError):
            verdict(profile, [records[0] | {"source": "derived"}], now=1000)

    def test_contract_artifact_and_mock_specialization(self):
        """Artifact profiles select consumer checks, not server proof; no I/O/DB."""
        artifact = self.profile(kind="contract", contract_mode="artifact")
        ids = self.ids(artifact)
        self.assertTrue({"contract_drift", "contract_lint_examples", "contract_registry", "contract_breaking_pin"} <= ids)
        self.assertFalse({"startup_health", "run_stop", "mock_image_health", "react_bundle_secrets"} & ids)
        post = self.ids(artifact | {"phase": "post_deploy"})
        self.assertIn("consumer_artifact", post)
        self.assertFalse({"target_smoke", "tls_ingress"} & post)
        mock = self.ids(self.profile(kind="contract", contract_mode="mock", exposure="public"))
        self.assertTrue({"mock_image_health", "mock_access_control", "mock_safe_examples", "startup_health"} <= mock)
        with self.assertRaises(ValueError):
            checklist(self.profile(kind="contract"))

    def test_stack_checklists(self):
        """Each stack gets its own detailed requirements; catalog read only, no DB."""
        react = self.ids(self.profile())
        django = self.ids(self.profile(kind="django"))
        self.assertTrue(SPLIT["react_ui"] - {"react_auth_cors"} <= react)
        self.assertTrue(SPLIT["django_deploy"] <= django)
        self.assertFalse({rule for rule in react if rule.startswith("django_")})
        adopted = self.ids(self.profile(kind="adopted"))
        self.assertIn("adopted_stack", adopted)
        self.assertFalse(adopted & set().union(*SPLIT.values()))

    def test_target_stage_and_catalog_changes_invalidate_proof(self):
        """Reject evidence from different requirements or targets; no DB."""
        profile = self.profile()
        records = self.evidence(profile)
        for change in ({"target": "live"}, {"stage": "production"}, {"exposure": "public"}):
            self.assertEqual(verdict(profile | change, records, now=1000)["verdict"], "NOT_VERIFIED")
        records[0]["catalog_digest"] = "old-catalog"
        self.assertEqual(verdict(profile, records, now=1000)["verdict"], "NOT_VERIFIED")

    def test_duplicate_incomplete_and_secret_evidence_rejected(self):
        """Ambiguous, incomplete or secret-path proof is invalid, without reading it."""
        profile = self.profile()
        records = self.evidence(profile)
        with self.assertRaises(ValueError):
            verdict(profile, records + records[:1], now=1000)
        for path in ("../escape", "C:/secret", "/abs/x", ".env", "reports/.env.production", "secrets/key",
                     ".git/config", "a//b", "", "Credentials/x"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                verdict(profile, [records[0] | {"evidence": path}], now=1000)
        for broken in ({"source": "imagined"}, {"status": "MAYBE"}, {"extra": 1}, {"recorded_by": ""}):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                verdict(profile, [records[0] | broken], now=1000)
        incomplete = {key: value for key, value in records[0].items() if key != "revision"}
        with self.assertRaises(ValueError):
            verdict(profile, [incomplete], now=1000)
        allowed = [records[0] | {"evidence": ".ai-runtime/readiness/run/x.json", "recorded_by": "deployment-readiness"}]
        self.assertEqual(verdict(profile, allowed, now=1000)["verdict"], "NOT_VERIFIED")

    def test_verdict_shape(self):
        """Verdict v2 carries phase, time, reasons and expiry; catalog read only."""
        profile = self.profile()
        result = verdict(profile, self.evidence(profile), now=1500)
        self.assertEqual((result["schema_version"], result["phase"], result["evaluated_at"]), (2, "pre_deploy", 1500))
        self.assertIs(result["deployment_performed"], False)
        row = result["checks"][0]
        self.assertEqual(set(row), {"id", "mandatory", "status", "reason", "source", "evidence", "observed_at", "expires_at"})
        self.assertEqual(row["expires_at"], 1000 + 86400)
        empty = verdict(profile, [], now=1500.7)
        self.assertEqual(empty["evaluated_at"], 1500)
        self.assertEqual(set(empty["checks"][0]), {"id", "mandatory", "status", "reason"})

    def test_outputs_match_bundled_schemas(self):
        """Evidence, verdict and bindings documents satisfy their schemas; reads only."""
        import schema
        def load(name):
            document = schema.load_json(ROOT / f"templates/ai/schemas/{name}.schema.json")
            schema.check_schema(document)
            return document
        evidence_schema, verdict_schema, bindings_schema = (load(name) for name in (
            "readiness-evidence", "readiness-verdict", "readiness-bindings"))
        after = self.profile(phase="post_deploy")
        records = self.evidence(after)
        schema.validate(records, evidence_schema)
        for result in (verdict(after, records, predeploy=self.predeploy(after), now=1000),
                       verdict(after, [], now=1000.5), self.predeploy(after)):
            schema.validate(result, verdict_schema)
        for broken in ({"source": "derived"}, {"observed_at": 1.5}, {"artifact": "sha256:x"}, {"extra": 1}):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                schema.validate([records[0] | broken], evidence_schema)
        bindings = {"schema_version": 1, "kind": "react",
                    "bindings": {"full_profile": {"catalog": "templates/ai/checks/react.json", "checks": ["react.build"]}}}
        schema.validate(bindings, bindings_schema)
        for broken in ({"bindings": {}}, {"kind": "vue"},
                       {"bindings": {"build": {"catalog": "x.json", "checks": []}}}):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                schema.validate(bindings | broken, bindings_schema)

    def test_malformed_catalog_cannot_silently_remove_a_requirement(self):
        """Reject malformed rules and old catalogs; temporary file writes, no DB."""
        mutations = ({"when": []}, {"ttl_seconds": True}, {"when": [{"stage": []}]},
                     {"when": [{"kind": ["react"]}]}, {"severity": "advisory"},
                     {"proof": {"sources": ["imagined"], "hint": "x"}},
                     {"proof": {"sources": ["derived", "manual"], "hint": "x"}},
                     {"proof": {"sources": ["manual"], "hint": ""}}, {"environment": "local"})
        for mutation in mutations:
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory:
                catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
                catalog["rules"][0].update(mutation)
                path = Path(directory) / "catalog.json"
                path.write_text(json.dumps(catalog), encoding="utf-8")
                with self.assertRaises(ValueError):
                    checklist(self.profile(), path)
        with self.assertRaises(ValueError):
            checklist(self.profile(), CATALOG_V1)

    def test_catalog_v2_keeps_every_v1_requirement(self):
        """No v1 requirement disappears for any profile (no implicit downgrade)."""
        v1 = json.loads(CATALOG_V1.read_text(encoding="utf-8"))["rules"]
        v2, _ = load_catalog()
        v2_ids = {row["id"] for row in v2}
        mapping = {row["id"]: SPLIT.get(row["id"], {row["id"]}) for row in v1}
        self.assertTrue(all(targets <= v2_ids for targets in mapping.values()))
        def applicable(rules, profile):
            return {row["id"] for row in rules if any(matches(w, profile) for w in row["when"])
                    and not any(matches(u, profile) for u in row["unless"])}
        kinds = [("react", None), ("django", None), ("adopted", None), ("contract", "artifact"), ("contract", "mock")]
        features = ("persistence", "workers", "auth", "integrations")
        for stage, target, exposure, data, (kind, mode) in itertools.product(
                STAGES, TARGETS, ("local", "private", "public"), ("synthetic", "real", "sensitive"), kinds):
            for size in range(len(features) + 1):
                for chosen in itertools.combinations(features, size):
                    base = self.profile(stage=stage, target=target, exposure=exposure, data=data,
                                        kind=kind, features=list(chosen))
                    if mode:
                        base["contract_mode"] = mode
                    old = set().union(*(applicable(v1, base | {"phase": phase}) for phase in PHASES))
                    new = set().union(*(applicable(v2, base | {"phase": phase}) for phase in PHASES))
                    lost = {rule for rule in old if not mapping[rule] & new}
                    self.assertFalse(lost, (base, lost))

    def test_saved_profiles_hold_no_run_identity(self):
        """Saved deployment profiles reject run identities and secret paths; no I/O."""
        saved = {"target": "staging", "exposure": "private", "data": "synthetic",
                 "config_files": ["docker-compose.staging.yml", ".env.example"]}
        validate_saved(saved, "django")
        for change in ({"revision": REVISION}, {"artifact": ARTIFACT}, {"phase": "pre_deploy"},
                       {"stage": "mvp"}, {"contract_mode": "mock"}, {"target": "prod"},
                       {"config_files": [".env"]}, {"config_files": ["../x"]}, {"config_files": ["a\\b"]},
                       {"config_files": ["secrets/db"]}, {"config_files": ["a", "a"]}, {"config_files": "x"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_saved(saved | change, "django")
        with self.assertRaises(ValueError):
            validate_saved(saved, "contract")
        validate_saved(saved | {"contract_mode": "artifact"}, "contract")

    def test_compose_from_project(self):
        """Compose a run profile from project.json; no I/O, DB or network."""
        legacy = migrate_stage("MVP", "django")["legacy"]
        project = {"template": {"kind": "django"}, "maturity": {"stage": "mvp", "legacy": legacy},
                   "features": ["workers", "persistence"],
                   "deployment": {"staging": {"target": "staging", "exposure": "private", "data": "synthetic", "config_files": []}}}
        profile = compose(project, "staging", phase="pre_deploy", revision=REVISION, artifact=ARTIFACT, config=CONFIG)
        self.assertEqual(profile, self.profile(kind="django", stage="mvp", target="staging",
                                               features=["persistence", "workers"], legacy=legacy))
        for name in ("missing", "Bad Name"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                compose(project, name, phase="pre_deploy", revision=REVISION, artifact=ARTIFACT, config=CONFIG)
        with self.assertRaises(ValueError):
            compose(project, "staging", phase="pre_deploy", revision="HEAD", artifact=ARTIFACT, config=CONFIG)
        unresolved = copy.deepcopy(project)
        unresolved["maturity"] = {}
        with self.assertRaises(ValueError):
            compose(unresolved, "staging", phase="pre_deploy", revision=REVISION, artifact=ARTIFACT, config=CONFIG)

    def test_cli_exit_codes(self):
        """CLI returns 0 for a checklist, 2 for NOT_VERIFIED or bad input; temp files only."""
        script = ROOT / "scripts/ai/readiness.py"
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory) / "profile.json"
            evidence = Path(directory) / "evidence.json"
            profile.write_text(json.dumps(self.profile()), encoding="utf-8")
            evidence.write_text("[]", encoding="utf-8")
            def run(*args):
                return subprocess.run([sys.executable, str(script), str(profile), *args],
                                      capture_output=True, text=True, check=False).returncode
            self.assertEqual(run(), 0)
            self.assertEqual(run("--evidence", str(evidence), "--now", "1000"), 2)
            self.assertEqual(run("--predeploy", str(evidence)), 2)


if __name__ == "__main__":
    unittest.main()
