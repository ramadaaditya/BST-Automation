# BST Tools — Automation

A test harness for checking whether an **Android or iOS** app detects a compromised
environment.

It does not attack the app. It automates building the **device states** an attacker would
use, launches the app, and lets the app's own RASP checks give the verdict. Done by hand,
each state takes about ten minutes of tapping and comes out slightly different every time —
which is exactly what makes manual results hard to trust.

Each scenario's current status, the open work and the rules behind the design are in
[CONTEXT.md](CONTEXT.md).

## Authorization

The apps tested here belong to our **clients**, who have given us written permission to
security-test them. The engagement is authorized; automating it is my own initiative, to
make the results reproducible instead of depending on who held the phone that day.

Nothing here is used outside that scope.

## Scenarios

Each case puts the device into one adversarial state and opens the target app.

| # | State | Detection under test |
|---|-------|----------------------|
| 1 | Root present, all modules off, no hiding | plain root |
| 2 | Zygisk + LSPosed enabled | Xposed-family hooking frameworks |
| 3 | Case 2 plus Hide My Applist | detection when the module list is hidden |
| 4 | Version-matched frida-server + a chosen `.js` hook | runtime instrumentation / anti-Frida |
| 5 | `android-unpinner` rebuild (debuggable, SSL pinning stripped) | re-signed debuggable build, MITM exposure |
| 6 | App cloned into Super Clone / Parallel Space / GBox | app-level virtualisation (works unrooted) |
| 7 | APK repackaged with a foreign signing certificate | signature / integrity verification |
| 8 | Extracted APK/APKS installed on a clean emulator | emulator detection |

### iOS

Two scenarios, on a jailbroken device. The taps are real: frida reads and drives the UI
from inside the tool it is driving.

| # | State | Detection under test |
|---|-------|----------------------|
| 4 | TestFlight build decrypted with TrollDecrypt, re-installed through TrollStore | re-signed debuggable build |
| 5 | a dylib of your choice injected into the bundle with TrollFools | foreign dylib in the address space |

Needs a jailbroken iPhone running frida-server, a python that can `import frida`, and
`libimobiledevice` for the app inventory (`brew install libimobiledevice ideviceinstaller`).
Timing and retries are Android's own code (`nap`, `DELAY_SCALE`, `NAP_*`, `TAP_RETRIES`
in `lib/base.sh`), and a tap that never lands stops the case the way `ui_tap_req` does.

Nothing an iOS case can read is asked about. The model and iOS version arrive over
lockdown, the installed build is read from the inventory (and checked against
`EXPECT_VERSION` when you set it), a launch is confirmed against the process list, and
TrollFools' injection log is printed into the run output rather than put to the operator as
"does this look right?". The only question left in a healthy run is case 5's file picker,
which belongs to another process — see below.

Cases 1–3 are declarative — `apply_state <modules> <enforce-denylist> <target-in-denylist>`.
A shared engine reads the current state from the Magisk CLI and module files, changes only
what differs, reboots only when a module actually toggled, and re-verifies afterwards. The
exit code carries the verdict. This does not depend on the manager UI, its resource-ids or
its language, so it works across official Magisk, Alpha, Kitsune and renamed builds.

Module state comes from `/data/adb/modules/<id>/module.prop` plus the `disable`/`remove`
flags; DenyList state comes from `magisk --sqlite` and `magisk --denylist ls`. Modules are
matched by id or title, with built-in aliases for Zygisk Next and LSPosed-compatible builds
(Vector); set `MOD_ZNEXT` / `MOD_LSPOSED` to pin a differently named module.

Before changing state, if either required module is not installed, the engine looks in
`$MODULE_DIR` (default `modules/` inside `Automation/`, or `bst-modules/` beside the bundle)
for a matching `.zip` and installs it with `magisk --install-module`. A zip matches when
its `module.prop` `id` or `name` equals the target module (or its alias), or when its
filename does. Keep **one `.zip` per module**; a missing match or several matches stop with
a clear message so the wrong module is never picked. A newly installed module triggers the
same single reboot and is verified afterwards like any other change.

The engine still refuses to guess: if a required module is missing and no matching local
zip exists, or it is marked `remove=1`, the run stops as `UNKNOWN` rather than being read as
off — that would be case 1's target state and could produce a false PASS.

