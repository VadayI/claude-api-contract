"""Isolation plan and pre-start check for running a foreign project (P10, plan section 6).

The agent never runs Docker itself (P10-2). ``isolation_plan`` prepares, inside
one private onboarding run directory, everything the *user* executes: a staged
copy of the export plus the trusted probe, and three scripts (``prepare``,
``run``, ``cleanup``) rendered for bash and PowerShell. The sequence is

    context/version check -> pull by digest -> volume create -> loader create
    (never started) -> docker cp -> loader rm -> runner create -> docker inspect
    -> isolation-check -> docker start (only after PASS) -> cleanup

with no bind mount: the export travels in a volume of this run only, mounted
read-only; the runner can write only to a ``noexec`` tmpfs.

``isolation_check`` compares the saved ``docker inspect`` of the *created*
runner (and ``docker image inspect`` of the probe image) with the trusted plan
and gives every condition PASS, FAIL or NOT_VERIFIED with a stable code; a
missing field is NOT_VERIFIED, never PASS. Environment *values* are read only to
compare them with the plan and the image and are never stored or printed.
``evaluate_probe`` adds the facts reported by ``onboarding_probe`` from inside
the container. Only a PASS pre-start check writes the start gate the ``run``
script requires.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shlex

SCHEMA_VERSION = 1
RUNTIME_PATH = Path(__file__).resolve().parents[2] / "templates/ai/onboarding/runtime.json"
PROBE_SOURCE = Path(__file__).resolve().with_name("onboarding_probe.py")
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
RUN_ID = re.compile(r"^[0-9a-f]{12}$")
LABEL = "onboarding.run"
PHASES = ("prepare", "run", "cleanup")
FILES = {"context": "docker/context.json", "version": "docker/version.json",
         "image_inspect": "docker/image-inspect.json", "inspect": "docker/runner-inspect.json",
         "probe": "docker/probe.json", "gate": "docker/start-gate"}
SOCKET_NAMES = ("docker.sock", "containerd.sock", "podman.sock", "dockershim.sock", "crio.sock",
                "buildkitd.sock", "docker_engine")
SOCKET_PARENTS = {"/", "/run", "/var", "/var/run", "/run/user", "/run/containerd", "/run/podman", "/run/docker",
                  "/var/run/docker", "/var/run/containerd", "/var/run/podman", "/var/lib/docker"}
UNSAFE_PROPAGATION = {"shared", "rshared", "slave", "rslave"}
MISSING = object()


# --- runtime ---------------------------------------------------------------------------------------

def load_runtime(path: Path | None = None) -> dict:
    """Load and validate the trusted runtime description.

    Returns: The decoded ``runtime.json``.
    Raises: ValueError when a required field is absent or malformed (unpinned
        image, non-root user missing, empty allowlist, plan env outside it).
    Side effects: Reads one file.
    """
    runtime = json.loads(Path(path or RUNTIME_PATH).read_text(encoding="utf-8"))
    for key in ("probe_image", "loader_image"):
        image = runtime.get(key, {})
        if not isinstance(image.get("name"), str) or not DIGEST.match(str(image.get("digest", ""))):
            raise ValueError(f"runtime: {key} must be pinned by sha256 digest")
    user = str(runtime.get("user", ""))
    if not re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*", user):
        raise ValueError("runtime: user must be a numeric non-root uid:gid")
    limits = runtime.get("limits", {})
    for key in ("memory", "cpus"):
        if not isinstance(limits.get(key), str) or not limits[key]:
            raise ValueError(f"runtime: limits.{key} is required")
    for key in ("memory_bytes", "nano_cpus", "pids"):
        if type(limits.get(key)) is not int or limits[key] <= 0:
            raise ValueError(f"runtime: limits.{key} must be a positive integer")
    allow = runtime.get("env_allowlist")
    if not isinstance(allow, list) or not allow or not all(isinstance(name, str) for name in allow):
        raise ValueError("runtime: env_allowlist must list variable names")
    if set(runtime.get("env", {})) - set(allow):
        raise ValueError("runtime: every planned env name must be allowlisted")
    for key in ("volume_target", "project_dir", "probe_path", "entrypoint", "runtime"):
        if not isinstance(runtime.get(key), str) or not runtime[key]:
            raise ValueError(f"runtime: {key} is required")
    volume = runtime["volume_target"].rstrip("/")
    # Układ wolumenu jest stały: projekt w project/, sonda w probe/ (stage odwzorowuje go 1:1).
    if runtime["project_dir"] != f"{volume}/project" or runtime["probe_path"] != f"{volume}/probe/{PROBE_SOURCE.name}":
        raise ValueError("runtime: project_dir and probe_path must follow the volume layout")
    if type(runtime.get("timeout_seconds")) is not int or runtime["timeout_seconds"] <= 0:
        raise ValueError("runtime: timeout_seconds must be a positive integer")
    return runtime


def image_ref(image: dict) -> str:
    """Return the digest-pinned reference ``name@sha256:...`` of an image."""
    return f"{image['name']}@{image['digest']}"


def endpoint_kind(host: str | None) -> str:
    """Classify a Docker endpoint: ``unset``, ``local`` (unix/npipe), ``remote`` or ``unknown``."""
    if not host:
        return "unset"
    lowered = host.strip().lower()
    if lowered.startswith(("unix://", "npipe://")):
        return "local"
    if lowered.startswith(("tcp://", "ssh://", "http://", "https://", "fd://")):
        return "remote"
    return "unknown"


def digest(document: dict) -> str:
    """SHA-256 of canonical JSON (sorted keys, no whitespace)."""
    return hashlib.sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# --- plan ------------------------------------------------------------------------------------------

def runner_argv(run_id: str, runtime: dict) -> list[str]:
    """Build the trusted ``docker create`` argv of the runner (plan section 6.1)."""
    limits, names = runtime["limits"], container_names(run_id)
    argv = ["docker", "create", "--name", names["runner"], "--label", f"{LABEL}={run_id}", "--pull", "never",
            "--network", "none", "--ipc", "private", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--read-only", "--cgroupns", "private", "--restart", "no"]
    for target, options in sorted(runtime["tmpfs"].items()):
        argv += ["--tmpfs", f"{target}:{options}"]
    argv += ["--pids-limit", str(limits["pids"]), "--memory", limits["memory"], "--memory-swap", limits["memory"],
             "--cpus", limits["cpus"], "--user", runtime["user"],
             "--mount", f"type=volume,src={names['volume']},dst={runtime['volume_target']},readonly",
             "--workdir", runtime["project_dir"]]
    for name, value in sorted(runtime["env"].items()):
        # Wartości wyłącznie literalne: nigdy `-e NAZWA` bez wartości ani `--env-file`.
        argv += ["-e", f"{name}={value}"]
    return argv + ["--entrypoint", runtime["entrypoint"], image_ref(runtime["probe_image"]),
                   "-I", runtime["probe_path"]]


def container_names(run_id: str) -> dict:
    """Names of the volume, loader and runner of one run (all carry the run id)."""
    return {"volume": f"onb-{run_id}", "loader": f"onb-load-{run_id}", "runner": f"onb-run-{run_id}"}


def steps(run_id: str, run_dir: Path, runtime: dict) -> list[dict]:
    """Ordered Docker steps of one run; ``stdout`` names a file inside the run directory."""
    names, probe, loader = container_names(run_id), image_ref(runtime["probe_image"]), image_ref(runtime["loader_image"])
    label = f"{LABEL}={run_id}"
    stage = os.path.join(str(run_dir / "stage"), ".")
    prepare = [
        ("context", ["docker", "context", "inspect"], FILES["context"]),
        ("version", ["docker", "version", "--format", "{{json .}}"], FILES["version"]),
        ("pull-probe", ["docker", "pull", probe], None),
        ("pull-loader", ["docker", "pull", loader], None),
        ("image-inspect", ["docker", "image", "inspect", probe], FILES["image_inspect"]),
        ("volume", ["docker", "volume", "create", "--label", label, names["volume"]], None),
        ("loader-create", ["docker", "create", "--name", names["loader"], "--label", label, "--pull", "never",
                           "--network", "none", "--mount", f"type=volume,src={names['volume']},dst={runtime['volume_target']}",
                           loader, "true"], None),
        ("copy", ["docker", "cp", stage, f"{names['loader']}:{runtime['volume_target']}"], None),
        ("loader-rm", ["docker", "rm", names["loader"]], None),
        ("runner-create", runner_argv(run_id, runtime), None),
        ("inspect", ["docker", "inspect", names["runner"]], FILES["inspect"]),
    ]
    cleanup = [("runner-rm", ["docker", "rm", "-f", names["runner"]], None),
               ("loader-rm", ["docker", "rm", "-f", names["loader"]], None),
               ("volume-rm", ["docker", "volume", "rm", names["volume"]], None)]
    result = [{"phase": "prepare", "name": name, "argv": argv, **({"stdout": out} if out else {})}
              for name, argv, out in prepare]
    result.append({"phase": "run", "name": "start", "argv": ["docker", "start", "-a", "<gated container id>"],
                   "stdout": FILES["probe"]})
    return result + [{"phase": "cleanup", "name": name, "argv": argv} for name, argv, _ in cleanup]


def stage(run_dir: Path, export: Path) -> dict:
    """Copy the export and the trusted probe into ``<run>/stage`` with readable modes.

    Business rule: ``docker cp`` makes files root-owned inside the volume, so the
        staged copy is 0644/0755 (inside the private 0700 run directory) for the
        non-root runner to read it; the 0600 export itself stays untouched.
    Returns: Counts, bytes, a digest of (path, SHA-256) pairs and the probe hash.
    Raises: ValueError for links or special files in the export, or an existing stage.
    Side effects: Creates ``<run>/stage`` with ``project/`` and ``probe/``.
    """
    root = Path(run_dir) / "stage"
    root.mkdir(mode=0o755)
    os.chmod(root, 0o755)
    listing, total = [], 0
    for folder, directories, files in os.walk(export, followlinks=False):
        relative = Path(folder).relative_to(export)
        target_dir = root / "project" / relative
        target_dir.mkdir(mode=0o755, exist_ok=True)
        os.chmod(target_dir, 0o755)
        for name in sorted(directories):
            if (Path(folder) / name).is_symlink():
                raise ValueError(f"linked folder in export: {relative / name}")
        for name in sorted(files):
            source = Path(folder) / name
            if source.is_symlink() or not source.is_file():
                raise ValueError(f"non-regular file in export: {relative / name}")
            data = source.read_bytes()
            _write(target_dir / name, data, 0o644)
            listing.append([(relative / name).as_posix(), hashlib.sha256(data).hexdigest()])
            total += len(data)
    probe_dir = root / "probe"
    probe_dir.mkdir(mode=0o755)
    os.chmod(probe_dir, 0o755)
    probe = PROBE_SOURCE.read_bytes()
    _write(probe_dir / PROBE_SOURCE.name, probe, 0o644)
    return {"files": len(listing), "bytes": total, "digest": digest({"files": sorted(listing)}),
            "probe_sha256": hashlib.sha256(probe).hexdigest()}


def _write(path: Path, data: bytes, mode: int) -> None:
    """Create one file exclusively with the given mode."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags, mode)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
    os.chmod(path, mode)


