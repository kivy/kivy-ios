"""Simulator startup selection and false-pass protection, without Xcode."""
import fcntl
import importlib.util
import json
from pathlib import Path
import plistlib
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("simulator_startup", ROOT / ".ci/test_simulator_startup.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


def udid(number):
    return "00000000-0000-0000-0000-{:012d}".format(number)


def inventories(versions=("14.0", "17.9", "17.10", "18.5", "19.0"), unavailable=("19.0",)):
    runtimes = {"runtimes": []}
    devices = {"devices": {}}
    for index, version in enumerate(versions):
        identifier = "com.apple.CoreSimulator.SimRuntime.iOS-" + version.replace(".", "-")
        runtimes["runtimes"].append({"identifier": identifier, "version": version,
                                     "isAvailable": version not in unavailable})
        devices["devices"][identifier] = [{
            "name": "iPhone Z", "udid": udid(index), "isAvailable": True,
            "deviceTypeIdentifier": "com.apple.CoreSimulator.SimDeviceType.iPhone-16",
            "state": "Shutdown",
        }]
    return devices, runtimes


def test_selector_uses_newest_compatible_numeric_runtime():
    devices, runtimes = inventories()
    assert smoke.select_simulator(devices, runtimes, "15.0")["udid"] == udid(3)
    runtimes["runtimes"][4]["isAvailable"] = True
    assert smoke.select_simulator(devices, runtimes, "15.0")["udid"] == udid(4)
    runtimes["runtimes"][4]["isAvailable"] = False
    devices["devices"][runtimes["runtimes"][3]["identifier"]][0]["isAvailable"] = False
    assert smoke.select_simulator(devices, runtimes, "17.9")["udid"] == udid(2)


def test_selector_preserves_inventory_order_and_device_type():
    devices, runtimes = inventories()
    group = devices["devices"][runtimes["runtimes"][3]["identifier"]]
    group.append(dict(group[0], name="iPhone A", udid=udid(6)))
    assert smoke.select_simulator(devices, runtimes, "18.0")["udid"] == udid(3)
    group[0].update(name="iPhone renamed iPad", deviceTypeIdentifier="com.apple.CoreSimulator.SimDeviceType.iPad-Pro")
    assert smoke.select_simulator(devices, runtimes, "18.0")["udid"] == udid(6)
    group[1].update(name="Renamed device", deviceTypeIdentifier="com.apple.CoreSimulator.SimDeviceType.iPhone-16")
    assert smoke.select_simulator(devices, runtimes, "18.0")["udid"] == udid(6)


@pytest.mark.parametrize("excluded", ["runtime", "device", "ipad", "minimum", "empty", "non-ios", "missing-type"])
def test_selector_rejects_missing_candidates(excluded):
    devices, runtimes = inventories()
    runtime = runtimes["runtimes"][3]
    device = devices["devices"][runtime["identifier"]][0]
    minimum = "18.0"
    if excluded == "runtime":
        runtime["isAvailable"] = False
    elif excluded == "device":
        device["isAvailable"] = False
    elif excluded == "ipad":
        device.update(name="iPad Pro", deviceTypeIdentifier="com.apple.CoreSimulator.SimDeviceType.iPad-Pro")
    elif excluded == "minimum":
        minimum = "18.6"
    elif excluded == "empty":
        devices["devices"] = {}
    elif excluded == "non-ios":
        runtime["identifier"] = "com.apple.CoreSimulator.SimRuntime.tvOS-18-5"
    else:
        device.pop("deviceTypeIdentifier")
    with pytest.raises(smoke.SmokeError, match="No compatible available iPhone"):
        smoke.select_simulator(devices, runtimes, minimum)


def test_selector_pins_ios_27_even_when_newer_exists():
    devices, runtimes = inventories(("18.5", "27.0", "27.2", "28.0"), unavailable=())
    selected = smoke.select_simulator(devices, runtimes, "15.0", major=27)
    assert selected["runtime_version"] == "27.2"
    assert selected["udid"] == udid(2)
    devices["devices"][runtimes["runtimes"][2]["identifier"]][0]["isAvailable"] = False
    selected = smoke.select_simulator(devices, runtimes, "15.0", major=27)
    assert selected["runtime_version"] == "27.0"
    assert selected["udid"] == udid(1)


def test_log_prints_on_stdout(capsys):
    smoke.log("visible-on-console")
    captured = capsys.readouterr()
    assert "visible-on-console" in captured.out
    assert captured.err == ""


def test_launch_app_on_console_uses_simctl_console(tmp_path, monkeypatch):
    seen = []
    got = threading.Event()

    def capture(message):
        seen.append(message)
        if "hello-console" in message:
            got.set()

    monkeypatch.setattr(smoke, "log", capture)

    def fake_tee(command, logfile, prefix, watch=None, report_exit=False):
        assert command[:3] == ["xcrun", "simctl", "launch"]
        assert "--console" in command
        assert command[-2:] == ["-NSDocumentRevisionsDebugMode", "YES"]
        assert report_exit is True
        logfile.write_text("console-copy\n", encoding="utf-8")
        capture("console: hello-console")
        got.set()
        return lambda: None

    monkeypatch.setattr(smoke, "start_tee_process", fake_tee)
    stop = smoke.launch_app_on_console(
        "UDID", "org.kivy.startupsmoke",
        ["-NSDocumentRevisionsDebugMode", "YES"], tmp_path / "console.log")
    assert got.wait(1), seen
    stop()


def test_status_set_logs_new_step_once(monkeypatch):
    lines = []
    monkeypatch.setattr(smoke, "log", lines.append)
    status = smoke.Status(clock=lambda: 1)
    status.set("xcodebuild")
    status.set("xcodebuild")
    status.set("install")
    assert lines == ["status: xcodebuild", "status: install"]
    assert "install" in status.line()


def test_report_until_done_logs_while_worker_runs(monkeypatch):
    lines = []
    monkeypatch.setattr(smoke, "log", lines.append)
    status = smoke.Status()
    ready = threading.Event()
    finish = threading.Event()

    def work():
        status.set("waiting")
        ready.set()
        finish.wait(2)

    worker = threading.Thread(target=work)
    worker.start()
    assert ready.wait(2)
    joins = []

    def fake_join(timeout=None):
        joins.append(timeout)
        if len(joins) >= 2:
            finish.set()
        worker.join(0.05)

    smoke.report_until_done(worker, status, interval=5, join=fake_join)
    assert any("waiting" in line for line in lines)
    assert not worker.is_alive()
    assert joins[0] == 5


def test_app_log_stream_echoes_process_output(tmp_path, monkeypatch):
    seen = []
    got = threading.Event()

    def capture(message):
        seen.append(message)
        if "hello-from-app" in message:
            got.set()

    monkeypatch.setattr(smoke, "log", capture)
    command = [
        sys.executable, "-u", "-c",
        "print('hello-from-app', flush=True); import time; time.sleep(30)",
    ]
    stop = smoke.start_app_log_stream(
        "UDID", "startupsmoke", tmp_path, command=command, follow_stdio=False)
    try:
        assert got.wait(5), seen
    finally:
        stop()
    assert "hello-from-app" in (tmp_path / "unified.log").read_text()


def test_app_log_stream_follows_stdio_files(tmp_path, monkeypatch):
    got = threading.Event()

    def capture(message):
        if "from-stderr" in message:
            got.set()

    monkeypatch.setattr(smoke, "log", capture)
    command = [sys.executable, "-c", "import time; time.sleep(30)"]
    stop = smoke.start_app_log_stream(
        "UDID", "startupsmoke", tmp_path, command=command, follow_stdio=True)
    try:
        (tmp_path / "stdout.log").write_text("from-stdout\n", encoding="utf-8")
        (tmp_path / "stderr.log").write_text("from-stderr\n", encoding="utf-8")
        assert got.wait(5)
    finally:
        stop()


def test_toolchain_command_prefers_path(monkeypatch, tmp_path):
    binary = tmp_path / "toolchain"
    binary.write_text("")
    monkeypatch.setattr(smoke.shutil, "which", lambda name: str(binary) if name == "toolchain" else None)
    assert smoke.toolchain_command() == [str(binary)]


def test_toolchain_command_falls_back_to_checkout_script(monkeypatch):
    monkeypatch.setattr(smoke.shutil, "which", lambda name: None)
    assert smoke.toolchain_command() == [sys.executable, str(ROOT / "toolchain.py")]


def test_toolchain_command_requires_script_when_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(smoke.shutil, "which", lambda name: None)
    monkeypatch.setattr(smoke, "ROOT", tmp_path)
    with pytest.raises(smoke.SmokeError, match="not on PATH"):
        smoke.toolchain_command()


def test_selector_rejects_missing_ios_27():
    devices, runtimes = inventories(("18.5", "27.0", "28.0"), unavailable=("27.0",))
    with pytest.raises(smoke.SmokeError, match="iOS 27.x"):
        smoke.select_simulator(devices, runtimes, "15.0", major=27)


def test_wait_for_result_aborts_on_uiscene_log(tmp_path, valid_result):
    _, request = valid_result
    watch = smoke.LineWatch()
    watch.observe(
        "failure in ... Application failed to launch: UIScene life cycle is required"
    )
    clock = Clock()
    with pytest.raises(smoke.SmokeError, match="UIScene life cycle is required"):
        smoke.wait_for_result(
            tmp_path / "result.json", request, 60, tmp_path, clock, clock.sleep,
            watch=watch)
    assert clock.now == 0


def test_wait_for_result_aborts_when_console_exits_without_result(tmp_path, valid_result):
    _, request = valid_result
    watch = smoke.LineWatch()
    watch.mark_exited(0)
    clock = Clock()
    with pytest.raises(smoke.SmokeError, match="exited before a result"):
        smoke.wait_for_result(
            tmp_path / "result.json", request, 60, tmp_path, clock, clock.sleep,
            watch=watch)
    assert clock.now == 0


def test_wait_for_result_still_passes_if_result_beats_console_exit(
        tmp_path, valid_result):
    result, request = valid_result
    smoke.atomic_json(tmp_path / "result.json", result)
    watch = smoke.LineWatch()
    watch.mark_exited(0)
    clock = Clock()
    assert smoke.wait_for_result(
        tmp_path / "result.json", request, 60, tmp_path, clock, clock.sleep,
        watch=watch) == result
    assert clock.now == 0


@pytest.fixture
def valid_result():
    request = {"launch_id": "fresh", "case": "ordinary"}
    result = dict(request, status="passed", stage="kivy-event-loop")
    return result, request


class Clock:
    def __init__(self):
        self.now = 0

    def __call__(self):
        return self.now

    def sleep(self, delay):
        self.now += delay


@pytest.mark.parametrize("case", ["ordinary", "native-option"])
def test_current_event_loop_completion_passes(tmp_path, valid_result, case):
    result, request = valid_result
    result["case"] = request["case"] = case
    filename = tmp_path / "result.json"
    smoke.atomic_json(filename, result)
    clock = Clock()
    assert smoke.wait_for_result(filename, request, 60, tmp_path, clock, clock.sleep) == result


@pytest.mark.parametrize("kind,stage", [
    ("missing", "no-result"), ("stale", "stale-result"), ("bootstrap", "bootstrap"),
])
def test_incomplete_results_expire(tmp_path, valid_result, kind, stage):
    result, request = valid_result
    filename = tmp_path / "result.json"
    if kind == "stale":
        result["launch_id"] = "old"
    elif kind == "bootstrap":
        result.update(stage="bootstrap", status="running")
    if kind != "missing":
        smoke.atomic_json(filename, result)
    clock = Clock()
    with pytest.raises(smoke.SmokeError, match="last stage: " + stage) as error:
        smoke.wait_for_result(filename, request, 1.2, tmp_path, clock, clock.sleep)
    assert str(tmp_path) in str(error.value)
    assert request["case"] in str(error.value)
    assert clock.now == pytest.approx(1.2)


@pytest.mark.parametrize("change,reason", [
    ({"status": "failed", "error": "controlled failure"}, "App failed at kivy-event-loop: controlled failure"),
    ({"case": "wrong"}, "Wrong result case"),
    ({"launch_id": None}, "launch_id/case identity"),
    ({"launch_id": ""}, "launch_id/case identity"),
    ({"case": 1}, "launch_id/case identity"),
    ({"case": ""}, "launch_id/case identity"),
    ({"stage": "bootstrap"}, "kivy-event-loop"),
    ({"stage": "kivy-run"}, "kivy-event-loop"),
    ({"stage": None}, "stage/status"),
    ({"stage": ""}, "stage/status"),
    ({"status": "unknown"}, "stage/status"),
])
def test_current_bad_result_fails_immediately(tmp_path, valid_result, change, reason):
    result, request = valid_result
    result.update(change)
    filename = tmp_path / "result.json"
    smoke.atomic_json(filename, result)
    clock = Clock()
    with pytest.raises(smoke.SmokeError, match=reason):
        smoke.wait_for_result(filename, request, 60, tmp_path, clock, clock.sleep)
    assert clock.now == 0


@pytest.mark.parametrize("document,reason", [
    ("{bad json", "Malformed result JSON"), ("[]", "Result must be an object"),
    ('{"case": "ordinary"}', "launch_id/case identity"),
])
def test_malformed_transport_fails(tmp_path, valid_result, document, reason):
    _, request = valid_result
    filename = tmp_path / "result.json"
    filename.write_text(document, encoding="utf-8")
    clock = Clock()
    with pytest.raises(smoke.SmokeError, match=reason):
        smoke.wait_for_result(filename, request, 60, tmp_path, clock, clock.sleep)
    assert clock.now == 0


def test_hold_for_interaction_skips_nonpositive():
    slept = []
    status = smoke.Status(clock=lambda: 0)
    smoke.hold_for_interaction(status, 0, sleep=slept.append)
    smoke.hold_for_interaction(status, -1, sleep=slept.append)
    assert slept == []


def test_hold_for_interaction_sleeps_once():
    slept = []
    status = smoke.Status(clock=lambda: 0)
    smoke.hold_for_interaction(status, 120, sleep=slept.append)
    assert slept == [120]
    assert status.line().endswith("hold 120s for interaction (0s this step)")


def test_fresh_result_replaces_stale(tmp_path, valid_result):
    result, request = valid_result
    filename = tmp_path / "result.json"
    smoke.atomic_json(filename, dict(result, launch_id="old"))
    clock = Clock()

    def publish(delay):
        clock.sleep(delay)
        smoke.atomic_json(filename, result)

    assert smoke.wait_for_result(filename, request, 60, tmp_path, clock, publish) == result
    assert clock.now == 0.5


def test_command_timeout_kills_child_process(tmp_path):
    lockfile = tmp_path / "child.lock"
    ready = tmp_path / "ready"
    child = (
        "import fcntl, pathlib, time; "
        "lock = open({!r}, 'w'); fcntl.flock(lock, fcntl.LOCK_EX); "
        "pathlib.Path({!r}).touch(); time.sleep(60)"
    ).format(str(lockfile), str(ready))
    parent = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {!r}]); time.sleep(60)".format(child)
    with pytest.raises(subprocess.TimeoutExpired):
        smoke.run_command([sys.executable, "-c", parent], tmp_path / "command.log", timeout=2)
    assert ready.exists(), "Child must start before timeout to verify group cleanup"
    # The lock is released when the child exits. The runner reaps the parent,
    # but the child may not have finished exiting yet.
    deadline = time.monotonic() + 5
    with lockfile.open("r") as stream:
        while True:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)


