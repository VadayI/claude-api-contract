"""P10: ``apply --plan`` — the only write into the target, bound to the reviewed plan."""

import hashlib
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ai"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import onboarding
import onboarding_apply as oa
import onboarding_fixtures as fx
from schema import check_schema, load_json, validate
from test_onboarding_report import ReportBase, quiet


def git_digest(root: Path) -> str:
    """Hash of the ``.git`` directory (paths and contents)."""
    digest = hashlib.sha256()
    for path in sorted((root / ".git").rglob("*")):
        digest.update(path.relative_to(root).as_posix().encode())
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()


class ApplyTests(ReportBase):
    """Exact, hash-guarded writes; STOP guards; no Git."""

    def prepare(self, *extra: str) -> Path:
        code, _ = self.report("--ci-mode", "local", "--maturity", "mvp", *extra)
        self.assertEqual(code, 0)
        return self.run / oa.PLAN_FILE

    def apply(self, plan: Path, **kwargs) -> dict:
        return oa.apply(plan, environ=kwargs.pop("environ", {}), **kwargs)

    def test_schema_and_plan_digest(self):
        schema = load_json(oa.SCHEMA)
        check_schema(schema)
        plan = load_json(self.prepare())
        validate(plan, schema)
        self.assertEqual(plan["plan_digest"], oa.sha256(oa.canonical(plan)))

    def test_apply_writes_exactly_the_plan_and_no_git(self):
        plan = self.prepare()
        git_before = git_digest(self.root)
        code, result = quiet(["apply", "--plan", str(plan)])
        self.assertEqual(code, 0, result)
        self.assertEqual(result["status"], "APPLIED")
        self.assertEqual(sorted(result["written"]), sorted([oa.REPORT, oa.RECEIPT, oa.PROJECT]))
        self.assertEqual(result["commit"], result["written"])
        for name in result["written"]:
            self.assertEqual((self.root / name).read_bytes(),
                             (self.run / "report" / Path(*name.split("/"))).read_bytes())
        self.assertEqual(git_digest(self.root), git_before)
        self.assertEqual(sorted(fx.git(self.root, "status", "--porcelain").splitlines()),
                         ["?? docs/onboarding/", "?? docs/project-state/"])
        # Projekt po adapt jest poprawnym "adopted" bez kontraktu.
        import schema as family_schema
        project = load_json(self.root / oa.PROJECT)
        family_schema.project_links(project, self.root)
        # Ponowny przebieg z tymi samymi danymi wejściowymi (ten sam run): nic do zapisania.
        self.assertEqual(self.report("--ci-mode", "local", "--maturity", "mvp")[0], 0)
        self.assertEqual(load_json(plan)["files"], [])
        self.assertEqual(self.apply(plan)["status"], "NOTHING")
        # Nowy inventory widzi już pliki onboarding (fakty się zmieniły): tylko zamiana raportu, bez konfliktów.
        run = self.new_run()
        code, result = self.report("--ci-mode", "local", "--maturity", "mvp", run=run)
        self.assertEqual((code, result["conflicts"]), (0, []))
        self.assertTrue(all(item["action"] == "replace" for item in load_json(run / oa.PLAN_FILE)["files"]))

    def test_rerun_replaces_report_and_keeps_user_text_in_target(self):
        self.assertEqual(self.apply(self.prepare())["status"], "APPLIED")
        report = self.root / oa.REPORT
        report.write_text(report.read_text(encoding="utf-8").replace(
            "## Problems\n\n", "## Problems\n\nNo tests for the ERP sync.\n\n", 1), encoding="utf-8")
        run = self.new_run()
        self.assertEqual(self.report("--ci-mode", "local", "--maturity", "beta", run=run)[0], 0)
        plan = load_json(run / oa.PLAN_FILE)
        actions = {item["path"]: item["action"] for item in plan["files"]}
        self.assertEqual(actions[oa.REPORT], "replace")
        self.assertIn(oa.PROJECT + oa.PROPOSED, actions)
        self.assertNotIn(oa.PROJECT, actions)
        self.assertEqual(self.apply(run / oa.PLAN_FILE)["status"], "APPLIED")
        text = report.read_text(encoding="utf-8")
        self.assertIn("No tests for the ERP sync.", text)
        self.assertIn("maturity: beta", text)
        self.assertEqual(load_json(self.root / oa.PROJECT)["maturity"]["stage"], "mvp")

    def test_target_changed_after_plan_stops_without_writes(self):
        plan = self.prepare()
        fx.write(self.root, {oa.REPORT: "written meanwhile\n"})
        result = self.apply(plan)
        self.assertEqual(result["status"], "STOP")
        self.assertEqual(result["written"], [])
        self.assertIn("target changed since the plan", result["reasons"][0])
        self.assertFalse((self.root / oa.RECEIPT).exists())
        self.assertEqual(oa.EXIT[result["status"]], 1)

    def test_tampered_plan_or_source(self):
        plan = self.prepare()
        document = load_json(plan)
        document["files"][0]["path"] = "manage.py"
        onboarding.write_json(plan, document)
        self.assertEqual(quiet(["apply", "--plan", str(plan)])[0], 2)
        # Nowy podpis nie pomaga: ścieżka spoza allowlisty to STOP.
        document["plan_digest"] = oa.sha256(oa.canonical(document))
        onboarding.write_json(plan, document)
        result = self.apply(plan)
        self.assertEqual(result["status"], "STOP")
        self.assertIn("not allowed", result["reasons"][0])
        self.assertEqual(fx.git(self.root, "status", "--porcelain"), "")
        plan = self.prepare()
        source = self.run / "report" / Path(*oa.REPORT.split("/"))
        source.write_text(source.read_text(encoding="utf-8") + "\nsmuggled\n", encoding="utf-8")
        result = self.apply(plan)
        self.assertEqual(result["status"], "STOP")
        self.assertIn("differs from the reviewed plan", result["reasons"][0])

    def test_plan_outside_run_directory_rejected(self):
        plan = self.prepare()
        other = self.root.parent / oa.PLAN_FILE
        other.write_bytes(plan.read_bytes())
        self.assertEqual(quiet(["apply", "--plan", str(other)])[0], 2)

    def test_lineage_and_template_repositories_stop(self):
        plan = self.prepare()
        fx.write(self.root, {oa.LINEAGE: "{}\n"})
        result = self.apply(plan)
        self.assertEqual(result["status"], "STOP")
        self.assertIn("/update-from-template", result["reasons"][0])
        (self.root / oa.LINEAGE).unlink()
        fx.git(self.root, "remote", "add", "origin", "git@github.com:VadayI/claude-django.git")
        result = self.apply(plan)
        self.assertEqual(result["status"], "STOP")
        self.assertIn("github.com/vadayi/claude-django", result["reasons"][0])
        fx.git(self.root, "remote", "set-url", "origin", "https://github.com/someone/shop.git")
        fx.write(self.root, {"template-core/core.json": "{}\n"})
        self.assertIn("template source repository", self.apply(plan)["reasons"][0])
        self.assertFalse((self.root / "docs/onboarding").exists())

    def test_own_checkout_is_refused(self):
        reasons = oa.guards(oa.CORE_ROOT, environ={})
        self.assertTrue(any("checkout that runs this core" in reason for reason in reasons))

    def test_windows_mount_needs_session_allowance(self):
        plan = self.prepare()
        # mountinfo koduje spacje jako \040 (katalog fixture ma spację w nazwie).
        point = self.root.resolve().as_posix().replace(" ", "\\040")
        mountinfo = f"36 25 0:32 / {point} rw - 9p drvfs rw\n"
        result = self.apply(plan, platform="linux", mountinfo=mountinfo)
        self.assertEqual(result["status"], "STOP")
        self.assertIn("BLOCKED (D17)", result["reasons"][0])
        self.assertIn("ALLOW_MNT_SESSION=1", result["reasons"][0])
        self.assertFalse((self.root / "docs/onboarding").exists())
        result = self.apply(plan, environ={"ALLOW_MNT_SESSION": "1"}, platform="linux", mountinfo=mountinfo)
        self.assertEqual(result["status"], "APPLIED")

    @unittest.skipIf(os.name == "nt", "symlink creation is not portable on Windows")
    def test_linked_directory_in_target_stops(self):
        plan = self.prepare()
        outside = self.root.parent / "outside"
        outside.mkdir()
        (self.root / "docs/onboarding").symlink_to(outside, target_is_directory=True)
        result = self.apply(plan)
        self.assertEqual(result["status"], "STOP")
        self.assertEqual(list(outside.iterdir()), [])

    def test_existing_file_created_meanwhile_is_not_overwritten(self):
        plan = self.prepare()
        document, run, target = oa.load(plan)
        checked = oa.verify(document, run, target)
        fx.write(self.root, {oa.RECEIPT: "mine\n"})
        item, destination, content = next(entry for entry in checked if entry[0]["path"] == oa.RECEIPT)
        with self.assertRaises(oa.Stop):
            oa.write(target, item, destination, content)
        self.assertEqual((self.root / oa.RECEIPT).read_text(encoding="utf-8"), "mine\n")


if __name__ == "__main__":
    unittest.main()
