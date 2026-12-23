"""Toolchain recipe download output, without network access or Xcode."""
import io
import json
import logging
import os
import subprocess
import sys
from os.path import join
from pathlib import Path

import pytest

from kivy_ios import toolchain


URL = "https://example.com/source.zip"


def test_ios_deployment_target_defaults_to_15(monkeypatch):
    monkeypatch.delenv("IPHONEOS_DEPLOYMENT_TARGET", raising=False)
    assert toolchain.ios_deployment_target() == "15.0"


def test_ios_deployment_target_reads_apple_env(monkeypatch):
    monkeypatch.setenv("IPHONEOS_DEPLOYMENT_TARGET", "16.0")
    assert toolchain.ios_deployment_target() == "16.0"
    monkeypatch.setenv("IPHONEOS_DEPLOYMENT_TARGET", " 15.4 ")
    assert toolchain.ios_deployment_target() == "15.4"


@pytest.mark.parametrize("value", ["", "   "])
def test_ios_deployment_target_blank_env_uses_default(monkeypatch, value):
    monkeypatch.setenv("IPHONEOS_DEPLOYMENT_TARGET", value)
    assert toolchain.ios_deployment_target() == "15.0"


@pytest.mark.parametrize("value", ["ios15", "15.0.x", "15,0"])
def test_ios_deployment_target_rejects_invalid(monkeypatch, value):
    monkeypatch.setenv("IPHONEOS_DEPLOYMENT_TARGET", value)
    with pytest.raises(ValueError, match="dotted numeric version"):
        toolchain.ios_deployment_target()


def test_ios_deployment_target_accepts_major_only(monkeypatch):
    monkeypatch.setenv("IPHONEOS_DEPLOYMENT_TARGET", "11")
    assert toolchain.ios_deployment_target() == "11"


def test_xcodebuild_injects_default_deployment_target(monkeypatch):
    calls = []

    def fake_shprint(command, *args, **kwargs):
        calls.append((command, args))

    monkeypatch.setattr(toolchain, "shprint", fake_shprint)
    monkeypatch.setattr(toolchain.sh, "xcodebuild", "xcodebuild")
    monkeypatch.delenv("IPHONEOS_DEPLOYMENT_TARGET", raising=False)
    toolchain.xcodebuild("ONLY_ACTIVE_ARCH=NO", "-sdk", "iphoneos")
    assert calls == [
        ("xcodebuild", ("IPHONEOS_DEPLOYMENT_TARGET=15.0",
                        "ONLY_ACTIVE_ARCH=NO", "-sdk", "iphoneos")),
    ]


def test_xcodebuild_injects_resolved_deployment_target(monkeypatch):
    calls = []

    def fake_shprint(command, *args, **kwargs):
        calls.append((command, args))

    monkeypatch.setattr(toolchain, "shprint", fake_shprint)
    monkeypatch.setattr(toolchain.sh, "xcodebuild", "xcodebuild")
    monkeypatch.setenv("IPHONEOS_DEPLOYMENT_TARGET", "16.0")
    toolchain.xcodebuild("ONLY_ACTIVE_ARCH=NO", "-sdk", "iphoneos")
    assert calls == [
        ("xcodebuild", ("IPHONEOS_DEPLOYMENT_TARGET=16.0",
                        "ONLY_ACTIVE_ARCH=NO", "-sdk", "iphoneos")),
    ]


def test_platform_version_min_follows_deployment_target(monkeypatch):
    monkeypatch.setenv("IPHONEOS_DEPLOYMENT_TARGET", "16.0")
    ios = toolchain.iPhoneOSPlatform(None)
    simulator = toolchain.iPhoneSimulatorPlatform(None)
    macos = toolchain.macOSPlatform(None)
    assert ios.version_min == "-miphoneos-version-min=16.0"
    assert simulator.version_min == "-miphonesimulator-version-min=16.0"
    assert macos.version_min == "-mmacosx-version-min=10.9"