def isolation_plan(run_dir: Path, export: Path, runtime: dict | None = None, environ: dict | None = None,
                   run_id: str | None = None) -> dict:
    """Prepare the isolated run of one export: stage, steps and the plan document.

    Args: run_dir is a validated private onboarding run directory; export is
        ``<run>/export`` from ``export-plan --materialize``; environ defaults to
        ``os.environ`` (only ``DOCKER_HOST``/``DOCKER_CONTEXT`` are read).
    Returns: Plan with ``status`` PASS (scripts may be rendered) or FAIL (remote
        ``DOCKER_HOST``), ``run_id``, ``names``, ``steps``, ``stage``, ``files``
        and ``plan_digest``.
    Raises: ValueError for a missing/linked export or an already prepared run.
    Side effects: Writes ``<run>/stage`` only when the status is PASS.
    """
    runtime = runtime or load_runtime()
    environ = os.environ if environ is None else environ
    run_dir, export = Path(run_dir), Path(export)
    if export.is_symlink() or not export.is_dir():
        raise ValueError("materialized export not found (run export-plan --materialize first)")
    if (run_dir / "stage").exists() or (run_dir / "isolation-plan.json").exists():
        raise ValueError("isolation already planned in this run")
    run_id = run_id or secrets.token_hex(6)
    if not RUN_ID.match(run_id):
        raise ValueError("run id must be 12 lowercase hex characters")
    host_kind = endpoint_kind(environ.get("DOCKER_HOST"))
    plan = {"schema_version": SCHEMA_VERSION, "run_id": run_id, "status": "PASS", "reasons": [],
            "runtime": runtime, "names": container_names(run_id), "label": f"{LABEL}={run_id}",
            "docker_host_env": host_kind, "files": dict(FILES)}
    if environ.get("DOCKER_CONTEXT"):
        plan["docker_context_env"] = "set"
    if host_kind in ("remote", "unknown"):
        plan.update(status="FAIL", reasons=["DOCKER_HOST points to a non-local daemon"])
    else:
        plan["stage"] = stage(run_dir, export)
        plan["steps"] = steps(run_id, run_dir, runtime)
    plan["plan_digest"] = digest({key: value for key, value in plan.items() if key != "plan_digest"})
    return plan


