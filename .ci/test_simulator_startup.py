#!/usr/bin/env python3
"""Build a Release simulator app and require two fresh event-loop completions."""
import argparse
import json
import math
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid


ROOT = Path(__file__).resolve().parents[1]
CASES = {"ordinary": [], "native-option": ["-NSDocumentRevisionsDebugMode", "YES"]}
HEARTBEAT_SECONDS = 5
FATAL_LAUNCH_MARKERS = (
    "UIScene life cycle is required",
    "Application failed to launch",
)


def log(message):
    print(message, flush=True)


class Status:
    """Worker updates the current step; the main thread prints it on a heartbeat."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._started = clock()
        self._step = "starting"
        self._step_at = self._started

    def set(self, step):
        now = self._clock()
        with self._lock:
            if step == self._step:
                return
            self._step = step
            self._step_at = now
        log("status: {}".format(step))

    def line(self):
        now = self._clock()
        with self._lock:
            step = self._step
            elapsed = now - self._step_at
            total = now - self._started
        return "[{:.0f}s] still {} ({:.0f}s this step)".format(total, step, elapsed)


def report_until_done(thread, status, interval=HEARTBEAT_SECONDS, join=None, log_line=None):
    join = thread.join if join is None else join
    log_line = log if log_line is None else log_line
    while thread.is_alive():
        log_line(status.line())
        join(interval)
    log_line(status.line())


class LineWatch:
    """Shared across console/unified tees so wait_for_result can abort immediately."""

    def __init__(self):
        self._lock = threading.Lock()
        self._fatal = None
        self._exited = False
        self._returncode = None

    def observe(self, line):
        if not isinstance(line, str):
            return
        recorded = None
        with self._lock:
            if self._fatal is None:
                for marker in FATAL_LAUNCH_MARKERS:
                    if marker in line:
                        self._fatal = line.strip()
                        recorded = self._fatal
                        break
        if recorded:
            log("fatal launch error: {}".format(recorded))

    def mark_exited(self, returncode):
        with self._lock:
            self._exited = True
            self._returncode = returncode

    def fatal(self):
        with self._lock:
            return self._fatal

    def exited(self):
        with self._lock:
            return self._exited

    def returncode(self):
        with self._lock:
            return self._returncode


class SmokeError(RuntimeError):
    pass


def require(condition, reason):
    if not condition:
        raise SmokeError(reason)


def toolchain_command():
    found = shutil.which("toolchain")
    if found:
        return [found]
    script = ROOT / "toolchain.py"
    require(script.is_file(),
            "toolchain is not on PATH and {} is missing".format(script))
    return [sys.executable, str(script)]


def run_command(args, logfile, timeout=30, allow_failure=False):
    log("run {!r} timeout={}s log={}".format(args, timeout, logfile))
    with logfile.open("w", encoding="utf-8") as stream:
        stream.write("Command: {!r}\nTimeout: {}s\n".format(args, timeout))
        stream.flush()
        process = subprocess.Popen(args, cwd=ROOT, stdout=stream,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        try:
            process.wait(timeout=timeout)
        except BaseException as error:
            log("kill pid={} after {}: {}".format(process.pid, type(error).__name__, error))
            # xcodebuild children must not survive a timeout or interruption.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise
    log("done rc={} log={}".format(process.returncode, logfile.name))
    output = logfile.read_text(encoding="utf-8", errors="replace").split("\n", 2)[2]
    require(allow_failure or process.returncode == 0,
            "Command failed ({}); see {}".format(process.returncode, logfile))
    return process.returncode, output


def start_tee_process(command, logfile, prefix, watch=None, report_exit=False):
    """Run a command, print each line on the console, and copy it to logfile."""
    if watch is None:
        watch = LineWatch()
    log("tee {} {!r} -> {}".format(prefix, command, logfile))
    handle = logfile.open("w", encoding="utf-8")
    handle.write("Command: {!r}\n".format(command))
    handle.flush()
    try:
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=True, universal_newlines=True, bufsize=1)
    except Exception as error:
        handle.write("failed to start: {}\n".format(error))
        handle.close()
        log("{} failed to start: {}".format(prefix, error))
        watch.mark_exited(None)
        return lambda: None
    stop = threading.Event()

    def pump():
        log("{} pid={}".format(prefix, process.pid))
        try:
            for line in iter(process.stdout.readline, ""):
                text = line.rstrip("\n")
                handle.write(line)
                handle.flush()
                log("{}: {}".format(prefix, text))
                watch.observe(text)
                if stop.is_set():
                    break
        except Exception as error:
            log("{} read failed: {}".format(prefix, error))
        finally:
            if report_exit:
                watch.mark_exited(process.poll())

    thread = threading.Thread(target=pump, name=prefix)
    thread.start()

    def stop_tee():
        stop.set()
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (ProcessLookupError, OSError):
            pass
        try:
            process.wait(timeout=2)
        except Exception:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass
            process.wait()
        thread.join(timeout=2)
        handle.close()
        size = logfile.stat().st_size if logfile.exists() else 0
        log("{} stopped ({} bytes in {})".format(prefix, size, logfile.name))

    return stop_tee


def launch_app_on_console(udid, bundle, trailing_args, logfile, watch=None):
    """Block in simctl --console and print the app's terminal output live."""
    command = ["xcrun", "simctl", "launch", "--console", udid, bundle]
    command.extend(trailing_args)
    return start_tee_process(
        command, logfile, "console", watch=watch, report_exit=True)


