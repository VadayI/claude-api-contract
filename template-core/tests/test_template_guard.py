"""D14 fixtures: template-delivered files are read-only for agents in a derived project."""

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ai"))
import hook_check
import template_guard as tg

HOOK = {"type": "command",
        "command": '"${AI_PYTHON:-python3}" "$CLAUDE_PROJECT_DIR/scripts/ai/template_guard.py" --hook',
        "onFailure": "block", "statusMessage": "Checking template-owned files (D14)..."}
SETTINGS = {"hooks": {"PreToolUse": [{"matcher": "Write|Edit|NotebookEdit|Bash|PowerShell", "hooks": [HOOK]}]}}
CODEX_HOOK = {"type": "command", "timeout": 30,
              "command": '"${AI_PYTHON:-python3}" "$(git rev-parse --show-toplevel)/scripts/ai/template_guard.py" '
                         '--hook --runtime codex || exit 2',
              "commandWindows": 'python3 "$(git rev-parse --show-toplevel)/scripts/ai/template_guard.py" '
                                '--hook --runtime codex; if (-not $?) { exit 2 }'}


def edit(path: str, cwd: Path, tool: str = "Edit") -> dict:
    """A PreToolUse payload for one file edit."""
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"
    return {"tool_name": tool, "tool_input": {key: path}, "cwd": str(cwd)}


def codex_patch(path: str, cwd: Path) -> dict:
    """A Codex PreToolUse payload for the apply_patch tool (P08c probe shape)."""
    return {"hook_event_name": "PreToolUse", "tool_name": "apply_patch", "cwd": str(cwd),
            "permission_mode": "default",
            "tool_input": {"command": f"*** Begin Patch\n*** Update File: {path}\n@@\n-a\n+b\n*** End Patch"}}


def shell(command: str, cwd: Path, tool: str = "Bash") -> dict:
    """A PreToolUse payload for one shell command."""
    return {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(cwd)}