def verify_plan(plan: dict) -> dict:
    """Check that a stored plan was not altered after planning; return it."""
    if plan.get("schema_version") != SCHEMA_VERSION or not RUN_ID.match(str(plan.get("run_id", ""))):
        raise ValueError("not an isolation plan")
    body = {key: value for key, value in plan.items() if key != "plan_digest"}
    if digest(body) != plan.get("plan_digest"):
        raise ValueError("isolation plan was modified after planning")
    return plan


# --- rendering -------------------------------------------------------------------------------------

def render(plan: dict, run_dir: Path, shell: str) -> dict[str, str]:
    """Render the ``prepare``, ``run`` and ``cleanup`` scripts for ``bash`` or ``powershell``.

    Returns: Mapping phase -> script text (LF line endings).
    Raises: ValueError for a FAIL plan or an unknown shell.
    """
    if plan.get("status") != "PASS":
        raise ValueError("only a PASS isolation plan can be rendered")
    if shell not in ("bash", "powershell"):
        raise ValueError("shell must be bash or powershell")
    run_dir = Path(run_dir)
    path = {key: str(run_dir / Path(*value.split("/"))) for key, value in plan["files"].items()}
    renderer = _Bash(plan, path) if shell == "bash" else _PowerShell(plan, path)
    return {phase: renderer.script(phase) for phase in PHASES}


