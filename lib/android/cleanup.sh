#!/usr/bin/env bash
# cleanup.sh — registry of packages installed by the harness, cleaned only after all
# selected scenarios (and their reopen loops) have finished.
#
# A line per install: <serial>\t<package>\t<label>. run-scenarios.sh creates one file for
# the whole Android run and cleans it after the case loop (and from its EXIT trap). A
# standalone case (no BST_CLEANUP_FILE from the runner) creates its own file and cleans
# it from common.sh's EXIT trap, which runs after reopen_loop. Pre-existing target apps
# for cases 1-4 are never registered here, so they are never uninstalled.

bst_cleanup_init() {
  [ -n "${BST_CLEANUP_FILE:-}" ] && return 0
  BST_CLEANUP_FILE="$(mktemp "${TMPDIR:-/tmp}/bst-cleanup.XXXXXX" 2>/dev/null || printf '%s' "${TMPDIR:-/tmp}/bst-cleanup-$$.txt")"
  : > "$BST_CLEANUP_FILE" 2>/dev/null || true
  BST_CLEANUP_STANDALONE=0
  export BST_CLEANUP_FILE BST_CLEANUP_STANDALONE
}

# record_installed_pkg <package> [label] [serial]
record_installed_pkg() {
  local pkg="$1" label="${2:-installed by harness}" serial="${3:-${DEV_SERIAL:-}}" file="${BST_CLEANUP_FILE:-}"
  [ -n "$pkg" ] || return 0
  if [ -z "$file" ]; then
    file="$(mktemp "${TMPDIR:-/tmp}/bst-cleanup-case.XXXXXX" 2>/dev/null || printf '%s' "${TMPDIR:-/tmp}/bst-cleanup-case-$$.txt")"
    : > "$file" 2>/dev/null || true
    BST_CLEANUP_FILE="$file"
    BST_CLEANUP_STANDALONE=1
    export BST_CLEANUP_FILE BST_CLEANUP_STANDALONE
  fi
  [ -n "$serial" ] || return 0
  printf '%s\t%s\t%s\n' "$serial" "$pkg" "$label" >> "$file" 2>/dev/null || true
  return 0
}

# bst_cleanup_installed [file] : uninstall every registered package from its device.
# Safe to call more than once: deduplicates serial+package and tolerates an unreachable
# device. KEEP_INSTALLED=1 skips the uninstall and says so.
bst_cleanup_installed() {
  local file="${1:-${BST_CLEANUP_FILE:-}}" serial pkg label out state
  [ -n "$file" ] && [ -s "$file" ] || return 0
  if [ "${KEEP_INSTALLED:-0}" = 1 ]; then
    echo "  cleanup: KEEP_INSTALLED=1 — harness-installed packages kept on the device"
    return 0
  fi
  while IFS=$'\t' read -r serial pkg label; do
    [ -n "$serial" ] && [ -n "$pkg" ] || continue
    label="${label:-installed by harness}"
    if ! command -v adb >/dev/null 2>&1; then
      echo "  cleanup: WARN adb not found — could not uninstall $pkg from $serial" >&2
      continue
    fi
    state="$(adb -s "$serial" get-state 2>/dev/null | tr -d '\r' || true)"
    if [ "$state" != "device" ]; then
      echo "  cleanup: WARN device $serial not reachable — could not uninstall $pkg" >&2
      continue
    fi
    out="$(adb -s "$serial" uninstall "$pkg" 2>&1 | tr -d '\r' || true)"
    case "$out" in
      *Success*) echo "  cleanup: uninstalled $pkg from $serial ($label)" ;;
      *)         echo "  cleanup: WARN could not uninstall $pkg from $serial ($label): ${out%%$'\n'*}" >&2 ;;
    esac
  done < <(awk -F'\t' '!seen[$1 FS $2]++' "$file")
  return 0
}

# bst_cleanup_forget [file] : remove the registry file after it has been processed.
bst_cleanup_forget() {
  local file="${1:-${BST_CLEANUP_FILE:-}}"
  [ -n "$file" ] && rm -f "$file" 2>/dev/null || true
  return 0
}
