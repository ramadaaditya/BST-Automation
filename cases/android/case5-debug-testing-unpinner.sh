#!/usr/bin/env bash
# NAME: Case 5 — Debug Testing (android-unpinner)
# Pull the target app's APK off the device with MT Manager, unpin/patch it to be
# debuggable with android-unpinner, then install the patched build over adb and open it.
#   Uses DEV_SERIAL (+ TARGET_PKG) exported by run-scenarios.sh.
#   env: USE_VENV=1|0   UNPINNER=<path-or-dir>   MT_PKG=<pkg, default bin.mt.plus>
#        APK_SOURCE=auto|manual   skip the source prompt.
#        APK=<path.apk>           provide a local APK (implies manual; skips extraction).
#
# Notes:
#  * Auto mode extracts the APK from the device with MT Manager (must be LOGGED IN; the
#    script exits if it sees "Not logged in"). Split bundles (.apks) are converted to a
#    single apk via MT Manager's "Convert to apk". The APK lands in fridaenv/.
#  * Only `android-unpinner patch-apks` is used: it creates <name>.unpinned.apk without
#    touching the device. `all` would also install and inject Frida gadget when a device
#    happens to be connected; the install and launch below stay under this case's control.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/../../lib/android/common.sh"                      # adbx(), launch(), ui_dump(), $UI_XML, LIB
source "$HERE/../../lib/android/mtmanager.sh"                    # MT Manager helpers: mt_launch_fresh/login/extract/convert
# FRIDAENV comes from lib/base.sh via common.sh.
detect_size          # mtmanager.sh locates MT Manager's bars by fractions of W/H

# Resolve a runnable android-unpinner from a user-supplied path/dir, else auto-detect.
resolve_unpinner() {
  local in c
  in="$(clean_path "${1:-}")"
  if [ -n "$in" ]; then
    if [ -d "$in" ]; then
      for c in "$in/bin/android-unpinner" "$in/android-unpinner"; do
        [ -f "$c" ] && [ -x "$c" ] && { echo "$c"; return 0; }
      done
      return 1
    fi
    [ -f "$in" ] && [ -x "$in" ] && { echo "$in"; return 0; }
    return 1
  fi
  c="$(command -v android-unpinner 2>/dev/null || true)"; [ -n "$c" ] && { echo "$c"; return 0; }
  [ -f "$FRIDAENV/bin/android-unpinner" ] && [ -x "$FRIDAENV/bin/android-unpinner" ] && { echo "$FRIDAENV/bin/android-unpinner"; return 0; }
  return 1
}

detect_package() {   # <unpinner-cmd> <apk> -> prints the package id (for manual mode)
  "$1" package-name "$2" 2>/dev/null | tr -d '\r' \
    | grep -oE '[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+' | tail -1
}

# extract_apk <pkg> : extract via MT Manager (shared helpers), resolve a single .apk
# (converting a .apks bundle), pull it into fridaenv/. Sets EXTRACTED to the local path.
extract_apk() {
  local pkg="$1" dev_apk
  mt_launch_fresh || exit 1
  mt_require_login || exit 1
  mt_extract "$pkg" || exit 1                 # -> MT_APK_PATH (Info alert left open)
  case "$MT_APK_PATH" in
    *.apk)  mt_info_close; dev_apk="$MT_APK_PATH" ;;
    *.apks) mt_convert_apks "$MT_APK_PATH" || exit 1; dev_apk="$CONVERTED" ;;
    *) echo "!! unexpected extract type: $MT_APK_PATH" >&2; exit 1 ;;
  esac
  mt_pull "$dev_apk" || exit 1          # -> Automation/extracted/ (shared destination)
  EXTRACTED="$PULLED"
}

# --- 1) Python environment (android-unpinner only runs inside the venv) --------
ans="${USE_VENV:-}"
if [ -z "$ans" ]; then
  # Auto-detect: use the fridaenv venv when it exists, otherwise rely on PATH.
  if [ -f "$FRIDAENV/bin/activate" ]; then ans=y; else ans=n; fi
fi
case "$ans" in
  n|N|0) echo "   not using venv — will auto-detect android-unpinner on PATH / in fridaenv." ;;
  *)
    [ -f "$FRIDAENV/bin/activate" ] || { echo "   venv activate not found: $FRIDAENV/bin/activate" >&2; exit 1; }
    # shellcheck disable=SC1091
    source "$FRIDAENV/bin/activate"
    echo "   venv active: ${VIRTUAL_ENV:-$FRIDAENV}"
    ;;
esac

# --- 2) android-unpinner location (blank = auto-detect) -----------------------
UIN="${UNPINNER:-}"
UNPINNER_CMD="$(resolve_unpinner "$UIN")" || {
  echo "!! android-unpinner not found${UIN:+ at: $UIN} — put it on PATH or in $FRIDAENV/bin, or set UNPINNER." >&2
  exit 1
}
echo "   using: $UNPINNER_CMD"

