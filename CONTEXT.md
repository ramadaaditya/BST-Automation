# BST Tools Automation: Context

Last updated: 2026-12-21 · Contact: Mohammad Azri Khairuddin

## 1. What this is

A test harness that checks whether an **Android or iOS app detects a compromised
environment**. It does not attack the app. It builds the device state an attacker would use
(root, a hooking framework, a re-signed build, an injected dylib, an emulator), launches the
app, and lets **the app's own RASP checks give the verdict**.

Doing one state by hand takes about ten minutes of tapping, and it comes out slightly
different every time. Automating it makes the result reproducible no matter who is holding
the phone.

The apps belong to our clients, who gave written permission for security testing. Nothing
here is used outside that scope.

- **Set up + run:** `./setup-env.sh` creates the isolated `bst-env/venv` (frida,
  frida-tools, uiautomator2, android-unpinner; fetches adb if missing), `./setup-env.sh
  check` reports host + device readiness read-only, then `./run-scenarios.sh` takes no
  arguments; every choice is prompted.
- **Full reference:** `README.md`, which has every environment variable, the requirements
  and the layout.
- **Hooks:** frida `.js` hooks are not in the repo. Bring your own for Android case 4: the
  case looks in `$BST_ENV/Hooking` and `Hooking/` next to the suite/bundle, or set `HOOK_DIR`
  to skip the search.
- **Bundle (optional):** `./make-bundle.sh` packs `setup-env.sh`, the runner, `lib/` and
  `cases/` into one `bst-tools.sh`, for someone who only needs to run it. Commands:
  `./bst-tools.sh setup-env`, `./bst-tools.sh check`, `./bst-tools.sh`; its `bst-env/` lives
  beside the bundle. It is not secret: anyone holding the file can unpack it.

## 2. Understanding

### 2.1 Scenarios

| Platform | # | Device state | Detection under test | Needs | Status |
|---|---|---|---|---|---|
| Android | 1 | Root present, all modules off, no hiding | Plain root | Root (Magisk) | Working |
| Android | 2 | Zygisk + LSPosed enabled | Xposed-family hooking | Root | Working |
| Android | 3 | Case 2 + Hide My Applist | Detection when the module list is hidden | Root | Working |
| Android | 4 | Version-matched frida-server + a chosen `.js` hook | Runtime instrumentation / anti-Frida | Root | Working |
| Android | 5 | `android-unpinner` rebuild (debuggable, pinning stripped) | Re-signed debuggable build, MITM | No root | Working |
| Android | 6 | App cloned into Super Clone / Parallel Space / GBox | App virtualisation | No root | **Todo** |
| Android | 7 | APK repackaged with a foreign certificate | Signature / integrity check | No root | Working |
| Android | 8 | Extracted APK/APKS on a clean emulator | Emulator detection | AVD (no phone needed in manual mode) | Working |
| iOS | 1 | Bootstrap + roothide | Jailbreak detection when jailbreak paths are randomised | Jailbreak (roothide Bootstrap) | **Todo** |
| iOS | 2 | Dopamine + vnodebypass | Jailbreak detection when jailbreak files are hidden | Jailbreak (Dopamine) | **Todo** |
| iOS | 3 | palera1n + Shadow | Jailbreak detection under Shadow's hiding | Jailbreak (palera1n) | **Todo** |
| iOS | 4 | TestFlight build decrypted with TrollDecrypt, reinstalled via TrollStore | Re-signed debuggable build | Jailbreak | Working end to end |
| iOS | 5 | A chosen dylib injected with TrollFools | Foreign dylib in the address space | Jailbreak | **In progress** |
| iOS | 6 | frida-server + a chosen `.js` hook | Runtime instrumentation / anti-Frida | Jailbreak | **Todo** |

- **Every Android device:** MT Manager must be installed and logged in.
- **iOS:** needs frida-server on the phone, a python that can `import frida`, and
  `libimobiledevice` on the Mac.
- **Test iPhone:** Dopamine jailbreak, iOS 16.0.

### 2.2 How a run flows

1. **Intro + preflight.** Prints a dependency report from the isolated `bst-env/` (created by
   `setup-env.sh`), flags missing tools or a stale/moved venv, and offers to install only
   optional pieces (uiautomator2 if absent, iOS libimobiledevice when an iPhone is on USB).
