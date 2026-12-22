#!/usr/bin/env bash
# common.sh — shared helpers + the state engine for the scenario scripts.
# Requires DEV_SERIAL in env (run-scenarios.sh sets it).
#
# UI interaction is resolution-independent: elements are located in a live
# `uiautomator dump` by their text / resource-id (lib/android/py/uifind.py) and tapped at
# their real bounds, and toggle state is read from the node's `checked` attribute
# — no fixed pixel coordinates and no screenshot colour sampling. Swipes still use
# ratios (px/py) because a scroll gesture needs no precision.
#
# TIMING — every wait is tunable via env (speed runs up or slow them down):
#   DELAY_SCALE  multiplier for every short UI settle (nap). 1=normal, 0.5=half.
#                Even at 0 each settle is still floored to NAP_MIN so the UI never
#                gets a tap/dump with no settle at all. Default 1.
#   NAP_MIN      the floor every settle is clamped to. Default 0.3s.
#   NAP_SHORT NAP_MED NAP_NAV NAP_SCROLL  the per-action settle lengths.
#   NAP_MAX      optional cap per settle. Empty (default) = no cap. Do NOT set it for
#                cases 1-3: a too-short settle makes the next dump read the old screen.
#   OPEN_SETTLE  seconds of boot_id stability to watch for when opening Magisk (the
#                Zygisk second-boot guard). Lower = faster but less safe. Default 6, min 2.
#   SETTLE_NEED / SETTLE_MAX  post-reboot stability required / overall cap. Default 20 (min 6) / 200.
#   BOOT_POLL    poll interval for boot/stability loops. Default 2 (min 1).
#   TAP_RETRIES  ui_tap_when dump+retry attempts. Default 10 (min 3).
#   MAGISK_FG_TRIES  wait_magisk_fg attempts (x0.5s). Default 40 (min 10).
#   MAGISK_WATCH_ALWAYS  1 = full boot_id settle watch on every Magisk open (~15s each).
#                Default 0: armed only right after a reboot, which is the only time the
#                Zygisk post-enable restart can happen.

: "${DEV_SERIAL:?DEV_SERIAL not set — launch scenarios via run-scenarios.sh}"

LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # .../lib/android (its python is in py/)
. "$LIB/../base.sh"                                   # shared with iOS: BST_ROOT, FRIDAENV, pick_index, int_or
. "$LIB/cleanup.sh"                                  # cleanup registry shared with run-scenarios.sh

# Magisk module titles as shown on the Modules screen (override per device/version).
MOD_LSPOSED="${MOD_LSPOSED:-Zygisk - LSPosed}"
MOD_ZNEXT="${MOD_ZNEXT:-Zygisk Next}"
MODULE_INSTALLED=0

# --- tunable delays (seconds) — DELAY_SCALE, NAP_*, TAP_RETRIES and nap() live in base.sh
MAGISK_WATCH_ALWAYS="$(int_or "${MAGISK_WATCH_ALWAYS:-0}" 0 MAGISK_WATCH_ALWAYS)"  # 1 = settle watch on EVERY open
MAGISK_WATCH_ARMED=0                     # runtime: set by reboot_wait, cleared after a clean open
# Integer knobs: validate before clamping. `[ abc -lt 2 ]` fails rather than compares, and
# the old `2>/dev/null` swallowed that error and left the junk in place to detonate later
# inside arithmetic — killing the case under `set -e` with nothing printed.
OPEN_SETTLE="$(int_or "${OPEN_SETTLE:-3}" 3 OPEN_SETTLE)";     [ "$OPEN_SETTLE"     -lt 2  ] && OPEN_SETTLE=2
SETTLE_NEED="$(int_or "${SETTLE_NEED:-20}" 20 SETTLE_NEED)";   [ "$SETTLE_NEED"     -lt 6  ] && SETTLE_NEED=6
SETTLE_MAX="$(int_or "${SETTLE_MAX:-200}" 200 SETTLE_MAX)"
BOOT_POLL="$(int_or "${BOOT_POLL:-2}" 2 BOOT_POLL)";           [ "$BOOT_POLL"       -lt 1  ] && BOOT_POLL=1
MAGISK_FG_TRIES="$(int_or "${MAGISK_FG_TRIES:-40}" 40 MAGISK_FG_TRIES)"; [ "$MAGISK_FG_TRIES" -lt 10 ] && MAGISK_FG_TRIES=10

adbx() { command adb -s "$DEV_SERIAL" "$@"; }

# adb_t <seconds> <adb args...> : adbx with a hard timeout, so a polling deadline cannot
# hang forever on a device that dropped off the bus. macOS ships no coreutils `timeout`,
# and spawning a python interpreter per call (what case 7 used to do) costs a process on
# every iteration of loops that poll every 2s for up to ten minutes. A watchdog subshell
# costs nothing and keeps the caller's stdout/stderr wiring intact.
# `set -m` makes the backgrounded adb a process-group leader, so the watchdog can signal
# the whole group (kill -TERM -$pid) instead of just adb. That matters inside "$(adb_t ...)":
# a command substitution does not return until every writer has closed the pipe, so a
# surviving grandchild keeps the caller blocked for the full duration of the call it was
# supposed to abandon. Job-control notices are suppressed; the monitor flag is restored.
adb_t() {
  local secs="$1" pid watchdog rc=0 monitor=; shift
  case "$-" in *m*) monitor=1 ;; esac
  set -m
  command adb -s "$DEV_SERIAL" "$@" &
  pid=$!
  [ -n "$monitor" ] || set +m
  ( sleep "$secs"; kill -TERM "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null ) >/dev/null 2>&1 &
  watchdog=$!
  wait "$pid" 2>/dev/null || rc=$?
  kill "$watchdog" 2>/dev/null || true
  wait "$watchdog" 2>/dev/null || true
  # 143 = SIGTERM: the watchdog fired. Report it as 124, the conventional timeout status.
  [ "$rc" = 143 ] && { echo "adb timed out after ${secs}s: $*" >&2; return 124; }
  return "$rc"
}

_PX_CACHE=""        # ratio->pixels, valid for the current W/H (cleared by detect_size)
detect_size() {
  local out sz
  out=$(adbx shell wm size)
  sz=$(echo "$out" | awk -F': ' '/Override/{o=$2} /Physical/{p=$2} END{print (o?o:p)}' | tr -d '\r')
  W=${sz%x*}; H=${sz#*x}
  : "${W:?could not detect screen width}" "${H:?could not detect screen height}"
  _PX_CACHE=""
}
# Memoised for the same reason as nap(), and assigning to $_RATIO for the same reason:
# a value echoed from a subshell cannot carry the cache back out.
_RATIO=""
_ratio_into() {   # _ratio_into <ratio> <extent> <axis-tag>  ->  sets $_RATIO
  local key="$3:$1"
  case "$_PX_CACHE" in
    *" $key="*) _RATIO="${_PX_CACHE#*" $key="}"; _RATIO="${_RATIO%% *}"; return 0 ;;
  esac
  _RATIO=$(awk -v r="$1" -v e="$2" 'BEGIN{printf "%d", r*e}')
  _PX_CACHE="$_PX_CACHE $key=$_RATIO"
}
# px/py keep their echoing shape for any case script that calls them directly; swipr,
# the hot path, goes through the setter so a scroll costs no subprocesses after the first.
px() { _ratio_into "$1" "$W" x; printf '%s' "$_RATIO"; }
py() { _ratio_into "$1" "$H" y; printf '%s' "$_RATIO"; }

# Quoting for the device. `adb shell` does NOT pass argv through: it joins everything
# into one string that the device's shell re-parses, so any path we interpolate must be
# quoted for that shell. shq() single-quotes safely (embedded ' becomes '\''), and
# su_sh() re-quotes once more for the second parse inside `su -c '...'`.
shq() {   # single-quote "$1" for the device shell: an embedded ' becomes '\''
  # Parameter expansion, not sed: the sed form needs backslashes that are easy to lose
  # when this file is generated or edited, and losing them silently re-opens injection.
  local s="$1" q="'"
  printf "'%s'" "${s//$q/$q\\$q$q}"
}
su_sh() { adbx shell "su -c $(shq "$1")"; }