class GuardFixture(unittest.TestCase):
    """A derived project with a React-shaped manifest and the shared-core pin."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="d14 Україна ")
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name) / "derived app"
        for name in ("scripts/ai/template_guard.py", "scripts/ai/hook_output.py",
                     "templates/ai/template-sources.json"):
            target = self.project / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        self.manifest({".claude/rules/code-style.md": "template", "docs/ai/rules/testing.md": "template",
                       "CLAUDE.md": "mixed", ".claude/settings.json": "mixed"})
        pin = {"files": {"scripts/ai/template_guard.py": {"ownership": "template", "sha256": "x"}}}
        self.write("docs/ai/core-source.json", json.dumps(pin))
        for name in (".claude/rules/code-style.md", "docs/ai/rules/testing.md", "CLAUDE.md", "src/app.ts"):
            self.write(name, "x\n")
        (self.project / "backend").mkdir()
        subprocess.run(["git", "init", "--quiet", str(self.project)], check=True)
        self.env = mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1",
                                                "GIT_CONFIG_GLOBAL": str(Path(self.tmp.name) / "gitconfig")})
        self.env.start()
        self.addCleanup(self.env.stop)

    def write(self, name: str, text: str) -> None:
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def manifest(self, entries: dict[str, str]) -> None:
        files = {name: {"ownership": owner, "sha256": "x"} for name, owner in entries.items()}
        self.write("docs/ai/delivery-manifest.json", json.dumps({"schema_version": 1, "files": files}))

    def remote(self, name: str, url: str) -> None:
        subprocess.run(["git", "-C", str(self.project), "remote", "add", name, url], check=True)

    def allowed(self, payload: dict) -> bool:
        return tg.decide(self.project, payload)[0]


class TemplateGuardTests(GuardFixture):
    """Decisions of the D14 guard."""

    def test_template_paths_are_protected_and_local_ones_editable(self):
        root = self.project
        self.assertFalse(self.allowed(edit(".claude/rules/code-style.md", root)))
        self.assertFalse(self.allowed(edit(str(root / "docs/ai/rules/testing.md"), root, "Write")))
        self.assertFalse(self.allowed(edit("../scripts/ai/template_guard.py", root / "backend")))
        self.assertFalse(self.allowed(edit("docs/ai/delivery-manifest.json", root)))
        self.assertFalse(self.allowed(edit("templates/ai/template-sources.json", root)))
        for editable in ("CLAUDE.md", ".claude/settings.json", "src/app.ts", "docs/decisions/0001-local.md"):
            self.assertTrue(self.allowed(edit(editable, root)), editable)
        self.assertTrue(self.allowed(edit(str(Path(self.tmp.name) / "outside.md"), root)))
        _, reason = tg.decide(root, edit(".claude/rules/code-style.md", root))
        self.assertIn("docs/decisions/", reason)
        self.assertIn("docs/ai/delivery-manifest.json", reason)

    def test_apply_patch_in_bash_and_powershell(self):
        patch = "apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: docs/ai/rules/testing.md\n*** End Patch\nEOF"
        for tool in ("Bash", "PowerShell"):
            self.assertFalse(self.allowed(shell(patch, self.project, tool)), tool)
            self.assertTrue(self.allowed(shell("git status", self.project, tool)), tool)
        local = patch.replace("docs/ai/rules/testing.md", "docs/decisions/0002.md")
        self.assertTrue(self.allowed(shell(local, self.project)))
        with self.assertRaises(tg.GuardError):
            tg.decide(self.project, shell("echo apply_patch", self.project))

    def test_template_repository_origin_disables_the_guard(self):
        payload = edit(".claude/rules/code-style.md", self.project)
        self.remote("upstream", "https://github.com/VadayI/claude-react-mui.git")
        self.assertFalse(self.allowed(payload), "an upstream remote does not make a template repository")
        self.remote("origin", "git@github.com:VadayI/claude-react-mui.git")
        self.assertTrue(self.allowed(payload))
        subprocess.run(["git", "-C", str(self.project), "remote", "set-url", "origin",
                        "https://github.com/acme/shop.git"], check=True)
        self.assertFalse(self.allowed(payload))
        self.assertEqual(tg.normalized_remote("https://user@github.com/VadayI/claude-django.git/"),
                         "github.com/vadayi/claude-django")

    def test_unreadable_manifest_blocks_edits_but_not_other_tools(self):
        self.write("docs/ai/delivery-manifest.json", "{")
        stdin = io.StringIO(json.dumps(edit("src/app.ts", self.project)))
        with mock.patch.object(sys, "stdin", stdin), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(tg.hook(self.project), 2)
        self.assertIn("Cannot verify", err.getvalue())
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(shell("ls", self.project)))):
            self.assertEqual(tg.hook(self.project), 0)

    def test_codex_apply_patch_tool(self):
        """D19: Codex sends apply_patch as a tool name, the patch in tool_input.command."""
        backend = self.project / "backend"
        self.assertFalse(self.allowed(codex_patch("../docs/ai/rules/testing.md", backend)))
        self.assertTrue(self.allowed(codex_patch("../docs/decisions/0004.md", backend)))
        with self.assertRaises(tg.GuardError):
            tg.decide(self.project, {"tool_name": "apply_patch", "tool_input": {"command": "noop"}})
        with self.assertRaises(tg.GuardError):
            tg.decide(self.project, {"tool_name": "apply_patch", "tool_input": {}})

    def test_codex_runtime_replies_with_json_and_exit_zero(self):
        cases = ((codex_patch(".claude/rules/code-style.md", self.project), True),
                 (codex_patch("src/app.ts", self.project), False),
                 ("{", True))
        for payload, blocked in cases:
            data = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
            stdin = mock.Mock(buffer=io.BytesIO(data.encode("utf-8")))
            with mock.patch.object(sys, "stdin", stdin), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(tg.hook(self.project, "codex"), 0)
            if blocked:
                reply = json.loads(out.getvalue())["hookSpecificOutput"]
                self.assertEqual(reply["permissionDecision"], "deny")
                self.assertIn("[D14]", reply["permissionDecisionReason"])
            else:
                self.assertEqual(out.getvalue(), "")

    def test_non_ascii_path_in_utf8_payload(self):
        self.manifest({"docs/ai/rules/zasady-ąę.md": "template"})
        payload = json.dumps(codex_patch("docs/ai/rules/zasady-ąę.md", self.project), ensure_ascii=False)
        stdin = mock.Mock(buffer=io.BytesIO(payload.encode("utf-8")))
        with mock.patch.object(sys, "stdin", stdin), redirect_stdout(io.StringIO()) as out:
            tg.hook(self.project, "codex")
        self.assertIn("deny", out.getvalue())

    def test_cli_status_and_check(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(tg.main(["--root", str(self.project), "--json", "status"]), 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report["mode"], "derived")
        self.assertIn(".claude/rules/code-style.md", report["protected"])
        self.assertNotIn("CLAUDE.md", report["protected"])
        cwd = os.getcwd()
        os.chdir(self.project)
        self.addCleanup(os.chdir, cwd)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(tg.main(["--root", str(self.project), "check", "CLAUDE.md"]), 0)
            self.assertEqual(tg.main(["--root", str(self.project), "check", ".claude/rules/code-style.md"]), 1)


@unittest.skipIf(os.name == "nt", "emulates the POSIX shell form; Windows is accepted manually")
@unittest.skipUnless(shutil.which("bash"), "bash is required for the shell form")
class TemplateGuardHookTests(GuardFixture):
    """§21.2 criterion: the committed D14 hook blocks from a subdirectory without `python`."""

    def setUp(self):
        super().setUp()
        self.bin = Path(self.tmp.name) / "bin"
        self.bin.mkdir()
        (self.bin / "python3").symlink_to(sys.executable)
        git = shutil.which("git")
        (self.bin / "git").symlink_to(git)

    def run_hook(self, payload: dict, extra: dict | None = None) -> str:
        environ = {"PATH": str(self.bin), "GIT_CONFIG_NOSYSTEM": "1", **(extra or {})}
        return hook_check.run_hook(HOOK, project_dir=self.project, cwd=self.project / "backend",
                                   payload=payload, environ=environ, bash=shutil.which("bash"))

    def test_hook_style_and_block_from_subdirectory(self):
        self.assertEqual(hook_check.check_settings(SETTINGS), [])
        backend = self.project / "backend"
        self.assertIsNone(shutil.which("python", path=str(self.bin)))
        self.assertEqual(self.run_hook(edit("../.claude/rules/code-style.md", backend)), "deny")
        self.assertEqual(self.run_hook(edit(str(self.project / "docs/ai/rules/testing.md"), backend)), "deny")
        self.assertEqual(self.run_hook(edit("notes.md", backend)), "allow")
        self.assertEqual(self.run_hook(edit("../docs/decisions/0003.md", backend)), "allow")

    def test_codex_hook_blocks_from_subdirectory(self):
        """D19: the committed Codex form finds the script through git and blocks with JSON."""
        environ = {"PATH": str(self.bin), "GIT_CONFIG_NOSYSTEM": "1"}
        backend = self.project / "backend"
        run = lambda payload, handler=CODEX_HOOK: hook_check.run_codex_hook(
            handler, cwd=backend, payload=payload, environ=environ, bash=shutil.which("bash"))
        self.assertEqual(run(codex_patch("../.claude/rules/code-style.md", backend)), "deny")
        self.assertEqual(run(codex_patch("notes.md", backend)), "allow")
        missing = dict(CODEX_HOOK, command=CODEX_HOOK["command"].replace("template_guard.py", "gone.py"))
        self.assertEqual(run(codex_patch("notes.md", backend), missing), "deny")
        no_tail = dict(CODEX_HOOK, command=CODEX_HOOK["command"].replace(" || exit 2", "").replace(
            "template_guard.py", "gone.py"))
        self.assertEqual(run(codex_patch("notes.md", backend), no_tail), "deny",
                         "python exits 2 for a missing script even without the tail")
        no_python = dict(CODEX_HOOK, command=CODEX_HOOK["command"].replace("${AI_PYTHON:-python3}", "no-python"))
        self.assertEqual(run(codex_patch("notes.md", backend), no_python), "deny", "127 becomes exit 2")

    def test_missing_interpreter_fails_closed(self):
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        environ = {"PATH": str(empty)}
        result = hook_check.run_hook(HOOK, project_dir=self.project, cwd=self.project / "backend",
                                     payload=edit("notes.md", self.project), environ=environ,
                                     bash=shutil.which("bash"))
        self.assertEqual(result, "block")


if __name__ == "__main__":
    unittest.main()
