"""Capture the golden ``docker inspect`` fixtures of the isolation check (P10, plan section 7).

Development tool, not a test: it needs a disposable Docker Engine (for example
``dockerd`` on a private socket in a cloud container, ``DOCKER_HOST`` pointing
at it) and the pinned images from ``templates/ai/onboarding/runtime.json``.
Every variant is the trusted runner argv with exactly one deliberate change
(``no-flags`` is a bare ``docker create``), created — never started, except the
positive runner, whose probe output and post-start inspect are also captured.

Normalisation keeps the fixtures reviewable and free of host data:
environment values are replaced by ``<redacted>`` unless they equal the plan's
literal or the image's own value; host paths of the private daemon are mapped
to their default locations; timestamps are fixed. All containers, volumes and
networks carrying the fixture label are removed afterwards.

    DOCKER_HOST=unix:///tmp/dk/docker.sock python template-core/tests/onboarding_inspect_capture.py [--daemon-root /tmp/dk]
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ai"))
import onboarding_isolation as iso  # noqa: E402

RUN_ID = "0123456789ab"
OUTPUT = Path(__file__).resolve().parent / "fixtures/onboarding/inspect"
TIMESTAMP = "2026-12-01T00:00:00Z"
FAKE_PROXY = "http://" + "fixture-user:fixture-pass" + "@proxy.invalid:3128"


def docker(*args: str, env: dict | None = None, check: bool = True) -> str:
    """Run the Docker CLI and return its standard output."""
    result = subprocess.run(["docker", *args], capture_output=True, text=True, env=env, check=False)
    if check and result.returncode != 0:
        raise RuntimeError(f"docker {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


def insert(argv: list[str], extra: list[str]) -> list[str]:
    """Insert options just before the image reference of a runner argv."""
    index = argv.index("--entrypoint")
    return argv[:index] + extra + argv[index:]


def replace(argv: list[str], option: str, value: str) -> list[str]:
    """Replace the value of an option in a runner argv."""
    copy = list(argv)
    copy[copy.index(option) + 1] = value
    return copy


def variants(base: list[str], runtime: dict, daemon_root: str, config_dir: str) -> dict[str, tuple[list[str], dict]]:
    """Map fixture name -> (argv, extra environment) for every captured variant."""
    names = iso.container_names(RUN_ID)
    probe = iso.image_ref(runtime["probe_image"])
    readonly_mount = f"type=volume,src={names['volume']},dst={runtime['volume_target']},readonly"
    return {
        "positive": (base, {}),
        "no-flags": (["docker", "create", "--name", names["runner"], "--label", f"{iso.LABEL}={RUN_ID}", probe], {}),
        "privileged": (insert(base, ["--privileged"]), {}),
        "host-namespaces": (insert(replace(replace(base, "--network", "host"), "--ipc", "host"),
                                   ["--pid", "host", "--uts", "host"]), {}),
        "bind-docker-sock": (insert(base, ["-v", f"{daemon_root}/docker.sock:/var/run/docker.sock"]), {}),
        "bind-socket-dir": (insert(base, ["-v", f"{daemon_root}:/host-run"]), {}),
        "unconfined": (insert(base, ["--security-opt", "seccomp=unconfined", "--security-opt", "apparmor=unconfined",
                                     "--security-opt", "systempaths=unconfined"]), {}),
        "cap-add-device": (insert(base, ["--cap-add", "SYS_ADMIN", "--device", "/dev/null:/dev/onboarding-null"]), {}),
        "env-name-proxy": (["docker", "--config", config_dir, *insert(base, [
            "-e", "FAKE_TOKEN", "-e", "DATABASE_URL=postgres://fixture:fixture@db.invalid/app"])[1:]],
            {"FAKE_TOKEN": "fixture-token-value"}),
        "bind-propagation-rshared": (insert(base, ["--mount", f"type=bind,src={daemon_root}/prop,dst=/prop,"
                                                   "bind-propagation=rshared"]), {}),
        "network-container": (replace(base, "--network", f"container:onb-helper-{RUN_ID}"), {}),
        "restart-userns-host": (insert(replace(base, "--restart", "always"), ["--userns", "host"]), {}),
        "internal-network": (replace(base, "--network", f"onb-internal-{RUN_ID}"), {}),
        "volume-rw": (replace(base, "--mount", readonly_mount.removesuffix(",readonly")), {}),
        "foreign-volume": (replace(base, "--mount", f"type=volume,src=onb-foreign-{RUN_ID},"
                                                    f"dst={runtime['volume_target']},readonly"), {}),
    }


def normalise(value: object, runtime: dict, image_env: dict, daemon_root: str, config_dir: str) -> object:
    """Strip host specifics and environment values from a captured document."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key in ("Created", "StartedAt", "FinishedAt") and isinstance(item, str) and not item.startswith("0001"):
                result[key] = TIMESTAMP
            elif key == "Env" and isinstance(item, list):
                result[key] = [redact(entry, runtime, image_env) for entry in item]
            else:
                result[key] = normalise(item, runtime, image_env, daemon_root, config_dir)
        return result
    if isinstance(value, list):
        return [normalise(item, runtime, image_env, daemon_root, config_dir) for item in value]
    if isinstance(value, str):
        for source, target in ((f"{daemon_root}/root", "/var/lib/docker"), (f"{daemon_root}/exec", "/run/docker"),
                               (config_dir, "/home/user/.docker"), (daemon_root, "/var/run")):
            value = value.replace(source, target)
    return value