# Input: MIUI blocks injection for the shell user (INJECT_EVENTS), so on a rooted device
# route it through su; on a non-rooted one plain `input` works. One probe, one
# implementation — `inpx` is the real one, `inp` is the long-standing alias cases 1-4 call.
#
# has_su is the single answer to "is there working root here?", cached after the first
# call. It used to be asked three times per run — here at source time, again in
# device-ready.sh, and a third time in case 4 — and the source-time copy charged an adb
# round trip to every scenario, including ones that never send input.
HAS_SU=""
has_su() {
  if [ -z "$HAS_SU" ]; then
    if adbx shell 'su -c id' >/dev/null 2>&1; then HAS_SU=1; else HAS_SU=0; fi
  fi
  [ "$HAS_SU" = 1 ]
}
inpx() { if has_su; then adbx shell "su -c 'input $*'"; else adbx shell input "$@"; fi; }
inp()  { inpx "$@"; }
wake() { inpx keyevent 224 >/dev/null 2>&1 || true; }
swipr() {   # swipr <x1 ratio> <y1 ratio> <x2 ratio> <y2 ratio> [ms]
  local x1 y1 x2 y2
  _ratio_into "$1" "$W" x; x1="$_RATIO"
  _ratio_into "$2" "$H" y; y1="$_RATIO"
  _ratio_into "$3" "$W" x; x2="$_RATIO"
  _ratio_into "$4" "$H" y; y2="$_RATIO"
  inp swipe "$x1" "$y1" "$x2" "$y2" "${5:-300}"
}
launch(){ adbx shell monkey -p "$1" -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1 || true; }
         # never fails: its output is suppressed, so a non-zero exit under `set -e`
         # would kill the scenario silently. Callers poll focus_now() to confirm.
home()  { inp keyevent 3; }
back()  { inp keyevent 4; }

# --- uiautomator UI layer (find by text/id, tap real bounds, read checked) -----
UI_XML="${TMPDIR:-/tmp}/.uidump.$$.xml"   # one reusable scratch file per run (not per dump)

# --- fast dumps via a persistent uiautomator2 driver (falls back to `uiautomator dump`) ---
# The driver keeps a u2 connection open so each hierarchy dump is ~0.2s instead of ~2s.
# Taps stay on `su -c input` (MIUI blocks the agent's INJECT_EVENTS). bash 3.2 has no
# coproc, so we talk to the driver over two FIFOs on fds 7 (cmd) and 8 (resp).
# Any python that can `import uiautomator2` gives ~0.23s dumps; without one we fall back
# to `uiautomator dump` (~2s) and everything still works. Resolved once, then cached in U2_PY.
U2_PY="${U2_PY:-}"
u2_python() {
  [ -n "$U2_PY" ] && { echo "$U2_PY"; return 0; }
  local c
  for c in "$HOME/.bst-tools/venv/bin/python" \
           "$FRIDAENV/bin/python" \
           python3 python; do
    { [ -x "$c" ] || command -v "$c" >/dev/null 2>&1; } || continue
    "$c" -c 'import uiautomator2' >/dev/null 2>&1 && { U2_PY="$c"; echo "$c"; return 0; }
  done
  return 1
}
U2_READY=0; U2_PID=""; U2_DIR=""
u2_start() {
  [ "$U2_READY" = 1 ] && return 0
  [ -n "$U2_PY" ] || U2_PY="$(u2_python)" || return 1
  U2_DIR="$(mktemp -d)" || return 1
  mkfifo "$U2_DIR/cmd" "$U2_DIR/resp" 2>/dev/null || { rm -rf "$U2_DIR"; U2_DIR=""; return 1; }
  "$U2_PY" "$LIB/py/u2driver.py" "$DEV_SERIAL" <"$U2_DIR/cmd" >"$U2_DIR/resp" 2>"$U2_DIR/log" &
  U2_PID=$!
  exec 7>"$U2_DIR/cmd" 8<"$U2_DIR/resp" || { u2_stop; return 1; }
  local r=""; IFS= read -t 25 -r r <&8 2>/dev/null || r=""
  [ "$r" = "READY" ] && { U2_READY=1; return 0; }
  u2_stop; return 1
}
u2_stop() {
  [ -n "${U2_DIR:-}" ] || { U2_READY=0; return 0; }
  printf 'quit\n' >&7 2>/dev/null || true
  exec 7>&- 2>/dev/null || true
  exec 8<&- 2>/dev/null || true
  [ -n "$U2_PID" ] && kill "$U2_PID" 2>/dev/null || true
  rm -rf "$U2_DIR" 2>/dev/null || true
  U2_READY=0; U2_PID=""; U2_DIR=""
}

# A usable snapshot has a <hierarchy> root and at least one <node>. A busy screen (MT
# Manager mid-signing is the reliable way to see it) makes uiautomator exit 0 having
# written nothing, and a zero-byte or truncated $UI_XML then reads as "no elements on
# screen" — which is indistinguishable from a real answer. Two greps, no interpreter.
_ui_xml_ok() {
  [ -s "$UI_XML" ] || return 1
  grep -q '<hierarchy' "$UI_XML" && grep -q '<node' "$UI_XML"
}
# ui_dump : snapshot the current screen into $UI_XML (overwritten each call).
# Returns non-zero when it could not produce a usable snapshot. Callers in a retry loop
# should treat that as "try again"; callers that READ STATE from the result must not
# carry on, because an empty dump makes every toggle look OFF.
ui_dump() {
  : > "$UI_XML"
  [ "$U2_READY" = 1 ] || u2_start || true
  if [ "$U2_READY" = 1 ]; then
    printf 'dump %s\n' "$UI_XML" >&7 2>/dev/null
    local resp=""; IFS= read -t 25 -r resp <&8 2>/dev/null || resp=""
    [ "$resp" = "OK" ] && _ui_xml_ok && return 0
    u2_stop                      # u2 hiccuped -> fall through to the legacy dump
  fi
  adbx exec-out "uiautomator dump /sdcard/ui.xml >/dev/null 2>&1; cat /sdcard/ui.xml" 2>/dev/null | tr -d '\r' > "$UI_XML"
  _ui_xml_ok
}

trap '_bst_cleanup $?' EXIT
ui_find() { python3 "$LIB/py/uifind.py" "$UI_XML" "$@"; }            # echoes per --print; rc1 if none
ui_checked() { ui_find --print checked "$@" 2>/dev/null || true; } # "true"/"false"/"" (not found)

# Four tap helpers, because the difference between them is exactly what used to get
# reimplemented per case (case 4 and case 6 each grew a private dump-then-tap; case 7 and
# mtmanager.sh each grew a private retry-then-fail). Pick by what should happen on a miss:
#
#   ui_tap       tap from the CALLER'S existing snapshot, never re-dumps. rc1 if absent.
#                Callers that read state from that snapshot need it left alone.
#   ui_tap_fresh dump first, then tap. rc1 if absent.
#   ui_tap_when  re-dump until it appears, then tap. WARNS and returns 0 if it never
#                does — deliberately lenient, because cases 1-3 walk screens where a
#                control's absence is itself a legitimate state, and the verify step
#                reports the outcome. Do not use it to guard a destructive next step.
#   ui_tap_req   the same retry loop, but rc1 with a message when it never appears.
ui_tap() { local xy; xy="$(ui_find "$@" 2>/dev/null || true)"; [ -n "$xy" ] || return 1; inp tap $xy; }
ui_tap_fresh() { ui_dump || return 1; ui_tap "$@"; }
_ui_tap_retry() {
  local i
  for (( i=1; i<=TAP_RETRIES; i++ )); do
    # A tap can still miss after a successful find — the element may leave the screen in
    # between — so a failed tap re-enters the loop rather than ending it.
    if ui_dump && ui_find "$@" >/dev/null 2>&1; then
      ui_tap "$@" && return 0
    fi
    nap "$NAP_SHORT"
  done
  return 1
}
ui_tap_when() {
  _ui_tap_retry "$@" && return 0
  echo "  WARN: element not found after retries: $*" >&2; return 0   # best-effort; verify step reports the result
}
ui_tap_req() {
  _ui_tap_retry "$@" && return 0
  echo "  !! required element not found after retries: $*" >&2; return 1
}

