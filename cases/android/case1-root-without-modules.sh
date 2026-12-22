#!/usr/bin/env bash
# NAME: Case 1 — Root-Without Modules
# Target state: modules OFF, Enforce DenyList OFF, target NOT in denylist.
# The engine reads/changes state via Magisk CLI/files, reboots only if a module
# toggles, and re-verifies after a reboot. Then it opens the target app.
#   env: TARGET_PKG=<pkg>   REBOOT=1   RECORD=1 (evidence bundle: Magisk/Modules/target tour + checkpoints + logs)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/../../lib/android/common.sh"
detect_size
: "${TARGET_PKG:?Case 1 needs TARGET_PKG}"

apply_state OFF OFF OFF "$TARGET_PKG"
evidence_start "Case 1 — Root-Without Modules"
evidence_target_state OFF OFF OFF
recorded_demo_open_target 0
evidence_finalize_verdict
echo "case1 (Root-Without Modules) done on $DEV_SERIAL"
reopen_loop
verdict_exit
