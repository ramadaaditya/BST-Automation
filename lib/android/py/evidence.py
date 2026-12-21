#!/usr/bin/env python3
"""Evidence bundle for Android scenarios (video, checkpoints, logs, meta, report).

Enabled by RECORD=1. Layout:
    <RECORDINGS_DIR>/<package>_case<N>_<timestamp>/
        video/         screenrecord parts (auto) or camera.mp4 (secure)
        screenshots/   NN_label.png (auto) or manual NN_label.jpg (secure)
        logs/          logcat, device/integrity/signing snapshots, tool logs, UI XML
        meta.json      scenario, device, checkpoints, outcome, notes
        report.html    self-contained index over the bundle
        SHA256SUMS.txt hashes of every evidence file
"""
import argparse
import datetime as dt
import hashlib
import html
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

AUTOMATION = Path(__file__).resolve().parents[2]
DEFAULT_RECORDINGS = AUTOMATION / "recordings"
INTEGRITY_PROPS = [
    "ro.boot.verifiedbootstate", "ro.boot.flash.locked", "ro.boot.vbmeta.device_state",
    "ro.build.tags", "ro.build.type", "ro.debuggable", "ro.secure", "ro.build.fingerprint",
    "ro.boot.veritymode", "ro.product.model", "ro.build.version.release", "ro.build.version.security_patch",
]
EMU_PROPS = [
    "ro.kernel.qemu", "ro.hardware", "ro.product.model", "ro.product.device", "ro.build.characteristics",
]
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def _env_flag(name):
    return os.environ.get(name, "").strip().lower() in ("1", "y", "yes", "true")


def _pause_enabled():
    if os.environ.get("EVIDENCE_PAUSE", "").strip().lower() in ("0", "n", "no", "false"):
        return False
    if _env_flag("EVIDENCE_NO_PAUSE"):
        return False
    if _env_flag("ASSUME_YES"):
        return False
    return True


def _prompt(message):
    sys.stderr.write(message)
    sys.stderr.flush()
    try:
        sys.stdin.readline()
    except (OSError, UnicodeError):
        pass


def _adb_cmd(serial, *args):
    return ["adb", "-s", serial, *args]


def _adb_run(serial, args, timeout=60):
    try:
        return subprocess.run(
            _adb_cmd(serial, *args), capture_output=True, text=True, timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _adb_shell(serial, command, timeout=30):
    result = _adb_run(serial, ["shell", command], timeout=timeout)
    if not result or result.returncode:
        return ""
    return result.stdout.strip()


def _getprop(serial, name):
    return _adb_shell(serial, f"getprop {shlex.quote(name)}", timeout=10)


def _read_pid(path):
    try:
        value = path.read_text().strip()
    except OSError:
        return None
    if value.isdigit():
        return int(value)
    return None


def _pid_alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _wait_gone(pid, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.2)
    return not _pid_alive(pid)


def _terminate(pid, signal_number, grace):
    if not _pid_alive(pid):
        return
    try:
        os.kill(pid, signal_number)
    except OSError:
        return
    if not _wait_gone(pid, grace):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return
        _wait_gone(pid, 3)


def _case_tag(case_name):
    name = Path(case_name or "case").stem
    match = re.match(r"(case\d+)", name)
    if match:
        return match.group(1)
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name) or "case"


def _safe_name(value, fallback="item"):
    text = re.sub(r"[^A-Za-z0-9._-]+", "_", value or "").strip("_")
    return text or fallback


def _unique_dir(base, prefix):
    base.mkdir(parents=True, exist_ok=True)
    candidate = base / prefix
    suffix = 2
    while candidate.exists():
        candidate = base / f"{prefix}-{suffix}"
        suffix += 1
    return candidate


