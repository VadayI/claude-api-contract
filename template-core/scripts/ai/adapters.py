"""Render complete runtime adapters and role packs from a validated neutral catalog."""

import hashlib
import json
from pathlib import Path
import re
import tomllib

from core_paths import contained
from core_sync import safe_name
from schema import load_json, check_schema, validate, catalog_links

# D19: tekst roli zamiast sandbox_mode (Codex ignoruje go w pliku agenta).
CODEX_READ_ONLY = ("Codex: this agent file cannot enforce read-only. Read-only is guaranteed only by "
                   "`scripts/ai/launch.py codex --read-only` (--sandbox read-only) or by the read-only sandbox "
                   "of the parent session; otherwise follow the rule above and do not edit files.\n")

IDENTIFIER = re.compile(r"[a-z][a-z0-9-]*")
# D22.6: Codex nie zna "max"; najwyższy poziom rozumowania Codex to "xhigh".
CODEX_EFFORT = {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "xhigh"}
# Narzędzia zapisujące — zakazane w tools_extra ról read-only.
WRITE_TOOLS = {"Write", "Edit", "Bash", "NotebookEdit", "PowerShell"}
TOOL = re.compile(r"WebSearch|WebFetch|mcp__[a-z0-9][a-z0-9_-]*(__[A-Za-z0-9_-]+)?")
DEFAULT_BUDGET_KB = 40
KB = 1000  # Jednostka planu P12 (62 725 B = 62,7 KB).
V2_TOP = {"skills", "budgets", "workflow_meta"}
V2_RULE = {"paths", "core"}
V2_ROLE = {"description", "effort", "model", "model_decision", "tools_extra", "color"}
COORDINATOR = ("coordinator", "coordinator-only")
WORKFLOW_DESCRIPTIONS = {
    "doctor": "Inspect this template project environment and report missing capabilities without repairs.",
    "verify": "Verify a project feature and maintain its real route-based manual verification guide.",
    "wrap-up": "Finalize an authorized project work session with checks, shared memory, commit, push and PR; merge requires a user command.",
    # P10-14: skill dla obcego projektu; nie mylić z /update-from-template dla projektów pochodnych.
    "project-onboarding": "Audit a foreign project that is NOT derived from this template - read-only "
                          "inventory, controlled export, user-run Docker isolation check and REPORT.md; adapt "
                          "only through a reviewed apply plan; never open the session inside the target.",
    # P11-1: gotowość do wdrożenia; agent nigdy nie wdraża ani nie uruchamia docker/ssh sam.
    "deployment-readiness": "Decide deployment readiness of an exact revision, artifact and config for a "
                            "saved profile - plan, ingest the user-run runner result, record shown "
                            "manual/target evidence, verdict and report; never deploy, never invent PASS.",
}


def read_source(root: Path, name: str) -> str:
    """Read a repo-contained UTF-8 source, rejecting escapes and symlinks.

    Args: root is the checkout; name is a relative catalog path.
    Returns: Full normalized text, never a truncated read.
    Raises: ValueError for unsafe paths; OSError or UnicodeError for invalid files.
    Side effects: File reads only; no database/network access.
    """
    safe_name(name)
    return contained(root, name).read_text(encoding="utf-8")