# --- reboot & unlock ----------------------------------------------------------
enter_pin() {   # type a numeric PIN via keyevents (KEYCODE_0=7 .. KEYCODE_9=16)
  local codes="" i d
  for (( i=0; i<${#1}; i++ )); do d="${1:$i:1}"; codes="$codes $((7 + d))"; done
  inp keyevent $codes
}
# unlock : wake, reveal the keyguard, type $PIN if there is one.
# Asks for the PIN if it does not have one and the keyguard is still up. Cases 2 and 3
# reboot, which brings the keyguard back; without this the only way to get past it was a
# PIN stored on disk via BST_PIN_<PROFILE>, which no longer exists. The case runs as
# `bash <case>` with stdin inherited, so there is a terminal here to ask on.
unlock() {
  inp keyevent 224; nap 0.8                 # WAKEUP
  swipr 0.5 0.80 0.5 0.25 200; nap 1.0      # reveal the PIN pad
  if [ -z "${PIN:-}" ]; then ask_pin_or_manual || true; fi
  if [ -n "${PIN:-}" ]; then enter_pin "$PIN"; nap 0.4; inp keyevent 66; nap "$NAP_MED"; fi
}
# device_lock_state : "locked" | "unlocked", or rc1 when the dump says neither.
# The single reader for this; device-ready.sh used to carry a near-identical copy.
# showingAndNotOccluded/inputRestricted are ignored: neither alone proves a lock.
device_lock_state() {
  local policy
  policy="$(adbx shell dumpsys window policy)" || return 1
  printf '%s\n' "$policy" | tr -d '\r' | awk '
    /^[[:space:]]*(showing|mIsShowing|mKeyguardShowing|isStatusBarKeyguard|mShowingLockscreen)=(true|false)([[:space:]]|$)/ {
      seen=1
      if ($0 ~ /=(true)([[:space:]]|$)/) locked=1
    }
    END {
      if (!seen) exit 1
      print locked ? "locked" : "unlocked"
    }'
}
# _keyguard_up : true only when the dump positively says a keyguard is showing. An
# unreadable dump counts as NOT up, so it cannot make the run stop and ask for nothing.
_keyguard_up() { [ "$(device_lock_state 2>/dev/null)" = locked ]; }

# ask_pin_or_manual : fill $PIN, or let the runner unlock the phone by hand.
#   rc 0 + PIN set    -> type this PIN
#   rc 0 + PIN empty  -> the device is already unlocked, nothing left to do
#   rc 1              -> give up (no terminal, no input, or unreadable keyguard)
# A blank answer means "I just unlocked it myself", so the keyguard is re-read instead of
# the run being abandoned, and the question comes back if it is still up. Exits on a
# failed read: at EOF read keeps returning empty and re-asking would spin forever.
ask_pin_or_manual() {
  while [ -z "${PIN:-}" ]; do
    _keyguard_up || { PIN=""; return 0; }          # unlocked in the meantime
    [ -t 0 ] || { echo "  !! locked, no PIN, and no terminal to ask on." >&2; return 1; }
    if ! read -rsp "  PIN for $DEV_SERIAL (digits; blank = I unlocked it by hand): " PIN; then
      echo; echo "  !! no input; device still locked." >&2; return 1
    fi
    echo
    case "$PIN" in
      '')        echo "  checking ..." ;;
      *[!0-9]*)  echo "  digits only." >&2; PIN="" ;;
      *)         export PIN; return 0 ;;           # cases 2/3 reboot and reuse it
    esac
  done
  return 0
}
# Each boot has a unique kernel boot_id; a change in it means the device rebooted.
boot_id()   { adbx shell cat /proc/sys/kernel/random/boot_id 2>/dev/null | tr -d '\r'; }
device_up() { [ "$(adbx shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ]; }

# wait_until_stable [stable_secs] [max_secs] — absorb an auto-reboot (e.g. the second
# restart Zygisk triggers after it is enabled). Returns once boot_id has stayed the same
# and the device has been booted for <stable_secs> continuously. Sets SECOND_REBOOT=1 if
# it observed the boot_id change (i.e. a reboot happened) while waiting.
SECOND_REBOOT=0
wait_until_stable() {
  local need="${1:-$SETTLE_NEED}" max="${2:-$SETTLE_MAX}" step="${BOOT_POLL:-2}" t=0 stable=0 bid last=""
  SECOND_REBOOT=0
  while [ "$t" -lt "$max" ]; do
    adbx wait-for-device 2>/dev/null || true
    if ! device_up; then stable=0; last=""; sleep "$step"; t=$((t+step)); continue; fi
    bid="$(boot_id)"
    if [ -z "$bid" ]; then stable=0; last=""; sleep "$step"; t=$((t+step)); continue; fi
    if [ -n "$last" ] && [ "$bid" != "$last" ]; then
      echo "  detected a reboot/refresh — waiting for the system to settle ..." >&2
      SECOND_REBOOT=1; stable=0
    fi
    last="$bid"; stable=$((stable+step)); sleep "$step"; t=$((t+step))
    [ "$stable" -ge "$need" ] && return 0
  done
  echo "  WARN: system not fully settled within ${max}s (continuing)" >&2
}

reboot_wait() {
  echo "  rebooting $DEV_NAME ..."
  adbx reboot; nap_long 5; adbx wait-for-device
  local n=0
  until device_up; do
    sleep "${BOOT_POLL:-2}"; n=$((n+1)); [ "$n" -gt 180 ] && { echo "  boot timeout" >&2; return 1; }
  done
  nap_long 3; unlock
  # Enabling Zygisk makes the system auto-restart a few seconds into the first boot;
  # wait that second reboot out, then unlock again if it actually happened.
  wait_until_stable "$SETTLE_NEED" "$SETTLE_MAX"
  if [ "$SECOND_REBOOT" = 1 ]; then nap_long 3; unlock; fi
  MAGISK_WATCH_ARMED=1        # the next Magisk open is the one that needs the full watch
  echo "  boot complete (stable)."
}
do_reboot() {   # honour REBOOT=1 (unattended) or prompt
  local ans
  if [ "${REBOOT:-}" = "1" ]; then ans=y; else read -rp "Reboot $DEV_NAME now? [y/N]: " ans; fi
  case "$ans" in y|Y) reboot_wait;; *) echo "  reboot skipped — state may not be applied" >&2;; esac
}

# --- Magisk detection ---------------------------------------------------------
# Magisk variants ship under different manager package names, and forks rename them
# between versions (Kitsune Mask: io.github.huskydg.magisk -> io.github.x0eg0.magisk).
# Detect the installed manager before any Magisk UI step, and let MAGISK_PKG override
# the result (needed when the manager app has been hidden/repackaged).
MAGISK_PKG="${MAGISK_PKG:-}"
MAGISK_VARIANT="${MAGISK_VARIANT:-}"
MAGISK_VERSION_NAME="${MAGISK_VERSION_NAME:-}"
MAGISK_VERSION_CODE="${MAGISK_VERSION_CODE:-}"
MAGISK_VERSION_STR="${MAGISK_VERSION_STR:-}"     # `magisk -v` (e.g. 46f5f839-kitsune:MAGISK:R)
MAGISK_VERSION_BIN="${MAGISK_VERSION_BIN:-}"     # `magisk -V` (version code, e.g. 30700)
MAGISK_DETECTED="${MAGISK_DETECTED:-0}"

_magisk_pkg_installed() {
  [ -n "$(adbx shell pm path --user current "$1" 2>/dev/null | tr -d '\r')" ]
}

_magisk_pkg_version() {   # echo "versionCode|versionName" for a manager package
  adbx shell dumpsys package "$1" 2>/dev/null | tr -d '\r' | awk -F= '
    /^[[:space:]]*versionCode=/ { split($2, a, " "); code = a[1] }
    /^[[:space:]]*versionName=/ { name = $2; sub(/[[:space:]]+$/, "", name) }
    END { printf "%s|%s", code, name }'
}

