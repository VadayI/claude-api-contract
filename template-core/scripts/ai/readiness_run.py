"""Deployment readiness run (P11 R2): command-line orchestration around the resolver.

Every command works in one run directory ``.ai-runtime/readiness/<run>/`` of the
project (never committed). The run ID is ``<profile>-<phase>-<12 hex>`` where the
hex is the start of the run profile's digest, so identical inputs reuse the
directory and any change of revision, artifact, config, target or maturity opens a
new one. Nothing here deploys, runs Docker/SSH/curl against a target or reads a
real ``.env``; commands for the user are rendered, the user runs them (D12).

    python scripts/ai/readiness_run.py plan --profile staging --phase pre_deploy [--artifact dir:dist]
    python scripts/ai/readiness_run.py ingest-runner --run <run> --result .ai-runtime/results/full.json --source local
    python scripts/ai/readiness_run.py add-evidence --run <run> --rule run_stop --source manual --status PASS \
        --note docs/deploy/evidence/staging/run_stop.md --recorded-by deployment-readiness
    python scripts/ai/readiness_run.py verdict --run <run> [--predeploy <pre-deploy verdict.json>]
    python scripts/ai/readiness_run.py report --run <run>
    python scripts/ai/readiness_run.py save-profile --name staging --target staging --exposure private \
        --data synthetic --config-file docker-compose.yml [--yes]
    python scripts/ai/readiness_run.py migrate-maturity

Writes: ``plan``/``ingest-runner``/``add-evidence``/``verdict`` — only the run
directory; ``report`` — only ``docs/deploy/readiness/<profile>.md``, its shared
``.receipt.json`` and, on an ownership conflict, ``<profile>.md.readiness-proposed``
(``readiness_report.py``); ``save-profile --yes`` — only ``deployment.<name>`` of
``docs/project-state/project.json`` after the user saw the diff and agreed;
``migrate-maturity`` — nothing (a proposal, P11-13). Exit codes (P10-16): 0 —
done/READY/READY_WITH_LIMITATIONS, 1 — FAIL/NOT_READY/report conflict, 2 — NOT_VERIFIED, STOP or
invalid input.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
from pathlib import Path
import re
import shlex
import sys
import tempfile
import time

import project_state
import readiness
import readiness_evidence as rev
import readiness_report
from core_paths import contained_entry
from schema import load_json, validate

RUNTIME = ".ai-runtime/readiness"
BINDINGS = "templates/ai/readiness-bindings.json"
RUN_ID = re.compile(r"^[a-z][a-z0-9-]{0,62}-(pre|post)_deploy-[0-9a-f]{12}$")
STAGE_LINE = re.compile(r"^\s*(?:[-*]\s*)?\*\*Maturity stage:\*\*\s*(\S+)", re.MULTILINE)
PROJECT_DOCS = ("docs/PROJECT.md", "PROJECT.md")
EXIT = {"READY": 0, "READY_WITH_LIMITATIONS": 0, "NOT_READY": 1, "NOT_VERIFIED": 2}
SCRIPTS = Path(__file__).resolve().parent
# Na Windows os.open bez O_BINARY otwiera deskryptor w trybie tekstowym CRT (LF -> CRLF).
BINARY = getattr(os, "O_BINARY", 0)


class Stop(ValueError):
    """A precondition the user must resolve first; carries a JSON-ready payload."""

    def __init__(self, message: str, payload: dict):
        super().__init__(message)
        self.payload = payload


def write_text(path: Path, text: str, mode: int = 0o600) -> None:
    """Write UTF-8 text with LF endings atomically (temporary file + replace).

    Side effects: Creates/replaces ``path``; the temporary file lives beside it.
    """
    descriptor, temporary = tempfile.mkstemp(prefix=".readiness-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def write_json(path: Path, document: object) -> None:
    """Write a JSON document (sorted keys, two-space indent, LF, 0600)."""
    write_text(path, json.dumps(document, sort_keys=True, indent=2, ensure_ascii=False) + "\n")


def relative(root: Path, path: Path) -> str:
    """Return a POSIX path relative to ``root``, or the absolute path when outside."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def load_project(root: Path) -> tuple[dict, Path]:
    """Read ``project.json`` and stop on legacy-only maturity (P11-13).

    Returns: (decoded project, its path).
    Raises: Stop when the file or ``maturity.stage`` is missing (with the
        migration proposal when ``PROJECT.md`` has an old stage); ValueError when
        the project fails its schema.
    Side effects: Reads project state and possibly ``PROJECT.md``.
    """
    path = project_state.resolve_state(root, "project.json")
    if not path.is_file():
        raise Stop("docs/project-state/project.json is missing", {"maturity_migration": maturity_proposal(root, None)})
    project = load_json(path)
    maturity = project.get("maturity") if isinstance(project, dict) else None
    if not isinstance(maturity, dict) or "stage" not in maturity:
        raise Stop("project.json has no maturity.stage", {"maturity_migration": maturity_proposal(root, project)})
    validate(project, rev.schema_document("project.schema.json"))
    return project, path