def load_catalog(root: Path) -> dict:
    """Load and fully validate the catalog (schema, links, version-specific rules).

    Args: root is the template checkout containing docs/ai/catalog.json.
    Returns: The decoded catalog (schema_version 1 or 2).
    Raises: ValueError/KeyError for invalid catalogs, unsafe IDs or v2 policy breaks.
    Side effects: Reads the catalog, schema and source metadata; no writes.
    Business rules: v1 catalogs may not use v2 fields (P12-3); v2 roles declare
        effort and a Fable model needs a recorded decision (D22).
    """
    catalog = load_json(contained(root, "docs/ai/catalog.json"))
    schema = load_json(Path(__file__).resolve().parents[2] / "templates/ai/schemas/catalog.schema.json")
    check_schema(schema)
    validate(catalog, schema)
    catalog_links(catalog, root)
    legacy_paths = [rule["legacy_path"].casefold() for rule in catalog["rules"] if "legacy_path" in rule]
    if len(legacy_paths) != len(set(legacy_paths)):
        raise ValueError("Duplicate legacy adapter path")
    for identifier in [*catalog["roles"], *catalog["workflows"]]:
        if not IDENTIFIER.fullmatch(identifier):
            raise ValueError("Unsafe role/workflow identifier")
    if catalog["schema_version"] == 1:
        used = (V2_TOP & catalog.keys()) | {key for rule in catalog["rules"] for key in V2_RULE & rule.keys()}
        used |= {key for role in catalog["roles"].values() for key in V2_ROLE & role.keys()}
        if used:
            raise ValueError(f"Catalog v1 uses v2 fields: {sorted(used)}")
    elif catalog["schema_version"] == 2:
        check_v2(catalog)
    else:
        raise ValueError("Unsupported catalog version")
    return catalog


def plain_scalar(text: str, label: str) -> str:
    """Return text if it is a safe single-line plain YAML scalar for frontmatter.

    Args: text is a description; label names it in errors.
    Returns: The unchanged text. Raises: ValueError for multi-line or ambiguous YAML.
    Side effects: None.
    """
    if "\n" in text or ": " in text or " #" in text or not re.match(r"[A-Za-z0-9`(]", text) or len(text) > 1024:
        raise ValueError(f"Description is not a simple one-line scalar: {label}")
    return text


def check_v2(catalog: dict) -> None:
    """Enforce v2 relationships that the bundled schema vocabulary cannot express.

    Args: catalog passed schema validation with schema_version 2.
    Returns: None. Raises: ValueError for missing effort, undocumented Fable,
        unsafe IDs, write tools on read-only roles, core/path conflicts,
        unreachable rules or skill/workflow collisions.
    Side effects: None.
    """
    rules = {rule["id"]: rule for rule in catalog["rules"]}
    for rule in rules.values():
        if rule.get("core") and rule["scope"] in COORDINATOR:
            raise ValueError(f"Coordinator rule cannot be core: {rule['id']}")
        if rule.get("core") and rule.get("paths"):
            raise ValueError(f"Core rule cannot be path-scoped: {rule['id']}")
        if rule.get("paths") and "legacy_path" not in rule and not IDENTIFIER.fullmatch(rule["id"]):
            raise ValueError(f"Unsafe path-scoped rule identifier: {rule['id']}")
        for pattern in rule.get("paths", []):
            if pattern.startswith(("/", "../")) or "/../" in pattern or "\\" in pattern:
                raise ValueError(f"Unsafe path glob: {rule['id']}")
    for name, role in catalog["roles"].items():
        if "effort" not in role:
            raise ValueError(f"Role without effort (D22): {name}")
        if role.get("model") == "fable" and not role.get("model_decision"):
            raise ValueError(f"Fable model without model_decision (D22.2): {name}")
        if "description" in role:
            plain_scalar(role["description"], name)
        read_only = role.get("read_only", name == "reviewer")
        for tool in role.get("tools_extra", []):
            if not TOOL.fullmatch(tool) or (read_only and tool in WRITE_TOOLS):
                raise ValueError(f"Tool not allowed for role {name}: {tool}")
    for name, meta in catalog.get("workflow_meta", {}).items():
        if name not in catalog["workflows"] or name == "orchestrate":
            raise ValueError(f"workflow_meta for unknown workflow: {name}")
        if "description" in meta:
            plain_scalar(meta["description"], name)
    for name in catalog.get("skills", {}):
        if not IDENTIFIER.fullmatch(name):
            raise ValueError(f"Unsafe skill identifier: {name}")
        if name in catalog["workflows"]:
            raise ValueError(f"Knowledge skill collides with workflow: {name}")
    reachable = {rule_id for role in catalog["roles"].values() for rule_id in role["rules"]}
    for rule in rules.values():
        # P12-6: reguła path-scoped jest osiągalna przez Claude nawet bez roli (wskaźnik w roli — opcjonalny).
        if rule["scope"] not in COORDINATOR and not rule.get("core") and not rule.get("paths") and rule["id"] not in reachable:
            raise ValueError(f"Rule unreachable by any role, core or path scope (D21): {rule['id']}")


