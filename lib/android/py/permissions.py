#!/usr/bin/env python3
"""Grant an Android app's runtime permissions and handle permission dialogs.

The harness launches the target app itself; a permission dialog left on screen makes
the rest of the flow read the wrong window and makes the evidence video show a dialog
instead of the app. So before launch the runtime permissions declared by the package
are granted with `pm grant` (and special appops with `cmd appops set`), the device
location service is enabled, then any dialog that still appears is tapped through by
its permission-controller resource-id or label. The GMS Location Accuracy prompt is
accepted ("Turn on"), not declined, because the test device is isolated and the target
is allowed every access it requests.

Every grant and dialog tap is recorded; with --evidence-dir the record lands in
meta.json ("permissions") and logs/permissions.{json,txt}. AUTO_GRANT=0 disables the
actual granting (the state is still inspected and recorded).
"""
import argparse
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

DANGEROUS = [
    "android.permission.READ_CALENDAR",
    "android.permission.WRITE_CALENDAR",
    "android.permission.CAMERA",
    "android.permission.READ_CONTACTS",
    "android.permission.WRITE_CONTACTS",
    "android.permission.GET_ACCOUNTS",
    "android.permission.ACCESS_FINE_LOCATION",
    "android.permission.ACCESS_COARSE_LOCATION",
    "android.permission.RECORD_AUDIO",
    "android.permission.READ_PHONE_STATE",
    "android.permission.READ_PHONE_NUMBERS",
    "android.permission.CALL_PHONE",
    "android.permission.ANSWER_PHONE_CALLS",
    "android.permission.READ_CALL_LOG",
    "android.permission.WRITE_CALL_LOG",
    "android.permission.ADD_VOICEMAIL",
    "android.permission.USE_SIP",
    "android.permission.PROCESS_OUTGOING_CALLS",
    "android.permission.BODY_SENSORS",
    "android.permission.SEND_SMS",
    "android.permission.RECEIVE_SMS",
    "android.permission.READ_SMS",
    "android.permission.RECEIVE_WAP_PUSH",
    "android.permission.RECEIVE_MMS",
    "android.permission.READ_EXTERNAL_STORAGE",
    "android.permission.WRITE_EXTERNAL_STORAGE",
    "android.permission.READ_MEDIA_IMAGES",
    "android.permission.READ_MEDIA_VIDEO",
    "android.permission.READ_MEDIA_AUDIO",
    "android.permission.READ_MEDIA_VISUAL_USER_SELECTED",
    "android.permission.POST_NOTIFICATIONS",
    "android.permission.BLUETOOTH_SCAN",
    "android.permission.BLUETOOTH_CONNECT",
    "android.permission.BLUETOOTH_ADVERTISE",
    "android.permission.NEARBY_WIFI_DEVICES",
    "android.permission.ACTIVITY_RECOGNITION",
    "android.permission.ACCESS_MEDIA_LOCATION",
    "android.permission.ACCESS_BACKGROUND_LOCATION",
]
SPECIAL_OPS = {
    "android.permission.SYSTEM_ALERT_WINDOW": "SYSTEM_ALERT_WINDOW",
    "android.permission.WRITE_SETTINGS": "WRITE_SETTINGS",
    "android.permission.MANAGE_EXTERNAL_STORAGE": "MANAGE_EXTERNAL_STORAGE",
    "android.permission.REQUEST_INSTALL_PACKAGES": "REQUEST_INSTALL_PACKAGES",
    "android.permission.SCHEDULE_EXACT_ALARM": "SCHEDULE_EXACT_ALARM",
    "android.permission.USE_FULL_SCREEN_INTENT": "USE_FULL_SCREEN_INTENT",
    "android.permission.PACKAGE_USAGE_STATS": "GET_USAGE_STATS",
    "android.permission.ACCESS_NOTIFICATION_POLICY": "ACCESS_NOTIFICATION_POLICY",
}
# Order matters: foreground location before background, FINE before COARSE.
GRANT_ORDER = [
    "android.permission.ACCESS_FINE_LOCATION",
    "android.permission.ACCESS_COARSE_LOCATION",
]
DIALOG_IDS = [
    "permission_allow_all_button",
    "permission_allow_button",
    "permission_allow_foreground_only_button",
    "permission_allow_one_time_button",
    "permission_allow_always_button",
    "permission_continue_button",
]
DIALOG_LABELS = [
    "Allow all",
    "While using the app",
    "Only this time",
    "Allow all the time",
    "Allow",
    "ALLOW",
    "Continue",
    "CONTINUE",
]
# Google Play services' "Location Accuracy" prompt is not a permission dialog, but it
# appears right after launch on the same window stack and would otherwise be recorded
# instead of the target app. The target is allowed every access it requests, so accept
# the prompt (turn Google Location Accuracy on) instead of declining it.
LOCATION_ALLOW_LABELS = [
    "Turn on",
    "TURN ON",
    "Enable",
    "ENABLE",
    "Allow",
    "ALLOW",
    "Aktifkan",
    "AKTIFKAN",
    "Izinkan",
    "IZINKAN",
    "Agree",
    "AGREE",
    "Continue",
    "CONTINUE",
    "Yes",
    "YES",
    "OK",
    "Ok",
    "Got it",
    "GOT IT",
]
LOCATION_ALLOW_IDS = [
    "button1",
    "enable_button",
    "turn_on_button",
    "location_accuracy_enable_button",
]
LOCATION_DENY_LABELS = {
    "no thanks",
    "no, thanks",
    "not now",
    "skip",
    "cancel",
    "no",
    "later",
}
RUNTIME_PROOF_OPS = {
    "android.permission.ACCESS_FINE_LOCATION": "FINE_LOCATION",
    "android.permission.ACCESS_COARSE_LOCATION": "COARSE_LOCATION",
}


