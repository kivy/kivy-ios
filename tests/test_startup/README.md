# Release simulator startup smoke

## Local iOS 27 package-and-launch

Run from the repository root on an **Apple Silicon Mac** with active Xcode,
built recipes, and an **iOS 27.x iPhone simulator** installed:

```bash
python3 toolchain.py build python3 kivy
python3 tests/test_startup/run_ios27.py
```

`run_ios27.py` uses `toolchain` when it is on `PATH`, otherwise `python3 toolchain.py` from this checkout.

This packages Kivy's `examples/demo/showcase` from the built kivy recipe
(the same Clock/window probe as CI, plus the showcase UI). The runner
installs `pygments` and `docutils` with `toolchain pip3` so CodeInput and
RstDocument work; they are not Kivy recipe depends. After the first launch
passes, the app stays open for
**two minutes** so you can try the UI; then the runner closes it and runs
the second launch (`-NSDocumentRevisionsDebugMode YES`). Pass
`--hold-seconds 0` to skip the pause. Artifacts go to `build/ios27-startup/`.
A UIScene lifecycle crash at launch fails the test. Progress prints on the
console (stdout): a worker thread runs the smoke steps, the main thread
prints a status heartbeat, `simctl launch --console` tees the app's terminal
output as `console:` lines, and unified logs (NSLog) appear as `app:` lines.

## CI / newest-runtime smoke

Run from the repository root on an **Apple Silicon Mac** with active Xcode
and an available iPhone simulator. Build the recipes from your checkout first:

```bash
python3 toolchain.py build python3 kivy
python3 .ci/test_simulator_startup.py --result-timeout 60 --artifacts build/ci-startup
```

The runner generates an app from production templates and builds Release/arm64
for a generic simulator destination. It chooses the first available iPhone on
the newest iOS runtime meeting the built app's minimum OS, without downloading
runtimes or retrying failed launches.

It launches two fresh processes: one without trailing arguments and one with
`-NSDocumentRevisionsDebugMode YES`. The app checks argv before disabling Kivy's
separate argument parser, exercises JSON, zlib, SQLite and SSL, and checks an
SDL2 window from a scheduled Clock callback. Only a fresh matching JSON result
from the event loop passes; a launch PID or bootstrap result is not enough.

## When it fails

Look in `build/ios27-startup/diagnostics/` (local iOS 27 run) or
`build/ci-startup/diagnostics/` for:

- `build.log`, Xcode/SDK logs, device inventories and `selected.json`.
- `ordinary/` and `native-option/`: launch logs, stdout/stderr, requests and results.
- `error.txt` and `cleanup.json`: the main failure and any cleanup errors.
- `simulator-failure/`: process state, the last ten minutes of CoreSimulator
  service logs and a fresh device inventory, captured before cleanup on failure.
  `collection.json` records errors collecting these best-effort diagnostics.

Native startup can fail before writing JSON; watch the console for `console:`
and `app:` lines, and check `console.log` / `unified.log` in the case
directory. A UIScene launch abort or `simctl --console` exit fails immediately
instead of waiting for the result timeout. Release Kivy console logging is off
(`KIVY_NO_CONSOLELOG`); NSLog still appears in unified logging. A matching
event-loop result file is still required to pass.
Xcode diagnostics are also kept in `build/ci-startup/build.xcresult/`.

Each result wait defaults to 60 seconds. Commands have fixed limits: 30 seconds
normally (including cleanup), 600 for build, 180 for boot readiness and app
installation, and 60 for pre-launch termination. Failure diagnostic commands
have a 15-second limit each so an unresponsive simulator cannot block collection.
Cleanup removes the app and shuts down only a simulator booted by this run.
Before rerunning, move/remove your generated `startupsmoke-ios` project and use
a fresh artifacts directory. CI runs this in one non-venv Apple Silicon lane
with a 20-minute limit and uploads diagnostics on success and failure.
