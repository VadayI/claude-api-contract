"""Onboarding of a foreign project (P10): command-line entry point.

Every command works inside one private *run directory* created by
``inventory`` in the system temporary directory (``mkdtemp``, mode 0700, with a
marker file). The target project itself is only read; nothing is written to it
by any command. ``isolation-plan`` writes the Docker scripts the *user* runs
(the agent never runs Docker, P10-2); ``isolation-check`` judges the saved
``docker inspect`` before the runner may start. ``report`` writes ``REPORT.md``,
its receipt, the ``project.json`` proposal and ``onboarding-plan.json`` into the
run directory; ``apply --plan`` is the only command that writes into the target,
and only the reviewed plan (see ``onboarding_apply.py``). No command runs Git
write operations.

Exit codes follow ``readiness.py``: 0 — done/PASS, 1 — FAIL (for example
export limits exceeded), 2 — NOT_VERIFIED or invalid input.

    python scripts/ai/onboarding.py inventory --target ~/src/foreign
    python scripts/ai/onboarding.py export-plan --run-dir <run> [--mode worktree] [--materialize]
    python scripts/ai/onboarding.py isolation-plan --run-dir <run>
    python scripts/ai/onboarding.py isolation-check --run-dir <run> [--inspect <file>] [--image-inspect <file>] [--probe <file>]
    python scripts/ai/onboarding.py report --run-dir <run> [--ci-mode local|github --maturity <stage>]
    python scripts/ai/onboarding.py apply --plan <run>/onboarding-plan.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

import onboarding_apply as oa
import onboarding_export as oe
import onboarding_inventory as oi
import onboarding_isolation as iso
import onboarding_report as orep

MARKER = ".onboarding-run"
RUN_FILE = "run.json"
EXIT = {"PASS": 0, "FAIL": 1, "NOT_VERIFIED": 2}
# Na Windows os.open bez O_BINARY otwiera deskryptor w trybie tekstowym CRT (LF -> CRLF przy zapisie).
BINARY = getattr(os, "O_BINARY", 0)


def new_run_dir(target: Path) -> Path:
    """Create a private run directory and record the target path in it.

    Returns: The new directory (``onboarding-*`` under the system temp dir).
    Side effects: Creates the directory (0700), a marker and ``run.json``.
    """
    run = Path(tempfile.mkdtemp(prefix="onboarding-"))
    descriptor = os.open(run / MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL | BINARY, 0o600)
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
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) | BINARY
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


def write_text(path: Path, text: str, mode: int = 0o600) -> None:
    """Write a text file into the run directory (UTF-8, LF), replacing an older one."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) | BINARY
    descriptor = os.open(path, flags, mode)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def command_isolation_plan(args: argparse.Namespace) -> int:
    """Stage the export and write the isolation plan and its bash/PowerShell scripts."""
    try:
        run, _ = open_run_dir(args.run_dir)
        planned = iso.isolation_plan(run, run / "export")
    except (ValueError, OSError, json.JSONDecodeError, KeyError) as error:
        print(f"onboarding: {error}", file=sys.stderr)
        return 2
    write_json(run / "isolation-plan.json", planned)
    result = {"plan": str(run / "isolation-plan.json"), "status": planned["status"], "reasons": planned["reasons"],
              "run_id": planned["run_id"]}
    if planned["status"] == "PASS":
        (run / "docker").mkdir(mode=0o700, exist_ok=True)
        (run / "isolation").mkdir(mode=0o700, exist_ok=True)
        scripts = {}
        for shell, suffix in (("bash", "sh"), ("powershell", "ps1")):
            for phase, text in iso.render(planned, run, shell).items():
                path = run / "isolation" / f"{phase}.{suffix}"
                write_text(path, text, 0o700)
                scripts.setdefault(shell, {})[phase] = str(path)
        result.update(scripts=scripts, stage=planned["stage"],
                      next=["run prepare", "onboarding.py isolation-check --run-dir <run>",
                            "run only after PASS", "onboarding.py isolation-check --run-dir <run> --probe "
                            + str(run / iso.FILES["probe"]), "cleanup"])
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return EXIT[planned["status"]]


def read_input(path: Path) -> tuple[object, str]:
    """Read one JSON input (BOM tolerated, as PowerShell 5 writes it) and its SHA-256."""
    data = Path(path).read_bytes()
    return json.loads(data.decode("utf-8-sig")), hashlib.sha256(data).hexdigest()