def _now():
    return dt.datetime.now().isoformat(timespec="seconds")


def _run(serial, args, timeout=30):
    try:
        return subprocess.run(
            ["adb", "-s", serial, *[str(a) for a in args]],
            capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _shell(serial, command, timeout=30):
    result = _run(serial, ["shell", command], timeout=timeout)
    if not result:
        return -1, ""
    return result.returncode, (result.stdout or "").replace("\r", "")


def auto_grant_enabled():
    value = os.environ.get("AUTO_GRANT", "1").strip().lower()
    return value not in ("0", "false", "no", "off")


def _location_mode(serial):
    code, out = _shell(serial, "settings get secure location_mode", timeout=10)
    if code == 0:
        value = out.strip()
        if value.isdigit():
            return value
    return "unknown"


def _location_state(serial, user=None):
    command = "cmd location is-location-enabled"
    if user:
        command += f" --user {shlex.quote(str(user))}"
    code, out = _shell(serial, command, timeout=10)
    if code == 0:
        lines = [line.strip().lower() for line in out.splitlines() if line.strip()]
        if lines and lines[0].startswith("true"):
            return "enabled"
        if lines and lines[0].startswith("false"):
            return "disabled"
    mode = _location_mode(serial)
    if mode != "unknown":
        return "disabled" if mode == "0" else "enabled"
    return "unknown"


def _ensure_location(serial, user=None):
    before = _location_state(serial, user)
    location = {"before": before, "action": "already-enabled", "after": before, "error": ""}
    if before == "enabled":
        return location
    errors = []
    user_arg = f" --user {shlex.quote(str(user))}" if user else ""
    for command in (
        f"cmd location set-location-enabled true{user_arg}",
        "settings put secure location_mode 3",
    ):
        code, out = _shell(serial, command, timeout=15)
        if code == 0:
            after = _location_state(serial, user)
            if after == "enabled":
                location.update(action="enabled", after=after)
                return location
        else:
            error = (out or f"exit {code}").strip()
            errors.append(error.splitlines()[0] if error else f"exit {code}")
    after = _location_state(serial, user)
    location["after"] = after
    if after == "enabled":
        location["action"] = "enabled"
    else:
        location["action"] = "failed"
        location["error"] = (errors[-1] if errors else "location service did not turn on")[:300]
    return location


def _current_user(serial):
    code, out = _shell(serial, "am get-current-user", timeout=10)
    if code == 0:
        match = re.search(r"\b(\d+)\b", out)
        if match:
            return match.group(1)
    return "0"


def _package_section(dump, package):
    match = re.search(r"(?m)^([ \t]*)Package \[" + re.escape(package) + r"\].*$", dump or "")
    if not match:
        return ""
    indent = match.group(1)
    rest = dump[match.end():]
    end = re.search(r"(?m)^" + re.escape(indent) + r"\S", rest)
    return rest[:end.start()] if end else rest


def _user_section(section, user):
    lines = section.splitlines()
    start = None
    for index, line in enumerate(lines):
        match = re.match(r"^\s*User (\d+):", line)
        if not match:
            continue
        if match.group(1) == user:
            start = index + 1
            break
    if start is None:
        return section
    end = len(lines)
    for index in range(start, len(lines)):
        if re.match(r"^\s*User \d+:", lines[index]):
            end = index
            break
    return "\n".join(lines[start:end])


def _block_entries(text, header):
    lines = text.splitlines()
    entries = []
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if stripped == header or stripped.startswith(header + " "):
            base_indent = len(lines[index]) - len(lines[index].lstrip())
            index += 1
            while index < len(lines):
                line = lines[index]
                if not line.strip():
                    index += 1
                    continue
                indent = len(line) - len(line.lstrip())
                if indent <= base_indent:
                    break
                entries.append(line.strip())
                index += 1
            continue
        index += 1
    return entries


def inspect(serial, package, user=None):
    user = user or _current_user(serial)
    result = _run(serial, ["shell", f"dumpsys package {shlex.quote(package)}"], timeout=45)
    dump = (result.stdout or "") if result else ""
    if not result or result.returncode != 0 or not dump.strip():
        return {
            "package": package, "user": user, "installed": False,
            "error": "dumpsys package unavailable",
            "requested": [], "runtime": {}, "runtime_listed": False,
        }
    section = _package_section(dump, package)
    if not section:
        return {
            "package": package, "user": user, "installed": False,
            "error": "package not installed",
            "requested": [], "runtime": {}, "runtime_listed": False,
        }
    requested_entries = _block_entries(section, "requested permissions:")
    requested = []
    for entry in requested_entries:
        match = re.match(r"^([A-Za-z0-9_.]+)", entry)
        if match:
            requested.append(match.group(1))
    scoped = _user_section(section, user)
    runtime_entries = _block_entries(scoped, "runtime permissions:")
    runtime_listed = bool(runtime_entries)
    runtime = {}
    for entry in runtime_entries:
        match = re.match(r"^([A-Za-z0-9_.]+):\s*granted=(true|false)", entry)
        if match:
            runtime[match.group(1)] = match.group(2) == "true"
    return {
        "package": package, "user": user, "installed": True, "error": "",
        "requested": requested, "runtime": runtime, "runtime_listed": runtime_listed,
    }


def _grant_order(perms):
    head = [p for p in GRANT_ORDER if p in perms]
    tail = [p for p in perms if "BACKGROUND" in p]
    middle = sorted(p for p in perms if p not in head and p not in tail)
    return head + middle + tail


def _appop_get(serial, user, package, op):
    for command in (
        f"cmd appops get --user {shlex.quote(user)} {shlex.quote(package)} {shlex.quote(op)}",
        f"appops get {shlex.quote(package)} {shlex.quote(op)}",
    ):
        code, out = _shell(serial, command, timeout=15)
        if code != 0 or not out.strip():
            continue
        if "No operations" in out:
            return "default"
        for line in out.splitlines():
            if "Uid mode" in line:
                continue
            match = re.search(rf"{re.escape(op)}:\s*([A-Za-z_]+)", line)
            if match:
                return match.group(1)
        match = re.search(r"\b(allow|deny|ignore|foreground|default|errored)\b", out)
        if match:
            return match.group(1)
    return "unknown"


def _appop_set(serial, user, package, op):
    for command in (
        f"cmd appops set --user {shlex.quote(user)} {shlex.quote(package)} {shlex.quote(op)} allow",
        f"appops set {shlex.quote(package)} {shlex.quote(op)} allow",
    ):
        result = _run(serial, ["shell", command], timeout=20)
        if result and result.returncode == 0:
            return True, ""
        error = "\n".join(x.strip() for x in ((result.stderr if result else ""), (result.stdout if result else "")) if x and x.strip())
        last_error = error
    return False, last_error if "last_error" in locals() else "appops set failed"


def record_evidence(evidence_dir, record):
    if not evidence_dir:
        return
    directory = Path(evidence_dir)
    if not (directory / "meta.json").is_file():
        return
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from evidence import Evidence
        ev = Evidence.load(directory)
        ev.record_permissions(record)
    except Exception as error:
        sys.stderr.write(f"  WARN: could not record permission evidence: {error}\n")


def render_text(record):
    lines = [
        f"time={record.get('time', '')}",
        f"package={record.get('package', '')}",
        f"user={record.get('user', '')}",
        f"auto_grant={record.get('auto_grant')}",
    ]
    if record.get("error"):
        lines.append(f"error={record['error']}")
    summary = record.get("summary") or {}
    lines.append(
        f"summary: granted={summary.get('granted', 0)} "
        f"already_granted={summary.get('already_granted', 0)} "
        f"failed={summary.get('failed', 0)} skipped={summary.get('skipped', 0)} "
        f"total={summary.get('total', 0)}"
    )
    location = record.get("location") or {}
    if location:
        line = (
            f"location: before={location.get('before', '')} "
            f"action={location.get('action', '')} after={location.get('after', '')}"
        )
        if location.get("error"):
            line += f" error={location['error']}"
        lines.append(line)
    for item in record.get("runtime", []):
        line = (
            f"runtime {item.get('permission')}: before={item.get('before')} "
            f"action={item.get('action')} after={item.get('after')}"
        )
        if item.get("error"):
            line += f" error={item['error']}"
        lines.append(line)
    for item in record.get("special", []):
        line = (
            f"special {item.get('permission')} [{item.get('op')}]: before={item.get('before')} "
            f"action={item.get('action')} after={item.get('after')}"
        )
        if item.get("error"):
            line += f" error={item['error']}"
        lines.append(line)
    return "\n".join(lines) + "\n"


def grant_permissions(serial, package, user=None, evidence_dir=None, json_out=None, proof_dir=None):
    user = user or _current_user(serial)
    allow = auto_grant_enabled()
    state = inspect(serial, package, user)
    record = {
        "kind": "grant", "time": _now(), "package": package, "user": user,
        "auto_grant": allow, "installed": state["installed"],
        "error": state["error"], "runtime": [], "special": [], "location": {},
        "summary": {"granted": 0, "already_granted": 0, "failed": 0, "skipped": 0, "total": 0},
    }
    if not state["installed"]:
        print(f"  permissions: {package} not installed — nothing to grant")
        record["summary"]["error"] = state["error"]
        _finish_permissions(record, evidence_dir, json_out)
        return record

    if allow:
        location = _ensure_location(serial, user)
        if location["action"] == "enabled":
            print("  permissions: device location service enabled")
        elif location["action"] == "failed":
            print(f"  permissions: WARN device location service not enabled: {location['error']}")
        else:
            print("  permissions: device location service already enabled")
    else:
        state_before = _location_state(serial, user)
        location = {"before": state_before, "action": "skipped", "after": state_before, "error": ""}
    record["location"] = location

    runtime_before = state["runtime"]
    if state["runtime_listed"]:
        runtime_permissions = list(runtime_before.keys())
    else:
        runtime_permissions = [p for p in DANGEROUS if p in state["requested"]]
    runtime_permissions = _grant_order(runtime_permissions)

    for permission in runtime_permissions:
        before = runtime_before.get(permission)
        before_text = "granted" if before is True else ("denied" if before is False else "unknown")
        item = {"kind": "runtime", "permission": permission, "before": before_text,
                "action": "", "after": before_text, "error": ""}
        if before is True:
            item["action"] = "already-granted"
            record["summary"]["already_granted"] += 1
        elif not allow:
            item["action"] = "skipped"
            record["summary"]["skipped"] += 1
        else:
            result = _run(serial, ["shell", f"pm grant --user {shlex.quote(user)} {shlex.quote(package)} {shlex.quote(permission)}"], timeout=25)
            if result and result.returncode == 0:
                item["action"] = "granted"
                record["summary"]["granted"] += 1
                print(f"  permissions: granted {permission}")
            else:
                err = "\n".join(x.strip() for x in ((result.stderr if result else ""), (result.stdout if result else "")) if x and x.strip())
                item["action"] = "failed"
                item["error"] = (err.splitlines()[0] if err else "pm grant failed")[:300]
                record["summary"]["failed"] += 1
                print(f"  permissions: WARN pm grant failed for {permission}: {item['error']}")
        record["summary"]["total"] += 1
        record["runtime"].append(item)

    for permission, op in SPECIAL_OPS.items():
        if permission not in state["requested"]:
            continue
        before = _appop_get(serial, user, package, op)
        item = {"kind": "special", "permission": permission, "op": op,
                "before": before, "action": "", "after": before, "error": "", "result": ""}
        if before in ("allow", "foreground"):
            item["action"] = "already-granted"
            record["summary"]["already_granted"] += 1
        elif not allow:
            item["action"] = "skipped"
            record["summary"]["skipped"] += 1
        else:
            ok, err = _appop_set(serial, user, package, op)
            item["action"] = "granted" if ok else "failed"
            item["result"] = "allow" if ok else ""
            if ok:
                record["summary"]["granted"] += 1
                print(f"  permissions: granted {permission} (appops {op})")
            else:
                item["error"] = (err or "appops set failed")[:300]
                record["summary"]["failed"] += 1
                print(f"  permissions: WARN appops set failed for {op}: {item['error']}")
        record["summary"]["total"] += 1
        record["special"].append(item)

    final_state = inspect(serial, package, user) if (allow and state["installed"]) else state
    runtime_after = final_state.get("runtime") or {}
    for item in record["runtime"]:
        permission = item["permission"]
        if permission in runtime_after:
            item["after"] = "granted" if runtime_after[permission] else "denied"
        else:
            item["after"] = "granted" if item["action"] == "granted" else item["after"]
    for item in record["special"]:
        after = _appop_get(serial, user, package, item["op"])
        item["after"] = after
        if item["action"] == "granted":
            item["result"] = after

    summary = record["summary"]
    print(
        f"  permissions: {package} (user {user}) — granted {summary['granted']}, "
        f"already {summary['already_granted']}, failed {summary['failed']}, "
        f"skipped {summary['skipped']} (total {summary['total']})"
        + ("" if allow else " [AUTO_GRANT=0]")
    )
    target_dir = proof_dir or evidence_dir
    if target_dir:
        proof = save_proof(serial, package, user, target_dir, record)
        if proof:
            record["proof"] = proof
    _finish_permissions(record, evidence_dir, json_out)
    return record


def _finish_permissions(record, evidence_dir, json_out):
    if json_out:
        try:
            Path(json_out).write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        except OSError as error:
            sys.stderr.write(f"  WARN: could not write permissions JSON: {error}\n")
    if evidence_dir:
        directory = Path(evidence_dir)
        logs = directory / "logs"
        try:
            logs.mkdir(parents=True, exist_ok=True)
            (logs / "permissions.json").write_text(
                json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            (logs / "permissions.txt").write_text(render_text(record), encoding="utf-8")
        except OSError:
            pass
        record_evidence(evidence_dir, record)


def save_proof(serial, package, user=None, evidence_dir=None, record=None):
    """Write raw post-grant proof files into <bundle>/logs/.

    permissions_after_dumpsys.txt is the unedited package dump (runtime permission
    flags included); appops_after.txt lists every requested special op and its state.
    """
    if not evidence_dir:
        return {}
    logs = Path(evidence_dir) / "logs"
    try:
        logs.mkdir(parents=True, exist_ok=True)
        user = str(user or (record or {}).get("user") or _current_user(serial))
        result = _run(serial, ["shell", f"dumpsys package {shlex.quote(package)}"], timeout=45)
        dump = (result.stdout or "").replace("\r", "") if result else ""
        (logs / "permissions_after_dumpsys.txt").write_text(dump, encoding="utf-8")
        ops = []
        for item in (record or {}).get("special", []):
            op = item.get("op")
            if op and op not in ops:
                ops.append(op)
        for item in (record or {}).get("runtime", []):
            op = RUNTIME_PROOF_OPS.get(item.get("permission"))
            if op and op not in ops:
                ops.append(op)
        lines = [
            f"# captured {_now()}",
            f"package={package}",
            f"user={user}",
            f"location_service={_location_state(serial, user)}",
            f"location_mode={_location_mode(serial)}",
        ]
        for op in ops:
            lines.append(f"{op}={_appop_get(serial, user, package, op)}")
        (logs / "appops_after.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as error:
        sys.stderr.write(f"  WARN: could not write permission proof: {error}\n")
        return {}
    return {
        "dumpsys": "logs/permissions_after_dumpsys.txt",
        "appops": "logs/appops_after.txt",
    }


def _focus_line(serial):
    code, out = _shell(serial, "dumpsys window", timeout=20)
    for line in out.splitlines():
        if "mCurrentFocus=" in line:
            return line.strip()
    return ""


def _dump_ui(serial):
    remote = "/sdcard/bst_perm_ui.xml"
    _shell(serial, f"rm -f {remote}; uiautomator dump {remote} >/dev/null 2>&1", timeout=15)
    result = _run(serial, ["exec-out", "cat", remote], timeout=15)
    if not result or result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        return ET.fromstring(result.stdout)
    except ET.ParseError:
        return None


def _tap(serial, node):
    match = re.match(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", node.get("bounds", ""))
    if not match:
        return False
    x1, y1, x2, y2 = map(int, match.groups())
    if x2 <= x1 or y2 <= y1:
        return False
    x, y = (x1 + x2) // 2, (y1 + y2) // 2
    result = _run(serial, ["shell", f"input tap {x} {y}"], timeout=15)
    return bool(result and result.returncode == 0)


def _find_dialog_button(root):
    nodes = list(root.iter("node"))
    for wanted in DIALOG_IDS:
        for node in nodes:
            rid = node.get("resource-id", "")
            if rid.endswith(":" + wanted) or rid == wanted:
                if _nonzero(node):
                    return node, rid.split("/")[-1], (node.get("text") or wanted)
    for wanted in DIALOG_LABELS:
        for node in nodes:
            if (node.get("text") or "").strip() == wanted and _nonzero(node):
                return node, node.get("resource-id", "").split("/")[-1], wanted
    return None, "", ""


def _nonzero(node):
    match = re.match(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", node.get("bounds", ""))
    if not match:
        return False
    x1, y1, x2, y2 = map(int, match.groups())
    return x2 > x1 and y2 > y1


def _dialog_kind(focus):
    lowered = focus.lower()
    if ("permissioncontroller" in lowered or "packageinstaller" in lowered
            or "grantpermissions" in lowered or "permission.ui" in lowered):
        return "permission"
    if ("locationsettingschecker" in lowered
            or ("com.google.android.gms" in lowered and "location" in lowered)):
        return "location_accuracy"
    return ""


def _is_permission_window(focus):
    return _dialog_kind(focus) == "permission"


def _find_location_button(root):
    nodes = list(root.iter("node"))
    for wanted in LOCATION_ALLOW_LABELS:
        for node in nodes:
            text = (node.get("text") or "").strip()
            if text.lower() == wanted.lower() and _nonzero(node):
                return node, node.get("resource-id", "").split("/")[-1], text
    for wanted in LOCATION_ALLOW_IDS:
        for node in nodes:
            rid = node.get("resource-id", "")
            if not (rid == wanted or rid.endswith("/" + wanted)) or not _nonzero(node):
                continue
            text = (node.get("text") or "").strip()
            if text.lower() in LOCATION_DENY_LABELS:
                continue
            return node, rid.split("/")[-1], text or rid.split("/")[-1]
    return None, "", ""


def dismiss_dialogs(serial, package="", evidence_dir=None, max_rounds=8):
    taps = []
    for _ in range(max_rounds):
        focus = _focus_line(serial)
        kind = _dialog_kind(focus)
        if not kind:
            break
        root = _dump_ui(serial)
        if root is None:
            time.sleep(0.8)
            continue
        if kind == "location_accuracy":
            node, resource_id, label = _find_location_button(root)
        else:
            node, resource_id, label = _find_dialog_button(root)
        if node is None:
            print(f"  {kind} dialog: no allow button found — leaving it for the operator")
            break
        if _tap(serial, node):
            taps.append({"label": label, "resource_id": resource_id, "dialog": kind})
            prefix = "location prompt" if kind == "location_accuracy" else "permission dialog"
            print(f"  {prefix}: tapped {label or resource_id}")
            time.sleep(1.0)
        else:
            break
    if taps:
        record = {"kind": "dialog", "time": _now(), "package": package, "taps": taps}
        if evidence_dir:
            directory = Path(evidence_dir)
            try:
                logs = directory / "logs"
                logs.mkdir(parents=True, exist_ok=True)
                with (logs / "permission_dialogs.txt").open("a", encoding="utf-8") as stream:
                    for tap in taps:
                        stream.write(
                            f"{record['time']} package={package} dialog={tap.get('dialog', '')} "
                            f"tap={tap.get('label') or tap.get('resource_id')} "
                            f"res={tap.get('resource_id', '')}\n"
                        )
            except OSError:
                pass
            record_evidence(evidence_dir, record)
    return taps


def main(argv=None):
    parser = argparse.ArgumentParser(description="Android runtime permission helper")
    sub = parser.add_subparsers(dest="command", required=True)

    grant = sub.add_parser("grant")
    grant.add_argument("serial")
    grant.add_argument("package")
    grant.add_argument("--user", default="")
    grant.add_argument("--evidence-dir", default="")
    grant.add_argument("--json", default="")
    grant.add_argument("--proof-dir", default="")

    dismiss = sub.add_parser("dismiss")
    dismiss.add_argument("serial")
    dismiss.add_argument("package", nargs="?", default="")
    dismiss.add_argument("--evidence-dir", default="")
    dismiss.add_argument("--max-rounds", type=int, default=8)

    args = parser.parse_args(argv)
    if args.command == "grant":
        record = grant_permissions(
            args.serial, args.package, user=args.user or None,
            evidence_dir=args.evidence_dir or None, json_out=args.json or None,
            proof_dir=args.proof_dir or None,
        )
        return 0 if not record.get("error") or record.get("installed") else 0
    dismiss_dialogs(
        args.serial, args.package or "",
        evidence_dir=args.evidence_dir or None, max_rounds=args.max_rounds,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
