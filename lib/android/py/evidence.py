#!/usr/bin/env python3
"""Evidence bundle for Android scenarios (video, checkpoints, logs, meta, report).

Enabled by RECORD=1. Layout:
    <RECORDINGS_DIR>/<package>_case<N>_<timestamp>/
        video/         screenrecord parts (started from the home screen before the target
                       is opened by package name, finalized after EVIDENCE_MIN_SECONDS /
                       EVIDENCE_POST_LAUNCH_SECONDS)
        screenshots/   NN_label.png checkpoint captures
        logs/          logcat, device/integrity/signing/root snapshots, tool logs
        meta.json      scenario, device, root/module setup, permissions, checkpoints, outcome, notes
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


def _mp4_duration(path):
    """Duration in seconds from an MP4's moov/mvhd (0.0 when invalid/absent)."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return 0.0

    def boxes(buffer, start, end):
        pos = start
        while pos + 8 <= end:
            size = int.from_bytes(buffer[pos:pos + 4], "big")
            kind = buffer[pos + 4:pos + 8]
            header = 8
            if size == 1:
                if pos + 16 > end:
                    break
                size = int.from_bytes(buffer[pos + 8:pos + 16], "big")
                header = 16
            elif size == 0:
                size = end - pos
            if size < header or pos + size > end:
                break
            yield kind, pos + header, pos + size
            pos += size

    for kind, start, end in boxes(data, 0, len(data)):
        if kind != b"moov":
            continue
        for inner, bstart, bend in boxes(data, start, end):
            if inner != b"mvhd":
                continue
            body = data[bstart:bend]
            if len(body) < 20:
                return 0.0
            if body[0] == 1:
                if len(body) < 32:
                    return 0.0
                timescale = int.from_bytes(body[20:24], "big")
                duration = int.from_bytes(body[24:32], "big")
            else:
                timescale = int.from_bytes(body[12:16], "big")
                duration = int.from_bytes(body[16:20], "big")
            return duration / timescale if timescale else 0.0
    return 0.0


def _capture_fallback_frame(serial, path):
    """Capture one PNG screen frame for the static-screen video fallback."""
    tmp = path.with_name(path.name + ".part")
    try:
        with open(tmp, "wb") as stream:
            result = subprocess.run(
                _adb_cmd(serial, "exec-out", "screencap", "-p"),
                stdout=stream, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                timeout=20,
            )
        if result.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 32:
            with tmp.open("rb") as stream:
                if stream.read(8) == b"\x89PNG\r\n\x1a\n":
                    tmp.replace(path)
                    return True
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        tmp.unlink()
    except OSError:
        pass
    return False