After the state is verified, `RECORD=1` writes an evidence bundle to
`recordings/<package>_case<N>_<timestamp>/` holding `video/`, `screenshots/`, `logs/`,
`meta.json`, `report.html` and `SHA256SUMS.txt`. The bundle and logs start immediately.
Screenrecord starts on the home screen right before the target is opened by package name
(`monkey -p <pkg>`), so the home screen, splash screen and any startup crash are captured.
Launches do not wait for the target window or guard foreground, so a crash does not abort
recording. The recording is held to at least 10s (`EVIDENCE_MIN_SECONDS`) and to
`EVIDENCE_POST_LAUNCH_SECONDS` (default 8s) after the launch request. It records
`adb shell screenrecord` in ~170s chunks and takes `screencap` screenshots at checkpoints.
Because SurfaceFlinger emits frames only on screen updates, a completely static screen can
yield a 0-duration MP4; while recording, periodic `screencap` frames are kept in
`.runtime/fallback/`, and if finalize finds the MP4 shorter than `EVIDENCE_MIN_SECONDS` it
rebuilds `video/part01.mp4` from those frames using host `ffmpeg` (recorded in
`meta["video_fallback"]` and on the report). Without `ffmpeg` or frames the original video
is kept with a warning.

`logs/` carries logcat, device/integrity/signing snapshots, the
root/root-manager/module/denylist state (`root_state.json`, `root_state.txt`),
permission grants with raw post-grant proof (`permissions.json`, `permissions.txt`,
`permissions_after_dumpsys.txt`, `appops_after.txt`) and per-case tool logs; `meta.json`
and `report.html` also show the structured root & module setup (expected vs observed for
cases 1–3), the case-specific setup (frida server/hook, patch tool, virtual apps,
re-signing, emulator AVD) and the permissions granted. The target app's runtime
permissions are granted automatically before launch (`pm grant` / `appops`, with a
permission-dialog fallback), the device location service is switched on, and any GMS
Location Accuracy prompt is accepted ("Turn on") rather than declined; every grant and
dialog tap is recorded. `AUTO_GRANT=0` inspects without granting.
Cases 1–3 checkpoint the demo tour (Magisk → Modules → Hide My Applist for case 3 → target
app) as screenshots and record from home through the tour and target launch. UI labels
there are best-effort and do not affect the verdict. Evidence starts only after
state/reboot work, and stays opt-in because recording itself can be detected.

## Requirements

On the Mac: `python3` (3.10+ to build the env) and `adb`; `setup-env.sh` creates an isolated
`bst-env/venv` with `frida` + `frida-tools` (case 4), `uiautomator2` (fast UI dumps for every
Android case), and `android-unpinner` (case 5, also supplies `aapt2`). If `adb` is not on
PATH, setup downloads Android platform-tools into `bst-env/platform-tools`. The Android
emulator with an AVD is still needed for case 8, and `ffmpeg` is optional: when present it
rebuilds a too-short/static-screen recording from periodic screenshots.

On every test device: MT Manager installed and logged in. Cases 1–4 need root (Magisk for
1–3); cases 5–8 do not.

## Setup

```bash
./setup-env.sh          # 1. create ./bst-env/venv + tools (and fetch adb if missing)
./setup-env.sh check    # 2. host env + attached device readiness (non-mutating)
./run-scenarios.sh      # 3. run a scenario (every choice is prompted)
```

Everything installed by setup stays inside `bst-env/` (gitignored, about 365 MB; delete it
to reset, or point `BST_ENV` at another folder). No system Python packages and no Homebrew
installs happen. For the handover bundle the same commands are:

```bash
./bst-tools.sh setup-env
./bst-tools.sh check
./bst-tools.sh
```

`check` reports host tools plus, for each ready Android device, the model/Android version,
MT Manager presence, detected root manager + `su`, target apps matching `TARGET_PREFIX` /
`TARGET_PKG`, local module `.zip` count, frida-server version/arch match, case 6 virtual
apps, and emulator/AVD availability. It is read-only and never prompts the device for root.
Hooks for case 4 live in `bst-env/Hooking`, `Hooking/` next to the suite/bundle, or
`HOOK_DIR`; set `HOOK_DIR` to skip the search.

### What happens on a brand-new device

- `adb` must be authorized (`adb devices` shows `device`, not `unauthorized`/`offline`).
  Without a ready device only case 8's manual local-APK mode can run.
- MT Manager must be installed and logged in. Missing MT Manager blocks cases 4/5/7 and
  case 8's auto-extraction; unchecked login is caught by those cases before extraction.
- Cases 1–3 need root with the Magisk CLI/files layout and, when Zygisk Next / LSPosed are
  missing, matching `.zip` files in `modules/`. Without them the case stops as `UNKNOWN`
  instead of reading a missing module as off. KernelSU/APatch devices are reported by
  `check` with a warning that cases 1–3 expect Magisk.
