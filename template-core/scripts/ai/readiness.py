"""Deterministic readiness resolution; inspection only, never deployment.

Python 3.13+ and the standard library suffice. Proof records must be produced or
reviewed by the caller; this resolver does not authenticate self-reported evidence.
Catalog v2 (P11): every rule names its phase explicitly and the evidence sources
it accepts; the post-deploy requirement on a pre-deploy verdict is derived here.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
import sys
import time

STAGES = ("experiment", "poc", "prototype", "mvp", "beta", "production")
TARGETS = ("vps_smoke", "demo", "staging", "live")
KINDS = ("react", "django", "contract", "adopted")
EXPOSURES = ("local", "private", "public")
DATA = ("synthetic", "real", "sensitive")
PHASES = ("pre_deploy", "post_deploy")
CONTRACT_MODES = ("artifact", "mock")
FEATURES = {"persistence", "workers", "auth", "schema", "frontend", "integrations"}
STATUSES = ("PASS", "FAIL", "NOT_APPLICABLE", "NOT_VERIFIED")
SOURCES = ("runner", "manual", "target")
DERIVED = "derived"
LEGACY = {"demo": "prototype", "prototype": "prototype", "PoC": "poc",
          "MVP": "mvp", "production": "production", "other": "mvp"}
CATALOG = Path(__file__).resolve().parents[2] / "templates/ai/readiness-catalog.json"
CATALOG_VERSION = 2
VERDICT_VERSION = 2
REVISION = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
ARTIFACT = re.compile(r"^(?:git-tree:[0-9a-f]{40}(?:[0-9a-f]{24})?|sha256:[0-9a-f]{64}|image:sha256:[0-9a-f]{64})$")
CONFIG = re.compile(r"^sha256:[0-9a-f]{64}$")
PROFILE_NAME = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
RUN_FIELDS = {"stage", "target", "kind", "exposure", "data", "phase", "features",
              "artifact", "config", "revision", "contract_mode", "legacy"}
SAVED_FIELDS = {"target", "exposure", "data", "contract_mode", "config_files", "description"}
RULE_FIELDS = {"id", "description", "when", "unless", "mandatory", "severity", "proof", "ttl_seconds"}
RECORD_REQUIRED = {"id", "status", "source", "artifact", "config", "phase", "revision",
                   "profile_digest", "catalog_digest", "observed_at", "evidence"}
RECORD_OPTIONAL = {"recorded_by", "note_sha256"}
# P12-16: rekordy manual/target przypinają treść notatki; brak lub zmiana — NOT_VERIFIED.
NOTE_SOURCES = ("manual", "target")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
VERDICTS = ("READY", "READY_WITH_LIMITATIONS", "NOT_READY", "NOT_VERIFIED")
ENUMS = {"stage": STAGES, "target": TARGETS, "kind": KINDS, "exposure": EXPOSURES,
         "data": DATA, "phase": PHASES}
PREDICATES = ENUMS | {"features": FEATURES, "contract_mode": CONTRACT_MODES,
                      "legacy_requirement": {f"legacy_{kind}_{value.lower()}" for kind in ("django", "contract") for value in LEGACY}}


def profile_digest(profile: dict) -> str:
    """Bind a proof to every readiness input, including target and maturity.

    Args: profile is JSON-compatible non-secret configuration.
    Returns: SHA-256 of canonical JSON. Raises TypeError for unsupported values.
    Side effects: None; no filesystem, database or network interaction.
    """
    return hashlib.sha256(json.dumps(profile, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def migrate_stage(value: str, kind: str) -> dict:
    """Map historical stages while retaining a mandatory auditable legacy floor.

    Args: value is the exact old stage; kind is react/django/contract/adopted.
    Returns: Proposed stage and legacy metadata; unknown values remain unresolved.
    Raises: ValueError for an unsupported kind. No writes, DB or network effects.
    Business rules: Explicit 'other' keeps MVP; absence is never an implicit MVP.
    """
    if kind not in KINDS:
        raise ValueError("Unknown template kind")
    stage = LEGACY.get(value)
    requirements = [f"legacy_{kind}_{value.lower()}"] if stage and kind in ("django", "contract") else []
    return {"stage": stage, "legacy": {"original": value, "kind": kind,
            "floor_stage": stage, "required_checks": requirements,
            "resolution": "mapped" if stage else "unresolved"}}


def unsafe_path(path: object) -> bool:
    """Tell whether a proof/config path is not a contained, non-secret relative path.

    Args: path is an untrusted value naming a file relative to the project root.
    Returns: True when the value is not a string, empty, absolute, drive-qualified,
        traversing, or names Git metadata, secrets/credentials or a real ``.env``
        file (``*.example`` files stay allowed, D16).
    Side effects: None; the path is never opened, so no I/O, DB or network.
    """
    if not isinstance(path, str) or not path or ":" in path or path.startswith(("/", "\\")):
        return True
    parts = path.replace("\\", "/").split("/")
    for part in parts:
        if part in ("", ".", "..", ".git") or part.lower() in ("secrets", "credentials"):
            return True
        # Pliki .env są zawsze sekretne; wyjątkiem są wzorce *.example (D16).
        if part.startswith(".env") and not part.endswith(".example"):
            return True
    return False


def validate_legacy(legacy: object, kind: str) -> None:
    """Reject a legacy record that is unresolved or differs from its mapping.

    Args: legacy is the claimed migration record; kind is the template kind.
    Returns: None. Raises ValueError for an altered, stripped or unknown floor.
    Side effects: None; no I/O, database or network.
    """
    if not isinstance(legacy, dict) or not isinstance(legacy.get("original"), str):
        raise ValueError("Invalid legacy migration")
    expected = migrate_stage(legacy["original"], kind)["legacy"]
    if expected["resolution"] != "mapped" or legacy != expected:
        raise ValueError("Unresolved or weakened legacy floor")


def validate(profile: dict) -> None:
    """Reject unresolved or malformed run profiles rather than skip required checks.

    Args: profile contains explicit stage/target/kind/exposure/data/features,
        phase, revision and artifact/config identities; legacy is optional.
    Returns: None. Raises ValueError for missing, unknown or inconsistent fields.
    Side effects: None; no DB/network use. Credentials never belong in a profile.
    Business rules: artifact is ``git-tree:``, ``sha256:`` or ``image:sha256:``;
        config is the ``sha256:`` of the declared non-secret config files.
    """
    if not isinstance(profile, dict):
        raise ValueError("Profile must be an object")
    if set(profile) - RUN_FIELDS:
        raise ValueError(f"Unknown profile fields: {sorted(set(profile) - RUN_FIELDS)}")
    for field, allowed in ENUMS.items():
        if profile.get(field) not in allowed:
            raise ValueError(f"Unknown or missing {field}")
    for field, pattern in (("revision", REVISION), ("artifact", ARTIFACT), ("config", CONFIG)):
        if not isinstance(profile.get(field), str) or not pattern.fullmatch(profile[field]):
            raise ValueError(f"Missing or malformed {field} identity")
    features = profile.get("features")
    if not isinstance(features, list) or any(not isinstance(item, str) or item not in FEATURES for item in features) or len(features) != len(set(features)):
        raise ValueError("Features must be an explicit unique list of verified capabilities")
    if profile["kind"] == "contract":
        if profile.get("contract_mode") not in CONTRACT_MODES:
            raise ValueError("Contract requires artifact/mock mode")
    elif "contract_mode" in profile:
        raise ValueError("Contract mode belongs to contract profiles only")
    if "legacy" in profile:
        validate_legacy(profile["legacy"], profile["kind"])


def validate_saved(saved: dict, kind: str) -> None:
    """Validate a saved deployment profile from ``project.json`` (no run identities).

    Args: saved is one ``deployment.<name>`` entry; kind is the project's kind.
    Returns: None. Raises ValueError for unknown fields, run-only identities
        (revision, artifact, config, phase), unknown enums or unsafe config paths.
    Side effects: None; paths are checked lexically, never opened. No DB/network.
    Business rule (P11-3): stage, kind, features and legacy come from the project,
        the revision/artifact/config/phase from the current run only.
    """
    if kind not in KINDS:
        raise ValueError("Unknown template kind")
    if not isinstance(saved, dict):
        raise ValueError("Saved deployment profile must be an object")
    if set(saved) - SAVED_FIELDS:
        raise ValueError(f"Saved profile has run-only or unknown fields: {sorted(set(saved) - SAVED_FIELDS)}")
    for field in ("target", "exposure", "data"):
        if saved.get(field) not in ENUMS[field]:
            raise ValueError(f"Unknown or missing {field}")
    if kind == "contract":
        if saved.get("contract_mode") not in CONTRACT_MODES:
            raise ValueError("Contract requires artifact/mock mode")
    elif "contract_mode" in saved:
        raise ValueError("Contract mode belongs to contract profiles only")
    files = saved.get("config_files")
    if not isinstance(files, list) or len(files) != len(set(map(str, files))):
        raise ValueError("config_files must be an explicit unique list")
    for name in files:
        # Konfiguracja zapisana w repozytorium: tylko ścieżki POSIX, bez sekretów.
        if unsafe_path(name) or "\\" in name or PurePosixPath(name).as_posix() != name:
            raise ValueError(f"Unsafe config file path: {name}")
    if "description" in saved and (not isinstance(saved["description"], str) or len(saved["description"]) > 500):
        raise ValueError("Description must be a short string")


def compose(project: dict, name: str, *, phase: str, revision: str, artifact: str, config: str) -> dict:
    """Build a run profile from ``project.json``, one saved profile and run identities.

    Args: project is a decoded project configuration; name selects
        ``deployment.<name>``; phase/revision/artifact/config identify this run.
    Returns: A validated run profile (deterministic for identical inputs).
    Raises: ValueError for an unknown/invalid saved profile, unresolved maturity
        or malformed identities. Side effects: None; no I/O, DB or network.
    """
    if not isinstance(name, str) or not PROFILE_NAME.fullmatch(name):
        raise ValueError("Invalid deployment profile name")
    try:
        kind = project["template"]["kind"]
        maturity = project["maturity"]
        saved = project["deployment"][name]
    except (KeyError, TypeError) as error:
        raise ValueError(f"Project has no deployment profile {name!r} or no maturity") from error
    validate_saved(saved, kind)
    profile = {"stage": maturity.get("stage"), "target": saved["target"], "kind": kind,
               "exposure": saved["exposure"], "data": saved["data"],
               "features": sorted(project.get("features", [])), "phase": phase,
               "revision": revision, "artifact": artifact, "config": config}
    if kind == "contract":
        profile["contract_mode"] = saved["contract_mode"]
    if "legacy" in maturity:
        profile["legacy"] = maturity["legacy"]
    validate(profile)
    return profile


def check_predicate(predicate: object) -> None:
    """Reject a predicate with unknown fields or empty/unknown accepted values.

    Args: predicate is one catalog ``when``/``unless`` conjunction.
    Returns: None. Raises ValueError. Side effects: None; no I/O, DB or network.
    """
    if not isinstance(predicate, dict):
        raise ValueError("Predicate must be an object")
    for field, values in predicate.items():
        if field not in PREDICATES or not isinstance(values, list) or not values or any(not isinstance(value, str) or value not in PREDICATES[field] for value in values):
            raise ValueError(f"Invalid predicate values: {field}")


def matches(predicate: dict, profile: dict) -> bool:
    """Evaluate a conjunction of explicit enum/capability predicates.

    Args: predicate maps fields to accepted values; profile is validated input.
    Returns: True if every field matches. Raises ValueError for unknown fields.
    Side effects: None; no database, subprocess or network operations.
    """
    check_predicate(predicate)
    for field, values in predicate.items():
        if field == "legacy_requirement":
            actual = profile.get("legacy", {}).get("required_checks", [])
        else:
            actual = profile.get(field)
        if isinstance(actual, list):
            if not set(actual).intersection(values):
                return False
        elif actual not in values:
            return False
    return True


def check_rule(row: object) -> None:
    """Validate one catalog v2 rule so a malformed entry cannot vanish silently.

    Args: row is a decoded catalog rule.
    Returns: None. Raises ValueError for unknown/missing fields, a mandatory rule
        that is not a blocker (or the reverse), invalid TTL, a ``when`` predicate
        without an explicit phase, or invalid proof sources.
    Side effects: None; no I/O, DB or network.
    """
    if not isinstance(row, dict) or set(row) != RULE_FIELDS:
        raise ValueError("Invalid readiness rule fields")
    if not isinstance(row["id"], str) or not re.fullmatch(r"[a-z][a-z0-9_]*", row["id"]):
        raise ValueError("Invalid readiness rule ID")
    if not isinstance(row["description"], str) or not row["description"].strip():
        raise ValueError("Readiness rule needs a description")
    if not isinstance(row["mandatory"], bool) or row["severity"] != ("blocker" if row["mandatory"] else "advisory"):
        raise ValueError("Invalid requirement severity")
    if type(row["ttl_seconds"]) is not int or row["ttl_seconds"] <= 0:
        raise ValueError("Invalid evidence TTL")
    if not isinstance(row["when"], list) or not row["when"] or not isinstance(row["unless"], list):
        raise ValueError("Invalid requirement applicability")
    for predicate in row["when"] + row["unless"]:
        check_predicate(predicate)
    if any("phase" not in predicate for predicate in row["when"]):
        raise ValueError("Every applicability predicate names its phase")
    proof = row["proof"]
    if not isinstance(proof, dict) or set(proof) != {"sources", "hint"} or not isinstance(proof["hint"], str) or not proof["hint"].strip():
        raise ValueError("Invalid proof description")
    sources = proof["sources"]
    if not isinstance(sources, list) or not sources or len(sources) != len(set(sources)):
        raise ValueError("Invalid proof sources")
    if sources != [DERIVED] and any(source not in SOURCES for source in sources):
        raise ValueError("Invalid proof sources")


def load_catalog(catalog_path: Path = CATALOG) -> tuple[list[dict], str]:
    """Read and validate a readiness catalog v2.

    Args: catalog_path is the JSON catalog file.
    Returns: (rules, SHA-256 of the exact catalog bytes).
    Raises: ValueError for an unsupported version, duplicate IDs or invalid rules;
        filesystem/JSON errors propagate. Side effects: One file read only.
    """
    raw = catalog_path.read_bytes()
    catalog = json.loads(raw.decode("utf-8"))
    if not isinstance(catalog, dict) or catalog.get("schema_version") != CATALOG_VERSION or not isinstance(catalog.get("rules"), list):
        raise ValueError("Unsupported readiness catalog")
    for row in catalog["rules"]:
        check_rule(row)
    identifiers = [row["id"] for row in catalog["rules"]]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("Duplicate readiness IDs")
    return catalog["rules"], hashlib.sha256(raw).hexdigest()


def checklist(profile: dict, catalog_path: Path = CATALOG) -> list[dict]:
    """Resolve stage, deployment and inherited requirements deterministically.

    Args: profile is explicit readiness configuration; catalog_path is a JSON file.
    Returns: Applicable rules sorted by stable ID, with legacy floors retained.
    Raises: ValueError for malformed inputs/catalog; filesystem/JSON errors propagate.
    Side effects: Reads the catalog only, no DB or network; never executes commands.
    """
    validate(profile)
    rules, _ = load_catalog(catalog_path)
    profiles = [profile]
    if profile.get("legacy"):
        profiles.append(profile | {"stage": profile["legacy"]["floor_stage"]})
    result = []
    for row in rules:
        for candidate in profiles:
            if any(matches(condition, candidate) for condition in row["when"]) and not any(matches(condition, candidate) for condition in row["unless"]):
                result.append(dict(row))
                break
    return sorted(result, key=lambda row: row["id"])


def check_record(record: object, derived: set[str]) -> None:
    """Reject malformed, ambiguous or secret-path evidence records.

    Args: record is one decoded evidence record; derived lists rule IDs whose
        status only the resolver may compute.
    Returns: None. Raises ValueError. Side effects: None; the path is not opened.
    """
    if not isinstance(record, dict) or not isinstance(record.get("id"), str):
        raise ValueError("Invalid evidence record")
    if record["id"] in derived:
        raise ValueError(f"Derived requirement cannot take evidence: {record['id']}")
    if RECORD_REQUIRED - record.keys() or set(record) - RECORD_REQUIRED - RECORD_OPTIONAL:
        raise ValueError(f"Evidence record fields are incomplete or unknown: {record['id']}")
    if record["status"] not in STATUSES:
        raise ValueError("Invalid evidence status")
    if record["source"] not in SOURCES:
        raise ValueError("Invalid evidence source")
    if "recorded_by" in record and (not isinstance(record["recorded_by"], str) or not record["recorded_by"].strip()):
        raise ValueError("Invalid evidence author")
    if unsafe_path(record["evidence"]):
        raise ValueError("Evidence requires a sanitized relative non-secret path")
    if "note_sha256" in record and (not isinstance(record["note_sha256"], str) or not SHA256.fullmatch(record["note_sha256"])):
        raise ValueError("Invalid evidence note digest")


def finite(value: object) -> bool:
    """Tell whether a value is a finite JSON number (booleans excluded); no I/O."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def fresh(timestamp: object, current: float, ttl: int) -> bool:
    """Tell whether a Unix timestamp is a finite, non-future value within its TTL.

    Args: timestamp is untrusted; current is the evaluation time; ttl in seconds.
    Returns: bool. Side effects: None; no I/O, DB or network.
    """
    return finite(timestamp) and 0 <= current - timestamp <= ttl