magisk_detect() {
  [ "$MAGISK_DETECTED" = 1 ] && return 0
  MAGISK_DETECTED=1
  local pkg="$MAGISK_PKG" p out up info

  if [ -z "$pkg" ]; then
    for p in com.topjohnwu.magisk io.github.vvb2060.magisk \
             io.github.huskydg.magisk io.github.x0eg0.magisk; do
      if _magisk_pkg_installed "$p"; then pkg="$p"; break; fi
    done
  fi
  if [ -z "$pkg" ]; then
    # Fallback for forks with a renamed package: any installed package id holding
    # "magisk" (this is how Kitsune v30+ was found). Hidden/repackaged apps have a
    # random id and will need MAGISK_PKG.
    pkg="$(adbx shell pm list packages 2>/dev/null | tr -d '\r' \
           | sed -n 's/^package://p' | grep -i magisk | head -n1 || true)"
  fi
  MAGISK_PKG="$pkg"

  if [ -n "$MAGISK_PKG" ]; then
    info="$(_magisk_pkg_version "$MAGISK_PKG" || true)"
    MAGISK_VERSION_CODE="${info%%|*}"
    MAGISK_VERSION_NAME="${info#*|}"
  fi

  if has_su; then
    # Note the flag order: `magisk -v` prints the version STRING and `magisk -V` the
    # numeric version CODE (confirmed on Kitsune v30.7: 46f5f839-kitsune:MAGISK:R / 30700).
    out="$(su_sh 'echo "STR=$(magisk -v 2>/dev/null)"; echo "VER=$(magisk -V 2>/dev/null)"' 2>/dev/null \
           | tr -d '\r' || true)"
    MAGISK_VERSION_STR="$(printf '%s\n' "$out" | sed -n 's/^STR=//p' | tail -n1)"
    MAGISK_VERSION_BIN="$(printf '%s\n' "$out" | sed -n 's/^VER=//p' | tail -n1)"
  fi

  up="$(printf '%s' "$MAGISK_VERSION_STR" | tr '[:lower:]' '[:upper:]')"
  case "$up" in
    *KITSUNE*|*DELTA*) MAGISK_VARIANT="Kitsune Mask" ;;
    *ALPHA*)           MAGISK_VARIANT="Magisk Alpha" ;;
    *MAGISK*)          MAGISK_VARIANT="Magisk" ;;
  esac
  if [ -z "$MAGISK_VARIANT" ]; then
    case "$MAGISK_PKG" in
      com.topjohnwu.magisk)                  MAGISK_VARIANT="Magisk" ;;
      io.github.vvb2060.magisk)              MAGISK_VARIANT="Magisk Alpha" ;;
      io.github.huskydg.magisk|io.github.x0eg0.magisk) MAGISK_VARIANT="Kitsune Mask" ;;
      '')                                    MAGISK_VARIANT="not detected" ;;
      *)                                     MAGISK_VARIANT="Magisk (unknown fork)" ;;
    esac
  fi
  return 0
}

magisk_report() {   # human-readable summary; rc1 when nothing Magisk was found
  magisk_detect
  if [ -z "$MAGISK_PKG" ] && [ -z "$MAGISK_VERSION_STR" ] && [ -z "$MAGISK_VERSION_BIN" ]; then
    echo "  magisk: not detected (no Magisk manager package and no magisk binary)"
    return 1
  fi
  printf '  magisk: %s\n' "$MAGISK_VARIANT"
  printf '    manager package: %s\n' "${MAGISK_PKG:-<not installed / hidden>}"
  if [ -n "$MAGISK_VERSION_NAME" ] || [ -n "$MAGISK_VERSION_CODE" ]; then
    printf '    manager version: %s (%s)\n' "${MAGISK_VERSION_NAME:-?}" "${MAGISK_VERSION_CODE:-?}"
  fi
  if [ -n "$MAGISK_VERSION_STR" ] || [ -n "$MAGISK_VERSION_BIN" ]; then
    printf '    binary version:  %s (code %s)\n' "${MAGISK_VERSION_STR:-?}" "${MAGISK_VERSION_BIN:-?}"
  fi
  return 0
}

# --- Magisk navigation --------------------------------------------------------
focus_now() {   # focused-window line
  adbx shell dumpsys window 2>/dev/null | tr -d '\r' | awk '/mCurrentFocus=/ && !f {print; f=1}' || true
}
wait_magisk_fg() {   # wait until Magisk is focused before tapping (esp. after a reboot)
  magisk_detect
  [ -n "$MAGISK_PKG" ] || return 1
  local n=0
  while :; do
    case "$(focus_now)" in *"$MAGISK_PKG"*) return 0;; esac
    sleep 0.5; n=$((n+1)); [ "$n" -gt "$MAGISK_FG_TRIES" ] && return 1
  done
}
# open_magisk_home's two settle watches guard exactly ONE event: enabling Zygisk makes
# the system restart a few seconds into the first boot. Each watch needs OPEN_SETTLE
# seconds of boot_id stability at BOOT_POLL granularity, so the pair costs ~15s on every
# Magisk open — and apply_state opens Magisk 2-3 times. Arm them only while that restart
# is actually possible (right after a reboot). Outside that window a refresh is still
# DETECTED by the boot_id comparison below and still triggers a reopen; we just don't
# pay 15s waiting for one that cannot come. MAGISK_WATCH_ALWAYS=1 restores the old cost.
magisk_settle_watch() {   # $1 = overall cap
  if [ "$MAGISK_WATCH_ALWAYS" = 1 ] || [ "$MAGISK_WATCH_ARMED" = 1 ]; then
    wait_until_stable "$OPEN_SETTLE" "$1"
  else
    SECOND_REBOOT=0       # nothing observed, so nothing to report
  fi
}
open_magisk_home() {   # fresh launch -> Home, resilient to the Zygisk post-enable refresh
  local try bid0
  magisk_detect
  if [ -z "$MAGISK_PKG" ]; then
    echo "  !! no Magisk manager package detected on ${DEV_NAME:-$DEV_SERIAL}." >&2
    echo "     If the app is installed under another name, set MAGISK_PKG=<package>." >&2
    return 1
  fi
  for try in 1 2 3 4 5; do
    magisk_settle_watch 120                         # don't launch into a refreshing system
    bid0="$(boot_id)"
    adbx shell am force-stop "$MAGISK_PKG" >/dev/null 2>&1; nap "$NAP_SHORT"
    launch "$MAGISK_PKG"
    wait_magisk_fg || true
    magisk_settle_watch 90                          # the refresh often hits a few seconds AFTER opening
    if [ "$SECOND_REBOOT" = 1 ] || [ "$(boot_id)" != "$bid0" ]; then
      echo "  (system refreshed after opening Magisk — reopening)" >&2
      nap_long 2; unlock; continue
    fi
    case "$(focus_now)" in
      *"$MAGISK_PKG"*) nap "$NAP_SHORT"; MAGISK_WATCH_ARMED=0; return 0;;   # post-reboot window survived
    esac
    echo "  (Magisk not foreground, retry $try)" >&2; nap 2
  done
  echo "  WARN: Magisk not stably foreground after retries" >&2; nap "$NAP_NAV"
  return 1
}
# Try a list of labels as content-desc, then as exact text. Used only for the
# demonstration UI, so official Magisk ("Modules") and localised builds (Kitsune in
# Indonesian: "Modul") both work without resource-ids.
_ui_tap_labels() {
  local label
  for label in "$@"; do
    if ui_dump; then
      ui_tap desccontains="$label" && return 0
      ui_tap textequals="$label" && return 0
    fi
  done
  return 1
}
open_magisk_modules() {             # Home -> Modules tab
  open_magisk_home || return 1
  if _ui_tap_labels Modules Modul; then nap "$NAP_NAV"; return 0; fi
  echo "  WARN: Modules tab not found (tried: Modules, Modul)" >&2
  return 1
}

# --- Magisk state engine (CLI/files, variant-agnostic) -----------------------
# The manager UI differs across Magisk builds (official, Alpha, Kitsune) and locales,
# and Kitsune's Compose UI does not expose switch state through accessibility. State is
# therefore read and changed through Magisk's own CLI and module flags, which write the
# same on-disk state the manager UI writes. The UI is used only for the demo tour/video.