- Case 4 needs root, a hooks folder, and a frida-server in `/data/local/tmp` matching the
  env's `frida --version` and the device ABI (`check` prints the expected filename).
- The target app must be installed on the device for cases 1–5 and 7 (the runner lists
  third-party packages matching `TARGET_PREFIX`); case 8 can take a local APK. Case 6 also
  needs Super Clone, Parallel Space and GBox installed.
- On any device the runner asks for the PIN only in-process if the screen is locked;
  permissions (including location) are granted automatically before launch, and packages
  the harness installs (cases 5, 7, 8) are uninstalled after all selected scenarios finish.
  Pre-existing target apps used by cases 1–4 are never uninstalled.

No serials, names or PINs are stored anywhere, so there is nothing to configure and nothing
to keep out of this repo.

The platform is derived rather than asked: `adb` only ever sees Android, so an attached
device settles it. iOS is looked for only when no Android device is found — an iPhone
paired to Xcode must not interrupt an Android run — and the scenario list is filtered by
the `# PLATFORM:` header each case declares.

## Usage

```bash
./setup-env.sh check    # optional preflight + device readiness
./run-scenarios.sh      # no arguments; every choice is prompted
```

It opens with the project header, a preflight report and the recommended folder layout,
then detects the **device** and the platform it implies, and asks for a **scenario** and
the **target app**. The device is whatever `adb` reports — one attached phone is selected
silently, and with several the runner lists them and asks which. Module `.zip` files can be
dropped into `modules/` (one per module) for cases 1–3 auto-install. A locked device is
asked for its PIN when the scenario starts, and asked again if the reboot in case 2 or 3
brings the keyguard back; it lives in that process only and is never written to disk.

Case 8 still works with no phone attached at all: its manual mode installs a local APK
onto an emulator, so the scenario is chosen before the device becomes a requirement.

Useful environment variables:

