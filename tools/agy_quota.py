#!/usr/bin/env python3
"""Passive AGY statusLine spool, bounded SSH relay, and quota service projection.

Only normalized quota metadata crosses the spool/relay boundary. This module
never starts AGY, requests Google data, reads AGY auth files, or adds a network
write endpoint. Both hosts use their existing SSH host/account authorization.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import math
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

MAX_EVENT = 128 * 1024
MAX_SNAPSHOT = 2048
MAX_CLOCK_SKEW = 300
STALE_AFTER_SECONDS = 900
HEARTBEAT_INTERVAL = 60
RESET_BACKSTEP_TOLERANCE = 60
STALE_REGRESSION = "stale_regression"
RELAY_COOLDOWN = 30
UINT32_MAX = 0xFFFFFFFF
SYSTEM_SSH = (str(Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/OpenSSH/ssh.exe")
              if os.name == "nt" else "/usr/bin/ssh")
SLOTS = (("gemini-5h", "gemini", "5h", 5 * 3600),
         ("gemini-weekly", "gemini", "7d", 7 * 86400),
         ("3p-5h", "third_party", "5h", 5 * 3600),
         ("3p-weekly", "third_party", "7d", 7 * 86400))
KEYS = {key for key, _, _, _ in SLOTS}


def epoch(value: Any) -> bool:
    return type(value) is int and 1 <= value <= UINT32_MAX


@dataclass(frozen=True)
class Window:
    state: str = "unknown"
    remaining_bp: int | None = None
    reset_epoch: int | None = None

    def wire(self, now: int | None = None) -> dict[str, Any]:
        if now is not None and self.reset_epoch is not None and self.reset_epoch <= now:
            return {"state": "expired", "remaining_bp": None, "reset_epoch": self.reset_epoch}
        return {"state": self.state, "remaining_bp": self.remaining_bp, "reset_epoch": self.reset_epoch}


UNKNOWN = Window()
DISABLED = Window("disabled")


@dataclass(frozen=True)
class Snapshot:
    observed_epoch: int
    windows: tuple[Window, ...]

    def encode(self) -> bytes:
        doc = {"version": 1, "observed_epoch": self.observed_epoch,
               "windows": {slot[0]: window.wire() for slot, window in zip(SLOTS, self.windows)}}
        return json.dumps(doc, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n"


def _unique_keys(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


def _reject_constant(_):
    raise ValueError("non-JSON numeric constant")


def _decode(raw: bytes, limit: int) -> dict[str, Any]:
    if not raw or len(raw) > limit:
        raise ValueError("invalid payload size")
    obj = json.loads(raw, object_pairs_hook=_unique_keys, parse_constant=_reject_constant)
    if not isinstance(obj, dict):
        raise ValueError("expected JSON object")
    return obj


def _window(source: Any, observed: int, duration: int) -> Window:
    if not isinstance(source, dict):
        return UNKNOWN
    if source.get("disabled") is True:
        return DISABLED
    fraction = source.get("remaining_fraction")
    raw_reset = source.get("reset_time")
    if (type(fraction) not in (int, float) or not 0 <= fraction <= 1 or not math.isfinite(fraction)
            or not isinstance(raw_reset, str) or not 10 < len(raw_reset) <= 63):
        return UNKNOWN
    try:
        reset = dt.datetime.fromisoformat(raw_reset.removesuffix("Z") + "+00:00" if raw_reset.endswith("Z") else raw_reset)
        if reset.utcoffset() is None:
            return UNKNOWN
        end = int(reset.timestamp())
    except (ValueError, OverflowError, OSError):
        return UNKNOWN
    if not epoch(end) or end > observed + duration + MAX_CLOCK_SKEW:
        return UNKNOWN
    bp = min(9999, int(fraction * 10_000 + 0.5)) if fraction < 1 else 10_000
    return Window("known", bp, end)


def normalize_event(raw: bytes, observed: int, *, replay: bool = False) -> Snapshot | None:
    """Capture only the four verified slots. Historical import is opt-in and retains age."""
    event = _decode(raw, MAX_EVENT)
    if replay:
        captured = event.get("observed_epoch")
        if not epoch(captured) or captured > observed + MAX_CLOCK_SKEW:
            raise ValueError("invalid event observation time")
        observed = captured
    if not epoch(observed):
        raise ValueError("invalid observation time")
    values = event.get("quota")
    if not isinstance(values, dict):
        return None
    windows = tuple(_window(values.get(key), observed, period) for key, _, _, period in SLOTS)
    # No valid recognized slot is not evidence that previous quota disappeared.
    return Snapshot(observed, windows) if any(w != UNKNOWN for w in windows) else None


def decode_snapshot(raw: bytes, now: int) -> Snapshot:
    doc = _decode(raw, MAX_SNAPSHOT)
    captured = doc.get("observed_epoch")
    windows = doc.get("windows")
    if (set(doc) != {"version", "observed_epoch", "windows"} or type(doc["version"]) is not int
            or doc["version"] != 1 or not epoch(captured) or captured > now + MAX_CLOCK_SKEW
            or not isinstance(windows, dict) or set(windows) != KEYS):
        raise ValueError("invalid snapshot")
    result = []
    for key, _, _, period in SLOTS:
        value = windows[key]
        if not isinstance(value, dict) or set(value) != {"state", "remaining_bp", "reset_epoch"}:
            raise ValueError("invalid snapshot window shape")
        name, bp, reset = value["state"], value["remaining_bp"], value["reset_epoch"]
        if name == "known":
            if type(bp) is not int or not 0 <= bp <= 10000 or not epoch(reset) or reset > captured + period + MAX_CLOCK_SKEW:
                raise ValueError("invalid known snapshot window")
        elif name not in ("disabled", "unknown") or bp is not None or reset is not None:
            raise ValueError("invalid unavailable snapshot window")
        result.append(Window(name, bp, reset))
    if all(window == UNKNOWN for window in result):
        raise ValueError("snapshot has no valid quota windows")
    return Snapshot(captured, tuple(result))


def _read(path: Path) -> bytes:
    # A damaged local path cannot turn an HTTP GET into a blocked FIFO read.
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SNAPSHOT:
            raise ValueError("invalid snapshot file")
        return handle.read(MAX_SNAPSHOT + 1)


def read_snapshot(path: Path, now: int) -> Snapshot | None:
    try:
        return decode_snapshot(_read(path), now)
    except (OSError, ValueError, OverflowError, RecursionError):
        return None


def quota_status(snapshot: Snapshot | None, now: int) -> tuple[dict[str, Any], bool]:
    groups = {"gemini": {}, "third_party": {}}
    known = False
    for (_, group, period, _), window in zip(SLOTS, snapshot.windows if snapshot else (UNKNOWN,) * len(SLOTS)):
        shown = window.wire(now)
        groups[group][period] = shown
        known |= shown["state"] == "known"
    # Existing firmware also ages this field locally and rejects future epochs.
    confirmed = min(snapshot.observed_epoch, now) if snapshot else None
    state = ("not_seen" if confirmed is None else
             "stale" if now - confirmed > STALE_AFTER_SECONDS else "observed")
    return ({"state": state, "observed_epoch": confirmed,
             "upstream_epoch": None,
             "groups": [{"id": key, "windows": value} for key, value in groups.items()]}, known)


class AgyQuotaStore:
    def __init__(self, path: Path):
        self.path = path

    def status(self, now: int) -> tuple[dict[str, Any], bool]:
        return quota_status(read_snapshot(self.path, now), now)


def bounded_stdin(stream: BinaryIO, limit: int) -> bytes:
    return stream.read(limit + 1)


@contextlib.contextmanager
def file_lock(path: Path):
    """Coalesce simultaneous status line and relay processes without waiting."""
    with path.open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield  # fd close releases the lock, including exceptions


def _atomic_write(path: Path, raw: bytes) -> None:
    # Name the temporary file in the destination directory and replace it only
    # after writing the complete value. Both hosts use their local file policy.
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".agy-", delete=False) as handle:
            temp = Path(handle.name)
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        temp = None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def stale_regression(snapshot: Snapshot, old: Snapshot, now: int, *, active: bool = False) -> bool:
    tolerance = 0 if active else RESET_BACKSTEP_TOLERANCE
    lost_five_hour = evolved = False
    for (_, _, period, _), before, after in zip(SLOTS, old.windows, snapshot.windows):
        previous, reset = before.reset_epoch, after.reset_epoch
        before_live = previous is not None and previous > now
        if reset is not None and previous is not None and (before_live or active):
            if reset < previous - tolerance or (before_live and period == "5h" and reset <= now):
                return True
        lost_five_hour |= before_live and period == "5h" and after == UNKNOWN
        # An unchanged replay carries no evidence to explain a missing 5h slot.
        if reset is not None and reset > now:
            evolved |= (not before_live or reset > previous
                        or (reset == previous and after.remaining_bp < before.remaining_bp))
    return lost_five_hour and not evolved


def active_rejection(snapshot: Snapshot, old: Snapshot | None, now: int) -> str | None:
    """Explicit active ingest must bring a newer, live, non-degraded observation."""
    if snapshot.observed_epoch > now or (old and snapshot.observed_epoch <= old.observed_epoch):
        return "rejected"
    if old and stale_regression(snapshot, old, now, active=True):
        return STALE_REGRESSION
    for (_, _, period, _), window in zip(SLOTS, snapshot.windows):
        if period == "5h" and window.reset_epoch is not None and window.reset_epoch <= now:
            return "rejected"
    if not any(w.reset_epoch is not None and w.reset_epoch > now for w in snapshot.windows):
        return "rejected"
    if old and (sum(w != UNKNOWN for w in snapshot.windows) < sum(w != UNKNOWN for w in old.windows)
                or any(before.state == "known" and after.state != "known"
                       for before, after in zip(old.windows, snapshot.windows))):
        return "rejected"
    return None


def save_snapshot(path: Path, snapshot: Snapshot, now: int, *, active: bool = False) -> str:
    """Check and write under one lock, returning the disposition."""
    with file_lock(path.with_name(path.name + ".lock")):
        try:
            old = decode_snapshot(_read(path), now)
        except (FileNotFoundError, ValueError, OverflowError, RecursionError):
            old = None
        if active:
            rejection = active_rejection(snapshot, old, now)
        elif old and snapshot.observed_epoch <= old.observed_epoch:
            rejection = "unchanged"
        elif old and stale_regression(snapshot, old, snapshot.observed_epoch):
            rejection = STALE_REGRESSION
        else:
            rejection = None
        if rejection:
            if rejection == STALE_REGRESSION:
                _record_health(path, rejection)
            return rejection
        changed = old is None or old.windows != snapshot.windows
        if active or changed or snapshot.observed_epoch - old.observed_epoch >= HEARTBEAT_INTERVAL:
            _atomic_write(path, snapshot.encode())
    return "changed" if changed else "unchanged"


def relay_args(args: argparse.Namespace) -> list[str]:
    if (not args.host or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", args.host) is None
            or not args.remote_tool or not PurePosixPath(args.remote_tool).is_absolute()
            or not args.remote_snapshot or not PurePosixPath(args.remote_snapshot).is_absolute()
            or not args.remote_python or not Path(args.ssh).is_absolute()):
        raise ValueError("complete SSH relay options required")
    # SSH invokes a remote POSIX shell; quoting every argument is required.
    remote = shlex.join([args.remote_python, args.remote_tool, "--source", args.remote_snapshot, "ingest"])
    return [args.ssh, "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
            "-o", "StrictHostKeyChecking=yes", args.host, remote]


def _relay_tag(cmd: list[str], snapshot: Snapshot) -> str:
    return hashlib.sha256(json.dumps(cmd[-2:], ensure_ascii=True).encode("ascii") + b"\n" + snapshot.encode()).hexdigest()


def _read_marker(path: Path) -> dict[str, Any]:
    try:
        return _decode(_read(path), MAX_SNAPSHOT)
    except (OSError, ValueError, OverflowError, RecursionError):
        return {}


def _record_health(path: Path, result: str, *, callback: int | None = None,
                   valid: bool = False, changed: bool = False) -> None:
    health = path.with_name(path.name + ".health.json")
    try:
        with file_lock(path.with_name(path.name + ".health.lock")):
            old = _read_marker(health)
            fields = ("last_callback_epoch", "last_valid_epoch", "last_changed_epoch")
            last_call, last_valid, last_changed = (
                old[key] if epoch(old.get(key)) else 0 for key in fields)
            previous = old.get("last_result")
            new_error = result in ("invalid_payload", "write_error", "relay_error", STALE_REGRESSION) and result != previous
            if not (new_error or changed or (callback is not None and (
                    not last_call or callback - last_call >= HEARTBEAT_INTERVAL or
                    (valid and callback - last_valid >= HEARTBEAT_INTERVAL)))):
                return
            # A detached publish failure is diagnostic only, not a hook or sample.
            if callback is not None:
                if callback < last_call and previous in (
                        "changed", "unchanged", "no_quota", "invalid_payload", "write_error", "relay_error",
                        STALE_REGRESSION):
                    result = previous
                last_call = max(last_call, callback)
                if valid:
                    last_valid = max(last_valid, callback)
                if changed:
                    last_changed = max(last_changed, callback)
            doc = dict(zip(fields, (last_call or None, last_valid or None, last_changed or None)))
            doc["last_result"] = result
            _atomic_write(health, json.dumps(doc, separators=(",", ":")).encode("ascii"))
    except OSError:
        # The diagnostic sink may itself be unavailable. Do not print paths or payloads.
        print("AGY could not write callback health", file=sys.stderr)


def publish(args: argparse.Namespace) -> bool:
    cmd = relay_args(args)
    with file_lock(args.source.with_name(args.source.name + ".send.lock")):
        for retry in range(2):
            now = int(time.time())
            snapshot = read_snapshot(args.source, now)
            if snapshot is None:
                return False
            try:
                result = subprocess.run(cmd, input=snapshot.encode(), stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, timeout=12, check=False)
                if result.returncode == 0:
                    ack = args.source.with_name(args.source.name + ".acked.json")
                    _atomic_write(ack, json.dumps({"tag": _relay_tag(cmd, snapshot)}).encode("ascii"))
                    # A different event may have arrived while SSH was running.
                    if read_snapshot(args.source, now) == snapshot:
                        return True
            except (OSError, subprocess.TimeoutExpired):
                if retry != 0:
                    return False
            if retry == 0:
                time.sleep(2)
    return False


def _start_relay(args: argparse.Namespace) -> None:
    call = [sys.executable, str(Path(__file__).resolve()), "--source", str(args.source.resolve()),
            "--host", args.host, "--remote-tool", args.remote_tool, "--remote-snapshot", args.remote_snapshot,
            "--remote-python", args.remote_python, "--ssh", args.ssh, "publish"]
    kwargs = (dict(creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
              if os.name == "nt" else dict(start_new_session=True))
    subprocess.Popen(call, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True, **kwargs)


def schedule_relay(args: argparse.Namespace, now: int) -> bool:
    """A later ordinary callback can repair a failed relay even without quota changes."""
    cmd = relay_args(args)
    with file_lock(args.source.with_name(args.source.name + ".schedule.lock")):
        snapshot = read_snapshot(args.source, now)
        if snapshot is None:
            return False
        tag = _relay_tag(cmd, snapshot)
        if _read_marker(args.source.with_name(args.source.name + ".acked.json")).get("tag") == tag:
            return False
        attempted = args.source.with_name(args.source.name + ".attempted.json")
        last = _read_marker(attempted)
        seconds = last.get("epoch")
        if last.get("tag") == tag and type(seconds) is int and 0 <= now - seconds < RELAY_COOLDOWN:
            return False
        _atomic_write(attempted, json.dumps({"tag": tag, "epoch": now}).encode("ascii"))
        _start_relay(args)
        return True


def capture(args: argparse.Namespace, stream: BinaryIO, now: int) -> None:
    try:
        snapshot = normalize_event(bounded_stdin(stream, MAX_EVENT), now)
    except (OSError, ValueError, OverflowError, RecursionError):
        _record_health(args.source, "invalid_payload", callback=now)
        return
    if snapshot is None:
        _record_health(args.source, "no_quota", callback=now)
        return
    changed = False
    try:
        result = save_snapshot(args.source, snapshot, now)
    except OSError:
        result = "write_error"
    else:
        if result == STALE_REGRESSION:
            return
        changed = result == "changed"
        if args.host:
            try:
                schedule_relay(args, now)
            except (OSError, ValueError):
                result = "relay_error"
    _record_health(args.source, result, callback=now, valid=True, changed=changed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="configured local snapshot path; parent must exist")
    parser.add_argument("--host", help="optional existing Mac SSH alias")
    parser.add_argument("--remote-tool", help="absolute path to this tool on Mac")
    parser.add_argument("--remote-snapshot", help="absolute path to the configured snapshot on Mac")
    parser.add_argument("--remote-python", default="python3")
    parser.add_argument("--ssh", default=SYSTEM_SSH, help="absolute local SSH executable path")
    parser.add_argument("--active", action="store_true", help="strict active confirmation (ingest only)")
    parser.add_argument("mode", choices=("capture", "import-event", "ingest", "publish"))
    args = parser.parse_args()
    if args.active and args.mode != "ingest":
        parser.error("--active requires ingest")
    now = int(time.time())
    if args.mode == "capture":
        capture(args, sys.stdin.buffer, now)
        return 0  # An unavailable collector must not disable AGY's status line.
    if args.mode == "publish":
        try:
            published = publish(args)
        except (OSError, ValueError):
            published = False
        if not published:
            _record_health(args.source, "relay_error")
        return 0 if published else 1
    try:
        if args.mode == "ingest":
            result = save_snapshot(args.source, decode_snapshot(bounded_stdin(sys.stdin.buffer, MAX_SNAPSHOT), now),
                                   now, active=args.active)
            if args.active and result == "rejected":
                return 2
        else:
            snapshot = normalize_event(bounded_stdin(sys.stdin.buffer, MAX_EVENT), now, replay=True)
            if snapshot is not None:
                save_snapshot(args.source, snapshot, now)
    except (OSError, ValueError, OverflowError, RecursionError):
        return 1  # Never print source or relay payloads.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