def maturity_proposal(root: Path, project: dict | None, kind: str | None = None) -> dict:
    """Propose ``maturity`` from an old ``PROJECT.md`` stage without writing (P11-13).

    Returns: ``{"status": CURRENT|PROPOSED|UNRESOLVED, ...}`` with ``proposal``
        (``stage`` plus the auditable ``legacy`` floor) when the old stage maps.
    Side effects: Reads ``docs/PROJECT.md`` or ``PROJECT.md`` only.
    """
    if isinstance(project, dict) and isinstance(project.get("maturity"), dict) and "stage" in project["maturity"]:
        return {"status": "CURRENT", "maturity": project["maturity"]}
    if kind is None and isinstance(project, dict):
        kind = (project.get("template") or {}).get("kind")
    for name in PROJECT_DOCS:
        path = root / name
        if path.is_file() and not path.is_symlink():
            match = STAGE_LINE.search(path.read_text(encoding="utf-8", errors="replace"))
            if not match or match.group(1).startswith("<"):
                return {"status": "UNRESOLVED", "source": name, "reason": "no maturity stage declared"}
            value = match.group(1).strip(".,;")
            if kind not in readiness.KINDS:
                return {"status": "UNRESOLVED", "source": name, "original": value,
                        "reason": "template kind unknown; pass --kind"}
            mapped = readiness.migrate_stage(value, kind)
            if mapped["stage"] is None:
                return {"status": "UNRESOLVED", "source": name, "original": value, "reason": "unknown old stage"}
            return {"status": "PROPOSED", "source": name,
                    "proposal": {"maturity": {"stage": mapped["stage"], "legacy": mapped["legacy"]}},
                    "next": "show the proposal to the user; write project.json only after explicit consent"}
    return {"status": "UNRESOLVED", "reason": "no PROJECT.md with a maturity stage"}


def run_id(name: str, profile: dict) -> str:
    """Deterministic run ID for a saved profile name and an exact run profile."""
    return f"{name}-{profile['phase']}-{readiness.profile_digest(profile)[:12]}"


def runtime_dir(root: Path, create: bool) -> Path:
    """Return ``.ai-runtime/readiness`` without following links, optionally creating it."""
    path = contained_entry(root, RUNTIME)
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        contained_entry(root, RUNTIME)
    return path


def open_run(root: Path, identifier: str) -> tuple[Path, dict, dict]:
    """Open an existing run directory and return (path, run metadata, profile).

    Raises: ValueError for a malformed ID, a link, a missing directory or a
        profile that no longer validates.
    """
    if not isinstance(identifier, str) or not RUN_ID.fullmatch(identifier):
        raise ValueError("Unknown run ID format")
    path = contained_entry(root, f"{RUNTIME}/{identifier}")
    if not path.is_dir() or not (path / "run.json").is_file():
        raise ValueError(f"Readiness run not found: {identifier}")
    meta = load_json(path / "run.json")
    profile = load_json(path / "profile.json")
    readiness.validate(profile)
    if run_id(meta["profile_name"], profile) != identifier:
        raise ValueError("Run directory does not match its profile")
    return path, meta, profile


def load_records(run: Path) -> list[dict]:
    """Read the run's evidence records (an empty list when none were recorded)."""
    path = run / "evidence.json"
    return load_json(path) if path.is_file() else []


def bindings_path(root: Path, value: str | None) -> Path | None:
    """Resolve the bindings file: explicit path, or the stack default when present."""
    if value is not None:
        return Path(value) if Path(value).is_absolute() else root / value
    path = root / BINDINGS
    return path if path.is_file() else None


def script_path(root: Path, name: str) -> str:
    """Path of a core script as the user should type it from the project root."""
    return relative(root, SCRIPTS / name)