# --- 3) APK source: auto-extract from the device, or a manual local path ------
# APK=<file> env implies manual; APK_SOURCE=auto|manual skips the prompt.
APK="$(clean_path "${APK:-}")"
SRC="${APK_SOURCE:-}"
[ -n "$APK" ] && SRC=manual
# Enter takes the default (auto). An unrecognised answer is asked again rather than
# falling through to auto, so a typo cannot start pulling a 100 MB+ APK off the phone.
# Case 8 asks this the same way; keep the two in step.
while [ -z "$SRC" ]; do
  read -rp "3) APK source — [A]uto-extract via MT Manager, or [m]anual local path? [A/m]: " SRC \
    || { echo; echo "!! no APK source chosen." >&2; exit 1; }
  case "$SRC" in
    ''|a|A|auto|Auto)     SRC=auto ;;
    m|M|manual|Manual)    SRC=manual ;;
    *) echo "   answer A or m." >&2; SRC="" ;;
  esac
done
case "$SRC" in
  m|M|manual|Manual)
    if [ -z "$APK" ]; then read -rp "   path to the APK (.apk): " APK; APK="$(clean_path "$APK")"; fi
    [ -n "$APK" ] || { echo "!! APK path is required." >&2; exit 1; }
    [ -f "$APK" ] || { echo "!! not a file: $APK" >&2; exit 1; }
    case "$APK" in *.apk|*.APK) : ;; *) echo "!! '$APK' is not a .apk file." >&2; exit 1 ;; esac
    PKG="$(detect_package "$UNPINNER_CMD" "$APK")"; [ -n "$PKG" ] || PKG="${TARGET_PKG:-}"
    [ -n "$PKG" ] || { echo "!! could not determine the package id from the APK." >&2; exit 1; }
    echo "   manual APK: $APK   (package $PKG)" ;;
  *)
    PKG="${TARGET_PKG:-}"
    if [ -z "$PKG" ]; then read -rp "   target app package id to extract: " PKG; fi
    [ -n "$PKG" ] || { echo "!! package id is required for extraction." >&2; exit 1; }
    echo "   auto-extracting $PKG from $DEV_SERIAL via MT Manager ..."
    extract_apk "$PKG"
    APK="$EXTRACTED" ;;
esac
echo "   APK: $APK"

evidence_start "Case 5 — Debug Testing (android-unpinner)" "$PKG"
evidence_setup "patch_tool=android-unpinner patch-apks" "apk_source=$SRC" "apk=$(basename "$APK")"
evidence_note "APK=$APK package=$PKG"

# --- 5) run `android-unpinner patch-apks` (local patch only; device untouched) --
echo "4) patching locally: $(basename "$UNPINNER_CMD") patch-apks \"$APK\""
if evidence_active; then
  "$UNPINNER_CMD" patch-apks "$APK" 2>&1 | tee -a "$EVIDENCE_DIR/logs/build_tools.log" || true
else
  "$UNPINNER_CMD" patch-apks "$APK" || true
fi
UNPINNED="${APK%.*}.unpinned.${APK##*.}"             # foo.apk -> foo.unpinned.apk
[ -f "$UNPINNED" ] || { echo "!! patched APK was not produced: $UNPINNED" >&2; exit 1; }
echo "   patched APK ready: $UNPINNED"
evidence_setup "patched_apk=$(basename "$UNPINNED")" "install_method=adb install --no-incremental"
evidence_note "patched APK=$UNPINNED"

# --- 6) on the device: uninstall the same package if present ------------------
echo "5) checking $DEV_SERIAL for $PKG ..."
if [ -n "$(adbx shell pm path --user current "$PKG" 2>/dev/null | tr -d '\r')" ]; then
  echo "   present — uninstalling ..."
  adbx uninstall "$PKG" >/dev/null 2>&1 && echo "   uninstalled." || echo "   WARN: uninstall failed (continuing)."
else
  echo "   not installed — continuing."
fi

# --- 7) install the patched APK via adb ---------------------------------------
echo "6) installing the patched APK via adb ..."
if adbx install --no-incremental "$UNPINNED" || adbx install "$UNPINNED"; then
  echo "   installed $PKG (patched/debuggable) on $DEV_SERIAL."
  record_installed_pkg "$PKG" "case5 patched build (android-unpinner)"
  evidence_checkpoint patched_installed "patched/debuggable build installed: $PKG"
else
  echo "!! adb install failed." >&2
  exit 1
fi

# --- 8) open the app ----------------------------------------------------------
echo "7) opening $PKG ..."
wake
grant_app_permissions "$PKG"
launch_target_evidence "$PKG"
if evidence_active; then
  nap_long 3
  dismiss_permission_dialogs "$PKG"
  evidence_checkpoint app_launched "patched/debuggable build launched: $PKG"
else
  nap "$NAP_SHORT"
  dismiss_permission_dialogs "$PKG"
fi
evidence_finalize completed "android-unpinner patched/debuggable build installed and launched (package $PKG)"

reopen_loop "$PKG"
echo "case5 (Debug Testing — android-unpinner) done on $DEV_SERIAL"
exit 0