class Evidence:
    def __init__(self, scenario="", case="", package="", version="", serial="",
                 base_dir=None, dir_path=None):
        self.scenario = scenario
        self.case = case
        self.package = package or ""
        self.serial = serial or ""
        self.version = version or ""
        self.base_dir = Path(base_dir) if base_dir else Path(
            os.environ.get("RECORDINGS_DIR") or DEFAULT_RECORDINGS)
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
            "app": {"package": self.package, "name": self.package, "version": self.version},
            "started": now(),
            "ended": "",
            "outcome": "running",
            "detail": "",
            "checkpoints": [],
            "notes": [],
            "video_scope": "home-launch",
        }
        self._write_meta()
        self._capture_initial_logs()
        self._capture_root_state()
        self._start_logcat()
        return self.dir

    def _capture_root_state(self):
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from rootstate import collect_root_state, render_root_state
            state = collect_root_state(self.serial, self.package)
        except Exception as error:
            state = {
                "collected": now(), "type": "unknown", "variant": "unknown",
                "error": str(error), "modules": [], "required_modules": {},
                "modules_state": "UNKNOWN",
            }
        self.meta["root"] = state
        self._write_meta()
        self.save_text("root_state.json", json.dumps(state, indent=2, ensure_ascii=False) + "\n")
        self.save_text("root_state.txt", render_root_state(state))

    def record_permissions(self, record):
        if not self.meta or not isinstance(record, dict):
            return
        self.meta.setdefault("permissions", []).append(record)
        self._write_meta()

    def set_expected(self, modules="", enforce_denylist="", target_in_denylist=""):
        if not self.meta:
            return
        def flag(value):
            value = (value or "").strip().upper()
            if value in ("ON", "1", "YES", "TRUE", "ENFORCE"):
                return "ON"
            if value in ("OFF", "0", "NO", "FALSE"):
                return "OFF"
            return value or "UNKNOWN"
        self.meta["expected"] = {
            "modules": flag(modules),
            "enforce_denylist": flag(enforce_denylist),
            "target_in_denylist": flag(target_in_denylist),
        }
        self._write_meta()

    def set_setup(self, fields):
        if not self.meta or not fields:
            return
        setup = self.meta.setdefault("setup", {})
        for key, value in fields.items():
            if key:
                setup[str(key)] = "" if value is None else str(value)
        self._write_meta()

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

    def start_video(self):
        """Start screenrecord on demand (called on the home screen before launch).

        Idempotent: repeated calls after the worker has started do nothing. The target is
        opened by package name only after this returns, so the splash screen and any
        startup crash are inside the recording.
        """
        if not self.dir or not self.meta:
            return False
        if not self.runtime.is_dir():
            try:
                self.runtime.mkdir(parents=True, exist_ok=True)
            except OSError:
                return False
        started_file = self.runtime / "video_started"
        if started_file.is_file() or (self.runtime / "recording.pid").is_file():
            return False
        self._start_video()
        if started_file.is_file():
            self.meta["video_started"] = now()
            self._write_meta()
            return True
        return False

    def mark_launch(self):
        """Record when the target launch was requested, for the post-launch hold."""
        if not self.dir:
            return
        try:
            if not self.runtime.is_dir():
                self.runtime.mkdir(parents=True, exist_ok=True)
            (self.runtime / "launch_marker").write_text(f"{time.time():.3f}")
        except OSError:
            pass

    def _start_video(self):
        if not self.serial:
            return
        try:
            (self.runtime / "video_started").write_text(f"{time.time():.3f}")
        except OSError:
            pass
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

    def checkpoint(self, label, note=""):
        if not self.dir or not self.meta:
            return
        index = len(self.meta.get("checkpoints", [])) + 1
        safe_label = _safe_name(label, "checkpoint")
        name = f"{index:02d}_{safe_label}"
        shot = self.shot_dir / f"{name}.png"
        if not self._screencap(shot):
            sys.stderr.write(f"  WARN: screenshot failed at checkpoint {name}\n")
        self.meta.setdefault("checkpoints", []).append({
            "name": name, "label": label, "time": now(), "note": note,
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

    def _stop_logcat(self):
        if not self.runtime.is_dir():
            return
        pid = _read_pid(self.runtime / "logcat.pid")
        if pid:
            _terminate(pid, signal.SIGTERM, 5)
            time.sleep(0.2)

    def _stop_video(self):
        self._stop_auto_video()

    def _ensure_video(self):
        """Rebuild a zero-duration/too-short screenrecord file from fallback screenshots.

        Some devices stop delivering frames to SurfaceFlinger's virtual display while the
        screen is static, yielding a playable-looking MP4 with a 0s/1-frame track. The
        worker captures periodic frames during recording; when ffmpeg is available this
        encodes them into a valid video of the required length.
        """
        if not self.dir or not self.vid_dir.is_dir():
            return
        parts = sorted(self.vid_dir.glob("*.mp4"))
        total = sum(_mp4_duration(part) for part in parts)
        minimum = self._min_video_seconds()
        need = minimum if minimum > 0 else 1.0
        if total >= need:
            return
        fallback_dir = self.runtime / "fallback"
        frames = sorted(fallback_dir.glob("frame_*.png")) if fallback_dir.is_dir() else []
        reason = f"screenrecord duration {total:.2f}s below {need:.1f}s"
        if not frames:
            if parts:
                msg = f"video: {reason}; no fallback frames captured"
                print(f"  WARN: {msg}", file=sys.stderr)
                self.meta["video_fallback"] = {"applied": False, "reason": reason}
                self._write_meta()
            return
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            msg = f"{reason}; fallback needs ffmpeg on PATH"
            print(f"  WARN: video: {msg}", file=sys.stderr)
            self.meta["video_fallback"] = {"applied": False, "reason": msg, "frames": len(frames)}
            self._write_meta()
            return
        target = max(need + 1.0, 1.0)
        pad = max(0.5, target - len(frames))
        tmp = self.vid_dir / ".fallback.mp4"
        command = [
            ffmpeg, "-y", "-loglevel", "error", "-framerate", "1",
            "-i", str(fallback_dir / "frame_%04d.png"),
            "-vf", (f"scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p,fps=30,"
                    f"tpad=stop_mode=clone:stop_duration={pad:.1f}"),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-movflags", "+faststart", str(tmp),
        ]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=120,
                                    stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as error:
            result = None
            print(f"  WARN: fallback video encode failed: {error}", file=sys.stderr)
        duration = _mp4_duration(tmp) if tmp.is_file() else 0.0
        if result is None or result.returncode != 0 or duration < need:
            try:
                tmp.unlink()
            except OSError:
                pass
            detail = (result.stderr or "").strip() if result else "ffmpeg could not run"
            msg = f"{reason}; fallback encode failed ({detail[:160]})"
            print(f"  WARN: video: {msg}", file=sys.stderr)
            self.meta["video_fallback"] = {
                "applied": False, "reason": msg, "frames": len(frames),
                "target": round(target, 2), "duration": round(duration, 2),
            }
            self._write_meta()
            return
        for part in parts:
            try:
                part.unlink()
            except OSError:
                pass
        final = self.vid_dir / "part01.mp4"
        tmp.replace(final)
        self.meta["video_fallback"] = {
            "applied": True, "reason": reason, "frames": len(frames),
            "duration": round(duration, 2), "source": "periodic screencap + ffmpeg",
        }
        self.note(f"video: {reason}; rebuilt from {len(frames)} screen captures "
                  f"with ffmpeg ({duration:.1f}s)")
        print(f"  evidence: {reason}; rebuilt fallback video from {len(frames)} "
              f"screenshots ({duration:.1f}s)")
        self._write_meta()

    @staticmethod
    def _min_video_seconds():
        try:
            value = float(os.environ.get("EVIDENCE_MIN_SECONDS", "10") or 10)
        except ValueError:
            value = 10.0
        return max(0.0, min(value, 300.0))

    def _hold_min_video(self):
        minimum = self._min_video_seconds()
        if minimum <= 0 or not self.serial or not self.runtime.is_dir():
            return
        parts_file = self.runtime / "parts.txt"
        started_file = self.runtime / "video_started"
        if not started_file.is_file() or not parts_file.is_file() or not parts_file.read_text(encoding="utf-8").strip():
            return
        try:
            started = float(started_file.read_text().strip())
        except (OSError, ValueError):
            return
        remaining = minimum + 1.0 - (time.time() - started)
        if remaining > 0:
            print(f"  evidence: holding {remaining:.1f}s so the video reaches at least {minimum:.0f}s")
            time.sleep(remaining)

    @staticmethod
    def _post_launch_seconds():
        try:
            value = float(os.environ.get("EVIDENCE_POST_LAUNCH_SECONDS", "8") or 8)
        except ValueError:
            value = 8.0
        return max(0.0, min(value, 300.0))

    def _hold_post_launch(self):
        minimum = self._post_launch_seconds()
        if minimum <= 0 or not self.serial or not self.runtime.is_dir():
            return
        if not (self.runtime / "video_started").is_file():
            return
        marker = self.runtime / "launch_marker"
        if not marker.is_file():
            return
        try:
            started = float(marker.read_text().strip())
        except (OSError, ValueError):
            return
        remaining = minimum - (time.time() - started)
        if remaining > 0:
            print(f"  evidence: holding {remaining:.1f}s after app launch (post-launch {minimum:.0f}s)")
            time.sleep(remaining)

    def finalize(self, outcome, detail=""):
        if not self.dir or not self.meta:
            return
        if self.meta.get("ended") and self.meta.get("outcome") != "running":
            return
        self._hold_min_video()
        self._hold_post_launch()
        self._stop_video()
        self._ensure_video()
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
        logs = sorted((run / "logs").glob("*"))

        def rel_url(*parts):
            return "/".join(quote(str(part)) for part in parts)

        def esc(value):
            return html.escape("" if value is None else str(value))

        def rows(items):
            return "".join(
                "<tr>" + "".join(f"<td>{esc(cell)}</td>" for cell in item) + "</tr>"
                for item in items
            )

        def yes_no(value):
            if value is True:
                return "yes"
            if value is False:
                return "no"
            return "unknown"

        video_html = "".join(
            f"<video controls width=420 src='{rel_url('video', v.name)}'></video> "
            for v in vids
        ) or "<i>no video</i>"
        scope_text = {
            "home-launch": "home-to-launch (screenrecord starts on the home screen before the target is opened by package name)",
            "full": "full (screenrecord starts with the evidence bundle)",
        }.get(meta.get("video_scope", ""), meta.get("video_scope", ""))
        video_meta = f"<p><small>Video scope: {esc(scope_text)}"
        if meta.get("video_started"):
            video_meta += f" · started {esc(meta.get('video_started'))}"
        video_meta += "</small></p>"
        fallback = meta.get("video_fallback") or {}
        if fallback:
            if fallback.get("applied"):
                video_meta += (
                    "<p><small>Static-screen fallback applied: "
                    f"{esc(fallback.get('reason', ''))}; rebuilt from "
                    f"{esc(fallback.get('frames', 0))} screen captures "
                    f"({esc(fallback.get('duration', ''))}s).</small></p>"
                )
            else:
                video_meta += (
                    "<p><small>Video fallback not applied: "
                    f"{esc(fallback.get('reason', ''))}</small></p>"
                )
        shots_html = "".join(
            f"<a href='{rel_url('screenshots', s.name)}'>"
            f"<img height=180 src='{rel_url('screenshots', s.name)}' alt='{html.escape(s.name)}'></a> "
            for s in images
        ) or "<i>no screenshots</i>"
        logs_html = " · ".join(
            f"<a href='{rel_url('logs', x.name)}'>{esc(x.name)}</a>" for x in logs
        ) or "<i>no logs</i>"
        notes_html = "<br>".join(
            f"[{esc(n.get('time', ''))}] {esc(n.get('text', ''))}"
            for n in meta.get("notes", [])
        )
        checkpoint_rows = rows([
            (c.get("name", ""), c.get("time", ""), c.get("note", ""))
            for c in meta.get("checkpoints", [])
        ])

        root = meta.get("root") or {}
        root_lines = []
        if root:
            root_lines.append(("Root type", f"{root.get('type', 'unknown')} / {root.get('variant', 'unknown')}"))
            su = root.get("su") or {}
            if su:
                root_lines.append(("su", f"{yes_no(su.get('available'))}" + (f" ({su.get('id', '')})" if su.get("id") else "")))
            magisk = root.get("magisk") or {}
            if magisk.get("installed"):
                root_lines.append(("Magisk manager", f"{magisk.get('manager_package') or '<hidden>'} ({magisk.get('manager_version_name') or '?'} / {magisk.get('manager_version_code') or '?'})"))
                root_lines.append(("Magisk binary", f"{magisk.get('binary') or '?'} (code {magisk.get('version_code') or '?'})"))
            kernelsu = root.get("kernelsu") or {}
            if kernelsu.get("detected"):
                root_lines.append(("KernelSU", f"{kernelsu.get('manager_package') or kernelsu.get('version') or 'detected'}"))
            apatch = root.get("apatch") or {}
            if apatch.get("detected"):
                root_lines.append(("APatch", f"{apatch.get('manager_package') or apatch.get('version') or 'detected'}"))
            emulator = root.get("emulator") or {}
            if emulator:
                root_lines.append(("Emulator", yes_no(emulator.get("is_emulator"))))
            denylist = root.get("denylist") or {}
            if denylist:
                root_lines.append(("DenyList enforce", denylist.get("enforce", "UNKNOWN")))
                pkgs = denylist.get("packages") or []
                root_lines.append(("DenyList packages", f"{len(pkgs)}" + (f" ({', '.join(pkgs[:12])}{', ...' if len(pkgs) > 12 else ''})" if pkgs else "")))
                if root.get("target"):
                    root_lines.append(("Target in denylist", yes_no(denylist.get("target_in_denylist"))))
            for name, info in (root.get("required_modules") or {}).items():
                state = "not found"
                if info.get("found"):
                    state = f"found ({info.get('id', '')}) — {'enabled' if info.get('enabled') else 'disabled/removed'}"
                root_lines.append((f"Required: {name}", state))
        root_table = "".join(
            f"<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>" for k, v in root_lines
        ) or "<tr><td><i>root state not recorded</i></td></tr>"
        modules = root.get("modules") or []
        modules_html = ""
        if modules:
            modules_html = (
                "<p><b>Installed modules</b></p><table><tr><th>id</th><th>name</th>"
                "<th>version</th><th>state</th></tr>" + rows([
                    (m.get("id", ""), m.get("name", ""), m.get("version", ""), m.get("state", ""))
                    for m in modules
                ]) + "</table>"
            )
        expected = meta.get("expected") or {}
        expected_html = ""
        if expected:
            target_flag = (root.get("denylist") or {}).get("target_in_denylist")
            observed = {
                "modules": root.get("modules_state", "UNKNOWN"),
                "enforce_denylist": (root.get("denylist") or {}).get("enforce", "UNKNOWN"),
                "target_in_denylist": "ON" if target_flag is True else ("OFF" if target_flag is False else "UNKNOWN"),
            }
            wanted = {
                "modules": expected.get("modules", "UNKNOWN"),
                "enforce_denylist": expected.get("enforce_denylist", "UNKNOWN"),
                "target_in_denylist": expected.get("target_in_denylist", "UNKNOWN"),
            }
            labels = [
                ("modules", "Zygisk Next + LSPosed"),
                ("enforce_denylist", "Enforce DenyList"),
                ("target_in_denylist", "Target in DenyList"),
            ]
            expected_html = (
                "<p><b>Expected vs observed</b></p><table><tr><th>Rule</th><th>Expected</th>"
                "<th>Observed</th></tr>" + rows([
                    (label, wanted[key], observed[key]) for key, label in labels
                ]) + "</table>"
            )
        root_section = (
            f"<section><h3>Root &amp; Module Setup</h3><table>{root_table}</table>"
            f"{modules_html}{expected_html}</section>"
        )

        perms = meta.get("permissions") or []
        perms_html = ""
        if perms:
            blocks = []
            for record in perms:
                kind = record.get("kind", "grant")
                pkg = record.get("package", "")
                if kind == "dialog":
                    taps = record.get("taps") or []
                    tap_text = ", ".join(
                        f"{t.get('label') or t.get('resource_id') or 'button'}"
                        + (" [location prompt allowed]" if t.get("dialog") == "location_accuracy" else "")
                        for t in taps
                    ) or "none"
                    blocks.append(
                        f"<p><b>Dialogs handled</b> ({esc(pkg)}): {esc(len(taps))} tap(s) — {esc(tap_text)}</p>"
                    )
                    continue
                summary = record.get("summary") or {}
                header = (
                    f"<p><b>Auto-grant</b> ({esc(pkg)}, user {esc(record.get('user', ''))}) — "
                    f"granted {esc(summary.get('granted', 0))}, already granted "
                    f"{esc(summary.get('already_granted', 0))}, failed {esc(summary.get('failed', 0))}, "
                    f"total {esc(summary.get('total', 0))}"
                    + (" <i>(disabled by AUTO_GRANT=0)</i>" if record.get("auto_grant") is False else "")
                    + "</p>"
                )
                rows_data = []
                for item in record.get("runtime", []) + record.get("special", []):
                    name = item.get("permission") or item.get("op") or ""
                    rows_data.append((
                        name, item.get("kind", "runtime"), item.get("action", ""),
                        item.get("after", item.get("result", "")), item.get("error", ""),
                    ))
                location = record.get("location") or {}
                if location:
                    rows_data.append((
                        "device location service", "location", location.get("action", ""),
                        location.get("after", ""), location.get("error", ""),
                    ))
                table = (
                    "<table><tr><th>Permission</th><th>Kind</th><th>Action</th>"
                    "<th>After</th><th>Error</th></tr>" + rows(rows_data) + "</table>"
                    if rows_data else ""
                )
                blocks.append(header + table)
            proof_note = ""
            if (run / "logs" / "permissions_after_dumpsys.txt").is_file():
                proof_note = (
                    "<p><small>Raw verification: "
                    f"<a href='{rel_url('logs', 'permissions_after_dumpsys.txt')}'>permissions_after_dumpsys.txt</a> · "
                    f"<a href='{rel_url('logs', 'appops_after.txt')}'>appops_after.txt</a>"
                    "</small></p>"
                )
            perms_html = (
                "<section><h3>App Permissions</h3>" + "".join(blocks) + proof_note + "</section>"
            )
        else:
            perms_html = "<section><h3>App Permissions</h3><p><i>no permission grants recorded</i></p></section>"

        setup = meta.get("setup") or {}
        setup_html = ""
        if setup:
            setup_html = (
                "<section><h3>Case Setup</h3><table><tr><th>Field</th><th>Value</th></tr>"
                + "".join(f"<tr><td>{esc(k)}</td><td>{esc(v)}</td></tr>" for k, v in setup.items())
                + "</table></section>"
            )

        detail = (
            f"<p><b>Detail:</b> {esc(meta.get('detail', ''))}</p>"
            if meta.get("detail") else ""
        )
        app_line = " ".join(x for x in [
            esc(app.get("package", "")),
            f"({esc(app['version'])})" if app.get("version") else "",
        ] if x)
        page = (
            "<!doctype html><meta charset='utf-8'><title>BST Evidence Report</title>"
            "<style>body{font-family:sans-serif;max-width:1100px;margin:auto;padding:16px}"
            "section{border:1px solid #ccc;border-radius:8px;padding:14px;margin:14px 0}"
            "td,th{padding:4px 10px;border-bottom:1px solid #ddd;text-align:left}"
            "table{border-collapse:collapse}small{color:#555}</style>"
            f"<h1>BST Evidence Report</h1><p><b>{esc(scenario)}</b></p>"
            f"<p>{app_line} · {esc(meta.get('model', ''))} ({esc(meta.get('serial', ''))})"
            f" · {esc(meta.get('started', ''))} → {esc(meta.get('ended', ''))}</p>"
            f"<p>Outcome: <b style='color:{badge}'>{esc(outcome)}</b></p>{detail}"
            f"{root_section}"
            f"{perms_html}"
            f"{setup_html}"
            f"<section><h3>Video</h3>{video_meta}{video_html}</section>"
            f"<section><h3>Screenshots</h3>{shots_html}</section>"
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
    fallback_dir = runtime / "fallback"
    fallback_dir.mkdir(parents=True, exist_ok=True)
    (runtime / "worker.pid").write_text(str(os.getpid()))
    number = 0
    failures = 0
    fallback_count = 0
    fallback_next = 0.0
    fallback_limit = 20
    fallback_interval = 1.0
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
            now = time.monotonic()
            if fallback_count < fallback_limit and now >= fallback_next:
                candidate_file = fallback_dir / f"frame_{fallback_count + 1:04d}.png"
                if _capture_fallback_frame(serial, candidate_file):
                    fallback_count += 1
                fallback_next = time.monotonic() + fallback_interval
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
    start.add_argument("--base-dir", default="")

    checkpoint = sub.add_parser("checkpoint")
    checkpoint.add_argument("dir")
    checkpoint.add_argument("--label", required=True)
    checkpoint.add_argument("--note", default="")

    note = sub.add_parser("note")
    note.add_argument("dir")
    note.add_argument("--text", required=True)

    video_start = sub.add_parser("video-start")
    video_start.add_argument("dir")

    launch_mark = sub.add_parser("launch-mark")
    launch_mark.add_argument("dir")

    permissions = sub.add_parser("permissions")
    permissions.add_argument("dir")
    permissions.add_argument("--json", required=True)

    dialog = sub.add_parser("permission-dialog")
    dialog.add_argument("dir")
    dialog.add_argument("--package", default="")
    dialog.add_argument("--label", default="")
    dialog.add_argument("--resource-id", default="")

    target_state = sub.add_parser("target-state")
    target_state.add_argument("dir")
    target_state.add_argument("--modules", default="")
    target_state.add_argument("--enforce", default="")
    target_state.add_argument("--target-in-denylist", dest="target_in_denylist", default="")

    setup = sub.add_parser("setup")
    setup.add_argument("dir")
    setup.add_argument("--field", action="append", default=[])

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
            ev = Evidence(
                scenario=args.scenario, case=args.case, package=args.package,
                version=args.version, serial=args.serial,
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
        elif args.command == "video-start":
            ev = Evidence.load(args.dir)
            if ev.start_video():
                print("video started")
        elif args.command == "launch-mark":
            ev = Evidence.load(args.dir)
            ev.mark_launch()
        elif args.command == "permissions":
            ev = Evidence.load(args.dir)
            record = json.loads(Path(args.json).read_text(encoding="utf-8"))
            ev.record_permissions(record)
        elif args.command == "permission-dialog":
            ev = Evidence.load(args.dir)
            ev.record_permissions({
                "kind": "dialog", "package": args.package, "time": now(),
                "taps": [{
                    "label": args.label, "resource_id": args.resource_id,
                }],
            })
        elif args.command == "target-state":
            ev = Evidence.load(args.dir)
            ev.set_expected(args.modules, args.enforce, args.target_in_denylist)
        elif args.command == "setup":
            ev = Evidence.load(args.dir)
            fields = {}
            for item in args.field:
                if "=" not in item:
                    raise ValueError(f"--field must be key=value (got {item!r})")
                key, value = item.split("=", 1)
                if key:
                    fields[key] = value
            ev.set_setup(fields)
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