def test_compiler_wrapper_redirects_shared_object_to_liblink(tmp_path):
    liblink = tmp_path / "liblink"
    liblink.write_text('#!/bin/sh\necho LIBLINK "$@"\n')
    liblink.chmod(0o755)
    compiler = tmp_path / "clang"
    compiler.write_text('#!/bin/sh\necho CLANG "$@"\n')
    compiler.chmod(0o755)
    wrap = tmp_path / "cc"
    wrap.write_text(toolchain.compiler_wrapper_script(str(compiler), str(liblink)))
    wrap.chmod(0o755)

    so = subprocess.check_output(
        [str(wrap), "-c", "a.c", "-o", "mod.cpython-311-darwin.so"], text=True)
    obj = subprocess.check_output(
        [str(wrap), "-c", "a.c", "-o", "a.o"], text=True)
    assert so.startswith("LIBLINK")
    assert obj.startswith("CLANG")


def test_liblink_ignores_cc_as_linker_flags(tmp_path):
    obj = tmp_path / "a.o"
    obj.write_bytes(b"")
    fake_ld = tmp_path / "ld"
    fake_ld.write_text(
        '#!/bin/sh\n'
        'prev=\n'
        'for arg in "$@"; do\n'
        '  if [ "$prev" = "-o" ]; then : > "$arg"; fi\n'
        '  prev=$arg\n'
        'done\n'
    )
    fake_ld.chmod(0o755)
    out = tmp_path / "mod.so"
    env = os.environ.copy()
    env["ARM_LD"] = str(fake_ld)
    env["ARCH"] = "arm64"
    env["PLATFORM_SDK"] = "iphoneos"
    liblink = join(toolchain.curdir, "tools", "liblink")
    subprocess.check_call(
        [sys.executable, liblink, "-bundle", "-undefined", "dynamic_lookup",
         "-o", str(out), str(obj)],
        env=env,
    )
    assert out.exists()
    assert Path(str(out) + ".o").exists()


def test_compiler_wrapper_without_liblink_always_runs_compiler(tmp_path):
    compiler = tmp_path / "clang"
    compiler.write_text('#!/bin/sh\necho CLANG "$@"\n')
    compiler.chmod(0o755)
    wrap = tmp_path / "cc"
    wrap.write_text(toolchain.compiler_wrapper_script(str(compiler)))
    wrap.chmod(0o755)

    out = subprocess.check_output(
        [str(wrap), "-c", "a.c", "-o", "mod.so"], text=True)
    assert out.startswith("CLANG")


def test_angle_recipe_embeds_egl_glesv2():
    from kivy_ios.recipes.angle import recipe

    assert recipe.embed_xcframeworks == ["libEGL", "libGLESv2"]


def test_sdl3_mixer_recipe_uses_mix_api_release():
    from kivy_ios.recipes.sdl3_mixer import recipe

    assert recipe.version == "3.2.6"
    assert "release-{version}/SDL3_mixer-{version}.tar.gz" in recipe.url


def test_kivy_recipe_installs_packaging_on_hostpython():
    from kivy_ios.recipes.kivy import recipe
    from kivy_ios.toolchain import CythonRecipe

    assert "packaging" in recipe.hostpython_prerequisites
    assert "setuptools==84.2.1" in recipe.hostpython_prerequisites
    assert "Cython==3.0.11" in recipe.hostpython_prerequisites
    assert "packaging" not in CythonRecipe.hostpython_prerequisites
    assert "setuptools==84.2.1" not in CythonRecipe.hostpython_prerequisites


def test_kivy_recipe_python_depends_omit_showcase_extras():
    from kivy_ios.recipes.kivy import recipe

    assert "pygments" not in recipe.python_depends
    assert "docutils" not in recipe.python_depends


def test_kivy_recipe_links_libcxx():
    from kivy_ios.recipes.kivy import recipe

    assert "libc++" in recipe.pbx_libraries


