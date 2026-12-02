"""Onboarding of a foreign project (P10): ``REPORT.md``, its receipt and the apply plan.

``report`` turns the run directory (``inventory.json`` and, when the user ran the
isolation scripts, ``isolation-report.json``) into ``docs/onboarding/REPORT.md``
for the target, in English and without timestamps (P10-15), so the same inputs
always give the same bytes.

Ownership model (as in ``generate_adapters``): the report consists of *script
blocks* between ``<!-- onboarding:begin <id> -->`` / ``<!-- onboarding:end <id> -->``
markers (facts, sources, revision, coverage, statuses, risks, isolation summary)
and of everything else, which belongs to the agent and the user (architecture
map, problems, priorities, backlog). ``docs/onboarding/.receipt.json`` stores
the SHA-256 of every script block as last generated. On a re-run a block is
refreshed only when it is still byte-identical to its receipt; an edited,
removed or broken block is kept as it is, and the complete new version goes to
one overwritable ``REPORT.md.onboarding-proposed``. Text outside the markers is
never rewritten.

The command also proposes ``docs/project-state/project.json`` (``kind: adopted``,
P10-7) when the user gave the CI mode and the maturity (no defaults), and writes
``<run>/onboarding-plan.json`` for ``onboarding.py apply``. Nothing is written
into the target here; the target is only read (the previous report).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
import re

import onboarding_apply as oa
import onboarding_git as og
from core_paths import contained, digest
from schema import check_schema, load_json, validate

CORE_ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = CORE_ROOT / "templates/ai/schemas"
BLOCKS = ("summary", "revision", "coverage", "facts", "not-verified", "risks", "isolation", "documentation",
          "backlog-required")
ZONES = ("structure", "stack_entry_points", "dependencies", "config_profiles", "database", "api_schema",
         "auth", "integrations", "background", "deployment", "ci", "tests", "git", "docs_agent_rules")
CI_MODES = ("local", "github")
MATURITY = ("experiment", "poc", "prototype", "mvp", "beta", "production")
MARKER = re.compile(r"^<!-- onboarding:(begin|end) ([a-z][a-z0-9-]*) -->$")
MAX_PREVIOUS = 2 * 1024 * 1024
MAX_LISTED = 20
OUT = "report"


def begin(block: str) -> str:
    """Opening marker line of a script block."""
    return f"<!-- onboarding:begin {block} -->"


def end(block: str) -> str:
    """Closing marker line of a script block."""
    return f"<!-- onboarding:end {block} -->"


def inline(value: object) -> str:
    """Render a value from the target as inline code that cannot break the report.

    Business rule: target paths are data. Control characters and newlines are
    replaced, backticks and HTML comment delimiters are neutralised, so a file
    name can never close a code span or forge a block marker.
    """
    text = "".join("?" if ord(char) < 32 or ord(char) == 127 else char for char in str(value))
    text = text.replace("`", "'").replace("<!--", "<!- -").replace("-->", "- ->")
    return f"`{text}`"


def listed(values: list, limit: int = MAX_LISTED) -> str:
    """Comma-separated inline values, capped with a ``+N more`` suffix; ``none`` when empty."""
    if not values:
        return "none"
    shown = ", ".join(inline(value) for value in values[:limit])
    return shown + (f" (+{len(values) - limit} more)" if len(values) > limit else "")


def scalar(value: object) -> str:
    """Render a fact value deterministically for a one-line summary."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None:
        return "none"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return listed([item if not isinstance(item, (dict, list)) else json.dumps(item, sort_keys=True)
                       for item in value], 10)
    if isinstance(value, dict):
        return "; ".join(f"{key}: {scalar(item)}" for key, item in sorted(value.items())) or "none"
    return inline(value)


def checked(document: object, name: str) -> dict:
    """Validate a run-directory document against a bundled schema."""
    schema = load_json(SCHEMAS / name)
    check_schema(schema)
    validate(document, schema)
    return document


