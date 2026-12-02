"""Isolation probe that runs *inside* the onboarding container (P10, plan section 6).

The probe is copied into the run volume by the trusted isolation plan and
started with ``python -I``. It uses only the standard library, needs no
arguments and prints one JSON document to standard output. It records facts
about its own sandbox — identity, capabilities, ``no_new_privs``, seccomp mode,
network interfaces, an outbound TCP attempt to fixed IP literals (no DNS),
container-engine sockets, writability of ``/``, the volume and ``/tmp`` — and
the *names* of its environment variables. Environment values, file contents
and error messages are never printed; errors are reported by ``errno`` name.

The verdict is not decided here: ``onboarding_isolation.evaluate_probe``
compares this document with the trusted runtime on the host.

    python -I onboarding_probe.py
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import signal
import socket
import stat
import sys

SCHEMA_VERSION = 1
EGRESS = (("1.1.1.1", 53), ("8.8.8.8", 443))
WRITE_TARGETS = ("/", "/work", "/work/project", "/tmp")
SOCKET_NAMES = {"docker.sock", "containerd.sock", "podman.sock", "dockershim.sock", "crio.sock",
                "buildkitd.sock", "docker_engine"}
SOCKET_ROOTS = ("/run", "/var/run", "/tmp", "/work", "/home", "/root", "/mnt", "/srv")
SCAN_DEPTH = 4
SCAN_ENTRIES = 20000
TIMEOUT_SECONDS = 30


def code(error: OSError) -> str:
    """Return the symbolic errno name of an OS error (no message text)."""
    return errno.errorcode.get(error.errno or 0, "UNKNOWN") if error.errno else type(error).__name__


def process_status(path: str = "/proc/self/status") -> dict:
    """Read capability, no_new_privs and seccomp fields of this process.

    Returns: ``cap_eff`` (hex string), ``no_new_privs`` and ``seccomp``
        (integers) when present; missing fields are omitted.
    Side effects: Reads one procfs file.
    """
    fields = {"CapEff": "cap_eff", "NoNewPrivs": "no_new_privs", "Seccomp": "seccomp"}
    result = {}
    try:
        lines = Path(path).read_text(encoding="ascii", errors="replace").splitlines()
    except OSError as error:
        return {"error": code(error)}
    for line in lines:
        key, _, value = line.partition(":")
        if key in fields:
            value = value.strip()
            result[fields[key]] = value if key == "CapEff" else int(value) if value.isdigit() else value
    return result


def interfaces(path: str = "/proc/net/dev") -> list[str]:
    """List network interface names visible to the process."""
    try:
        lines = Path(path).read_text(encoding="ascii", errors="replace").splitlines()[2:]
    except OSError:
        return []
    return sorted(line.split(":", 1)[0].strip() for line in lines if ":" in line)


def egress(targets: tuple = EGRESS, timeout: float = 3.0) -> list[dict]:
    """Try TCP connections to fixed IP literals and record only the outcome.

    Returns: One entry per target with ``result`` ``connected``, ``blocked``
        (OS error, errno name in ``error``) or ``timeout``.
    Side effects: Opens and closes sockets; no payload is sent.
    """
    results = []
    for host, port in targets:
        entry = {"target": f"{host}:{port}"}
        try:
            with socket.create_connection((host, port), timeout=timeout):
                entry["result"] = "connected"
        except TimeoutError:
            entry["result"] = "timeout"
        except OSError as error:
            entry.update(result="blocked", error=code(error))
        results.append(entry)
    return results


def sockets(roots: tuple = SOCKET_ROOTS, depth: int = SCAN_DEPTH, limit: int = SCAN_ENTRIES) -> dict:
    """Find Unix sockets and container-engine socket names in common places.

    Returns: ``found`` — sorted paths of socket files or known engine socket
        names; ``truncated`` — whether the entry limit stopped the walk.
    Side effects: Directory listings and ``lstat`` only; links are not followed.
    """
    found, seen, stack = set(), 0, [(Path(root), 0) for root in roots]
    while stack:
        directory, level = stack.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        for entry in entries:
            seen += 1
            if seen > limit:
                return {"found": sorted(found), "truncated": True}
            try:
                mode = entry.stat(follow_symlinks=False).st_mode
            except OSError:
                continue
            if stat.S_ISSOCK(mode) or entry.name in SOCKET_NAMES:
                found.add(entry.path)
            elif stat.S_ISDIR(mode) and level + 1 < depth:
                stack.append((Path(entry.path), level + 1))
    return {"found": sorted(found), "truncated": False}


def writable(directory: str) -> str:
    """Attempt an exclusive create in a directory and remove the file again.

    Returns: ``allowed``, ``denied`` (read-only or permission) or
        ``error:<ERRNO>`` for any other failure.
    Side effects: May create and immediately delete one empty file.
    """
    path = os.path.join(directory, f".onboarding-probe-{os.getpid()}")
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as error:
        if error.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
            return "denied"
        return f"error:{code(error)}"
    os.close(descriptor)
    try:
        os.unlink(path)
    except OSError:
        pass
    return "allowed"


def probe() -> dict:
    """Collect every probe fact into one JSON-serialisable document."""
    return {"schema_version": SCHEMA_VERSION, "tool": "onboarding_probe",
            "python": ".".join(str(part) for part in sys.version_info[:3]),
            "uid": os.getuid(), "gid": os.getgid(), "groups": sorted(os.getgroups()),
            "status": process_status(), "interfaces": interfaces(), "egress": egress(),
            "sockets": sockets(), "writes": {target: writable(target) for target in WRITE_TARGETS},
            # Tylko nazwy zmiennych środowiskowych — wartości nigdy nie opuszczają kontenera.
            "env_names": sorted(os.environ)}


def main() -> int:
    """Run the probe under a hard alarm and print the JSON document.

    Returns: 0 after printing; 3 when the alarm fires (nothing printed).
    """
    if hasattr(signal, "SIGALRM"):
        signal.signal(signal.SIGALRM, lambda *_: os._exit(3))
        signal.alarm(TIMEOUT_SECONDS)
    print(json.dumps(probe(), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
