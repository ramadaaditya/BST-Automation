#!/usr/bin/env bash
# setup-env.sh — isolated host environment for the BST suite in ONE gitignored directory.
#
#   ./setup-env.sh            create ./bst-env/venv, install Python tools, fetch adb if missing
#   ./setup-env.sh check      non-mutating report: host env + attached device readiness
#   ./setup-env.sh run        run ./run-scenarios.sh with this environment
#
# The bundle exposes the same three commands:
#   ./bst-tools.sh setup-env | ./bst-tools.sh check | ./bst-tools.sh
#
# Everything installed here stays inside $BST_ENV (default ./bst-env beside this suite, or
# beside bst-tools.sh in the bundle). Python packages installed into venv:
#   frida, frida-tools         case 4 / iOS tap layer
#   uiautomator2               fast UI hierarchy dumps for every Android case
#   android-unpinner           case 5 (also supplies aapt2 for cases 7/8)
# If adb is not on PATH, Android platform-tools are downloaded into platform-tools/.
#
# ffmpeg (evidence static-screen fallback) and the Android emulator + AVD (case 8) are
# host tools this script only reports; it never installs them system-wide.
#
# Env overrides: BST_ENV, BST_PYTHON, UNPINNER_SOURCE (git URL or local checkout),
#                TARGET_PREFIX, TARGET_PKG, HOOK_DIR, MT_PKG, SERVER_DIR.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC1091
. "$HERE/lib/base.sh"

VENV="$BST_ENV/venv"
UNPINNER_SOURCE="${UNPINNER_SOURCE:-git+https://github.com/mitmproxy/android-unpinner.git}"
MT_PKG="${MT_PKG:-bin.mt.plus}"

if [ -n "${BST_BUNDLE:-}" ]; then
  SETUP_CMD="$BST_BUNDLE setup-env"
  CHECK_CMD="$BST_BUNDLE check"
  RUN_CMD="$BST_BUNDLE"
else
  SETUP_CMD="./setup-env.sh"
  CHECK_CMD="./setup-env.sh check"
  RUN_CMD="./run-scenarios.sh"
fi

_row() { printf "  %-18s %s\n" "$1" "$2"; }
_die() { echo "!! $*" >&2; exit 1; }

_usage() {
  cat <<EOF
Usage: $0 [setup|check|run]

  setup   create $VENV, install frida/frida-tools/uiautomator2/android-unpinner,
          and fetch Android platform-tools into $BST_ENV if adb is missing (default)
  check   report host environment and attached Android device readiness
  run     run $HERE/run-scenarios.sh with this environment
EOF
}

