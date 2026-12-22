"""Deployment readiness report (P11 R3): ``docs/deploy/readiness/<profile>.md``.

``report`` turns the stored verdicts of one saved profile — the pre-deploy run
and, when it exists, the post-deploy run for the same revision, artifact and
config — into an English Markdown report without wall-clock timestamps, so the
same inputs always give the same bytes (P11-11).

Ownership model (as in ``onboarding_report``, own marker module): *script blocks*
between ``<!-- readiness:begin <id> -->`` / ``<!-- readiness:end <id> -->`` hold
facts (profile, identities, verdicts, checklists, blockers, NOT_VERIFIED items
with their next commands, limitations, ``deployment_performed: false``); every
other line belongs to the agent and the user (run/stop/rollback, risks,
recommendations). ``docs/deploy/readiness/.receipt.json`` stores, per profile, the
SHA-256 of each block as last generated. A block is refreshed only while it is
still byte-identical to the new body or to its receipt; an edited, removed or
broken block is kept, and the complete new version goes to the overwritable
``<profile>.md.readiness-proposed``. Text outside the markers is never rewritten.
No deployment, command execution or network access happens here.
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
import re

import readiness
import readiness_evidence as rev
from core_paths import contained, contained_entry, digest
from schema import load_json, validate

DIRECTORY = "docs/deploy/readiness"
RECEIPT = f"{DIRECTORY}/.receipt.json"
PROPOSED = ".readiness-proposed"
BLOCKS = ("summary", "identity", "pre-deploy", "post-deploy", "blockers", "not-verified", "limitations")
MARKER = re.compile(r"^<!-- readiness:(begin|end) ([a-z][a-z0-9-]*) -->$")
MAX_PREVIOUS = 2 * 1024 * 1024
AGENT_NOTE = "_Agent/user section: not generated; fill in and keep up to date._"
PHASE_TITLES = {"pre_deploy": "pre-deploy", "post_deploy": "post-deploy"}


def begin(block: str) -> str:
    """Opening marker line of a script block."""
    return f"<!-- readiness:begin {block} -->"


def end(block: str) -> str:
    """Closing marker line of a script block."""
    return f"<!-- readiness:end {block} -->"


def cell(value: object) -> str:
    """Render a value for a Markdown table cell (pipes and newlines neutralized)."""
    text = "-" if value is None or value == "" else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def utc(seconds: object) -> str:
    """Render whole Unix seconds as an ISO-8601 UTC string (``-`` when absent)."""
    if type(seconds) is not int:
        return "-"
    return datetime.datetime.fromtimestamp(seconds, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_phase(root: Path, name: str, profile: dict, phase: str) -> dict | None:
    """Load the stored verdict of one phase for the profile, if that run has one.

    Returns: ``{"run", "verdict", "rows"}`` or None when the run or its verdict
        does not exist.
    Raises: ValueError when a stored verdict fails its schema or belongs to
        another profile.
    Side effects: Reads the run directory only.
    """
    import readiness_run
    wanted = profile | {"phase": phase}
    identifier = readiness_run.run_id(name, wanted)
    run = contained_entry(root, f"{readiness_run.RUNTIME}/{identifier}")
    path = run / "verdict.json"
    if not path.is_file():
        return None
    verdict = load_json(path)
    validate(verdict, rev.schema_document("readiness-verdict.schema.json"))
    if verdict["profile"] != wanted:
        raise ValueError(f"Stored verdict of {identifier} belongs to another profile")
    rows = {row["id"]: row for row in readiness.checklist(wanted)}
    return {"run": identifier, "verdict": verdict, "rows": rows}


def block_summary(context: dict) -> str:
    """Profile, verdict per phase and the next action."""
    profile, phases = context["profile"], context["phases"]
    lines = [f"- Profile: `{context['name']}` — kind `{profile['kind']}`, stage `{profile['stage']}`, "
             f"target `{profile['target']}`, exposure `{profile['exposure']}`, data `{profile['data']}`"
             + (f", contract mode `{profile['contract_mode']}`" if "contract_mode" in profile else ""),
             f"- Features: {', '.join(f'`{item}`' for item in profile['features']) or 'none'}"]
    if "legacy" in profile:
        lines.append(f"- Legacy floor: `{profile['legacy']['original']}` → `{profile['legacy']['floor_stage']}`")
    for phase, title in PHASE_TITLES.items():
        loaded = phases.get(phase)
        if loaded is None:
            lines.append(f"- {title.capitalize()} verdict: not evaluated")
        else:
            verdict = loaded["verdict"]
            lines.append(f"- {title.capitalize()} verdict: **{verdict['verdict']}** "
                         f"(evaluated {utc(verdict['evaluated_at'])}, run `{loaded['run']}`)")
    lines.append("- deployment_performed: false (readiness never deploys)")
    lines.append(f"- Next: {next_action(phases)}")
    return "\n".join(lines)


def next_action(phases: dict) -> str:
    """One-line next action derived from the verdicts (deterministic)."""
    pre, post = phases.get("pre_deploy"), phases.get("post_deploy")
    if pre is None:
        return "resolve the pre-deploy verdict (`readiness_run.py verdict`) before any deployment"
    state = pre["verdict"]["verdict"]
    if state == "NOT_READY":
        return "fix the blockers below; do not deploy"
    if state == "NOT_VERIFIED":
        return "collect the missing evidence below; do not deploy"
    if post is None:
        return "devops may deploy this exact revision and config; then run the post-deploy phase"
    if post["verdict"]["verdict"] in ("READY", "READY_WITH_LIMITATIONS"):
        return "deployed state verified; keep the post-deploy evidence fresh (target smoke TTL)"
    return "post-deploy checks are not passing: consider rollback (agent section) and fix the blockers"


def block_identity(context: dict) -> str:
    """Revision, artifact, config manifest and digests."""
    profile, meta = context["profile"], context["meta"]
    lines = [f"- Revision: `{profile['revision']}`", f"- Artifact: `{profile['artifact']}`"
             + (f" (from `{meta.get('artifact_spec')}`)" if meta.get("artifact_spec") else ""),
             f"- Config: `{profile['config']}`"]
    for item in meta.get("config_manifest", []):
        lines.append(f"  - `{item['path']}` sha256 `{item['sha256']}`")
    if not meta.get("config_manifest"):
        lines.append("  - no config files declared")
    lines.append(f"- Readiness bindings: `{meta.get('bindings') or 'none'}`")
    for phase, loaded in sorted(context["phases"].items()):
        verdict = loaded["verdict"]
        lines.append(f"- {PHASE_TITLES[phase].capitalize()} profile digest `{verdict['profile_digest']}`, "
                     f"catalog digest `{verdict['catalog_digest']}`")
    return "\n".join(lines)


def block_phase(context: dict, phase: str) -> str:
    """Checklist table of one phase with status, source, reason and expiry."""
    loaded = context["phases"].get(phase)
    if loaded is None:
        return f"Not evaluated. Run `readiness_run.py plan --phase {phase}` and `verdict` for this profile."
    lines = ["| Rule | Level | Status | Source | Reason | Observed | Expires |",
             "|---|---|---|---|---|---|---|"]
    for check in loaded["verdict"]["checks"]:
        lines.append("| " + " | ".join(cell(value) for value in (
            f"`{check['id']}`", "mandatory" if check["mandatory"] else "advisory", check["status"],
            check.get("source"), check["reason"], utc(check.get("observed_at")), utc(check.get("expires_at")))) + " |")
    counts: dict[str, int] = {}
    for check in loaded["verdict"]["checks"]:
        counts[check["status"]] = counts.get(check["status"], 0) + 1
    lines.append("")
    lines.append("Totals: " + ", ".join(f"{status} {count}" for status, count in sorted(counts.items())))
    manual = sorted(check["id"] for check in loaded["verdict"]["checks"] if check.get("source") in ("manual", "target"))
    if manual:
        lines.append(f"Self-reported (manual/target) evidence, reviewed but not authenticated: {', '.join(manual)}")
    return "\n".join(lines)


def collect(context: dict, wanted) -> list[tuple[str, dict, dict]]:
    """List (phase, check, rule) for checks selected by ``wanted(check)``, by phase then ID."""
    found = []
    for phase in PHASE_TITLES:
        loaded = context["phases"].get(phase)
        if loaded is None:
            continue
        for check in loaded["verdict"]["checks"]:
            if wanted(check):
                found.append((phase, check, loaded["rows"].get(check["id"], {})))
    return found


def block_blockers(context: dict) -> str:
    """Mandatory FAIL checks per phase."""
    found = collect(context, lambda check: check["mandatory"] and check["status"] == "FAIL")
    if not found:
        return "None."
    return "\n".join(f"- {PHASE_TITLES[phase]}: `{check['id']}` — {check['reason']}"
                     + (f" (evidence `{check['evidence']}`)" if check.get("evidence") else "")
                     for phase, check, _ in found)


def block_not_verified(context: dict) -> str:
    """Mandatory checks without passing proof, with the hint and the commands file."""
    found = collect(context, lambda check: check["mandatory"] and check["status"] not in ("PASS", "FAIL"))
    if not found:
        return "None."
    lines = []
    for phase, check, rule in found:
        hint = rule.get("proof", {}).get("hint", "")
        sources = "/".join(rule.get("proof", {}).get("sources", []))
        if check["reason"] in ("note_unpinned", "note_changed"):
            # P12-16: notatka zmieniona lub zapis bez skrótu — trzeba zapisać dowód ponownie.
            hint = "re-record the evidence note with add-evidence (its SHA-256 is pinned at recording). " + hint
        lines.append(f"- {PHASE_TITLES[phase]}: `{check['id']}` ({check['reason']}; accepts {sources}) — {hint}")
    for phase in PHASE_TITLES:
        loaded = context["phases"].get(phase)
        if loaded is not None:
            lines.append(f"- Commands for {PHASE_TITLES[phase]}: `.ai-runtime/readiness/{loaded['run']}/commands.sh` "
                         f"or `commands.ps1` (run by the user; evidence lines are templates)")
    return "\n".join(lines)


def block_limitations(context: dict) -> str:
    """Advisory checks that did not pass (READY_WITH_LIMITATIONS material)."""
    found = collect(context, lambda check: not check["mandatory"] and check["status"] not in ("PASS", "NOT_APPLICABLE"))
    if not found:
        return "None."
    return "\n".join(f"- {PHASE_TITLES[phase]}: `{check['id']}` — {check['status']} ({check['reason']})"
                     for phase, check, _ in found)


RENDER = {"summary": block_summary, "identity": block_identity,
          "pre-deploy": lambda context: block_phase(context, "pre_deploy"),
          "post-deploy": lambda context: block_phase(context, "post_deploy"),
          "blockers": block_blockers, "not-verified": block_not_verified, "limitations": block_limitations}


def blocks(context: dict) -> dict[str, str]:
    """Render every script block body (no trailing newline)."""
    return {name: RENDER[name](context).rstrip("\n") for name in BLOCKS}


def wrap(name: str, body: str) -> str:
    """A complete script block with its markers."""
    return f"{begin(name)}\n{body}\n{end(name)}"


def fresh(name: str, rendered: dict[str, str]) -> str:
    """A complete new report: script blocks plus empty agent/user sections."""
    sections = [f"# Deployment readiness: {name}", wrap("summary", rendered["summary"]),
                "## Identity", wrap("identity", rendered["identity"]),
                "## Pre-deploy checklist", wrap("pre-deploy", rendered["pre-deploy"]),
                "## Post-deploy checklist", wrap("post-deploy", rendered["post-deploy"]),
                "## Blockers", wrap("blockers", rendered["blockers"]),
                "## Not verified", wrap("not-verified", rendered["not-verified"]),
                "## Limitations", wrap("limitations", rendered["limitations"]),
                "## Run, stop and rollback", AGENT_NOTE,
                "## Risks", AGENT_NOTE,
                "## Recommendations", AGENT_NOTE]
    return "\n\n".join(sections) + "\n"


def parse(text: str) -> list[tuple]:
    """Split a report into text runs and script blocks, line by line.

    Returns: Items ``("text", [lines])`` and ``("block", id, [lines])``; :func:`join`
        reproduces the input exactly.
    Raises: ValueError for unknown, duplicated, nested or unclosed blocks.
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
    """Inverse of :func:`parse`."""
    lines = []
    for item in items:
        if item[0] == "text":
            lines.extend(item[1])
        else:
            lines.extend([begin(item[1]), *item[2], end(item[1])])
    return "\n".join(lines)


