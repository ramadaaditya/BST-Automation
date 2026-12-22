#!/usr/bin/env python3
"""Collect the device's root/root-manager/module/denylist state for evidence.

Stdlib only and read-only: every probe is an adb shell command (most through su when a
working su exists). Nothing here changes the device. The result is a JSON-ready dict
written into meta.json and logs/root_state.{json,txt} by evidence.py at bundle start.
"""
import datetime as dt
import os
import re
import shlex
import subprocess

MAGISK_MANAGERS = [
    "com.topjohnwu.magisk",
    "io.github.vvb2060.magisk",
    "io.github.huskydg.magisk",
    "io.github.x0eg0.magisk",
]
MAGISK_VARIANT_BY_PKG = {
    "com.topjohnwu.magisk": "Magisk",
    "io.github.vvb2060.magisk": "Magisk Alpha",
    "io.github.huskydg.magisk": "Kitsune Mask",
    "io.github.x0eg0.magisk": "Kitsune Mask",
}
KSU_MANAGERS = {
    "me.weishu.kernelsu": "KernelSU",
    "com.rifsxd.ksunext": "KernelSU Next",
    "me.weishu.kernelsu.next": "KernelSU Next",
}
APATCH_MANAGERS = {
    "me.bmax.apatch": "APatch",
}
DEFAULT_ZNEXT = "Zygisk Next"
DEFAULT_LSPOSED = "Zygisk - LSPosed"
PROPS = [
    "ro.product.model", "ro.product.manufacturer", "ro.product.device",
    "ro.build.version.release", "ro.build.version.sdk", "ro.build.fingerprint",
    "ro.kernel.qemu", "ro.hardware", "ro.build.characteristics",
]
MODULES_SCRIPT = r'''
if [ -d /data/adb/modules ]; then
  for d in /data/adb/modules/*; do
    [ -d "$d" ] || continue
    prop="$d/module.prop"
    get() { if [ -r "$prop" ]; then sed -n "s/^$1=//p" "$prop" 2>/dev/null | head -n 1; fi; }
    id=$(get id)
    [ -n "$id" ] || id=$(basename "$d")
    name=$(get name)
    ver=$(get version)
    vc=$(get versionCode)
    dis=0; [ -e "$d/disable" ] && dis=1
    rem=0; [ -e "$d/remove" ] && rem=1
    printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$id" "$name" "$ver" "$vc" "$dis" "$rem"
  done
  echo "__BST_MODULES_OK__"
fi
'''