dl_enforced() {   # "1" if Enforce DenyList ON, "0" if OFF, empty if unreadable
  su_sh 'magisk --sqlite "SELECT key,value FROM settings"' 2>/dev/null \
    | tr -d '\r' | sed -n 's/^key=denylist|value=//p' | head -n1
}
dl_in_list() {    # exit 0 if pkg is in the denylist (exact package match)
  su_sh 'magisk --denylist ls' 2>/dev/null | tr -d '\r' \
    | awk -F'|' -v p="$1" '$1==p{f=1} END{exit f?0:1}'
}

# _magisk_modules : one "id|title|disabled|removed" line per installed module.
_magisk_modules() {
  su_sh 'for d in /data/adb/modules/*; do [ -d "$d" ] || continue; id=$(basename "$d"); name=""; [ -r "$d/module.prop" ] && name=$(sed -n "s/^name=//p" "$d/module.prop" 2>/dev/null | head -n 1); dis=0; [ -e "$d/disable" ] && dis=1; rem=0; [ -e "$d/remove" ] && rem=1; printf "%s|%s|%s|%s\n" "$id" "$name" "$dis" "$rem"; done' 2>/dev/null | tr -d '\r'
}

# _find_module <spec> <space-separated aliases>
# Matches spec (case-insensitive) against module id or module.prop name first, then the
# aliases. Prints "id|title|disabled|removed"; rc1 if nothing matches.
_find_module() {
  local spec="$1" aliases="$2" list lspec id name dis rem lid lname alias la
  list="$(_magisk_modules || true)"
  lspec="$(printf '%s' "$spec" | tr '[:upper:]' '[:lower:]')"
  while IFS='|' read -r id name dis rem; do
    [ -n "$id" ] || continue
    lid="$(printf '%s' "$id" | tr '[:upper:]' '[:lower:]')"
    lname="$(printf '%s' "$name" | tr '[:upper:]' '[:lower:]')"
    if [ "$lid" = "$lspec" ] || [ "$lname" = "$lspec" ]; then
      printf '%s|%s|%s|%s\n' "$id" "$name" "$dis" "$rem"; return 0
    fi
  done <<EOF
$list
EOF
  [ -n "$aliases" ] || return 1
  for alias in $aliases; do
    la="$(printf '%s' "$alias" | tr '[:upper:]' '[:lower:]')"
    while IFS='|' read -r id name dis rem; do
      [ -n "$id" ] || continue
      lid="$(printf '%s' "$id" | tr '[:upper:]' '[:lower:]')"
      lname="$(printf '%s' "$name" | tr '[:upper:]' '[:lower:]')"
      if [ "$lid" = "$la" ] || [ "$lname" = "$la" ]; then
        printf '%s|%s|%s|%s\n' "$id" "$name" "$dis" "$rem"; return 0
      fi
    done <<EOF
$list
EOF
  done
  return 1
}

# --- local module auto-install (cases 1-3) ----------------------------------
# Missing modules are installed from one local folder of .zip files ($MODULE_DIR) via
# Magisk's own CLI (`magisk --install-module`). A zip matches a required module when
# its module.prop id or name equals the target id/name (or its alias), or when its
# filename does. One zip per module; ambiguity stops rather than guessing.
_norm_module_token() {
  printf '%s' "$1" | tr '[:upper:]' '[:lower:]' \
    | sed 's/[^a-z0-9][^a-z0-9]*/-/g; s/^-//; s/-$//'
}

_module_aliases() {
  case "$1" in
    znext)   [ "$MOD_ZNEXT" = "Zygisk Next" ] && printf '%s' "zygisksu zygisk_next" ;;
    lsposed) [ "$MOD_LSPOSED" = "Zygisk - LSPosed" ] && printf '%s' "zygisk_lsposed zygisk_vector lsposed vector" ;;
  esac
}

_zip_module_meta() {
  python3 - "$1" 2>/dev/null <<'PYMOD'
import sys, zipfile
try:
    with zipfile.ZipFile(sys.argv[1]) as z:
        raw = z.read("module.prop")
except Exception:
    sys.exit(0)
fields = {}
for line in raw.decode("utf-8", "replace").splitlines():
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, value = line.split("=", 1)
    fields[key.strip()] = value.strip()
module_id = fields.get("id", "")
name = fields.get("name", "")
if module_id or name:
    print(module_id + "\t" + name)
PYMOD
}

_token_in_list() {
  local c="$1" t
  [ -n "$c" ] || return 1
  while IFS= read -r t; do
    [ -n "$t" ] && [ "$c" = "$t" ] && return 0
  done <<EOF
$2
EOF
  return 1
}

_zip_matches_target() {
  local zip="$1" spec="$2" aliases="$3" targets cands meta id name stem token c
  targets="$(_norm_module_token "$spec")"
  for token in $aliases; do
    targets="$targets
$(_norm_module_token "$token")"
  done
  stem="$(basename "$zip")"; stem="${stem%.*}"
  cands="$(_norm_module_token "$stem")"
  meta="$(_zip_module_meta "$zip" || true)"
  if [ -n "$meta" ]; then
    IFS=$'\t' read -r id name <<EOF
$meta
EOF
    if [ -n "$id" ]; then cands="$cands
$(_norm_module_token "$id")"; fi
    if [ -n "$name" ]; then cands="$cands
$(_norm_module_token "$name")"; fi
  fi
  while IFS= read -r c; do
    if _token_in_list "$c" "$targets"; then return 0; fi
  done <<EOF
$cands
EOF
  return 1
}

# find_module_zip <spec> <aliases> <label> : print the single matching zip path.
find_module_zip() {
  local spec="$1" aliases="$2" label="$3" f base found="" count=0
  if [ ! -d "$MODULE_DIR" ]; then
    echo "  !! '$label' is not installed and the module folder does not exist: $MODULE_DIR" >&2
    echo "     put the module .zip there or set MODULE_DIR to a folder of module .zip files" >&2
    return 1
  fi
  while IFS= read -r f; do
    base="$(basename "$f")"
    case "$base" in ._*|.*) continue ;; esac
    case "$(printf '%s' "$base" | tr '[:upper:]' '[:lower:]')" in
      *.zip) ;;
      *) continue ;;
    esac
    if _zip_matches_target "$f" "$spec" "$aliases"; then
      found="${found}${f}
"
      count=$((count + 1))
    fi
  done < <(find "$MODULE_DIR" -maxdepth 1 -type f 2>/dev/null | LC_ALL=C sort)
  case "$count" in
    0)
      echo "  !! '$label' is not installed and no .zip in $MODULE_DIR matches it" >&2
      echo "     expected module id/name: $spec${aliases:+ or $aliases}" >&2
      return 1 ;;
    1) printf '%s' "$found"; return 0 ;;
    *)
      echo "  !! multiple .zip files in $MODULE_DIR match '$label':" >&2
      printf '%s' "$found" | while IFS= read -r f; do echo "       $(basename "$f")" >&2; done
      echo "     keep one .zip per module in $MODULE_DIR" >&2
      return 1 ;;
  esac
}

# install_module_zip <zip> <label> : push to /data/local/tmp and run Magisk's CLI.
install_module_zip() {
  local zip="$1" label="$2" base remote out
  base="$(basename "$zip")"
  remote="/data/local/tmp/bst-module-$$.zip"
  echo "  installing '$label' from $base ..."
  if ! adbx push "$zip" "$remote" >/dev/null 2>&1; then
    echo "  !! could not push $base to the device" >&2
    return 1
  fi
  if ! out="$(su_sh "magisk --install-module $(shq "$remote")" 2>&1)"; then
    adbx shell "rm -f $(shq "$remote")" >/dev/null 2>&1 || true
    echo "  !! magisk --install-module failed for $base${out:+: $out}" >&2
    return 1
  fi
  adbx shell "rm -f $(shq "$remote")" >/dev/null 2>&1 || true
  if [ -n "$out" ]; then printf '%s\n' "$out" | sed 's/^/  /'; fi
  return 0
}

