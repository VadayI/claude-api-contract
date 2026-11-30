"""P08b fixtures: one working branch per repository (D13) and the G9 release.

They reuse the disposable repository, local bare remote and offline gh stand-in of
``test_git_lifecycle``; no network or real GitHub state is used.
"""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_git_lifecycle import ROOT, SLUG, LifecycleFixture, gl

import git_release as rel


class OneBranchTests(LifecycleFixture):
    """D13: commit and share refuse while another own branch is not MERGED / CLEANED."""

    def second_branch(self, name: str = "feat/second") -> None:
        """Start another task branch from the current main of the remote."""
        self.git("switch", "--quiet", "-c", name, "origin/main")

    def test_second_branch_refused_while_first_awaits_merge(self):
        """MERGE_PENDING elsewhere: commit refuses with an explanation and changes nothing."""
        self.shared_pr()
        self.second_branch()
        before = self.head()
        self.write("src/second.py", "print(2)\n")
        with self.assertRaisesRegex(gl.LifecycleError, r"D13.*feat/task \(BRANCH_SYNCED / MERGE_PENDING, PR #1\)"):
            gl.commit(self.repo, ["src/second.py"], "feat: second", False)
        self.assertEqual(self.head(), before)
        self.assertEqual(self.xy().get("src/second.py"), "??")
        report = gl.inspect(self.repo)
        self.assertEqual([item["branch"] for item in report["other_working_branches"]], ["feat/task"])
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = gl.main(["--root", str(self.repo), "commit", "--path", "src/second.py", "--message", "feat: 2"])
        self.assertEqual(code, 1)
        self.assertIn("one working branch per repository", stderr.getvalue())

    def test_cleanup_pending_blocks_share_until_cleaned(self):
        """A merged but not cleaned branch blocks share; after cleanup the new branch proceeds."""
        _, number = self.shared_pr()
        self.merge_elsewhere(number, "merge")
        self.git("fetch", "--quiet", "origin")
        self.second_branch()
        self.write("src/second.py", "print(2)\n")
        self.git("add", "src/second.py")
        self.git("commit", "--quiet", "-m", "feat: second")
        body = self.base / "body.md"
        body.write_text("Body\n", encoding="utf-8")
        with self.assertRaisesRegex(gl.LifecycleError, r"MERGED / CLEANUP_PENDING"):
            gl.share(self.repo, "feat: second", body, False)
        self.assertNotIn("feat/second", self.remote_branches())
        self.assertEqual(gl.cleanup(self.repo, "feat/task")["state"], gl.CLEANED)
        self.git("switch", "--quiet", "feat/second")
        self.assertEqual(gl.share(self.repo, "feat: second", body, False)["state"], gl.MERGE_PENDING)

    def test_unmerged_local_branch_blocks_even_without_gh(self):
        """Offline: a local branch with commits that are not in main still counts (local evidence)."""
        self.task_commit()
        state = self.state()
        state["offline"] = True
        self.save_state(state)
        self.second_branch()
        self.write("src/second.py", "print(2)\n")
        with self.assertRaisesRegex(gl.LifecycleError, r"feat/task \(UNMERGED\)"):
            gl.commit(self.repo, ["src/second.py"], "feat: second", False)

    def test_branch_without_own_commits_and_other_authors_do_not_block(self):
        """An empty local branch and a teammate's open PR are not this user's open work."""
        self.git("branch", "spare", "origin/main")
        state = self.state()
        state["repos"][SLUG]["prs"]["9"] = {"number": 9, "state": "OPEN", "isDraft": False,
                                             "headRefName": "alice/x", "headRefOid": "1" * 40,
                                             "baseRefName": "main", "title": "x", "url": "u",
                                             "mergeCommit": None, "author": "alice"}
        state["viewer"] = "fixture-user"
        self.save_state(state)
        result = gl.commit(self.repo, [self.task_path()], "feat: task", False)
        self.assertEqual(result["outcome"], gl.COMMITTED)

    def task_path(self) -> str:
        """Write one task file and return its path."""
        self.write("src/task.py", "print('task')\n")
        return "src/task.py"


