"""Local iOS 27 runner stages Kivy's showcase next to the startup probe."""
import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "run_ios27", ROOT / "tests/test_startup/run_ios27.py")
ios27 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ios27)


def test_find_kivy_showcase(tmp_path):
    target = tmp_path / "build/kivy/iphonesimulator-arm64/kivy-master/examples/demo/showcase"
    target.mkdir(parents=True)
    (target / "main.py").write_text("class ShowcaseApp: pass\n")
    assert ios27.find_kivy_showcase(tmp_path) == target


def test_find_kivy_showcase_missing(tmp_path):
    with pytest.raises(FileNotFoundError, match="build kivy first"):
        ios27.find_kivy_showcase(tmp_path)


def test_install_showcase_python_deps_uses_toolchain_pip3():
    calls = []
    ios27.install_showcase_python_deps(
        ["python3", "toolchain.py"], run=lambda args: calls.append(args))
    assert calls == [[
        "python3", "toolchain.py", "pip3", "install", "pygments", "docutils",
    ]]


def test_stage_showcase_uses_probe_as_main(tmp_path):
    src = tmp_path / "showcase"
    (src / "data/screens").mkdir(parents=True)
    (src / "main.py").write_text("class ShowcaseApp: pass\n")
    (src / "showcase.kv").write_text("# kv\n")
    probe = tmp_path / "probe.py"
    probe.write_text("probe\n")
    dest = tmp_path / "staged"
    ios27.stage_showcase(src, dest, probe)
    assert (dest / "main.py").read_text() == "probe\n"
    assert (dest / "showcase.py").read_text() == "class ShowcaseApp: pass\n"
    assert (dest / "showcase.kv").read_text() == "# kv\n"
    assert (dest / "data/screens").is_dir()
