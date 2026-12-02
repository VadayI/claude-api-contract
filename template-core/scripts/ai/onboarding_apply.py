"""Onboarding of a foreign project (P10): the only command that writes into the target.

``apply --plan <run>/onboarding-plan.json`` writes exactly the files the plan
names, and only when every target file still has the hash recorded when the
plan was made (a missing file must still be missing). The plan is produced by
``onboarding.py report``; the user sees it before apply, so the written bytes
are bound to what was shown (plan digest plus the SHA-256 of every source).

Guards (STOP, nothing written):

- the target already derives from a template (``template-lineage.json``) or is a
  template source repository → use ``/update-from-template`` instead;
- the target is on a Windows drive mounted into WSL and the agent process has no
  ``ALLOW_MNT_SESSION=1`` (D17, P10-6);
- any planned path leaves the target, crosses a link, is not on the allowlist,
  or any hash differs from the plan.

New files are created exclusively (``O_EXCL``); replacements go through a
temporary file in the same directory and ``os.replace`` after a final hash
check. Apply never runs Git: it prints the files to review and commit.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import secrets

import onboarding_git as og
from core_paths import contained, contained_entry
from schema import check_schema, load_json, validate

PLAN_FILE = "onboarding-plan.json"
PROPOSED = ".onboarding-proposed"
LINEAGE = "docs/project-state/template-lineage.json"
REPORT = "docs/onboarding/REPORT.md"
RECEIPT = "docs/onboarding/.receipt.json"
PROJECT = "docs/project-state/project.json"
# Jedyne ścieżki, które apply może zapisać w celu; reszta — STOP nawet przy poprawnym digest.
ALLOWED = frozenset({REPORT, REPORT + PROPOSED, RECEIPT, PROJECT, PROJECT + PROPOSED})
CORE_ROOT = Path(__file__).resolve().parents[2]
SCHEMA = CORE_ROOT / "templates/ai/schemas/onboarding-plan.schema.json"
SOURCES = CORE_ROOT / "templates/ai/template-sources.json"
MAX_SOURCE = 4 * 1024 * 1024
EXIT = {"APPLIED": 0, "NOTHING": 0, "STOP": 1}


class Stop(Exception):
    """A guard refused the plan; nothing was written."""


def sha256(data: bytes) -> str:
    """Return ``sha256:<hex>`` of bytes."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def state(path: Path) -> str:
    """Describe one target file as ``absent`` or ``sha256:<hex>`` of its bytes.

    Raises: ValueError when the entry exists but is not a regular file.
    Side effects: ``lstat`` and one read without following a final link.
    """
    try:
        path.lstat()
    except FileNotFoundError:
        return "absent"
    try:
        return sha256(og.read_regular(path))
    except OSError as error:
        raise ValueError(f"not a regular file: {path.name}") from error


