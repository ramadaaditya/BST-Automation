#!/usr/bin/env bash
# NAME: Case 6 — Virtual Environment (clone target app)
# Guide cloning a target package through three virtual-environment apps:
# Super Clone, Parallel Space, and GBox. This is interactive — the runner does the
# in-app selections; the script opens each app, taps what it can (e.g. Start), and
# gates every stage with a Y/n prompt (n ends the script).
#   Uses DEV_SERIAL (+ TARGET_PKG) exported by run-scenarios.sh. Intended for the
#   Samsung device; input is routed through su only if the device is actually rooted.
#   env: SUPERCLONE_PKG  PARALLEL_PKG  GBOX_PKG
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/../../lib/android/common.sh"          # adbx(), launch(), focus_now(), ui_tap_fresh()

SUPERCLONE_PKG="${SUPERCLONE_PKG:-com.polestar.super.clone}"   # label: "Super Clone"
PARALLEL_PKG="${PARALLEL_PKG:-com.lbe.parallel.intl}"          # label: "Parallel Space"
GBOX_PKG="${GBOX_PKG:-com.gbox.android}"                       # label: "GBox"

# inpx (root-aware input), wake and ui_tap_fresh all come from common.sh. This file used
# to carry its own dump-then-tap as ui_tap_text — the third copy of the same four lines.

# gate "question" -> Y or empty continues; n ends the script.
gate() {
  local ans
  read -rp "$1 (Y/n): " ans
  case "$ans" in
    n|N)
      echo "   stopped by user."
      evidence_note "stopped by user at: $1"
      exit 0 ;;
  esac
}

open_app() {
  echo "   opening $1 ..."
  wake
  grant_app_permissions "$1"
  launch_target_evidence "$1"; nap 2
  dismiss_permission_dialogs "$1"
}

# --- flow ---------------------------------------------------------------------
# 1) target package to clone
PKG="${TARGET_PKG:-}"
if [ -z "$PKG" ]; then read -rp "1) target app package id to clone: " PKG; fi
[ -n "$PKG" ] || { echo "package id required" >&2; exit 1; }
echo "1) cloning target: $PKG"
evidence_start "Case 6 — Virtual Environment (clone target app)" "$PKG"
evidence_setup "super_clone_pkg=$SUPERCLONE_PKG" "parallel_space_pkg=$PARALLEL_PKG" "gbox_pkg=$GBOX_PKG" "interaction=manual gates inside each virtual app"
evidence_note "target to clone: $PKG"

# ===== Super Clone ============================================================
echo
echo "== Super Clone =="
echo "2) opening Super Clone ($SUPERCLONE_PKG)"
open_app "$SUPERCLONE_PKG"
evidence_checkpoint super_clone_open "Super Clone opened: $SUPERCLONE_PKG"
gate "3) Waiting for you to close every ads shown"
echo "4) In Super Clone, tap the + button (bottom-right) and select: $PKG"
gate "   Have you selected the target app"
echo "5) tapping the Start button ..."
ui_tap_fresh textequals=Start || ui_tap_fresh textcontains=Start \
  || echo "   (Start button not found automatically — tap it manually)"
gate "   Is it finished yet"
evidence_checkpoint super_clone_cloned "Super Clone stage finished for $PKG"

# ===== Parallel Space =========================================================
echo
echo "== Parallel Space =="
echo "6) opening Parallel Space ($PARALLEL_PKG)"
open_app "$PARALLEL_PKG"
evidence_checkpoint parallel_space_open "Parallel Space opened: $PARALLEL_PKG"
gate "   Waiting for you to close every ads shown"
gate "7) Is the app already cloned"
gate "8) Is it finished yet"
evidence_checkpoint parallel_space_cloned "Parallel Space stage finished for $PKG"

# ===== GBox ===================================================================
echo
echo "== GBox =="
echo "9) opening GBox ($GBOX_PKG) — do the rest manually"
open_app "$GBOX_PKG"
evidence_checkpoint gbox_open "GBox opened: $GBOX_PKG"
evidence_finalize completed "virtual environment flow finished (Super Clone / Parallel Space / GBox, package $PKG)"

# The target is cloned INTO the virtual environments here, so the thing worth reopening
# is GBox (where the clone lives), not the original package.
reopen_loop "$GBOX_PKG"
echo "case6 (Virtual Environment) done on $DEV_SERIAL"
exit 0