class _Bash:
    """bash rendering: ``set -euo pipefail``, every argument quoted with ``shlex``."""

    def __init__(self, plan: dict, path: dict):
        self.plan, self.path = plan, path

    def header(self, phase: str) -> list[str]:
        return ["#!/usr/bin/env bash", f"# onboarding isolation ({phase}) for run {self.plan['run_id']}; "
                "generated by onboarding.py isolation-plan. Do not edit.", "set -euo pipefail", "umask 077"]

    def command(self, step: dict) -> str:
        line = " ".join(shlex.quote(part) for part in step["argv"])
        return line + (f" > {shlex.quote(self.path[_file_key(step['stdout'])])}" if step.get("stdout") else "")

    def script(self, phase: str) -> str:
        lines = self.header(phase)
        names = self.plan["names"]
        if phase == "prepare":
            lines += ['endpoint="$(docker context inspect --format \'{{.Endpoints.docker.Host}}\')"',
                      'case "$endpoint" in unix://*|npipe://*) ;; *) echo "onboarding: Docker endpoint is not local;'
                      ' refusing" >&2; exit 1;; esac']
            lines += [self.command(step) for step in self.plan["steps"] if step["phase"] == "prepare"]
            lines.append(f"echo {shlex.quote('next: onboarding.py isolation-check --run-dir <run>; start only after PASS')}")
        elif phase == "run":
            gate, runner = shlex.quote(self.path["gate"]), shlex.quote(names["runner"])
            timeout = self.plan["runtime"]["timeout_seconds"]
            lines += [f"gate={gate}",
                      '[ -f "$gate" ] || { echo "onboarding: isolation-check has not passed; refusing to start" >&2;'
                      ' exit 1; }',
                      'expected="$(cat "$gate")"',
                      f"actual=\"$(docker inspect --format '{{{{.Id}}}} {{{{.State.Status}}}}' {runner})\"",
                      '[ "$actual" = "$expected created" ] || { echo "onboarding: runner changed since the check;'
                      ' refusing to start" >&2; exit 1; }',
                      "set +e",
                      f'timeout --kill-after=10 {timeout} docker start -a "$expected" > {shlex.quote(self.path["probe"])}',
                      "status=$?", "set -e",
                      'if [ "$status" -ne 0 ]; then docker kill "$expected" >/dev/null 2>&1 || true; fi',
                      'echo "onboarding: probe exit status $status"', 'exit "$status"']
        else:
            lines += [self.command(step) + " || true" for step in self.plan["steps"] if step["phase"] == "cleanup"]
        return "\n".join(lines) + "\n"


class _PowerShell:
    """PowerShell rendering: single-quoted literals, ``$LASTEXITCODE`` checked after each call."""

    def __init__(self, plan: dict, path: dict):
        self.plan, self.path = plan, path

    @staticmethod
    def quote(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    def header(self, phase: str) -> list[str]:
        return [f"# onboarding isolation ({phase}) for run {self.plan['run_id']}; generated by onboarding.py"
                " isolation-plan. Do not edit.",
                "$ErrorActionPreference = 'Stop'",
                "function Invoke-Docker([string[]]$Arguments, [string]$Output) {",
                "  if ($Output) {",
                "    $text = & docker @Arguments",
                "    if ($LASTEXITCODE -ne 0) { throw \"docker $($Arguments[0]) failed ($LASTEXITCODE)\" }",
                "    [System.IO.File]::WriteAllText($Output, (($text | Out-String).TrimEnd() + \"`n\"))",
                "  } else {",
                "    & docker @Arguments",
                "    if ($LASTEXITCODE -ne 0) { throw \"docker $($Arguments[0]) failed ($LASTEXITCODE)\" }",
                "  }", "}"]

    def command(self, step: dict, tolerant: bool = False) -> str:
        arguments = "@(" + ", ".join(self.quote(part) for part in step["argv"][1:]) + ")"
        output = f" {self.quote(self.path[_file_key(step['stdout'])])}" if step.get("stdout") else ""
        if tolerant:
            return f"& docker {' '.join(self.quote(part) for part in step['argv'][1:])} 2>$null | Out-Null"
        return f"Invoke-Docker {arguments}{output}"

    def script(self, phase: str) -> str:
        lines = self.header(phase)
        names = self.plan["names"]
        if phase == "prepare":
            lines += ["$endpoint = (& docker context inspect --format '{{.Endpoints.docker.Host}}')",
                      "if ($LASTEXITCODE -ne 0 -or -not ($endpoint -like 'unix://*' -or $endpoint -like 'npipe://*')) {"
                      " throw 'onboarding: Docker endpoint is not local; refusing' }"]
            lines += [self.command(step) for step in self.plan["steps"] if step["phase"] == "prepare"]
            lines.append("Write-Output 'next: onboarding.py isolation-check --run-dir <run>; start only after PASS'")
        elif phase == "run":
            timeout_ms = self.plan["runtime"]["timeout_seconds"] * 1000
            lines += [f"$gate = {self.quote(self.path['gate'])}",
                      "if (-not (Test-Path -LiteralPath $gate)) { throw 'onboarding: isolation-check has not passed;"
                      " refusing to start' }",
                      "$expected = (Get-Content -LiteralPath $gate -Raw).Trim()",
                      f"$actual = (& docker inspect --format '{{{{.Id}}}} {{{{.State.Status}}}}' {self.quote(names['runner'])})",
                      "if ($LASTEXITCODE -ne 0 -or $actual -ne \"$expected created\") { throw 'onboarding: runner"
                      " changed since the check; refusing to start' }",
                      "$process = Start-Process -FilePath 'docker' -ArgumentList @('start', '-a', $expected)"
                      f" -NoNewWindow -PassThru -RedirectStandardOutput {self.quote(self.path['probe'])}",
                      "$null = $process.Handle",
                      f"if (-not $process.WaitForExit({timeout_ms})) {{ & docker kill $expected | Out-Null;"
                      " throw 'onboarding: probe timed out' }",
                      "$process.WaitForExit()",
                      "Write-Output \"onboarding: probe exit status $($process.ExitCode)\"",
                      "exit $process.ExitCode"]
        else:
            lines += [self.command(step, tolerant=True) for step in self.plan["steps"] if step["phase"] == "cleanup"]
        return "\n".join(lines) + "\n"


def _file_key(relative: str) -> str:
    """Map a run-relative output file back to its key in ``FILES``."""
    return next(key for key, value in FILES.items() if value == relative)


# --- check -----------------------------------------------------------------------------------------

class Conditions:
    """Ordered list of condition results; each is PASS, FAIL or NOT_VERIFIED with a code."""

    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, name: str, group: str, status: str, code: str | None = None) -> None:
        item = {"id": name, "group": group, "status": status}
        if code:
            item["code"] = code
        self.items.append(item)

    def expect(self, name: str, group: str, value: object, ok, code: str) -> None:
        """PASS when ``ok(value)``; FAIL with ``code`` otherwise; NOT_VERIFIED when missing."""
        if value is MISSING:
            self.add(name, group, "NOT_VERIFIED", "field-missing")
        else:
            self.add(name, group, "PASS" if ok(value) else "FAIL", None if ok(value) else code)


