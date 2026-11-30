"""Hook input/output for both runtimes (D18, D19): Claude Code and Codex CLI.

Claude Code blocks a ``PreToolUse``/``UserPromptSubmit`` call on exit 2 with the
reason on stderr, and its ``"onFailure": "block"`` turns any other failure into a
block. Codex CLI has no ``onFailure``; on native Windows it runs hook commands
through PowerShell, which reports a native exit 2 as 1, and any code other than 2
lets the call through (measured with Codex CLI 0.172.0 in P08c). A Codex hook
therefore blocks with a JSON decision on stdout and exit 0, which no shell
rewrites, and an internal error also becomes a JSON block (fail-closed while the
interpreter starts). ``.codex/hooks.json`` adds ``|| exit 2`` (POSIX) and
``if (-not $?) { exit 2 }`` (PowerShell) for a missing script or interpreter;
``hook_check.py codex`` checks that form.

The payload is read as UTF-8 bytes: on Windows the console code page (cp1251 and
the like) would otherwise garble non-ASCII paths. JSON output is ASCII-only for
the same reason.
"""

from __future__ import annotations

import json
import sys

RUNTIMES = ("claude", "codex")
BLOCK_EXIT = 2


def read_payload(stream=None) -> object:
    """Read and parse one hook payload from stdin as UTF-8.

    Args: stream is a binary or text stream (default: ``sys.stdin``).
    Returns: The parsed JSON value (not necessarily an object).
    Raises: ValueError for invalid UTF-8 or JSON.
    Side effects: Consumes the stream.
    """
    source = sys.stdin if stream is None else stream
    raw = source.buffer.read() if hasattr(source, "buffer") else source.read()
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    return json.loads(text)


def event_name(payload: object, default: str = "") -> str:
    """Return ``hook_event_name`` from a payload, or ``default`` when absent."""
    name = payload.get("hook_event_name") if isinstance(payload, dict) else None
    return name if isinstance(name, str) and name else default


def codex_decision(event: str, reason: str) -> dict:
    """Build the Codex JSON that blocks ``event``.

    Args: event is the hook event name (may be empty); reason is shown to the user.
    Returns: ``hookSpecificOutput`` with ``permissionDecision: deny`` for
        ``PreToolUse``; ``decision: block`` otherwise (``UserPromptSubmit``, and the
        legacy form Codex also accepts for ``PreToolUse`` when the event is unknown).
    Side effects: None.
    Business rule: ``continue``/``stopReason``/``suppressOutput`` must not appear
        in a ``PreToolUse`` reply — Codex then marks the hook failed and runs the tool.
    """
    if event == "PreToolUse":
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": reason}}
    return {"decision": "block", "reason": reason}


def block(runtime: str, event: str, reason: str, stdout=None, stderr=None) -> int:
    """Report a blocking decision in the runtime's protocol.

    Args:
        runtime: ``claude`` or ``codex``.
        event: Hook event name (used by Codex only).
        reason: Human-readable reason.
        stdout, stderr: Streams for tests (default: ``sys.stdout``/``sys.stderr``).
    Returns: The process exit code: 2 for Claude, 0 for Codex (JSON carries the block).
    Raises: ValueError for an unknown runtime.
    Side effects: Writes the reason to stderr (Claude) or one JSON line to stdout (Codex).
    """
    if runtime not in RUNTIMES:
        raise ValueError(f"unknown hook runtime: {runtime}")
    if runtime == "codex":
        out = sys.stdout if stdout is None else stdout
        out.write(json.dumps(codex_decision(event, reason)) + "\n")
        out.flush()
        return 0
    err = sys.stderr if stderr is None else stderr
    if hasattr(err, "reconfigure"):
        err.reconfigure(encoding="utf-8", errors="replace")
    err.write(reason if reason.endswith("\n") else reason + "\n")
    return BLOCK_EXIT


def add_runtime_argument(parser) -> None:
    """Add ``--runtime {claude,codex}`` (default ``claude``) to an argparse parser."""
    parser.add_argument("--runtime", choices=RUNTIMES, default="claude",
                        help="hook protocol: claude (exit 2) or codex (JSON decision, exit 0)")