# ensure_module_present <spec> <aliases> : leave it installed, or install from $MODULE_DIR.
ensure_module_present() {
  local spec="$1" aliases="$2" line zip
  line="$(_find_module "$spec" "$aliases" || true)"
  [ -n "$line" ] && return 0
  echo "  '$spec' is not installed — looking for a matching module .zip in $MODULE_DIR"
  zip="$(find_module_zip "$spec" "$aliases" "$spec")" || return 1
  install_module_zip "$zip" "$spec" || return 1
  line="$(_find_module "$spec" "$aliases" || true)"
  if [ -z "$line" ]; then
    echo "  !! '$spec' was installed from $(basename "$zip") but is not listed in /data/adb/modules" >&2
    return 1
  fi
  MODULE_INSTALLED=1
  echo "  installed '$spec' from $(basename "$zip") — reboot required"
  return 0
}

ensure_required_modules() {
  ensure_module_present "$MOD_ZNEXT" "$(_module_aliases znext)" || return 1
  ensure_module_present "$MOD_LSPOSED" "$(_module_aliases lsposed)" || return 1
  return 0
}

# read_modules : set ZN/LP (ON/OFF) and their ids/titles from /data/adb/modules.
# Both must be found and readable; a missing module is UNKNOWN, never folded into OFF.
read_modules() {
  ZN=UNKNOWN; LP=UNKNOWN; ZN_ID=""; ZN_TITLE=""; LP_ID=""; LP_TITLE=""
  if ! has_su; then
    echo "  !! root (su) is required to read Magisk module state" >&2
    return 1
  fi
  if ! su_sh '[ -d /data/adb/modules ]' >/dev/null 2>&1; then
    echo "  !! /data/adb/modules is unreadable — refusing to read a missing list as OFF" >&2
    return 1
  fi
  local znext_aliases="" lsposed_aliases="" zline="" lline="" zdis="" zrem="" ldis="" lrem=""
  znext_aliases="$(_module_aliases znext)"
  lsposed_aliases="$(_module_aliases lsposed)"

  zline="$(_find_module "$MOD_ZNEXT" "$znext_aliases" || true)"
  lline="$(_find_module "$MOD_LSPOSED" "$lsposed_aliases" || true)"

  if [ -n "$zline" ]; then
    IFS='|' read -r ZN_ID ZN_TITLE zdis zrem <<EOF
$zline
EOF
    if [ "$zrem" = 1 ]; then
      echo "  !! '$ZN_TITLE' ($ZN_ID) is marked for removal — reinstall it before enabling" >&2
      ZN=UNKNOWN
    elif [ "$zdis" = 0 ]; then ZN=ON; else ZN=OFF; fi
  fi
  if [ -n "$lline" ]; then
    IFS='|' read -r LP_ID LP_TITLE ldis lrem <<EOF
$lline
EOF
    if [ "$lrem" = 1 ]; then
      echo "  !! '$LP_TITLE' ($LP_ID) is marked for removal — reinstall it before enabling" >&2
      LP=UNKNOWN
    elif [ "$ldis" = 0 ]; then LP=ON; else LP=OFF; fi
  fi

  if [ "$ZN" = UNKNOWN ] || [ "$LP" = UNKNOWN ]; then
    [ "$ZN" = UNKNOWN ] && echo "  !! '$MOD_ZNEXT' not found in /data/adb/modules — set MOD_ZNEXT to its module id or title" >&2
    [ "$LP" = UNKNOWN ] && echo "  !! '$MOD_LSPOSED' not found in /data/adb/modules — set MOD_LSPOSED to its module id or title" >&2
    return 1
  fi
  return 0
}

# set_module_state <module-id> <ON|OFF> : Magisk disables a module by creating
# /data/adb/modules/<id>/disable; removing that file enables it again.
set_module_state() {
  local id="$1" want="$2" dir="/data/adb/modules/$1" upd="/data/adb/modules_update/$1"
  # A freshly installed module can have a pending copy in modules_update until reboot;
  # set the same disable flag in both so a reboot cannot quietly re-enable it.
  case "$want" in
    ON)
      su_sh "rm -f $(shq "$dir/disable"); [ ! -d $(shq "$upd") ] || rm -f $(shq "$upd/disable")" >/dev/null 2>&1 || true
      su_sh "[ ! -e $(shq "$dir/disable") ] && { [ ! -d $(shq "$upd") ] || [ ! -e $(shq "$upd/disable") ]; }" >/dev/null 2>&1 || {
        echo "  !! could not enable module $id" >&2; return 1; } ;;
    OFF)
      su_sh "touch $(shq "$dir/disable"); [ ! -d $(shq "$upd") ] || touch $(shq "$upd/disable")" >/dev/null 2>&1 || true
      su_sh "[ -e $(shq "$dir/disable") ] && { [ ! -d $(shq "$upd") ] || [ -e $(shq "$upd/disable") ]; }" >/dev/null 2>&1 || {
        echo "  !! could not disable module $id" >&2; return 1; } ;;
    *) echo "  !! invalid module target state: $want" >&2; return 1 ;;
  esac
  return 0
}

# launch_hma : open the Hide My Applist app (case 3 demo; its home screen shows whether
# the Xposed module is activated). Override the package with HMA_PKG if needed.
launch_hma() {
  local pkg="${HMA_PKG:-com.tsng.hidemyapplist}"
  if [ -n "$(adbx shell pm path --user current "$pkg" 2>/dev/null | tr -d '\r')" ]; then
    echo "  demo: opening HMA ($pkg)"
    launch "$pkg"
    return 0
  fi
  echo "  WARN: HMA package '$pkg' is not installed — skipping HMA demo" >&2
  return 1
}

# set_denylist_state <want-enforce> <want-member> <pkg>
# Changes only what differs, via Magisk CLI, then reads it back.
set_denylist_state() {
  local wenf="$1" wdl="$2" pkg="$3"
  echo "Enforce/DenyList (Magisk CLI):"
  local cur enf act curdl
  cur="$(dl_enforced 2>/dev/null || true)"
  case "$cur" in 1) enf=ON ;; 0) enf=OFF ;; *) enf=UNKNOWN ;; esac
  if [ "$enf" = UNKNOWN ]; then
    echo "  enforce FAIL — could not read the DenyList setting" >&2
    VERIFY_RC=1
  else
    if [ "$enf" != "$wenf" ]; then
      echo "  Enforce DenyList $enf -> $wenf"
      if [ "$wenf" = ON ]; then act=enable; else act=disable; fi
      su_sh "magisk --denylist $act" >/dev/null 2>&1 || true
      nap "$NAP_SHORT"
      cur="$(dl_enforced 2>/dev/null || true)"
      case "$cur" in 1) enf=ON ;; 0) enf=OFF ;; *) enf=UNKNOWN ;; esac
    fi
    echo "  enforce: $enf (want $wenf)"
    if [ "$enf" = "$wenf" ]; then echo "  enforce PASS"; else echo "  enforce FAIL" >&2; VERIFY_RC=1; fi
  fi

  curdl=OFF
  if dl_in_list "$pkg"; then curdl=ON; fi
  if [ "$curdl" != "$wdl" ]; then
    echo "  denylist '$pkg' $curdl -> $wdl"
    if [ "$wdl" = ON ]; then
      su_sh "magisk --denylist add $(shq "$pkg")" >/dev/null 2>&1 || true
    else
      su_sh "magisk --denylist rm $(shq "$pkg")" >/dev/null 2>&1 || true
    fi
    nap "$NAP_SHORT"
    curdl=OFF
    if dl_in_list "$pkg"; then curdl=ON; fi
  fi
  echo "  denylist: $curdl (want $wdl)"
  if [ "$curdl" = "$wdl" ]; then echo "  denylist PASS"; else echo "  denylist FAIL" >&2; VERIFY_RC=1; fi
}

# verify_modules <want-mod> <reread> : reread=1 re-reads after the reboot; reread=0
# reuses apply_state's initial read. Both Zygisk Next and LSPosed must match want-mod.
verify_modules() {
  local wmod="$1" reread="$2" want_zn=OFF want_lp=OFF
  echo "Modules (Magisk files):"
  if [ "$reread" = 1 ]; then
    read_modules || { echo "  modules FAIL — state could not be read" >&2; VERIFY_RC=1; return 0; }
  else echo "  unchanged — reusing the initial read"; fi
  if [ "$wmod" = ON ]; then want_zn=ON; want_lp=ON; fi
  echo "  modules: $ZN_TITLE=$ZN  $LP_TITLE=$LP (want $wmod)"
  if [ "$ZN" = "$want_zn" ] && [ "$LP" = "$want_lp" ]; then
    echo "  modules PASS"
  else
    echo "  modules FAIL" >&2; VERIFY_RC=1
  fi
}