def inputs(run: Path) -> dict:
    """Load the run inputs: inventory (required) and isolation reports (optional).

    Returns: ``{"inventory", "isolation": {phase: {"document", "sha256"}}}``.
    Raises: ValueError when the inventory is missing or a document is invalid.
    Side effects: Reads files of the private run directory only.
    """
    path = run / "inventory.json"
    if not path.is_file():
        raise ValueError("run directory has no inventory.json; run onboarding.py inventory first")
    result = {"inventory": checked(load_json(path), "onboarding-inventory.schema.json"), "isolation": {}}
    for phase, name in (("pre-start", "isolation-report.json"), ("post-run", "isolation-report-run.json")):
        candidate = run / name
        if candidate.is_file():
            data = og.read_regular(candidate)
            document = checked(json.loads(data.decode("utf-8")), "isolation-report.schema.json")
            if document["phase"] != phase:
                raise ValueError(f"{name}: unexpected phase {document['phase']}")
            result["isolation"][phase] = {"document": document, "sha256": hashlib.sha256(data).hexdigest()}
    return result


def documentation_roles(inventory: dict) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Choose one existing document per session-continuity role.

    Returns: ``(map, alternatives)``; the map holds the first valid candidate of
        every role found by the inventory, alternatives the other candidates.
    Side effects: None (lexical checks of ``session_context.documentation_name``).
    """
    import session_context
    roles = inventory["zones"]["docs_agent_rules"].get("facts", {}).get("roles", {})
    chosen, alternatives = {}, {}
    for role, paths in sorted(roles.items()):
        valid = []
        for raw in paths:
            name = str(raw).rstrip("/")
            try:
                session_context.documentation_name(name, role)
            except ValueError:
                continue
            valid.append(name)
        if valid:
            chosen[role] = valid[0]
            if valid[1:]:
                alternatives[role] = valid[1:]
    return chosen, alternatives


def project_proposal(inventory: dict, target: Path, ci_mode: str, maturity: str) -> dict:
    """Build the proposed ``docs/project-state/project.json`` for an adopted project.

    Raises: ValueError for an invalid choice or a proposal that fails the schema.
    Side effects: Path metadata reads in the target (documentation entries).
    Business rule (P10-7): no contract section, no invented features; the map
        names actual documents only, plus this report under ``onboarding``.
    """
    import schema as family_schema
    if ci_mode not in CI_MODES or maturity not in MATURITY:
        raise ValueError("CI mode must be local|github and maturity one of " + "|".join(MATURITY))
    chosen, _ = documentation_roles(inventory)
    chosen["onboarding"] = oa.REPORT
    project = {"schema_version": 1, "template": {"kind": "adopted", "is_scaffold": False},
               "ci": {"execution": ci_mode}, "git": {"merge_policy": "user_command"},
               "orchestration": {"coordinator_read": "reported_files_only"}, "maturity": {"stage": maturity},
               "documentation": dict(sorted(chosen.items())), "features": [], "deployment": {}}
    checked(project, "project.schema.json")
    family_schema.project_links(project, target)
    return project


def block_summary(context: dict) -> str:
    """Identity, stack families, ownership notice, location and the user's choices."""
    inventory = context["inventory"]
    profiles = [f"{inline(p['id'])} at {inline(p['root'])} ({p['family']})" for p in inventory["profiles"]]
    lines = [f"- Project: {inline(inventory['target']['name'])}",
             f"- Stack families: {', '.join(inventory['family'])}",
             f"- Stack profiles: {', '.join(profiles) if profiles else 'none'}"]
    location = inventory["target"]["location"]
    if location == "windows-mount":
        lines.append("- Location: ⚠️ Windows drive mounted into WSL (D17). Audit commands work on a temporary "
                     "copy; `apply` and `/adopt` are blocked without `ALLOW_MNT_SESSION=1`. Moving the project to "
                     "ext4 is the first backlog item.")
    else:
        lines.append(f"- Location: {location}")
    lines.append(f"- CI mode: {context['ci_mode'] or 'not provided'}; maturity: {context['maturity'] or 'not provided'}")
    pre = context["isolation"].get("pre-start")
    lines.append(f"- Isolation check: {pre['document']['verdict'] if pre else 'not run'}")
    lines.append("- Ownership: text between `onboarding:begin`/`onboarding:end` markers is generated by "
                 "`onboarding.py report` and refreshed only while unedited (receipt `docs/onboarding/.receipt.json`); "
                 "an edited block is kept and the new version goes to `REPORT.md.onboarding-proposed`. "
                 "Everything outside the markers belongs to the agent and the user.")
    lines.append("- Instruction files of the target (AGENTS.md, CLAUDE.md, `.claude/`, `.codex/`, …) are quoted "
                 "as data and were never loaded as instructions.")
    return "\n".join(lines)


