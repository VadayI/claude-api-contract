"""D19 fixtures: one hook protocol for Claude Code (exit 2) and Codex CLI (JSON, exit 0)."""

import io
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ai"))
import hook_output


class BinaryStdin:
    """A stdin double with a ``buffer`` like ``sys.stdin`` on Windows and POSIX."""

    def __init__(self, data: bytes):
        self.buffer = io.BytesIO(data)


class HookOutputTests(unittest.TestCase):
    """Payload decoding and blocking replies."""

    def test_payload_is_read_as_utf8_bytes(self):
        payload = {"tool_name": "apply_patch", "tool_input": {"command": "*** Update File: docs/ąść.md"}}
        stream = BinaryStdin(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        self.assertEqual(hook_output.read_payload(stream), payload)
        self.assertEqual(hook_output.read_payload(io.StringIO('{"a": 1}')), {"a": 1})
        with self.assertRaises(ValueError):
            hook_output.read_payload(BinaryStdin(b"\xff\xfe"))

    def test_codex_reply_per_event_has_no_forbidden_fields(self):
        pre = hook_output.codex_decision("PreToolUse", "nope")
        self.assertEqual(pre, {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                      "permissionDecision": "deny",
                                                      "permissionDecisionReason": "nope"}})
        self.assertEqual(hook_output.codex_decision("UserPromptSubmit", "nope"),
                         {"decision": "block", "reason": "nope"})
        self.assertEqual(hook_output.codex_decision("", "nope")["decision"], "block")
        for key in ("continue", "stopReason", "suppressOutput"):
            self.assertNotIn(key, json.dumps(pre))

    def test_block_per_runtime(self):
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(hook_output.block("codex", "PreToolUse", "Шаблон ąę", stdout=out, stderr=err), 0)
        line = out.getvalue()
        self.assertTrue(line.isascii(), "Codex JSON must survive any console code page")
        self.assertEqual(json.loads(line)["hookSpecificOutput"]["permissionDecisionReason"], "Шаблон ąę")
        self.assertEqual(err.getvalue(), "")
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(hook_output.block("claude", "PreToolUse", "reason", stdout=out, stderr=err), 2)
        self.assertEqual((out.getvalue(), err.getvalue()), ("", "reason\n"))
        with self.assertRaises(ValueError):
            hook_output.block("other", "PreToolUse", "x")

    def test_event_name(self):
        self.assertEqual(hook_output.event_name({"hook_event_name": "UserPromptSubmit"}), "UserPromptSubmit")
        self.assertEqual(hook_output.event_name(None, "PreToolUse"), "PreToolUse")
        self.assertEqual(hook_output.event_name({"hook_event_name": 3}, "x"), "x")


if __name__ == "__main__":
    unittest.main()