# --- the state engine ---------------------------------------------------------
# apply_state <want-mod> <want-enf> <want-dl> <pkg>   (values are ON/OFF)
#   * reads state from Magisk CLI/files, changes only what differs
#   * reboots iff a module toggled
#   * when turning modules ON, sets Enforce/DenyList AFTER the reboot (Zygisk live)
#   * verifies each rule from the actual state; folds into VERIFY_RC
apply_state() {
  local wmod="$1" wenf="$2" wdl="$3" pkg="$4"
  VERIFY_RC=0
  MODULE_INSTALLED=0

  if ! has_su; then
    echo "!! root (su) is required to change Magisk state — refusing to guess." >&2
    VERIFY_RC=1
    return 0
  fi
  if ! ensure_required_modules; then
    echo "!! cannot prepare the required Magisk modules — refusing to guess." >&2
    VERIFY_RC=1
    return 0
  fi
  if ! read_modules; then
    echo "!! cannot read the current module state — refusing to change it blind." >&2
    VERIFY_RC=1
    return 0
  fi
  local cenf=OFF cur; cur="$(dl_enforced 2>/dev/null || true)"; [ "$cur" = 1 ] && cenf=ON
  local cdl=OFF; if dl_in_list "$pkg"; then cdl=ON; fi
  echo "current: modules ZN=$ZN($ZN_TITLE) LP=$LP($LP_TITLE)  enforce=$cenf  denylist=$cdl"
  echo "target : modules=$wmod  enforce=$wenf  denylist=$wdl"

  local want_zn=OFF want_lp=OFF
  if [ "$wmod" = ON ]; then want_zn=ON; want_lp=ON; fi
  local modchg=0 zchg=0 lchg=0
  if [ "$ZN" != "$want_zn" ]; then zchg=1; modchg=1; fi
  if [ "$LP" != "$want_lp" ]; then lchg=1; modchg=1; fi
  if [ "$MODULE_INSTALLED" = 1 ]; then
    echo "newly installed module(s) need a reboot to load"
    modchg=1
  fi

  if [ "$modchg" = 1 ]; then
    echo "modules -> $wmod"
    if [ "$zchg" = 1 ]; then
      echo "  $ZN_TITLE $ZN -> $want_zn"
      set_module_state "$ZN_ID" "$want_zn" || VERIFY_RC=1
    fi
    if [ "$lchg" = 1 ]; then
      echo "  $LP_TITLE $LP -> $want_lp"
      set_module_state "$LP_ID" "$want_lp" || VERIFY_RC=1
    fi
  fi

  local defer=0
  if [ "$wmod" = ON ] && [ "$modchg" = 1 ]; then defer=1; fi
  if [ "$defer" = 0 ]; then set_denylist_state "$wenf" "$wdl" "$pkg"; fi

  if [ "$modchg" = 1 ]; then do_reboot; fi

  if [ "$defer" = 1 ]; then set_denylist_state "$wenf" "$wdl" "$pkg"; fi

  verify_modules "$wmod" "$modchg"
}

# --- opt-in evidence bundle + demo tour (RECORD=1) ----------------------------
# With RECORD=1 every case writes one bundle under $RECORDINGS_DIR:
#   <package>_case<N>_<timestamp>/{video,screenshots,logs,meta.json,report.html,SHA256SUMS.txt}
# Video is adb screenrecord chunks finalized to at least EVIDENCE_MIN_SECONDS (default 10),
# with screencap checkpoints. Kept opt-in because recording itself can be detected; the
# verdict still comes from the state checks, never the tour. Root/module setup is captured
# by evidence.py at start; permissions are auto-granted and recorded by grant_app_permissions.
RECORDINGS_DIR="${RECORDINGS_DIR:-$BST_AUTOMATION/recordings}"
EVIDENCE_PY="$LIB/py/evidence.py"
PERMISSIONS_PY="$LIB/py/permissions.py"
EVIDENCE_ACTIVE=0
EVIDENCE_DIR=""
AUTO_GRANT="${AUTO_GRANT:-1}"

evidence_active() { [ "${EVIDENCE_ACTIVE:-0}" = 1 ]; }

evidence_start() {
  if evidence_active; then return 0; fi
  [ "${RECORD:-0}" = 1 ] || return 0
  local scenario="${1:-${CASE_NAME:-case}}" pkg="${2:-${TARGET_PKG:-}}" dir
  local case_name="${CASE_NAME:-$(basename "${0:-case}")}"
  mkdir -p "$RECORDINGS_DIR" 2>/dev/null || { echo "  WARN: cannot create $RECORDINGS_DIR — evidence off" >&2; return 0; }
  if ! dir="$(python3 "$EVIDENCE_PY" start --scenario "$scenario" --case "$case_name" --package "$pkg" --serial "${DEV_SERIAL:-}" --base-dir "$RECORDINGS_DIR")"; then
    echo "  WARN: evidence could not start — continuing without it." >&2
    return 0
  fi
  dir="$(printf '%s\n' "$dir" | tail -n1 | tr -d '\r')"
  [ -n "$dir" ] || { echo "  WARN: evidence returned no directory — continuing without it." >&2; return 0; }
  EVIDENCE_DIR="$dir"; EVIDENCE_ACTIVE=1
  export EVIDENCE_DIR
  echo "  evidence: on -> $EVIDENCE_DIR"
  return 0
}

evidence_checkpoint() {
  evidence_active || return 0
  python3 "$EVIDENCE_PY" checkpoint "$EVIDENCE_DIR" --label "$1" --note "${2:-}" \
    || echo "  WARN: evidence checkpoint '$1' failed" >&2
  return 0
}

evidence_note() {
  evidence_active || return 0
  python3 "$EVIDENCE_PY" note "$EVIDENCE_DIR" --text "$1" \
    || echo "  WARN: evidence note failed" >&2
  return 0
}

evidence_log_text() {
  evidence_active || return 0
  printf '%s\n' "$2" > "$EVIDENCE_DIR/logs/$1" 2>/dev/null || true
  return 0
}

evidence_capture_magisk_state() {
  evidence_active || return 0
  local name="${1:-magisk_state.txt}"
  {
    echo "# captured $(date '+%Y-%m-%d %H:%M:%S')"
    magisk_detect >/dev/null 2>&1 || true
    printf 'variant=%s\n' "${MAGISK_VARIANT:-}"
    printf 'manager_package=%s\n' "${MAGISK_PKG:-}"
    printf 'manager_version=%s (%s)\n' "${MAGISK_VERSION_NAME:-?}" "${MAGISK_VERSION_CODE:-?}"
    printf 'binary_version=%s (code %s)\n' "${MAGISK_VERSION_STR:-?}" "${MAGISK_VERSION_BIN:-?}"
    printf 'module_installed_now=%s\n' "${MODULE_INSTALLED:-0}"
    echo "modules (id|title|disabled|removed):"
    _magisk_modules || true
    printf 'denylist_enforce=%s\n' "$(dl_enforced 2>/dev/null || true)"
    echo "denylist_packages:"
    su_sh 'magisk --denylist ls' 2>/dev/null | tr -d '\r' || true
  } > "$EVIDENCE_DIR/logs/$name" 2>/dev/null || true
  return 0
}

# evidence_target_state <modules ON/OFF> <enforce ON/OFF> <target-in-denylist ON/OFF>
# Records the expected state for cases 1-3 so the report can compare it with rootstate.
evidence_target_state() {
  evidence_active || return 0
  python3 "$EVIDENCE_PY" target-state "$EVIDENCE_DIR" \
    --modules "${1:-}" --enforce "${2:-}" --target-in-denylist "${3:-}" \
    || echo "  WARN: evidence target-state failed" >&2
  return 0
}

