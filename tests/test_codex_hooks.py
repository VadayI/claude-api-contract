"""P08c (D19): the committed Codex hooks follow the core form, mirror the Claude policies and block."""

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ai"))
import hook_check
import template_guard

CODEX = json.loads((ROOT / ".codex/hooks.json").read_text(encoding="utf-8"))
SETTINGS = json.loads((ROOT / ".claude/settings.json").read_text(encoding="utf-8"))


def handler(event: str, script: str) -> dict:
    """The Codex handler of ``event`` that runs ``script``."""
    return next(hook for group in CODEX["hooks"][event] for hook in group["hooks"] if script in hook["command"])


class CommittedCodexHooksTests(unittest.TestCase):
    """Static checks of `.codex/hooks.json`; no processes."""

    def test_codex_hooks_pass_the_core_check_with_claude_parity(self):
        self.assertEqual([], hook_check.check_codex_hooks(CODEX, SETTINGS))

    def test_expected_policies_and_matchers(self):
        guards = next(group for group in CODEX["hooks"]["PreToolUse"] if group["matcher"] == "^(Bash|apply_patch)$")
        scripts = " ".join(hook["command"] for hook in guards["hooks"])
        self.assertIn("scripts/policy/claude_edit_guard.mjs", scripts)
        self.assertIn("scripts/ai/template_guard.py", scripts)
        self.assertIn("workdir.py", handler("UserPromptSubmit", "workdir.py")["command"])
        self.assertTrue(any(group.get("matcher") == "*" and "workdir.py" in group["hooks"][0]["command"]
                            for group in CODEX["hooks"]["PreToolUse"]))


@unittest.skipIf(os.name == "nt", "emulates the POSIX form; the PowerShell form is accepted manually")
@unittest.skipUnless(shutil.which("bash") and shutil.which("node") and shutil.which("git"), "bash, node, git")
class CommittedCodexHookExecutionTests(unittest.TestCase):
    """Run the committed POSIX commands from a subdirectory, as Codex does (session cwd)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin = Path(self.tmp.name)
        for name, target in (("python3", sys.executable), ("node", shutil.which("node")),
                             ("git", shutil.which("git"))):
            (self.bin / name).symlink_to(target)
        self.environ = {"PATH": str(self.bin), "ALLOW_MNT_SESSION": "1", "HOME": self.tmp.name}

    def run_hook(self, hook: dict, payload: dict) -> str:
        return hook_check.run_codex_hook(hook, cwd=ROOT / "docs/ai", payload=payload, environ=self.environ,
                                         bash=shutil.which("bash"))

    def patch(self, path: str) -> dict:
        return {"hook_event_name": "PreToolUse", "tool_name": "apply_patch", "cwd": str(ROOT / "docs/ai"),
                "tool_input": {"command": f"*** Begin Patch\n*** Update File: {path}\n@@\n-a\n+b\n*** End Patch"}}

    def test_edit_guard_blocks_apply_patch_on_openapi(self):
        guard = handler("PreToolUse", "claude_edit_guard.mjs")
        self.assertEqual("deny", self.run_hook(guard, self.patch("../../openapi.yml")))
        self.assertEqual("allow", self.run_hook(guard, self.patch("../../spec/main.tsp")))

    def test_gate_and_template_guard_run(self):
        gate = handler("UserPromptSubmit", "workdir.py")
        self.assertEqual("allow", self.run_hook(gate, {"hook_event_name": "UserPromptSubmit", "prompt": "ok"}))
        template = handler("PreToolUse", "template_guard.py")
        # Repozytorium szablonu (origin z template-sources.json): D14 nieaktywny; w kopii pochodnej blokuje.
        expected = "allow" if template_guard.template_source(ROOT) else "deny"
        self.assertEqual(expected, self.run_hook(template, self.patch("../../docs/ai/hooks.md")))
        broken = dict(gate, command=gate["command"].replace("workdir.py", "missing.py"))
        self.assertEqual("deny", self.run_hook(broken, {"hook_event_name": "UserPromptSubmit"}))


if __name__ == "__main__":
    unittest.main()