def glob_regex(pattern: str) -> re.Pattern:
    """Compile a gitignore-style path glob (``**/`` may match zero directories).

    Args: pattern is a relative glob from a catalog rule.
    Returns: A compiled full-match regex. Side effects: None.
    """
    parts, index = [], 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            parts.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            parts.append(".*")
            index += 2
        elif pattern[index] == "*":
            parts.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            parts.append("[^/]")
            index += 1
        else:
            parts.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(parts))


def scoped_rule_path(rule: dict) -> str:
    """Return the Claude rule entry point path for a catalog rule.

    Args: rule is a validated catalog rule. Returns: Relative path; no I/O.
    """
    return rule.get("legacy_path", f".claude/rules/{rule['id']}.md")


def split_frontmatter(text: str, label: str) -> tuple[dict, str]:
    """Split a simple ``key: value`` YAML frontmatter block from Markdown.

    Args: text is a SKILL.md source; label names it in errors.
    Returns: (fields, body). Raises: ValueError if the block is missing or malformed.
    Side effects: None. Only flat one-line scalars are supported deliberately.
    """
    lines = text.split("\n")
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError(f"Skill source without frontmatter: {label}")
    end = lines.index("---", 1)
    fields = {}
    for line in lines[1:end]:
        key, separator, value = line.partition(": ")
        if not separator or key in fields:
            raise ValueError(f"Malformed skill frontmatter: {label}")
        fields[key] = value
    return fields, "\n".join(lines[end + 1:])


