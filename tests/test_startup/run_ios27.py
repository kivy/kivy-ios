#!/usr/bin/env python3
"""Local test: package with kivy-ios and launch on an iOS 27.x simulator.

From the repository root, after `toolchain build python3 kivy`:

    python3 tests/test_startup/run_ios27.py
"""
import importlib.util
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "simulator_startup", ROOT / ".ci/test_simulator_startup.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


if __name__ == "__main__":
    if "--runtime-major" not in sys.argv:
        sys.argv[1:1] = ["--runtime-major", "27"]
    if "--artifacts" not in sys.argv:
        sys.argv[1:1] = ["--artifacts", "build/ios27-startup"]
    sys.exit(smoke.main())
