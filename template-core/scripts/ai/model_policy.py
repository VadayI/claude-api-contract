"""Check the family model and effort policy (D22) without changing any file."""

import argparse
import json
from pathlib import Path
import sys

from core_paths import contained
from schema import load_json

# D22.4: model w procedurze dozwolony tylko dla procedur mechanicznych.
MECHANICAL = frozenset({"preflight", "check-config", "config-check", "plugins"})
MANIFEST = "docs/ai/generated/adapters-manifest.json"


def frontmatter(text: str) -> dict[str, str]:
    """Return top-level ``key: value`` pairs of a Markdown YAML frontmatter block.

    Args: text is a Markdown file. Returns: Keys mapped to raw values; an empty
        mapping when the file has no frontmatter. Raises: nothing.
    Side effects: None. Nested YAML is ignored; only column-0 keys are read.
    """
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}
    fields = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, separator, value = line.partition(":")
        if separator and key and not key[0].isspace():
            fields[key.strip()] = value.strip().strip("\"'")
    return fields


def check(root: Path, legacy: str = "warn") -> tuple[list[str], list[str]]:
    """Collect D22 policy errors and warnings for one project.

    Args: root is the project; legacy is "warn" (P12 W1) or "error" (P12 W2) and
        sets the severity of findings in files not generated from the catalog.
    Returns: (errors, warnings) as human-readable lines.
    Raises: ValueError/OSError for unreadable or malformed JSON inputs.
    Side effects: Reads settings, catalog, manifest and Claude entry points only.
    Business rules: settings never pin a session model (D22.3); every catalog role
        declares effort (D22.1); Fable needs a recorded decision (D22.2); only
        mechanical procedures may pin a model (D22.4).
    """
    errors, warnings = [], []
    legacy_findings = errors if legacy == "error" else warnings
    settings = contained(root, ".claude/settings.json")
    if settings.exists():
        document = load_json(settings)
        if isinstance(document, dict) and "model" in document:
            errors.append(".claude/settings.json: session model is set (D22.3: inherit the user's choice)")
    catalog = load_json(contained(root, "docs/ai/catalog.json"))
    if catalog.get("schema_version") != 2:
        errors.append("docs/ai/catalog.json: catalog v1 declares no role effort (D22.1); migrate to v2")
    for name, role in sorted(catalog.get("roles", {}).items()):
        if catalog.get("schema_version") == 2 and "effort" not in role:
            errors.append(f"role {name}: effort missing (D22.1)")
        if role.get("model") == "fable" and not role.get("model_decision"):
            errors.append(f"role {name}: model fable without model_decision (D22.2)")
    for name, meta in sorted(catalog.get("workflow_meta", {}).items()):
        if "model" in meta and name not in MECHANICAL:
            errors.append(f"workflow {name}: model pinned for a non-mechanical procedure (D22.4)")
    manifest = contained(root, MANIFEST)
    generated = set(load_json(manifest).get("files", {})) if manifest.exists() else set()
    # Pliki z manifestu adapterów pochodzą z katalogu (sprawdzonego wyżej); reszta to legacy.
    for kind, pattern in (("agent", ".claude/agents/*.md"), ("command", ".claude/commands/*.md"),
                          ("skill", ".claude/skills/*/SKILL.md")):
        for path in sorted(root.glob(pattern)):
            name = path.relative_to(root).as_posix()
            if name in generated or path.is_symlink():
                continue
            fields = frontmatter(path.read_text(encoding="utf-8"))
            model = fields.get("model")
            procedure = path.stem if kind == "command" else path.parent.name
            if kind == "agent":
                if model == "fable":
                    legacy_findings.append(f"{name}: model fable without a catalog decision (D22.2)")
                if "effort" not in fields:
                    legacy_findings.append(f"{name}: legacy agent without effort (D22.1)")
            elif model and model != "inherit" and procedure not in MECHANICAL:
                legacy_findings.append(f"{name}: model {model} pinned for a non-mechanical procedure (D22.4)")
    return errors, warnings


def main() -> int:
    """Report the D22 policy state as JSON; never repair.

    Args: CLI --root and --legacy warn|error.
    Returns: 0 no errors (warnings allowed); 1 policy errors; 2 invalid input.
    Side effects: Read-only local I/O; no settings, model, network or DB changes.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--legacy", choices=("warn", "error"), default="warn")
    args = parser.parse_args()
    if sys.version_info < (3, 13):
        parser.error("Python 3.13+ is required")
    try:
        errors, warnings = check(args.root.resolve(), args.legacy)
    except (ValueError, OSError, AttributeError) as error:
        print(f"Model policy error: {error}", file=sys.stderr)
        return 2
    print(json.dumps({"status": "FAIL" if errors else "PASS", "errors": errors, "warnings": warnings}))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