def test_xcode_template_uses_cookiecutter_deployment_target():
    template = join(
        toolchain.curdir, "tools", "templates",
        "{{ cookiecutter.project_name }}-ios",
        "{{ cookiecutter.project_name }}.xcodeproj",
        "project.pbxproj")
    with open(template) as fd:
        text = fd.read()
    assignment = (
        "IPHONEOS_DEPLOYMENT_TARGET = "
        "{{ cookiecutter.ios_deployment_target }};")
    assert text.count(assignment) == 2
    with open(join(toolchain.curdir, "tools", "templates",
                   "cookiecutter.json")) as fd:
        defaults = json.load(fd)
    assert defaults["ios_deployment_target"] == "15.0"
    assert defaults["window_backend"] == "sdl2"


def _render_xcode_template(tmp_path, window_backend):
    from cookiecutter.main import cookiecutter

    logging.getLogger("cookiecutter").setLevel(logging.WARNING)
    output = cookiecutter(
        join(toolchain.curdir, "tools", "templates"),
        no_input=True,
        output_dir=str(tmp_path),
        extra_context={
            "title": "Demo",
            "project_name": "demo",
            "domain_name": "org.kivy.demo",
            "project_dir": "/app",
            "version": "1.0.0",
            "dist_dir": "/dist",
            "ios_deployment_target": "15.0",
            "window_backend": window_backend,
        },
    )
    return Path(output)


def test_sdl2_template_keeps_current_launch_path(tmp_path):
    project = _render_xcode_template(tmp_path, "sdl2")
    main = (project / "main.m").read_text()
    plist = (project / "demo-Info.plist").read_text()
    pbxproj = (project / "demo.xcodeproj" / "project.pbxproj").read_text()
    assert "return SDL_RunApp" not in main
    assert "#define SDL_MAIN_HANDLED" not in main
    assert "include/common/sdl2/SDL_main.h" in main
    assert "KIVY_WINDOW=sdl2" in main
    assert "return kivy_main" in main
    assert "SDLUIKitSceneDelegate" not in plist
    assert "UIApplicationSceneManifest" not in plist
    assert "include/common/sdl2" in pbxproj
    assert "include/common/sdl3" not in pbxproj


def test_sdl3_template_uses_sdl3_uiscene_launch(tmp_path):
    project = _render_xcode_template(tmp_path, "sdl3")
    main = (project / "main.m").read_text()
    plist = (project / "demo-Info.plist").read_text()
    pbxproj = (project / "demo.xcodeproj" / "project.pbxproj").read_text()
    assert "#define SDL_MAIN_HANDLED" in main
    assert "return SDL_RunApp" in main
    assert "include/common/sdl3/SDL3/SDL_main.h" in main
    assert "KIVY_WINDOW=sdl3" in main
    assert "KIVY_GL_BACKEND=angle" in main
    assert "KIVY_AUDIO=avplayer" in main
    assert "KivyIOSSceneDelegate" not in main
    assert "SDLUIKitSceneDelegate" in plist
    assert "UIApplicationSceneManifest" in plist
    assert "include/common/sdl3" in pbxproj
    assert "include/common/sdl2" not in pbxproj