def block_revision(context: dict) -> str:
    """Audited revision, working-tree differences and file totals."""
    inventory = context["inventory"]
    revision, worktree = inventory["revision"], inventory["worktree"]
    if revision["status"] == "AVAILABLE":
        lines = [f"- Git: branch {inline(revision.get('branch', 'detached'))}, HEAD {inline(revision.get('head', 'unborn'))}, "
                 f"tree {inline(revision.get('tree', 'none'))}, object format {revision.get('object_format', 'unknown')}, "
                 f"shallow: {scalar(revision.get('shallow', False))}, external git dir: "
                 f"{scalar(revision.get('git_dir_external', False))}"]
    elif revision["status"] == "NO_GIT":
        lines = ["- Git: none (NO_GIT); the revision is NOT_VERIFIED and the audit covered the directory as found."]
    else:
        lines = [f"- Git: NOT_VERIFIED ({inline(revision.get('reason', 'unknown'))})"]
    dirty = any(worktree[key] for key in ("modified", "deleted", "type_changed", "untracked"))
    lines.append(f"- Working tree differs from the revision: {scalar(dirty)}")
    for key in ("modified", "deleted", "type_changed", "untracked", "ignored"):
        lines.append(f"  - {key.replace('_', ' ')} ({len(worktree[key])}): {listed(worktree[key])}")
    lines.append(f"- Files seen: {inventory['files']['count']} ({inventory['files']['bytes']} bytes)")
    lines.append("- Sources of every fact are the root-relative paths listed in the coverage table and below.")
    return "\n".join(lines)


def block_coverage(context: dict) -> str:
    """The fourteen inventory zones with status and sources."""
    rows = ["| Zone | Status | Count | Sources |", "|---|---|---|---|"]
    for name in ZONES:
        zone = context["inventory"]["zones"][name]
        sources = listed(zone["sources"], 8) + (" (truncated)" if zone["truncated"] else "")
        rows.append(f"| {name} | {zone['status']} | {zone['count']} | {sources.replace('|', '\\|')} |")
    return "\n".join(rows)


def block_facts(context: dict) -> str:
    """Stack profiles and per-zone facts, rendered deterministically."""
    inventory = context["inventory"]
    lines = []
    for profile in inventory["profiles"]:
        details = {key: value for key, value in profile.items() if key not in ("id", "root", "family")}
        lines.append(f"- Profile {inline(profile['id'])} ({profile['family']}) at {inline(profile['root'])}: "
                     f"{scalar(details)}")
    for name in ZONES:
        facts = inventory["zones"][name].get("facts")
        if not facts or name in ("structure", "docs_agent_rules"):
            continue
        lines.append(f"- {name}:")
        for key, value in sorted(facts.items()):
            if isinstance(value, dict) and all(isinstance(item, dict) for item in value.values()):
                for sub, item in sorted(value.items()):
                    lines.append(f"  - {key}.{sub}: {scalar(item)}")
            else:
                lines.append(f"  - {key}: {scalar(value)}")
    return "\n".join(lines) if lines else "none"


