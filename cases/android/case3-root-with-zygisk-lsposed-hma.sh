#!/usr/bin/env bash
# NAME: Case 3 — Root with Zygisk LSPosed HMA
# Target state: Zygisk Next + LSPosed modules ON, Enforce DenyList ON, target IN denylist.
# Then open the target app; with RECORD=1 the tour also shows the modules list and
# opens the LSPosed/HMA manager before launching the target.
#   env: TARGET_PKG=<pkg>   REBOOT=1   RECORD=1 (evidence bundle: Magisk/Modules/HMA/target tour + logs)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/../../lib/android/common.sh"
detect_size
: "${TARGET_PKG:?Case 3 needs TARGET_PKG}"

apply_state ON ON ON "$TARGET_PKG"
evidence_start "Case 3 — Root with Zygisk LSPosed HMA"
evidence_target_state ON ON ON
recorded_demo_open_target 1
evidence_finalize_verdict
echo "case3 (Root with Zygisk LSPosed HMA) done on $DEV_SERIAL"
reopen_loop
verdict_exit
