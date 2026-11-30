"""G9 release: semver tag and GitHub release for the verified tip of the base branch.

Called as ``git_lifecycle.py release``. Preconditions are checked before anything is
written: the current branch is the base branch, the working tree has no tracked
changes, the local base equals the remote tip, the tip's checks PASS (GitHub mode:
the required checks of the PR that produced the tip, else the commit's check runs;
local mode: a runner result for exactly that commit and tree), and the new version
is a valid semver above the latest remote ``vX.Y.Z`` tag. The first tag needs an
explicit ``--version``. Notes come from the first-parent commits since the newest
version tag that is in the history of the tip (a newer tag outside that history only
raises the version floor and adds a warning), unless ``--notes-file`` is given.
``--dry-run`` stops after the checks.

The annotated tag is pushed without force and confirmed with ``ls-remote``; the
GitHub release is then created with ``gh release create --verify-tag``. Each step is
idempotent: a tag already on the remote at the same commit is reused, an existing
release is reported, a tag at another commit is refused.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile

import git_lifecycle as gl

RELEASED = "RELEASED"
RELEASE_READY = "RELEASE_READY"
RELEASE_NOT_VERIFIED = "TAGGED / RELEASE_NOT_VERIFIED"
TAG_NOT_CONFIRMED = "TAG_NOT_CONFIRMED"
SEMVER = re.compile(r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$")
MERGE_SUBJECT = re.compile(r"^Merge pull request #(\d+)")
SECTIONS = (("feat", "Features"), ("fix", "Fixes"))
MAX_NOTE_LINES = 200
PASSING_RUNS = ("success",)
IGNORED_RUNS = ("skipped", "neutral")


def parse_version(text: str) -> tuple | None:
    """Sort key ``(major, minor, patch, is_release, prerelease)`` or ``None`` if not semver."""
    match = SEMVER.match(text.strip())
    if not match:
        return None
    major, minor, patch, pre = match.groups()
    # Wersja bez sufiksu jest nowsza od każdej wersji przedpremierowej o tym samym numerze.
    return int(major), int(minor), int(patch), pre is None, tuple(
        (0, int(part), "") if part.isdigit() else (1, 0, part) for part in (pre or "").split(".") if part)


def bumped(previous: str, part: str) -> str:
    """Next stable version after ``previous`` for ``part`` major/minor/patch."""
    major, minor, patch, *_ = parse_version(previous)
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def remote_tags(root: Path, remote: str) -> dict[str, str]:
    """Remote tags ``{name: commit}``; annotated tags are peeled to their commit."""
    result = gl.git(root, "ls-remote", "--tags", remote, check=False, read_only=True, timeout=gl.NETWORK_TIMEOUT)
    if result.returncode != 0:
        raise gl.LifecycleError(f"Remote tags not readable: {(result.stderr or '').strip() or result.returncode}")
    tags: dict[str, str] = {}
    for line in result.stdout.splitlines():
        oid, _, ref = line.partition("\t")
        if not ref.startswith("refs/tags/"):
            continue
        name = ref.removeprefix("refs/tags/")
        if name.endswith("^{}"):
            tags[name[:-3]] = oid
        else:
            tags.setdefault(name, oid)
    return tags


def latest_version_tag(tags: dict[str, str]) -> str | None:
    """Newest ``vX.Y.Z`` tag name, or ``None``."""
    versions = [(parse_version(name), name) for name in tags if name.startswith("v") and parse_version(name)]
    return max(versions)[1] if versions else None


def notes_base(root: Path, tags: dict[str, str], head: str, tag: str) -> str | None:
    """Newest ``vX.Y.Z`` tag (other than ``tag``) whose commit is in the history of ``head``.

    A tag on a commit outside that history (another branch, rewritten history) must not
    start the notes range: ``that..head`` would list everything since the merge base.
    A commit that is not present locally is not an ancestor of ``head`` either.
    """
    reachable = {name: oid for name, oid in tags.items()
                 if name != tag and gl.is_ancestor(root, oid, head)}
    return latest_version_tag(reachable)


def release_notes(root: Path, previous: str | None, head: str, tag: str, repo: str | None,
                  pr_titles: dict[str, tuple[int, str]], previous_name: str | None = None) -> str:
    """Markdown notes from first-parent commits ``previous..head`` grouped by commit type.

    Args:
        previous: Commit of the previous release tag, or ``None`` for the first release.
        previous_name: That tag's name for the compare link (default: the commit).
        pr_titles: ``{merge commit: (PR number, title)}`` from GitHub, when available.
    """
    spec = f"{previous}..{head}" if previous else head
    log = gl.git(root, "log", "--first-parent", "--format=%H%x1f%s%x1f%b%x1e", spec, read_only=True).stdout
    groups: dict[str, list[str]] = {title: [] for _, title in SECTIONS}
    groups["Other changes"] = []
    for record in log.split("\x1e"):
        fields = record.strip("\n").split("\x1f")
        if len(fields) < 2 or not fields[0].strip():
            continue
        oid, subject, body = fields[0].strip(), fields[1].strip(), (fields[2] if len(fields) > 2 else "")
        if oid in pr_titles:
            number, title = pr_titles[oid]
            line = f"{title} (#{number})"
        elif match := MERGE_SUBJECT.match(subject):
            first = next((item.strip() for item in body.splitlines() if item.strip()), subject)
            line = f"{first} (#{match.group(1)})"
        else:
            line = subject
        kind = re.match(r"^(\w+)(?:\([^)]*\))?!?:", line)
        section = dict(SECTIONS).get(kind.group(1).lower() if kind else "", "Other changes")
        groups[section].append(line)
    lines, total = [f"## {tag}", ""], sum(len(items) for items in groups.values())
    shown = 0
    for title, items in groups.items():
        if not items:
            continue
        lines += [f"### {title}", ""]
        for item in items:
            if shown == MAX_NOTE_LINES:
                break
            lines.append(f"- {item}")
            shown += 1
        lines.append("")
    if total > shown:
        lines += [f"... and {total - shown} more commits.", ""]
    if not total:
        lines += ["No changes since the previous release.", ""]
    if previous and repo:
        lines.append(f"Full changelog: https://github.com/{repo}/compare/{previous_name or previous}...{tag}")
    return "\n".join(lines).rstrip() + "\n"


def commit_checks(provider: gl.GitHubProvider, head: str) -> dict:
    """Check runs and statuses of one commit: PASS needs one success and no other outcome.

    Skipped and neutral runs are ignored; queued, in-progress, failed, cancelled or
    timed-out runs and a non-success combined status prevent PASS.
    """
    runs = json.loads(provider.run("api", f"repos/{provider.repo}/commits/{head}/check-runs?per_page=100").stdout)
    combined = json.loads(provider.run("api", f"repos/{provider.repo}/commits/{head}/status").stdout)
    checks = [{"name": run.get("name"), "status": run.get("status"), "conclusion": run.get("conclusion")}
              for run in runs.get("check_runs", [])]
    statuses = combined.get("statuses") or []
    counted = [item for item in checks if item["conclusion"] not in IGNORED_RUNS]
    if any(item["status"] != "completed" for item in checks) or (statuses and combined.get("state") == "pending"):
        status = "PENDING"
    elif any(item["conclusion"] not in PASSING_RUNS for item in counted) or (
            statuses and combined.get("state") != "success"):
        status = "FAIL"
    elif not counted and not statuses:
        status = "NONE"
    else:
        status = "PASS"
    return {"status": status, "source": "commit", "checks": checks,
            "statuses": [{"context": item.get("context"), "state": item.get("state")} for item in statuses]}


def tip_checks(root: Path, mode: str, provider: gl.GitHubProvider, head: str, recent: list[dict]) -> dict:
    """Checks of the base tip: local runner result, or the merged PR that produced it, or commit checks."""
    if mode == "local":
        return {**gl.local_result(root, head), "source": "local runner"}
    origin = next((pr for pr in recent if pr.get("state") == "MERGED"
                   and (pr.get("mergeCommit") or {}).get("oid") == head), None)
    if origin is not None:
        return {**provider.required_checks(origin["number"]), "source": f"PR #{origin['number']}"}
    return commit_checks(provider, head)


def release(start: Path, version: str | None = None, bump: str | None = None, notes_file: Path | None = None,
            dry_run: bool = False, mode: str | None = None, base_name: str | None = None,
            remote_name: str | None = None) -> dict:
    """G9: tag the verified base tip ``v<version>`` and publish its GitHub release.

    Args:
        start: Path inside the repository.
        version: Explicit semver (``1.2.3`` or ``v1.2.3``); required for the first tag.
        bump: ``major``, ``minor`` or ``patch`` relative to the latest remote tag.
        notes_file: Release notes; default generated from commits since the previous tag.
        dry_run: Check everything and return the plan without writing.
        mode: CI mode override (default ``ci.execution`` on the base branch).
    Returns:
        ``state`` RELEASE_READY (dry run) or RELEASED with tag, commit, notes and checks.
    Raises:
        LifecycleError when a precondition fails (nothing written); IncompleteError
        (TAG_NOT_CONFIRMED, TAGGED / RELEASE_NOT_VERIFIED) when a write is not confirmed.
    Side effects:
        ``git fetch``; local annotated tag; ``git push`` of that tag (no force); gh release.
    """
    if (version is None) == (bump is None):
        raise gl.LifecycleError("Pass exactly one of --version or --bump")
    repo = gl.discover(start)
    root = repo["root"]
    if gl.blockers(repo):
        raise gl.LifecycleError("Blocked: " + "; ".join(gl.blockers(repo)))
    remote = gl.pick_remote(root, remote_name)
    if remote is None:
        raise gl.LifecycleError("No Git remote configured; a release needs the remote tip")
    fetched = gl.git(root, "fetch", "--prune", "--no-tags", remote, check=False, timeout=gl.NETWORK_TIMEOUT)
    if fetched.returncode != 0:
        raise gl.LifecycleError(f"fetch from {remote} failed; the remote tip cannot be confirmed")
    base, source = gl.resolve_base(root, remote, base_name)
    if source == "guess":
        raise gl.LifecycleError(f"Base branch is only a guess ('{base}'); pass --base <name>")
    branch = gl.git_out(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    head = gl.rev(root, "HEAD")
    if branch != base or head is None:
        raise gl.LifecycleError(f"Releases are made from the base branch '{base}'; switch to it first")
    status = gl.parse_status(root)
    if status["staged"] or status["unstaged"] or status["conflicted"]:
        raise gl.LifecycleError("Tracked changes are present; a release tags only the committed remote tip")
    tip, error = gl.remote_tip(root, remote, base)
    if error or tip != head:
        raise gl.LifecycleError(f"Local {base} ({head[:12]}) is not the remote tip "
                                f"({(tip or error or 'missing')[:40]}); release only the pushed tip")
    tags = remote_tags(root, remote)
    previous = latest_version_tag(tags)
    if version is None:
        if previous is None:
            raise gl.LifecycleError("No previous vX.Y.Z tag: the first release needs an explicit --version")
        version = bumped(previous, bump)
    if parse_version(version) is None:
        raise gl.LifecycleError(f"'{version}' is not a semantic version (MAJOR.MINOR.PATCH[-pre])")
    tag = "v" + version.removeprefix("v")
    existing = tags.get(tag)
    if existing and existing != head:
        raise gl.LifecycleError(f"Tag {tag} already exists on {remote} at {existing[:12]}; choose another version")
    if not existing and previous and parse_version(tag) <= parse_version(previous):
        raise gl.LifecycleError(f"{tag} is not above the latest release {previous}")
    local_tag = gl.rev(root, f"refs/tags/{tag}")
    if local_tag and local_tag != head:
        raise gl.LifecycleError(f"Local tag {tag} points at {local_tag[:12]}, not {head[:12]}; resolve it manually")
    provider = gl.GitHubProvider(root, remote)
    if not provider.available:
        raise gl.LifecycleError(f"GitHub release unavailable ({provider.reason}); nothing was tagged")
    recent = provider.recent_prs()
    ci = gl.ci_mode(root, mode, f"refs/remotes/{remote}/{base}")
    if ci is None:
        raise gl.LifecycleError("CI mode unknown: pass --mode local|github or save ci.execution in project.json")
    checks = tip_checks(root, ci, provider, head, recent)
    if checks.get("status") != "PASS":
        raise gl.LifecycleError(f"Checks for {head[:12]} are {checks.get('status')} ({checks.get('source')}"
                                + (f": {checks['reason']}" if checks.get("reason") else "")
                                + "); a release needs PASS")
    since = notes_base(root, tags, head, tag)
    warnings = []
    newest = latest_version_tag({name: oid for name, oid in tags.items() if name != tag})
    if newest and newest != since:
        warnings.append(f"Latest tag {newest} ({tags[newest][:12]}) is not in the history of {base}; "
                        f"notes start from {since or 'the first commit'}.")
    titles = {(pr.get("mergeCommit") or {}).get("oid"): (pr["number"], pr.get("title") or "")
              for pr in recent if pr.get("state") == "MERGED" and pr.get("mergeCommit")}
    if notes_file is not None:
        notes = notes_file.read_text(encoding="utf-8")
    else:
        notes = release_notes(root, tags.get(since), head, tag, provider.repo, titles, since)
    result = {"tag": tag, "commit": head, "base": base, "remote": remote, "previous": previous,
              "notes_since": since, **({"warnings": warnings} if warnings else {}),
              "checks": checks, "notes": notes, "tag_pushed": bool(existing)}
    if dry_run:
        return {**result, "state": RELEASE_READY,
                "next_step": f"Run release again without --dry-run (user command) to tag {tag}."}
    if not existing:
        if not local_tag:
            gl.git(root, "tag", "--annotate", "--message", f"Release {tag}", tag, head, timeout=None)
        gl.journal(repo, {"step": "release-tag", "phase": "start", "tag": tag, "head": head})
        # pre-push przepuszcza tag tylko z procedury release (AI_RELEASE_TAG, tag na szczycie main).
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "AI_RELEASE_TAG": tag}
        pushed = gl.run(["git", "-C", str(root), "push", remote, f"refs/tags/{tag}:refs/tags/{tag}"],
                        None, env, None)
        try:
            confirmed = remote_tags(root, remote).get(tag)
        except gl.LifecycleError as error:
            raise gl.IncompleteError(TAG_NOT_CONFIRMED, f"Tag push not confirmed: {error}", result) from error
        if confirmed != head:
            detail = (pushed.stderr or "").strip().splitlines()
            raise gl.LifecycleError("Tag push rejected" + (f": {detail[-1]}" if detail else "")
                                    + f"; the local tag {tag} is kept for a retry")
        gl.journal(repo, {"step": "release-tag", "phase": "end", "tag": tag, "head": head})
        result["tag_pushed"] = True
    try:
        url = release_url(provider, tag)
        if url is None:
            with tempfile.TemporaryDirectory(prefix="git-release-") as temp:
                body = Path(temp) / "notes.md"
                body.write_text(notes, encoding="utf-8", newline="\n")
                provider.run("release", "create", tag, "--repo", provider.repo, "--title", tag,
                             "--notes-file", str(body), "--verify-tag")
            url = release_url(provider, tag)
    except gl.LifecycleError as error:
        raise gl.IncompleteError(RELEASE_NOT_VERIFIED, f"Tag {tag} is pushed; GitHub release not confirmed: {error}",
                                 result) from error
    if url is None:
        raise gl.IncompleteError(RELEASE_NOT_VERIFIED, f"Tag {tag} is pushed; the release is not visible yet", result)
    return {**result, "state": RELEASED, "url": url}


def release_url(provider: gl.GitHubProvider, tag: str) -> str | None:
    """URL of the GitHub release for ``tag``, or ``None`` when it does not exist."""
    found = provider.run("release", "view", tag, "--repo", provider.repo, "--json", "tagName,url", allow=(0, 1))
    if found.returncode != 0:
        if "not found" in (found.stderr or "").lower():
            return None
        raise gl.LifecycleError(f"gh release view failed: {(found.stderr or '').strip()}")
    return json.loads(found.stdout).get("url")