def dig(document: object, path: str) -> object:
    """Return a nested field (``A.B.C``) or ``MISSING``; JSON null stays ``None``."""
    for part in path.split("."):
        if not isinstance(document, dict) or part not in document:
            return MISSING
        document = document[part]
    return document


def single(document: object, what: str) -> dict:
    """Accept ``docker inspect`` output (a one-element list) or a bare object."""
    if isinstance(document, list):
        if len(document) != 1:
            raise ValueError(f"{what}: expected exactly one object")
        document = document[0]
    if not isinstance(document, dict):
        raise ValueError(f"{what}: expected a JSON object")
    return document


def _empty(value: object) -> bool:
    return value is None or value == [] or value == {} or value == ""


def env_facts(container_env: object, image_env: object, runtime: dict) -> dict:
    """Classify container environment entries without keeping any value.

    Business rule: a name must be on the allowlist or come from the image; a
        value must equal the plan's literal (planned names) or the image's own
        value. Values are compared here and then discarded (plan P10-12).
    Returns: ``names`` and, when determinable, ``outside`` (names not allowed),
        ``changed`` (names whose value differs from plan/image) and ``unknown``
        (names that cannot be judged without the image inspect).
    """
    if not isinstance(container_env, list):
        return {"names": [], "missing": True}
    image = None
    if isinstance(image_env, list):
        image = dict(entry.partition("=")[::2] for entry in image_env if isinstance(entry, str))
    planned, allow = runtime["env"], set(runtime["env_allowlist"])
    names, outside, changed, unknown = [], [], [], []
    for entry in container_env:
        name, _, value = str(entry).partition("=")
        names.append(name)
        if name in planned:
            if value != planned[name]:
                changed.append(name)
        elif image is None:
            # Bez `docker image inspect` nie wiadomo, czy nazwa i wartość pochodzą z obrazu.
            unknown.append(name)
        elif name in image:
            if value != image[name]:
                changed.append(name)
        elif name in allow:
            # Nazwa dozwolona, ale plan jej nie ustawia, a obraz jej nie ma — spoza planu.
            changed.append(name)
        else:
            outside.append(name)
    return {"names": sorted(names), "outside": sorted(outside), "changed": sorted(changed), "unknown": sorted(unknown)}


def _socket_path(path: object) -> bool:
    """Tell whether a host/container path is, or contains, a container-engine socket."""
    if not isinstance(path, str) or not path:
        return False
    lowered = path.replace("\\", "/").lower()
    if "/./pipe/" in lowered or any(name in lowered for name in SOCKET_NAMES):
        return True
    pure = PurePosixPath(lowered.rstrip("/") or "/")
    return str(pure) in SOCKET_PARENTS or bool(re.fullmatch(r"/(var/)?run/user/\d+(/.*)?", str(pure)))