def command_isolation_check(args: argparse.Namespace) -> int:
    """Judge the created runner (and optionally the probe output); gate the start."""
    try:
        run, _ = open_run_dir(args.run_dir)
        plan = iso.verify_plan(json.loads((run / "isolation-plan.json").read_text(encoding="utf-8")))
        default = {key: run / Path(*value.split("/")) for key, value in iso.FILES.items()}
        chosen = {"inspect": args.inspect or default["inspect"],
                  "image_inspect": args.image_inspect or default["image_inspect"],
                  "context": args.context or default["context"], "version": args.version or default["version"]}
        if args.probe:
            chosen["probe"] = args.probe
        inputs, sources = {}, {}
        for key, path in chosen.items():
            explicit = getattr(args, key, None) or key in ("inspect", "probe")
            if not Path(path).is_file():
                if explicit:
                    raise ValueError(f"{key} file not found: {path}")
                continue
            inputs[key], sources[key] = read_input(path)
        document = iso.report(plan, inputs["inspect"], inputs.get("image_inspect"), inputs.get("context"),
                              inputs.get("version"), inputs.get("probe"), sources)
    except (ValueError, OSError, json.JSONDecodeError, KeyError) as error:
        print(f"onboarding: {error}", file=sys.stderr)
        return 2
    name = "isolation-report.json" if document["phase"] == "pre-start" else "isolation-report-run.json"
    write_json(run / name, document)
    gate = default["gate"]
    if document["phase"] == "pre-start" and document["verdict"] == "PASS" and document["container"].get("id"):
        # Bramka startu: identyfikator dokładnie tego kontenera, który przeszedł kontrolę.
        write_text(gate, document["container"]["id"] + "\n")
    elif gate.exists():
        gate.unlink()
    result = {"report": str(run / name), "phase": document["phase"], "verdict": document["verdict"],
              "counts": document["counts"], "engine": document.get("engine", {}),
              "failed": [f"{item['id']}:{item.get('code', '')}" for item in document["conditions"]
                         if item["status"] == "FAIL"],
              "not_verified": [f"{item['id']}:{item.get('code', '')}" for item in document["conditions"]
                               if item["status"] == "NOT_VERIFIED"],
              "start_allowed": gate.exists()}
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return EXIT[document["verdict"]]


def command_report(args: argparse.Namespace) -> int:
    """Write REPORT.md, its receipt, the project.json proposal and the apply plan."""
    try:
        run, target = open_run_dir(args.run_dir)
        result = orep.report(run, target, args.ci_mode, args.maturity)
    except (ValueError, OSError, json.JSONDecodeError, KeyError) as error:
        print(f"onboarding: {error}", file=sys.stderr)
        return 2
    result["next"] = ("review the report and the plan, fill the agent sections in the run copy, "
                      "run report again, then: onboarding.py apply --plan " + result["plan"])
    print(json.dumps(result, indent=2, ensure_ascii=False))
    # Konflikt bloku zarządzanego to znalezisko (1); poprawny raport bez konfliktów — 0.
    return 1 if result["conflicts"] else 0


def command_apply(args: argparse.Namespace) -> int:
    """Apply a reviewed plan to the target (the only write into the target)."""
    try:
        result = oa.apply(args.plan)
    except (ValueError, OSError, json.JSONDecodeError, KeyError) as error:
        print(f"onboarding: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return oa.EXIT[result["status"]]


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
    isolation = commands.add_parser("isolation-plan", help="write Docker scripts for an isolated run (user executes)")
    isolation.add_argument("--run-dir", type=Path, required=True)
    isolation.set_defaults(handler=command_isolation_plan)
    check = commands.add_parser("isolation-check", help="check docker inspect of the created runner before start")
    check.add_argument("--run-dir", type=Path, required=True)
    check.add_argument("--inspect", type=Path, help="docker inspect of the runner (default: <run>/docker/runner-inspect.json)")
    check.add_argument("--image-inspect", type=Path, help="docker image inspect of the probe image")
    check.add_argument("--context", type=Path, help="docker context inspect")
    check.add_argument("--version", type=Path, help="docker version --format '{{json .}}'")
    check.add_argument("--probe", type=Path, help="probe output after the gated start (post-run check)")
    check.set_defaults(handler=command_isolation_check)
    report = commands.add_parser("report", help="write REPORT.md, receipt, project.json proposal and apply plan")
    report.add_argument("--run-dir", type=Path, required=True)
    report.add_argument("--ci-mode", choices=orep.CI_MODES, help="user's CI choice (no default)")
    report.add_argument("--maturity", choices=orep.MATURITY, help="user's maturity choice (no default)")
    report.set_defaults(handler=command_report)
    apply = commands.add_parser("apply", help="apply a reviewed onboarding plan to the target")
    apply.add_argument("--plan", type=Path, required=True)
    apply.set_defaults(handler=command_apply)
    args = parser.parse_args(argv)
    if sys.version_info < (3, 13):
        parser.error("Python 3.13+ is required")
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