def render_commands(root: Path, identifier: str, meta: dict, profile: dict, rows: list[dict],
                    loaded: dict | None, shell: str) -> str:
    """Render the user's runner and evidence commands for bash or PowerShell.

    Business rules: Only the runner command is executable; evidence commands are
        commented templates with a ``<PASS|FAIL|NOT_APPLICABLE>`` placeholder —
        the agent never records an outcome the user has not shown (P11-10).
    Side effects: None.
    """
    def quote(value: str) -> str:
        return shlex.quote(value) if shell == "bash" else "'" + value.replace("'", "''") + "'"

    # Ten sam interpreter co `plan` (systemowy python3 bywa starszy niż 3.13, np. w WSL),
    # o ile skrypt jest dla tej samej rodziny systemów; inaczej nazwa z PATH.
    native = (shell == "bash") == (os.name != "nt")
    python = sys.executable if native and sys.executable else ("python3" if shell == "bash" else "python")
    run_tool = [python, script_path(root, "readiness_run.py")]
    call = "" if shell == "bash" else "& "
    lines = (["#!/usr/bin/env bash"] if shell == "bash" else []) + [
        f"# Readiness commands for run {identifier} (profile {meta['profile_name']}, phase {profile['phase']}).",
        f"# Revision {profile['revision']}; artifact {profile['artifact']}; config {profile['config']}.",
        "# Generated by readiness_run.py plan. Nothing here deploys. Run each step yourself,",
        "# keep the output as a note (no secret values) and record it with add-evidence.",
        "# Run from the project root.",
        "set -euo pipefail" if shell == "bash" else "$ErrorActionPreference = 'Stop'", ""]
    applicable = {row["id"]: row for row in rows}
    bound = {rule: entry for rule, entry in (loaded or {}).get("bindings", {}).items() if rule in applicable}
    catalogs = sorted({entry["catalog"] for entry in bound.values()})
    lines.append("# 1. Full runner result for the exact revision (you run it; GitHub artifacts work too).")
    for catalog in catalogs:
        catalog_id = loaded["catalogs"][catalog]["catalog_id"]
        output = f".ai-runtime/results/readiness-{identifier}-{catalog_id}.json"
        runner = [python, script_path(root, "runner.py"), "--repository", ".", "--candidate", profile["revision"],
                  "--base", meta["parent"], "--event", "manual", "--network", "allowed", "--catalog", catalog,
                  "--output", output]
        rules = ", ".join(sorted(rule for rule, entry in bound.items() if entry["catalog"] == catalog))
        lines.append(f"# Proves: {rules}")
        command = call + " ".join(quote(part) for part in runner)
        lines.append(command + (' || echo "runner exit status $?"' if shell == "bash"
                                else "; Write-Host \"runner exit status $LASTEXITCODE\""))
        lines.append(call + " ".join(quote(part) for part in run_tool + ["ingest-runner", "--run", identifier,
                                                                  "--result", output, "--source", "local"]))
        lines.append(f"# GitHub: gh run download <RUN_ID> --dir .ai-runtime/results/github-{identifier}; "
                     "then ingest-runner with --source github.")
    if not catalogs:
        lines.append("# No runner bindings apply to this profile.")
    unbound = sorted(rule for rule, row in applicable.items()
                     if row["proof"]["sources"] == ["runner"] and rule not in bound)
    if unbound:
        lines.append(f"# Runner-only rules without bindings stay NOT_VERIFIED: {', '.join(unbound)}")
    lines += ["", "# 2. Manual and target evidence: one note per rule, then record it."]
    for rule, row in applicable.items():
        sources = [source for source in row["proof"]["sources"] if source in rev.MANUAL_SOURCES]
        if not sources:
            continue
        level = "mandatory" if row["mandatory"] else "advisory"
        lines.append(f"# {rule} [{level}; {'/'.join(sources)}]: {row['proof']['hint']}")
        if "target" in sources and "manual" not in sources:
            lines.append("#   Run the check on the target with its real environment; paste only non-secret output.")
        # P12-16: komendy stosu dla reguły — zawsze jako komentarz (użytkownik uruchamia je sam).
        stack = (loaded or {}).get("target_commands", {}).get(rule, {})
        key = "sh" if shell == "bash" else "ps1"
        if stack.get(key):
            lines.append("#   Stack commands (replace <PLACEHOLDERS>; run them yourself, keep non-secret output):")
            lines += [f"#   > {command}" for command in stack[key]]
        elif stack:
            lines.append(f"#   Stack commands exist only for {'PowerShell' if key == 'sh' else 'bash'}; see the other commands file.")
        note = f"docs/deploy/evidence/{meta['profile_name']}/{rule}.md"
        template = run_tool + ["add-evidence", "--run", identifier, "--rule", rule, "--source", sources[0],
                               "--status", "<PASS|FAIL|NOT_APPLICABLE>", "--note", note,
                               "--recorded-by", "deployment-readiness"]
        lines.append("# " + call + " ".join(quote(part) if not part.startswith("<") else part for part in template))
    lines += ["", "# 3. Verdict (post-deploy reads the matching pre-deploy verdict automatically).",
              call + " ".join(quote(part) for part in run_tool + ["verdict", "--run", identifier]),
              call + " ".join(quote(part) for part in run_tool + ["report", "--run", identifier]), ""]
    return "\n".join(lines)