| Variable | Effect |
|----------|--------|
| `BST_ENV` | isolated host env directory (default `./bst-env` beside the suite/bundle); holds `venv/` and optional `platform-tools/` |
| `BST_PYTHON` | Python 3.10+ interpreter used by `setup-env.sh` to create the venv |
| `UNPINNER_SOURCE` | `pip` source for `android-unpinner` (default `git+https://github.com/mitmproxy/android-unpinner.git`; can be a local checkout path) |
| `HOOK_DIR` | folder of `.js` frida hooks for case 4 (otherwise auto-detected in `$BST_ENV/Hooking`, `Hooking/`, then prompted) |
| `HOOK` | case 4: `.js` filename in `HOOK_DIR` (or a full path) to skip the hook menu |
| `SCENARIOS` | batch mode: comma-separated scenario numbers (`1,2,3`) run back to back in one process with prompt-free defaults; `SCENARIO=1` is the single-case shorthand. Unless overridden, batch exports `REBOOT=1`, `REOPEN=0`, `APK_SOURCE=auto`, `DELETE_DEVICE_COPY=0`, `ASSUME_YES=1`. With `TARGET_PKG` set, the prefix/app menu is skipped |
| `REOPEN` | `0` skips the end-of-case `open <pkg> again?` loop (and case 4's hook-again loop) |
| `MAGISK_PKG` | override the auto-detected Magisk manager package (official `com.topjohnwu.magisk`, Alpha `io.github.vvb2060.magisk`, Kitsune `io.github.huskydg.magisk` / `io.github.x0eg0.magisk`, or a renamed/hidden build). Detection scans those packages, then any installed package whose id contains `magisk`, and reports the variant/manager/binary version at run start |
| `MODULE_DIR` | folder of `.zip` module files for cases 1–3 auto-install (default `modules/` in the repo, `bst-modules/` beside the bundle). Matched by module `id`/`name` from `module.prop`, or by filename; one `.zip` per module |
| `HMA_PKG` | package launched for case 3's Hide My Applist demo step (default `com.tsng.hidemyapplist`) |
| `RECORD` | `1` writes an Android evidence bundle (video, checkpoint screenshots, logcat, root/module state, permission grants, snapshots, meta, report) under `RECORDINGS_DIR`; off by default because recording can itself be detected |
| `RECORDINGS_DIR` | root folder for evidence bundles (default `recordings/` in the repo; `bst-recordings/` beside the bundle); gitignored |
| `EVIDENCE_MIN_SECONDS` | minimum finalized video length in seconds (default `10`); a shorter case is held before stopping screenrecord, and a still-too-short/static-screen MP4 is rebuilt from periodic screenshots with `ffmpeg` when available |
| `EVIDENCE_POST_LAUNCH_SECONDS` | seconds to keep recording after the target launch is requested before finalize (default `8`); works together with `EVIDENCE_MIN_SECONDS` |
| `EVIDENCE_CHUNK_SECONDS` | screenrecord chunk length in seconds (default 170, clamped 10–180) so long cases arrive as multiple parts |
| `RECORD_BITRATE` | screenrecord bitrate (default `4M`) |
| `AUTO_GRANT` | `1` (default) grants the target app's declared runtime permissions and special appops before launch, enables the device location service, and accepts the GMS Location Accuracy prompt; `0` only inspects/records, leaving permissions unset |
| `KEEP_INSTALLED` | `1` keeps packages the harness installed (cases 5, 7, 8) instead of uninstalling them after all scenarios finish |
| `DELAY_SCALE` | UI speed multiplier for **every** case — asked after the scenario; `2` = more patient. Set it in the environment to skip the prompt |
| `NAP_MAX` | optional cap per settle; **unset by default** — capping it makes the Magisk screens get read before they finish changing |
| `MODE` | `spawn` (default) or `attach` for case 4 |
| `TARGET_PREFIX` | **required** package namespace for the app list — asked until given, so no client prefix lives in the repo. The run stops if nothing matches it |
| `MOD_ZNEXT` / `MOD_LSPOSED` | module id or title to match for Zygisk Next / LSPosed, for cases 1–3. Built-in defaults cover `zygisksu` / `Zygisk Next` and `zygisk_lsposed` / `zygisk_vector` / `LSPosed` |
| `SKIP_PREFLIGHT` | skip the dependency checks |
| `TAP_RETRIES` | attempts before a required tap gives up, on **both** platforms (default 10, `NAP_SHORT` apart) |
| `IOS_PY` | a python that can `import frida`, if the search for one misses it |
| `TROLLFOOLS_SCOPE` | which TrollFools tab lists the app under test: `All`, `User`, `TrollStore`, `System` |
| `EXPECT_VERSION` | the build an iOS case is meant to test — the run stops if the phone holds another one |
| `INSTALL_TIMEOUT` | seconds an iOS case waits for a decrypt or an install (checked every 2s, like Android case 7). Default 600 |

Every case ends by offering to launch the app again (`open <pkg> again? [y/N]`), as
often as you like. Detection can hinge on a cold start or on what the app cached last
run, and relaunching is far cheaper than re-running the scenario, which would re-apply
the device state and may reboot. Case 4 has its own richer version of this — it replays
the chosen frida hook without restarting the server.

Packages installed by the harness — case 5's patched build, case 7's re-signed build and
case 8's emulator install — are registered during the run and uninstalled only after
**every** selected scenario and reopen loop has finished (also on an early exit).
`KEEP_INSTALLED=1` skips the uninstall. A pre-existing target app used by cases 1–4 is
never registered or removed. A case run directly, outside the runner, owns its registry
and cleans up when that case exits, after its reopen loop.

Retrieved and patched APKs land in `extracted/` (or `$EXTRACTED_DIR`). Evidence bundles land in `recordings/` (or `$RECORDINGS_DIR`), named after the package and case. Local module `.zip` files live in `modules/` (or `$MODULE_DIR`), one `.zip` per module.

## Layout

```
setup-env.sh            isolated env setup (bst-env/), host + device check, run
run-scenarios.sh        intro + preflight, then device / scenario / target
make-bundle.sh          packs everything into a single self-extracting bst-tools.sh
bst-env/                gitignored venv + optional platform-tools created by setup-env.sh
modules/                local module .zip files for cases 1–3 auto-install (gitignored)

cases/android/          the 8 Android scenarios, one script each
cases/ios/              the 2 iOS scenarios

lib/base.sh             paths (BST_ENV, FRIDAENV), menu + number parsing — sourced first by everything
lib/devices.sh          device and platform detection, for both
lib/preflight.sh        the dependency report

lib/android/common.sh   adb + UI layer, the Magisk CLI/files state engine, module auto-install, evidence wrappers, permissions, demo tour
lib/android/cleanup.sh  cleanup registry for harness-installed packages (shared with the runner)
lib/android/mtmanager.sh   MT Manager helpers (cases 4, 5, 7, 8)
lib/android/device-ready.sh   keyguard
lib/android/emulator-extract.sh   case 8's extraction step
lib/android/py/         uifind.py (element lookup), u2driver.py (persistent uiautomator2
                        agent), emulator-case.py (case 8), app-info.py, evidence.py
                        (RECORD=1 bundle, video/logcat workers, report), rootstate.py
                        (root/manager/module/denylist snapshot), permissions.py
                        (runtime permission grants, raw proof, dialog/location prompt dismissal)

lib/ios/device.sh       app inventory, install/uninstall, launch, the verdicts
lib/ios/ui.sh           the tap layer
lib/ios/py/iosdriver.py persistent frida driver
lib/ios/js/             uitree.js — reads and taps an iOS view tree; uitree.bundle.js is
                        the compiled form that ships, so running it needs no node
```

The split is along the device interface, not along the feature: nothing in `lib/android`
knows about frida or bundle ids, nothing in `lib/ios` knows about adb, and the three files
left in `lib/` are the ones both sides actually share. The platform a case belongs to is
its folder — `cases/$PLATFORM/*.sh` is what the menu lists, so adding a case is dropping a
file in, with a `# NAME:` line for its label.

## Notes

UI steps run through **uiautomator2**, which keeps a persistent agent on the device —
hierarchy dumps take ~0.23s instead of ~2s per call. Four tap helpers differ only in what
happens on a miss, which is the thing worth getting right: `ui_tap` taps from the caller's
existing snapshot, `ui_tap_fresh` dumps first, `ui_tap_when` retries and then shrugs
(cases 1–3 walk screens where a control's absence is itself a state), and `ui_tap_req`
retries and then fails loudly. Guard anything destructive with `ui_tap_req`.

The settles still matter for the UI steps (installers, extraction, the demo tour): UI
readers and taps decide from a snapshot, so a settle that is too short makes them read the
screen the device has not finished leaving. Speed comes from `DELAY_SCALE`, which is a
knowing trade, not from shortening settles behind your back.

Elements are located by `text`, `resource-id` or `content-desc` and tapped at their own
reported bounds, so **screen size and density need no tuning** — the few remaining
position filters are fractions of width/height, not pixel counts. A `--near-text` lookup
must land on that label's row, within twice its height, so it cannot silently grab a
different row's switch. Two couplings are not solved by any of that: every match is an
**English** UI string (the Magisk demo tour also tries the localized `Modul` label), and the
`resource-id`s belong to MT Manager and the system installer, so a non-English device or an
app update can still break a flow. Cases 1–3's state setup and verdict do not rely on UI ids.

### The iOS tap layer

XCUITest is Apple's way to drive an app, and it needs testmanagerd to authorise the process
as a test runner — which only the `xcodebuild test` handshake grants. A sideloaded
WebDriverAgent therefore serves HTTP, presses hardware buttons, and sees no application at
all (`XCTDaemonErrorDomain 41`); TrollStore solves signing, not that authorisation. On a
jailbroken device frida is already inside the process, so `lib/ios/js/uitree.js` reads UIKit
directly — no certificate, no Apple tooling, nobody else's signing identity.

It does not synthesise a touch. iOS 16 removed what that needs (`UITouch` has no `_view`
any more, `UIApplication` no longer answers `_touchesEvent`), so each tap invokes the
handler the touch would have reached, and **reports which route fired** — so a caller can
tell a real action from a silent no-op. Routes, all proven on hardware: a `UIControl`
through the event it is actually registered for, a `UIBarButtonItem` through its own
target/action, a `UIMenu` entry through its handler (addressable before the menu is even
open), a `UIAlertController` button, a table or collection row through its delegate, a
segmented control through its selection, a tap recogniser, and anything SwiftUI through
`accessibilityActivate`. A view with nothing registered is a failure, not a tap.

SwiftUI needs that last route: its text is drawn into private views that carry no label and
exposed as accessibility elements instead, so a view-only walk saw TrollFools' app list as
182 views of which 17 said anything. The elements say `"Name, bundle.id, version"`, which is
how a row is found by bundle id rather than by display name.

Three limits are real. A file picker is a `UIDocumentPickerViewController` — a remote view
belonging to another process — so nothing inside the app can touch it; those steps ask for
the tap and say why. A share sheet draws a third-party app's name out of process, so
"TrollStore" is never text the app holds: case 4 taps the cell by what it does (hand the
file to an app) and then confirms TrollStore is the app that came to the front. And the
app under test is only ever **launched**, never injected into:
frida inside it would make its own RASP report the tester's tooling, which is worse than no
result at all.

Driving the real UI is deliberate. A shortcut over `adb shell` could leave an artefact the
app distinguishes from the real thing — and then the shortcut gets tested, not the defence.

To hand the suite to a colleague, run `./make-bundle.sh` and share the resulting
`bst-tools.sh`. It carries `setup-env.sh`, `run-scenarios.sh`, `lib/` and `cases/` only — no
venv, no hooks, no extracted APKs. The colleague runs `./bst-tools.sh setup-env` once to
create `bst-env/` beside it, then `./bst-tools.sh check` and `./bst-tools.sh`.