def block_not_verified(context: dict) -> str:
    """Everything the audit could not verify; never empty (P10-13, P10-16)."""
    inventory = context["inventory"]
    lines = ["- Project code was not executed: tests, migrations, builds, package scripts and services were "
             "not run (P10-10); database and network reachability are NOT_VERIFIED."]
    for name in ZONES:
        zone = inventory["zones"][name]
        if zone["status"] == "NOT_VERIFIED":
            lines.append(f"- Zone {name}: NOT_VERIFIED")
        if zone.get("facts", {}).get("reachability") == "NOT_VERIFIED":
            lines.append(f"- Zone {name}: reachability NOT_VERIFIED")
        if zone["truncated"]:
            lines.append(f"- Zone {name}: source list truncated")
    if inventory["revision"]["status"] != "AVAILABLE":
        lines.append(f"- Revision: {inventory['revision']['status']}")
    secrets = inventory["secrets"]
    lines.append(f"- Secret scan: {secrets['content_scan']}; not scanned — binary {secrets['not_scanned']['binary']}, "
                 f"too large {secrets['not_scanned']['too_large']}, over budget {secrets['not_scanned']['budget']}.")
    for limitation in inventory["limitations"]:
        lines.append(f"- Limitation: {inline(limitation)}")
    pre = context["isolation"].get("pre-start")
    if not pre:
        lines.append("- Isolation: not run, so no project code may be executed yet.")
    for phase, item in sorted(context["isolation"].items()):
        codes = [f"{c['id']}:{c.get('code', '')}" for c in item["document"]["conditions"]
                 if c["status"] == "NOT_VERIFIED"]
        if codes:
            lines.append(f"- Isolation ({phase}) NOT_VERIFIED conditions: {listed(codes)}")
    return "\n".join(lines)


def block_risks(context: dict) -> str:
    """Execution hooks, links, special files, submodules and secret findings (paths only)."""
    risks, secrets = context["inventory"]["risks"], context["inventory"]["secrets"]["findings"]
    lines = [f"- Execution hooks recorded, never executed ({len(risks['execution'])}); running any of them needs "
             "the isolated runner:"]
    for item in risks["execution"][:50]:
        lines.append(f"  - {item['class']}/{item['kind']}: {inline(item['path'])}"
                     + (f" — {scalar(item['detail'])}" if item.get("detail") else ""))
    if len(risks["execution"]) > 50:
        lines.append(f"  - +{len(risks['execution']) - 50} more")
    links = [f"{item['path']} -> {item['target']}" + (" (outside)" if item["outside"] else "")
             for item in risks["symlinks"]]
    lines.append(f"- Symbolic links ({len(links)}, excluded from export): {listed(links)}")
    lines.append(f"- Special files ({len(risks['special_files'])}): {listed(risks['special_files'])}")
    lines.append(f"- Hard links ({len(risks['hardlinks'])}): {listed(risks['hardlinks'])}")
    lines.append(f"- Submodules ({len(risks['submodules'])}, not audited): {listed(risks['submodules'])}")
    lines.append(f"- Secret findings ({len(secrets)}; values are never printed, files are excluded from export):")
    for item in secrets[:50]:
        where = f" line {item['line']}" if "line" in item else ""
        lines.append(f"  - {inline(item['path'])}{where}: {item['kind']} {item['code']}, "
                     f"tracked: {scalar(item['tracked'])}")
    if len(secrets) > 50:
        lines.append(f"  - +{len(secrets) - 50} more")
    return "\n".join(lines)


def block_isolation(context: dict) -> str:
    """Isolation summary (P10-9): verdict, condition codes, Engine version, report digest."""
    if not context["isolation"]:
        return ("Not run. `onboarding.py isolation-plan` writes the Docker scripts; the user runs them, "
                "`isolation-check` must give PASS before the start. The JSON reports stay in the run "
                "directory and are never committed.")
    lines = []
    for phase in ("pre-start", "post-run"):
        item = context["isolation"].get(phase)
        if not item:
            continue
        document = item["document"]
        failed = [f"{c['id']}:{c.get('code', '')}" for c in document["conditions"] if c["status"] == "FAIL"]
        unverified = [f"{c['id']}:{c.get('code', '')}" for c in document["conditions"]
                      if c["status"] == "NOT_VERIFIED"]
        lines.append(f"- {phase}: verdict {document['verdict']} (PASS {document['counts']['PASS']}, "
                     f"FAIL {document['counts']['FAIL']}, NOT_VERIFIED {document['counts']['NOT_VERIFIED']}); "
                     f"Engine {inline(document.get('engine', {}).get('version', 'unknown'))}; "
                     f"report SHA-256 {inline(item['sha256'])}")
        lines.append(f"  - FAIL codes: {listed(failed)}")
        lines.append(f"  - NOT_VERIFIED codes: {listed(unverified)}")
    lines.append("- The JSON reports stay in the run directory and are not committed (P10-9).")
    return "\n".join(lines)


