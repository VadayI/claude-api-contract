"""P10: hardened Git access never runs code from an untrusted repository."""

import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ai"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import onboarding_fixtures as fx
import onboarding_git as og


def hostile_repo() -> tuple[Path, Path]:
    """Build a repository whose own config runs a command on status/filters.

    Returns: (repository root, marker path that appears if a command ran).
    Side effects: Creates a temporary repository; the marker lies outside it.
    """
    root = fx.repo({"a.txt": "alpha\n", ".gitattributes": "a.txt filter=evil\n"})
    marker = root.parent / "marker"
    command = f"touch '{marker.as_posix()}'"
    fx.git(root, "config", "core.fsmonitor", f"{command}; false")
    fx.git(root, "config", "filter.evil.clean", f"{command}; cat")
    (root / "a.txt").write_text("alpha changed\n", encoding="utf-8")
    (root / "new.txt").write_text("untracked\n", encoding="utf-8")
    return root, marker


class HardenedGitTests(unittest.TestCase):
    """Exercise the hardened wrapper against hostile repository configuration."""

    @unittest.skipUnless(os.name == "posix", "positive control needs a POSIX shell")
    def test_positive_control_plain_status_runs_repository_commands(self):
        """Show that the hostile fixture is real: plain ``git status`` runs it.

        Side effects: Runs ordinary Git once inside the temporary fixture.
        """
        root, marker = hostile_repo()
        try:
            subprocess.run(["git", "-C", str(root), "status", "--porcelain"], env=fx.ENV,
                           capture_output=True, check=False)
            self.assertTrue(marker.exists())
        finally:
            fx.cleanup(root)

    def test_hardened_queries_run_no_repository_command_and_write_nothing(self):
        """No fsmonitor/filter command runs and ``.git`` stays byte-identical.

        Side effects: Read-only queries against a temporary hostile repository.
        """
        root, marker = hostile_repo()
        try:
            before = fx.tree_digest(root)
            info = og.repository(root)
            self.assertEqual(info["status"], "AVAILABLE")
            entries = og.tree(root, info["head"])
            og.untracked(root)
            og.ignored(root)
            changes = og.worktree_changes(root, entries, info["object_format"])
            names = og.config_names(root)
            with og.BlobReader(root) as reader:
                self.assertEqual(reader.read(entries[1]["oid"]), b"alpha\n")
            self.assertFalse(marker.exists())
            self.assertEqual(fx.tree_digest(root), before)
            self.assertEqual(changes["modified"], ["a.txt"])
            self.assertIn("core.fsmonitor", names)
            self.assertIn("filter.evil.clean", names)
        finally:
            fx.cleanup(root)

    def test_symlink_and_submodule_are_classified_by_mode(self):
        """Index modes 120000/160000 are reported regardless of host links.

        Side effects: Builds a temporary repository with index-only entries.
        """
        root = fx.repo({"a.txt": "a\n"})
        try:
            fx.add_index_entry(root, "120000", "link", content=b"../../etc/passwd")
            fx.add_index_entry(root, "160000", "vendor/lib", oid="1" * 40)
            entries = {e["path"]: e for e in og.tree(root, og.repository(root)["head"])}
            self.assertEqual(entries["link"]["mode"], og.MODE_SYMLINK)
            self.assertEqual(entries["vendor/lib"]["mode"], og.MODE_SUBMODULE)
            self.assertIsNone(entries["vendor/lib"]["size"])
        finally:
            fx.cleanup(root)

    def test_repository_states(self):
        """No .git → NO_GIT; a subdirectory never resolves to the parent repo.

        Side effects: Temporary directories only.
        """
        root = fx.repo({"sub/a.txt": "a\n"})
        plain = fx.plain({"a.txt": "a\n"})
        try:
            self.assertEqual(og.repository(root / "sub")["status"], "NO_GIT")
            self.assertEqual(og.repository(plain)["status"], "NO_GIT")
            empty = fx.repo({"a.txt": "a\n"}, commit=False)
            try:
                info = og.repository(empty)
                self.assertEqual(info["status"], "AVAILABLE")
                self.assertIsNone(info["head"])
            finally:
                fx.cleanup(empty)
        finally:
            fx.cleanup(root)
            fx.cleanup(plain)

    def test_blob_id_matches_git_and_worktree_changes(self):
        """Raw-byte hashing equals Git ids; deletions and edits are detected.

        Side effects: Temporary repository; Git is used only by the fixture.
        """
        root = fx.repo({"a.txt": "a\n", "b.txt": "b\n", "c.txt": "c\n"})
        try:
            self.assertEqual(og.blob_id(b"a\n"), fx.git(root, "hash-object", "a.txt"))
            (root / "b.txt").unlink()
            (root / "c.txt").write_text("C\n", encoding="utf-8")
            info = og.repository(root)
            changes = og.worktree_changes(root, og.tree(root, info["head"]), info["object_format"])
            self.assertEqual(changes, {"modified": ["c.txt"], "deleted": ["b.txt"], "type_changed": []})
        finally:
            fx.cleanup(root)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO needs POSIX")
    def test_read_regular_refuses_fifo_and_links(self):
        """Special files and links are refused without blocking.

        Side effects: Creates a FIFO and a symlink in a temporary directory.
        """
        root = fx.plain({"a.txt": "a\n"})
        try:
            os.mkfifo(root / "pipe")
            os.symlink("a.txt", root / "link")
            for name in ("pipe", "link"):
                with self.assertRaises(OSError):
                    og.read_regular(root / name)
            self.assertEqual(og.read_regular(root / "a.txt"), b"a\n")
        finally:
            fx.cleanup(root)


if __name__ == "__main__":
    unittest.main()