def command_plan(args: argparse.Namespace) -> dict:
    """Compose the run profile, checklist and user commands into a run directory."""
    root = args.root.resolve()
    project, _ = load_project(root)
    saved = (project.get("deployment") or {}).get(args.profile)
    if saved is None:
        raise Stop(f"No saved deployment profile {args.profile!r}",
                   {"profiles": sorted(project.get("deployment") or {}),
                    "next": "save-profile --name <name> ... shows a diff; write only after the user agrees"})
    state = rev.revision_state(root, args.revision)
    artifact = rev.artifact_identity(root, args.artifact, state["tree"])
    config, manifest = rev.config_identity(root, saved.get("config_files", []))
    profile = readiness.compose(project, args.profile, phase=args.phase, revision=state["revision"],
                                artifact=artifact, config=config)
    rows = readiness.checklist(profile)
    source = bindings_path(root, args.bindings)
    loaded = rev.load_bindings(source, root, profile["kind"]) if source else None
    identifier = run_id(args.profile, profile)
    run = runtime_dir(root, create=True) / identifier
    if run.exists() and load_json(run / "profile.json") != profile:
        raise ValueError(f"Run directory {identifier} holds another profile")
    run.mkdir(mode=0o700, exist_ok=True)
    meta = {"schema_version": 1, "run_id": identifier, "profile_name": args.profile, "parent": state["parent"],
            "tree": state["tree"], "artifact_spec": args.artifact, "config_manifest": manifest,
            "bindings": relative(root, source) if source else None}
    write_json(run / "run.json", meta)
    write_json(run / "profile.json", profile)
    write_json(run / "checklist.json", rows)
    for shell, suffix in (("bash", "sh"), ("powershell", "ps1")):
        write_text(run / f"commands.{suffix}", render_commands(root, identifier, meta, profile, rows, loaded, shell))
    sources: dict[str, int] = {}
    for row in rows:
        for item in row["proof"]["sources"]:
            sources[item] = sources.get(item, 0) + 1
    return {"status": "PLANNED", "run": identifier, "dir": relative(root, run), "profile": profile,
            "rules": len(rows), "mandatory": sum(row["mandatory"] for row in rows), "sources": sources,
            "bindings": meta["bindings"], "commands": [relative(root, run / "commands.sh"),
                                                        relative(root, run / "commands.ps1")],
            "next": "user runs the runner; ingest-runner; manual/target notes with add-evidence; verdict"}


def command_ingest(args: argparse.Namespace) -> dict:
    """Ingest one runner result (local or GitHub artifact) for the run's revision."""
    root = args.root.resolve()
    run, meta, profile = open_run(root, args.run)
    source = bindings_path(root, args.bindings if args.bindings is not None else meta.get("bindings"))
    if source is None:
        raise ValueError("No readiness bindings: templates/ai/readiness-bindings.json is missing")
    loaded = rev.load_bindings(source, root, profile["kind"])
    result, raw = rev.load_result(args.result)
    copy = run / f"runner-{args.source}-{result['catalog_id']}.json"
    rows = readiness.checklist(profile)
    _, catalog_digest = readiness.load_catalog()
    records, summary = rev.runner_records(profile, rows, loaded, result, relative(root, copy), catalog_digest)
    merged, replaced = rev.merge_records(load_records(run), records)
    write_text(copy, raw.decode("utf-8"))
    write_json(run / "evidence.json", merged)
    failed = any(status == "FAIL" for status in summary["rules"].values())
    return {"status": "FAIL" if failed else "INGESTED", "run": args.run, "source": args.source,
            "result": relative(root, copy), "catalog_id": result["catalog_id"], "outcome": result["outcome"],
            "rules": summary["rules"], "skipped": summary["skipped"], "replaced": replaced}