2. **Device → platform.** Nothing is asked that can be observed.
   - `adb` only sees Android, so an attached Android device settles the platform.
   - iOS is looked for only when no Android device is attached.
   - One device is selected silently; with several, the runner asks which.
3. **Scenario.** The menu lists `cases/<platform>/*.sh`, labelled from each file's
   `# NAME:` line.
4. **Speed.** Asks for `DELAY_SCALE`, or skips the question if it's already set.
5. **Case 8 branches off here.** It picks its own APK source and can run with no phone
   attached.
6. **Target app.**
   - `TARGET_PREFIX` is required. That's what keeps client package names out of the repo.
   - Installed apps matching the prefix are listed, and you pick one.
7. **Run the case.**
   - Android refuses to run against a locked screen.
   - The PIN is asked for in-process and never written to disk.
8. **Reopen loop.** Every case ends with `open <pkg> again? [y/N]`.
   - Detection can depend on a cold start or on what the app cached, and relaunching is far
     cheaper than re-running the scenario.
   - Android case 4 can also replay the hook.

### 2.3 Code map

| Path | Responsibility |
|---|---|
| `setup-env.sh` | Isolated host env in one folder: `bst-env/venv` + optional fetched adb; `check` reports host and attached-device readiness read-only; `run` delegates to the runner |
| `run-scenarios.sh` | The interactive runner |
| `make-bundle.sh` | Packs everything into the self-extracting `bst-tools.sh` (`setup-env` / `check` / interactive run) |
| `bst-env/` | Gitignored machine-local env (`venv/`, optional `platform-tools/`, optional `Hooking/`) |
| `lib/base.sh` | Paths (`BST_ENV`, `FRIDAENV` resolved into `bst-env/venv`, PATH prepend), menu parsing, number validation, and the shared timing (`nap`, `DELAY_SCALE`, `NAP_*`, `TAP_RETRIES`) |
| `lib/devices.sh` | Device and platform detection |
| `lib/preflight.sh` | The dependency report (reads the isolated env, flags stale venv/activate paths) |
| `lib/android/common.sh` | adb wrappers, the UI layer (`ui_dump`, `ui_find`, `ui_tap*`), the Magisk CLI/files state engine, module auto-install, the evidence wrappers and demo tour |
| `lib/android/mtmanager.sh` | MT Manager helpers (cases 4, 5, 7, 8) |
| `lib/android/device-ready.sh` | Keyguard / PIN |
| `lib/android/emulator-extract.sh` | Case 8's extraction step |
| `lib/android/py/` | `uifind.py` (element lookup), `u2driver.py` (persistent uiautomator2 agent), `emulator-case.py`, `app-info.py`, `evidence.py` (evidence bundle, detached video/logcat workers, report) |
| `lib/ios/device.sh` | App inventory, install/uninstall, launch, the opening checks (`ios_general_rules`) |
| `lib/ios/ui.sh` | The iOS tap layer (`ios_tap_req`, `ios_find`, `ios_use_picker`, …) |
| `lib/ios/py/iosdriver.py` | Persistent frida driver; one process, commands over stdin |
| `lib/ios/js/uitree.js` | Reads and taps the iOS view tree. The compiled `uitree.bundle.js` is what ships. |
| `cases/android/`, `cases/ios/` | One script per scenario. To add a case, drop in a file with a `# NAME:` line. |

The split follows the device interface: nothing in `lib/android` knows about frida, and
nothing in `lib/ios` knows about adb.

### 2.4 Key mechanisms