def outputs(root: Path) -> dict[str, str]:
    """Resolve catalog dependencies and render deterministic runtime entry points.

    Args: root is the template checkout containing docs/ai/catalog.json.
    Returns: Relative output paths mapped to complete UTF-8 file contents.
    Raises: ValueError/KeyError on invalid catalogs, missing rules or unsafe paths.
    Side effects: Reads sources; no writes, subprocesses, network or DB operations.
    Business rules: Coordinator-only rules never enter worker packs; every pack
        ends with a completeness marker. v1 catalogs render byte-identically to
        the pre-P12 generator (all role rules in full, inherited models); v2
        renders role packs from core plus role rules, path-scoped Claude rules,
        explicit effort/model, workflow skills and knowledge skills (D21/D22/D25.6).
    """
    catalog = load_catalog(root)
    version = catalog["schema_version"]
    rules = {rule["id"]: rule for rule in catalog["rules"]}
    if len(rules) != len(catalog["rules"]):
        raise ValueError("Duplicate rule IDs")
    claude_text = ("Role models inherit user/runtime\nsettings." if version == 1 else
                   "Roles declare effort; models\ninherit unless the catalog records a decision (D22).")
    generated = {
        "CLAUDE.md": "@AGENTS.md\n\n# Claude adapter\n\nUse docs/ai/catalog.json and neutral procedures. "
                     + claude_text + " Claude import syntax applies only to this wrapper. Tool names in examples\n"
                     "are not cross-runtime contracts. Do not install optional plugins or change trust.\n",
    }
    for rule in rules.values():
        body = read_source(root, rule["path"])
        for dependency in rule["dependencies"]:
            if dependency not in rules:
                raise ValueError(f"Unknown dependency: {dependency}")
        if rule.get("paths"):
            target = scoped_rule_path(rule)
            safe_name(target)
            if not target.startswith(".claude/rules/") or not target.endswith(".md"):
                raise ValueError("Legacy adapter must be a Claude rule Markdown path")
            if target.casefold() in {name.casefold() for name in generated}:
                raise ValueError(f"Duplicate Claude rule path: {target}")
            globs = "".join(f"  - {json.dumps(item)}\n" for item in rule["paths"])
            generated[target] = (
                f"---\npaths:\n{globs}---\n\n"
                f"<!-- Generated path-scoped rule — do not edit. SOURCE {rule['path']} "
                f"SHA256 {hashlib.sha256(body.encode('utf-8')).hexdigest()} -->\n\n{body}"
                f"\n<!-- END SOURCE {rule['path']} -->\n"
            )
            continue
        if "legacy_path" not in rule:
            continue
        safe_name(rule["legacy_path"])
        if not rule["legacy_path"].startswith(".claude/rules/") or not rule["legacy_path"].endswith(".md"):
            raise ValueError("Legacy adapter must be a Claude rule Markdown path")
        if rule["legacy_path"].casefold() in {name.casefold() for name in generated}:
            raise ValueError(f"Duplicate Claude rule path: {rule['legacy_path']}")
        generated[rule["legacy_path"]] = (
            "# Generated rule entry point — do not edit\n\n"
            f"Canonical rule: `{rule['path']}`. Read the full source when its catalog\n"
            "scope applies. Worker rule lists are explicit in docs/ai/catalog.json.\n"
            "The workflow rule is coordinator-only; workers are not coordinators.\n"
        )
    core = [rule_id for rule_id, rule in rules.items() if rule.get("core")]
    for role, metadata in catalog["roles"].items():
        render_role(root, role, metadata, rules, core, version, generated)
    render_workflows(root, catalog, generated)
    for name in sorted(catalog.get("skills", {})):
        source = catalog["skills"][name]
        text = read_source(root, source)
        fields, body = split_frontmatter(text, name)
        if fields.get("name") != name or "description" not in fields or set(fields) - {"name", "description"}:
            raise ValueError(f"Skill frontmatter must contain only name={name} and description")
        plain_scalar(fields["description"], name)
        rendered = (f"---\nname: {name}\ndescription: {fields['description']}\n---\n\n"
                    f"<!-- Generated from {source} — edit the source, not this file. -->\n{body}")
        generated[f".claude/skills/{name}/SKILL.md"] = rendered
        generated[f".agents/skills/{name}/SKILL.md"] = rendered
    for path, text in generated.items():
        if path.endswith(".toml"):
            tomllib.loads(text)
    return generated


