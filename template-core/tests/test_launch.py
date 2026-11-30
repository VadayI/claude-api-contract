"""Test launcher process boundaries without model sessions or real credentials."""

import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/ai"))
import launch


class LaunchTests(unittest.TestCase):
    """Use synthetic env/argv and disposable child processes; no network or DB."""

    def test_environment_is_explicit_and_parent_is_unchanged(self):
        """Only platform/config and selected optional values reach the child."""
        inherited = {"PATH": "synthetic path", "CODEX_HOME": "synthetic home",
                     "GH_TOKEN": "synthetic-token", "DATABASE_URL": "synthetic-db",
                     "NODE_OPTIONS": "unwanted-loader", "UNRELATED_SECRET": "synthetic"}
        before = dict(inherited)
        filtered = launch.child_environment("codex", inherited, ["GH_TOKEN"])
        self.assertEqual(set(filtered), {"PATH", "CODEX_HOME", "GH_TOKEN"})
        self.assertEqual(inherited, before)
        self.assertNotIn("GH_TOKEN", launch.child_environment("codex", inherited, []))
        with self.assertRaises(ValueError):
            launch.child_environment("codex", inherited, ["NODE_OPTIONS"])

    def test_review_permissions_and_defaults(self):
        """Reviewer argv restricts tools/sandbox without model or trust overrides."""
        codex = launch.command("codex", "codex", True, True, False)
        claude = launch.command("claude", "claude", True, True, False)
        self.assertEqual(codex[codex.index("--sandbox") + 1], "read-only")
        self.assertEqual(claude[claude.index("--tools") + 1], "Read,Glob,Grep")
        for argv in (codex, claude):
            self.assertNotIn("--model", argv)
            self.assertFalse(any("bypass" in item or "approve-for-me" in item for item in argv))
        self.assertEqual(launch.command("codex", "codex", False, False, True), ["codex", "--version"])

    def test_codex_reviewer_runs_in_read_only_sandbox(self):
        """§21.2 criterion: the Codex reviewer launch is sandboxed read-only (D19)."""
        argv = launch.command("codex", "codex", True, True, False)
        self.assertEqual(argv[:3], ["codex", "exec", "--ephemeral"])
        self.assertEqual(argv[argv.index("--sandbox") + 1], "read-only")
        writer = launch.command("codex", "codex", True, False, False)
        self.assertEqual(writer[writer.index("--sandbox") + 1], "workspace-write")

    def test_interactive_codex_skips_the_shared_server(self):
        """P08c: Codex hooks inherit the background server's environment, so the launcher bypasses it."""
        self.assertIn("--no-daemon", launch.command("codex", "codex", False, False, False))
        self.assertNotIn("--no-daemon", launch.command("codex", "codex", False, False, True), "version probe")

    def test_linked_worktree_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertFalse(launch.linked_worktree(root))
            (root / ".git").write_text("gitdir: /elsewhere/.git/worktrees/x\n", encoding="utf-8")
            self.assertTrue(launch.linked_worktree(root))

    def test_read_only_claude_loads_no_mcp_server_and_keeps_project_hooks(self):
        """--tools limits built-in tools only; MCP servers are skipped, settings stay loaded."""
        argv = launch.command("claude", "claude", True, True, False)
        self.assertIn("--strict-mcp-config", argv)
        self.assertNotIn("--mcp-config", argv)
        self.assertNotIn("--restricted", argv, "--restricted would drop the project policy hooks")
        self.assertNotIn("--strict-mcp-config", launch.command("claude", "claude", True, False, False))

    def test_hook_control_variables_reach_the_child(self):
        """The user's D17 allowance and AI_PYTHON must survive the filtered environment."""
        inherited = {"PATH": "p", "ALLOW_MNT_SESSION": "1", "AI_PYTHON": "/usr/bin/python3", "OTHER": "x"}
        for runtime in ("claude", "codex"):
            self.assertEqual(set(launch.child_environment(runtime, inherited, [])),
                             {"PATH", "ALLOW_MNT_SESSION", "AI_PYTHON"})

    def test_blocked_working_directory_stops_the_launch(self):
        """§21.7 p. 2: D17 is checked before start; an untrusted Codex project loads no hooks."""
        blocked = {"path": "/mnt/d/shop", "location": "windows-mount", "fstype": "9p",
                   "allowed": False, "blocked": True, "allow_env": "ALLOW_MNT_SESSION"}
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(launch.workdir, "state", return_value=blocked), \
             mock.patch.object(launch.shutil, "which", return_value="/usr/bin/codex"), \
             mock.patch.object(launch, "execute") as execute, \
             mock.patch("sys.stderr", new_callable=io.StringIO) as stderr, \
             mock.patch("sys.stdout", new_callable=io.StringIO) as stdout:
            for extra in ([], ["--dry-run"]):
                with mock.patch.object(sys, "argv", ["launch.py", "codex", "--root", directory, *extra]):
                    self.assertEqual(launch.main(), 2)
            with mock.patch.object(sys, "argv", ["launch.py", "codex", "--root", directory, "--probe"]):
                launch.main()
        self.assertIn("BLOCKED (D17)", stderr.getvalue())
        self.assertIn('"blocked": true', stdout.getvalue())
        self.assertEqual(execute.call_count, 1, "only the version probe may start")

    def test_real_child_preserves_argv_stdin_cwd_and_exit_code(self):
        """Shell metacharacters stay literal, .env is not sourced, and exit 7 survives."""
        with tempfile.TemporaryDirectory(prefix="launcher space ") as directory:
            root = Path(directory)
            (root / ".env").write_text("UNRELATED_SECRET=from-file\n", encoding="utf-8")
            child = root / "child.py"
            child.write_text(
                "import json, os, pathlib, sys\n"
                "pathlib.Path('result.json').write_text(json.dumps({"
                "'argv': sys.argv[1:], 'input': sys.stdin.read(), 'cwd': os.getcwd(),"
                "'secret': os.environ.get('UNRELATED_SECRET')}), encoding='utf-8')\n"
                "sys.exit(7)\n", encoding="utf-8")
            literal = 'space value; $(not-a-command) & "quoted"'
            code = launch.execute([sys.executable, str(child), literal], root,
                                  launch.child_environment("codex", dict(os.environ), []), "task stdin")
            self.assertEqual(code, 7)
            result = json.loads((root / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(result["argv"], [literal])
            self.assertEqual(result["input"], "task stdin")
            self.assertEqual(Path(result["cwd"]), root)
            self.assertIsNone(result["secret"])


if __name__ == "__main__":
    unittest.main()