class ReleaseTests(LifecycleFixture):
    """G9 release: preconditions, notes, idempotent tag and GitHub release."""

    def merged_main(self, method: str = "merge") -> int:
        """Merge one checked PR and bring local main to the remote tip."""
        head, number = self.shared_pr()
        self.set_checks(head, build="pass")
        self.merge_elsewhere(number, method)
        self.git("fetch", "--quiet", "origin")
        self.git("switch", "--quiet", "main")
        self.git("merge", "--quiet", "--ff-only", "origin/main")
        self.assertEqual(gl.cleanup(self.repo, "feat/task")["state"], gl.CLEANED)
        return number

    def remote_tag(self, tag: str) -> str | None:
        """Commit of ``tag`` in the bare remote."""
        result = subprocess.run(["git", "-C", str(self.bare), "rev-parse", "--verify", "--quiet", f"{tag}^{{commit}}"],
                                capture_output=True, text=True)
        return result.stdout.strip() or None

    def test_first_release_dry_run_then_tag_and_release(self):
        """Dry run writes nothing; the first tag needs --version; a repeat is idempotent."""
        self.merged_main()
        with self.assertRaisesRegex(gl.LifecycleError, "first release needs an explicit --version"):
            rel.release(self.repo, bump="patch", mode="github")
        plan = rel.release(self.repo, version="0.1.0", dry_run=True, mode="github")
        self.assertEqual(plan["state"], rel.RELEASE_READY)
        self.assertEqual((plan["tag"], plan["checks"]["status"], plan["checks"]["source"]), ("v0.1.0", "PASS", "PR #1"))
        self.assertIn("### Features\n\n- feat: task (#1)", plan["notes"])
        self.assertIsNone(self.remote_tag("v0.1.0"))
        self.assertEqual(self.git("tag", "--list"), "")
        done = rel.release(self.repo, version="0.1.0", mode="github")
        self.assertEqual(done["state"], rel.RELEASED)
        self.assertEqual(self.remote_tag("v0.1.0"), self.head())
        self.assertEqual(self.state()["repos"][SLUG]["releases"]["v0.1.0"]["notes"], done["notes"])
        again = rel.release(self.repo, version="0.1.0", mode="github")
        self.assertEqual((again["state"], again["url"], again["notes_since"]), (rel.RELEASED, done["url"], None))

    def test_bump_notes_since_previous_tag(self):
        """--bump follows the latest remote tag; notes list only newer first-parent commits."""
        self.merged_main()
        rel.release(self.repo, version="1.4.2", mode="github")
        self.git("switch", "--quiet", "-c", "fix/two", "origin/main")
        head = self.task_commit("src/two.py")
        body = self.base / "body.md"
        number = gl.share(self.repo, "fix: two", body, False)["pr"]["number"]
        self.set_checks(head, build="pass")
        self.merge_elsewhere(number, "squash")
        self.git("fetch", "--quiet", "origin")
        self.git("switch", "--quiet", "main")
        self.git("merge", "--quiet", "--ff-only", "origin/main")
        self.state_with_commit_checks(self.head(), ci="success", docs="skipped")
        plan = rel.release(self.repo, bump="minor", dry_run=True, mode="github")
        self.assertEqual((plan["tag"], plan["previous"]), ("v1.5.0", "v1.4.2"))
        self.assertIn("- fix: two (#2)", plan["notes"])
        self.assertNotIn("feat: task", plan["notes"])
        self.assertIn("compare/", plan["notes"])

    def test_notes_start_from_newest_tag_in_main_history(self):
        """A newer tag outside main raises the version floor but does not start the notes."""
        self.merged_main()
        old_main = self.head()
        rel.release(self.repo, version="0.4.0", mode="github")
        self.git("switch", "--quiet", "-c", "side", "origin/main")
        self.write("side.txt", "side\n")
        self.git("add", "side.txt")
        self.git("commit", "--quiet", "-m", "feat: side only")
        self.git("push", "--quiet", "origin", "side:refs/heads/side")
        self.run_git(self.bare, "tag", "v2.0.0", self.head())
        self.run_git(self.bare, "branch", "-D", "side")
        self.git("switch", "--quiet", "main")
        self.git("branch", "-D", "side")
        self.git("switch", "--quiet", "-c", "fix/three", "origin/main")
        head = self.task_commit("src/three.py")
        body = self.base / "body.md"
        number = gl.share(self.repo, "fix: three", body, False)["pr"]["number"]
        self.set_checks(head, build="pass")
        self.merge_elsewhere(number, "merge")
        self.git("fetch", "--quiet", "origin")
        self.git("switch", "--quiet", "main")
        self.git("merge", "--quiet", "--ff-only", "origin/main")
        plan = rel.release(self.repo, bump="patch", dry_run=True, mode="github")
        self.assertEqual((plan["tag"], plan["previous"], plan["notes_since"]), ("v2.0.1", "v2.0.0", "v0.4.0"))
        self.assertIn("v2.0.0", plan["warnings"][0])
        self.assertIn("- fix: three (#2)", plan["notes"])
        self.assertNotIn("feat: task", plan["notes"])
        self.assertNotIn("side only", plan["notes"])
        self.assertIn("compare/v0.4.0...v2.0.1", plan["notes"])
        self.assertNotEqual(old_main, self.head())

    def state_with_commit_checks(self, sha: str, **runs: str) -> None:
        """Declare check runs of one commit (used when no PR produced it)."""
        state = self.state()
        state["repos"][SLUG].setdefault("commit_checks", {})[sha] = runs
        self.save_state(state)

    def test_refusals_change_nothing(self):
        """Failing checks, unpushed or foreign main, existing tag, bad version: refused, no tag."""
        self.merged_main()
        head = self.head()
        with self.assertRaisesRegex(gl.LifecycleError, "not a semantic version"):
            rel.release(self.repo, version="1.0", mode="github")
        self.git("switch", "--quiet", "-c", "spare")
        with self.assertRaisesRegex(gl.LifecycleError, "from the base branch"):
            rel.release(self.repo, version="1.0.0", mode="github")
        self.git("switch", "--quiet", "main")
        pr_head = self.state()["repos"][SLUG]["prs"]["1"]["headRefOid"]
        self.set_checks(pr_head, build="fail")
        with self.assertRaisesRegex(gl.LifecycleError, "Checks for .* are FAIL"):
            rel.release(self.repo, version="1.0.0", mode="github")
        self.set_checks(pr_head, build="pass")
        self.write("README.md", "# App\nlocal\n")
        with self.assertRaisesRegex(gl.LifecycleError, "Tracked changes"):
            rel.release(self.repo, version="1.0.0", mode="github")
        self.git("commit", "--quiet", "-am", "docs: local only")
        with self.assertRaisesRegex(gl.LifecycleError, "not the remote tip"):
            rel.release(self.repo, version="1.0.0", mode="github")
        self.git("reset", "--quiet", "--hard", head)
        self.run_git(self.bare, "tag", "v1.0.0", head + "~1")
        with self.assertRaisesRegex(gl.LifecycleError, "already exists"):
            rel.release(self.repo, version="1.0.0", mode="github")
        with self.assertRaisesRegex(gl.LifecycleError, "not above the latest release v1.0.0"):
            rel.release(self.repo, version="0.9.0", mode="github")
        self.assertIsNone(self.remote_tag("v0.9.0"))
        self.assertNotIn("releases", self.state()["repos"][SLUG])

    def test_direct_tip_uses_commit_checks_and_retries_release(self):
        """A tip without a PR uses its check runs; a failed release keeps the tag for a retry."""
        self.git("switch", "--quiet", "main")
        self.write("CHANGELOG.md", "x\n")
        self.git("add", "CHANGELOG.md")
        self.git("commit", "--quiet", "-m", "chore: direct")
        self.git("push", "--quiet", "origin", "main")
        self.git("fetch", "--quiet", "origin")
        with self.assertRaisesRegex(gl.LifecycleError, "are NONE"):
            rel.release(self.repo, version="2.0.0", mode="github")
        self.state_with_commit_checks(self.head(), ci="pending")
        with self.assertRaisesRegex(gl.LifecycleError, "are PENDING"):
            rel.release(self.repo, version="2.0.0", mode="github")
        self.state_with_commit_checks(self.head(), ci="success", lint="skipped")
        state = self.state()
        state["release_create_fails"] = True
        self.save_state(state)
        with self.assertRaises(gl.IncompleteError) as caught:
            rel.release(self.repo, version="2.0.0", mode="github")
        self.assertEqual(caught.exception.state, rel.RELEASE_NOT_VERIFIED)
        self.assertEqual(self.remote_tag("v2.0.0"), self.head())
        state = self.state()
        state["release_create_fails"] = False
        self.save_state(state)
        result = rel.release(self.repo, version="2.0.0", mode="github")
        self.assertEqual((result["state"], result["tag_pushed"]), (rel.RELEASED, True))

    def test_local_mode_needs_runner_result_for_the_tip(self):
        """Local CI mode: PASS only from a runner result for exactly this commit and tree."""
        self.merged_main()
        with self.assertRaisesRegex(gl.LifecycleError, "NOT_VERIFIED"):
            rel.release(self.repo, version="0.1.0", dry_run=True, mode="local")
        head = self.head()
        results = self.repo / ".ai-runtime/results"
        results.mkdir(parents=True)
        tree = self.git("rev-parse", "HEAD^{tree}")
        (results / "prepush.json").write_text(json.dumps({
            "candidate": {"commit": head, "tree": tree}, "profile": "fast",
            "outcome": "PASS", "finished_at": "2026-11-29T00:00:01Z"}), encoding="utf-8")
        with self.assertRaisesRegex(gl.LifecycleError, "no full-profile runner result"):
            rel.release(self.repo, version="0.1.0", dry_run=True, mode="local")
        (results / "full.json").write_text(json.dumps({
            "candidate": {"commit": head, "tree": tree}, "profile": "full",
            "outcome": "PASS", "finished_at": "2026-11-29T00:00:00Z"}), encoding="utf-8")
        self.assertEqual(rel.release(self.repo, version="0.1.0", dry_run=True, mode="local")["state"],
                         rel.RELEASE_READY)

    def test_cli_as_script_reports_refusal(self):
        """Run as a script (module __main__): a refusal from git_release is exit 1, not a crash."""
        script = ROOT / "scripts/ai/git_lifecycle.py"
        self.merged_main()
        refused = subprocess.run([sys.executable, str(script), "--root", str(self.repo), "release",
                                  "--bump", "patch", "--mode", "github"], capture_output=True, text=True,
                                 env=os.environ.copy())
        self.assertEqual(refused.returncode, 1, refused.stderr)
        self.assertIn("REFUSED: No previous vX.Y.Z tag", refused.stderr)
        ready = subprocess.run([sys.executable, str(script), "--root", str(self.repo), "--json", "release",
                                "--version", "0.1.0", "--dry-run", "--mode", "github"], capture_output=True,
                               text=True, env=os.environ.copy())
        self.assertEqual(ready.returncode, 0, ready.stderr)
        self.assertEqual(json.loads(ready.stdout)["state"], rel.RELEASE_READY)


class VersionTests(unittest.TestCase):
    """Semver parsing and ordering."""

    def test_order_and_bump(self):
        self.assertLess(rel.parse_version("1.0.0-rc.1"), rel.parse_version("1.0.0"))
        self.assertLess(rel.parse_version("1.0.0-alpha"), rel.parse_version("1.0.0-alpha.1"))
        self.assertLess(rel.parse_version("1.9.0"), rel.parse_version("1.10.0"))
        self.assertIsNone(rel.parse_version("01.0.0"))
        self.assertEqual(rel.latest_version_tag({"v1.2.0": "a", "v1.10.0": "b", "other": "c"}), "v1.10.0")
        self.assertEqual([rel.bumped("v1.2.3", part) for part in ("major", "minor", "patch")],
                         ["2.0.0", "1.3.0", "1.2.4"])


if __name__ == "__main__":
    unittest.main()