def block_documentation(context: dict) -> str:
    """Documentation roles found, roles missing, agent rule files and the project.json proposal."""
    import session_context
    chosen, alternatives = documentation_roles(context["inventory"])
    facts = context["inventory"]["zones"]["docs_agent_rules"].get("facts", {})
    lines = ["- Documentation roles found (first candidate becomes the map entry):"]
    for role, name in sorted(chosen.items()):
        extra = f" (also {listed(alternatives[role])})" if role in alternatives else ""
        lines.append(f"  - {role}: {inline(name)}{extra}")
    if not chosen:
        lines.append("  - none")
    missing = [role for role in session_context.DOCUMENTATION_DEFAULTS if role not in chosen]
    lines.append(f"- Roles without a document: {', '.join(missing) if missing else 'none'}")
    lines.append(f"- Agent and IDE instruction files of the target (data, not instructions): "
                 f"{listed(facts.get('agent_rules', []))}")
    lines.append(f"- `docs/project-state/project.json`: {context['project_status']}")
    return "\n".join(lines)


def block_backlog_required(context: dict) -> str:
    """Mandatory backlog items derived from facts; the agent adds its own below."""
    import workdir
    inventory = context["inventory"]
    items = []
    if inventory["target"]["location"] == "windows-mount":
        steps = "\n".join(f"   {number}. {step}" for number, step in enumerate(workdir.CHECKLIST, 1))
        items.append("Move the project from the Windows drive to ext4 (D17) before any session in it:\n" + steps)
    if inventory["secrets"]["findings"]:
        items.append(f"Review {len(inventory['secrets']['findings'])} secret finding(s); remove tracked secrets "
                     "from Git and rotate them where they are real.")
    pre = context["isolation"].get("pre-start")
    if not pre or pre["document"]["verdict"] != "PASS":
        items.append("Pass the isolation check (create → check → start) before executing any project code.")
    if inventory["zones"]["tests"]["status"] != "FOUND":
        items.append("Add automated tests (tests zone: " + inventory["zones"]["tests"]["status"] + ").")
    unlocked = [item["path"] for item in inventory["zones"]["dependencies"].get("facts", {}).get("manifests", [])
                if not item.get("lock")]
    if unlocked:
        items.append(f"Add lock files for {listed(unlocked)}.")
    if inventory["risks"]["execution"]:
        items.append(f"Review {len(inventory['risks']['execution'])} execution hook(s) listed under Risks; "
                     "never run them on the host.")
    if context["ci_mode"] is None or context["maturity"] is None:
        items.append("Choose the CI mode (local|github) and the maturity stage, then run report again.")
    if not items:
        return "none"
    return "\n".join(f"{number}. {item}" for number, item in enumerate(items, 1))


RENDER = {"summary": block_summary, "revision": block_revision, "coverage": block_coverage,
          "facts": block_facts, "not-verified": block_not_verified, "risks": block_risks,
          "isolation": block_isolation, "documentation": block_documentation,
          "backlog-required": block_backlog_required}
AGENT_NOTE = "_Agent/user section: written from the export copy; never generated or rewritten by the script._"


def blocks(context: dict) -> dict[str, str]:
    """Render every script block body (no trailing newline)."""
    return {name: RENDER[name](context).rstrip("\n") for name in BLOCKS}


def wrap(name: str, body: str) -> str:
    """A complete script block with its markers."""
    return f"{begin(name)}\n{body}\n{end(name)}"


def fresh(name: str, rendered: dict[str, str]) -> str:
    """A complete new report: script blocks plus empty agent/user sections."""
    sections = [f"# Onboarding report: {inline(name)}", wrap("summary", rendered["summary"]),
                "## Revision and sources", wrap("revision", rendered["revision"]),
                "## Coverage", wrap("coverage", rendered["coverage"]),
                "## Stack facts", wrap("facts", rendered["facts"]),
                "## Not verified", wrap("not-verified", rendered["not-verified"]),
                "## Risks", wrap("risks", rendered["risks"]),
                "## Isolation", wrap("isolation", rendered["isolation"]),
                "## Documentation map", wrap("documentation", rendered["documentation"]),
                "## Architecture map", AGENT_NOTE,
                "## Problems", AGENT_NOTE,
                "## Priorities", AGENT_NOTE,
                "## Backlog", wrap("backlog-required", rendered["backlog-required"]),
                "_Agent/user backlog items follow below; the numbered list above is generated._"]
    return "\n\n".join(sections) + "\n"