def predeploy_status(profile: dict, predeploy: object, current: float, ttl: int, catalog_digest: str) -> tuple[str, str]:
    """Derive the post-deploy requirement on a pre-deploy verdict (P11-6).

    Args: profile is the post-deploy run profile; predeploy is the decoded
        pre-deploy verdict or None; current is Unix time; ttl and catalog_digest
        come from the requirement and the current catalog.
    Returns: (status, reason). PASS for a fresh, exactly bound READY or
        READY_WITH_LIMITATIONS; FAIL for a bound NOT_READY; otherwise NOT_VERIFIED.
    Raises: ValueError when the supplied verdict is not a verdict object.
    Side effects: None; no I/O, DB or network.
    """
    if predeploy is None:
        return "NOT_VERIFIED", "predeploy_missing"
    if not isinstance(predeploy, dict) or predeploy.get("verdict") not in VERDICTS or not isinstance(predeploy.get("profile"), dict):
        raise ValueError("Pre-deploy input is not a readiness verdict")
    expected = profile | {"phase": "pre_deploy"}
    # Werdykt musi dotyczyć dokładnie tej samej rewizji, artefaktu, konfiguracji i celu.
    if (predeploy.get("schema_version") != VERDICT_VERSION or predeploy["profile"] != expected
            or predeploy.get("profile_digest") != profile_digest(expected)
            or predeploy.get("catalog_digest") != catalog_digest
            or predeploy.get("deployment_performed") is not False):
        return "NOT_VERIFIED", "predeploy_binding"
    if not fresh(predeploy.get("evaluated_at"), current, ttl):
        return "NOT_VERIFIED", "predeploy_stale"
    if predeploy["verdict"] == "NOT_READY":
        return "FAIL", "predeploy_not_ready"
    if predeploy["verdict"] == "NOT_VERIFIED":
        return "NOT_VERIFIED", "predeploy_not_verified"
    return "PASS", "predeploy_ready"


