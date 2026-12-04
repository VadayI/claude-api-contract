"""Readiness report: both phases, determinism and the block ownership model (P11 R3)."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from readiness_fixtures import BINDINGS, Project  # noqa: E402
import readiness_report  # noqa: E402

REPORT = "docs/deploy/readiness/sandbox.md"


class ReportTests(unittest.TestCase):
    """Generated blocks refresh; agent text and edited blocks are never overwritten."""

    def setUp(self):
        """Plan a pre-deploy run, ingest a genuine runner result and resolve the verdict."""
        self.project = Project(self, bindings=BINDINGS)
        self.root = self.project.root
        self.run = self.project.plan()["run"]
        code, _ = self.project.cli("ingest-runner", "--run", self.run, "--result",
                                   str(self.project.runner_result()), "--source", "local")
        self.assertEqual(code, 0)
        self.project.write("docs/deploy/evidence/sandbox/run_stop.md", "stopped cleanly\n")
        code, _ = self.project.cli("add-evidence", "--run", self.run, "--rule", "run_stop", "--source", "manual",
                                   "--status", "PASS", "--note", "docs/deploy/evidence/sandbox/run_stop.md",
                                   "--recorded-by", "deployment-readiness")
        self.assertEqual(code, 0)
        self.assertEqual(self.project.cli("verdict", "--run", self.run)[0], 2)

    def text(self, name=REPORT):
        """Read a generated file as text."""
        return (self.root / name).read_text(encoding="utf-8")

    def test_report_is_deterministic_and_lists_next_steps(self):
        """Same inputs give the same bytes; NOT_VERIFIED items carry hints and commands."""
        code, summary = self.project.cli("report", "--run", self.run)
        self.assertEqual((code, summary["status"], summary["verdicts"]), (0, "REPORTED", {"pre_deploy": "NOT_VERIFIED"}))
        first = (self.root / REPORT).read_bytes()
        text = first.decode("utf-8")
        for expected in ("# Deployment readiness: sandbox", "- deployment_performed: false",
                         "Pre-deploy verdict: **NOT_VERIFIED**", "Post-deploy verdict: not evaluated",
                         f"`.ai-runtime/readiness/{self.run}/commands.sh`", "| `full_profile` | mandatory | PASS | runner |",
                         "Self-reported (manual/target) evidence, reviewed but not authenticated: run_stop",
                         "`deploy/compose.yml` sha256", "## Run, stop and rollback", readiness_report.AGENT_NOTE):
            self.assertIn(expected, text)
        self.assertNotIn("\r", text)
        self.assertEqual(self.project.cli("report", "--run", self.run)[1]["status"], "REPORTED")
        self.assertEqual((self.root / REPORT).read_bytes(), first)
        receipt = json.loads(self.text(readiness_report.RECEIPT))
        self.assertEqual(set(receipt["reports"]["sandbox"]["blocks"]), set(readiness_report.BLOCKS))
        self.assertEqual(receipt["reports"]["sandbox"]["revision"], self.project.head)

    def test_post_deploy_phase_appears_in_the_same_report(self):
        """A post-deploy verdict for the same identities fills the second checklist."""
        self.project.cli("report", "--run", self.run)
        post = self.project.plan("post_deploy")["run"]
        self.project.cli("verdict", "--run", post)
        code, summary = self.project.cli("report", "--run", post)
        self.assertEqual((code, set(summary["verdicts"])), (0, {"pre_deploy", "post_deploy"}))
        text = self.text()
        self.assertIn("Post-deploy verdict: **NOT_VERIFIED**", text)
        self.assertIn("| `predeploy_verdict` | mandatory | NOT_VERIFIED | derived | predeploy_not_verified |", text)

    def test_agent_sections_survive_and_edited_blocks_conflict(self):
        """Agent text stays; an edited block is kept and the new version is proposed."""
        self.project.cli("report", "--run", self.run)
        text = self.text().replace(readiness_report.AGENT_NOTE, "Stop with docker compose down.", 1)
        self.project.write(REPORT, text)
        self.project.cli("verdict", "--run", self.run, "--now", "4102444800")
        code, summary = self.project.cli("report", "--run", self.run)
        self.assertEqual((code, summary["conflicts"]), (0, []))
        self.assertIn("Stop with docker compose down.", self.text())
        edited = self.text().replace("- deployment_performed: false", "- deployment_performed: false (checked)")
        self.project.write(REPORT, edited)
        self.project.cli("verdict", "--run", self.run)
        code, summary = self.project.cli("report", "--run", self.run)
        self.assertEqual((code, summary["status"], summary["conflicts"]), (1, "CONFLICT", ["edited: summary"]))
        self.assertIn("(checked)", self.text())
        proposed = self.text(REPORT + readiness_report.PROPOSED)
        self.assertNotIn("(checked)", proposed)
        self.assertIn("Stop with docker compose down.", proposed)
        self.project.write(REPORT, proposed)
        code, summary = self.project.cli("report", "--run", self.run)
        self.assertEqual((code, summary["proposed"]), (0, None))
        self.assertFalse((self.root / (REPORT + readiness_report.PROPOSED)).exists())

    def test_removed_or_broken_markers_keep_the_file(self):
        """Missing or malformed markers never overwrite the report."""
        self.project.cli("report", "--run", self.run)
        broken = self.text().replace("<!-- readiness:end limitations -->\n", "")
        self.project.write(REPORT, broken)
        code, summary = self.project.cli("report", "--run", self.run)
        self.assertEqual(code, 1)
        self.assertTrue(summary["conflicts"][0].startswith("malformed"))
        self.assertEqual(self.text(), broken)
        removed = readiness_report.fresh("sandbox", {name: "x" for name in readiness_report.BLOCKS})
        removed = removed.replace("<!-- readiness:begin identity -->\nx\n<!-- readiness:end identity -->", "gone")
        self.project.write(REPORT, removed)
        code, summary = self.project.cli("report", "--run", self.run)
        self.assertIn("missing: identity", summary["conflicts"])
        self.assertIn("<!-- readiness:begin identity -->", self.text(REPORT + readiness_report.PROPOSED))

    def test_report_requires_a_stored_verdict(self):
        """Without any verdict the report is refused (exit 2) and nothing is written."""
        other = self.project.plan("post_deploy")["run"]
        (self.root / f".ai-runtime/readiness/{self.run}/verdict.json").unlink()
        code, error = self.project.cli("report", "--run", other)
        self.assertEqual(code, 2)
        self.assertIn("No stored verdict", error)
        self.assertFalse((self.root / REPORT).exists())


if __name__ == "__main__":
    unittest.main()