def start_app_log_stream(udid, process_name, case_dir, command=None, follow_stdio=True,
                         watch=None):
    """Mirror simulator unified logs (and leftover stdio files) to the console."""
    predicate = (
        'processImagePath CONTAINS "{0}" OR process CONTAINS "{0}"'.format(
            process_name))
    if command is None:
        command = [
            "xcrun", "simctl", "spawn", udid, "log", "stream",
            "--level", "debug", "--style", "compact", "--predicate", predicate,
        ]
    stop_tee = start_tee_process(
        command, case_dir / "unified.log", "app", watch=watch)
    if not follow_stdio:
        return stop_tee
    stop = threading.Event()
    threads = []

    def follow(path, prefix):
        while not stop.is_set() and not path.exists():
            time.sleep(0.1)
        if not path.exists():
            return
        with path.open(encoding="utf-8", errors="replace") as stream:
            while not stop.is_set():
                line = stream.readline()
                if line:
                    log("{}: {}".format(prefix, line.rstrip("\n")))
                else:
                    time.sleep(0.1)

    for path, prefix in (
            (case_dir / "stdout.log", "app-stdout"),
            (case_dir / "stderr.log", "app-stderr")):
        thread = threading.Thread(target=follow, args=(path, prefix), name=prefix)
        threads.append(thread)
        thread.start()

    def stop_logs():
        stop.set()
        stop_tee()
        for thread in threads:
            thread.join(timeout=2)

    return stop_logs


def terminate_app(udid, bundle, logfile, timeout=60):
    code, output = run_command(["xcrun", "simctl", "terminate", udid, bundle],
                               logfile, timeout, allow_failure=True)
    require(code == 0 or (code == 3 and any(message in output.lower() for message in (
        "found nothing to terminate", "not running", "no such process",
    ))), "Unexpected simctl terminate failure; see {}: {}".format(logfile, output))


def version_tuple(value):
    require(isinstance(value, str) and re.fullmatch(r"\d+(?:\.\d+)*", value),
            "Unsupported numeric version: {!r}".format(value))
    parts = tuple(int(part) for part in value.split("."))
    return parts + (0,) * max(0, 3 - len(parts))


def select_simulator(devices, runtimes, minimum, major=None):
    compatible = [runtime for runtime in runtimes["runtimes"]
                  if runtime.get("isAvailable") and
                  runtime.get("identifier", "").startswith("com.apple.CoreSimulator.SimRuntime.iOS-") and
                  version_tuple(runtime["version"]) >= version_tuple(minimum)]
    if major is not None:
        compatible = [runtime for runtime in compatible
                      if version_tuple(runtime["version"])[0] == major]
    for runtime in sorted(compatible, key=lambda item: version_tuple(item["version"]), reverse=True):
        for device in devices["devices"].get(runtime["identifier"], []):
            iphone = ".iPhone-" in device.get("deviceTypeIdentifier", "")
            if device.get("isAvailable") and iphone:
                return dict(device, runtime_version=runtime["version"],
                            runtime_identifier=runtime["identifier"])
    if major is None:
        raise SmokeError("No compatible available iPhone at or above iOS {}; see inventories".format(minimum))
    raise SmokeError("No compatible available iPhone on iOS {}.x at or above {}; see inventories".format(
        major, minimum))


