"""Readiness evidence (P11 R2): identities, runner-result ingestion and manual proof.

Python 3.13+ and the standard library suffice. This module turns facts the user
or the runner produced into evidence records bound to one run profile; it never
runs checks, deploys or contacts a target. Functions:

- revision and identity: ``revision_state`` (exact clean revision, Git read-only),
  ``artifact_identity`` (``git-tree:``, ``sha256:`` of a file or of a directory
  manifest, ``image:sha256:``) and ``config_identity`` (manifest of the saved
  profile's ``config_files``; secret paths and links are refused, P11-5);
- runner results (P11-8, P11-9): ``load_bindings`` validates the stack bindings
  against the readiness catalog and the named check catalogs; ``runner_records``
  accepts only a schema-valid result for the exact revision and catalog digest
  (local ``.ai-runtime/results`` or a downloaded GitHub artifact);
- manual and target proof (P11-10): ``note_path`` accepts a bounded note only
  under ``docs/deploy/evidence/`` or ``.ai-runtime/readiness/`` after a secret
  scan that never prints the match; ``manual_record`` builds the record.

The resolver (``readiness.py``) still decides the verdict; records here only
carry bindings, never the truth of self-reported proof.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess

import onboarding_markers as om
import readiness
from core_paths import contained_entry
from schema import check_schema, load_json, validate

CORE_ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = CORE_ROOT / "templates/ai/schemas"
NOTE_ROOTS = ("docs/deploy/evidence/", ".ai-runtime/readiness/")
NOTE_LIMIT = 65536
RESULT_LIMIT = 16 * 1024 * 1024
RESULT_SOURCES = ("local", "github")
MANUAL_SOURCES = ("manual", "target")
ROLE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
CHECK_ID = re.compile(r"^[a-z][a-z0-9.-]*$")
HEX = re.compile(r"^[0-9a-f]{40}$")
IMAGE = re.compile(r"^image:sha256:[0-9a-f]{64}$")
GIT_TIMEOUT = 30


def sha256_bytes(content: bytes) -> str:
    """Return the lowercase SHA-256 of exact bytes; no side effects."""
    return hashlib.sha256(content).hexdigest()


def schema_document(name: str) -> dict:
    """Load and check one bundled schema by file name.

    Raises: ValueError/OSError for a missing or unsupported schema.
    Side effects: One read of the installed core schema.
    """
    document = load_json(SCHEMAS / name)
    check_schema(document)
    return document


def git(root: Path, *args: str) -> str:
    """Run one read-only Git query in ``root`` and return its stripped stdout.

    Args: root is the project directory; args are literal Git arguments.
    Returns: Standard output without the trailing newline.
    Raises: ValueError when Git is missing or the query fails.
    Side effects: Subprocess ``git`` with ``GIT_OPTIONAL_LOCKS=0`` (no index
        refresh writes); no network, database or working-tree changes.
    """
    environment = os.environ | {"GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
    try:
        completed = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                                   timeout=GIT_TIMEOUT, shell=False, env=environment, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"git is not available: {error}") from error
    if completed.returncode != 0:
        raise ValueError(f"git {args[0]} failed: {completed.stderr.strip()[:200]}")
    return completed.stdout.strip()


def revision_state(root: Path, revision: str | None = None) -> dict:
    """Bind the run to an exact, clean checked-out commit.

    Args: root is the project directory; revision is a full commit ID or None
        for ``HEAD``.
    Returns: ``{"revision", "tree", "parent"}`` with full IDs (``parent`` equals
        the revision for a root commit).
    Raises: ValueError when the revision is abbreviated, differs from ``HEAD``
        or tracked files are modified (the working tree must be the revision).
    Side effects: Read-only Git queries; untracked files are not inspected here.
    """
    head = git(root, "rev-parse", "--verify", "HEAD^{commit}")
    if revision is not None and (not isinstance(revision, str) or not HEX.fullmatch(revision)):
        raise ValueError("Revision must be a full 40-character commit ID")
    if revision is not None and revision != head:
        raise ValueError("Revision is not the checked-out HEAD; check it out before planning")
    if git(root, "status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Tracked files are modified; readiness needs the exact revision checked out clean")
    tree = git(root, "rev-parse", "--verify", f"{head}^{{tree}}")
    parents = git(root, "rev-list", "--parents", "-n", "1", head).split()
    return {"revision": head, "tree": tree, "parent": parents[1] if len(parents) > 1 else head}


def contained_regular(root: Path, name: str) -> Path:
    """Resolve a POSIX root-relative path to an existing non-linked entry.

    Raises: ValueError for unsafe, secret, linked, escaping or missing entries.
    Side effects: Filesystem metadata reads only.
    """
    if not isinstance(name, str) or readiness.unsafe_path(name) or "\\" in name or PurePosixPath(name).as_posix() != name:
        raise ValueError(f"Unsafe path: {name}")
    if om.secret_path(name):
        raise ValueError(f"Secret path refused: {name}")
    path = contained_entry(root, name)
    if not path.exists():
        raise ValueError(f"Missing path: {name}")
    return path


def directory_digest(root: Path, name: str) -> str:
    """Digest a directory as a canonical manifest, like the runner's invalidation digest.

    Args: root is the project directory; name is the root-relative directory.
    Returns: SHA-256 over sorted entries (path, type, file SHA-256, executable bit).
    Raises: ValueError for links, junctions, special files or secret-named files
        inside the tree (an artifact must not ship secrets, P11-5).
    Side effects: Reads metadata and file contents below the directory only.
    """
    directory = contained_regular(root, name)
    if not directory.is_dir():
        raise ValueError(f"Not a directory: {name}")
    manifest: list[dict] = []
    pending = [directory]
    while pending:
        current = pending.pop()
        for entry in sorted(current.iterdir(), key=lambda item: item.name):
            relative = entry.relative_to(directory).as_posix()
            if entry.is_symlink() or entry.is_junction():
                raise ValueError(f"Linked entry in artifact: {relative}")
            mode = entry.lstat().st_mode
            if stat.S_ISDIR(mode):
                manifest.append({"path": relative + "/", "type": "directory"})
                pending.append(entry)
            elif stat.S_ISREG(mode):
                if om.secret_path(f"{name}/{relative}"):
                    raise ValueError(f"Secret-named file in artifact: {relative}")
                manifest.append({"path": relative, "type": "file", "sha256": sha256_bytes(entry.read_bytes()),
                                 "executable": bool(mode & 0o111)})
            else:
                raise ValueError(f"Special file in artifact: {relative}")
    manifest.sort(key=lambda item: item["path"])
    return sha256_bytes(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def artifact_identity(root: Path, spec: str, tree: str) -> str:
    """Resolve the artifact identity of a run (P11-5).

    Args: root is the project directory; spec is ``git-tree`` (default build from
        the revision), ``file:<path>``, ``dir:<path>`` or ``image:sha256:<hex>``;
        tree is the revision's tree ID.
    Returns: ``git-tree:<tree>``, ``sha256:<hex>`` or the image digest.
    Raises: ValueError for an unknown spec or an unsafe/missing path.
    Side effects: Reads the named file or directory only.
    """
    if spec == "git-tree":
        return f"git-tree:{tree}"
    if IMAGE.fullmatch(spec):
        return spec
    kind, _, name = spec.partition(":")
    if kind == "file":
        path = contained_regular(root, name)
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"Not a regular file: {name}")
        return "sha256:" + sha256_bytes(path.read_bytes())
    if kind == "dir":
        return "sha256:" + directory_digest(root, name)
    raise ValueError("Artifact must be git-tree, file:<path>, dir:<path> or image:sha256:<digest>")


def config_identity(root: Path, files: list[str]) -> tuple[str, list[dict]]:
    """Digest the saved profile's non-secret configuration files (P11-5).

    Args: root is the project directory; files is ``config_files`` (POSIX paths).
    Returns: (``sha256:`` of the canonical manifest, the manifest of
        ``{"path", "sha256"}``) — any changed byte yields a new identity.
    Raises: ValueError for secret paths (``.env`` except ``*.example``,
        ``secrets/``, credentials, keys), links, directories or missing files.
    Side effects: Reads the listed files only; never prints their content.
    """
    manifest = []
    for name in sorted(files):
        path = contained_regular(root, name)
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"Config entry is not a regular file: {name}")
        manifest.append({"path": name, "sha256": sha256_bytes(path.read_bytes())})
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + sha256_bytes(encoded), manifest


def check_catalog(root: Path, name: str) -> dict:
    """Read a runner check catalog named by a binding.

    Returns: ``{"path", "catalog_id", "sha256", "checks"}`` (IDs as a set).
    Raises: ValueError/OSError for an unsafe path or a malformed catalog.
    Side effects: One file read.
    """
    path = contained_regular(root, name)
    raw = path.read_bytes()
    document = json.loads(raw.decode("utf-8"))
    if (not isinstance(document, dict) or not isinstance(document.get("catalog_id"), str)
            or not isinstance(document.get("checks"), list)):
        raise ValueError(f"Not a runner check catalog: {name}")
    identifiers = {item.get("id") for item in document["checks"] if isinstance(item, dict)}
    return {"path": name, "catalog_id": document["catalog_id"], "sha256": sha256_bytes(raw),
            "checks": identifiers}


def load_bindings(path: Path, root: Path, kind: str, catalog_path: Path = readiness.CATALOG) -> dict:
    """Validate a stack's readiness bindings (P11-8).

    Args: path is ``templates/ai/readiness-bindings.json`` (or a project copy);
        root resolves the named check catalogs; kind is the project's kind;
        catalog_path is the readiness catalog.
    Returns: ``{"bindings": {...}, "catalogs": {path: check_catalog(...)},
        "target_commands": {...}}`` (the last is empty for version 1).
    Raises: ValueError for schema errors, another kind, an unknown readiness
        rule, a rule without ``runner`` among its proof sources, a check ID
        absent from the named check catalog, ``target_commands`` in a version 1
        file, or target commands for a rule without manual/target proof.
    Side effects: Reads the bindings, the readiness catalog and check catalogs.
    """
    document = load_json(path)
    validate(document, schema_document("readiness-bindings.schema.json"))
    if document["kind"] != kind:
        raise ValueError(f"Bindings are for kind {document['kind']}, project is {kind}")
    rules = {row["id"]: row for row in readiness.load_catalog(catalog_path)[0]}
    catalogs: dict[str, dict] = {}
    for rule_id, binding in sorted(document["bindings"].items()):
        if rule_id not in rules:
            raise ValueError(f"Unknown readiness rule in bindings: {rule_id}")
        if "runner" not in rules[rule_id]["proof"]["sources"]:
            raise ValueError(f"Rule does not accept runner proof: {rule_id}")
        if binding["catalog"] not in catalogs:
            catalogs[binding["catalog"]] = check_catalog(root, binding["catalog"])
        unknown = sorted(set(binding["checks"]) - catalogs[binding["catalog"]]["checks"])
        if unknown:
            raise ValueError(f"Unknown check IDs for {rule_id}: {unknown}")
    commands = document.get("target_commands", {})
    if commands and document["schema_version"] != 2:
        raise ValueError("target_commands require readiness bindings schema_version 2")
    for rule_id, entry in sorted(commands.items()):
        if rule_id not in rules:
            raise ValueError(f"Unknown readiness rule in target_commands: {rule_id}")
        if not set(rules[rule_id]["proof"]["sources"]) & set(MANUAL_SOURCES):
            raise ValueError(f"target_commands need a manual/target rule: {rule_id}")
        for line in (*entry.get("sh", []), *entry.get("ps1", [])):
            if "\n" in line or "\r" in line:
                raise ValueError(f"Target command must be one line: {rule_id}")
    return {"bindings": document["bindings"], "catalogs": catalogs, "target_commands": commands}


def load_result(path: Path) -> tuple[dict, bytes]:
    """Read and schema-check one runner result (``check-result.schema.json``).

    Returns: (decoded result, exact bytes).
    Raises: ValueError for a link, non-file, oversized, duplicate-key or
        schema-invalid result; OSError for unreadable files.
    Side effects: One bounded file read.
    """
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Runner result must be a regular file")
    if path.stat().st_size > RESULT_LIMIT:
        raise ValueError("Runner result is too large")
    raw = path.read_bytes()
    document = load_json(path)
    validate(document, schema_document("check-result.schema.json"))
    if document["finished_at"] < document["started_at"]:
        raise ValueError("Runner result finishes before it starts")
    return document, raw


def rule_status(statuses: dict[str, str], checks: list[str]) -> str:
    """Fold bound check statuses: all PASS → PASS, any FAIL → FAIL, else NOT_VERIFIED."""
    found = [statuses.get(identifier) for identifier in checks]
    if any(status == "FAIL" for status in found):
        return "FAIL"
    if all(status == "PASS" for status in found):
        return "PASS"
    return "NOT_VERIFIED"


def runner_records(profile: dict, rows: list[dict], loaded: dict, result: dict, evidence: str,
                   catalog_digest: str) -> tuple[list[dict], dict]:
    """Turn one exact-revision runner result into readiness records (P11-8, P11-9).

    Args: profile is the run profile; rows its checklist; loaded is
        ``load_bindings`` output; result passed ``load_result``; evidence is the
        root-relative path of the stored result copy; catalog_digest is the
        readiness catalog digest.
    Returns: (records, summary) — records only for checklist rules bound to the
        result's catalog; summary lists ``rules`` with statuses and ``skipped``.
    Raises: ValueError when the result is for another commit or tree, from an
        unbound catalog or from a changed copy of the bound catalog.
    Side effects: None; pure evaluation of decoded inputs.
    """
    if result["candidate"]["commit"] != profile["revision"]:
        raise ValueError("Runner result is for another commit than the run revision")
    if profile["artifact"].startswith("git-tree:") and result["candidate"]["tree"] != profile["artifact"].split(":", 1)[1]:
        raise ValueError("Runner result tree differs from the artifact tree")
    matching = [entry for entry in loaded["catalogs"].values() if entry["catalog_id"] == result["catalog_id"]]
    if not matching:
        raise ValueError(f"Runner catalog {result['catalog_id']} is not bound for readiness")
    if all(entry["sha256"] != result["digests"]["catalog_sha256"] for entry in matching):
        raise ValueError("Runner result was produced by another version of the bound catalog")
    statuses = {check["id"]: check["status"] for check in result["checks"]}
    applicable = {row["id"] for row in rows}
    binding = readiness.profile_digest(profile)
    records, summary = [], {"rules": {}, "skipped": []}
    for rule_id, entry in sorted(loaded["bindings"].items()):
        catalog = loaded["catalogs"][entry["catalog"]]
        if catalog["catalog_id"] != result["catalog_id"] or catalog["sha256"] != result["digests"]["catalog_sha256"]:
            continue
        if rule_id not in applicable:
            summary["skipped"].append(rule_id)
            continue
        status = rule_status(statuses, entry["checks"])
        summary["rules"][rule_id] = status
        records.append({"id": rule_id, "status": status, "source": "runner",
                        "artifact": profile["artifact"], "config": profile["config"], "phase": profile["phase"],
                        "revision": profile["revision"], "profile_digest": binding,
                        "catalog_digest": catalog_digest, "observed_at": result["finished_at"],
                        "evidence": evidence})
    return records, summary


def note_path(root: Path, name: str) -> tuple[str, bytes]:
    """Accept a manual/target evidence note (P11-10).

    Args: root is the project directory; name is a root-relative note path.
    Returns: (normalized POSIX path, note bytes).
    Raises: ValueError outside ``docs/deploy/evidence/`` and
        ``.ai-runtime/readiness/``, for links, non-text, oversized notes, secret
        paths or secret content; the message names only the pattern code and the
        line, never the matched value.
    Side effects: One bounded file read.
    """
    normalized = str(name).replace("\\", "/")
    if not normalized.startswith(NOTE_ROOTS) or normalized.rstrip("/") in (prefix.rstrip("/") for prefix in NOTE_ROOTS):
        raise ValueError("Evidence notes live under docs/deploy/evidence/ or .ai-runtime/readiness/")
    path = contained_regular(root, normalized)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Evidence note must be a regular file")
    if info.st_size > NOTE_LIMIT:
        raise ValueError(f"Evidence note exceeds {NOTE_LIMIT} bytes; keep an excerpt")
    data = path.read_bytes()
    if not om.is_text(data):
        raise ValueError("Evidence note must be text")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("Evidence note must be UTF-8 text") from error
    findings = om.secret_content(data)
    if findings:
        # Nigdy nie drukujemy dopasowania — tylko kod wzorca i numer wiersza.
        described = ", ".join(f"{item['code']} (line {item['line']})" for item in findings)
        raise ValueError(f"Evidence note looks like it contains a secret: {described}; redact it")
    return normalized, data


def manual_record(profile: dict, rule: dict, *, status: str, source: str, evidence: str,
                  recorded_by: str, observed_at: int, catalog_digest: str,
                  note_sha256: str | None = None) -> dict:
    """Build one manual or target evidence record for the run profile.

    Args: profile is the run profile; rule is its checklist row; status is the
        user-confirmed outcome; source is ``manual`` or ``target``; evidence is
        an accepted note path; recorded_by is the recording role; observed_at
        is whole Unix seconds; catalog_digest is the readiness catalog digest;
        note_sha256 pins the note bytes (P12-16; the verdict re-checks it).
    Returns: An evidence record (schema ``readiness-evidence``).
    Raises: ValueError for runner/derived sources, a source the rule does not
        accept, an unknown status or role, or a non-integer time.
    Side effects: None.
    """
    if source not in MANUAL_SOURCES:
        raise ValueError("Manual evidence source must be manual or target; runner results use ingest-runner")
    if rule["proof"]["sources"] == [readiness.DERIVED]:
        raise ValueError(f"{rule['id']} is derived by the resolver and takes no evidence")
    if source not in rule["proof"]["sources"]:
        raise ValueError(f"{rule['id']} accepts {rule['proof']['sources']}, not {source}")
    if status not in readiness.STATUSES:
        raise ValueError("Unknown evidence status")
    if not isinstance(recorded_by, str) or not ROLE.fullmatch(recorded_by):
        raise ValueError("recorded_by must be a role name such as deployment-readiness")
    if type(observed_at) is not int or observed_at < 0:
        raise ValueError("observed_at must be whole Unix seconds")
    record = {"id": rule["id"], "status": status, "source": source, "artifact": profile["artifact"],
              "config": profile["config"], "phase": profile["phase"], "revision": profile["revision"],
              "profile_digest": readiness.profile_digest(profile), "catalog_digest": catalog_digest,
              "observed_at": observed_at, "evidence": evidence, "recorded_by": recorded_by}
    if note_sha256 is not None:
        record["note_sha256"] = note_sha256
    return record


def note_digests(root: Path, records: list[dict]) -> dict[str, str | None]:
    """Current SHA-256 of every manual/target note named by the records (P12-16).

    Args: root is the project; records are evidence records.
    Returns: Note path mapped to its digest, or None when the note is missing,
        moved outside the evidence roots, oversized or now contains a secret.
    Side effects: Bounded reads of the named notes only.
    """
    digests: dict[str, str | None] = {}
    for record in records:
        if record.get("source") not in MANUAL_SOURCES or record.get("evidence") in digests:
            continue
        try:
            digests[record["evidence"]] = sha256_bytes(note_path(root, record["evidence"])[1])
        except (OSError, ValueError):
            digests[record["evidence"]] = None
    return digests


def merge_records(existing: list[dict], new: list[dict]) -> tuple[list[dict], list[str]]:
    """Replace records with the same rule ID and keep the list sorted.

    Returns: (merged records sorted by ID, IDs that were replaced).
    Raises: ValueError when the merged list is not valid evidence.
    Side effects: None.
    """
    merged = {record["id"]: record for record in existing}
    replaced = sorted(record["id"] for record in new if record["id"] in merged)
    merged |= {record["id"]: record for record in new}
    records = [merged[key] for key in sorted(merged)]
    validate(records, schema_document("readiness-evidence.schema.json"))
    return records, replaced
