"""Hardened, read-only Git access to a foreign project under onboarding (P10).

The target repository is untrusted. Ordinary porcelain such as ``git status``
executes ``core.fsmonitor`` and clean filters from the target's ``.git/config``
and rewrites ``.git/index``; ``git archive`` silently drops ``export-ignore``
paths. This module therefore never calls ``status``, ``diff``, ``archive``,
``checkout`` or anything that refreshes the index or applies filters. Revision
content comes from ``ls-tree`` and ``cat-file`` (raw blobs, no filters); the
working tree is compared with the revision by hashing raw bytes in Python.

Every call runs without a shell, with a timeout, a minimal environment, no
system/global configuration, optional locks disabled, fsmonitor and the untracked
cache off, an empty hooks directory and repository discovery fenced at the
target's parent, so a parent repository is never picked up by accident.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import subprocess
import tempfile

TIMEOUT = 60
# Zmienne środowiska przekazywane do git; reszta (tokeny, GIT_DIR, GIT_*) odpada.
PASSTHROUGH = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR", "LANG")
MODE_FILE = {"100644", "100755"}
MODE_SYMLINK = "120000"
MODE_SUBMODULE = "160000"
_EMPTY: str | None = None


class GitUnavailable(RuntimeError):
    """Raised when the target cannot be read as the root of a Git repository."""


def _empty_dir() -> str:
    """Return a private, empty directory used as ``core.hooksPath``.

    Returns: Absolute path of a directory created once per process.
    Side effects: Creates one empty temporary directory (mode 0700) on first use.
    """
    global _EMPTY
    if _EMPTY is None or not Path(_EMPTY).is_dir():
        _EMPTY = tempfile.mkdtemp(prefix="onboarding-nohooks-")
    return _EMPTY


def environment(target: Path) -> dict[str, str]:
    """Build the minimal environment for one hardened Git process.

    Args: target is the foreign project root.
    Returns: Environment with PATH-like variables only, no global/system config,
        optional locks off, discovery fenced at the target's parent.
    Side effects: May create the empty hooks directory; reads ``os.environ``.
    Business rule: Credentials, GIT_DIR/GIT_WORK_TREE and every other inherited
        variable are dropped, so a caller's setup cannot redirect Git.
    """
    env = {key: os.environ[key] for key in PASSTHROUGH if key in os.environ}
    env.update({
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CEILING_DIRECTORIES": str(Path(target).resolve().parent),
        "HOME": _empty_dir(),
        "LC_ALL": "C",
    })
    return env


def base_args() -> list[str]:
    """Return the per-command configuration that disables executable hooks.

    Returns: ``git -c ...`` prefix: fsmonitor off, untracked cache off, empty
        hooks path, no pager, no lazy fetch of missing objects.
    Side effects: May create the empty hooks directory.
    """
    return ["git", "--no-pager", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
            "-c", f"core.hooksPath={_empty_dir()}", "-c", "core.quotePath=false",
            "-c", "protocol.allow=never"]


def run(target: Path, *args: str, stdin: bytes | None = None, timeout: int = TIMEOUT) -> bytes:
    """Run one read-only Git command in the target with hardened settings.

    Args: target is the project root; args are literal Git arguments; stdin is
        optional input; timeout bounds the process.
    Returns: Raw stdout bytes.
    Raises: GitUnavailable when Git is missing, times out or exits non-zero.
    Side effects: Starts one child process without a shell; reads the target's
        object database and index only.
    """
    argv = [*base_args(), "-C", str(target), *args]
    try:
        result = subprocess.run(argv, input=stdin, capture_output=True, timeout=timeout,
                                env=environment(target), shell=False, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GitUnavailable(f"git {args[0] if args else ''}: {type(error).__name__}") from error
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip().splitlines()
        raise GitUnavailable(detail[-1][:300] if detail else f"git {args[0]} failed")
    return result.stdout


def text(target: Path, *args: str) -> str:
    """Run :func:`run` and return stripped UTF-8 text (replacement on errors)."""
    return run(target, *args).decode("utf-8", "replace").strip()


def split_z(data: bytes) -> list[str]:
    """Split NUL-terminated Git output into UTF-8 paths (surrogate-escaped)."""
    return [item.decode("utf-8", "surrogateescape") for item in data.split(b"\0") if item]


def repository(target: Path) -> dict:
    """Describe the target's Git identity without touching index or work tree.

    Args: target is the candidate project root.
    Returns: ``status`` AVAILABLE with head/tree/branch/object format, NO_GIT when
        the target is not a repository root, or NOT_VERIFIED with a reason.
    Raises: Nothing for expected Git failures.
    Side effects: Read-only Git metadata queries.
    """
    target = Path(target)
    if not (target / ".git").exists():
        return {"status": "NO_GIT"}
    try:
        toplevel = Path(text(target, "rev-parse", "--show-toplevel")).resolve()
        if toplevel != target.resolve():
            return {"status": "NOT_VERIFIED", "reason": "target is not the repository root"}
        git_dir = Path(text(target, "rev-parse", "--absolute-git-dir")).resolve()
        result = {
            "status": "AVAILABLE",
            "object_format": text(target, "rev-parse", "--show-object-format"),
            "git_dir_external": not git_dir.is_relative_to(target.resolve()),
            "shallow": text(target, "rev-parse", "--is-shallow-repository") == "true",
        }
    except GitUnavailable as error:
        return {"status": "NOT_VERIFIED", "reason": str(error)}
    try:
        result["head"] = text(target, "rev-parse", "--verify", "-q", "HEAD^{commit}")
        result["tree"] = text(target, "rev-parse", "HEAD^{tree}")
    except GitUnavailable:
        result["head"] = None
        result["tree"] = None
    try:
        result["branch"] = text(target, "symbolic-ref", "--short", "-q", "HEAD") or None
    except GitUnavailable:
        result["branch"] = None
    return result


def config_names(target: Path) -> list[str]:
    """List configuration key names of the target's own ``.git/config``.

    Args: target is a repository root with Git AVAILABLE.
    Returns: Sorted lower-case key names; values are never read.
    Side effects: Reads one file through ``git config --file --name-only``.
    """
    git_dir = Path(text(target, "rev-parse", "--absolute-git-dir"))
    config = git_dir / "config"
    if not config.is_file():
        return []
    data = run(target, "config", "--file", str(config), "--name-only", "--list", "-z")
    return sorted({name.lower() for name in split_z(data)})


def hook_files(target: Path) -> list[str]:
    """Name active (non-sample) hook files in the target's own hooks directory.

    Returns: Sorted hook file names; contents are not read.
    Side effects: Lists one directory.
    """
    hooks = Path(text(target, "rev-parse", "--absolute-git-dir")) / "hooks"
    if not hooks.is_dir():
        return []
    return sorted(entry.name for entry in hooks.iterdir()
                  if entry.is_file() and not entry.name.endswith(".sample"))


def tree(target: Path, revision: str) -> list[dict]:
    """List every entry of a revision recursively from the object database.

    Args: target is the repository root; revision is a commit or tree id.
    Returns: Dicts with ``path``, ``mode``, ``type``, ``oid`` and ``size`` (None
        for submodules) in Git order.
    Raises: GitUnavailable for unknown revisions.
    Side effects: One ``ls-tree -rlz --full-tree`` call; no filters run.
    """
    entries = []
    for record in run(target, "ls-tree", "-r", "-l", "-z", "--full-tree", revision).split(b"\0"):
        if not record:
            continue
        meta, _, name = record.partition(b"\t")
        mode, kind, oid, size = meta.decode("ascii").split()
        entries.append({"path": name.decode("utf-8", "surrogateescape"), "mode": mode,
                        "type": kind, "oid": oid, "size": None if size == "-" else int(size)})
    return entries


def untracked(target: Path) -> list[str]:
    """List untracked, not-ignored work-tree files (standard exclude rules).

    Side effects: Reads the index and work-tree directory listing only.
    """
    return split_z(run(target, "ls-files", "-z", "--others", "--exclude-standard"))


def ignored(target: Path, limit: int = 200) -> tuple[list[str], bool]:
    """List ignored work-tree entries, collapsing whole ignored directories.

    Args: target is the repository root; limit caps the returned names.
    Returns: (names, truncated). Directory names end with ``/``.
    Side effects: Directory listing only; file contents are never read.
    """
    names = split_z(run(target, "ls-files", "-z", "--others", "--ignored",
                        "--exclude-standard", "--directory"))
    return names[:limit], len(names) > limit


class BlobReader:
    """Read raw blobs through one ``git cat-file --batch`` process.

    Filters and text conversion never run: ``--batch`` prints stored bytes.
    Use as a context manager; ``read`` returns None for missing or non-blob ids.
    """

    def __init__(self, target: Path):
        self.target = Path(target)
        self.process = None

    def __enter__(self) -> "BlobReader":
        self.process = subprocess.Popen(
            [*base_args(), "-C", str(self.target), "cat-file", "--batch"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=environment(self.target), shell=False)
        return self

    def __exit__(self, *exc) -> None:
        if self.process is not None:
            try:
                self.process.stdin.close()
                self.process.wait(timeout=TIMEOUT)
            except (OSError, subprocess.TimeoutExpired):
                self.process.kill()
            # Zamknij strumień wyjścia, żeby nie zostawić otwartego deskryptora.
            self.process.stdout.close()
            self.process = None

    def read(self, oid: str) -> bytes | None:
        """Return the raw blob bytes for ``oid`` or None when it is not a blob.

        Raises: GitUnavailable when the batch process dies or answers malformed.
        Side effects: Writes one id to the batch process and reads its answer.
        """
        if self.process is None:
            raise GitUnavailable("BlobReader used outside its context")
        try:
            self.process.stdin.write(oid.encode("ascii") + b"\n")
            self.process.stdin.flush()
            header = self.process.stdout.readline().decode("ascii", "replace").split()
            if len(header) == 2 and header[1] == "missing":
                return None
            if len(header) != 3:
                raise GitUnavailable("cat-file --batch: malformed header")
            size = int(header[2])
            data = self.process.stdout.read(size)
            self.process.stdout.read(1)
        except (OSError, ValueError) as error:
            raise GitUnavailable("cat-file --batch failed") from error
        return data if header[1] == "blob" else None


def blob_id(data: bytes, object_format: str = "sha1") -> str:
    """Compute the Git blob id of raw bytes without running Git or filters.

    Args: data is file content; object_format is ``sha1`` or ``sha256``.
    Returns: Hexadecimal object id equal to Git's for unfiltered content.
    Business rule: Files under clean filters or EOL conversion may hash
        differently from Git's view; they are then reported as changed, never
        silently as unchanged.
    """
    algorithm = hashlib.sha256 if object_format == "sha256" else hashlib.sha1
    return algorithm(b"blob %d\0" % len(data) + data).hexdigest()


def worktree_changes(target: Path, entries: list[dict], object_format: str) -> dict:
    """Compare tracked revision entries with the work tree by raw content.

    Args: target is the repository root; entries come from :func:`tree`;
        object_format selects the blob hash.
    Returns: ``{"modified": [...], "deleted": [...], "type_changed": [...]}``.
    Side effects: Reads tracked work-tree files with ``lstat`` and without
        following links; nothing is written and Git is not called.
    """
    modified, deleted, type_changed = [], [], []
    for entry in entries:
        if entry["mode"] == MODE_SUBMODULE:
            continue
        path = Path(target, *entry["path"].split("/"))
        try:
            info = path.lstat()
        except FileNotFoundError:
            deleted.append(entry["path"])
            continue
        except OSError:
            type_changed.append(entry["path"])
            continue
        if entry["mode"] == MODE_SYMLINK:
            if not path.is_symlink():
                type_changed.append(entry["path"])
            elif blob_id(os.fsencode(os.readlink(path)), object_format) != entry["oid"]:
                modified.append(entry["path"])
            continue
        if not _regular(info):
            type_changed.append(entry["path"])
            continue
        if info.st_size != entry["size"]:
            modified.append(entry["path"])
            continue
        if blob_id(read_regular(path), object_format) != entry["oid"]:
            modified.append(entry["path"])
    return {"modified": modified, "deleted": deleted, "type_changed": type_changed}


def _regular(info: os.stat_result) -> bool:
    """Return True only for regular files (not links, FIFOs, sockets, devices)."""
    return stat.S_ISREG(info.st_mode)


def read_regular(path: Path, limit: int | None = None) -> bytes:
    """Read a regular file without following a final symbolic link.

    Args: path is the file; limit caps the bytes read (None: whole file).
    Returns: File bytes.
    Raises: OSError when the path is a link, FIFO, socket or device, or vanished.
    Side effects: Opens the file read-only; never blocks on FIFOs because the
        type is checked with ``lstat`` first and opening uses O_NONBLOCK.
    """
    info = path.lstat()
    if not _regular(info):
        raise OSError(f"not a regular file: {path.name}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as handle:
        # Ponowna kontrola po otwarciu: plik mógł zostać podmieniony między lstat a open.
        if not _regular(os.fstat(handle.fileno())):
            raise OSError(f"not a regular file: {path.name}")
        return handle.read() if limit is None else handle.read(limit)
