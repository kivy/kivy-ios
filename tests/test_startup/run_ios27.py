#!/usr/bin/env python3
"""Local test: package with kivy-ios and launch on an iOS 27.x simulator.

From the repository root, after `toolchain build python3 kivy`:

    python3 tests/test_startup/run_ios27.py

Packages Kivy's examples/demo/showcase, launches it, and keeps it open for
two minutes so you can try the UI before the runner closes the app.
The runner `toolchain pip3 install`s pygments and docutils into the iOS dist
so CodeInput / RstDocument work; they are not Kivy recipe depends.
"""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
SHOWCASE_GLOB = "build/kivy/*/kivy-*/examples/demo/showcase"
PROBE_MAIN = Path(__file__).resolve().parent / "main.py"
SHOWCASE_PYTHON_DEPS = ["pygments", "docutils"]


def find_kivy_showcase(root):
    matches = sorted(root.glob(SHOWCASE_GLOB))
    if not matches:
        raise FileNotFoundError(
            "Kivy showcase not found under build/kivy; build kivy first")
    return matches[0]


def stage_showcase(showcase_dir, dest, probe_main=PROBE_MAIN):
    """Copy showcase and use the startup probe as main.py."""
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(showcase_dir, dest)
    (dest / "main.py").replace(dest / "showcase.py")
    shutil.copy(probe_main, dest / "main.py")
    return dest


def _has_flag(name):
    return name in sys.argv or any(arg.startswith(name + "=") for arg in sys.argv)


def install_showcase_python_deps(toolchain_cmd, run=subprocess.check_call):
    """Install pure-python showcase extras into the iOS dist, not hostpython."""
    run(list(toolchain_cmd) + ["pip3", "install"] + SHOWCASE_PYTHON_DEPS)


if __name__ == "__main__":
    spec = importlib.util.spec_from_file_location(
        "simulator_startup", ROOT / ".ci/test_simulator_startup.py")
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)

    if "-h" in sys.argv or "--help" in sys.argv:
        sys.exit(smoke.main())
    install_showcase_python_deps(smoke.toolchain_command())
    if not _has_flag("--runtime-major"):
        sys.argv[1:1] = ["--runtime-major", "27"]
    if not _has_flag("--artifacts"):
        sys.argv[1:1] = ["--artifacts", "build/ios27-startup"]
    if not _has_flag("--hold-seconds"):
        sys.argv[1:1] = ["--hold-seconds", "120"]
    if not _has_flag("--app-dir"):
        staged = ROOT / "build" / "ios27-showcase"
        stage_showcase(find_kivy_showcase(ROOT), staged)
        sys.argv[1:1] = ["--app-dir", str(staged)]
    sys.exit(smoke.main())