def _write(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("/* test */\n")


def test_window_backend_from_dist_sdl2_headers_only(tmp_path):
    _write(tmp_path / "include" / "common" / "sdl2" / "SDL_main.h")
    assert toolchain.window_backend_from_dist(str(tmp_path)) == "sdl2"


def test_window_backend_from_dist_sdl3_headers_only(tmp_path):
    _write(tmp_path / "include" / "common" / "sdl3" / "SDL3" / "SDL_main.h")
    assert toolchain.window_backend_from_dist(str(tmp_path)) == "sdl3"


def test_window_backend_from_dist_prefers_kivy_sdl3_when_both_headers(tmp_path):
    _write(tmp_path / "include" / "common" / "sdl2" / "SDL_main.h")
    _write(tmp_path / "include" / "common" / "sdl3" / "SDL3" / "SDL_main.h")
    site = tmp_path / "site"
    _write(site / "kivy" / "core" / "window" / "_window_sdl3.cpython-311-darwin.so")
    assert toolchain.window_backend_from_dist(str(tmp_path), str(site)) == "sdl3"


def test_window_backend_from_dist_prefers_kivy_sdl2_when_both_headers(tmp_path):
    _write(tmp_path / "include" / "common" / "sdl2" / "SDL_main.h")
    _write(tmp_path / "include" / "common" / "sdl3" / "SDL3" / "SDL_main.h")
    site = tmp_path / "site"
    _write(site / "kivy" / "core" / "window" / "_window_sdl2.cpython-311-darwin.so")
    assert toolchain.window_backend_from_dist(str(tmp_path), str(site)) == "sdl2"


def test_window_backend_from_dist_ignores_uncompiled_sdl2_module(tmp_path):
    _write(tmp_path / "include" / "common" / "sdl2" / "SDL_main.h")
    _write(tmp_path / "include" / "common" / "sdl3" / "SDL3" / "SDL_main.h")
    site = tmp_path / "site"
    _write(site / "kivy" / "core" / "window" / "window_sdl2.py")
    _write(site / "kivy" / "core" / "window" / "_window_sdl3.cpython-311-darwin.so")
    assert toolchain.window_backend_from_dist(str(tmp_path), str(site)) == "sdl3"


def test_window_backend_from_dist_both_kivy_providers(tmp_path):
    _write(tmp_path / "include" / "common" / "sdl2" / "SDL_main.h")
    _write(tmp_path / "include" / "common" / "sdl3" / "SDL3" / "SDL_main.h")
    site = tmp_path / "site"
    _write(site / "kivy" / "core" / "window" / "_window_sdl2.so")
    _write(site / "kivy" / "core" / "window" / "_window_sdl3.so")
    with pytest.raises(ValueError, match="both window_sdl2 and window_sdl3"):
        toolchain.window_backend_from_dist(str(tmp_path), str(site))


def test_window_backend_from_dist_sdl3_kivy_missing_headers(tmp_path):
    site = tmp_path / "site"
    _write(site / "kivy" / "core" / "window" / "_window_sdl3.so")
    with pytest.raises(FileNotFoundError, match="SDL3 headers"):
        toolchain.window_backend_from_dist(str(tmp_path), str(site))


def test_window_backend_from_dist_both_headers_without_kivy(tmp_path):
    _write(tmp_path / "include" / "common" / "sdl2" / "SDL_main.h")
    _write(tmp_path / "include" / "common" / "sdl3" / "SDL3" / "SDL_main.h")
    with pytest.raises(ValueError, match="both SDL2 and SDL3"):
        toolchain.window_backend_from_dist(str(tmp_path))


def test_window_backend_from_dist_neither_header(tmp_path):
    with pytest.raises(FileNotFoundError, match="No SDL headers"):
        toolchain.window_backend_from_dist(str(tmp_path))


class DownloadStream(io.StringIO):
    def __init__(self, interactive):
        super().__init__()
        self.interactive = interactive
        self.flushes = 0

    def isatty(self):
        return self.interactive

    def flush(self):
        self.flushes += 1
        super().flush()


@pytest.fixture
def download(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=toolchain.logger.name)
    monkeypatch.setattr(toolchain.urllib.request, "urlcleanup", lambda: None)
    return toolchain.Recipe().download_file


@pytest.mark.parametrize("size", [8192 * 1000, 0, -1])
def test_redirected_download_only_logs_start_and_success(download, monkeypatch, tmp_path, caplog, size):
    stream = DownloadStream(False)
    monkeypatch.setattr(toolchain, "stdout", stream)
    filename = tmp_path / "source.zip"
    filename.write_bytes(b"old archive")

    def retrieve(url, destination, reporthook):
        assert url == URL
        assert destination == str(filename)
        assert not filename.exists()
        # Simulate a large transfer if a progress callback is installed.
        for index in range(1001):
            if reporthook:
                reporthook(index, 8192, size)
        filename.write_bytes(b"new archive")

    monkeypatch.setattr(toolchain.urllib.request, "urlretrieve", retrieve)
    assert download(URL, "source.zip", cwd=str(tmp_path)) == str(filename)
    assert filename.read_bytes() == b"new archive"
    assert stream.getvalue() == ""
    assert stream.flushes == 0
    assert caplog.messages == ["Downloading " + URL, "Downloaded " + str(filename)]
    assert toolchain.url_opener.addheaders is toolchain.url_orig_headers


@pytest.mark.parametrize("size,progress", [
    (16384, ["0.00%", "50.00%", "100.00%"]),
    (0, ["0 bytes", "8192 bytes", "16384 bytes"]),
    (-1, ["0 bytes", "8192 bytes", "16384 bytes"]),
])
def test_terminal_keeps_every_progress_update_and_finishes_line(download, monkeypatch, tmp_path, caplog, size, progress):
    stream = DownloadStream(True)
    monkeypatch.setattr(toolchain, "stdout", stream)

    def retrieve(url, destination, reporthook):
        for index in range(3):
            reporthook(index, 8192, size)

    monkeypatch.setattr(toolchain.urllib.request, "urlretrieve", retrieve)
    filename = str(tmp_path / "source.zip")
    assert download(URL, filename) == filename
    assert stream.getvalue() == "".join("- Download {}\r".format(value) for value in progress) + "\n"
    assert stream.flushes == 4
    assert caplog.messages[-1] == "Downloaded " + filename


@pytest.mark.parametrize("interactive", [False, True])
@pytest.mark.parametrize("failures", [1, 5])
def test_retries_preserve_reporting_and_only_log_real_success(download, monkeypatch, tmp_path, caplog, interactive, failures):
    stream = DownloadStream(interactive)
    monkeypatch.setattr(toolchain, "stdout", stream)
    attempts = []
    sleeps = []
    error = OSError("incomplete transfer")

    def retrieve(url, destination, reporthook):
        attempts.append(destination)
        assert toolchain.url_opener.addheaders == [("User-agent", "Wget/1.0")]
        if reporthook:
            # Even a 100% estimate does not mean the transfer succeeded.
            reporthook(1, 8192, 8192)
        if len(attempts) <= failures:
            raise error

    def sleep(delay):
        sleeps.append(delay)
        assert toolchain.url_opener.addheaders is toolchain.url_orig_headers
        if interactive:
            assert stream.getvalue().endswith("\n")

    monkeypatch.setattr(toolchain.urllib.request, "urlretrieve", retrieve)
    monkeypatch.setattr(toolchain.time, "sleep", sleep)
    filename = str(tmp_path / "source.zip")
    if failures == 5:
        with pytest.raises(OSError) as raised:
            download(URL, filename)
        assert raised.value is error
        assert caplog.messages[-1] == "Max download attempts reached: 5"
        assert not any(message.startswith("Downloaded ") for message in caplog.messages)
    else:
        assert download(URL, filename) == filename
        assert caplog.messages[-1] == "Downloaded " + filename

    expected_attempts = min(failures + 1, 5)
    assert len(attempts) == expected_attempts
    assert sleeps == [1] * min(failures, 4)
    assert caplog.messages.count("Downloading " + URL) == 1
    assert caplog.messages.count("Download failed. Retrying in 1 second...") == len(sleeps)
    assert stream.getvalue() == ("- Download 100.00%\r\n" * expected_attempts if interactive else "")
    assert toolchain.url_opener.addheaders is toolchain.url_orig_headers


def test_unexpected_failure_also_finishes_terminal_line(download, monkeypatch, tmp_path, caplog):
    stream = DownloadStream(True)
    monkeypatch.setattr(toolchain, "stdout", stream)

    def retrieve(url, destination, reporthook):
        reporthook(0, 8192, -1)
        raise ValueError("unexpected failure")

    monkeypatch.setattr(toolchain.urllib.request, "urlretrieve", retrieve)
    with pytest.raises(ValueError, match="unexpected failure"):
        download(URL, str(tmp_path / "source.zip"))
    assert stream.getvalue() == "- Download 0 bytes\r\n"
    assert caplog.messages == ["Downloading " + URL]
    assert toolchain.url_opener.addheaders is toolchain.url_orig_headers