def command_add(args: argparse.Namespace) -> dict:
    """Record one manual or target evidence note for a checklist rule."""
    root = args.root.resolve()
    run, _, profile = open_run(root, args.run)
    rows = {row["id"]: row for row in readiness.checklist(profile)}
    if args.rule not in rows:
        raise ValueError(f"{args.rule} is not in this run's checklist")
    note, data = rev.note_path(root, args.note)
    _, catalog_digest = readiness.load_catalog()
    observed = int(time.time()) if args.now is None else args.now
    record = rev.manual_record(profile, rows[args.rule], status=args.status, source=args.source, evidence=note,
                               recorded_by=args.recorded_by, observed_at=observed, catalog_digest=catalog_digest,
                               note_sha256=rev.sha256_bytes(data))
    merged, replaced = rev.merge_records(load_records(run), [record])
    write_json(run / "evidence.json", merged)
    return {"status": "RECORDED", "run": args.run, "rule": args.rule, "evidence_status": args.status,
            "source": args.source, "note": note, "replaced": replaced}


def command_verdict(args: argparse.Namespace) -> dict:
    """Resolve the verdict for the run and store ``verdict.json``."""
    root = args.root.resolve()
    run, meta, profile = open_run(root, args.run)
    predeploy, used = None, None
    if args.predeploy is not None:
        used = args.predeploy
    elif profile["phase"] == "post_deploy":
        before = run_id(meta["profile_name"], profile | {"phase": "pre_deploy"})
        candidate = runtime_dir(root, create=False) / before / "verdict.json"
        used = candidate if candidate.is_file() else None
    if used is not None:
        predeploy = load_json(Path(used))
    records = load_records(run)
    result = readiness.verdict(profile, records, predeploy=predeploy, now=args.now,
                               notes=rev.note_digests(root, records))
    validate(result, rev.schema_document("readiness-verdict.schema.json"))
    write_json(run / "verdict.json", result)
    counts: dict[str, int] = {}
    for check in result["checks"]:
        counts[check["status"]] = counts.get(check["status"], 0) + 1
    return {"status": result["verdict"], "run": args.run, "phase": result["phase"], "counts": counts,
            "blockers": [check["id"] for check in result["checks"] if check["mandatory"] and check["status"] == "FAIL"],
            "missing": [{"id": check["id"], "reason": check["reason"]} for check in result["checks"]
                        if check["mandatory"] and check["status"] not in ("PASS", "FAIL")],
            "limitations": [check["id"] for check in result["checks"]
                            if not check["mandatory"] and check["status"] not in ("PASS", "NOT_APPLICABLE")],
            "predeploy": relative(root, Path(used)) if used is not None else None,
            "verdict": relative(root, run / "verdict.json"), "deployment_performed": False}


def command_report(args: argparse.Namespace) -> dict:
    """Write the profile's readiness report from the stored verdicts of both phases."""
    root = args.root.resolve()
    _, meta, profile = open_run(root, args.run)
    return readiness_report.report(root, meta["profile_name"], profile, meta)


def command_save(args: argparse.Namespace) -> dict:
    """Show (and with ``--yes`` write) one saved deployment profile in project.json."""
    root = args.root.resolve()
    project, path = load_project(root)
    saved = {"target": args.target, "exposure": args.exposure, "data": args.data,
             "config_files": sorted(set(args.config_file or []))}
    if args.contract_mode is not None:
        saved["contract_mode"] = args.contract_mode
    if args.description is not None:
        saved["description"] = args.description
    if not readiness.PROFILE_NAME.fullmatch(args.name):
        raise ValueError("Profile name must be a lowercase identifier (a-z, 0-9, -)")
    readiness.validate_saved(saved, project["template"]["kind"])
    rev.config_identity(root, saved["config_files"])
    updated = json.loads(json.dumps(project))
    updated.setdefault("deployment", {})[args.name] = saved
    validate(updated, rev.schema_document("project.schema.json"))
    before = path.read_text(encoding="utf-8")
    after = json.dumps(updated, indent=2, ensure_ascii=False) + "\n"
    name = relative(root, path)
    diff = "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True), name, name))
    if before == after or (project.get("deployment") or {}).get(args.name) == saved:
        return {"status": "UNCHANGED", "written": False, "path": name}
    if not args.yes:
        return {"status": "PROPOSED", "written": False, "path": name, "diff": diff,
                "next": "show the diff to the user; rerun with --yes only after explicit consent"}
    destination = project_state.writable_state_path(root, "project.json")
    write_text(destination, after, 0o644)
    return {"status": "WRITTEN", "written": True, "path": relative(root, destination), "diff": diff}


