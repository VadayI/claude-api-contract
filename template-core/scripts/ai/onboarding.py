"""Onboarding of a foreign project (P10): command-line entry point.

Every command works inside one private *run directory* created by
``inventory`` in the system temporary directory (``mkdtemp``, mode 0700, with a
marker file). The target project itself is only read; nothing is written to it
by ``inventory`` or ``export-plan``. Later commands (isolation, report, apply)
are added in further P10 blocks.

Exit codes follow ``readiness.py``: 0 — done/PASS, 1 — FAIL (for example
export limits exceeded), 2 — NOT_VERIFIED or invalid input.

    python scripts/ai/onboarding.py inventory --target ~/src/foreign
    python scripts/ai/onboarding.py export-plan --run-dir <run> [--mode worktree] [--materialize]
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

import onboarding_export as oe
import onboarding_inventory as oi

MARKER = ".onboarding-run"
RUN_FILE = "run.json"
EXIT = {"PASS": 0, "FAIL": 1, "NOT_VERIFIED": 2}


def new_run_dir(target: Path) -> Path:
    """Create a private run directory and record the target path in it.

    Returns: The new directory (``onboarding-*`` under the system temp dir).
    Side effects: Creates the directory (0700), a marker and ``run.json``.
    """
    run = Path(tempfile.mkdtemp(prefix="onboarding-"))
    descriptor = os.open(run / MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("onboarding run directory (P10)\n")
    write_json(run / RUN_FILE, {"schema_version": 1, "target": str(Path(target).resolve())})
    return run


def open_run_dir(path: Path) -> tuple[Path, Path]:
    """Validate an existing run directory and return it with its target.

    Raises: ValueError when the path is not a private onboarding run directory
        created by this tool (marker, not a link, owner and permissions).
    Side effects: Reads metadata and ``run.json``.
    """
    run = Path(path)
    if run.is_symlink() or not run.is_dir() or not (run / MARKER).is_file():
        raise ValueError("not an onboarding run directory")
    if os.name == "posix":
        info = run.stat()
        # Katalog przebiegu musi należeć do bieżącego użytkownika i nie może być dostępny dla innych.
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("run directory must be private to the current user")
    record = json.loads((run / RUN_FILE).read_text(encoding="utf-8"))
    return run, Path(record["target"])


def write_json(path: Path, document: dict) -> None:
    """Write a JSON document into the run directory (UTF-8, LF, sorted keys, 0600)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(document, sort_keys=True, indent=2, ensure_ascii=False) + "\n")


def summary(document: dict) -> dict:
    """Condense an inventory for the console (counts and statuses only)."""
    return {"family": document["family"], "profiles": [p["id"] for p in document["profiles"]],
            "revision": document["revision"]["status"], "files": document["files"]["count"],
            "zones": {name: zone["status"] for name, zone in document["zones"].items()},
            "execution_risks": len(document["risks"]["execution"]),
            "secret_findings": len(document["secrets"]["findings"]),
            "location": document["target"]["location"], "limitations": document["limitations"]}


def command_inventory(args: argparse.Namespace) -> int:
    """Run the read-only inventory and store it in a new run directory."""
    try:
        document = oi.inventory(args.target)
    except ValueError as error:
        print(f"onboarding: {error}", file=sys.stderr)
        return 2
    run = new_run_dir(args.target)
    write_json(run / "inventory.json", document)
    print(json.dumps({"run_dir": str(run), "inventory": str(run / "inventory.json"),
                      "summary": summary(document)}, indent=2, ensure_ascii=False))
    return 0


def command_export_plan(args: argparse.Namespace) -> int:
    """Plan (and optionally materialize) an export inside the run directory."""
    try:
        run, target = open_run_dir(args.run_dir)
        planned = oe.plan(target, args.mode)
    except (ValueError, OSError, json.JSONDecodeError, KeyError) as error:
        print(f"onboarding: {error}", file=sys.stderr)
        return 2
    name = f"export-plan-{args.mode}.json"
    write_json(run / name, planned)
    result = {"plan": str(run / name), "status": planned["status"], "reasons": planned["reasons"],
              "entries": len(planned["entries"]), "excluded": len(planned["excluded"]),
              "renamed": len(planned["renamed"])}
    if args.materialize and planned["status"] == "PASS":
        if (run / "export").exists():
            print("onboarding: export already materialized in this run", file=sys.stderr)
            return 2
        try:
            result["export"] = str(oe.materialize(target, planned, run))
        except (ValueError, OSError) as error:
            print(f"onboarding: {error}", file=sys.stderr)
            return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return EXIT[planned["status"]]


def main(argv: list[str] | None = None) -> int:
    """Parse the command line and dispatch one onboarding command.

    Returns: Exit code per the module documentation; argparse errors exit 2.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    inventory = commands.add_parser("inventory", help="read-only inventory of a foreign project")
    inventory.add_argument("--target", type=Path, required=True)
    inventory.set_defaults(handler=command_inventory)
    export = commands.add_parser("export-plan", help="plan a controlled export (no writes to the target)")
    export.add_argument("--run-dir", type=Path, required=True)
    export.add_argument("--mode", choices=("revision", "worktree"), default="revision")
    export.add_argument("--materialize", action="store_true", help="copy the planned files into <run>/export")
    export.set_defaults(handler=command_export_plan)
    args = parser.parse_args(argv)
    if sys.version_info < (3, 13):
        parser.error("Python 3.13+ is required")
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
