#!/usr/bin/env bash
# NAME: Case 2 — Root with Zygisk and LSPosed
# Target state: Zygisk Next + LSPosed modules ON, Enforce DenyList OFF, target NOT in
# denylist. Coming from Case 1 (modules OFF) this enables the modules, reboots,
# re-verifies them, then ensures the denylist is OFF. Then it opens the target app.
#   env: TARGET_PKG=<pkg>   REBOOT=1   RECORD=1 (evidence bundle: Magisk/Modules/target tour + checkpoints + logs)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/../../lib/android/common.sh"
detect_size
: "${TARGET_PKG:?Case 2 needs TARGET_PKG}"

apply_state ON OFF OFF "$TARGET_PKG"
evidence_start "Case 2 — Root with Zygisk and LSPosed"
evidence_target_state ON OFF OFF
recorded_demo_open_target 0
evidence_finalize_verdict
echo "case2 (Root with Zygisk and LSPosed) done on $DEV_SERIAL"
reopen_loop
verdict_exit