def render_role(root: Path, role: str, metadata: dict, rules: dict, core: list, version: int,
                generated: dict) -> None:
    """Render one role's Claude agent, Codex agent and role pack into ``generated``.

    Args: role/metadata from the catalog; rules by ID; core rule IDs (v2 only);
        version is the catalog schema version; generated is mutated in place.
    Returns: None. Raises: ValueError for unknown, coordinator or unclosed rules.
    Side effects: Reads role and rule sources; no writes.
    Business rule (P12-4): v2 packs carry core rules and unscoped role rules in
        full and only a pointer for path-scoped rules (D21, both runtimes).
    """
    selected = list(metadata["rules"]) if version == 1 else list(dict.fromkeys([*core, *metadata["rules"]]))
    required = set(selected)
    missing = required - rules.keys()
    if missing:
        raise ValueError(f"Unknown role rules: {missing}")
    for rule_id in required:
        if rules[rule_id]["scope"] in COORDINATOR:
            raise ValueError(f"Coordinator rule leaked to worker: {role}")
        dependencies = {item for item in rules[rule_id]["dependencies"] if rules[item]["scope"] not in COORDINATOR}
        if not dependencies.issubset(required):
            raise ValueError(f"Missing transitive rules for {role}: {dependencies - required}")
    full = [name for name in selected if not rules[name].get("paths")]
    scoped = [name for name in selected if rules[name].get("paths")]
    read_only = metadata.get("read_only", role == "reviewer")
    role_text = read_source(root, metadata["path"])
    rule_list = "\n".join(f"- `{rules[name]['path']}`" for name in full)
    instructions = (
        f"Read AGENTS.md, then {metadata['path']}. You are the {role} role, not the coordinator.\n"
        "Read every required rule below completely before design, implementation or review.\n"
        "Use bounded reads and verify file endings; do not treat truncated output as read.\n"
        + rule_list
    )
    if scoped:
        instructions += ("\nPath-scoped rules: read the full rule before creating, editing or reviewing a file\n"
                         "matching its paths (Claude also loads it when such a file is read):\n"
                         + "\n".join(f"- `{rules[name]['path']}` — " + ", ".join(f"`{item}`" for item in rules[name]["paths"])
                                     for name in scoped))
    instructions += (
        "\nRead the full generated role pack by default; verify its END marker. The explicit source list remains a fallback.\n"
        + f"Pack: docs/ai/generated/role-packs/{role}.md\n"
        + "Report revision, exact file paths/lines, changed files, checks and limitations.\n"
    )
    if read_only:
        instructions += "Read-only: never modify code, notes, plans or settings. Return findings only.\n"
    extra = metadata.get("tools_extra", [])
    codex_instructions = instructions
    if extra:
        # Codex nie ma listy narzędzi w pliku agenta — rola uczciwie zgłasza brak możliwości.
        codex_instructions += ("Requested capabilities: " + ", ".join(extra) + ". Use them only if this Codex "
                               "session provides them; otherwise state the limitation instead of guessing.\n")
    # D19: sandbox_mode w pliku agenta Codex nie działa; read-only gwarantuje tylko sandbox sesji.
    codex_instructions += CODEX_READ_ONLY if read_only else ""
    if version == 1:
        description_claude = f"Project {role} role following the neutral contract."
        description_codex = "Project " + role + " role; follows the neutral contract."
    else:
        description_claude = description_codex = metadata.get(
            "description", f"Project {role} role following the neutral contract.")
    codex = (f"name = {json.dumps(role)}\n"
             f"description = {json.dumps(description_codex)}\n")
    if version == 2:
        codex += f"model_reasoning_effort = {json.dumps(CODEX_EFFORT[metadata['effort']])}\n"
    generated[f".codex/agents/{role}.toml"] = codex + f"developer_instructions = {json.dumps(codex_instructions)}\n"
    tools = ["Read", "Glob", "Grep"] if read_only else ["Read", "Glob", "Grep", "Write", "Edit", "Bash"]
    tools += [tool for tool in extra if tool not in tools]
    front = f"---\nname: {role}\ndescription: {description_claude}\ntools: [{', '.join(tools)}]\n"
    if version == 2:
        front += f"effort: {metadata['effort']}\n"
        if "model" in metadata:
            front += f"model: {metadata['model']}\n"
        if "color" in metadata:
            front += f"color: {metadata['color']}\n"
    generated[f".claude/agents/{role}.md"] = front + "---\n\n" + instructions
    pack = [f"# Generated role pack: {role}\n\nDo not edit; generated from full canonical sources.\n",
            f"<!-- SOURCE {metadata['path']} SHA256 {hashlib.sha256(role_text.encode('utf-8')).hexdigest()} -->\n"
            f"{role_text}\n<!-- END SOURCE {metadata['path']} -->"]
    for name in full:
        path = rules[name]["path"]
        body = read_source(root, path)
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        pack.append(f"\n<!-- SOURCE {path} SHA256 {digest} -->\n\n{body}\n<!-- END SOURCE {path} -->\n")
    if scoped:
        pack.append("\n## Path-scoped rules (pointers)\n\nRead the full source before creating, editing or "
                    "reviewing a matching file.\n\n"
                    + "\n".join(f"- `{rules[name]['path']}` — " + ", ".join(f"`{item}`" for item in rules[name]["paths"])
                                for name in scoped) + "\n")
    pack.append(f"\n<!-- END ROLE PACK {role} -->\n")
    generated[f"docs/ai/generated/role-packs/{role}.md"] = "\n".join(pack)


