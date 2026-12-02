"""Readiness evidence: identities, bindings, runner results and manual notes (P11 R2)."""

import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from readiness_fixtures import BINDINGS, Project, link  # noqa: E402
import readiness  # noqa: E402
import readiness_evidence as rev  # noqa: E402

SECRET = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


class EvidenceTests(unittest.TestCase):
    """Bind proof to exact identities and refuse secrets without printing them."""

    def setUp(self):
        """Create a committed synthetic project; temporary files only, no DB/network."""
        self.project = Project(self)
        self.root = self.project.root

    def profile(self, **changes):
        """Return the run profile for HEAD with the fixture config (reads config files)."""
        state = rev.revision_state(self.root)
        config, _ = rev.config_identity(self.root, ["deploy/compose.yml", ".env.example"])
        return {"stage": "experiment", "target": "vps_smoke", "kind": "react", "exposure": "private",
                "data": "synthetic", "features": ["frontend"], "phase": "pre_deploy",
                "revision": state["revision"], "artifact": f"git-tree:{state['tree']}", "config": config} | changes

    def bindings(self, document=BINDINGS):
        """Write a bindings document and load it for the react kind."""
        path = self.project.write("custom-bindings.json", json.dumps(document))
        return rev.load_bindings(path, self.root, "react")

    def test_config_identity_tracks_bytes_and_refuses_secret_or_linked_files(self):
        """Any changed byte gives a new identity; secrets, links and gaps are refused."""
        first, manifest = rev.config_identity(self.root, ["deploy/compose.yml", ".env.example"])
        self.assertEqual([item["path"] for item in manifest], [".env.example", "deploy/compose.yml"])
        self.assertEqual(first, rev.config_identity(self.root, [".env.example", "deploy/compose.yml"])[0])
        self.project.write("deploy/compose.yml", "services: {web: {}}\n")
        self.assertNotEqual(first, rev.config_identity(self.root, ["deploy/compose.yml", ".env.example"])[0])
        self.project.write(".env", "TOKEN=x\n")
        self.project.write("secrets/app.yml", "x: 1\n")
        self.project.write("deploy/tls.key", "k\n")
        names = [".env", ".env.production", "secrets/app.yml", "deploy/tls.key",
                 "deploy/missing.yml", "../outside.yml", "/etc/hosts", "deploy\\compose.yml", "deploy"]
        if link(self.root / "deploy/compose.yml", self.root / "deploy/linked.yml"):
            names.append("deploy/linked.yml")
        for name in names:
            with self.subTest(name=name), self.assertRaises(ValueError):
                rev.config_identity(self.root, [name])

    def test_artifact_identities(self):
        """git-tree, file, directory manifest and image identities; unsafe inputs fail."""
        state = rev.revision_state(self.root)
        self.assertEqual(rev.artifact_identity(self.root, "git-tree", state["tree"]), f"git-tree:{state['tree']}")
        image = "image:sha256:" + "d" * 64
        self.assertEqual(rev.artifact_identity(self.root, image, state["tree"]), image)
        self.project.write("dist/index.html", "<html></html>\n")
        self.project.write("dist/assets/app.js", "console.log(1)\n")
        first = rev.artifact_identity(self.root, "dir:dist", state["tree"])
        self.assertEqual(first, rev.artifact_identity(self.root, "dir:dist", state["tree"]))
        self.assertRegex(first, r"^sha256:[0-9a-f]{64}$")
        self.project.write("dist/assets/app.js", "console.log(2)\n")
        self.assertNotEqual(first, rev.artifact_identity(self.root, "dir:dist", state["tree"]))
        self.assertEqual(rev.artifact_identity(self.root, "file:marker.txt", state["tree"]),
                         "sha256:" + rev.sha256_bytes(b"ok\n"))
        self.project.write("dist/.env", "TOKEN=x\n")
        for spec in ("dir:dist", "file:.env", "file:missing", "zip:dist", "image:sha256:abc", "dir:marker.txt"):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                rev.artifact_identity(self.root, spec, state["tree"])
        (self.root / "dist/.env").unlink()
        if link(self.root / "marker.txt", self.root / "dist/link"):
            with self.assertRaises(ValueError):
                rev.artifact_identity(self.root, "dir:dist", state["tree"])

    def test_revision_must_be_exact_clean_head(self):
        """Abbreviated, non-HEAD or dirty revisions are refused; untracked files are allowed."""
        head = self.project.head
        self.project.write("untracked.txt", "x\n")
        self.assertEqual(rev.revision_state(self.root, head)["revision"], head)
        for value in (head[:12], "f" * 40):
            with self.subTest(value=value), self.assertRaises(ValueError):
                rev.revision_state(self.root, value)
        self.project.write("marker.txt", "changed\n")
        with self.assertRaises(ValueError):
            rev.revision_state(self.root)

    def test_bindings_are_validated_against_rules_and_check_catalogs(self):
        """Unknown rules, non-runner rules, unknown checks, wrong kind or shape fail."""
        loaded = self.bindings()
        self.assertEqual(set(loaded["catalogs"]), {"checks/fixture.json"})
        broken = []
        for change in ({"nope": {"catalog": "checks/fixture.json", "checks": ["fixture.ok"]}},
                       {"run_stop": {"catalog": "checks/fixture.json", "checks": ["fixture.ok"]}},
                       {"build": {"catalog": "checks/fixture.json", "checks": ["fixture.unknown"]}},
                       {"build": {"catalog": "checks/missing.json", "checks": ["fixture.ok"]}},
                       {"build": {"catalog": ".env", "checks": ["fixture.ok"]}},
                       {"build": {"catalog": "checks/fixture.json", "checks": []}}):
            document = copy.deepcopy(BINDINGS)
            document["bindings"] |= change
            broken.append(document)
        broken.append(BINDINGS | {"kind": "django"})
        broken.append(BINDINGS | {"extra": True})
        for document in broken:
            with self.subTest(document=document), self.assertRaises((ValueError, OSError)):
                self.bindings(document)

    def mutate(self, document, identifier, status):
        """Return a schema-valid copy of a result with one check's status changed."""
        result = copy.deepcopy(document)
        for check in result["checks"]:
            if check["id"] == identifier:
                if status == "FAIL":
                    check["status"], check["exit_code"] = "FAIL", 7
                else:
                    for key in list(check):
                        if key not in ("id", "mandatory", "argv", "cwd"):
                            del check[key]
                    check["status"] = status
        return result

    def test_runner_result_binds_exact_commit_tree_and_catalog(self):
        """A genuine PASS result proves bound rules; FAIL/NA/missing checks do not."""
        profile = self.profile()
        rows = readiness.checklist(profile)
        loaded = self.bindings()
        result, _ = rev.load_result(self.project.runner_result())
        digest = readiness.load_catalog()[1]
        records, summary = rev.runner_records(profile, rows, loaded, result, "x/result.json", digest)
        self.assertEqual(summary["rules"], {"full_profile": "PASS", "react_bundle_secrets": "PASS",
                                             "react_critical_e2e": "PASS"})
        self.assertTrue(all(record["observed_at"] == result["finished_at"] and record["source"] == "runner"
                            for record in records))
        statuses = {"full_profile": "FAIL", "react_bundle_secrets": "FAIL", "react_critical_e2e": "PASS"}
        failed = rev.runner_records(profile, rows, loaded, self.mutate(result, "fixture.marker", "FAIL"),
                                    "x", digest)[1]["rules"]
        self.assertEqual(failed, statuses)
        for status in ("NOT_APPLICABLE", "NOT_VERIFIED"):
            changed = self.mutate(result, "fixture.marker", status)
            rev.validate(changed, rev.schema_document("check-result.schema.json"))
            self.assertEqual(rev.runner_records(profile, rows, loaded, changed, "x", digest)[1]["rules"]["full_profile"],
                             "NOT_VERIFIED")
        self.assertEqual(rev.rule_status({"a": "PASS"}, ["a", "b"]), "NOT_VERIFIED")
        other = copy.deepcopy(result)
        other["candidate"]["commit"] = "f" * 40
        catalog = copy.deepcopy(result)
        catalog["digests"]["catalog_sha256"] = "0" * 64
        unbound = copy.deepcopy(result)
        unbound["catalog_id"] = "other.catalog"
        for document in (other, catalog, unbound):
            with self.subTest(document=document["catalog_id"]), self.assertRaises(ValueError):
                rev.runner_records(profile, rows, loaded, document, "x", digest)
        with self.assertRaises(ValueError):
            rev.runner_records(self.profile(artifact="git-tree:" + "e" * 40), rows, loaded, result, "x", digest)
        # Reguły spoza checklisty są pomijane jawnie.
        post = self.profile(phase="post_deploy")
        skipped = rev.runner_records(post, readiness.checklist(post), loaded, result, "x", digest)[1]
        self.assertEqual(skipped["rules"], {})
        self.assertEqual(skipped["skipped"], ["full_profile", "react_bundle_secrets", "react_critical_e2e"])

    def test_invalid_result_files_are_refused(self):
        """Schema-invalid, duplicate-key and linked result files never become proof."""
        path = self.project.runner_result()
        document = json.loads(path.read_text(encoding="utf-8"))
        broken = self.project.write("broken.json", json.dumps(document | {"outcome": "MAYBE"}))
        duplicate = self.project.write("duplicate.json", '{"schema_version": 1, "schema_version": 1}')
        names = [broken, duplicate, self.root / "missing.json"]
        if link(path, self.root / "linked.json"):
            names.append(self.root / "linked.json")
        for name in names:
            with self.subTest(name=name.name), self.assertRaises((ValueError, OSError)):
                rev.load_result(name)

    def test_notes_live_in_allowed_places_and_secrets_are_never_printed(self):
        """Notes outside the evidence roots, secret paths/content, binary or huge notes fail."""
        good = "docs/deploy/evidence/sandbox/run_stop.md"
        self.project.write(good, "docker compose up -d\nhealthy\n")
        self.assertEqual(rev.note_path(self.root, good)[0], good)
        self.assertEqual(rev.note_path(self.root, good.replace("/", "\\"))[0], good)
        self.project.write("docs/deploy/evidence/sandbox/token.md", f"line one\nexport TOKEN={SECRET}\n")
        with self.assertRaises(ValueError) as caught:
            rev.note_path(self.root, "docs/deploy/evidence/sandbox/token.md")
        self.assertIn("github-token (line 2)", str(caught.exception))
        self.assertNotIn(SECRET, str(caught.exception))
        self.project.write("docs/notes.md", "x\n")
        self.project.write("docs/deploy/evidence/id_rsa", "x\n")
        self.project.write("docs/deploy/evidence/big.md", "x" * (rev.NOTE_LIMIT + 1))
        (self.root / "docs/deploy/evidence/bin.md").write_bytes(b"a\0b")
        for name in ("docs/notes.md", "docs/deploy/evidence/id_rsa", "docs/deploy/evidence/big.md",
                     "docs/deploy/evidence/bin.md", "docs/deploy/evidence/missing.md",
                     "docs/deploy/evidence/../../marker.txt", "docs/deploy/evidence"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                rev.note_path(self.root, name)

    def test_manual_records_respect_rule_sources(self):
        """Runner/derived sources, foreign sources, unknown roles and times are refused."""
        profile = self.profile()
        rows = {row["id"]: row for row in readiness.checklist(profile)}
        digest = readiness.load_catalog()[1]
        record = rev.manual_record(profile, rows["run_stop"], status="PASS", source="manual",
                                   evidence="docs/deploy/evidence/x.md", recorded_by="deployment-readiness",
                                   observed_at=10, catalog_digest=digest)
        self.assertEqual(record["profile_digest"], readiness.profile_digest(profile))
        post = self.profile(phase="post_deploy")
        derived = {row["id"]: row for row in readiness.checklist(post)}["predeploy_verdict"]
        for rule, source, role, observed in ((rows["run_stop"], "runner", "deployment-readiness", 10),
                                             (rows["run_stop"], "target", "deployment-readiness", 10),
                                             (derived, "manual", "deployment-readiness", 10),
                                             (rows["run_stop"], "manual", "Deployment Readiness", 10),
                                             (rows["run_stop"], "manual", "deployment-readiness", 1.5)):
            with self.subTest(rule=rule["id"], source=source, role=role), self.assertRaises(ValueError):
                rev.manual_record(profile, rule, status="PASS", source=source, evidence="docs/deploy/evidence/x.md",
                                  recorded_by=role, observed_at=observed, catalog_digest=digest)
        merged, replaced = rev.merge_records([record], [record | {"status": "FAIL"}])
        self.assertEqual((len(merged), merged[0]["status"], replaced), (1, "FAIL", ["run_stop"]))


if __name__ == "__main__":
    unittest.main()