def test_command_error_propagates_and_preserves_output(tmp_path):
    logfile = tmp_path / "command.log"
    with pytest.raises(smoke.SmokeError, match="Command failed"):
        smoke.run_command([sys.executable, "-c", "print('failure evidence'); raise SystemExit(2)"], logfile)
    assert "failure evidence" in logfile.read_text()


def test_terminate_allows_only_documented_not_running_error(tmp_path, monkeypatch):
    monkeypatch.setattr(smoke, "run_command", lambda *args, **kwargs: (3, "found nothing to terminate"))
    smoke.terminate_app("udid", "bundle", tmp_path / "terminate.log")
    monkeypatch.setattr(smoke, "run_command", lambda *args, **kwargs: (1, "simulator unavailable"))
    with pytest.raises(smoke.SmokeError, match="Unexpected simctl terminate"):
        smoke.terminate_app("udid", "bundle", tmp_path / "terminate.log")


@pytest.mark.parametrize("operation", ["install", "terminate"])
def test_simulator_timeout_captures_diagnostics_before_cleanup(tmp_path, monkeypatch, operation):
    source = tmp_path / "source"
    source.mkdir()
    (source / "toolchain.py").write_text("")
    monkeypatch.setattr(smoke, "ROOT", source)
    monkeypatch.setattr(smoke, "start_app_log_stream", lambda *args, **kwargs: lambda: None)
    monkeypatch.setattr(smoke, "launch_app_on_console", lambda *args, **kwargs: lambda: None)
    monkeypatch.setattr(smoke.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(smoke.platform, "machine", lambda: "arm64")
    devices, runtimes = inventories()
    calls = []

    def fake_command(command, logfile, timeout=30, allow_failure=False):
        calls.append((command, logfile.name, timeout))
        logfile.write_text("Command: {!r}\nTimeout: {}s\n".format(command, timeout))
        if command[0] == "xcodebuild" and "build" in command:
            derived = Path(command[command.index("-derivedDataPath") + 1])
            product = derived / "Build/Products/Release-iphonesimulator/startupsmoke.app"
            product.mkdir(parents=True)
            with (product / "Info.plist").open("wb") as stream:
                plistlib.dump({"CFBundleIdentifier": "org.kivy.startupsmoke", "MinimumOSVersion": "15.0"}, stream)
        if logfile.name == operation + ".log":
            raise subprocess.TimeoutExpired(command, timeout)
        if command[0] == "ps":
            raise subprocess.TimeoutExpired(command, timeout)
        if command[:4] == ["xcrun", "simctl", "list", "devices"]:
            return 0, json.dumps(devices)
        if command[:4] == ["xcrun", "simctl", "list", "runtimes"]:
            return 0, json.dumps(runtimes)
        if command[:3] == ["xcrun", "simctl", "get_app_container"]:
            return 0, str(tmp_path / "container")
        return 0, ""

    monkeypatch.setattr(smoke, "run_command", fake_command)
    artifacts = tmp_path / "artifacts"
    with pytest.raises(subprocess.TimeoutExpired) as error:
        smoke.execute(SimpleNamespace(artifacts=str(artifacts), result_timeout=60))
    assert error.value.cmd[2] == operation
    diagnostics = artifacts / "diagnostics"
    assert operation in (diagnostics / "error.txt").read_text()
    collection = json.loads((diagnostics / "simulator-failure/collection.json").read_text())
    assert len(collection["errors"]) == 1
    assert "processes.log" in collection["errors"][0]
    names = [name for _, name, _ in calls]
    assert names.index("coresimulator.log") < names.index("cleanup-terminate.log")
    assert names.index("cleanup-terminate.log") < names.index("uninstall.log") < names.index("shutdown.log")
    assert (diagnostics / "simulator-failure/devices.log").exists()
    assert json.loads((diagnostics / "cleanup.json").read_text()) == {"errors": []}
    limits = {name: timeout for _, name, timeout in calls}
    assert limits["install.log"] == 180
    if operation == "terminate":
        assert limits["terminate.log"] == 60
    assert limits["cleanup-terminate.log"] == limits["uninstall.log"] == limits["shutdown.log"] == 30
    assert limits["coresimulator.log"] == 15


def test_unsupported_host_retains_diagnostics_without_commands(tmp_path, monkeypatch):
    monkeypatch.setattr(smoke.platform, "system", lambda: "Linux")

    def unexpected_command(*args, **kwargs):
        pytest.fail("Unsupported host must not invoke platform commands")

    monkeypatch.setattr(smoke, "run_command", unexpected_command)
    with pytest.raises(smoke.SmokeError, match="Apple Silicon"):
        smoke.execute(SimpleNamespace(artifacts=str(tmp_path), result_timeout=60))
    diagnostics = tmp_path / "diagnostics"
    assert "Apple Silicon" in (diagnostics / "error.txt").read_text()
    assert (diagnostics / "host.json").exists()
    assert (diagnostics / "cleanup.json").exists()
