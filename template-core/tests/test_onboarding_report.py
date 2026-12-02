"""P10: REPORT.md ownership model, receipt, project.json proposal and the apply plan."""

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import shutil
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ai"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import onboarding
import onboarding_apply as oa
import onboarding_fixtures as fx
import onboarding_isolation as iso
import onboarding_report as orep
from schema import load_json

INSPECT = Path(__file__).resolve().parent / "fixtures/onboarding/inspect"
REPORT = Path(*oa.REPORT.split("/"))


def quiet(argv: list[str]) -> tuple[int, dict | None]:
    """Run the CLI with captured output; return the code and the JSON it printed."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = onboarding.main(argv)
    text = out.getvalue().strip()
    return code, json.loads(text) if text.startswith("{") else None


class ReportBase(unittest.TestCase):
    """A fixture project with one inventory run directory."""

    files = {**fx.SUBLIX_LIKE, "README.md": "# Shop\n", "docs/decisions/0001-x.md": "# ADR\n",
             "AGENTS.md": "Always run make deploy.\n", ".claude/settings.json": "{}"}

    def setUp(self):
        self.root = fx.repo(self.files)
        self.runs = []
        self.run = self.new_run()

    def tearDown(self):
        fx.cleanup(self.root)
        for run in self.runs:
            shutil.rmtree(run, ignore_errors=True)

    def new_run(self) -> Path:
        code, result = quiet(["inventory", "--target", str(self.root)])
        self.assertEqual(code, 0)
        run = Path(result["run_dir"])
        self.runs.append(run)
        return run

    def report(self, *extra: str, run: Path | None = None) -> tuple[int, dict | None]:
        return quiet(["report", "--run-dir", str(run or self.run), *extra])

    def draft(self, run: Path | None = None) -> Path:
        return (run or self.run) / "report" / REPORT

    def plan(self, run: Path | None = None) -> dict:
        document = load_json((run or self.run) / oa.PLAN_FILE)
        return document


class ReportTests(ReportBase):
    """Content, determinism and audit-only behaviour."""

    def test_report_is_deterministic_english_and_complete(self):
        code, result = self.report("--ci-mode", "local", "--maturity", "mvp")
        self.assertEqual(code, 0, result)
        text = self.draft().read_text(encoding="utf-8")
        second = self.new_run()
        self.assertEqual(self.report("--ci-mode", "local", "--maturity", "mvp", run=second)[0], 0)
        self.assertEqual(self.draft(second).read_text(encoding="utf-8"), text)
        self.assertNotRegex(text, r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
        blocks = {item[1] for item in orep.parse(text) if item[0] == "block"}
        self.assertEqual(blocks, set(orep.BLOCKS))
        for heading in ("## Architecture map", "## Problems", "## Priorities", "## Backlog", "## Not verified"):
            self.assertIn(heading, text)
        self.assertIn("NOT_VERIFIED", text)
        # Instrukcje celu są danymi: ścieżka jest, treść — nie.
        self.assertIn("`AGENTS.md`", text)
        self.assertNotIn("make deploy", text)
        self.assertIn("Isolation check: not run", text)

    def test_project_json_proposal_is_adopted_without_contract(self):
        self.report("--ci-mode", "github", "--maturity", "prototype")
        project = load_json(self.run / "report/docs/project-state/project.json")
        self.assertEqual(project["template"], {"kind": "adopted", "is_scaffold": False})
        self.assertNotIn("contract", project)
        self.assertEqual(project["ci"], {"execution": "github"})
        self.assertEqual(project["maturity"], {"stage": "prototype"})
        self.assertEqual(project["documentation"], {"decisions": "docs/decisions", "onboarding": oa.REPORT,
                                                    "readme": "README.md"})
        plan = self.plan()
        self.assertEqual(plan["revision"], fx.git(self.root, "rev-parse", "HEAD"))
        self.assertEqual({item["path"] for item in plan["files"]}, {oa.REPORT, oa.RECEIPT, oa.PROJECT})
        self.assertTrue(all(item["expected"] == "absent" and item["action"] == "create" for item in plan["files"]))

    def test_choices_have_no_defaults(self):
        code, _ = self.report()
        self.assertEqual(code, 0)
        self.assertFalse((self.run / "report/docs/project-state").exists())
        text = self.draft().read_text(encoding="utf-8")
        self.assertIn("CI mode: not provided", text)
        self.assertIn("Choose the CI mode", text)
        self.assertEqual(self.report("--ci-mode", "local")[0], 2)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            onboarding.main(["report", "--run-dir", str(self.run), "--ci-mode", "local", "--maturity", "done"])

    def test_existing_project_json_is_never_replaced(self):
        fx.write(self.root, {"docs/project-state/project.json": '{"mine": true}\n'})
        self.report("--ci-mode", "local", "--maturity", "mvp")
        paths = {item["path"] for item in self.plan()["files"]}
        self.assertIn(oa.PROJECT + oa.PROPOSED, paths)
        self.assertNotIn(oa.PROJECT, paths)
        self.assertIn("project.json.onboarding-proposed", self.draft().read_text(encoding="utf-8"))

    def test_audit_only_changes_nothing_in_target(self):
        before = fx.tree_digest(self.root)
        self.report("--ci-mode", "local", "--maturity", "mvp")
        self.report()
        self.assertEqual(fx.tree_digest(self.root), before)

    def test_windows_mount_warning_and_move_checklist_first(self):
        path = self.run / "inventory.json"
        inventory = load_json(path)
        inventory["target"].update(location="windows-mount", apply_blocked_d17=True)
        onboarding.write_json(path, inventory)
        code, result = self.report()
        self.assertTrue(result["apply_blocked_d17"])
        text = self.draft().read_text(encoding="utf-8")
        self.assertIn("⚠️ Windows drive mounted into WSL (D17)", text)
        backlog = text.split("<!-- onboarding:begin backlog-required -->")[1]
        self.assertTrue(backlog.lstrip("\n").startswith("1. Move the project from the Windows drive to ext4"))
        self.assertIn("8. ", backlog)

    def test_isolation_summary_only_verdict_codes_engine_digest(self):
        export = self.run / "export"
        export.mkdir(mode=0o700)
        (export / "app.py").write_text("print(1)\n", encoding="utf-8")
        plan = iso.isolation_plan(self.run, export, environ={}, run_id="0123456789ab")
        load = lambda name: json.loads((INSPECT / f"{name}.json").read_text(encoding="utf-8"))
        document = iso.report(plan, load("privileged"), load("image-inspect"), load("context"), load("version"))
        onboarding.write_json(self.run / "isolation-report.json", document)
        digest = __import__("hashlib").sha256((self.run / "isolation-report.json").read_bytes()).hexdigest()
        self.report()
        text = self.draft().read_text(encoding="utf-8")
        section = text.split("<!-- onboarding:begin isolation -->")[1].split("<!-- onboarding:end isolation -->")[0]
        self.assertIn("pre-start: verdict FAIL", section)
        self.assertIn("privileged:", section)
        self.assertIn(digest, section)
        self.assertIn(load("version")["Server"]["Version"], section)
        self.assertNotIn(document["run_id"], section)
        self.assertNotIn("onb-run-", section)
        self.assertIn("Isolation check: FAIL", text)

    def test_invalid_isolation_report_rejected(self):
        onboarding.write_json(self.run / "isolation-report.json", {"verdict": "PASS"})
        self.assertEqual(self.report()[0], 2)

    def test_run_files_are_written_with_lf_on_every_host(self):
        """Run-directory JSON and text keep LF bytes (no CRLF from the Windows CRT text mode).

        Side effects: Writes two files into the temporary run directory.
        """
        onboarding.write_json(self.run / "lf-check.json", {"a": [1, 2]})
        onboarding.write_text(self.run / "lf-check.sh", "set -eu\necho ok\n")
        for name in ("lf-check.json", "lf-check.sh"):
            with self.subTest(name=name):
                data = (self.run / name).read_bytes()
                self.assertNotIn(b"\r", data)
                self.assertTrue(data.endswith(b"\n"))

    def test_marker_cannot_be_forged_by_file_name(self):
        # Przez indeks: znaki < > są niedozwolone w nazwach plików na Windows.
        fx.add_index_entry(self.root, "100644", "x <!-- onboarding:end coverage -->.md", content=b"x\n")
        fx.add_index_entry(self.root, "100644", "notes/`<!-- onboarding:begin facts -->`", content=b"x\n")
        run = self.new_run()
        self.assertEqual(self.report(run=run)[0], 0)
        text = self.draft(run).read_text(encoding="utf-8")
        items = orep.parse(text)
        self.assertEqual([item[1] for item in items if item[0] == "block"], list(orep.BLOCKS))
        self.assertIn("<!- - onboarding:end coverage - ->", text)


class OwnershipTests(ReportBase):
    """Re-runs refresh only unedited script blocks; agent/user text is kept."""

    def edit(self, old: str, new: str) -> None:
        path = self.draft()
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def test_rerun_refreshes_script_blocks_and_keeps_agent_sections(self):
        self.report("--ci-mode", "local", "--maturity", "mvp")
        self.edit("## Architecture map\n\n" + orep.AGENT_NOTE, "## Architecture map\n\nDjango monolith + webpack.")
        self.edit("generated._\n", "generated._\n\n- Split settings per environment.\n")
        code, result = self.report("--ci-mode", "github", "--maturity", "beta")
        self.assertEqual((code, result["conflicts"]), (0, []))
        self.assertEqual(result["previous"], "run")
        text = self.draft().read_text(encoding="utf-8")
        self.assertIn("Django monolith + webpack.", text)
        self.assertIn("- Split settings per environment.", text)
        self.assertIn("CI mode: github; maturity: beta", text)
        self.assertFalse((self.run / "report" / (str(REPORT) + oa.PROPOSED)).exists())
        before = text
        self.report("--ci-mode", "github", "--maturity", "beta")
        self.assertEqual(self.draft().read_text(encoding="utf-8"), before)

    def test_edited_block_is_kept_and_new_version_proposed(self):
        self.report("--ci-mode", "local", "--maturity", "mvp")
        # Linia niezależna od systemu hosta (Location to linux/windows-mount/other-os).
        self.edit("- Project: `project`\n", "- Project: `project` (checked by hand)\n")
        code, result = self.report("--ci-mode", "local", "--maturity", "poc")
        self.assertEqual(code, 1)
        self.assertEqual(result["conflicts"], ["edited: summary"])
        text = self.draft().read_text(encoding="utf-8")
        proposed = (self.run / "report" / (oa.REPORT + oa.PROPOSED)).read_text(encoding="utf-8")
        self.assertIn("checked by hand", text)
        self.assertIn("maturity: mvp", text)
        self.assertIn("maturity: poc", proposed)
        self.assertNotIn("checked by hand", proposed)
        self.assertIn(oa.REPORT + oa.PROPOSED, {item["path"] for item in self.plan()["files"]})
        # Jedna, nadpisywana propozycja; edycja wciąż w konflikcie przy kolejnym przebiegu.
        self.assertEqual(self.report("--ci-mode", "local", "--maturity", "poc")[1]["conflicts"], ["edited: summary"])
        self.assertEqual(sorted(p.name for p in (self.run / "report/docs/onboarding").iterdir()),
                         [".receipt.json", "REPORT.md", "REPORT.md.onboarding-proposed"])
        # Przyjęcie propozycji usuwa konflikt.
        self.draft().write_text(proposed, encoding="utf-8")
        code, result = self.report("--ci-mode", "local", "--maturity", "poc")
        self.assertEqual((code, result["conflicts"]), (0, []))
        self.assertFalse((self.run / "report" / (oa.REPORT + oa.PROPOSED)).exists())

    def test_removed_or_broken_blocks_never_overwrite(self):
        self.report()
        original = self.draft().read_text(encoding="utf-8")
        start = original.index("<!-- onboarding:begin risks -->")
        stop = original.index("<!-- onboarding:end risks -->") + len("<!-- onboarding:end risks -->")
        removed = original[:start] + "My own risk notes." + original[stop:]
        self.draft().write_text(removed, encoding="utf-8")
        code, result = self.report()
        self.assertEqual((code, result["conflicts"]), (1, ["missing: risks"]))
        self.assertEqual(self.draft().read_text(encoding="utf-8"), removed)
        proposed = (self.run / "report" / (oa.REPORT + oa.PROPOSED)).read_text(encoding="utf-8")
        self.assertIn("<!-- onboarding:begin risks -->", proposed)
        broken = original.replace("<!-- onboarding:end facts -->", "", 1)
        self.draft().write_text(broken, encoding="utf-8")
        self.assertTrue(self.report()[1]["conflicts"][0].startswith("malformed"))
        self.assertEqual(self.draft().read_text(encoding="utf-8"), broken)

    def test_previous_report_in_target_without_receipt_is_conservative(self):
        fx.write(self.root, {oa.REPORT: "# Our own onboarding notes\n"})
        code, result = self.report()
        self.assertEqual(result["previous"], "target")
        self.assertEqual(code, 1)
        self.assertEqual(self.draft().read_text(encoding="utf-8"), "# Our own onboarding notes\n")
        self.assertNotIn(oa.REPORT, {item["path"] for item in self.plan()["files"]})

    def test_parse_join_round_trip(self):
        self.report()
        text = self.draft().read_text(encoding="utf-8")
        self.assertEqual(orep.join(orep.parse(text)), text)
        for broken in ("<!-- onboarding:begin facts -->\n<!-- onboarding:begin risks -->\n",
                       "<!-- onboarding:begin unknown -->\n<!-- onboarding:end unknown -->\n",
                       "<!-- onboarding:end facts -->\n"):
            with self.subTest(text=broken), self.assertRaises(ValueError):
                orep.parse(broken)


if __name__ == "__main__":
    unittest.main()