def verdict(profile: dict, evidence: list[dict], *, predeploy: dict | None = None,
            now: float | None = None, catalog_path: Path = CATALOG,
            notes: dict[str, str | None] | None = None) -> dict:
    """Aggregate exact-profile evidence without converting missing proof to PASS.

    Args: profile identifies revision/artifact/config/stage/target/phase; evidence
        contains ID, status, source, bindings, timestamp and a sanitized relative
        evidence path; predeploy is the pre-deploy verdict for post-deploy runs;
        now is Unix time (current time by default); catalog_path selects rules;
        notes maps manual/target note paths to their current SHA-256 (None when
        unreadable) — when given, a record without ``note_sha256`` or with a
        different digest is NOT_VERIFIED (P12-16); None skips the note check.
    Returns: Verdict v2 with the evaluation time (whole Unix seconds), digests,
        per-check status and reason, the source/evidence/expiry when a record was
        supplied, and the deployment-not-performed marker.
    Raises: ValueError for duplicate/invalid proof records or unsafe evidence paths.
    Side effects: Catalog read and optional clock read only; no DB/network/deploy.
    Business rules: Mandatory FAIL outranks missing proof, which outranks optional
        limitations. Wrong bindings or source, future/expired proof and mandatory
        N/A are NOT_VERIFIED. Readiness never proves host access without target
        evidence.
    """
    rows = checklist(profile, catalog_path)
    rules, catalog_digest = load_catalog(catalog_path)
    current = time.time() if now is None else now
    if not finite(current):
        raise ValueError("Invalid evaluation time")
    binding = profile_digest(profile)
    derived = {row["id"] for row in rules if row["proof"]["sources"] == [DERIVED]}
    if not isinstance(evidence, list):
        raise ValueError("Evidence must be a list of records")
    records = {}
    for record in evidence:
        check_record(record, derived)
        if record["id"] in records:
            raise ValueError("Duplicate evidence IDs")
        records[record["id"]] = record
    checks = []
    for row in rows:
        # Pola nieznane są pomijane (bez null), aby wynik spełniał zamknięty schemat.
        entry = {"id": row["id"], "mandatory": row["mandatory"]}
        if row["proof"]["sources"] == [DERIVED]:
            status, reason = predeploy_status(profile, predeploy, current, row["ttl_seconds"], catalog_digest)
            entry["source"] = DERIVED
        elif row["id"] not in records:
            status, reason = "NOT_VERIFIED", "missing"
        else:
            record = records[row["id"]]
            entry |= {"source": record["source"], "evidence": record["evidence"]}
            if type(record["observed_at"]) is int:
                entry |= {"observed_at": record["observed_at"], "expires_at": record["observed_at"] + row["ttl_seconds"]}
            bound = (all(record[field] == profile[field] for field in ("revision", "artifact", "config", "phase"))
                     and record["profile_digest"] == binding and record["catalog_digest"] == catalog_digest)
            if not bound:
                status, reason = "NOT_VERIFIED", "binding"
            elif record["source"] not in row["proof"]["sources"]:
                status, reason = "NOT_VERIFIED", "source"
            elif not fresh(record["observed_at"], current, row["ttl_seconds"]):
                status, reason = "NOT_VERIFIED", "stale"
            elif notes is not None and record["source"] in NOTE_SOURCES and "note_sha256" not in record:
                status, reason = "NOT_VERIFIED", "note_unpinned"
            elif (notes is not None and record["source"] in NOTE_SOURCES
                  and notes.get(record["evidence"]) != record["note_sha256"]):
                status, reason = "NOT_VERIFIED", "note_changed"
            else:
                status, reason = record["status"], "evidence"
        if row["mandatory"] and status == "NOT_APPLICABLE":
            status, reason = "NOT_VERIFIED", "mandatory_not_applicable"
        checks.append(entry | {"status": status, "reason": reason})
    failed = any(row["mandatory"] and row["status"] == "FAIL" for row in checks)
    missing = any(row["mandatory"] and row["status"] != "PASS" for row in checks)
    limited = any(not row["mandatory"] and row["status"] not in ("PASS", "NOT_APPLICABLE") for row in checks)
    result = "NOT_READY" if failed else "NOT_VERIFIED" if missing else "READY_WITH_LIMITATIONS" if limited else "READY"
    return {"schema_version": VERDICT_VERSION, "verdict": result, "phase": profile["phase"],
            "evaluated_at": math.floor(current), "profile_digest": binding, "catalog_digest": catalog_digest,
            "profile": profile, "checks": checks, "deployment_performed": False}