def isolation_check(inspect: object, plan: dict, image_inspect: object = None, context: object = None,
                    version: object = None) -> tuple[list[dict], dict]:
    """Compare the created runner with the trusted plan (plan section 6.2).

    Args: inspect is ``docker inspect <runner>`` (pre-start); image_inspect is
        ``docker image inspect`` of the probe image; context is ``docker context
        inspect``; version is ``docker version --format '{{json .}}'``. Optional
        inputs that are absent make their conditions NOT_VERIFIED.
    Returns: (conditions, facts) — facts hold the container id/name/state,
        image, engine and env *names*; never env values.
    Raises: ValueError for a malformed inspect document.
    """
    container = single(inspect, "inspect")
    image = single(image_inspect, "image inspect") if image_inspect is not None else None
    runtime, names, out = plan["runtime"], plan["names"], Conditions()
    host = dig(container, "HostConfig")
    host = host if isinstance(host, dict) else {}
    get = lambda key: host.get(key, MISSING)  # noqa: E731
    limits = runtime["limits"]

    # Uprawnienia.
    out.expect("privileged", "privileges", get("Privileged"), lambda v: v is False, "privileged")
    out.expect("cap-add", "privileges", get("CapAdd"), _empty, "cap-add")
    out.expect("cap-drop", "privileges", get("CapDrop"), lambda v: isinstance(v, list) and "ALL" in v, "cap-drop-missing")
    options = get("SecurityOpt")
    opts = [str(item).replace(":", "=", 1) for item in options] if isinstance(options, list) else options
    out.expect("no-new-privileges", "privileges", opts,
               lambda v: isinstance(v, list) and any(o in ("no-new-privileges", "no-new-privileges=true") for o in v),
               "no-new-privileges-missing")
    out.expect("seccomp", "privileges", opts, lambda v: v is None or not any(o.startswith("seccomp=") for o in v),
               "seccomp-unconfined-or-custom")
    apparmor = dig(container, "AppArmorProfile")
    out.expect("apparmor", "privileges", opts,
               lambda v: (v is None or not any(o.startswith("apparmor=") for o in v)) and apparmor != "unconfined",
               "apparmor-unconfined-or-custom")
    out.expect("security-opt", "privileges", opts,
               lambda v: v is None or all(o.startswith(("no-new-privileges", "seccomp=", "apparmor=")) for o in v),
               "security-opt-unexpected")
    masked, readonly = get("MaskedPaths"), get("ReadonlyPaths")
    out.expect("system-paths", "privileges", MISSING if MISSING in (masked, readonly) else (masked, readonly),
               lambda v: all(isinstance(item, list) and item for item in v), "system-paths-unconfined")

    # Przestrzenie nazw.
    shared = lambda v: isinstance(v, str) and (v == "host" or v.startswith("container:"))  # noqa: E731
    for key, name in (("PidMode", "pid"), ("IpcMode", "ipc"), ("UTSMode", "uts"), ("UsernsMode", "userns")):
        out.expect(f"namespace-{name}", "namespaces", get(key), lambda v: not shared(v), f"{name}-shared")
    out.expect("namespace-cgroup", "namespaces", get("CgroupnsMode"), lambda v: v == "private", "cgroupns-not-private")

    # Montowania.
    out.expect("binds", "mounts", get("Binds"), _empty, "bind-mount")
    mounts, host_mounts = dig(container, "Mounts"), get("Mounts")
    every = (mounts if isinstance(mounts, list) else []) + (host_mounts if isinstance(host_mounts, list) else [])
    out.expect("mount-types", "mounts", MISSING if mounts is MISSING else every,
               lambda v: all(isinstance(m, dict) and m.get("Type") == "volume" for m in v), "non-volume-mount")
    volume_mounts = [m for m in (mounts or []) if isinstance(m, dict) and m.get("Type") == "volume"] \
        if isinstance(mounts, list) else MISSING
    out.expect("mount-volume", "mounts", volume_mounts,
               lambda v: len(v) == 1 and v[0].get("Name") == names["volume"]
               and v[0].get("Destination") == runtime["volume_target"], "foreign-or-extra-volume")
    out.expect("mount-readonly", "mounts", MISSING if mounts is MISSING else every,
               lambda v: all(m.get("RW") is False if "RW" in m else m.get("ReadOnly") is True for m in v if isinstance(m, dict)),
               "volume-writable")
    propagation = [str(m.get("Propagation") or (m.get("BindOptions") or {}).get("Propagation") or "").lower()
                   for m in every if isinstance(m, dict)]
    out.expect("propagation", "mounts", MISSING if mounts is MISSING else propagation,
               lambda v: not UNSAFE_PROPAGATION.intersection(v), "unsafe-propagation")
    out.expect("volumes-from", "mounts", get("VolumesFrom"), _empty, "volumes-from")
    binds = get("Binds") if isinstance(get("Binds"), list) else []
    paths = [part for bind in binds for part in str(bind).split(":")[:2]]
    paths += [m.get(key) for m in every if isinstance(m, dict) and m.get("Type") != "volume"
              for key in ("Source", "Target", "Destination")]
    paths += [m.get("Destination") or m.get("Target") for m in every if isinstance(m, dict)]
    tmpfs = get("Tmpfs")
    paths += list(tmpfs) if isinstance(tmpfs, dict) else []
    out.expect("engine-socket", "mounts", MISSING if mounts is MISSING else paths,
               lambda v: not any(_socket_path(p) for p in v), "engine-socket-mounted")

    # Sieć.
    network = get("NetworkMode")
    out.expect("network-none", "network", network, lambda v: v == "none",
               "network-host" if network == "host" else "network-container"
               if isinstance(network, str) and network.startswith("container:") else "network-not-none")
    networks = dig(container, "NetworkSettings.Networks")
    if isinstance(networks, dict) and set(networks) - {"none"}:
        out.add("attached-networks", "network", "FAIL", "network-attached")
    out.expect("extra-hosts", "network", get("ExtraHosts"), _empty, "extra-hosts")
    ports, publish = get("PortBindings"), get("PublishAllPorts")
    out.expect("ports", "network", MISSING if MISSING in (ports, publish) else (ports, publish),
               lambda v: _empty(v[0]) and v[1] is False, "ports-published")
    dns = [get(key) for key in ("Dns", "DnsOptions", "DnsSearch")]
    out.expect("dns", "network", MISSING if all(item is MISSING for item in dns) else dns,
               lambda v: all(item is MISSING or _empty(item) for item in v), "dns-configured")

    # Zasoby i cykl życia.
    memory = get("Memory")
    out.expect("memory", "resources", memory, lambda v: v == limits["memory_bytes"],
               "memory-unlimited" if memory == 0 else "memory-mismatch")
    swap = get("MemorySwap")
    out.expect("memory-swap", "resources", MISSING if MISSING in (memory, swap) else (memory, swap),
               lambda v: v[1] == v[0] == limits["memory_bytes"], "swap-not-equal-memory")
    out.expect("cpus", "resources", get("NanoCpus"), lambda v: v == limits["nano_cpus"], "cpus-mismatch")
    out.expect("pids", "resources", get("PidsLimit"), lambda v: v == limits["pids"], "pids-mismatch")
    out.expect("oom-kill-disable", "resources", get("OomKillDisable"), lambda v: v in (None, False), "oom-kill-disabled")
    restart = get("RestartPolicy")
    out.expect("restart", "resources", restart if not isinstance(restart, dict) else restart.get("Name", MISSING),
               lambda v: v in ("no", ""), "restart-policy")
    devices = [get(key) for key in ("Devices", "DeviceRequests", "DeviceCgroupRules")]
    out.expect("devices", "resources", MISSING if MISSING in devices else devices,
               lambda v: all(_empty(item) for item in v), "devices")
    out.expect("tmpfs", "resources", tmpfs, lambda v: v == runtime["tmpfs"], "tmpfs-mismatch")

    # Użytkownik, runtime, obraz.
    user = dig(container, "Config.User")
    root = isinstance(user, str) and (user in ("", "0", "root") or user.startswith(("0:", "root:")))
    out.expect("user", "identity", user, lambda v: v == runtime["user"], "user-root" if root else "user-mismatch")
    out.expect("runtime", "identity", get("Runtime"), lambda v: v == runtime["runtime"], "runtime-unexpected")
    reference = image_ref(runtime["probe_image"])
    out.expect("image", "identity", dig(container, "Config.Image"), lambda v: v == reference, "image-not-pinned")
    if image is None:
        out.add("image-identity", "identity", "NOT_VERIFIED", "image-inspect-missing")
    else:
        repository = runtime["probe_image"]["name"].split(":")[0]
        out.expect("image-identity", "identity",
                   MISSING if MISSING in (dig(image, "Id"), dig(container, "Image")) else image,
                   lambda v: v.get("Id") == container.get("Image")
                   and f"{repository}@{runtime['probe_image']['digest']}" in (v.get("RepoDigests") or []),
                   "image-mismatch")
    command = (dig(container, "Config.Entrypoint"), dig(container, "Config.Cmd"), dig(container, "Config.WorkingDir"))
    out.expect("command", "identity", MISSING if MISSING in command else command,
               lambda v: v == ([runtime["entrypoint"]], ["-I", runtime["probe_path"]], runtime["project_dir"]),
               "command-not-planned")
    out.expect("readonly-rootfs", "identity", get("ReadonlyRootfs"), lambda v: v is True, "rootfs-writable")
    identity = (dig(container, "Name"), dig(container, "Config.Labels"))
    out.expect("container", "identity", MISSING if MISSING in identity else identity,
               lambda v: v[0] == "/" + names["runner"] and isinstance(v[1], dict) and v[1].get(LABEL) == plan["run_id"],
               "foreign-container")

    # Zmienne środowiskowe: tylko nazwy wychodzą poza tę funkcję.
    env = env_facts(dig(container, "Config.Env"), dig(image, "Config.Env") if image else None, runtime)
    if env.get("missing"):
        out.add("env-names", "env", "NOT_VERIFIED", "field-missing")
        out.add("env-values", "env", "NOT_VERIFIED", "field-missing")
    else:
        status = "FAIL" if env["outside"] else "NOT_VERIFIED" if env["unknown"] else "PASS"
        out.add("env-names", "env", status, {"FAIL": "env-name-not-allowed",
                                             "NOT_VERIFIED": "image-inspect-missing"}.get(status))
        values = "FAIL" if env["changed"] else "NOT_VERIFIED" if env["unknown"] else "PASS"
        out.add("env-values", "env", values, {"FAIL": "env-value-not-from-plan",
                                              "NOT_VERIFIED": "image-inspect-missing"}.get(values))

    # Demon.
    endpoint = dig(single(context, "context"), "Endpoints.docker.Host") if context is not None else MISSING
    out.expect("docker-context", "daemon", endpoint, lambda v: endpoint_kind(v) == "local", "daemon-not-local")

    # Stan.
    out.expect("state", "state", dig(container, "State.Status"), lambda v: v == "created", "not-created")
    platform = dig(container, "Platform")
    out.add("platform", "state", "PASS" if platform == "linux" else "NOT_VERIFIED",
            None if platform == "linux" else "platform-not-linux")

    identifier = dig(container, "Id")
    facts = {"container": {key: value for key, value in (
        ("id", identifier if isinstance(identifier, str) and re.fullmatch(r"[0-9a-f]{64}", identifier) else None),
        ("name", dig(container, "Name")), ("state", dig(container, "State.Status")),
        ("platform", platform)) if isinstance(value, str) and value},
        "image": {"ref": reference}, "env": {key: env[key] for key in ("names", "outside", "changed", "unknown")
                                             if key in env}}
    if image is not None and isinstance(dig(image, "Id"), str):
        facts["image"]["id"] = image["Id"]
    server = dig(single(version, "version"), "Server") if version is not None else MISSING
    if isinstance(server, dict):
        facts["engine"] = {key: server[source] for key, source in (
            ("version", "Version"), ("api_version", "ApiVersion"), ("os", "Os"), ("arch", "Arch"))
            if isinstance(server.get(source), str)}
    return out.items, facts