def redact(entry: str, runtime: dict, image_env: dict) -> str:
    """Keep ``NAME=value`` only when the value is the plan's literal or the image's own."""
    name, _, value = entry.partition("=")
    if runtime["env"].get(name) == value or image_env.get(name) == value:
        return entry
    return f"{name}=<redacted>"


def save(name: str, document: object, runtime: dict, image_env: dict, daemon_root: str, config_dir: str) -> None:
    """Write one normalised fixture (sorted keys, LF)."""
    text = json.dumps(normalise(document, runtime, image_env, daemon_root, config_dir), indent=2, sort_keys=True)
    (OUTPUT / f"{name}.json").write_text(text + "\n", encoding="utf-8", newline="\n")


def cleanup() -> None:
    """Remove every container, volume and network created by this tool."""
    label = f"label={iso.LABEL}={RUN_ID}"
    for container in docker("ps", "-aq", "--filter", label).split():
        docker("rm", "-f", container, check=False)
    for volume in docker("volume", "ls", "-q", "--filter", label).split():
        docker("volume", "rm", "-f", volume, check=False)
    for network in docker("network", "ls", "-q", "--filter", label).split():
        docker("network", "rm", network, check=False)


def main() -> int:
    """Capture all fixtures into ``tests/fixtures/onboarding/inspect``."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--daemon-root", default="/tmp/dk", help="directory of the private daemon (socket inside)")
    args = parser.parse_args()
    runtime = iso.load_runtime()
    probe_ref = iso.image_ref(runtime["probe_image"])
    names, label = iso.container_names(RUN_ID), f"{iso.LABEL}={RUN_ID}"
    OUTPUT.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix="onb-capture-"))
    config_dir = str(workspace / "docker-config")
    os.makedirs(config_dir)
    Path(config_dir, "config.json").write_text(json.dumps(
        {"proxies": {"default": {"httpProxy": FAKE_PROXY, "httpsProxy": FAKE_PROXY}}}), encoding="utf-8")
    Path(args.daemon_root, "prop").mkdir(exist_ok=True)
    cleanup()
    try:
        for reference in (probe_ref, iso.image_ref(runtime["loader_image"])):
            docker("pull", "-q", reference)
        image = json.loads(docker("image", "inspect", probe_ref))
        image_env = dict(entry.partition("=")[::2] for entry in image[0]["Config"]["Env"])
        common = (runtime, image_env, args.daemon_root, config_dir)
        save("image-inspect", image, *common)
        save("version", json.loads(docker("version", "--format", "{{json .}}")), *common)
        save("context", json.loads(docker("context", "inspect")), *common)
        # Wolumen tego przebiegu: loader (nigdy nie startuje) + docker cp sondy i pustego projektu.
        stage = workspace / "stage"
        (stage / "project").mkdir(parents=True)
        (stage / "probe").mkdir()
        shutil.copyfile(iso.PROBE_SOURCE, stage / "probe" / iso.PROBE_SOURCE.name)
        for path in (stage, stage / "project", stage / "probe"):
            os.chmod(path, 0o755)
        os.chmod(stage / "probe" / iso.PROBE_SOURCE.name, 0o644)
        docker("volume", "create", "--label", label, names["volume"])
        docker("volume", "create", "--label", label, f"onb-foreign-{RUN_ID}")
        docker("network", "create", "--internal", "--label", label, f"onb-internal-{RUN_ID}")
        docker("create", "--name", f"onb-helper-{RUN_ID}", "--label", label, "--network", "none",
               iso.image_ref(runtime["loader_image"]), "sleep", "60")
        docker("create", "--name", names["loader"], "--label", label, "--pull", "never", "--network", "none",
               "--mount", f"type=volume,src={names['volume']},dst={runtime['volume_target']}",
               iso.image_ref(runtime["loader_image"]), "true")
        docker("cp", os.path.join(str(stage), "."), f"{names['loader']}:{runtime['volume_target']}")
        docker("rm", names["loader"])
        base = iso.runner_argv(RUN_ID, runtime)
        for name, (argv, extra) in variants(base, runtime, args.daemon_root, config_dir).items():
            env = {**os.environ, **extra}
            subprocess.run(argv, capture_output=True, text=True, env=env, check=True)
            save(name, json.loads(docker("inspect", names["runner"])), *common)
            if name == "positive":
                output = docker("start", "-a", names["runner"])
                save("probe-positive", json.loads(output), *common)
                save("positive-exited", json.loads(docker("inspect", names["runner"])), *common)
            docker("rm", "-f", names["runner"])
            print(f"captured {name}")
    finally:
        cleanup()
        shutil.rmtree(workspace, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
