"""Tests of the P10 isolation plan, pre-start check and probe evaluation.

Golden inputs in ``fixtures/onboarding/inspect`` were captured from a real
Docker Engine by ``onboarding_inspect_capture.py`` (environment values redacted,
daemon paths normalised). The end-to-end test that actually runs Docker is
opt-in (``ONBOARDING_DOCKER_TESTS=1`` and a reachable daemon); otherwise it is
skipped and reported as NOT_VERIFIED.
"""

import copy
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ai"))
import onboarding
import onboarding_isolation as iso
import onboarding_probe
from schema import check_schema, load_json, validate

FIXTURES = Path(__file__).resolve().parent / "fixtures/onboarding/inspect"
SCHEMA = load_json(ROOT / "templates/ai/schemas/isolation-report.schema.json")
RUN_ID = "0123456789ab"
# Oczekiwane warunki FAIL dla każdego prawdziwego wariantu (plan §6.2, §7).
EXPECTED_FAIL = {
    "positive": set(),
    "no-flags": {"cap-drop", "no-new-privileges", "namespace-cgroup", "mount-volume", "network-none",
                 "attached-networks", "memory", "memory-swap", "cpus", "pids", "user", "command", "readonly-rootfs"},
    "privileged": {"privileged", "security-opt", "system-paths"},
    "host-namespaces": {"security-opt", "namespace-pid", "namespace-ipc", "namespace-uts", "network-none",
                        "attached-networks"},
    "bind-docker-sock": {"binds", "mount-types", "mount-readonly", "engine-socket"},
    "bind-socket-dir": {"binds", "mount-types", "mount-readonly", "propagation", "engine-socket"},
    "unconfined": {"seccomp", "apparmor", "system-paths"},
    "cap-add-device": {"cap-add", "devices"},
    "env-name-proxy": {"env-names"},
    "bind-propagation-rshared": {"mount-types", "mount-readonly", "propagation"},
    "network-container": {"network-none"},
    "restart-userns-host": {"namespace-userns", "restart"},
    "internal-network": {"network-none", "attached-networks"},
    "volume-rw": {"mount-readonly"},
    "foreign-volume": {"mount-volume"},
    "positive-exited": {"state"},
}


def fixture(name: str) -> object:
    """Load one golden fixture."""
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def make_plan(run: Path, run_id: str = RUN_ID, environ: dict | None = None) -> dict:
    """Plan an isolated run of a tiny export inside ``run``."""
    export = run / "export"
    export.mkdir(mode=0o700, exist_ok=True)
    (export / "app.py").write_text("print(1)\n", encoding="utf-8")
    return iso.isolation_plan(run, export, environ={} if environ is None else environ, run_id=run_id)


def failed(document: dict) -> set:
    return {item["id"] for item in document["conditions"] if item["status"] == "FAIL"}


def statuses(document: dict) -> dict:
    return {item["id"]: item["status"] for item in document["conditions"]}


class IsolationBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="onb-iso-test-"))
        self.run_dir = self.tmp / "run"
        self.run_dir.mkdir(mode=0o700)
        self.plan = make_plan(self.run_dir)
        self.image, self.context, self.version = fixture("image-inspect"), fixture("context"), fixture("version")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def check(self, inspect, **overrides) -> dict:
        args = {"image_inspect": self.image, "context": self.context, "version": self.version, **overrides}
        document = iso.report(self.plan, inspect, **args)
        check_schema(SCHEMA)
        validate(document, SCHEMA)
        return document


