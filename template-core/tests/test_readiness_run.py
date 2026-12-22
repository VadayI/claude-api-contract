"""Readiness run CLI: plan, ingest, evidence, verdict, profiles and maturity (P11 R2)."""

import copy
import json
import os
from pathlib import Path
import shlex
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from readiness_fixtures import BINDINGS, PROJECT, Project  # noqa: E402
import readiness  # noqa: E402

SECRET = "AKIA" + "ABCDEFGHIJKLMNOP"
FULL = copy.deepcopy(BINDINGS)
FULL["bindings"]["contract_integrity"] = {"catalog": "checks/fixture.json", "checks": ["fixture.ok"]}


class RunTests(unittest.TestCase):
    """End-to-end runs in disposable Git projects; no network, Docker or database."""

    def setUp(self):
        """Create the committed fixture project with complete runner bindings."""
        self.project = Project(self, bindings=FULL)
        self.root = self.project.root

    def record_all(self, run: str, source: str = "manual", status: str = "PASS", now: int | None = None) -> None:
        """Write a note and record every non-runner, non-derived checklist rule of a run."""
        rows = json.loads((self.root / f".ai-runtime/readiness/{run}/checklist.json").read_text(encoding="utf-8"))
        for row in rows:
            sources = [item for item in row["proof"]["sources"] if item in ("manual", "target")]
            if not sources or row["id"] in self.runner_proven(run):
                continue
            note = f"docs/deploy/evidence/sandbox/{row['id']}.md"
            self.project.write(note, f"{row['id']}: reviewed output\n")
            chosen = source if source in sources else sources[0]
            extra = ["--now", str(now)] if now is not None else []
            code, result = self.project.cli("add-evidence", "--run", run, "--rule", row["id"], "--source", chosen,
                                            "--status", status, "--note", note, "--recorded-by",
                                            "deployment-readiness", *extra)
            self.assertEqual(code, 0, result)

    def runner_proven(self, run: str) -> set[str]:
        """Rule IDs already proven by runner records in the run's evidence."""
        path = self.root / f".ai-runtime/readiness/{run}/evidence.json"
        records = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
        return {record["id"] for record in records if record["source"] == "runner"}

    def ingest(self, run: str, result: Path, source: str = "local") -> tuple[int, object]:
        """Ingest a runner result into a run."""
        return self.project.cli("ingest-runner", "--run", run, "--result", str(result), "--source", source)

    def test_pre_and_post_deploy_flow(self):
        """Runner + manual proof give READY; post-deploy reads the bound pre-deploy verdict."""
        pre = self.project.plan()
        self.assertEqual(pre["profile"]["revision"], self.project.head)
        code, ingested = self.ingest(pre["run"], self.project.runner_result())
        self.assertEqual(code, 0, ingested)
        self.assertEqual(set(ingested["rules"].values()), {"PASS"})
        code, verdict = self.project.cli("verdict", "--run", pre["run"])
        self.assertEqual((code, verdict["status"]), (2, "NOT_VERIFIED"))
        self.record_all(pre["run"])
        code, verdict = self.project.cli("verdict", "--run", pre["run"])
        self.assertEqual((code, verdict["status"], verdict["missing"]), (0, "READY", []), verdict)
        stored = json.loads((self.root / verdict["verdict"]).read_text(encoding="utf-8"))
        self.assertFalse(stored["deployment_performed"])
        post = self.project.plan("post_deploy")
        self.assertNotEqual(post["run"], pre["run"])
        code, verdict = self.project.cli("verdict", "--run", post["run"])
        self.assertEqual(verdict["status"], "NOT_VERIFIED")
        self.assertNotIn("predeploy_verdict", [item["id"] for item in verdict["missing"]])
        self.assertEqual(verdict["predeploy"], f".ai-runtime/readiness/{pre['run']}/verdict.json")
        self.record_all(post["run"], source="target")
        code, verdict = self.project.cli("verdict", "--run", post["run"])
        self.assertEqual((code, verdict["status"]), (0, "READY"), verdict)
        # Bez werdyktu pre-deploy post-deploy pozostaje NOT_VERIFIED.
        (self.root / f".ai-runtime/readiness/{pre['run']}/verdict.json").unlink()
        code, verdict = self.project.cli("verdict", "--run", post["run"])
        self.assertEqual((code, verdict["missing"]), (2, [{"id": "predeploy_verdict", "reason": "predeploy_missing"}]))

    def test_failed_check_makes_not_ready(self):
        """A failing bound runner check is FAIL (exit 1) and the verdict NOT_READY."""
        self.project.write("marker.txt", "broken\n")
        self.project.commit("break marker")
        run = self.project.plan()["run"]
        code, ingested = self.ingest(run, self.project.runner_result(), "github")
        self.assertEqual((code, ingested["status"], ingested["rules"]["react_bundle_secrets"]), (1, "FAIL", "FAIL"))
        self.assertTrue(ingested["result"].endswith("runner-github-fixture.readiness.json"))
        self.record_all(run)
        code, verdict = self.project.cli("verdict", "--run", run)
        self.assertEqual((code, verdict["status"]), (1, "NOT_READY"))
        self.assertIn("react_bundle_secrets", verdict["blockers"])

    def test_identity_changes_open_new_runs_and_old_results_are_refused(self):
        """Config or revision changes give a new run; a result for an old commit is refused."""
        self.project.write("docs/project-state/project.json", json.dumps(
            PROJECT | {"deployment": {"sandbox": PROJECT["deployment"]["sandbox"] | {
                "config_files": ["deploy/compose.yml", "deploy/local.conf"]}}}, indent=2) + "\n")
        self.project.commit("local config")
        self.project.write("deploy/local.conf", "listen 80;\n")
        first = self.project.plan()
        result = self.project.runner_result()
        self.record_all(first["run"])
        self.assertEqual(self.project.plan()["run"], first["run"])
        evidence = self.root / first["dir"] / "evidence.json"
        self.assertTrue(evidence.is_file())
        self.project.write("deploy/local.conf", "listen 8080;\n")
        changed = self.project.plan()
        self.assertNotEqual(changed["run"], first["run"])
        self.assertNotEqual(changed["profile"]["config"], first["profile"]["config"])
        code, verdict = self.project.cli("verdict", "--run", changed["run"])
        self.assertEqual(verdict["counts"], {"NOT_VERIFIED": len(json.loads(
            (self.root / changed["dir"] / "checklist.json").read_text(encoding="utf-8")))})
        self.project.write("ok.py", "raise SystemExit(0)  # changed\n")
        self.project.commit("new revision")
        newer = self.project.plan()
        code, error = self.ingest(newer["run"], result)
        self.assertEqual(code, 2)
        self.assertIn("another commit", error)
        self.assertFalse((self.root / newer["dir"] / "evidence.json").exists())

    def test_plan_stops_on_dirty_tree_unknown_profile_and_legacy_maturity(self):
        """Plans never run against modified sources, missing profiles or legacy-only maturity."""
        self.project.write("marker.txt", "dirty\n")
        code, error = self.project.cli("plan", "--profile", "sandbox", "--phase", "pre_deploy")
        self.assertEqual(code, 2)
        self.assertIn("modified", error)
        self.project.write("marker.txt", "ok\n")
        code, stop = self.project.cli("plan", "--profile", "missing", "--phase", "pre_deploy")
        self.assertEqual((code, stop["status"], stop["profiles"]), (2, "STOP", ["sandbox"]))
        legacy = {key: value for key, value in PROJECT.items() if key != "maturity"}
        self.project.write("docs/project-state/project.json", json.dumps(legacy, indent=2) + "\n")
        self.project.write("docs/PROJECT.md", "# P\n\n**Maturity stage:** MVP <!-- scales -->\n")
        self.project.commit("legacy maturity")
        code, stop = self.project.cli("plan", "--profile", "sandbox", "--phase", "pre_deploy")
        self.assertEqual((code, stop["status"]), (2, "STOP"))
        proposal = stop["maturity_migration"]
        self.assertEqual(proposal["status"], "PROPOSED")
        self.assertEqual(proposal["proposal"]["maturity"], {"stage": "mvp", "legacy": readiness.migrate_stage("MVP", "react")["legacy"]})
        code, migrated = self.project.cli("migrate-maturity")
        self.assertEqual((code, migrated["status"]), (0, "PROPOSED"))
        self.assertEqual(json.loads((self.root / "docs/project-state/project.json").read_text(encoding="utf-8")), legacy)
        self.project.write("docs/PROJECT.md", "**Maturity stage:** <demo | prototype | MVP>\n")
        code, migrated = self.project.cli("migrate-maturity")
        self.assertEqual((code, migrated["status"]), (2, "UNRESOLVED"))

    def test_migrate_maturity_is_current_for_a_resolved_project(self):
        """A project that already states its stage needs no migration."""
        code, migrated = self.project.cli("migrate-maturity")
        self.assertEqual((code, migrated["status"], migrated["maturity"]), (0, "CURRENT", {"stage": "experiment"}))

    def test_save_profile_shows_diff_and_writes_only_with_consent(self):
        """Without --yes nothing is written; secrets, contract mode on react and bad names fail."""
        path = self.root / "docs/project-state/project.json"
        before = path.read_bytes()
        args = ("save-profile", "--name", "staging", "--target", "staging", "--exposure", "private",
                "--data", "synthetic", "--config-file", "deploy/compose.yml")
        code, proposed = self.project.cli(*args)
        self.assertEqual((code, proposed["status"], proposed["written"]), (0, "PROPOSED", False))
        self.assertIn('+    "staging": {', proposed["diff"])
        self.assertEqual(path.read_bytes(), before)
        code, written = self.project.cli(*args, "--yes")
        self.assertEqual((code, written["status"]), (0, "WRITTEN"))
        saved = json.loads(path.read_text(encoding="utf-8"))["deployment"]["staging"]
        self.assertEqual(saved, {"target": "staging", "exposure": "private", "data": "synthetic",
                                 "config_files": ["deploy/compose.yml"]})
        self.assertEqual(self.project.cli(*args, "--yes")[1]["status"], "UNCHANGED")
        self.project.write(".env", "TOKEN=x\n")
        for extra in (("--config-file", ".env"), ("--config-file", "deploy/missing.yml"),
                      ("--contract-mode", "mock")):
            with self.subTest(extra=extra):
                self.assertEqual(self.project.cli(*args, *extra, "--yes")[0], 2)
        bad = list(args)
        bad[2] = "Staging!"
        self.assertEqual(self.project.cli(*bad)[0], 2)

    def test_add_evidence_rejections_do_not_leak_secrets(self):
        """Secret notes, notes elsewhere, foreign rules and sources are refused."""
        run = self.project.plan()["run"]
        note = "docs/deploy/evidence/sandbox/run_stop.md"
        self.project.write(note, f"key={SECRET}\n")
        base = ("add-evidence", "--run", run, "--recorded-by", "deployment-readiness", "--status", "PASS")
        code, error = self.project.cli(*base, "--rule", "run_stop", "--source", "manual", "--note", note)
        self.assertEqual(code, 2)
        self.assertNotIn(SECRET, error)
        self.assertIn("aws-access-key", error)
        self.project.write("notes/run_stop.md", "ok\n")
        for rule, source, path in (("run_stop", "manual", "notes/run_stop.md"),
                                   ("target_smoke", "target", note), ("review", "target", note)):
            self.project.write(note, "ok\n")
            with self.subTest(rule=rule, path=path):
                self.assertEqual(self.project.cli(*base, "--rule", rule, "--source", source, "--note", path)[0], 2)
        self.assertFalse((self.root / f".ai-runtime/readiness/{run}/evidence.json").exists())
        self.assertEqual(self.project.cli("verdict", "--run", "../escape")[0], 2)

    def test_rendered_commands_never_record_outcomes_on_their_own(self):
        """Evidence commands are commented templates; the runner and verdict lines run."""
        summary = self.project.plan()
        run = self.root / summary["dir"]
        bash = (run / "commands.sh").read_text(encoding="utf-8")
        powershell = (run / "commands.ps1").read_text(encoding="utf-8")
        live = [line for line in bash.splitlines() if line and not line.startswith("#")]
        self.assertTrue(any("runner.py" in line and self.project.head in line for line in live))
        # Polecenia używają interpretera, którym uruchomiono plan (nie systemowego python3).
        expected = shlex.quote(sys.executable) if os.name != "nt" else "python3"
        self.assertTrue(all(line.startswith(expected + " ") for line in live
                            if not line.startswith(("set ", "#!"))), live)
        self.assertFalse(any("add-evidence" in line for line in live))
        self.assertIn("--status <PASS|FAIL|NOT_APPLICABLE>", bash)
        self.assertTrue(all(line.startswith(("& ", "$ErrorActionPreference")) for line in powershell.splitlines()
                            if line and not line.startswith("#")))
        self.assertEqual(json.loads((run / "profile.json").read_text(encoding="utf-8")), summary["profile"])

    def test_note_digest_is_pinned_and_rechecked(self):
        """P12-16: a changed note or a record without note_sha256 turns the rule NOT_VERIFIED."""
        pre = self.project.plan()
        self.assertEqual(self.ingest(pre["run"], self.project.runner_result())[0], 0)
        self.record_all(pre["run"])
        code, verdict = self.project.cli("verdict", "--run", pre["run"])
        self.assertEqual(code, 0, verdict)
        path = self.root / f".ai-runtime/readiness/{pre['run']}/evidence.json"
        records = json.loads(path.read_text(encoding="utf-8"))
        manual = [record for record in records if record["source"] in ("manual", "target")]
        self.assertTrue(all(len(record["note_sha256"]) == 64 for record in manual))
        changed, unpinned = manual[0], manual[1]
        self.project.write(changed["evidence"], "edited after recording\n")
        for record in records:
            if record["id"] == unpinned["id"]:
                record.pop("note_sha256")
        path.write_text(json.dumps(records), encoding="utf-8")
        code, verdict = self.project.cli("verdict", "--run", pre["run"])
        self.assertEqual(code, 2, verdict)
        self.assertIn({"id": changed["id"], "reason": "note_changed"}, verdict["missing"])
        self.assertIn({"id": unpinned["id"], "reason": "note_unpinned"}, verdict["missing"])
        (self.root / changed["evidence"]).unlink()
        code, verdict = self.project.cli("verdict", "--run", pre["run"])
        self.assertIn({"id": changed["id"], "reason": "note_changed"}, verdict["missing"])

    def test_target_commands_render_as_comments(self):
        """P12-16: bindings v2 stack commands appear as commented steps for their shell."""
        bindings = copy.deepcopy(FULL)
        bindings["schema_version"] = 2
        bindings["target_commands"] = {"run_stop": {"sh": ["curl -fsS <BASE_URL>/health"],
                                                    "ps1": ["Invoke-WebRequest <BASE_URL>/health"]}}
        project = Project(self, bindings=bindings)
        run = project.root / project.plan()["dir"]
        bash = (run / "commands.sh").read_text(encoding="utf-8")
        powershell = (run / "commands.ps1").read_text(encoding="utf-8")
        self.assertIn("#   > curl -fsS <BASE_URL>/health", bash)
        self.assertIn("#   > Invoke-WebRequest <BASE_URL>/health", powershell)
        self.assertNotIn("Invoke-WebRequest", bash)
        live = [line for line in bash.splitlines() if line and not line.startswith("#")]
        self.assertFalse(any("curl" in line for line in live))
        bindings["schema_version"] = 1
        code, error = Project(self, bindings=bindings).cli("plan", "--profile", "sandbox", "--phase", "pre_deploy")
        self.assertEqual(code, 2)
        self.assertIn("schema_version 2", error)
        bindings["schema_version"] = 2
        bindings["target_commands"] = {"contract_integrity": {"sh": ["true"]}}
        code, error = Project(self, bindings=bindings).cli("plan", "--profile", "sandbox", "--phase", "pre_deploy")
        self.assertEqual(code, 2)
        self.assertIn("manual/target", error)

    def test_adopted_project_without_bindings_keeps_stack_rule_unverified(self):
        """An adopted project without its own bindings plans; adopted_stack stays NOT_VERIFIED."""
        adopted = {key: value for key, value in PROJECT.items() if key != "contract"}
        adopted["template"] = {"kind": "adopted", "is_scaffold": False}
        project = Project(self, project=adopted, bindings=None)
        summary = project.plan()
        self.assertIsNone(summary["bindings"])
        commands = (project.root / summary["dir"] / "commands.sh").read_text(encoding="utf-8")
        self.assertIn("No runner bindings apply", commands)
        code, verdict = project.cli("verdict", "--run", summary["run"])
        self.assertIn({"id": "adopted_stack", "reason": "missing"}, verdict["missing"])
        code, error = project.cli("ingest-runner", "--run", summary["run"], "--result", "x.json", "--source", "local")
        self.assertEqual(code, 2)
        self.assertIn("bindings", error)


if __name__ == "__main__":
    unittest.main()
