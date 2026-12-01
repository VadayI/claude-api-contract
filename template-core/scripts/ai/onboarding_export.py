"""Controlled export of a foreign project for audit and isolated runs (P10, §11.2).

``plan`` decides, without writing anything, which files of either the committed
revision or the current work tree may be copied: secret paths, files with secret
content, symbolic links, submodules, special files (FIFOs, sockets, devices),
unportable names and oversized files are excluded and reported. Agent
configuration of the target (``.claude/``, ``.codex/``, ``CLAUDE.md`` …) is
copied under a neutral name so no runtime loads it as instructions.

``materialize`` writes exactly the planned files into a fresh private directory
of one onboarding run: revision files come from raw blobs, work-tree files are
re-read without following links and must still match the planned SHA-256.
Unlike ``runner.export_candidate`` (which fails closed on the first link and
uses ``git archive``, honouring the target's ``export-ignore`` and filters), an
onboarding export excludes and reports instead of stopping (ADR 0002).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil

import onboarding_git as og
import onboarding_inventory as oi

SCHEMA_VERSION = 1
LIMITS = {"max_files": 20000, "max_total_bytes": 512 << 20, "max_file_bytes": 64 << 20}
AGENT_DIRS = {".claude", ".codex", ".agents", ".cursor", ".windsurf", ".gemini"}
AGENT_FILES = {".mcp.json", "claude.md", "claude.local.md", "agents.md", "gemini.md", ".cursorrules",
               ".windsurfrules"}
QUARANTINE = ".target-data"
WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?$", re.IGNORECASE)


def portable(path: str) -> bool:
    """Tell whether a Git path can be written safely on Linux and Windows.

    Business rule: Absolute paths, traversal, ``.git`` components, backslashes,
        colons, control characters, Windows reserved names and trailing
        dots/spaces are refused so an export cannot escape or be reinterpreted.
    """
    pure = PurePosixPath(path)
    if not path or pure.is_absolute() or pure.as_posix() != path or "\\" in path or ":" in path:
        return False
    for part in pure.parts:
        if part in ("..", ".") or part.lower() == ".git" or part.endswith((".", " ")):
            return False
        if WINDOWS_RESERVED.match(part) or any(ord(char) < 32 for char in part):
            return False
    return True


def destination(path: str) -> str:
    """Map a path to its export name, quarantining agent configuration.

    Returns: The same path, or one whose agent directory/file component carries
        the ``.target-data`` suffix (for example ``.claude.target-data/x``).
    """
    parts = path.split("/")
    mapped = [part + QUARANTINE if part in AGENT_DIRS and index < len(parts) - 1 else part
              for index, part in enumerate(parts)]
    if mapped[-1].lower() in AGENT_FILES:
        mapped[-1] += QUARANTINE
    return "/".join(mapped)


def digest_entries(entries: list[dict]) -> str:
    """Hash the canonical JSON of planned entries (binds materialize to plan)."""
    return hashlib.sha256(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def plan(target: Path, mode: str = "revision", limits: dict | None = None,
         inventory_limits: dict | None = None) -> dict:
    """Plan an export of the revision or of the work tree without writing.

    Args: target is the project root; mode is ``revision`` (HEAD, committed
        files only) or ``worktree`` (tracked files as they are now plus
        untracked, never ignored ones); limits bound counts and sizes.
    Returns: Plan with ``status`` PASS, FAIL (limits) or NOT_VERIFIED (no
        revision), included ``entries``, ``excluded`` paths with reasons,
        quarantined ``renamed`` paths and ``plan_digest``.
    Raises: ValueError for an unknown mode or a missing target directory.
    Side effects: Read-only Git queries and bounded reads (secret scan); work-tree
        files are hashed. Nothing is written.
    """
    if mode not in ("revision", "worktree"):
        raise ValueError("mode must be revision or worktree")
    target = Path(target)
    if not target.is_dir() or target.is_symlink():
        raise ValueError("target must be an existing, non-linked directory")
    limits = {**LIMITS, **(limits or {})}
    scan_limits = {**oi.LIMITS, **(inventory_limits or {})}
    repository = og.repository(target)
    result = {"schema_version": SCHEMA_VERSION, "mode": mode, "status": "PASS", "reasons": [], "entries": [],
              "excluded": [], "renamed": [], "notes": []}
    for key in ("head", "tree"):
        if repository.get(key):
            result["revision" if key == "head" else "tree"] = repository[key]
    if mode == "revision" and not repository.get("head"):
        result.update(status="NOT_VERIFIED", reasons=["no committed revision to export"])
        result["plan_digest"] = digest_entries([])
        return result
    snapshot = oi.collect(target, repository, scan_limits)
    with og.BlobReader(target) if repository["status"] == "AVAILABLE" else oi._NullReader() as reader:
        snapshot.reader = reader if isinstance(reader, og.BlobReader) else None
        secret = {}
        modified = set(snapshot.changes["modified"])
        for finding in oi.secrets(snapshot)["findings"]:
            if finding.get("ignored"):
                continue
            if finding["kind"] == "content":
                # Treść z rewizji liczy się w trybie worktree tylko dla plików niezmienionych.
                relevant = (finding["origin"] == "revision" if mode == "revision"
                            else finding["origin"] == "worktree" or finding["path"] not in modified)
                if not relevant:
                    continue
            secret.setdefault(finding["path"], "secret-content" if finding["kind"] == "content" else finding["code"])
        deleted = set(snapshot.changes["deleted"]) | set(snapshot.changes["type_changed"])
        total = 0
        for path, item in sorted(snapshot.items.items()):
            if mode == "revision" and item["origin"] != "revision":
                continue
            if mode == "worktree" and path in deleted:
                continue
            reason = _exclusion(path, item, secret, limits)
            if reason:
                result["excluded"].append({"path": path, "reason": reason})
                continue
            entry = {"path": path, "dest": destination(path), "source": mode}
            if mode == "revision":
                entry.update(oid=item["oid"], size=item["size"])
            else:
                try:
                    data = og.read_regular(target / path, limits["max_file_bytes"] + 1)
                except OSError:
                    result["excluded"].append({"path": path, "reason": "unreadable"})
                    continue
                if len(data) > limits["max_file_bytes"]:
                    result["excluded"].append({"path": path, "reason": "too-large"})
                    continue
                entry.update(sha256=hashlib.sha256(data).hexdigest(), size=len(data))
            if item.get("hardlink"):
                result["notes"].append({"path": path, "note": "hard link copied as a regular file"})
            if entry["dest"] != path:
                result["renamed"].append({"path": path, "dest": entry["dest"]})
            total += entry["size"] or 0
            result["entries"].append(entry)
    if len(result["entries"]) > limits["max_files"]:
        result["reasons"].append(f"too many files: {len(result['entries'])} > {limits['max_files']}")
    if total > limits["max_total_bytes"]:
        result["reasons"].append(f"export too large: {total} > {limits['max_total_bytes']} bytes")
    if not result["entries"]:
        result["reasons"].append("nothing to export")
    if result["reasons"]:
        result["status"] = "FAIL"
    result["bytes"] = total
    result["limitations"] = sorted(set(snapshot.limitations))
    result["plan_digest"] = digest_entries(result["entries"])
    return result


def _exclusion(path: str, item: dict, secret: dict, limits: dict) -> str | None:
    """Return the exclusion reason for one snapshot item, or None to include it."""
    if not portable(path):
        return "unportable-path"
    if item["kind"] == "symlink":
        return "symlink"
    if item["kind"] == "submodule":
        return "submodule"
    if item["kind"] != "file":
        return "special-file"
    if path in secret:
        return secret[path]
    if item.get("size") is not None and item["size"] > limits["max_file_bytes"]:
        return "too-large"
    return None


def materialize(target: Path, planned: dict, run_dir: Path) -> Path:
    """Write the planned files into ``<run_dir>/export`` and nothing else.

    Args: target is the project root; planned is a PASS plan from :func:`plan`;
        run_dir is the private directory of this onboarding run.
    Returns: The export directory.
    Raises: ValueError when the plan is not PASS, was altered (digest), the
        revision moved, or a work-tree file changed since planning. The partial
        export is removed before raising.
    Side effects: Creates directories (0700) and files (0600) exclusively inside
        the new export directory; reads raw blobs or regular work-tree files.
    """
    if planned.get("status") != "PASS":
        raise ValueError("only a PASS export plan can be materialized")
    if digest_entries(planned["entries"]) != planned.get("plan_digest"):
        raise ValueError("export plan was modified after planning")
    target, root = Path(target), Path(run_dir) / "export"
    if planned["mode"] == "revision" and og.repository(target).get("head") != planned.get("revision"):
        raise ValueError("revision changed since planning")
    root.mkdir(mode=0o700)
    try:
        with og.BlobReader(target) if planned["mode"] == "revision" else oi._NullReader() as reader:
            for entry in planned["entries"]:
                if not portable(entry["dest"]):
                    raise ValueError(f"unportable destination: {entry['dest']}")
                if entry["source"] == "revision":
                    data = reader.read(entry["oid"])
                    if data is None or len(data) != entry["size"]:
                        raise ValueError(f"blob unavailable: {entry['path']}")
                else:
                    data = og.read_regular(target / entry["path"])
                    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
                        raise ValueError(f"changed since planning: {entry['path']}")
                _write(root, entry["dest"], data)
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        raise
    return root


def _write(root: Path, relative: str, data: bytes) -> None:
    """Create one file exclusively under root, creating private parent folders."""
    path = root
    for part in relative.split("/")[:-1]:
        path = path / part
        if path.is_symlink():
            raise ValueError(f"linked export folder: {relative}")
        path.mkdir(mode=0o700, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path / relative.split("/")[-1], flags, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