def atomic_json(filename, value):
    temporary = filename.with_suffix(filename.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    temporary.replace(filename)


def collect_simulator_diagnostics(diagnostics, status=None):
    if status is not None:
        status.set("collecting simulator diagnostics")
    directory = diagnostics / "simulator-failure"
    directory.mkdir()
    commands = [
        ("processes.log", ["ps", "-axo", "pid,ppid,state,etime,command"]),
        ("coresimulator.log", ["/usr/bin/log", "show", "--last", "10m", "--style", "compact",
                               "--predicate", 'process == "CoreSimulatorService" OR '
                               'subsystem BEGINSWITH "com.apple.CoreSimulator"']),
        ("devices.log", ["xcrun", "simctl", "list", "devices", "--json"]),
    ]
    errors = []
    for name, command in commands:
        try:
            # Even inventory queries can hang when CoreSimulator is unresponsive.
            run_command(command, directory / name, timeout=15)
        except Exception as error:
            errors.append("{}: {}".format(name, error))
    atomic_json(directory / "collection.json", {"errors": errors})


def hold_for_interaction(status, seconds, sleep=time.sleep):
    """Keep the launched app open so a person can try the UI."""
    if seconds <= 0:
        return
    status.set("hold {:.0f}s for interaction".format(seconds))
    log("App is open for {:.0f}s; try the UI, then it will close".format(seconds))
    sleep(seconds)


def wait_for_result(filename, request, timeout, diagnostics,
                    clock=time.monotonic, sleep=time.sleep, status=None, watch=None):
    end = clock() + timeout
    stage = "no-result"
    if status is not None:
        status.set("waiting for {} result ({})".format(request["case"], stage))
    while clock() < end:
        if watch is not None and watch.fatal():
            raise SmokeError("Launch aborted: {}".format(watch.fatal()))
        if filename.exists():
            try:
                result = json.loads(filename.read_text(encoding="utf-8"))
            except (ValueError, UnicodeError) as error:
                raise SmokeError("Malformed result JSON in {}: {}".format(filename, error)) from error
            require(isinstance(result, dict), "Result must be an object: {}".format(filename))
            require(isinstance(result.get("launch_id"), str) and result["launch_id"] and
                    isinstance(result.get("case"), str) and result["case"],
                    "Invalid result launch_id/case identity: {}".format(filename))
            # Only this launch can pass; an old process may still leave output.
            if result["launch_id"] == request["launch_id"]:
                require(result["case"] == request["case"], "Wrong result case")
                stage = result.get("stage")
                require(isinstance(stage, str) and stage and
                        result.get("status") in ("running", "passed", "failed"), "Invalid result stage/status")
                if result["status"] == "failed":
                    raise SmokeError("App failed at {}: {}".format(stage, result.get("error", "no traceback")))
                if result["status"] == "passed":
                    # on_start runs before the event loop and cannot prove completion.
                    require(stage == "kivy-event-loop", "Passed result has not reached kivy-event-loop")
                    require(clock() < end, "Result arrived after deadline")
                    return result
            else:
                stage = "stale-result"
            if status is not None:
                status.set("waiting for {} result ({})".format(request["case"], stage))
        elif watch is not None and watch.exited():
            raise SmokeError(
                "{}: app console exited before a result (rc={})".format(
                    request["case"], watch.returncode()))
        sleep(min(0.5, max(0, end - clock())))
    raise SmokeError("{} timed out; last stage: {}; diagnostics: {}".format(request["case"], stage, diagnostics))


def execute(args, status=None):
    if status is None:
        status = Status()
    artifacts = Path(args.artifacts).resolve()
    require(not artifacts.exists() or (artifacts.is_dir() and not any(artifacts.iterdir())),
            "Preexisting artifact outputs; use a fresh directory: {}".format(artifacts))
    diagnostics = artifacts / "diagnostics"
    diagnostics.mkdir(parents=True)
    selected = None
    bundle = None
    installed = False
    owns_boot = False
    failed = True
    case = "setup"
    try:
        architecture = platform.machine()
        atomic_json(diagnostics / "host.json", {"architecture": architecture, "configuration": "Release"})
        require(platform.system() == "Darwin" and architecture == "arm64",
                "Startup smoke requires an Apple Silicon macOS host")
        status.set("checking xcode")
        run_command(["xcode-select", "-p"], diagnostics / "xcode-select.log")
        run_command(["xcodebuild", "-version"], diagnostics / "xcode-version.log")
        run_command(["xcrun", "--sdk", "iphonesimulator", "--show-sdk-version"], diagnostics / "sdk.log")
        generated = ROOT / "startupsmoke-ios"
        require(not generated.exists(), "Preexisting startupsmoke-ios; move/remove your disposable project before rerunning")
        status.set("toolchain create")
        app_dir = Path(getattr(args, "app_dir", ROOT / "tests/test_startup"))
        run_command(toolchain_command() + ["create", "StartupSmoke", str(app_dir)], diagnostics / "create.log")
        derived = artifacts / "DerivedData"
        status.set("xcodebuild")
        run_command(["xcodebuild", "-project", str(generated / "startupsmoke.xcodeproj"),
                     "-scheme", "startupsmoke", "-configuration", "Release",
                     "-destination", "generic/platform=iOS Simulator", "-derivedDataPath", str(derived),
                     "-resultBundlePath", str(artifacts / "build.xcresult"), "build",
                     "CODE_SIGNING_ALLOWED=NO", "ARCHS=arm64"], diagnostics / "build.log", timeout=600)
        product = derived / "Build/Products/Release-iphonesimulator/startupsmoke.app"
        with (product / "Info.plist").open("rb") as stream:
            info = plistlib.load(stream)
        bundle = info["CFBundleIdentifier"]
        require(isinstance(bundle, str) and bundle, "Built product has invalid bundle identifier")
        minimum = info["MinimumOSVersion"]
        atomic_json(diagnostics / "product.json", {"bundle": bundle, "minimum": minimum})
        status.set("listing simulators")
        _, devices = run_command(["xcrun", "simctl", "list", "devices", "--json"], diagnostics / "devices.log")
        _, runtimes = run_command(["xcrun", "simctl", "list", "runtimes", "--json"], diagnostics / "runtimes.log")
        (diagnostics / "devices.json").write_text(devices, encoding="utf-8")
        (diagnostics / "runtimes.json").write_text(runtimes, encoding="utf-8")
        selected = select_simulator(
            json.loads(devices), json.loads(runtimes), minimum,
            getattr(args, "runtime_major", None))
        atomic_json(diagnostics / "selected.json", selected)
        udid = selected["udid"]
        log("selected {} iOS {} ({})".format(selected["name"], selected["runtime_version"], udid))
        if selected.get("state") != "Booted":
            owns_boot = True
            status.set("boot {}".format(udid))
            run_command(["xcrun", "simctl", "boot", udid], diagnostics / "boot.log")
        status.set("bootstatus {}".format(udid))
        run_command(["xcrun", "simctl", "bootstatus", udid, "-b"], diagnostics / "bootstatus.log", timeout=180)
        # A partial installation must also be cleaned up.
        installed = True
        status.set("install")
        run_command(["xcrun", "simctl", "install", udid, str(product)], diagnostics / "install.log", timeout=180)
        _, data_path = run_command(["xcrun", "simctl", "get_app_container", udid, bundle, "data"],
                                   diagnostics / "data-container.log")
        result_dir = Path(data_path.strip()) / "Documents/ci-smoke"
        result_dir.mkdir(parents=True, exist_ok=True)
        remaining_hold = getattr(args, "hold_seconds", 0) or 0
        for case, trailing_args in CASES.items():
            case_dir = diagnostics / case
            case_dir.mkdir()
            stop_logs = None
            stop_console = None
            watch = LineWatch()
            try:
                terminate_app(udid, bundle, case_dir / "terminate.log")
                for name in ("result.json", "result.json.tmp"):
                    path = result_dir / name
                    if path.exists():
                        path.unlink()
                request = {"launch_id": uuid.uuid4().hex, "case": case}
                atomic_json(result_dir / "request.json", request)
                atomic_json(case_dir / "request.json", request)
                status.set("streaming logs for {}".format(case))
                stop_logs = start_app_log_stream(
                    udid, product.stem, case_dir, follow_stdio=False, watch=watch)
                status.set("launch {}".format(case))
                stop_console = launch_app_on_console(
                    udid, bundle, trailing_args, case_dir / "console.log",
                    watch=watch)
                wait_for_result(result_dir / "result.json", request, args.result_timeout,
                                case_dir, status=status, watch=watch)
                hold_for_interaction(status, remaining_hold)
                remaining_hold = 0
            finally:
                if stop_console is not None:
                    stop_console()
                if stop_logs is not None:
                    stop_logs()
                for name in ("console.log", "unified.log"):
                    path = case_dir / name
                    size = path.stat().st_size if path.exists() else 0
                    log("{} {} ({} bytes)".format(case, name, size))
                if (result_dir / "result.json").exists():
                    shutil.copyfile(result_dir / "result.json", case_dir / "result.json")
            print("{} passed on {} ({})".format(case, selected["name"], udid), flush=True)
        failed = False
    except BaseException as error:
        message = "{} on {}: {}; diagnostics: {}".format(case, selected, error, diagnostics)
        log("failed: {}".format(message))
        (diagnostics / "error.txt").write_text(message + "\n", encoding="utf-8")
        raise
    finally:
        cleanup_errors = []

        def best_effort(operation):
            try:
                operation()
            except BaseException as error:
                cleanup_errors.append(str(error))

        if selected:
            udid = selected["udid"]
            if failed:
                # Capture the failing state before uninstalling or shutting down.
                # Diagnostic failures must not replace the original smoke error.
                best_effort(lambda: collect_simulator_diagnostics(diagnostics, status))
            if installed:
                status.set("cleanup terminate")
                best_effort(lambda: terminate_app(udid, bundle, diagnostics / "cleanup-terminate.log", timeout=30))
                status.set("cleanup uninstall")
                best_effort(lambda: run_command(["xcrun", "simctl", "uninstall", udid, bundle],
                                                diagnostics / "uninstall.log", timeout=30))
            if owns_boot:
                status.set("cleanup shutdown")
                best_effort(lambda: run_command(["xcrun", "simctl", "shutdown", udid],
                                                diagnostics / "shutdown.log", timeout=30))
        status.set("cleanup done")
        best_effort(lambda: atomic_json(diagnostics / "cleanup.json", {"errors": cleanup_errors}))
        if cleanup_errors:
            log("Cleanup/diagnostics errors: " + repr(cleanup_errors))
            if not failed:
                raise SmokeError("Smoke passed but cleanup failed; see {}".format(diagnostics / "cleanup.json"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result-timeout", type=float, default=60)
    parser.add_argument("--artifacts", default="build/ci-startup")
    parser.add_argument("--app-dir", default=str(ROOT / "tests/test_startup"),
                        help="Python app directory passed to toolchain create")
    parser.add_argument("--hold-seconds", type=float, default=0,
                        help="After the first passing launch, keep the app open this long")
    parser.add_argument("--runtime-major", type=int, default=None,
                        help="Require an iPhone simulator on this iOS major version (e.g. 27)")
    args = parser.parse_args()
    if not math.isfinite(args.result_timeout) or args.result_timeout <= 0:
        parser.error("result timeout must be positive finite seconds")
    if not math.isfinite(args.hold_seconds) or args.hold_seconds < 0:
        parser.error("hold seconds must be finite and >= 0")
    if args.runtime_major is not None and args.runtime_major < 1:
        parser.error("runtime major must be a positive iOS major version")
    status = Status()
    outcome = []

    def work():
        try:
            execute(args, status)
        except (Exception, KeyboardInterrupt) as error:
            log("Startup smoke failed: {}".format(error))
            outcome.append(1)
        else:
            log("Startup smoke passed")
            outcome.append(0)

    worker = threading.Thread(target=work, name="smoke-work")
    status.set("starting worker")
    worker.start()
    report_until_done(worker, status)
    return outcome[0] if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