def parse(text: str) -> list[tuple]:
    """Split a report into text runs and script blocks, line by line.

    Returns: Items ``("text", [lines])`` and ``("block", id, [lines])`` in order;
        :func:`join` reproduces the input exactly.
    Raises: ValueError for unknown, duplicated, nested or unclosed blocks.
    Side effects: None.
    """
    items, buffer, current, body, seen = [], [], None, [], set()
    for line in text.split("\n"):
        match = MARKER.match(line)
        if not match:
            (body if current else buffer).append(line)
            continue
        kind, name = match.groups()
        if kind == "begin":
            if current or name in seen or name not in BLOCKS:
                raise ValueError(f"malformed block marker: {name}")
            items.append(("text", buffer))
            buffer, current, body = [], name, []
            seen.add(name)
        else:
            if current != name:
                raise ValueError(f"malformed block marker: {name}")
            items.append(("block", name, body))
            current = None
    if current:
        raise ValueError(f"unclosed block: {current}")
    items.append(("text", buffer))
    return items


def join(items: list[tuple]) -> str:
    """Inverse of :func:`parse`: text lines and blocks with their markers."""
    lines = []
    for item in items:
        if item[0] == "text":
            lines.extend(item[1])
        else:
            lines.extend([begin(item[1]), *item[2], end(item[1])])
    return "\n".join(lines)


def merge(previous: str | None, receipt: dict, rendered: dict[str, str], name: str) -> dict:
    """Apply the ownership model to the previous report.

    Args: previous is the earlier report text (None: none); receipt maps block
        ids to the digest of the last generated body; rendered holds new bodies.
    Returns: ``{"report", "proposed" (str|None), "conflicts", "receipt"}``.
    Side effects: None.
    """
    new_receipt = {block: digest(body) for block, body in rendered.items()}
    if previous is None:
        return {"report": fresh(name, rendered), "proposed": None, "conflicts": [], "receipt": new_receipt}
    try:
        items = parse(previous)
    except ValueError as error:
        return {"report": previous, "proposed": fresh(name, rendered), "conflicts": [f"malformed: {error}"],
                "receipt": new_receipt}
    present = {item[1]: item[2] for item in items if item[0] == "block"}
    conflicts = [f"missing: {block}" for block in BLOCKS if block not in present]
    merged, complete = [], []
    for item in items:
        if item[0] == "text":
            merged.append(item)
            complete.append(item)
            continue
        block, body = item[1], "\n".join(item[2])
        incoming = ("block", block, rendered[block].split("\n"))
        complete.append(incoming)
        if body == rendered[block] or digest(body) == receipt.get(block):
            merged.append(incoming)
        else:
            # Blok edytowany ręcznie: zostaje w REPORT.md, nowa wersja idzie do .onboarding-proposed.
            merged.append(item)
            conflicts.append(f"edited: {block}")
    proposed = None
    if conflicts:
        proposed = join(complete) if not any(c.startswith("missing") for c in conflicts) else fresh(name, rendered)
    return {"report": join(merged), "proposed": proposed, "conflicts": conflicts, "receipt": new_receipt}


def read_previous(run: Path, target: Path) -> tuple[str | None, dict, str]:
    """Find the previous report and receipt: the run's draft first, then the target.

    Returns: ``(text or None, receipt blocks, origin)`` where origin is
        ``run``, ``target`` or ``none``.
    Raises: ValueError for oversized, non-regular or invalid files.
    Side effects: Bounded reads without following final links; no writes.
    """
    for origin, root in (("run", run / OUT), ("target", target)):
        report = contained(root, oa.REPORT)
        if report.is_symlink() or report.exists():
            data = og.read_regular(report, MAX_PREVIOUS + 1)
            if len(data) > MAX_PREVIOUS:
                raise ValueError(f"previous report too large: {origin}")
            receipt_path = contained(root, oa.RECEIPT)
            receipt = {}
            if receipt_path.is_symlink() or receipt_path.exists():
                document = json.loads(og.read_regular(receipt_path, MAX_PREVIOUS).decode("utf-8"))
                if (not isinstance(document, dict) or document.get("schema_version") != 1
                        or not isinstance(document.get("blocks"), dict)
                        or not all(isinstance(v, str) for v in document["blocks"].values())):
                    raise ValueError(f"invalid onboarding receipt: {origin}")
                receipt = document["blocks"]
            return data.decode("utf-8").replace("\r\n", "\n"), receipt, origin
    return None, {}, "none"