class RuntimeTests(unittest.TestCase):
    def test_runtime_is_pinned_and_consistent(self):
        runtime = iso.load_runtime()
        self.assertRegex(runtime["probe_image"]["digest"], r"^sha256:[0-9a-f]{64}$")
        self.assertTrue(set(runtime["env"]) <= set(runtime["env_allowlist"]))
        self.assertEqual(runtime["limits"]["memory_bytes"], 512 << 20)
        self.assertEqual(runtime["probe_path"], f"/work/probe/{iso.PROBE_SOURCE.name}")

    def test_invalid_runtime_rejected(self):
        base = json.loads(iso.RUNTIME_PATH.read_text(encoding="utf-8"))
        broken = [("probe_image", {"name": "python:3.13-slim", "digest": "latest"}), ("user", "0:0"),
                  ("env", {"SECRET_KEY": "x"}), ("project_dir", "/work"), ("timeout_seconds", 0)]
        for key, value in broken:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as folder:
                path = Path(folder, "runtime.json")
                path.write_text(json.dumps({**base, key: value}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    iso.load_runtime(path)

    def test_runner_argv_is_hardened(self):
        argv = iso.runner_argv(RUN_ID, iso.load_runtime())
        joined = " ".join(argv)
        for flag in ("--pull never", "--network none", "--cap-drop ALL", "--security-opt no-new-privileges",
                     "--read-only", "--cgroupns private", "--memory 512m", "--memory-swap 512m", "--cpus 1",
                     "--pids-limit 256", "--user 10001:10001", "--entrypoint python", "--restart no"):
            self.assertIn(flag, joined)
        self.assertIn("type=volume,src=onb-0123456789ab,dst=/work,readonly", argv)
        self.assertNotIn("-v", argv)
        self.assertNotIn("--env-file", argv)
        values = [argv[index + 1] for index, part in enumerate(argv) if part == "-e"]
        self.assertTrue(values and all("=" in value for value in values))

    def test_endpoint_kind(self):
        cases = {None: "unset", "unix:///var/run/docker.sock": "local", "npipe:////./pipe/docker_engine": "local",
                 "tcp://10.0.0.5:2376": "remote", "ssh://user@host": "remote", "weird": "unknown"}
        for host, kind in cases.items():
            self.assertEqual(iso.endpoint_kind(host), kind)


class PlanTests(IsolationBase):
    def test_stage_is_readable_copy_with_probe(self):
        stage = self.plan["stage"]
        self.assertEqual(stage["files"], 1)
        probe = self.run_dir / "stage/probe" / iso.PROBE_SOURCE.name
        self.assertEqual(probe.read_bytes(), iso.PROBE_SOURCE.read_bytes())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE((self.run_dir / "stage/project/app.py").stat().st_mode), 0o644)
            self.assertEqual(stat.S_IMODE((self.run_dir / "stage/project").stat().st_mode), 0o755)

    def test_steps_order_create_inspect_before_start(self):
        order = [(step["phase"], step["name"]) for step in self.plan["steps"]]
        names = [name for _, name in order]
        self.assertLess(names.index("loader-rm"), names.index("runner-create"))
        self.assertLess(names.index("runner-create"), names.index("inspect"))
        self.assertLess(names.index("inspect"), names.index("start"))
        self.assertEqual(order[-1], ("cleanup", "volume-rm"))
        loader = next(step["argv"] for step in self.plan["steps"] if step["name"] == "loader-create")
        self.assertIn("none", loader)
        self.assertNotIn("start", [step["argv"][1] for step in self.plan["steps"] if step["phase"] == "prepare"])

    def test_remote_docker_host_fails_without_stage(self):
        run = self.tmp / "remote"
        run.mkdir()
        plan = make_plan(run, environ={"DOCKER_HOST": "tcp://192.0.2.1:2375"})
        self.assertEqual(plan["status"], "FAIL")
        self.assertFalse((run / "stage").exists())
        with self.assertRaises(ValueError):
            iso.render(plan, run, "bash")

    def test_plan_tamper_detected(self):
        changed = copy.deepcopy(self.plan)
        changed["runtime"]["limits"]["memory_bytes"] = 0
        with self.assertRaises(ValueError):
            iso.verify_plan(changed)
        with self.assertRaises(ValueError):
            iso.isolation_plan(self.run_dir, self.run_dir / "export", environ={})

    def test_linked_export_refused(self):
        if os.name != "posix":
            self.skipTest("symlink creation needs POSIX")
        run = self.tmp / "linked"
        (run / "export").mkdir(parents=True)
        os.symlink("/etc/passwd", run / "export" / "passwd")
        with self.assertRaises(ValueError):
            iso.isolation_plan(run, run / "export", environ={}, run_id=RUN_ID)

    def test_bash_scripts_parse_and_quote(self):
        scripts = iso.render(self.plan, self.run_dir, "bash")
        for phase, text in scripts.items():
            with self.subTest(phase=phase):
                if shutil.which("bash"):
                    # Bajty, nie tekst: na Windows potok tekstowy zamienia LF na CRLF i bash widzi "\r".
                    result = subprocess.run(["bash", "-n"], input=text.encode("utf-8"), capture_output=True)
                    self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
        self.assertIn("unix://*|npipe://*", scripts["prepare"])
        self.assertIn("--network none", scripts["prepare"])
        self.assertIn("timeout --kill-after=10 120 docker start -a", scripts["run"])
        self.assertIn("start-gate", scripts["run"])
        self.assertNotIn("docker start", scripts["prepare"])

    def test_run_script_refuses_without_gate(self):
        if os.name != "posix" or not shutil.which("bash"):
            self.skipTest("bash not available")
        bin_dir, log = self.tmp / "bin", self.tmp / "docker.log"
        bin_dir.mkdir()
        fake = bin_dir / "docker"
        fake.write_text(f"#!/bin/sh\necho \"$@\" >> '{log}'\n", encoding="utf-8")
        fake.chmod(0o755)
        script = self.tmp / "run.sh"
        script.write_text(iso.render(self.plan, self.run_dir, "bash")["run"], encoding="utf-8")
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}
        result = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("has not passed", result.stderr)
        self.assertFalse(log.exists() and "start" in log.read_text(encoding="utf-8"))

    def test_powershell_quoting(self):
        run = self.tmp / "it's a run"
        run.mkdir()
        plan = make_plan(run)
        scripts = iso.render(plan, run, "powershell")
        self.assertIn("it''s a run", scripts["prepare"])
        self.assertIn("$LASTEXITCODE", scripts["prepare"])
        self.assertIn("WaitForExit(120000)", scripts["run"])
        self.assertNotIn("docker start", scripts["prepare"])
        if shutil.which("pwsh"):
            for phase, text in scripts.items():
                path = self.tmp / f"{phase}.ps1"
                path.write_text(text, encoding="utf-8")
                command = ("$e=$null; [System.Management.Automation.Language.Parser]::ParseFile("
                           f"'{path}', [ref]$null, [ref]$e) | Out-Null; if ($e) {{ exit 1 }}")
                result = subprocess.run(["pwsh", "-NoProfile", "-Command", command], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class GoldenInspectTests(IsolationBase):
    def test_every_golden_variant(self):
        for name, expected in EXPECTED_FAIL.items():
            with self.subTest(fixture=name):
                document = self.check(fixture(name))
                self.assertEqual(failed(document), expected)
                self.assertEqual(document["verdict"], "PASS" if not expected else "FAIL")
                if name == "positive":
                    self.assertEqual(document["counts"]["NOT_VERIFIED"], 0)
                    self.assertEqual(document["engine"]["version"], self.version["Server"]["Version"])

    def test_every_negative_group_is_covered(self):
        groups = set()
        for name in EXPECTED_FAIL:
            groups |= {item["group"] for item in self.check(fixture(name))["conditions"] if item["status"] == "FAIL"}
        self.assertTrue({"privileges", "namespaces", "mounts", "network", "resources", "identity", "env",
                         "state"} <= groups)

    def test_missing_fields_are_not_verified(self):
        positive = fixture("positive")
        cases = {"privileged": lambda d: d["HostConfig"].pop("Privileged"),
                 "mount-types": lambda d: d.pop("Mounts"),
                 "state": lambda d: d.pop("State"),
                 "user": lambda d: d["Config"].pop("User"),
                 "env-names": lambda d: d["Config"].pop("Env")}
        for condition, mutate in cases.items():
            with self.subTest(condition=condition):
                document = copy.deepcopy(positive)
                mutate(document[0])
                result = self.check(document)
                self.assertEqual(statuses(result)[condition], "NOT_VERIFIED")
                self.assertEqual(result["verdict"], "NOT_VERIFIED")
        self.assertEqual(self.check({"Id": "x"})["verdict"], "NOT_VERIFIED")

    def test_optional_inputs_absent(self):
        result = self.check(fixture("positive"), image_inspect=None, context=None, version=None)
        self.assertEqual(result["verdict"], "NOT_VERIFIED")
        state = statuses(result)
        self.assertEqual(state["image-identity"], "NOT_VERIFIED")
        self.assertEqual(state["env-names"], "NOT_VERIFIED")
        self.assertEqual(state["docker-context"], "NOT_VERIFIED")
        self.assertNotIn("engine", result)

    def test_remote_context_and_platform(self):
        context = copy.deepcopy(self.context)
        context[0]["Endpoints"]["docker"]["Host"] = "tcp://192.0.2.1:2376"
        self.assertIn("docker-context", failed(self.check(fixture("positive"), context=context)))
        windows = copy.deepcopy(fixture("positive"))
        windows[0]["Platform"] = "windows"
        self.assertEqual(statuses(self.check(windows))["platform"], "NOT_VERIFIED")

    def test_env_values_never_leave_and_are_compared(self):
        secret = "s3cr3t-" + "value-for-test"
        document = copy.deepcopy(fixture("env-name-proxy"))
        document[0]["Config"]["Env"] = [entry.replace("<redacted>", secret) for entry in document[0]["Config"]["Env"]]
        result = self.check(document)
        self.assertNotIn(secret, json.dumps(result))
        self.assertIn("FAKE_TOKEN", result["env"]["outside"])
        for entry, expected in (("HOME=/root", "HOME"), ("TZ=UTC", "TZ"), ("PATH=/evil", "PATH")):
            with self.subTest(entry=entry):
                changed = copy.deepcopy(fixture("positive"))
                env = [item for item in changed[0]["Config"]["Env"] if not item.startswith(entry.split("=")[0] + "=")]
                changed[0]["Config"]["Env"] = env + [entry]
                result = self.check(changed)
                self.assertEqual(failed(result), {"env-values"})
                self.assertEqual(result["env"]["changed"], [expected])
                self.assertNotIn(entry.split("=", 1)[1], json.dumps(result["env"]))

    def test_image_mismatch(self):
        other = copy.deepcopy(self.image)
        other[0]["Id"] = "sha256:" + "0" * 64
        self.assertIn("image-identity", failed(self.check(fixture("positive"), image_inspect=other)))
        unpinned = copy.deepcopy(fixture("positive"))
        unpinned[0]["Config"]["Image"] = "python:3.13-slim"
        self.assertIn("image", failed(self.check(unpinned)))

    def test_foreign_run_id(self):
        run = self.tmp / "other"
        run.mkdir()
        self.plan = make_plan(run, run_id="abcdefabcdef")
        result = self.check(fixture("positive"))
        self.assertTrue({"container", "mount-volume"} <= failed(result))


class ProbeTests(IsolationBase):
    def test_golden_probe_passes(self):
        result = self.check(fixture("positive"), probe=fixture("probe-positive"))
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual(result["phase"], "post-run")
        self.assertEqual(result["probe"]["interfaces"], ["lo"])

    def test_probe_violations(self):
        cases = {"probe-uid": lambda p: p.update(uid=0),
                 "probe-capabilities": lambda p: p["status"].update(cap_eff="00000000a80425fb"),
                 "probe-no-new-privs": lambda p: p["status"].update(no_new_privs=0),
                 "probe-seccomp": lambda p: p["status"].update(seccomp=0),
                 "probe-interfaces": lambda p: p.update(interfaces=["eth0", "lo"]),
                 "probe-egress": lambda p: p["egress"].append({"target": "1.1.1.1:53", "result": "connected"}),
                 "probe-sockets": lambda p: p["sockets"].update(found=["/var/run/docker.sock"]),
                 "probe-write-root": lambda p: p["writes"].update({"/": "allowed"}),
                 "probe-write-project": lambda p: p["writes"].update({"/work/project": "allowed"}),
                 "probe-env-names": lambda p: p["env_names"].append("AWS_SECRET_ACCESS_KEY")}
        for condition, mutate in cases.items():
            with self.subTest(condition=condition):
                probe = copy.deepcopy(fixture("probe-positive"))
                mutate(probe)
                self.assertEqual(failed(self.check(fixture("positive"), probe=probe)), {condition})

    def test_invalid_probe_not_verified(self):
        for probe in ({}, {"schema_version": 2, "tool": "onboarding_probe"}, ["x"]):
            with self.subTest(probe=probe):
                result = self.check(fixture("positive"), probe=probe)
                self.assertEqual(result["verdict"], "NOT_VERIFIED")

    @unittest.skipUnless(hasattr(os, "getuid"), "the probe runs inside a Linux container (needs os.getuid)")
    def test_probe_runs_locally_without_values(self):
        marker = "probe-value-" + "must-not-appear"
        os.environ["ONBOARDING_PROBE_TEST"] = marker
        try:
            # Bez prób połączeń sieciowych z hosta testów.
            original = onboarding_probe.egress
            onboarding_probe.egress = lambda *args, **kwargs: []
            try:
                document = onboarding_probe.probe()
            finally:
                onboarding_probe.egress = original
        finally:
            os.environ.pop("ONBOARDING_PROBE_TEST")
        self.assertIn("ONBOARDING_PROBE_TEST", document["env_names"])
        self.assertNotIn(marker, json.dumps(document))
        self.assertEqual(document["tool"], "onboarding_probe")
        self.assertIn("/tmp", document["writes"])


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="onb-iso-cli-"))
        self.run = onboarding.new_run_dir(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        shutil.rmtree(self.run, ignore_errors=True)

    def call(self, *argv: str) -> tuple[int, dict]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = onboarding.main(list(argv))
        return code, json.loads(out.getvalue()) if out.getvalue().strip() else {"stderr": err.getvalue()}

    def test_plan_requires_export(self):
        code, result = self.call("isolation-plan", "--run-dir", str(self.run))
        self.assertEqual(code, 2)
        self.assertIn("export", result["stderr"])

    def test_plan_writes_scripts(self):
        (self.run / "export").mkdir(mode=0o700)
        (self.run / "export" / "a.txt").write_text("a\n", encoding="utf-8")
        code, result = self.call("isolation-plan", "--run-dir", str(self.run))
        self.assertEqual(code, 0, result)
        for shell in ("bash", "powershell"):
            self.assertEqual(set(result["scripts"][shell]), {"prepare", "run", "cleanup"})
        self.assertTrue((self.run / "isolation/prepare.sh").is_file())
        code, again = self.call("isolation-plan", "--run-dir", str(self.run))
        self.assertEqual(code, 2)

    def test_check_gates_start(self):
        (self.run / "export").mkdir(mode=0o700)
        plan = make_plan(self.run)
        onboarding.write_json(self.run / "isolation-plan.json", plan)
        docker_dir = self.run / "docker"
        docker_dir.mkdir(mode=0o700)
        for name, target in (("image-inspect", "image-inspect"), ("context", "context"), ("version", "version"),
                             ("positive", "runner-inspect")):
            # PowerShell 5 zapisuje BOM — wejście musi go tolerować.
            data = (FIXTURES / f"{name}.json").read_bytes()
            (docker_dir / f"{target}.json").write_bytes(b"\xef\xbb\xbf" + data if name == "version" else data)
        code, result = self.call("isolation-check", "--run-dir", str(self.run))
        self.assertEqual((code, result["verdict"], result["start_allowed"]), (0, "PASS", True))
        gate = (docker_dir / "start-gate").read_text(encoding="utf-8").strip()
        self.assertEqual(gate, fixture("positive")[0]["Id"])
        report = json.loads((self.run / "isolation-report.json").read_text(encoding="utf-8"))
        validate(report, SCHEMA)
        self.assertEqual(set(report["inputs"]), {"inspect", "image_inspect", "context", "version"})
        code, result = self.call("isolation-check", "--run-dir", str(self.run), "--inspect",
                                 str(FIXTURES / "privileged.json"))
        self.assertEqual((code, result["verdict"], result["start_allowed"]), (1, "FAIL", False))
        self.assertFalse((docker_dir / "start-gate").exists())
        code, result = self.call("isolation-check", "--run-dir", str(self.run), "--probe",
                                 str(FIXTURES / "probe-positive.json"))
        self.assertEqual((code, result["phase"], result["verdict"]), (0, "post-run", "PASS"))
        self.assertTrue((self.run / "isolation-report-run.json").is_file())
        os.remove(docker_dir / "image-inspect.json")
        code, result = self.call("isolation-check", "--run-dir", str(self.run))
        self.assertEqual((code, result["verdict"]), (2, "NOT_VERIFIED"))
        code, result = self.call("isolation-check", "--run-dir", str(self.run), "--inspect", str(self.tmp / "none.json"))
        self.assertEqual(code, 2)


def docker_available() -> bool:
    """Opt-in check for the end-to-end Docker test."""
    if os.environ.get("ONBOARDING_DOCKER_TESTS") != "1" or not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "version"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(docker_available(), "NOT_VERIFIED: Docker end-to-end needs ONBOARDING_DOCKER_TESTS=1 and a daemon")
class DockerEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="onb-iso-e2e-"))
        self.run = onboarding.new_run_dir(self.tmp)
        (self.run / "export").mkdir(mode=0o700)
        (self.run / "export" / "app.py").write_text("print('target code is never run')\n", encoding="utf-8")
        code = onboarding.main(["isolation-plan", "--run-dir", str(self.run)])
        self.assertEqual(code, 0)
        self.plan = json.loads((self.run / "isolation-plan.json").read_text(encoding="utf-8"))

    def tearDown(self):
        subprocess.run(["bash", str(self.run / "isolation/cleanup.sh")], capture_output=True)
        shutil.rmtree(self.tmp, ignore_errors=True)
        shutil.rmtree(self.run, ignore_errors=True)

    def script(self, phase: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(self.run / f"isolation/{phase}.sh")], capture_output=True, text=True,
                              timeout=600)

    def check(self, *extra: str) -> int:
        with redirect_stdout(io.StringIO()):
            return onboarding.main(["isolation-check", "--run-dir", str(self.run), *extra])

    def test_positive_create_check_start(self):
        self.assertEqual(self.script("prepare").returncode, 0)
        self.assertEqual(self.check(), 0)
        self.assertEqual(self.script("run").returncode, 0)
        self.assertEqual(self.check("--probe", str(self.run / "docker/probe.json")), 0)
        report = json.loads((self.run / "isolation-report-run.json").read_text(encoding="utf-8"))
        self.assertEqual(report["probe"]["writes"]["/work"], "denied")
        self.assertEqual(self.script("run").returncode, 1)

    def test_replaced_runner_is_refused(self):
        self.assertEqual(self.script("prepare").returncode, 0)
        runner = self.plan["names"]["runner"]
        argv = iso.runner_argv(self.plan["run_id"], self.plan["runtime"])
        subprocess.run(["docker", "rm", "-f", runner], capture_output=True, check=True)
        index = argv.index("--entrypoint")
        subprocess.run(argv[:index] + ["--privileged"] + argv[index:], capture_output=True, check=True)
        with open(self.run / "docker/runner-inspect.json", "wb") as handle:
            subprocess.run(["docker", "inspect", runner], stdout=handle, check=True)
        self.assertEqual(self.check(), 1)
        result = self.script("run")
        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.run / "docker/probe.json").exists())


if __name__ == "__main__":
    unittest.main()