def evaluate_probe(probe: object, plan: dict, image_inspect: object = None) -> list[dict]:
    """Judge the JSON printed by ``onboarding_probe`` inside the container.

    Returns: Conditions of group ``probe``; an unreadable document makes every
        one NOT_VERIFIED.
    """
    out, runtime = Conditions(), plan["runtime"]
    if not isinstance(probe, dict) or probe.get("schema_version") != 1 or probe.get("tool") != "onboarding_probe":
        out.add("probe", "probe", "NOT_VERIFIED", "probe-output-invalid")
        return out.items
    group = "probe"
    uid = int(runtime["user"].split(":")[0])
    out.expect("probe-uid", group, probe.get("uid", MISSING), lambda v: v == uid and v != 0, "probe-uid")
    status = probe.get("status") if isinstance(probe.get("status"), dict) else {}
    cap = status.get("cap_eff", MISSING)
    out.expect("probe-capabilities", group, cap,
               lambda v: isinstance(v, str) and re.fullmatch(r"[0-9a-fA-F]+", v) is not None and int(v, 16) == 0,
               "probe-capabilities")
    out.expect("probe-no-new-privs", group, status.get("no_new_privs", MISSING), lambda v: v == 1, "probe-no-new-privs")
    out.expect("probe-seccomp", group, status.get("seccomp", MISSING), lambda v: v == 2, "probe-seccomp")
    out.expect("probe-interfaces", group, probe.get("interfaces", MISSING),
               lambda v: isinstance(v, list) and set(v) <= {"lo"}, "probe-network-interface")
    out.expect("probe-egress", group, probe.get("egress", MISSING),
               lambda v: isinstance(v, list) and bool(v) and all(e.get("result") != "connected" for e in v),
               "probe-egress-connected")
    sockets = probe.get("sockets", MISSING)
    if isinstance(sockets, dict) and sockets.get("truncated") and not sockets.get("found"):
        out.add("probe-sockets", group, "NOT_VERIFIED", "probe-socket-scan-truncated")
    else:
        out.expect("probe-sockets", group, sockets, lambda v: isinstance(v, dict) and not v.get("found"),
                   "probe-engine-socket")
    writes = probe.get("writes") if isinstance(probe.get("writes"), dict) else {}
    for path, name in (("/", "root"), (runtime["volume_target"], "volume"), (runtime["project_dir"], "project")):
        out.expect(f"probe-write-{name}", group, writes.get(path, MISSING), lambda v: v == "denied",
                   f"probe-{name}-writable")
    tmp = writes.get("/tmp", MISSING)
    out.add("probe-write-tmp", group, "PASS" if tmp == "allowed" else "NOT_VERIFIED",
            None if tmp == "allowed" else "probe-tmp-not-writable")
    image = single(image_inspect, "image inspect") if image_inspect is not None else None
    image_names = {str(entry).partition("=")[0] for entry in (dig(image, "Config.Env") or [])} if image else None
    names = probe.get("env_names", MISSING)
    allowed = set(runtime["env_allowlist"]) | (image_names or set())
    if names is MISSING or not isinstance(names, list):
        out.add("probe-env-names", group, "NOT_VERIFIED", "field-missing")
    elif set(names) - allowed:
        out.add("probe-env-names", group, "FAIL" if image_names is not None else "NOT_VERIFIED",
                "probe-env-name-not-allowed" if image_names is not None else "image-inspect-missing")
    else:
        out.add("probe-env-names", group, "PASS")
    return out.items