def _adb(serial, *args, timeout=30):
    try:
        return subprocess.run(
            ["adb", "-s", serial, *args], capture_output=True, text=True,
            timeout=timeout, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _shell(serial, command, timeout=20):
    result = _adb(serial, "shell", command, timeout=timeout)
    if not result:
        return -1, ""
    text = (result.stdout or "").replace("\r", "")
    return result.returncode, text.strip()


def _su(serial, script, timeout=25):
    return _shell(serial, "su -c " + shlex.quote(script), timeout=timeout)


def _parse_version(dump):
    code = re.search(r"(?m)^\s*versionCode=(\d+)", dump or "")
    name = re.search(r"(?m)^\s*versionName=([^\r\n]+)", dump or "")
    return (name.group(1).strip() if name else ""), (code.group(1) if code else "")


def _manager_info(serial, pkg):
    if not pkg:
        return "", ""
    result = _adb(serial, "shell", "dumpsys package " + shlex.quote(pkg), timeout=30)
    if not result:
        return "", ""
    return _parse_version(result.stdout or "")


def _installed_packages(serial):
    code, out = _shell(serial, "pm list packages", timeout=30)
    if code not in (0,) and not out:
        return set()
    packages = set()
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("package:"):
            packages.add(line[len("package:"):].strip())
    return packages


def _props(serial):
    script = "; ".join(f"echo {shlex.quote(p + '=')}$(getprop {shlex.quote(p)})" for p in PROPS)
    code, out = _shell(serial, script, timeout=15)
    props = {}
    for line in out.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            if key in PROPS:
                props[key] = value.strip()
    return props


def _module_matches(module, spec, aliases):
    names = {spec.lower()}
    names.update(alias.lower() for alias in aliases)
    return (module.get("id", "").lower() in names
            or module.get("name", "").lower() in names)


def collect_root_state(serial, package=""):
    if not serial:
        return {
            "collected": dt.datetime.now().isoformat(timespec="seconds"),
            "type": "unknown", "variant": "unknown",
            "error": "no device serial",
            "modules": [], "required_modules": {}, "modules_state": "UNKNOWN",
        }
    props = _props(serial)
    packages = _installed_packages(serial)

    code, su_out = _shell(serial, "su -c id", timeout=15)
    su_id = su_out.strip() if code == 0 else ""
    su_available = code == 0 and "uid=0" in su_id

    magisk_str = magisk_code = ""
    magisk_path = False
    if su_available:
        sc, out = _su(serial, 'echo "STR=$(magisk -v 2>/dev/null)"; echo "VER=$(magisk -V 2>/dev/null)"; [ -d /data/adb/magisk ] && echo "DIR=yes"')
        magisk_str = re.search(r"(?m)^STR=(.*)$", out)
        magisk_code = re.search(r"(?m)^VER=(.*)$", out)
        magisk_str = magisk_str.group(1).strip() if magisk_str else ""
        magisk_code = magisk_code.group(1).strip() if magisk_code else ""
        magisk_path = bool(re.search(r"(?m)^DIR=yes$", out))
    else:
        sc, out = _shell(serial, "magisk -v 2>/dev/null; magisk -V 2>/dev/null")
        if sc == 0 and out:
            lines = [line.strip() for line in out.splitlines() if line.strip()]
            magisk_str = lines[0] if lines else ""
            magisk_code = lines[1] if len(lines) > 1 else ""

    env_pkg = os.environ.get("MAGISK_PKG", "").strip()
    manager_pkg = ""
    if env_pkg and (env_pkg in packages or _shell(serial, "pm path --user current " + shlex.quote(env_pkg))[1]):
        manager_pkg = env_pkg
    if not manager_pkg:
        for candidate in MAGISK_MANAGERS:
            if candidate in packages:
                manager_pkg = candidate
                break
    if not manager_pkg:
        for candidate in sorted(packages):
            if "magisk" in candidate.lower():
                manager_pkg = candidate
                break
    manager_name, manager_code = _manager_info(serial, manager_pkg)

    magisk_installed = bool(magisk_str or magisk_code or magisk_path or manager_pkg)
    magisk_variant = ""
    upper = magisk_str.upper()
    if "KITSUNE" in upper or "DELTA" in upper:
        magisk_variant = "Kitsune Mask"
    elif "ALPHA" in upper:
        magisk_variant = "Magisk Alpha"
    elif "MAGISK" in upper:
        magisk_variant = "Magisk"
    if not magisk_variant:
        magisk_variant = MAGISK_VARIANT_BY_PKG.get(manager_pkg, "")
    if magisk_installed and not magisk_variant:
        magisk_variant = "Magisk (unknown fork)"

    kernelsu = {"detected": False, "variant": "", "manager_package": "", "version": ""}
    ksu_pkg = next((pkg for pkg in KSU_MANAGERS if pkg in packages), "")
    ksu_version = ""
    if su_available:
        kc, kout = _su(serial, 'ksud -V 2>/dev/null || ksud -v 2>/dev/null || true; [ -d /data/adb/ksu ] && echo "KSUDIR=yes"')
        ksu_dir = bool(re.search(r"(?m)^KSUDIR=yes$", kout))
        ksu_version = "\n".join(
            line.strip() for line in kout.splitlines() if line.strip() and not line.startswith("KSUDIR=")
        ).strip()
    else:
        ksu_dir = False
    if ksu_pkg or ksu_version or ksu_dir:
        kernelsu = {
            "detected": True,
            "variant": KSU_MANAGERS.get(ksu_pkg, "KernelSU"),
            "manager_package": ksu_pkg,
            "version": ksu_version,
            "manager_version_name": _manager_info(serial, ksu_pkg)[0] if ksu_pkg else "",
            "manager_version_code": _manager_info(serial, ksu_pkg)[1] if ksu_pkg else "",
        }

    apatch = {"detected": False, "variant": "", "manager_package": "", "version": ""}
    ap_pkg = next((pkg for pkg in APATCH_MANAGERS if pkg in packages), "")
    ap_version = ""
    ap_dir = False
    if su_available:
        ac, aout = _su(serial, 'apd -V 2>/dev/null || apd -v 2>/dev/null || true; [ -d /data/adb/ap ] && echo "APDIR=yes"')
        ap_dir = bool(re.search(r"(?m)^APDIR=yes$", aout))
        ap_version = "\n".join(
            line.strip() for line in aout.splitlines() if line.strip() and not line.startswith("APDIR=")
        ).strip()
    if ap_pkg or ap_version or ap_dir:
        apatch = {
            "detected": True,
            "variant": APATCH_MANAGERS.get(ap_pkg, "APatch"),
            "manager_package": ap_pkg,
            "version": ap_version,
            "manager_version_name": _manager_info(serial, ap_pkg)[0] if ap_pkg else "",
            "manager_version_code": _manager_info(serial, ap_pkg)[1] if ap_pkg else "",
        }

    supersu = "eu.chainfire.supersu" in packages

    if magisk_installed:
        root_type, root_variant = "magisk", magisk_variant
    elif kernelsu["detected"]:
        root_type, root_variant = "kernelsu", kernelsu["variant"]
    elif apatch["detected"]:
        root_type, root_variant = "apatch", apatch["variant"]
    elif su_available:
        root_type = "su"
        root_variant = "SuperSU" if supersu else "unrecognized su"
    else:
        root_type, root_variant = "none", "unrooted"

    modules = []
    modules_readable = False
    if su_available:
        mc, mout = _su(serial, MODULES_SCRIPT, timeout=30)
        modules_readable = "__BST_MODULES_OK__" in mout
        for line in mout.splitlines():
            if line.strip() == "__BST_MODULES_OK__":
                continue
            fields = line.split("\t")
            if len(fields) < 6 or not fields[0].strip():
                continue
            mod_id, name, version, version_code, disabled, removed = [f.strip() for f in fields[:6]]
            disabled_bool = disabled == "1"
            removed_bool = removed == "1"
            state = "removed" if removed_bool else ("disabled" if disabled_bool else "enabled")
            modules.append({
                "id": mod_id, "name": name, "version": version,
                "versionCode": version_code,
                "disabled": disabled_bool, "removed": removed_bool, "state": state,
            })

    znext_spec = os.environ.get("MOD_ZNEXT", DEFAULT_ZNEXT) or DEFAULT_ZNEXT
    lsposed_spec = os.environ.get("MOD_LSPOSED", DEFAULT_LSPOSED) or DEFAULT_LSPOSED
    znext_aliases = ["zygisksu", "zygisk_next"] if znext_spec == DEFAULT_ZNEXT else []
    lsposed_aliases = ["zygisk_lsposed", "zygisk_vector", "lsposed", "vector"] if lsposed_spec == DEFAULT_LSPOSED else []
    required = {}
    for spec, aliases in ((znext_spec, znext_aliases), (lsposed_spec, lsposed_aliases)):
        match = next((m for m in modules if _module_matches(m, spec, aliases)), None)
        required[spec] = {
            "spec": spec,
            "aliases": aliases,
            "found": bool(match),
            "id": match["id"] if match else "",
            "name": match["name"] if match else "",
            "state": match["state"] if match else "not found",
            "enabled": bool(match and match["state"] == "enabled"),
        }
    entries = list(required.values())
    if not modules_readable or not entries or any(e["state"] == "removed" for e in entries):
        modules_state = "UNKNOWN"
    elif all(e["enabled"] for e in entries):
        modules_state = "ON"
    elif any(not e["found"] for e in entries):
        modules_state = "UNKNOWN"
    elif not any(e["enabled"] for e in entries):
        modules_state = "OFF"
    else:
        modules_state = "MIXED"

    denylist = {
        "enforce": "UNKNOWN",
        "enforced": None,
        "packages": [],
        "target_in_denylist": None,
    }
    if su_available:
        dc, dout = _su(serial, 'magisk --sqlite "SELECT key,value FROM settings" 2>/dev/null')
        match = re.search(r"denylist[^\n]*value=([01])", dout)
        if match:
            denylist["enforced"] = match.group(1) == "1"
            denylist["enforce"] = "ON" if denylist["enforced"] else "OFF"
        pc, pout = _su(serial, "magisk --denylist ls 2>/dev/null")
        if pc == 0:
            for line in pout.splitlines():
                pkg = line.split("|", 1)[0].strip()
                if pkg and re.fullmatch(r"[A-Za-z0-9_.]+", pkg) and pkg not in denylist["packages"]:
                    denylist["packages"].append(pkg)
            if package:
                denylist["target_in_denylist"] = package in denylist["packages"]

    qemu = props.get("ro.kernel.qemu", "")
    hardware = props.get("ro.hardware", "")
    characteristics = props.get("ro.build.characteristics", "")
    fingerprint = props.get("ro.build.fingerprint", "")
    is_emulator = (
        serial.startswith("emulator-")
        or qemu == "1"
        or hardware.lower() in ("goldfish", "ranchu", "vbox86")
        or "emulator" in characteristics.lower()
        or "generic" in fingerprint.lower()
    )

    return {
        "collected": dt.datetime.now().isoformat(timespec="seconds"),
        "type": root_type,
        "variant": root_variant,
        "target": package,
        "su": {"available": su_available, "id": su_id},
        "magisk": {
            "installed": magisk_installed,
            "variant": magisk_variant if magisk_installed else "",
            "binary": magisk_str,
            "version_code": magisk_code,
            "manager_package": manager_pkg,
            "manager_version_name": manager_name,
            "manager_version_code": manager_code,
            "data_dir": magisk_path,
        },
        "kernelsu": kernelsu,
        "apatch": apatch,
        "modules": modules,
        "modules_readable": modules_readable,
        "required_modules": required,
        "modules_state": modules_state,
        "denylist": denylist,
        "emulator": {
            "is_emulator": is_emulator,
            "qemu": qemu,
            "hardware": hardware,
            "characteristics": characteristics,
        },
        "props": {key: props.get(key, "") for key in (
            "ro.product.model", "ro.product.device", "ro.build.version.release",
            "ro.build.version.sdk", "ro.build.fingerprint",
        )},
    }


def render_root_state(state):
    if not isinstance(state, dict):
        return "root state unavailable\n"
    lines = []
    lines.append(f"collected={state.get('collected', '')}")
    lines.append(f"root_type={state.get('type', 'unknown')}")
    lines.append(f"root_variant={state.get('variant', 'unknown')}")
    if state.get("error"):
        lines.append(f"error={state['error']}")
    su = state.get("su") or {}
    lines.append(f"su_available={su.get('available', False)}")
    if su.get("id"):
        lines.append(f"su_id={su.get('id')}")
    magisk = state.get("magisk") or {}
    if magisk.get("installed"):
        lines.append(f"magisk_binary={magisk.get('binary', '')} (code {magisk.get('version_code', '')})")
        lines.append(
            f"magisk_manager={magisk.get('manager_package', '')} "
            f"({magisk.get('manager_version_name', '')} / {magisk.get('manager_version_code', '')})"
        )
        lines.append(f"magisk_data_dir={magisk.get('data_dir', False)}")
    ksu = state.get("kernelsu") or {}
    if ksu.get("detected"):
        lines.append(f"kernelsu={ksu.get('variant', '')} version={ksu.get('version', '')} manager={ksu.get('manager_package', '')}")
    apatch = state.get("apatch") or {}
    if apatch.get("detected"):
        lines.append(f"apatch={apatch.get('variant', '')} version={apatch.get('version', '')} manager={apatch.get('manager_package', '')}")
    lines.append(f"modules_readable={state.get('modules_readable', False)}")
    modules = state.get("modules") or []
    lines.append(f"modules ({len(modules)}) id | name | version | state:")
    for mod in modules:
        lines.append(
            f"  {mod.get('id', '')} | {mod.get('name', '')} | {mod.get('version', '')} | {mod.get('state', '')}"
        )
    lines.append(f"modules_state={state.get('modules_state', 'UNKNOWN')}")
    for spec, info in (state.get("required_modules") or {}).items():
        lines.append(
            f"required_module={spec} found={info.get('found')} id={info.get('id', '')} "
            f"state={info.get('state', '')} enabled={info.get('enabled')}"
        )
    denylist = state.get("denylist") or {}
    lines.append(f"denylist_enforce={denylist.get('enforce', 'UNKNOWN')}")
    if state.get("target"):
        lines.append(f"denylist_target_in_list={denylist.get('target_in_denylist')}")
    packages = denylist.get("packages") or []
    lines.append(f"denylist_packages ({len(packages)}):")
    for pkg in packages:
        lines.append(f"  {pkg}")
    emulator = state.get("emulator") or {}
    lines.append(f"emulator={emulator.get('is_emulator', False)}")
    lines.append(f"props={state.get('props', {})}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    import argparse
    import json
    ap = argparse.ArgumentParser(description="Show device root/module state")
    ap.add_argument("serial")
    ap.add_argument("package", nargs="?", default="")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    data = collect_root_state(args.serial, args.package)
    print(json.dumps(data, indent=2, ensure_ascii=False) if args.json else render_root_state(data), end="")