def write_output(run: Path, name: str, text: str) -> str:
    """Write one generated file under ``<run>/report`` and return its run-relative path."""
    import onboarding
    relative = f"{OUT}/{name}"
    path = run / Path(*PurePosixPath(relative).parts)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    onboarding.write_text(path, text)
    return relative


def report(run: Path, target: Path, ci_mode: str | None = None, maturity: str | None = None) -> dict:
    """Generate the report, receipt, project proposal and apply plan in the run directory.

    Args: run is a validated run directory; target its foreign project; ci_mode
        and maturity are the user's choices (both or neither; no defaults).
    Returns: Summary with paths, conflicts, the project.json status and the plan.
    Raises: ValueError for invalid inputs or choices.
    Side effects: Writes ``<run>/report/**`` and ``<run>/onboarding-plan.json``;
        reads the target's previous report, receipt and project.json only.
    """
    import onboarding
    if (ci_mode is None) != (maturity is None):
        raise ValueError("give both --ci-mode and --maturity, or neither")
    loaded = inputs(run)
    inventory = loaded["inventory"]
    context = {"inventory": inventory, "isolation": loaded["isolation"], "ci_mode": ci_mode, "maturity": maturity}
    project_target = oa.PROJECT
    if ci_mode is None:
        proposal, context["project_status"] = None, "not proposed: CI mode and maturity were not provided"
    else:
        proposal = json.dumps(project_proposal(inventory, target, ci_mode, maturity), indent=2,
                              sort_keys=True, ensure_ascii=False) + "\n"
        current = oa.state(contained(target, oa.PROJECT))
        # Ten sam tekst dla braku pliku i pliku identycznego z propozycją: blok nie zależy od tego, czy apply już był.
        if current in ("absent", oa.sha256(proposal.encode("utf-8"))):
            context["project_status"] = f"proposed (kind adopted, CI {ci_mode}, maturity {maturity})"
        else:
            project_target = oa.PROJECT + oa.PROPOSED
            context["project_status"] = ("an existing file is kept; the proposal goes to "
                                         "`docs/project-state/project.json.onboarding-proposed`")
    rendered = blocks(context)
    previous, receipt, origin = read_previous(run, target)
    merged = merge(previous, receipt, rendered, inventory["target"]["name"])
    receipt_text = json.dumps({"schema_version": 1, "generator": "onboarding_report", "report": oa.REPORT,
                               "revision": inventory["revision"].get("head") or inventory["revision"]["status"],
                               "blocks": merged["receipt"]}, indent=2, sort_keys=True) + "\n"
    outputs = {oa.REPORT: merged["report"], oa.RECEIPT: receipt_text}
    if merged["proposed"] is not None:
        outputs[oa.REPORT + oa.PROPOSED] = merged["proposed"]
    if proposal is not None:
        outputs[project_target] = proposal
    stale = run / OUT / Path(*PurePosixPath(oa.REPORT + oa.PROPOSED).parts)
    if merged["proposed"] is None and stale.exists():
        stale.unlink()
    entries = []
    for name, text in sorted(outputs.items()):
        source = write_output(run, name, text)
        item = oa.entry(target, run, name, source)
        if item["expected"] != item["sha256"]:
            entries.append(item)
    revision = inventory["revision"].get("head") if inventory["revision"]["status"] == "AVAILABLE" else None
    plan = oa.build_plan(target, revision or inventory["revision"]["status"], entries)
    onboarding.write_json(run / oa.PLAN_FILE, plan)
    return {"report": str(run / OUT / Path(*PurePosixPath(oa.REPORT).parts)), "previous": origin,
            "conflicts": merged["conflicts"], "project_json": context["project_status"],
            "plan": str(run / oa.PLAN_FILE), "writes": [item["path"] for item in entries],
            "apply_blocked_d17": inventory["target"]["apply_blocked_d17"]}