def canonical(document: dict) -> bytes:
    """Canonical bytes of a plan without its own digest (sorted keys, UTF-8)."""
    body = {key: value for key, value in document.items() if key != "plan_digest"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def schema() -> dict:
    """Load and check the plan schema."""
    document = load_json(SCHEMA)
    check_schema(document)
    return document


def entry(target: Path, run: Path, name: str, source: str) -> dict:
    """Describe one planned write: current target state and the content to write.

    Args: target is the project root; run the run directory; name the target
        path (on the allowlist); source the run-relative file with the content.
    Returns: ``{path, action, expected, sha256, bytes, source}``.
    Raises: ValueError for paths off the allowlist, unsafe paths or non-files.
    Side effects: Reads the source and, when present, the current target file.
    """
    if name not in ALLOWED:
        raise ValueError(f"path not allowed for apply: {name}")
    expected = state(contained(target, name))
    data = og.read_regular(contained(run, source), MAX_SOURCE + 1)
    if len(data) > MAX_SOURCE:
        raise ValueError(f"source too large: {source}")
    return {"path": name, "action": "create" if expected == "absent" else "replace", "expected": expected,
            "sha256": sha256(data), "bytes": len(data), "source": source}


def build_plan(target: Path, revision: str, entries: list[dict]) -> dict:
    """Seal a plan (digest over the canonical form) and validate it.

    Returns: The plan document; ``files`` sorted by path.
    Side effects: None.
    """
    document = {"schema_version": 1, "target": str(Path(target).resolve()), "revision": revision,
                "source": "report", "files": sorted(entries, key=lambda item: item["path"])}
    document["plan_digest"] = sha256(canonical(document))
    validate(document, schema())
    return document


def template_origin(target: Path) -> str | None:
    """Return the template repository named by the target's ``origin``, if any.

    Side effects: One hardened ``git config --get`` (no hooks, no global config).
    """
    import template_guard
    try:
        listed = json.loads(SOURCES.read_text(encoding="utf-8")).get("repositories", [])
    except (OSError, ValueError, AttributeError):
        listed = []
    if not (target / ".git").exists():
        return None
    try:
        url = og.text(target, "config", "--get", "remote.origin.url")
    except og.GitUnavailable:
        return None
    origin = template_guard.normalized_remote(url) if url else None
    known = {item.lower().removesuffix(".git") for item in listed if isinstance(item, str)}
    return origin if origin in known else None


def guards(target: Path, environ: dict | None = None, platform: str | None = None,
           mountinfo: str | None = None) -> list[str]:
    """Collect the reasons that forbid writing into the target.

    Args: target is the project root; the other arguments are overrides for
        ``workdir.state`` (tests).
    Returns: Human-readable STOP reasons; empty when apply may proceed.
    Side effects: Path metadata reads, the mount table and one hardened Git call.
    """
    import workdir
    reasons = []
    resolved = target.resolve()
    if resolved == CORE_ROOT or CORE_ROOT.is_relative_to(resolved):
        reasons.append("target is the checkout that runs this core; onboarding never writes into its own session")
    location = workdir.state(target, environ, platform, mountinfo)
    if location["blocked"]:
        reasons.append(workdir.message(location).rstrip("\n"))
    if (target / LINEAGE).exists() or (target / LINEAGE).is_symlink():
        reasons.append(f"{LINEAGE} exists: the project already derives from a template; "
                       "use /update-from-template instead of onboarding apply")
    if (target / "template-core/core.json").exists():
        reasons.append("target is a template source repository (template-core/core.json)")
    origin = template_origin(target)
    if origin:
        reasons.append(f"target is the template repository {origin}; use /update-from-template")
    return reasons


def load(plan_path: Path) -> tuple[dict, Path, Path]:
    """Read a plan, check schema and digest, and resolve its run and target.

    Raises: ValueError for an invalid plan, a foreign run directory or a target
        that differs from the one the run was created for.
    Side effects: Reads the plan and ``run.json``.
    """
    import onboarding
    plan_path = Path(plan_path)
    if plan_path.name != PLAN_FILE:
        raise ValueError(f"plan must be <run>/{PLAN_FILE}")
    run, target = onboarding.open_run_dir(plan_path.parent)
    document = load_json(plan_path)
    validate(document, schema())
    if document["plan_digest"] != sha256(canonical(document)):
        raise ValueError("plan digest mismatch: the plan was changed after report")
    if Path(document["target"]) != target.resolve():
        raise ValueError("plan target differs from the run directory target")
    if len({item["path"] for item in document["files"]}) != len(document["files"]):
        raise ValueError("duplicate path in plan")
    return document, run, target


def verify(document: dict, run: Path, target: Path) -> list[tuple[dict, Path, bytes]]:
    """Check every planned write before the first one happens.

    Returns: ``(entry, destination, content)`` triples in plan order.
    Raises: Stop on any path, source or hash mismatch.
    Side effects: Reads sources and current target files.
    """
    checked = []
    for item in document["files"]:
        name = item["path"]
        if name not in ALLOWED:
            raise Stop(f"path not allowed for apply: {name}")
        try:
            destination = contained(target, name)
            content = og.read_regular(contained(run, item["source"]), MAX_SOURCE + 1)
            current = state(destination)
        except (ValueError, OSError) as error:
            raise Stop(f"{name}: {error}") from error
        if sha256(content) != item["sha256"] or len(content) != item["bytes"]:
            raise Stop(f"{name}: source content differs from the reviewed plan")
        if current != item["expected"]:
            raise Stop(f"{name}: target changed since the plan was made (expected {item['expected']}, "
                       f"found {current}); run report again")
        if (item["action"] == "create") != (item["expected"] == "absent"):
            raise Stop(f"{name}: action does not match the expected state")
        checked.append((item, destination, content))
    return checked


def make_parents(target: Path, name: str) -> list[str]:
    """Create missing parent directories one level at a time, never through links.

    Returns: Root-relative directories created.
    Side effects: ``os.mkdir`` (0755) for each missing level.
    """
    created = []
    parts = PurePosixPath(name).parts[:-1]
    for depth in range(1, len(parts) + 1):
        relative = "/".join(parts[:depth])
        path = contained_entry(target, relative)
        if path.is_dir():
            continue
        os.mkdir(path, 0o755)
        created.append(relative + "/")
    return created


def write(target: Path, item: dict, destination: Path, content: bytes) -> None:
    """Write one checked entry: exclusive create or hash-guarded replace.

    Raises: Stop when the file appeared or changed at the last moment.
    Side effects: Creates or replaces exactly one file in the target.
    """
    make_parents(target, item["path"])
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    if item["action"] == "create":
        try:
            descriptor = os.open(destination, flags, 0o644)
        except FileExistsError as error:
            raise Stop(f"{item['path']}: appeared after the check; nothing overwritten") from error
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
        return
    # Zamiana: plik tymczasowy w tym samym katalogu (O_EXCL), ostatnia kontrola hasha, os.replace.
    temporary = destination.with_name(f".{destination.name}.onboarding-{secrets.token_hex(6)}")
    descriptor = os.open(temporary, flags, 0o644)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
        if state(destination) != item["expected"]:
            raise Stop(f"{item['path']}: target changed during apply; nothing overwritten")
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()


def apply(plan_path: Path, environ: dict | None = None, platform: str | None = None,
          mountinfo: str | None = None) -> dict:
    """Apply a reviewed onboarding plan to the target.

    Args: plan_path is ``<run>/onboarding-plan.json``; the rest are guard overrides.
    Returns: ``{status: APPLIED|NOTHING|STOP, target, written, reasons, commit}``.
    Raises: ValueError for an invalid plan or run directory (exit 2).
    Side effects: Writes only the planned files into the target; never runs Git.
    """
    document, run, target = load(plan_path)
    result = {"status": "STOP", "target": str(target), "written": [], "reasons": [], "commit": []}
    if target.is_symlink() or not target.is_dir():
        result["reasons"].append("target is not a directory")
        return result
    result["reasons"] = guards(target, environ, platform, mountinfo)
    if result["reasons"]:
        return result
    if not document["files"]:
        result["status"] = "NOTHING"
        return result
    try:
        for item, destination, content in verify(document, run, target):
            write(target, item, destination, content)
            result["written"].append(item["path"])
    except (Stop, OSError, ValueError) as error:
        result["reasons"].append(str(error))
        return result
    result["status"] = "APPLIED"
    # Git pozostaje po stronie użytkownika: tylko lista plików do przejrzenia i commita.
    result["commit"] = list(result["written"])
    return result