def main() -> int:
    """Print checklist/verdict JSON for explicit profile and evidence files.

    Args: CLI profile path, optional --evidence, --predeploy and --now Unix time.
    Returns: 0 ready/checklist, 1 NOT_READY, 2 NOT_VERIFIED/invalid inputs.
    Side effects: Non-secret input reads and stdout only; no DB/network/deployment.
    Errors: Invalid JSON/config and I/O failures produce an actionable stderr error.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", type=Path)
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--predeploy", type=Path)
    parser.add_argument("--now", type=float)
    args = parser.parse_args()
    if sys.version_info < (3, 13):
        parser.error("Python 3.13+ is required")
    try:
        profile = json.loads(args.profile.read_text(encoding="utf-8"))
        if args.evidence is None:
            if args.predeploy is not None:
                raise ValueError("--predeploy requires --evidence")
            print(json.dumps({"profile_digest": profile_digest(profile), "checks": checklist(profile)}, indent=2))
            return 0
        records = json.loads(args.evidence.read_text(encoding="utf-8"))
        predeploy = None if args.predeploy is None else json.loads(args.predeploy.read_text(encoding="utf-8"))
        result = verdict(profile, records, predeploy=predeploy, now=args.now)
        print(json.dumps(result, indent=2))
        return {"READY": 0, "READY_WITH_LIMITATIONS": 0, "NOT_READY": 1, "NOT_VERIFIED": 2}[result["verdict"]]
    except (ValueError, TypeError, KeyError, OSError) as error:
        print(f"Readiness input error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