# evidence_setup key=value [key=value ...] : case-specific setup shown in the report.
evidence_setup() {
  evidence_active || return 0
  [ "$#" -gt 0 ] || return 0
  local args=() item
  for item in "$@"; do args+=(--field "$item"); done
  python3 "$EVIDENCE_PY" setup "$EVIDENCE_DIR" "${args[@]}" \
    || echo "  WARN: evidence setup failed" >&2
  return 0
}

# Auto-grant the target app's runtime permissions (and special appops) before launch.
# Records what was granted in the bundle when RECORD=1; AUTO_GRANT=0 inspects without
# granting. Never fails the scenario.
grant_app_permissions() {
  local pkg="${1:-${TARGET_PKG:-}}"
  [ -n "$pkg" ] || return 0
  [ -n "${DEV_SERIAL:-}" ] || return 0
  if evidence_active; then
    python3 "$PERMISSIONS_PY" grant "$DEV_SERIAL" "$pkg" --evidence-dir "$EVIDENCE_DIR" \
      || echo "  WARN: permission grant helper failed (continuing)" >&2
  else
    python3 "$PERMISSIONS_PY" grant "$DEV_SERIAL" "$pkg" \
      || echo "  WARN: permission grant helper failed (continuing)" >&2
  fi
  return 0
}

# Dismiss any permission-controller or Location Accuracy prompt still on screen after a launch.
dismiss_permission_dialogs() {
  local pkg="${1:-${TARGET_PKG:-}}"
  [ -n "${DEV_SERIAL:-}" ] || return 0
  if evidence_active; then
    python3 "$PERMISSIONS_PY" dismiss "$DEV_SERIAL" "$pkg" --evidence-dir "$EVIDENCE_DIR" || true
  else
    python3 "$PERMISSIONS_PY" dismiss "$DEV_SERIAL" "$pkg" || true
  fi
  return 0
}

# Start screenrecord on demand. Called on the home screen right before opening the target
# so the recording includes the home screen, splash screen and any startup crash.
evidence_video_start() {
  evidence_active || return 0
  python3 "$EVIDENCE_PY" video-start "$EVIDENCE_DIR" \
    || echo "  WARN: evidence video-start failed" >&2
  return 0
}

evidence_launch_mark() {
  evidence_active || return 0
  python3 "$EVIDENCE_PY" launch-mark "$EVIDENCE_DIR" \
    || echo "  WARN: evidence launch-mark failed" >&2
  return 0
}

# launch_target_evidence <pkg> : with recording active, wake to the home screen, start
# screenrecord, then open the app by package name. Never waits for foreground, so a
# crash or splash screen stays in the evidence.
launch_target_evidence() {
  local pkg="${1:-}"
  [ -n "$pkg" ] || return 0
  if evidence_active; then
    wake
    home
    nap "$NAP_SHORT"
    evidence_video_start
  fi
  launch "$pkg"
  evidence_launch_mark
  return 0
}

evidence_finalize() {
  local outcome="${1:-completed}" detail="${2:-}"
  evidence_active || return 0
  python3 "$EVIDENCE_PY" finalize "$EVIDENCE_DIR" --outcome "$outcome" --detail "$detail" \
    || { echo "  WARN: evidence finalize failed" >&2; return 0; }
  EVIDENCE_ACTIVE=0
  return 0
}

evidence_finalize_verdict() {
  evidence_active || return 0
  if [ "${VERIFY_RC:-1}" = 0 ]; then
    evidence_finalize passed "Magisk CLI/files state verified"
  else
    evidence_finalize failed "Magisk CLI/files state verification failed"
  fi
}

_bst_cleanup() {
  local rc="${1:-0}"
  trap - EXIT
  u2_stop 2>/dev/null || true
  rm -f "$UI_XML" 2>/dev/null || true
  if evidence_active; then
    if [ "$rc" = 130 ] || [ "$rc" = 143 ]; then
      evidence_finalize interrupted "case interrupted (rc=$rc)" || true
    elif [ "$rc" = 0 ]; then
      evidence_finalize completed "case exited" || true
    else
      evidence_finalize failed "case exited early (rc=$rc)" || true
    fi
  fi
  # A standalone case owns its cleanup registry; the runner cleans its own after every
  # selected case and reopen loop has finished, so a runner-owned file is left alone.
  if [ "${BST_CLEANUP_STANDALONE:-0}" = 1 ]; then
    bst_cleanup_installed "${BST_CLEANUP_FILE:-}" || true
    bst_cleanup_forget "${BST_CLEANUP_FILE:-}" || true
  fi
  exit "$rc"
}

# demo_tour <with-hma>: opens Magisk -> Modules -> HMA app when wanted -> target.
magisk_demo_tour() {
  local with_hma="${1:-0}"
  if evidence_active; then
    wake
    home
    nap "$NAP_SHORT"
    evidence_video_start
  fi
  if open_magisk_modules; then
    nap_long 2
    evidence_checkpoint magisk_modules "Magisk -> Modules"
    if [ "$with_hma" = 1 ]; then
      if launch_hma; then
        nap_long 2
        evidence_checkpoint hma "Hide My Applist"
      else
        evidence_note "HMA demo skipped: package not installed"
      fi
    fi
  else
    evidence_note "demo tour: could not open Magisk -> Modules"
  fi
  if [ -n "${TARGET_PKG:-}" ]; then
    echo "opening target app: $TARGET_PKG"
    grant_app_permissions "$TARGET_PKG"
    launch_target_evidence "$TARGET_PKG"
    nap_long 3
    dismiss_permission_dialogs "$TARGET_PKG"
    evidence_checkpoint target_launched "target app launched: $TARGET_PKG"
  fi
}

# recorded_demo_open_target <with-hma> : with RECORD=1, tour + checkpoints; otherwise
# just launch the target. Always opens the target app and returns 0.
recorded_demo_open_target() {
  local with_hma="${1:-0}"
  evidence_start "${CASE_NAME:-case}"
  if evidence_active; then
    evidence_capture_magisk_state
    magisk_demo_tour "$with_hma" || true
    return 0
  fi
  open_target
}

# reopen_loop [package] : offer to launch the target again, as often as wanted.
#
# Generalises case 4's hook-again loop. A RASP verdict is worth seeing more than once —
# detection can hinge on a cold start, on timing, or on what the app cached last run — and
# relaunching costs nothing, whereas re-running the scenario re-applies the whole device
# state and may reboot. Always returns 0: this runs after the case's real work is done, so
# declining it, or an EOF, is not a failure.
reopen_loop() {
  local pkg="${1:-${TARGET_PKG:-}}" ans
  if [ "${REOPEN:-}" = 0 ]; then return 0; fi
  [ -n "$pkg" ] || return 0
  while :; do
    echo
    read -rp "  open $pkg again? [y/N]: " ans || { echo; return 0; }
    case "$ans" in
      y|Y|yes|YES) ;;
      *) return 0 ;;
    esac
    home; nap "$NAP_SHORT"
    if [ "$pkg" = "${TARGET_PKG:-}" ]; then grant_app_permissions "$pkg"; fi
    launch "$pkg"; nap "$NAP_SHORT"
    dismiss_permission_dialogs "$pkg"
    echo "  launched $pkg"
  done
}

# open_target : go home, then launch the target app (final step of every case)
open_target() {
  home
  if [ -n "${TARGET_PKG:-}" ]; then
    echo "opening target app: $TARGET_PKG"
    grant_app_permissions "$TARGET_PKG"
    launch_target_evidence "$TARGET_PKG"; nap "$NAP_SHORT"
    dismiss_permission_dialogs "$TARGET_PKG"
  fi
}

# VERIFY_RC starts at 1 (FAIL) so a case that never verified cannot report a false PASS.
# A plain assignment, deliberately: `${VERIFY_RC:-1}` let the environment seed the verdict,
# and VERIFY_RC=0 in the caller's shell would have printed PASS without checking anything.
VERIFY_RC=1
verdict_exit() {
  echo
  evidence_finalize_verdict
  if [ "${VERIFY_RC:-1}" = 0 ]; then
    echo "VERDICT: PASS — all rules match target (verified from Magisk CLI/files)"
    exit 0
  fi
  echo "VERDICT: FAIL — device state does not match target (see the FAIL lines above)" >&2
  exit 1
}