def merge(previous: str | None, receipt: dict, rendered: dict[str, str], name: str) -> dict:
    """Apply the ownership model to the previous report.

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
    present = {item[1] for item in items if item[0] == "block"}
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
            # Blok edytowany ręcznie zostaje; nowa wersja trafia do *.readiness-proposed.
            merged.append(item)
            conflicts.append(f"edited: {block}")
    proposed = None
    if conflicts:
        proposed = fresh(name, rendered) if any(item.startswith("missing") for item in conflicts) else join(complete)
    return {"report": join(merged), "proposed": proposed, "conflicts": conflicts, "receipt": new_receipt}


def read_bounded(path: Path) -> str | None:
    """Read a previous report or receipt (regular file, bounded, CRLF normalized)."""
    if path.is_symlink():
        raise ValueError(f"Linked readiness file: {path.name}")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > MAX_PREVIOUS:
        raise ValueError(f"Invalid or oversized readiness file: {path.name}")
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def read_receipt(root: Path) -> dict:
    """Read the shared receipt (``{"schema_version": 1, "reports": {...}}``)."""
    text = read_bounded(contained(root, RECEIPT))
    if text is None:
        return {"schema_version": 1, "generator": "readiness_report", "reports": {}}
    document = json.loads(text)
    if (not isinstance(document, dict) or document.get("schema_version") != 1
            or not isinstance(document.get("reports"), dict)):
        raise ValueError("Invalid readiness receipt")
    for entry in document["reports"].values():
        if not isinstance(entry, dict) or not isinstance(entry.get("blocks"), dict):
            raise ValueError("Invalid readiness receipt")
    return document


def report(root: Path, name: str, profile: dict, meta: dict) -> dict:
    """Write the profile's report and receipt into the project (P11-11).

    Args: root is the project; name the saved profile; profile any phase of the
        run profile (identities are shared by both phases); meta the run's
        ``run.json``.
    Returns: Summary with paths, verdicts and ownership conflicts.
    Raises: ValueError when no phase has a stored verdict or inputs are invalid.
    Side effects: Writes ``docs/deploy/readiness/<name>.md``, the shared receipt
        and, on conflicts, ``<name>.md.readiness-proposed`` (removed when stale).
    """
    import readiness_run
    phases = {}
    for phase in PHASE_TITLES:
        loaded = load_phase(root, name, profile, phase)
        if loaded is not None:
            phases[phase] = loaded
    if not phases:
        raise ValueError("No stored verdict for this profile; run readiness_run.py verdict first")
    context = {"name": name, "profile": profile, "meta": meta, "phases": phases}
    rendered = blocks(context)
    directory = contained_entry(root, DIRECTORY)
    directory.mkdir(parents=True, exist_ok=True)
    contained_entry(root, DIRECTORY)
    relative = f"{DIRECTORY}/{name}.md"
    target = contained(root, relative)
    receipt = read_receipt(root)
    previous_blocks = receipt["reports"].get(name, {}).get("blocks", {})
    merged = merge(read_bounded(target), previous_blocks, rendered, name)
    receipt["reports"][name] = {"revision": profile["revision"], "blocks": merged["receipt"]}
    readiness_run.write_text(target, merged["report"], 0o644)
    readiness_run.write_text(contained(root, RECEIPT),
                             json.dumps(receipt, indent=2, sort_keys=True, ensure_ascii=False) + "\n", 0o644)
    proposed = contained(root, relative + PROPOSED)
    if merged["proposed"] is not None:
        readiness_run.write_text(proposed, merged["proposed"], 0o644)
    elif proposed.is_file() and not proposed.is_symlink():
        proposed.unlink()
    return {"status": "CONFLICT" if merged["conflicts"] else "REPORTED", "report": relative, "receipt": RECEIPT,
            "proposed": relative + PROPOSED if merged["proposed"] is not None else None,
            "conflicts": merged["conflicts"],
            "verdicts": {phase: loaded["verdict"]["verdict"] for phase, loaded in phases.items()},
            "deployment_performed": False}