_find_python() {
  local c p
  for c in "${BST_PYTHON:-}" python3 python3.15 python3.14 python3.13 python3.12 python3.11 python3.10 python; do
    [ -n "$c" ] || continue
    case "$c" in
      /*) p="$c" ;;
      *)  p="$(command -v "$c" 2>/dev/null || true)" ;;
    esac
    [ -n "$p" ] && [ -x "$p" ] || continue
    if "$p" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
      printf '%s' "$p"
      return 0
    fi
  done
  return 1
}

_find_adb() {
  local c
  if command -v adb >/dev/null 2>&1; then command -v adb; return 0; fi
  for c in "$BST_ENV/platform-tools/platform-tools/adb" \
           "$BST_ENV/platform-tools/adb" \
           "${ANDROID_HOME:-}/platform-tools/adb" \
           "${ANDROID_SDK_ROOT:-}/platform-tools/adb" \
           "$HOME/Library/Android/sdk/platform-tools/adb" \
           "$HOME/Android/Sdk/platform-tools/adb"; do
    case "$c" in /platform-tools/adb) continue ;; esac
    [ -x "$c" ] && { printf '%s' "$c"; return 0; }
  done
  return 1
}

_find_emulator() {
  local c
  if command -v emulator >/dev/null 2>&1; then command -v emulator; return 0; fi
  for c in "${ANDROID_HOME:-}/emulator/emulator" \
           "${ANDROID_SDK_ROOT:-}/emulator/emulator" \
           "$HOME/Library/Android/sdk/emulator/emulator" \
           "$HOME/Android/Sdk/emulator/emulator"; do
    case "$c" in /emulator/emulator) continue ;; esac
    [ -x "$c" ] && { printf '%s' "$c"; return 0; }
  done
  return 0
}

_shq() { local s="$1" q="'"; printf "'%s'" "${s//$q/$q\\$q$q}"; }

_list_has() {   # _list_has <newline list> <exact line>
  printf '%s\n' "$1" | grep -Fx "$2" >/dev/null 2>&1
}

_download_adb() {
  local os url zipdir tmpzip
  case "$(uname -s)" in
    Darwin) os=darwin ;;
    Linux)  os=linux ;;
    *) echo "!! platform-tools download: unsupported OS $(uname -s) — install adb manually." >&2; return 1 ;;
  esac
  command -v curl >/dev/null 2>&1 || { echo "!! curl is required to fetch platform-tools." >&2; return 1; }
  command -v unzip >/dev/null 2>&1 || { echo "!! unzip is required to unpack platform-tools." >&2; return 1; }
  url="https://dl.google.com/android/repository/platform-tools-latest-${os}.zip"
  zipdir="$BST_ENV/platform-tools"
  tmpzip="$zipdir/.platform-tools.zip"
  mkdir -p "$zipdir" || return 1
  echo "  downloading $url ..."
  if ! curl -fL --retry 3 --connect-timeout 20 -o "$tmpzip" "$url"; then
    rm -f "$tmpzip"
    return 1
  fi
  if ! unzip -q -o "$tmpzip" -d "$zipdir"; then
    rm -f "$tmpzip"
    return 1
  fi
  rm -f "$tmpzip"
  [ -x "$zipdir/platform-tools/adb" ]
}

_pip_install() {
  local what="$1"; shift
  echo "  installing $what ..."
  if ! "$VENV/bin/python" -m pip install --disable-pip-version-check --no-input "$@" >>"$BST_ENV/setup.log" 2>&1; then
    echo "!! pip install failed for $what — last lines of $BST_ENV/setup.log:" >&2
    tail -n 25 "$BST_ENV/setup.log" >&2 || true
    return 1
  fi
}

_check_packages() {
  "$VENV/bin/python" -c 'import frida, uiautomator2' >/dev/null 2>&1 || return 1
  "$VENV/bin/frida" --version >/dev/null 2>&1 || return 1
  "$VENV/bin/android-unpinner" --help >/dev/null 2>&1 || return 1
  "$VENV/bin/python" - <<'PY' >/dev/null 2>&1
import sys
from pathlib import Path
import android_unpinner
platform = "darwin" if sys.platform == "darwin" else "linux"
path = Path(android_unpinner.__file__).parent / f"vendor/build_tools/{platform}/aapt2"
raise SystemExit(0 if path.is_file() else 1)
PY
}

_setup_env() {
  local py adb_bin missing=0
  echo "== BST isolated environment =="
  _row "env dir" "$BST_ENV"
  mkdir -p "$BST_ENV"

  if [ -x "$VENV/bin/python" ] && ! "$VENV/bin/python" -c 'import sys' >/dev/null 2>&1; then
    _die "existing venv at $VENV does not run (moved/broken). Remove $VENV (or the whole $BST_ENV) and rerun $SETUP_CMD."
  fi
  if [ ! -x "$VENV/bin/python" ]; then
    py="$(_find_python)" || _die "Python 3.10+ not found. Install Python 3.10+ or set BST_PYTHON=/path/to/python3."
    echo "  creating venv with $py ($("$py" --version 2>&1)) ..."
    "$py" -m venv "$VENV" || _die "could not create venv at $VENV"
  else
    py="$VENV/bin/python"
    echo "  reusing venv ($("$py" --version 2>&1))"
  fi
  _row "python" "$("$py" --version 2>&1) ($py)"

  : >"$BST_ENV/setup.log"
  _pip_install "frida + frida-tools + uiautomator2" frida frida-tools uiautomator2 || missing=1
  case "$UNPINNER_SOURCE" in
    git+*|http://*|https://*)
      command -v git >/dev/null 2>&1 || {
        echo "!! git is required to install android-unpinner from $UNPINNER_SOURCE" >&2
        echo "   install git, or set UNPINNER_SOURCE=/path/to/android-unpinner checkout" >&2
        missing=1
      } ;;
  esac
  if [ "$missing" = 0 ]; then
    _pip_install "android-unpinner" "$UNPINNER_SOURCE" || missing=1
  fi
  if [ "$missing" = 0 ] && ! _check_packages; then
    echo "!! packages were installed but did not verify (frida/uiautomator2/android-unpinner/aapt2)." >&2
    missing=1
  fi

  if adb_bin="$(_find_adb)"; then
    _row "adb" "$adb_bin ($("$adb_bin" version 2>/dev/null | head -n1 || true))"
  else
    echo "  adb not found — fetching Android platform-tools into $BST_ENV/platform-tools ..."
    if _download_adb && adb_bin="$(_find_adb)"; then
      _row "adb" "$adb_bin ($("$adb_bin" version 2>/dev/null | head -n1 || true))"
    else
      echo "!! could not obtain adb. Install Android platform-tools and put adb on PATH." >&2
      missing=1
    fi
  fi

  local ff
  ff="$(command -v ffmpeg 2>/dev/null || true)"
  if [ -n "$ff" ]; then _row "ffmpeg" "optional — $ff"; else
    _row "ffmpeg" "optional — missing (static-screen evidence fallback needs it; brew/apt install ffmpeg)"
  fi

  echo
  if [ "$missing" != 0 ]; then
    echo "!! environment is incomplete — fix the errors above, then rerun $SETUP_CMD" >&2
    exit 1
  fi
  echo "== ready =="
  _row "env" "$BST_ENV"
  echo "  Next:"
  echo "    $CHECK_CMD"
  echo "    $RUN_CMD"
}

# --- check: host --------------------------------------------------------------
check_host() {
  local fail=0 v py adb_bin ff emu avds mod hooks out
  echo "== host environment =="
  _row "env dir" "$BST_ENV"

  py="$(command -v python3 2>/dev/null || command -v python 2>/dev/null || true)"
  if [ -n "$py" ]; then
    _row "python3" "$("$py" --version 2>&1) ($py)"
  else
    _row "python3" "MISSING — helper scripts require it"
    fail=1
  fi

  if [ -x "$VENV/bin/python" ] && "$VENV/bin/python" -c 'import sys' >/dev/null 2>&1; then
    _row "python venv" "ok ($("$VENV/bin/python" --version 2>&1))"
  else
    _row "python venv" "MISSING — run $SETUP_CMD"
    fail=1
  fi

  FRIDA_VER=""
  if [ -x "$VENV/bin/frida" ] && out="$("$VENV/bin/frida" --version 2>/dev/null)"; then
    FRIDA_VER="$out"
    _row "frida" "$out (case 4 / iOS taps)"
  elif command -v frida >/dev/null 2>&1 && out="$(frida --version 2>/dev/null)"; then
    FRIDA_VER="$out"
    _row "frida" "$out on PATH — not in isolated env"
  else
    _row "frida" "MISSING — case 4 only; run $SETUP_CMD"
    fail=1
  fi

  if [ -x "$VENV/bin/python" ] && out="$("$VENV/bin/python" -c 'import importlib.metadata as m; print(m.version("uiautomator2"))' 2>/dev/null)"; then
    _row "uiautomator2" "$out"
  else
    _row "uiautomator2" "MISSING — UI steps fall back to slow dumps; run $SETUP_CMD"
    fail=1
  fi

  if [ -x "$VENV/bin/android-unpinner" ] && "$VENV/bin/android-unpinner" --help >/dev/null 2>&1; then
    out="$("$VENV/bin/python" -c 'import importlib.metadata as m; print(m.version("android-unpinner"))' 2>/dev/null || true)"
    local aapt
    aapt="$("$VENV/bin/python" - <<'PY' 2>/dev/null || true
import sys
from pathlib import Path
import android_unpinner
platform = "darwin" if sys.platform == "darwin" else "linux"
print(Path(android_unpinner.__file__).parent / f"vendor/build_tools/{platform}/aapt2")
PY
)"
    if [ -n "$aapt" ] && [ -x "$aapt" ]; then
      _row "android-unpinner" "${out:-installed} (case 5; aapt2 $aapt)"
    else
      _row "android-unpinner" "${out:-installed} — packaged aapt2 missing (re-run $SETUP_CMD)"
      fail=1
    fi
  else
    _row "android-unpinner" "MISSING — case 5 (also supplies aapt2); run $SETUP_CMD"
    fail=1
  fi

  if adb_bin="$(_find_adb)"; then
    ADB="$adb_bin"
    _row "adb" "$adb_bin ($("$adb_bin" version 2>/dev/null | head -n1 || true))"
  else
    ADB=""
    _row "adb" "MISSING — run $SETUP_CMD or install platform-tools"
    fail=1
  fi

  ff="$(command -v ffmpeg 2>/dev/null || true)"
  if [ -n "$ff" ]; then
    _row "ffmpeg" "ok ($ff; static-screen evidence fallback)"
  else
    _row "ffmpeg" "optional — missing (video keeps original MP4 if screenrecord is too short)"
  fi

  emu="$(_find_emulator || true)"
  if [ -n "$emu" ]; then
    avds="$("$emu" -list-avds 2>/dev/null | grep -c . || true)"
    if [ "$avds" -gt 0 ]; then
      _row "emulator" "$emu ($avds AVD: $("$emu" -list-avds 2>/dev/null | tr '\n' ' '))"
    else
      _row "emulator" "$emu — no AVD created (case 8 needs one)"
    fi
  else
    _row "emulator" "optional — missing (case 8 only)"
  fi

  local mod_dir="$MODULE_DIR" mod_count=0
  if [ -d "$mod_dir" ]; then
    mod_count="$(find "$mod_dir" -maxdepth 1 -type f -name '*.zip' 2>/dev/null | grep -c . || true)"
  fi
  _row "modules" "$mod_count .zip in $mod_dir (cases 1–3 auto-install)"

  hooks=()
  if [ -n "${HOOK_DIR:-}" ]; then
    hooks+=("$HOOK_DIR")
  else
    for out in "$BST_ENV/Hooking" "$BST_AUTOMATION/Hooking" "${BST_LAUNCH_DIR:-}/Hooking" "$PWD/Hooking"; do
      [ -n "$out" ] && [ -d "$out" ] || continue
      case " ${hooks[*]-} " in *" $out "*) continue ;; esac
      hooks+=("$out")
    done
  fi
  local hook_hits=""
  if [ "${#hooks[@]}" -gt 0 ]; then
    for out in "${hooks[@]}"; do
      if ls "$out"/*.js >/dev/null 2>&1; then
        hook_hits="${hook_hits:+$hook_hits, }$out ($(ls "$out"/*.js 2>/dev/null | grep -c . || true) .js)"
      fi
    done
  fi
  if [ -n "$hook_hits" ]; then
    _row "hooks" "$hook_hits"
  else
    _row "hooks" "none found — place .js in $BST_ENV/Hooking or Hooking/ beside the suite, or set HOOK_DIR (case 4)"
  fi
  return "$fail"
}

# --- check: device ------------------------------------------------------------
_device_info() {   # <adb> <serial> <prop>
  "$1" -s "$2" shell "getprop $3" 2>/dev/null | tr -d '\r' | head -n1
}

check_device() {
  local raw s st unauth=0 offline=0 ready=() i=0
  echo
  echo "== attached Android devices =="
  if [ -z "${ADB:-}" ] || [ ! -x "$ADB" ]; then
    echo "  skipped — adb is missing."
    return 0
  fi
  raw="$("$ADB" devices 2>/dev/null | tr -d '\r' | awk 'NR>1 && NF>=2 {print $1 "\t" $2}' || true)"
  while IFS=$'\t' read -r s st; do
    [ -n "$s" ] || continue
    case "$st" in
      device) ready+=("$s") ;;
      unauthorized) unauth=$((unauth + 1)) ;;
      offline) offline=$((offline + 1)) ;;
    esac
  done <<EOF
$raw
EOF
  if [ "$unauth" -gt 0 ]; then
    echo "  $unauth device(s) unauthorized — unlock the new device, enable USB debugging, and tap"
    echo "  \"Allow USB debugging\" (Always allow from this computer), then rerun $CHECK_CMD."
  fi
  if [ "$offline" -gt 0 ]; then
    echo "  $offline device(s) offline — reconnect USB/network debugging or run: adb reconnect offline"
  fi
  if [ "${#ready[@]}" -eq 0 ]; then
    if [ "$unauth" -eq 0 ] && [ "$offline" -eq 0 ]; then
      echo "  none attached — connect a device with USB debugging authorized."
    fi
    echo "  Without a ready device only case 8 (manual local APK on an emulator) can run."
    return 0
  fi

  for s in "${ready[@]}"; do
    i=$((i + 1))
    local model release sdk abi packages third mt_present mg_mgr="" ksu_mgr="" ap_mgr="" su_path root_note
    local target_state target_names target_count
    local server_dir listing frida_state arch expected
    local vapps_missing=""

    model="$(_device_info "$ADB" "$s" ro.product.model)"
    release="$(_device_info "$ADB" "$s" ro.build.version.release)"
    sdk="$(_device_info "$ADB" "$s" ro.build.version.sdk)"
    abi="$(_device_info "$ADB" "$s" ro.product.cpu.abi)"
    [ -n "$model" ] || model="Android device"
    [ -n "$abi" ] || abi="$(_device_info "$ADB" "$s" ro.product.cpu.abilist | cut -d, -f1)"

    packages="$("$ADB" -s "$s" shell pm list packages 2>/dev/null | tr -d '\r' | sed -n 's/^package://p' || true)"
    third="$("$ADB" -s "$s" shell pm list packages -3 --user current 2>/dev/null | tr -d '\r' | sed -n 's/^package://p' || true)"
    if [ -z "$packages" ] && [ -z "$third" ]; then
      echo "  device $i: $model (Android $release, SDK ${sdk:-?}, $abi) — adb answered but package listing failed"
      continue
    fi

    echo "  device $i: $model (Android $release, SDK ${sdk:-?}, $abi)"
    echo "    -- prerequisites --"

    if _list_has "$packages" "$MT_PKG"; then
      _row "MT Manager" "installed ($MT_PKG) — login cannot be read over adb; ensure it is logged in"
    else
      _row "MT Manager" "MISSING ($MT_PKG) — install + log in; cases 4/5/7/8-auto need it"
    fi

    for pkg in com.topjohnwu.magisk io.github.vvb2060.magisk io.github.huskydg.magisk io.github.x0eg0.magisk; do
      _list_has "$packages" "$pkg" && mg_mgr="${mg_mgr:+$mg_mgr, }$pkg"
    done
    for pkg in me.weishu.kernelsu com.rifsxd.ksunext me.weishu.kernelsu.next; do
      _list_has "$packages" "$pkg" && ksu_mgr="${ksu_mgr:+$ksu_mgr, }$pkg"
    done
    _list_has "$packages" me.bmax.apatch && ap_mgr="me.bmax.apatch"
    su_path="$("$ADB" -s "$s" shell 'command -v su 2>/dev/null || for p in /system/bin/su /system/xbin/su /sbin/su /data/adb/ksu/bin/su; do [ -x "$p" ] && { echo "$p"; break; }; done' 2>/dev/null | tr -d '\r' | head -n1 || true)"
    if [ -n "$mg_mgr" ] || [ -n "$ksu_mgr" ] || [ -n "$ap_mgr" ]; then
      root_note=""
      [ -n "$mg_mgr" ] && root_note="Magisk manager: $mg_mgr"
      [ -n "$ksu_mgr" ] && root_note="${root_note:+$root_note; }KernelSU manager: $ksu_mgr"
      [ -n "$ap_mgr" ] && root_note="${root_note:+$root_note; }APatch: $ap_mgr"
      _row "root manager" "$root_note"
      if [ -z "$mg_mgr" ]; then
        _row "root note" "cases 1–3 expect the Magisk CLI/files layout; case 4 needs working root + su"
      fi
    else
      _row "root manager" "none detected — cases 1–4 need root; cases 5–8 can run without root"
    fi
    if [ -n "$su_path" ]; then
      _row "su binary" "$su_path (working su is exercised when a case runs; not probed here)"
    else
      _row "su binary" "not found in shell PATH — cases 1–4 will fail unless root provides su"
    fi

    if [ -n "${TARGET_PKG:-}" ]; then
      if _list_has "$packages" "$TARGET_PKG"; then
        _row "target app" "$TARGET_PKG installed"
      else
        _row "target app" "$TARGET_PKG NOT installed — install it for cases 1–5,7 (case 8 can use a local APK)"
      fi
    elif [ -n "${TARGET_PREFIX:-}" ]; then
      target_names="$(printf '%s\n' "$third" | awk -v p="$TARGET_PREFIX" 'index($0, p) == 1' | LC_ALL=C sort -u)"
      target_count="$(printf '%s\n' "$target_names" | grep -c . || true)"
      if [ "$target_count" -gt 0 ]; then
        _row "target apps" "$target_count third-party matching '$TARGET_PREFIX*':"
        printf '%s\n' "$target_names" | sed 's/^/                     /'
      else
        _row "target apps" "none match '$TARGET_PREFIX*' — install the target app before running"
      fi
    else
      _row "target app" "not checked — set TARGET_PREFIX=... or TARGET_PKG=...; install the target first"
    fi

    local mod_dir="$MODULE_DIR" mod_count=0
    [ -d "$mod_dir" ] && mod_count="$(find "$mod_dir" -maxdepth 1 -type f -name '*.zip' 2>/dev/null | grep -c . || true)"
    if [ "$mod_count" -gt 0 ]; then
      _row "module zips" "$mod_count in $mod_dir"
    else
      _row "module zips" "0 in $mod_dir — cases 2/3 need Zygisk Next + LSPosed already installed or matching .zip"
    fi

    if [ -n "$FRIDA_VER" ]; then
      case "$abi" in
        arm64*) arch=arm64 ;;
        armeabi*|arm*) arch=arm ;;
        x86_64) arch=x86_64 ;;
        x86) arch=x86 ;;
        *) arch="$abi" ;;
      esac
      expected="frida-server-$FRIDA_VER-android-$arch"
      server_dir="${SERVER_DIR:-/data/local/tmp}"
      listing="$("$ADB" -s "$s" shell "ls $(_shq "$server_dir") 2>/dev/null" | tr -d '\r' | grep -i frida-server || true)"
      if printf '%s\n' "$listing" | grep -F "$FRIDA_VER" | grep -iq "$arch"; then
        frida_state="ok — server matching $FRIDA_VER ($arch) present"
      elif [ -n "$listing" ]; then
        frida_state="version/arch mismatch — push $expected into $server_dir"
      else
        frida_state="missing in $server_dir — push $expected (case 4)"
      fi
      _row "frida-server" "$frida_state"
    else
      _row "frida-server" "not checked — frida client missing"
    fi

    for pkg in com.polestar.super.clone com.lbe.parallel.intl com.gbox.android; do
      _list_has "$packages" "$pkg" || vapps_missing="${vapps_missing:+$vapps_missing, }$pkg"
    done
    if [ -z "$vapps_missing" ]; then
      _row "case 6 apps" "Super Clone + Parallel Space + GBox installed"
    else
      _row "case 6 apps" "missing: $vapps_missing (case 6 needs them)"
    fi

    echo "    -- case readiness --"
    if [ -z "$mg_mgr" ]; then
      echo "      cases 1-3  needs root + Magisk CLI — not detected"
    elif [ "$mod_count" -eq 0 ]; then
      echo "      cases 1-3  root detected; no local module .zip fallback if a required module is absent"
    else
      echo "      cases 1-3  root + module .zip store present; per-state checks run in the case"
    fi
    if [ -z "$su_path" ] || { [ -z "$mg_mgr" ] && [ -z "$ksu_mgr" ] && [ -z "$ap_mgr" ]; }; then
      echo "      case 4     needs root + MT Manager login + frida hooks + matching frida-server"
    else
      echo "      case 4     needs MT Manager login + frida hooks + matching frida-server (check above)"
    fi
    echo "      case 5     needs MT Manager login + target app installed; android-unpinner is checked above"
    echo "      case 6     needs Super Clone, Parallel Space and GBox installed; steps are manual"
    echo "      case 7     needs MT Manager login + target app installed"
    echo "      case 8     needs emulator + AVD (case 8 uses MT Manager for auto extraction; local APK needs none)"
  done

  cat <<'NOTE'

  A brand-new device must first: enable Developer options + USB debugging, authorize this
  Mac, install and log in to MT Manager, install root (Magisk/Alpha/Kitsune for cases 1–3),
  and install the target app under test (cases 1–5,7). Case 8 can use a local APK without
  a physical phone once an emulator + AVD exist. Locked devices are handled by the runner,
  which asks for the PIN only in-process.
NOTE
}

_check_env() {
  local rc=0
  check_host || rc=1
  check_device
  echo
  if [ "$rc" != 0 ]; then
    echo "!! host environment is incomplete — run $SETUP_CMD" >&2
    return 1
  fi
  echo "Host environment OK. Start the runner with: $RUN_CMD"
}

case "${1:-setup}" in
  ''|setup|--setup) _setup_env ;;
  check|doctor)     _check_env ;;
  run)              exec "$HERE/run-scenarios.sh" ;;
  -h|--help)        _usage ;;
  *) _usage >&2; exit 2 ;;
esac