class Evidence:
    def __init__(self, scenario="", case="", package="", version="", serial="",
                 mode="auto", base_dir=None, dir_path=None):
        self.scenario = scenario
        self.case = case
        self.package = package or ""
        self.serial = serial or ""
        self.version = version or ""
        self.mode = mode if mode in ("auto", "secure") else "auto"
        self.base_dir = Path(base_dir) if base_dir else Path(
            os.environ.get("RECORDINGS_DIR") or DEFAULT_RECORDINGS)
        self.pause = _pause_enabled()
        self.meta = {}
        self.dir = Path(dir_path) if dir_path else None
        if self.dir:
            self.vid_dir = self.dir / "video"
            self.shot_dir = self.dir / "screenshots"
            self.log_dir = self.dir / "logs"
            self.runtime = self.dir / ".runtime"

    @classmethod
    def load(cls, directory):
        directory = Path(directory)
        meta_path = directory / "meta.json"
        if not meta_path.is_file():
            raise RuntimeError(f"Not an evidence bundle (no meta.json): {directory}")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        app = meta.get("app") or {}
        ev = cls(
            scenario=meta.get("scenario", ""),
            case=meta.get("case", ""),
            package=app.get("package", ""),
            version=app.get("version", ""),
            serial=meta.get("serial", ""),
            mode=meta.get("mode", "auto"),
            dir_path=directory,
        )
        ev.meta = meta
        return ev

    def start(self):
        if self.dir is None:
            tag = _case_tag(self.case)
            pkg = _safe_name(self.package or "no-target", "no-target")
            stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            self.dir = _unique_dir(self.base_dir, f"{pkg}_{tag}_{stamp}")
            self.vid_dir = self.dir / "video"
            self.shot_dir = self.dir / "screenshots"
            self.log_dir = self.dir / "logs"
            self.runtime = self.dir / ".runtime"
        for directory in (self.vid_dir, self.shot_dir, self.log_dir, self.runtime):
            directory.mkdir(parents=True, exist_ok=True)

        model = _getprop(self.serial, "ro.product.model") if self.serial else ""
        if not self.version and self.package and self.serial:
            self.version = self._app_version()
        self.meta = {
            "scenario": self.scenario,
            "case": self.case,
            "role": "android",
            "serial": self.serial,
            "model": model or self.serial,
            "mode": self.mode,
            "app": {"package": self.package, "name": self.package, "version": self.version},
            "started": now(),
            "ended": "",
            "outcome": "running",
            "detail": "",
            "checkpoints": [],
            "notes": [],
        }
        self._write_meta()
        self._capture_initial_logs()
        self._start_logcat()
        self._start_video()
        return self.dir

    def _app_version(self):
        dump = _adb_shell(self.serial, f"dumpsys package {shlex.quote(self.package)}", timeout=30)
        if not dump:
            return ""
        match = re.search(
            r"(?m)^([ \t]*)Package \[" + re.escape(self.package) + r"\].*$", dump)
        section = dump[match.end():] if match else dump
        if match:
            end = re.search(r"(?m)^" + re.escape(match.group(1)) + r"\S", section)
            if end:
                section = section[:end.start()]
        name = re.search(r"(?m)^\s*versionName=([^\r\n]+)", section)
        code = re.search(r"(?m)^\s*versionCode=(\d+)", section)
        if name and code:
            return f"{name.group(1).strip()} ({code.group(1)})"
        return name.group(1).strip() if name else ""

    def _write_meta(self):
        if not self.dir:
            return
        tmp = self.dir / "meta.json.tmp"
        tmp.write_text(json.dumps(self.meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.dir / "meta.json")

    def _capture_initial_logs(self):
        serial = self.serial
        if not serial:
            self.save_text("device_snapshot.txt", f"time={now()}\nserial=\n(no device attached)\n")
            self.save_text("integrity_props.txt", "")
            self.save_text("signing_before.txt", "")
            return
        root = _adb_shell(serial, "su -c id", timeout=10) or "unavailable"
        snapshot = "\n".join([
            f"time={now()}",
            f"scenario={self.scenario}",
            f"case={self.case}",
            f"serial={serial}",
            f"model={_getprop(serial, 'ro.product.model')}",
            f"android={_getprop(serial, 'ro.build.version.release')}",
            f"sdk={_getprop(serial, 'ro.build.version.sdk')}",
            f"abi={_getprop(serial, 'ro.product.cpu.abi')}",
            f"root(su id)={root}",
        ]) + "\n"
        self.save_text("device_snapshot.txt", snapshot)
        props = list(dict.fromkeys(INTEGRITY_PROPS + EMU_PROPS))
        self.save_text("integrity_props.txt",
                       "\n".join(f"{prop}={_getprop(serial, prop)}" for prop in props) + "\n")
        self.save_text("signing_before.txt", self._signing_report())

    def _signing_report(self):
        if not self.serial or not self.package:
            return ""
        result = _adb_run(self.serial, ["shell", f"dumpsys package {shlex.quote(self.package)}"], timeout=45)
        if not result:
            return "dumpsys package unavailable\n"
        lines = [line.strip() for line in result.stdout.splitlines()
                 if re.search(r"versionName|versionCode|signing|signatures|Signing|installerPackageName", line)]
        if not lines:
            detail = (result.stdout or result.stderr).strip()
            return detail[:2000] + "\n" if detail else "package not installed or no signing info\n"
        return "\n".join(lines) + "\n"

    def _start_logcat(self):
        if not self.serial:
            return
        _adb_run(self.serial, ["logcat", "-c"], timeout=10)
        try:
            stream = open(self.log_dir / "logcat.txt", "w", encoding="utf-8", errors="replace")
            proc = subprocess.Popen(
                _adb_cmd(self.serial, "logcat", "-v", "threadtime"),
                stdout=stream, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            stream.close()
            (self.runtime / "logcat.pid").write_text(str(proc.pid))
        except OSError as error:
            sys.stderr.write(f"  WARN: logcat could not start: {error}\n")

    def _start_video(self):
        if self.mode == "secure":
            self._start_camera()
            return
        if not self.serial:
            return
        bitrate = os.environ.get("RECORD_BITRATE", "4M") or "4M"
        try:
            chunk = int(os.environ.get("EVIDENCE_CHUNK_SECONDS", "170") or 170)
        except ValueError:
            chunk = 170
        chunk = max(10, min(chunk, 180))
        log = open(self.log_dir / "video_worker.log", "a", encoding="utf-8")
        try:
            worker = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "_video_worker",
                 "--dir", str(self.dir), "--serial", self.serial,
                 "--bitrate", bitrate, "--chunk", str(chunk)],
                stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as error:
            log.close()
            sys.stderr.write(f"  WARN: screenrecord worker could not start: {error}\n")
            return
        log.close()
        (self.runtime / "video_worker.pid").write_text(str(worker.pid))
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if (self.runtime / "recording.pid").is_file():
                return
            if worker.poll() is not None:
                break
            time.sleep(0.2)
        sys.stderr.write("  WARN: adb screenrecord did not start (continuing with logs/screenshots)\n")

    def _start_camera(self):
        command = os.environ.get("EVIDENCE_CAMERA_CMD", "").strip()
        if not command:
            (self.runtime / "manual_camera").write_text("1")
            sys.stderr.write(
                f"\n>>> Start recording video manually for '{self.scenario}', then press Enter...\n")
            if self.pause:
                _prompt("    Press Enter when recording has started... ")
            return
        output_path = self.vid_dir / "camera.mp4"
        expanded = command.replace("{out}", str(output_path))
        try:
            args = shlex.split(expanded)
            log = open(self.log_dir / "ffmpeg.log", "w", encoding="utf-8")
            proc = subprocess.Popen(
                args, stdout=subprocess.DEVNULL, stderr=log, stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            log.close()
            (self.runtime / "camera.pid").write_text(str(proc.pid))
            time.sleep(1)
        except (OSError, ValueError) as error:
            sys.stderr.write(f"  WARN: external camera command could not start: {error}\n")

    def save_text(self, name, text):
        if not self.dir:
            return
        target = self.log_dir / Path(name).name
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text or "", encoding="utf-8")
        except OSError as error:
            sys.stderr.write(f"  WARN: could not write evidence log {name}: {error}\n")

    def note(self, text):
        if not self.meta:
            return
        self.meta.setdefault("notes", []).append({"time": now(), "text": text})
        self._write_meta()

    def _screencap(self, path):
        if not self.serial:
            return False
        try:
            with open(path, "wb") as stream:
                result = subprocess.run(
                    _adb_cmd(self.serial, "exec-out", "screencap", "-p"),
                    stdout=stream, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, timeout=30,
                )
            return result.returncode == 0 and path.is_file() and path.stat().st_size > 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _save_ui_dump(self, path):
        if not self.serial:
            path.write_text("", encoding="utf-8")
            return
        remote = f"/sdcard/bst-evidence-ui-{os.getpid()}.xml"
        _adb_shell(self.serial, f"rm -f {shlex.quote(remote)}", timeout=10)
        result = _adb_run(self.serial, ["shell", f"uiautomator dump {shlex.quote(remote)}"], timeout=30)
        raw = _adb_run(self.serial, ["shell", f"cat {shlex.quote(remote)}"], timeout=30)
        _adb_shell(self.serial, f"rm -f {shlex.quote(remote)}", timeout=10)
        text = raw.stdout if raw and raw.returncode == 0 else ""
        if not text.strip() and result:
            text = (result.stdout or result.stderr or "").strip()
        path.write_text(text or "", encoding="utf-8")

    def checkpoint(self, label, note=""):
        if not self.dir or not self.meta:
            return
        index = len(self.meta.get("checkpoints", [])) + 1
        safe_label = _safe_name(label, "checkpoint")
        name = f"{index:02d}_{safe_label}"
        manual = self.mode == "secure"
        if manual:
            self._save_ui_dump(self.log_dir / f"{name}_ui.xml")
            photo = self.shot_dir / f"{name}.jpg"
            sys.stderr.write(
                f"\n>>> [MANUAL PHOTO] {self.scenario} :: {name}\n"
                f"    Take a photo of the screen, save it as: {photo}\n")
            sys.stderr.flush()
            if self.pause:
                _prompt("    Press Enter after taking the photo... ")
        else:
            shot = self.shot_dir / f"{name}.png"
            if not self._screencap(shot):
                sys.stderr.write(f"  WARN: screenshot failed at checkpoint {name}\n")
        self.meta.setdefault("checkpoints", []).append({
            "name": name, "label": label, "time": now(), "note": note, "manual": manual,
        })
        self._write_meta()

    # --- video backend --------------------------------------------------------
    def _stop_auto_video(self):
        if not self.runtime.is_dir():
            return
        (self.runtime / "stop").write_text("1")
        worker_pid = _read_pid(self.runtime / "video_worker.pid")
        if worker_pid:
            if not _wait_gone(worker_pid, 45):
                _terminate(worker_pid, signal.SIGTERM, 5)
        parts_file = self.runtime / "parts.txt"
        if not parts_file.is_file():
            return
        lines = [line.strip() for line in parts_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        for index, line in enumerate(lines, 1):
            fields = line.split("\t")
            remote = fields[0]
            dev_pidfile = fields[1] if len(fields) > 1 else ""
            local = self.vid_dir / f"part{index:02d}.mp4"
            if self.serial and remote:
                result = _adb_run(self.serial, ["pull", remote, str(local)], timeout=180)
                ok = result is not None and result.returncode == 0 and local.is_file() and local.stat().st_size > 0
                if not ok:
                    sys.stderr.write(f"  WARN: video chunk could not be pulled: {remote}\n")
                    try:
                        local.unlink()
                    except OSError:
                        pass
                cleanup = f"rm -f {shlex.quote(remote)}"
                if dev_pidfile:
                    cleanup += f" {shlex.quote(dev_pidfile)}"
                _adb_shell(self.serial, cleanup, timeout=15)

    def _stop_camera(self):
        if not self.runtime.is_dir():
            return
        camera_pid = _read_pid(self.runtime / "camera.pid")
        if camera_pid:
            _terminate(camera_pid, signal.SIGINT, 15)
            return
        if (self.runtime / "manual_camera").is_file():
            sys.stderr.write(
                f"\n>>> Stop recording video manually for '{self.scenario}', then press Enter...\n")
            sys.stderr.flush()
            if self.pause:
                _prompt("    Press Enter after stopping the recording... ")

    def _stop_logcat(self):
        if not self.runtime.is_dir():
            return
        pid = _read_pid(self.runtime / "logcat.pid")
        if pid:
            _terminate(pid, signal.SIGTERM, 5)
            time.sleep(0.2)

    def _stop_video(self):
        if self.mode == "secure":
            self._stop_camera()
        else:
            self._stop_auto_video()

    def finalize(self, outcome, detail=""):
        if not self.dir or not self.meta:
            return
        if self.meta.get("ended") and self.meta.get("outcome") != "running":
            return
        self._stop_video()
        if self.mode == "secure":
            try:
                self._save_ui_dump(self.log_dir / "final_ui.xml")
            except OSError:
                pass
        self._stop_logcat()
        if self.serial:
            self.save_text("signing_after.txt", self._signing_report())
        app = self.meta.setdefault("app", {})
        if self.package and self.serial and not app.get("version"):
            version = self._app_version()
            if version:
                app["version"] = version
        self.meta["ended"] = now()
        self.meta["outcome"] = outcome or "completed"
        self.meta["detail"] = detail or ""
        self._write_meta()
        shutil.rmtree(self.runtime, ignore_errors=True)
        self.generate_report()
        print(f"  evidence saved: {self.dir}")
        print(f"  report: {self.dir / 'report.html'}")

    # --- report + hashes ------------------------------------------------------
    def generate_report(self):
        run = self.dir
        meta = json.loads((run / "meta.json").read_text(encoding="utf-8"))
        sums = []
        for path in sorted(run.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(run)
            if any(part.startswith(".") for part in rel.parts):
                continue
            if path.name in ("report.html", "SHA256SUMS.txt"):
                continue
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            sums.append(f"{digest}  {rel.as_posix()}")
        (run / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")

        app = meta.get("app") or {}
        scenario = meta.get("scenario") or meta.get("case") or run.name
        outcome = meta.get("outcome", "")
        badges = {
            "passed": "#2e7d32", "completed": "#2e7d32", "failed": "#c62828",
            "error": "#c62828", "interrupted": "#ef6c00",
        }
        badge = badges.get(outcome, "#757575")
        vids = sorted((run / "video").glob("*.mp4"))
        shots = sorted((run / "screenshots").glob("*.*"))
        images = [x for x in shots if x.suffix.lower() in IMAGE_SUFFIXES]
        missing = [
            c["name"] for c in meta.get("checkpoints", [])
            if c.get("manual") and not any((run / "screenshots").glob(c["name"] + ".*"))
        ]
        logs = sorted((run / "logs").glob("*"))

        def rel_url(*parts):
            return "/".join(quote(str(part)) for part in parts)

        video_html = "".join(
            f"<video controls width=420 src='{rel_url('video', v.name)}'></video> "
            for v in vids
        ) or "<i>no video</i>"
        shots_html = "".join(
            f"<a href='{rel_url('screenshots', s.name)}'>"
            f"<img height=180 src='{rel_url('screenshots', s.name)}' alt='{html.escape(s.name)}'></a> "
            for s in images
        ) or "<i>no screenshots</i>"
        logs_html = " · ".join(
            f"<a href='{rel_url('logs', x.name)}'>{html.escape(x.name)}</a>" for x in logs
        ) or "<i>no logs</i>"
        notes_html = "<br>".join(
            f"[{html.escape(n.get('time', ''))}] {html.escape(n.get('text', ''))}"
            for n in meta.get("notes", [])
        )
        checkpoint_rows = "".join(
            f"<tr><td>{html.escape(c.get('name', ''))}</td><td>{html.escape(c.get('time', ''))}</td>"
            f"<td>{html.escape(c.get('note', ''))}</td></tr>"
            for c in meta.get("checkpoints", [])
        )
        warn = (
            f"<p style='color:#c62828'>Manual photos missing for: {html.escape(', '.join(missing))}</p>"
            if missing else ""
        )
        detail = (
            f"<p><b>Detail:</b> {html.escape(meta.get('detail', ''))}</p>"
            if meta.get("detail") else ""
        )
        app_line = " ".join(x for x in [
            html.escape(app.get("package", "")),
            f"({html.escape(app['version'])})" if app.get("version") else "",
        ] if x)
        page = (
            "<!doctype html><meta charset='utf-8'><title>BST Evidence Report</title>"
            "<style>body{font-family:sans-serif;max-width:1100px;margin:auto;padding:16px}"
            "section{border:1px solid #ccc;border-radius:8px;padding:14px;margin:14px 0}"
            "td,th{padding:4px 10px;border-bottom:1px solid #ddd;text-align:left}"
            "table{border-collapse:collapse}small{color:#555}</style>"
            f"<h1>BST Evidence Report</h1><p><b>{html.escape(scenario)}</b></p>"
            f"<p>{app_line} · {html.escape(str(meta.get('model', '')))} ({html.escape(str(meta.get('serial', '')))})"
            f" · mode {html.escape(meta.get('mode', ''))} · "
            f"{html.escape(meta.get('started', ''))} → {html.escape(meta.get('ended', ''))}</p>"
            f"<p>Outcome: <b style='color:{badge}'>{html.escape(outcome)}</b></p>{detail}"
            f"<section><h3>Video</h3>{video_html}</section>"
            f"<section><h3>Screenshots</h3>{shots_html}{warn}</section>"
            f"<section><h3>Logs</h3><p>{logs_html}</p></section>"
            f"<section><h3>Checkpoints</h3><table><tr><th>Name</th><th>Time</th><th>Note</th></tr>"
            f"{checkpoint_rows}</table></section>"
            f"<section><h3>Notes</h3><p><small>{notes_html or '—'}</small></p></section>"
        )
        (run / "report.html").write_text(page, encoding="utf-8")
        return run / "report.html"


# --- detached screenrecord chunk worker ---------------------------------------
def _append_part(parts_file, line):
    with parts_file.open("a", encoding="utf-8") as stream:
        stream.write(line + "\n")


def _drop_last_part(parts_file, line):
    if not parts_file.is_file():
        return
    lines = parts_file.read_text(encoding="utf-8").splitlines()
    if lines and lines[-1] == line:
        lines.pop()
        parts_file.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def video_worker(directory, serial, bitrate, chunk):
    directory = Path(directory)
    runtime = directory / ".runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    stop_file = runtime / "stop"
    parts_file = runtime / "parts.txt"
    (runtime / "worker.pid").write_text(str(os.getpid()))
    number = 0
    failures = 0
    while not stop_file.exists():
        number += 1
        remote = f"/sdcard/bst_ev_{os.getpid()}_{number}.mp4"
        dev_pidfile = f"/data/local/tmp/bst_ev_{os.getpid()}_{number}.pid"
        _adb_shell(serial, f"rm -f {shlex.quote(remote)} {shlex.quote(dev_pidfile)}", timeout=15)
        command = (
            f"echo $$ > {shlex.quote(dev_pidfile)}; "
            f"exec screenrecord --bit-rate {bitrate} --time-limit {chunk} {shlex.quote(remote)}"
        )
        try:
            proc = subprocess.Popen(
                _adb_cmd(serial, "shell", command),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError as error:
            print(f"screenrecord spawn failed: {error}", file=sys.stderr, flush=True)
            failures += 1
            if failures >= 3:
                break
            time.sleep(1)
            continue
        remote_pid = ""
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and not stop_file.exists() and proc.poll() is None:
            candidate = _adb_shell(serial, f"cat {shlex.quote(dev_pidfile)}", timeout=5)
            if candidate.isdigit():
                remote_pid = candidate
                break
            time.sleep(0.2)
        part_line = f"{remote}\t{dev_pidfile}"
        recorded_part = False
        if proc.poll() is None or remote_pid:
            # The process is still running (even if the pidfile could not be read), or it
            # started far enough to write one: this chunk may produce a playable file.
            _append_part(parts_file, part_line)
            recorded_part = True
            if remote_pid:
                (runtime / "recording.pid").write_text(remote_pid)
        while proc.poll() is None:
            if stop_file.exists():
                if not remote_pid:
                    candidate = _adb_shell(serial, f"cat {shlex.quote(dev_pidfile)}", timeout=5)
                    if candidate.isdigit():
                        remote_pid = candidate
                if remote_pid:
                    _adb_shell(serial, f"kill -INT {remote_pid}", timeout=10)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                break
            time.sleep(0.2)
        if proc.poll() is None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.terminate()
        if stop_file.exists():
            break
        if proc.returncode not in (0, None):
            if recorded_part:
                _drop_last_part(parts_file, part_line)
            _adb_shell(serial, f"rm -f {shlex.quote(remote)} {shlex.quote(dev_pidfile)}", timeout=15)
            print(f"screenrecord exited rc={proc.returncode}", file=sys.stderr, flush=True)
            failures += 1
            if failures >= 3:
                print("screenrecord unavailable — giving up after 3 failed starts",
                      file=sys.stderr, flush=True)
                break
            time.sleep(1)
        else:
            failures = 0
            time.sleep(0.2)


# --- CLI ----------------------------------------------------------------------
def _find_bundle(path):
    path = Path(path)
    if (path / "meta.json").is_file():
        return path
    candidates = [p.parent for p in path.glob("*/meta.json")] if path.is_dir() else []
    if not candidates:
        raise RuntimeError(f"No evidence bundle (meta.json) found at {path}")
    return max(candidates, key=lambda p: p.stat().st_mtime)


def main(argv=None):
    parser = argparse.ArgumentParser(description="BST Android evidence bundle")
    sub = parser.add_subparsers(dest="command", required=True)

    start = sub.add_parser("start")
    start.add_argument("--scenario", default="case")
    start.add_argument("--case", default="case")
    start.add_argument("--package", default="")
    start.add_argument("--version", default="")
    start.add_argument("--serial", default="")
    start.add_argument("--mode", default=os.environ.get("EVIDENCE_MODE", "auto"))
    start.add_argument("--base-dir", default="")

    checkpoint = sub.add_parser("checkpoint")
    checkpoint.add_argument("dir")
    checkpoint.add_argument("--label", required=True)
    checkpoint.add_argument("--note", default="")

    note = sub.add_parser("note")
    note.add_argument("dir")
    note.add_argument("--text", required=True)

    finalize = sub.add_parser("finalize")
    finalize.add_argument("dir")
    finalize.add_argument("--outcome", default="completed")
    finalize.add_argument("--detail", default="")

    report = sub.add_parser("report")
    report.add_argument("dir")

    worker = sub.add_parser("_video_worker")
    worker.add_argument("--dir", required=True)
    worker.add_argument("--serial", required=True)
    worker.add_argument("--bitrate", default="4M")
    worker.add_argument("--chunk", type=int, default=170)

    args = parser.parse_args(argv)
    try:
        if args.command == "start":
            mode = args.mode if args.mode in ("auto", "secure") else "auto"
            ev = Evidence(
                scenario=args.scenario, case=args.case, package=args.package,
                version=args.version, serial=args.serial, mode=mode,
                base_dir=args.base_dir or None,
            )
            directory = ev.start()
            print(directory)
        elif args.command == "checkpoint":
            ev = Evidence.load(args.dir)
            ev.checkpoint(args.label, args.note)
        elif args.command == "note":
            ev = Evidence.load(args.dir)
            ev.note(args.text)
        elif args.command == "finalize":
            ev = Evidence.load(args.dir)
            ev.finalize(args.outcome, args.detail)
        elif args.command == "report":
            directory = _find_bundle(args.dir)
            ev = Evidence.load(directory)
            print(ev.generate_report())
        elif args.command == "_video_worker":
            video_worker(args.dir, args.serial, args.bitrate, args.chunk)
    except (RuntimeError, OSError, ValueError, KeyError, json.JSONDecodeError) as error:
        print(f"!! evidence: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
