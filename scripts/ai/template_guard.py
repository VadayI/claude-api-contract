#!/usr/bin/env python3
"""D14: files delivered by a template are read-only for agents in a derived project.

A derived project receives rules, agents, commands, skills, docs and scripts from
its template. Their paths are recorded in delivery manifests that differ in shape
between the templates; this module reads all of them in one way:

- ``docs/ai/production-manifest.json`` (contract), ``templates/ai/instruction-delivery.json``
  (Django), ``docs/ai/delivery-manifest.json`` (React) and the shared-core pin
  ``docs/ai/core-source.json``: ``files`` maps a project path to metadata; an entry
  with ``"ownership": "template"`` is protected. ``mixed`` and ``project`` entries
  (settings, CLAUDE.md, AGENTS.md, Makefile ...) stay editable.
- Seed inputs (``templates/ai/seed-inputs.json``) are copied once and then belong to
  the project; they are not protected.

The template repositories themselves are where these files are developed, so the
guard is inactive when the ``origin`` remote is one of the repositories listed in
``templates/ai/template-sources.json``. A derived project (another origin, or none
yet) is protected. Local decisions go to ``docs/decisions/``.

``--hook`` is a ``PreToolUse`` hook for Claude Code (exit 0 allows, exit 2 blocks
with a reason on stderr) and, with ``--runtime codex``, for Codex CLI (a JSON
decision on stdout, exit 0; see ``hook_output.py``). Like the other guards it
recognises ``Write``/``Edit``/``NotebookEdit`` paths, the Codex ``apply_patch`` tool
and ``apply_patch`` file headers in ``Bash``/``PowerShell``; arbitrary shell writes
are out of a hook's reach by design (docs/ai/hooks.md).
Template updates run through the delivery scripts (``core_sync.py``, installers),
which are not tool edits and are therefore not blocked.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

from hook_output import add_runtime_argument, block, event_name, read_payload

MANIFESTS = (
    "docs/ai/production-manifest.json",
    "templates/ai/instruction-delivery.json",
    "docs/ai/delivery-manifest.json",
    "docs/ai/core-source.json",
)
SOURCES = "templates/ai/template-sources.json"
LOCAL_DECISIONS = "docs/decisions/"
EDIT_TOOLS = frozenset({"Write", "Edit", "NotebookEdit"})
SHELL_TOOLS = frozenset({"Bash", "PowerShell"})
# Codex: osobne narzędzie, patch w tool_input.command (D19).
PATCH_TOOLS = frozenset({"apply_patch"})
PATH_KEYS = ("file_path", "notebook_path")
PATCH_LINE = re.compile(r"^\*\*\* (?:Add File|Delete File|Update File|Move to): (.+)$")
REMOTE = re.compile(r"^(?:[a-z+]+://)?(?:[^@/]+@)?([^/:]+)[/:](.+?)(?:\.git)?/?$", re.IGNORECASE)


class GuardError(Exception):
    """A manifest or payload that cannot be judged; the hook then blocks (fail-closed)."""


def _key(path: str) -> str:
    """Comparison key: POSIX separators, case-folded on case-insensitive Windows."""
    text = path.replace("\\", "/")
    return text.casefold() if os.name == "nt" else text


def protected_paths(root: Path) -> dict[str, str]:
    """Collect template-owned paths from every delivery manifest present in ``root``.

    Args:
        root: Project root.
    Returns:
        ``{project-relative POSIX path: manifest that delivered it}``; the manifests
        and the template-source list themselves are included when present.
    Raises:
        GuardError for an unreadable manifest or one with an unexpected shape.
    Side effects:
        Reads files only.
    """
    found: dict[str, str] = {}
    for name in MANIFESTS:
        path = root / name
        if not path.is_file():
            continue
        try:
            files = json.loads(path.read_text(encoding="utf-8")).get("files")
        except (OSError, ValueError, AttributeError) as error:
            raise GuardError(f"cannot read {name}: {error}") from error
        if not isinstance(files, dict):
            raise GuardError(f"{name} has no 'files' object")
        for entry, metadata in files.items():
            if isinstance(metadata, dict) and metadata.get("ownership") == "template":
                found.setdefault(PurePosixPath(entry).as_posix(), name)
        found.setdefault(name, name)
    if found and (root / SOURCES).is_file():
        found.setdefault(SOURCES, SOURCES)
    return found


def normalized_remote(url: str) -> str | None:
    """``host/owner/name`` (lower case) from an HTTPS, SSH or scp-style Git URL."""
    match = REMOTE.match(url.strip())
    return f"{match.group(1)}/{match.group(2)}".lower() if match else None


def template_source(root: Path) -> str | None:
    """Return the template repository this checkout is, or ``None`` for a derived project.

    Only ``origin`` counts: a derived project may keep the template as another remote
    (for example ``upstream``) for updates and stays protected.
    """
    try:
        listed = json.loads((root / SOURCES).read_text(encoding="utf-8")).get("repositories", [])
    except (OSError, ValueError, AttributeError):
        return None
    try:
        url = subprocess.run(["git", "-C", str(root), "config", "--get", "remote.origin.url"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    origin = normalized_remote(url) if url.strip() else None
    known = {item.lower().removesuffix(".git") for item in listed if isinstance(item, str)}
    return origin if origin in known else None


def relative(root: Path, raw: str, cwd: Path) -> str | None:
    """Project-relative POSIX path of ``raw`` (relative to ``cwd``), or ``None`` if outside."""
    text = raw.strip().strip("\"'")
    if not text:
        return None
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = cwd / candidate
    # realpath działa też dla nieistniejących plików (Write tworzy nowy plik).
    full, base = Path(os.path.realpath(candidate)), Path(os.path.realpath(root))
    try:
        return full.relative_to(base).as_posix()
    except ValueError:
        if os.name == "nt" and str(full).casefold().startswith(str(base).casefold() + os.sep):
            return full.as_posix()[len(base.as_posix()) + 1:]
        return None


def patch_paths(command: str) -> list[str]:
    """Paths named by ``apply_patch`` file headers; an unparseable patch is an error."""
    paths = [match.group(1).strip() for line in command.splitlines() if (match := PATCH_LINE.match(line.strip()))]
    if not paths:
        raise GuardError("apply_patch command has no recognized file path")
    return paths


def edited_paths(payload: dict) -> list[str]:
    """Paths a tool call would change; empty for tools the guard does not judge."""
    name, tool_input = payload.get("tool_name"), payload.get("tool_input")
    if not isinstance(name, str) or not isinstance(tool_input, dict):
        raise GuardError("missing tool name/input")
    if name in EDIT_TOOLS:
        paths = [tool_input[key] for key in PATH_KEYS if isinstance(tool_input.get(key), str)]
        if not paths:
            raise GuardError(f"{name} payload has no file path")
        return paths
    if name in PATCH_TOOLS:
        command = tool_input.get("command")
        if not isinstance(command, str):
            raise GuardError(f"{name} payload has no patch")
        return patch_paths(command)
    if name in SHELL_TOOLS:
        command = tool_input.get("command")
        if not isinstance(command, str):
            raise GuardError(f"{name} payload has no command")
        # PowerShell jak Bash: rozpoznawany jest tylko apply_patch (D18.4).
        return patch_paths(command) if "apply_patch" in command else []
    return []


def decide(root: Path, payload: dict) -> tuple[bool, str]:
    """Return ``(allowed, reason)`` for one PreToolUse payload.

    Raises:
        GuardError when the payload or a manifest cannot be judged.
    """
    raw = edited_paths(payload)
    if not raw:
        return True, "not an edit"
    cwd = Path(payload.get("cwd") or root)
    targets = [path for path in (relative(root, item, cwd) for item in raw) if path]
    if not targets:
        return True, "outside the project"
    source = template_source(root)
    if source:
        return True, f"template repository {source}"
    protected = {_key(path): (path, manifest) for path, manifest in protected_paths(root).items()}
    hits = [protected[_key(path)] for path in targets if _key(path) in protected]
    if not hits:
        return True, "not delivered by the template"
    path, manifest = hits[0]
    return False, (f"[D14] {path} is delivered by the template ({manifest}) and is read-only in a "
                   f"derived project. Record a local decision in {LOCAL_DECISIONS} instead; change the "
                   "template itself in its own repository and update this project from it.")


def hook(root: Path, runtime: str = "claude") -> int:
    """PreToolUse entry point; blocks also when the call cannot be judged.

    Args: root is the project root; runtime is ``claude`` or ``codex``.
    Returns: 0 allow; Claude: 2 block; Codex: 0 with a JSON block on stdout.
    Side effects: Reads stdin, manifests and ``git config``; writes the decision.
    """
    payload = None
    try:
        payload = read_payload()
        if not isinstance(payload, dict):
            raise GuardError("invalid payload object")
        allowed, reason = decide(root, payload)
    except Exception as error:  # każdy błąd wewnętrzny blokuje (Codex nie ma onFailure)
        # W repozytorium szablonu nic nie jest chronione, więc nieczytelne wywołanie nie blokuje.
        if template_source(root):
            return 0
        return block(runtime, event_name(payload, "PreToolUse"),
                     f"[D14] Cannot verify the edit against the template manifests: {error}")
    if allowed:
        return 0
    return block(runtime, event_name(payload, "PreToolUse"), reason)


def default_root() -> Path:
    """``$CLAUDE_PROJECT_DIR`` when set, else the project that contains this script."""
    configured = os.environ.get("CLAUDE_PROJECT_DIR")
    return Path(configured) if configured else Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    """CLI: ``--hook``, ``status`` or ``check PATH...``.

    Returns:
        ``--hook``: 0 allow, 2 block (Codex: 0 with a JSON block). ``status``: 0. ``check``: 0 all editable,
        1 at least one path protected, 2 unreadable manifest.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path)
    parser.add_argument("--hook", action="store_true", help="read a PreToolUse payload from stdin")
    parser.add_argument("--json", action="store_true")
    add_runtime_argument(parser)
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("status", help="template or derived, and the protected paths")
    check = sub.add_parser("check", help="is each path editable here?")
    check.add_argument("paths", nargs="+")
    args = parser.parse_args(argv)
    root = (args.root or default_root()).resolve()
    if args.hook:
        return hook(root, args.runtime)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        protected = protected_paths(root)
    except GuardError as error:
        print(f"[D14] {error}", file=sys.stderr)
        return 2
    source = template_source(root)
    if args.command == "check":
        rows = []
        for item in args.paths:
            payload = {"tool_name": "Edit", "tool_input": {"file_path": item}, "cwd": str(Path.cwd())}
            allowed, reason = decide(root, payload)
            rows.append({"path": item, "allowed": allowed, "reason": reason})
        print(json.dumps(rows, indent=2) if args.json else
              "\n".join(f"{'EDITABLE ' if row['allowed'] else 'PROTECTED'} {row['path']}: {row['reason']}"
                        for row in rows))
        return 0 if all(row["allowed"] for row in rows) else 1
    report = {"mode": "template" if source else "derived", "template_repository": source,
              "protected_count": len(protected), "local_decisions": LOCAL_DECISIONS,
              "manifests": sorted(set(protected.values()))}
    if args.json:
        print(json.dumps({**report, "protected": sorted(protected)}, indent=2))
    else:
        state = (f"template repository {source}: guard inactive" if source else
                 f"derived project: {len(protected)} template paths are read-only for agents")
        print(f"D14: {state}; manifests {', '.join(report['manifests']) or '-'}; "
              f"local decisions in {LOCAL_DECISIONS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