def render_workflows(root: Path, catalog: dict, generated: dict) -> None:
    """Render workflow entry points: Codex skill always; Claude command or skill.

    Args: root is the checkout; catalog is validated; generated is mutated.
    Returns: None. Raises: ValueError for invalid sources.
    Side effects: Reads workflow sources; no writes.
    Business rule (P12-9, D25.6): ``entry: skill`` renders a Claude skill instead
        of a command; ``model`` is written only where the catalog declares it.
    """
    meta_all = catalog.get("workflow_meta", {})
    for name in sorted(catalog["workflows"]):
        if name == "orchestrate":
            continue
        path = catalog["workflows"][name]
        read_source(root, path)
        meta = meta_all.get(name, {})
        description = meta.get("description", WORKFLOW_DESCRIPTIONS.get(
            name, f"Execute the full project {name} procedure using available capabilities."))
        skill = (f"---\nname: {name}\ndescription: {description}\n---\n\n"
                 f"Read repository AGENTS.md and [{name} procedure](../../../{path}).\n"
                 "Execute the full neutral procedure using available runtime capabilities.\n"
                 "User choices and authorization persist; do not invent missing tools or evidence.\n")
        generated[f".agents/skills/{name}/SKILL.md"] = skill
        if meta.get("entry", "command") == "skill":
            model = f"model: {meta['model']}\n" if "model" in meta else ""
            generated[f".claude/skills/{name}/SKILL.md"] = skill.replace("---\n\n", model + "---\n\n", 1)
            continue
        front = f"---\ndescription: {description}\nmodel: {meta['model']}\n---\n\n" if "model" in meta else ""
        generated[f".claude/commands/{name}.md"] = (
            f"{front}# Generated {name} entry point\n\nRead AGENTS.md and `{path}`.\n"
            "Use the current request arguments as procedure input. Follow every step with\n"
            "actual available capabilities; do not interpret Codex tools as Claude tools.\n"
        )


def pack_report(root: Path, rendered: dict[str, str] | None = None) -> tuple[dict, list[str]]:
    """Measure role packs against the catalog budget and check path-scope globs.

    Args: root is the checkout; rendered optionally reuses outputs(root).
    Returns: (per-role size records, human-readable warnings). Over-budget packs
        and globs matching no file are warnings, never errors (P12-4, P12-6).
    Raises: ValueError/KeyError on invalid catalogs.
    Side effects: Reads sources and lists files; no writes.
    """
    catalog = load_catalog(root)
    rendered = outputs(root) if rendered is None else rendered
    budget = catalog.get("budgets", {}).get("role_pack_kb", DEFAULT_BUDGET_KB)
    rules = {rule["id"]: rule for rule in catalog["rules"]}
    packs, warnings = {}, []
    for role in sorted(catalog["roles"]):
        size = len(rendered[f"docs/ai/generated/role-packs/{role}.md"].encode("utf-8"))
        packs[role] = {"kb": round(size / KB, 1), "budget_kb": budget, "within": size <= budget * KB}
        if size > budget * KB:
            selected = catalog["roles"][role]["rules"]
            if catalog["schema_version"] == 2:
                selected = list(dict.fromkeys([*[k for k, v in rules.items() if v.get("core")], *selected]))
            sources = [catalog["roles"][role]["path"]] + [rules[name]["path"] for name in selected
                                                          if not rules[name].get("paths")]
            largest = sorted(sources, key=lambda item: -len(read_source(root, item).encode("utf-8")))[:3]
            warnings.append(f"Role pack {role} is {size / KB:.1f} KB > budget {budget} KB; largest sources: "
                            + ", ".join(largest))
    files = None
    for rule in rules.values():
        if not rule.get("paths"):
            continue
        if files is None:
            files = [path.relative_to(root).as_posix() for path in root.rglob("*")
                     if path.is_file() and ".git" not in path.relative_to(root).parts]
            files += [name.removeprefix("templates/") for name in files if name.startswith("templates/")]
        if not any(glob_regex(pattern).fullmatch(name) for pattern in rule["paths"] for name in files):
            warnings.append(f"Path-scoped rule {rule['id']} matches no existing or template file")
    return packs, warnings