def command_migrate(args: argparse.Namespace) -> dict:
    """Propose ``maturity`` from an old ``PROJECT.md`` stage; never writes (P11-13)."""
    root = args.root.resolve()
    path = project_state.resolve_state(root, "project.json")
    project = load_json(path) if path.is_file() else None
    return maturity_proposal(root, project, args.kind)


def parser() -> argparse.ArgumentParser:
    """Build the argument parser for all readiness commands."""
    main_parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = main_parser.add_subparsers(dest="command", required=True)

    def add(name: str, handler, text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=text)
        sub.add_argument("--root", type=Path, default=Path.cwd(), help="project root (default: current directory)")
        sub.set_defaults(handler=handler)
        return sub

    plan = add("plan", command_plan, "compose the run profile, checklist and user commands")
    plan.add_argument("--profile", required=True, help="saved profile name in project.json deployment")
    plan.add_argument("--phase", choices=readiness.PHASES, required=True)
    plan.add_argument("--revision", help="full commit ID (default: HEAD; must be checked out clean)")
    plan.add_argument("--artifact", default="git-tree", help="git-tree | file:<path> | dir:<path> | image:sha256:<hex>")
    plan.add_argument("--bindings", help=f"readiness bindings (default: {BINDINGS} when present)")
    ingest = add("ingest-runner", command_ingest, "ingest a runner result for the exact revision")
    ingest.add_argument("--run", required=True)
    ingest.add_argument("--result", type=Path, required=True)
    ingest.add_argument("--source", choices=rev.RESULT_SOURCES, required=True)
    ingest.add_argument("--bindings")
    evidence = add("add-evidence", command_add, "record a manual or target evidence note")
    evidence.add_argument("--run", required=True)
    evidence.add_argument("--rule", required=True)
    evidence.add_argument("--source", choices=rev.MANUAL_SOURCES, required=True)
    evidence.add_argument("--status", choices=readiness.STATUSES, required=True)
    evidence.add_argument("--note", required=True)
    evidence.add_argument("--recorded-by", required=True)
    evidence.add_argument("--now", type=int, help="observation time (whole Unix seconds; default: now)")
    resolved = add("verdict", command_verdict, "resolve and store the verdict")
    resolved.add_argument("--run", required=True)
    resolved.add_argument("--predeploy", type=Path, help="pre-deploy verdict (default: the matching run)")
    resolved.add_argument("--now", type=int)
    reported = add("report", command_report, "write docs/deploy/readiness/<profile>.md from stored verdicts")
    reported.add_argument("--run", required=True)
    save = add("save-profile", command_save, "propose or (with --yes) write a saved deployment profile")
    save.add_argument("--name", required=True)
    save.add_argument("--target", choices=readiness.TARGETS, required=True)
    save.add_argument("--exposure", choices=readiness.EXPOSURES, required=True)
    save.add_argument("--data", choices=readiness.DATA, required=True)
    save.add_argument("--contract-mode", choices=readiness.CONTRACT_MODES)
    save.add_argument("--config-file", action="append", help="non-secret config file (repeatable)")
    save.add_argument("--description")
    save.add_argument("--yes", action="store_true", help="write after the user agreed to the shown diff")
    migrate = add("migrate-maturity", command_migrate, "propose maturity from an old PROJECT.md stage")
    migrate.add_argument("--kind", choices=readiness.KINDS, help="template kind when project.json is missing")
    return main_parser


def main(argv: list[str] | None = None) -> int:
    """Dispatch one readiness command and print its JSON summary.

    Returns: Exit code per the module documentation; argparse errors exit 2.
    Side effects: Writes only as documented for each command.
    """
    args = parser().parse_args(argv)
    if sys.version_info < (3, 13):
        print("readiness: Python 3.13+ is required", file=sys.stderr)
        return 2
    try:
        result = args.handler(args)
    except Stop as stop:
        print(json.dumps(stop.payload | {"status": "STOP", "reason": str(stop)}, indent=2, ensure_ascii=False))
        return 2
    except (ValueError, TypeError, KeyError, OSError) as error:
        print(f"readiness: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    status = result.get("status")
    if status in EXIT:
        return EXIT[status]
    if status in ("FAIL", "CONFLICT"):
        return 1
    if args.command == "migrate-maturity" and status == "UNRESOLVED":
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