| Mechanism | What it does | Where |
|---|---|---|
| Magisk state engine | Cases 1–3 are declarative: `apply_state <modules> <enforce-denylist> <target-in-denylist>`. It reads module state from `/data/adb/modules/*` flags and DenyList from `magisk --sqlite` / `magisk --denylist`, changes only what differs, reboots only if a module toggled, then re-verifies. Variant- and language-independent across Magisk builds. The exit code is the verdict. | `common.sh` |
| Module auto-install | If a required module is missing, `ensure_required_modules` finds one matching `.zip` in `$MODULE_DIR` (by `module.prop` id/name or filename; one per module, ambiguity fails) and installs it via `magisk --install-module`, then reboots/verifies like any other module change. `disable` is written to both `modules/` and a pending `modules_update/` copy. | `common.sh`, `base.sh` |
| Evidence bundle + demo tour | With `RECORD=1` every Android case (1–8) writes `$RECORDINGS_DIR/<package>_case<N>_<timestamp>/` holding `video/`, `screenshots/`, `logs/`, `meta.json`, `report.html`, `SHA256SUMS.txt`. Bundle/logs/root state start at `evidence_start`; screenrecord starts from the home screen immediately before the target is opened by package name (`monkey -p`) via `evidence.py video-start`, so home, splash screen and any startup crash are captured. There is no target-foreground wait or foreground guard, so a crash does not abort recording. Finalize holds to `EVIDENCE_MIN_SECONDS` (default 10s) and `EVIDENCE_POST_LAUNCH_SECONDS` (default 8s from `launch-mark`). While recording, periodic `screencap` frames are kept in `.runtime/fallback/`; if the finalized MP4 is shorter than the minimum (SurfaceFlinger emits no frames on a completely static screen), `_ensure_video()` rebuilds `video/part01.mp4` from those frames with host `ffmpeg` and records `meta["video_fallback"]` + a report line (keeps the original with a warning when `ffmpeg`/frames are unavailable). `rootstate.py` captures root type/manager versions/modules/required-module state/DenyList/target membership (plus emulator props) into `meta["root"]` and `logs/root_state.{json,txt}`; cases 1–3 also record expected vs observed. `meta["setup"]` records case-specific setup. Logcat, device/integrity/signing snapshots, and per-case tool logs are automatic. Cases 1–3 checkpoint the tour as screenshots and record from home through the tour and target launch. Case 8 uses the same flow in `emulator-case.py`. Evidence starts after state/reboot; the verdict still comes from state checks, never the tour. | `common.sh`, `evidence.py`, `rootstate.py`, `emulator-case.py` |
| Auto permissions | Before launching the target app, `permissions.py grant` parses `dumpsys package` (current user's runtime permissions + requested permissions), grants them with `pm grant` (foreground location before background) and special appops with `cmd appops set`, ensures the device location service is enabled (`cmd location set-location-enabled true`), then re-reads to verify and writes raw proof (`logs/permissions_after_dumpsys.txt`, `logs/appops_after.txt` including location state and location appops). `permissions.py dismiss` taps remaining permission-controller dialogs and accepts the GMS Location Accuracy prompt ("Turn on", then positive button fallback) by resource-id/label because the target is allowed every access including location. Every grant/tap is recorded in `meta["permissions"]` and `logs/permissions.{json,txt}`. `AUTO_GRANT=0` inspects only. | `permissions.py`, `common.sh`, `emulator-case.py` |
| Deferred uninstall | Packages installed by the harness (case 5 patched build, case 7 re-signed build, case 8 emulator install) append to a registry (`BST_CLEANUP_FILE`, lines `serial\tpkg\tlabel`). `run-scenarios.sh` creates one registry per Android run and uninstalls only after every selected case and reopen loop has finished (and from its EXIT trap); `KEEP_INSTALLED=1` skips. A standalone case/emulator run owns its registry and cleans on exit after its reopen loop. Pre-existing target apps for cases 1–4 are never registered. | `cleanup.sh`, `common.sh`, `emulator-case.py`, `run-scenarios.sh` |
| uiautomator2 agent | A persistent agent on the device. A hierarchy dump takes ~0.23s instead of ~2s. | `u2driver.py` |
| Element lookup | Finds elements by `text`, `resource-id` or `content-desc` and taps them at their own bounds, so screen size and density need no tuning. A `--near-text` match must land on that label's own row. | `uifind.py` |
| Four Android tap helpers | They differ only in what happens on a miss:<br>• `ui_tap` uses the existing snapshot<br>• `ui_tap_fresh` dumps first<br>• `ui_tap_when` retries, then gives up quietly<br>• `ui_tap_req` retries, then fails loudly | `common.sh` |
| One timing model | `nap` = max(`NAP_MIN`, seconds × `DELAY_SCALE`), the same on both platforms. `NAP_MAX` is off by default. | `base.sh` |
| iOS taps through frida | XCUITest/WebDriverAgent can't drive another app on a sideloaded setup, so frida reads UIKit inside the *tool* app (TrollDecrypt, TrollStore, TrollFools). Each tap calls the handler a real touch would have reached and reports which route fired: control, bar button, menu, alert, table/collection row, segmented control, tap recogniser, or SwiftUI accessibility. A view with no handler counts as a failure. | `uitree.js` |
| iOS permission pre-grant | A hidden copy of Settings, started by path, grants every permission the app declares. No permission alert ever reaches SpringBoard, and the app under test is never injected. | `iosdriver.py` `grant` |
| iOS file picker | The picker runs in its own process (`com.apple.DocumentManager.Service`). The driver attaches there, lists the `.dylib` files, ticks one, taps Open, and checks that the picker closed. | `ui.sh` `ios_use_picker`, iOS case 5 |
| iOS evidence instead of questions | Model and iOS version come over lockdown. The installed build comes from the inventory (checked against `EXPECT_VERSION`). Launch is confirmed from the process list. The TrollFools log is printed into the run output. | `device.sh` |

**Rebuilding the iOS bundle:** after editing `uitree.js`, run
`cd lib/ios/js && npm run build` to regenerate `uitree.bundle.js`.

### 2.5 Known limits

| Limit | Why | Workaround |
|---|---|---|
| English-only UI strings | Every match is an English UI string | Keep test devices in English |
| English UI strings and `resource-id`s in the UI flows | MT Manager, the installer and the Magisk demo tour can be renamed or localized | Fix the id/label in the lib or case. Magisk state setup (cases 1–3) uses CLI/files, not UI ids. For module ids/titles set `MOD_ZNEXT` / `MOD_LSPOSED`; HMA package via `HMA_PKG`. |
| iOS cannot synthesise a touch | iOS 16 removed the internals that needed (`UITouch._view`, `_touchesEvent`) | Call the handler directly; the route is reported |
| iOS share sheet | It draws third-party app names out of process | Case 4 taps the cell by what it does, then confirms TrollStore came to the front |
| SpringBoard is off-limits | Injecting it leads to Safe Mode (rule 3.1) | Pre-grant permissions from the hidden Settings copy; leave anything else to the operator |
| `devicectl` only sees iOS 17+ | Older iPhones don't appear in it | `libimobiledevice` over lockdown is used first |

## 3. Rules

### 3.1 Hard rules: never break these

| Rule | Why | What happens if broken |
|---|---|---|
| **Never inject frida into SpringBoard.** Not to read, not to tap, not "just once". | After frida detaches, the process keeps a stale exception hook pointing into frida's unmapped memory. The next ObjC exception, even one the code catches, crashes the process. | SpringBoard crashes minutes later and the phone goes into **Safe Mode**. Measured twice. |
| **The tap layer never injects frida into the app under test.** The only exception is the Hook scenarios (Android 4, iOS 6), where the injection *is* the state being tested. | Its RASP would report our tooling | The result tests frida, not the app's defence |
| **Ask before touching any system process.** | The same crash-after-detach applies to every process (Settings crashed 3 times) | Tool apps can take it because they get restarted; system processes can't |
| **No client identifiers, serials, PINs or device names in the repo** | `TARGET_PREFIX` is asked at run time; the PIN lives only in the running process | Client data leaks through git history or the shared bundle |
| **Never read a missing row as "off"** | An absent switch looks exactly like an "off" one, and "off" is case 1's target state | A false PASS without the module ever being seen. This has happened. |
| **Drive the real UI for installs, extraction, launches and the demo tour; Magisk state (cases 1–3) may be set through Magisk's own CLI/files** | The manager UI is too build-specific (resource-ids, labels, Compose state) to be a reliable state engine across Magisk variants; Magisk CLI and module flags write the same state the UI does | Arbitrary `adb shell` shortcuts that leave artefacts the app can detect are still forbidden; the shortcut must not be what gets tested |

### 3.2 Conventions

| Rule | Why | How to apply |
|---|---|---|
| **iOS mirrors Android** | One set of knobs and behaviours for both platforms | Before writing any iOS wait, poll or prompt, find the Android version and copy its shape and variable names (`nap`, `NAP_*`, `TAP_RETRIES`, `INSTALL_TIMEOUT` polled every 2s). Only diverge where iOS can't do the same, and say why in one line. |
| **The app is installed before the run** | The runner installs the target app first, on both platforms | "Not installed" is an error with a clear message, never a step. No TestFlight / Play Store flows inside a case. Checking it's the *right* build (`EXPECT_VERSION`) is still the harness's job. |
| **Guard destructive steps with `ui_tap_req` / `ios_tap_req`** | A missed tap has to stop the case, not carry on against the wrong screen | Use `ui_tap_when` only where a control being absent is itself a valid state |
| **Get speed from `DELAY_SCALE`, not shorter settles** | The state readers decide from a snapshot; too short a settle reads the previous screen | Don't trim `NAP_*`, and don't set `NAP_MAX` for the Magisk cases |
| **Don't ask what can be observed** | If the operator answers, the result depends on who is reading | Read it (lockdown, inventory, process list), or print the evidence into the log |
| **A tap must prove it landed** | Some taps report OK and do nothing (the file picker did this) | Check the effect: the screen changed, the picker closed, the app came to the front |

## 4. To-do

| Item | Status | Next step |
|---|---|---|
| iOS case 5: choosing the dylib in the file picker | **In progress.** Committed, marked UNFINISHED. The file gets ticked, but the picker stays open after Open, so the file never reaches TrollFools. | Debug on the phone: confirm the tick registers in the picker's selection before Open is tapped. The latest change (select through `didSelectItemAtIndexPath:` alone) is not yet verified. |
| **Android case 6: Virtual Environment** | **Todo.** Not working at all; don't use it yet. The script still appears in the runner's menu. | Find out where it fails, then fix it |
| **iOS case 1: Bootstrap + roothide** | **Todo** | • Confirm frida-server runs under roothide, because the tap layer depends on it<br>• Decide what the case *sets* and what it only *verifies*, following Android 1–3: read the state, change what differs, re-verify |
| **iOS case 2: Dopamine + vnodebypass** | **Todo** | **vnodebypass blocks every frida injection** (measured), so nothing frida-driven can run once it's on. Order: grant permissions (`ios_grant`) → turn on vnodebypass last → launch the app. The reopen loop must not need frida. The case should end by telling the operator to turn vnodebypass off. |
| **iOS case 3: palera1n + Shadow** | **Todo** | Confirm frida-server runs on palera1n; decide what to set vs. verify, same as case 1 |
| **iOS case 6: Hook** | **Todo** | • Mirror Android case 4: `HOOK_DIR`, `MODE` spawn/attach, and replaying the hook without restarting the server<br>• Caveat: after frida detaches, the app can crash on its next ObjC exception. That crash comes from frida, **not from RASP**, so kill the app and relaunch it cleanly before reading a verdict. |
| **Evidence bundles for Android** | **Done (live-validated home-to-launch flow on Case 5).** All Android cases 1–8 write opt-in `RECORD=1` bundles: screenrecord starts from the home screen before the target is opened by package name (`monkey -p`), so home, splash and any startup crash are captured (no foreground wait/guard); held to `EVIDENCE_MIN_SECONDS` (≥10s) and `EVIDENCE_POST_LAUNCH_SECONDS` (≥8s via `launch-mark`) + checkpoint screenshots. A static screen can produce a 0-duration MP4, so periodic `screencap` frames are captured during recording and `_ensure_video()` rebuilds the video with host `ffmpeg` when the MP4 is shorter than `EVIDENCE_MIN_SECONDS` (recorded in `meta["video_fallback"]`/report; warns and keeps original if `ffmpeg` missing). Includes logcat/snapshots, structured root & module setup (`root_state.{json,txt}`, expected vs observed for cases 1–3), case setup, auto-granted runtime permissions with raw proof (`permissions_after_dumpsys.txt`, `appops_after.txt`), meta/report/SHA. Secure/`FLAG_SECURE` mode was removed (devices are already bypassed). Harness-installed packages are uninstalled only after all selected scenarios finish (`KEEP_INSTALLED=1` opts out). | • Remaining optional: KernelSU Next module install, restore baseline after session, iOS capture (QuickTime/USB/ffmpeg)<br>• Live-validate home-to-launch evidence on other cases (1–4, 6–8)<br>• Keep opt-in and print `evidence: on`, since recording itself can be detected |
| Isolated host environment (`bst-env/`) + setup/check commands | **Done.** `setup-env.sh` builds `bst-env/venv` (frida, frida-tools, uiautomator2, android-unpinner incl. aapt2), fetches platform-tools when adb is absent, and `check` reports host + attached-device readiness (MT Manager, root manager, target apps, module zips, frida-server match, virtual apps, emulator/AVD) without mutating the device. Bundle exposes `setup-env` / `check` with `bst-env/` beside the bundle. | Live-validate `check` on a freshly wiped device when available; keep KernelSU note honest |
| Which device runs which jailbreak | Open | Probably one phone per jailbreak: Dopamine is the current test iPhone (iOS 16.0), and palera1n only runs on checkm8 devices (A11 or older) |
| `lib/base.sh:56`: `clean_path` drops every backslash | Known shortcut | Fix only if a path with a real backslash ever shows up |
| `lib/ios/js/uitree.js:534`: the window list scans the heap on every call | Known shortcut | If dumps get slow on a big app, only scan when the app's own window list looks empty |

## 5. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| frida fails on **every** app at once ("refused to load frida-agent"), the crash report says `KERN_CODESIGN_ERROR`, but `/var/jb` binaries still spawn | **vnodebypass is on**, for example left on after iOS case 2 | Turn vnodebypass off. Check this **first**. |
| iPhone is in Safe Mode after a run | Something injected SpringBoard | See rule 3.1; find what attached to SpringBoard |
| A tool app (Settings, TrollFools) crashes a while after a run | Same stale hook left by a frida detach | Expected for tool apps; restart the app |
| Cases 1–3 stop with "module not found" | Your Magisk build uses a different module id/title | Set `MOD_ZNEXT` / `MOD_LSPOSED` (id or title). Built-in aliases cover Zygisk Next and LSPosed/Vector |
| Magisk state is read wrong, or results are flaky | Settles too short for this device | Set `DELAY_SCALE=2` and leave `NAP_MAX` unset |
| "No third-party package matches" | Wrong `TARGET_PREFIX`, or the app isn't installed | Check the prefix; install the app first |
| frida/android-unpinner missing, or a moved venv reports "will not run"/STALE | `bst-env/` not created yet, or copied/moved from another machine | Run `./setup-env.sh` (`./bst-tools.sh setup-env` for the bundle). Do not move or `--clear` a venv; rebuild it if moved. |
| `check` shows a root manager other than Magisk (KernelSU/APatch) | Cases 1–3 use Magisk CLI/files and require Magisk | Use a Magisk-family device for cases 1–3, or extend the state engine |
| Cases 1–3 stop as `UNKNOWN` for a missing module | Required Zygisk Next / LSPosed absent and no matching `.zip` in `modules/` | Drop the module `.zip` in `modules/` (see `check` count) and rerun |
| `check` warns frida-server mismatch | `/data/local/tmp` has no `frida-server-<env frida version>-android-<abi>` | Push the matching frida-server build (the expected filename is printed) |
| iOS prints `verify: UNAVAILABLE` | No libimobiledevice, or devicectl on iOS < 17 | `brew install libimobiledevice ideviceinstaller` |
| iOS case 5: "the picker's folder has no .dylib" | The dylib isn't in the folder the picker opens | Put it there and run again |
| Buttons not found on some device | The device isn't in English | Switch the device language to English |
| Permission or Location Accuracy prompt still appears over the app | A permission wasn't in the runtime/appop set, `AUTO_GRANT=0`, the device location service is off, or the GMS `LocationSettingsCheckerActivity` prompt appeared before the tap | Check `logs/permissions.txt`, `logs/permissions_after_dumpsys.txt`, `logs/appops_after.txt` / `meta["permissions"]`; the dialog fallback taps allow buttons and accepts Location Accuracy ("Turn on"). Set `AUTO_GRANT=1` |