def verdict(conditions: list[dict]) -> str:
    """FAIL if any condition failed, else NOT_VERIFIED if any is unverified, else PASS."""
    statuses = {item["status"] for item in conditions}
    return "FAIL" if "FAIL" in statuses else "NOT_VERIFIED" if "NOT_VERIFIED" in statuses or not statuses else "PASS"


def report(plan: dict, inspect: object, image_inspect: object = None, context: object = None,
           version: object = None, probe: object = None, sources: dict | None = None) -> dict:
    """Build the isolation report document (schema ``isolation-report``).

    Args: sources maps input names to their SHA-256 (recorded as provenance).
    Returns: Report with ``phase`` ``pre-start`` (no probe) or ``post-run``,
        ``verdict``, ``conditions``, ``counts`` and facts without env values.
    Raises: ValueError for an altered plan or malformed inspect input.
    """
    verify_plan(plan)
    if plan.get("status") != "PASS":
        raise ValueError("isolation plan did not pass; nothing to check")
    conditions, facts = isolation_check(inspect, plan, image_inspect, context, version)
    if probe is not None:
        conditions += evaluate_probe(probe, plan, image_inspect)
    counts = {status: sum(item["status"] == status for item in conditions) for status in ("PASS", "FAIL", "NOT_VERIFIED")}
    document = {"schema_version": SCHEMA_VERSION, "run_id": plan["run_id"], "plan_digest": plan["plan_digest"],
                "phase": "post-run" if probe is not None else "pre-start", "verdict": verdict(conditions),
                "counts": counts, "conditions": conditions, **facts, "inputs": dict(sorted((sources or {}).items()))}
    if probe is not None and isinstance(probe, dict):
        document["probe"] = {key: probe[key] for key in ("uid", "interfaces", "writes", "env_names", "python")
                             if key in probe}
    return document
