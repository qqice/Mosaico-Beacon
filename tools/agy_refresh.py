#!/usr/bin/env python3
"""Coalesce local AGY refresh triggers; never send input to the CLI."""

from __future__ import annotations

import argparse
import errno
import fcntl
import json
import os
import pty
import random
import re
import select
import shlex
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import agy_quota as quota

CHILD_FLAG = "MOSAICO_AGY_REFRESH_CHILD"
COOLDOWN = 600
DAY = 86400
DAILY_LIMIT = 48
RESET_GRACE = 60
FALLBACK_RANGE = (1200, 1800)
MAX_FAILURES = 5
FIVE_HOUR = {key: i for i, (key, _, period, _) in enumerate(quota.SLOTS) if period == "5h"}
QUOTA_TOOL = Path(quota.__file__).resolve()
INTERRUPTED = "interrupted"

PAUSE_SIGNALS = {
    "login": re.compile(rb"\b(?:sign[ -]?in required|(?:log[ -]?in|authentication) required|"
                        rb"(?:http|status(?: code)?)[ :]+401)\b", re.I),
    "rate_limit": re.compile(rb"\b(?:rate[ -]limit(?:ed| exceeded)?|too many requests|"
                             rb"resource_exhausted|(?:http|status(?: code)?)[ :]+429)\b", re.I),
    "incompatible": re.compile(rb"\b(?:unknown (?:option|argument)|unrecognized (?:option|argument)|"
                               rb"unsupported (?:version|(?:settings )?schema)|"
                               rb"invalid settings|failed to (?:read|parse|load) settings)\b", re.I),
}
# Before the CLI loads its keyring, the TUI can briefly look signed out.
# Remember these hints, but only pause on them if the run produces no live sample.
LOGIN_HINT = re.compile(rb"\b(?:not (?:logged|signed) (?:in|into)|no credentials|"
                        rb"please (?:log[ -]?in|sign[ -]?in)|choose an authentication method)\b"
                        rb"|/auth/login\b", re.I)
ANSI = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
ATTEMPT_RESULTS = {"ok", "renewed", "timeout", "child_exit", "rejected", "executor_error",
                   "ingest_error", INTERRUPTED, *PAUSE_SIGNALS}
RUN_FIELDS = {"last_result", "last_run_epoch", "last_latency_ms"}


@dataclass
class State:
    version: int = 1
    last_stop_epoch: int = 0
    pending_resets: list[list[str | int]] = field(default_factory=list)
    next_fallback_epoch: int = 0
    starts: list[int] = field(default_factory=list)
    failures: int = 0
    blocked_until: int = 0
    last_result: str | None = None
    last_run_epoch: int | None = None
    last_latency_ms: int | None = None


def lock_path(path: Path) -> Path:
    return path.with_name(path.name + ".lock")


def load_state(path: Path) -> State:
    try:
        raw = quota._read(path)
    except FileNotFoundError:
        return State()
    values = quota._decode(raw, quota.MAX_SNAPSHOT)
    fields = vars(State()).keys()
    if values.keys() not in (fields, fields - RUN_FIELDS):
        raise ValueError("invalid refresh state fields")
    state = State(**values)
    if (state.last_result, state.last_run_epoch, state.last_latency_ms) != (None, None, None):
        if (not isinstance(state.last_result, str) or state.last_result not in ATTEMPT_RESULTS
                or not quota.epoch(state.last_run_epoch)
                or type(state.last_latency_ms) is not int or state.last_latency_ms < 0):
            raise ValueError("invalid refresh run summary")
    if (type(state.version) is not int or state.version != 1
            or any(not (type(v) is int and 0 <= v <= quota.UINT32_MAX)
                   for v in (state.last_stop_epoch, state.next_fallback_epoch, state.blocked_until))
            or type(state.failures) is not int or not 0 <= state.failures <= MAX_FAILURES
            or bool(state.failures) != bool(state.blocked_until)
            or not isinstance(state.starts, list) or len(state.starts) > DAILY_LIMIT
            or not all(map(quota.epoch, state.starts))
            or any(b - a < COOLDOWN for a, b in zip(state.starts, state.starts[1:]))
            or not isinstance(state.pending_resets, list)
            or any(not isinstance(item, list) or len(item) != 2 or not isinstance(item[0], str)
                   or item[0] not in FIVE_HOUR or not quota.epoch(item[1])
                   for item in state.pending_resets)
            or state.pending_resets != sorted(state.pending_resets)
            or any(a == b for a, b in zip(state.pending_resets, state.pending_resets[1:]))):
        raise ValueError("invalid refresh state")
    return state


def save_state(path: Path, state: State) -> None:
    raw = json.dumps(asdict(state), separators=(",", ":")).encode("ascii") + b"\n"
    if len(raw) > quota.MAX_SNAPSHOT:
        raise ValueError("refresh state too large")
    quota._atomic_write(path, raw)


def mark(path: Path, *, clock=time.time) -> str:
    if os.environ.get(CHILD_FLAG) == "1":
        return "child"
    try:
        with quota.file_lock(lock_path(path)):
            state = load_state(path)
            now = int(clock())
            if now > state.last_stop_epoch:
                state.last_stop_epoch = now
                save_state(path, state)
    except BlockingIOError:
        return "busy"
    except (OSError, ValueError, RecursionError):
        return "state_error"
    return "marked"


def live_count(snapshot: quota.Snapshot | None, now: int) -> int:
    return sum(w.reset_epoch is not None and w.reset_epoch > now
               for w in snapshot.windows) if snapshot else 0


def reconcile(state: State, snapshot: quota.Snapshot | None, now: int) -> None:
    if snapshot is None:
        return
    if state.last_stop_epoch <= snapshot.observed_epoch and live_count(snapshot, now):
        state.last_stop_epoch = 0
    pending = {tuple(item) for item in state.pending_resets}
    for key, i in FIVE_HOUR.items():
        reset = snapshot.windows[i].reset_epoch  # only raw v1 known windows have a reset
        if reset is None:
            continue
        if reset > now:
            pending = {pair for pair in pending if pair[0] != key or pair[1] >= reset}
        elif now >= reset + RESET_GRACE and snapshot.observed_epoch < reset:
            pending.add((key, reset))
    state.pending_resets = [list(pair) for pair in sorted(pending)]


def record_failure(state: State, now: int, *, pause: bool = False) -> None:
    state.failures = MAX_FAILURES if pause else min(MAX_FAILURES, state.failures + 1)
    state.blocked_until = now + (DAY if state.failures == MAX_FAILURES
                                 else COOLDOWN * 2 ** (state.failures - 1))


def signal_group(proc: subprocess.Popen, sig: int) -> bool:
    # Popen created a new session whose PGID is its PID. Do not poll/reap the
    # leader until after BOTH signals: holding its PID prevents PGID reuse.
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Darwin skips zombie-only groups and reports EPERM instead of ESRCH.
        # The launch uses the current user; stop_group still verifies leader exit.
        if sys.platform != "darwin":
            raise
        return False
    return True


def stop_group(proc: subprocess.Popen) -> None:
    if signal_group(proc, signal.SIGTERM):
        time.sleep(0.4)
        signal_group(proc, signal.SIGKILL)
    proc.wait(timeout=2)


def run_pty(agy: Path, old: quota.Snapshot | None, started: int, *,
            clock=time.time, timeout: float = 20, cancelled=lambda: False) -> tuple[str, quota.Snapshot | None]:
    if cancelled():
        return INTERRUPTED, None
    with tempfile.TemporaryDirectory(prefix="mosaico-agy-refresh-") as tmp:
        root = Path(tmp).resolve()
        spool, settings = root / "quota.json", root / "settings.json"
        command = shlex.join([sys.executable, str(QUOTA_TOOL), "--source", str(spool), "capture"])
        settings.write_text(json.dumps({"statusLine": {"type": "command", "command": command,
                                                         "enabled": True}}), encoding="ascii")
        env = dict(os.environ, **{CHILD_FLAG: "1"})
        if not env.get("TERM") or env["TERM"] == "dumb":
            env["TERM"] = "xterm-256color"
        master, slave = pty.openpty()
        proc = None
        try:
            try:
                fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
                proc = subprocess.Popen([str(agy), "--settings", str(settings)], cwd=root, env=env,
                                        stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
            finally:
                os.close(slave)
            deadline = time.monotonic() + timeout
            tail = b""
            login_hint = False
            while not cancelled():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return ("login" if login_hint else "timeout"), None
                readable, _, _ = select.select([master], [], [], min(0.1, remaining))
                eof = False
                if readable:
                    try:
                        chunk = os.read(master, 8192)
                    except OSError as exc:
                        if exc.errno != errno.EIO:  # Linux PTY EOF
                            raise
                        chunk = b""
                    eof = not chunk
                    if chunk:
                        normalized = ANSI.sub(b"", tail + chunk)
                        for category, pattern in PAUSE_SIGNALS.items():
                            if pattern.search(normalized):
                                return category, None
                        login_hint |= bool(LOGIN_HINT.search(normalized))
                        tail = (tail + chunk)[-2048:]
                now = int(clock())
                sample = quota.read_snapshot(spool, now)
                if sample and sample.observed_epoch >= started and quota.active_candidate(sample, old, now):
                    return "sample", sample
                if eof:
                    return ("login" if login_hint else "child_exit"), None
            return INTERRUPTED, None
        finally:
            try:
                if proc is not None:
                    stop_group(proc)
            finally:
                os.close(master)


def ingest(source: Path, sample: quota.Snapshot) -> str:
    try:
        result = subprocess.run([sys.executable, str(QUOTA_TOOL), "--source", str(source), "--active", "ingest"],
                                input=sample.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "ingest_error"
    return {0: "published", 2: "rejected"}.get(result.returncode, "ingest_error")


def tick(state_path: Path, source: Path, refresh, *, fallback_enabled=False,
         clock=time.time, randint=random.randint) -> str:
    try:
        with quota.file_lock(lock_path(state_path)):
            state = load_state(state_path)
            previous = asdict(state)
            now = int(clock())
            old = quota.read_snapshot(source, now)
            reconcile(state, old, now)
            state.starts = [start for start in state.starts if now - start < DAY]
            fallback_due = False
            if not fallback_enabled:
                state.next_fallback_epoch = 0
            elif not state.next_fallback_epoch:
                state.next_fallback_epoch = now + randint(*FALLBACK_RANGE)
            elif now >= state.next_fallback_epoch:
                # Missed deadlines coalesce into at most one attempt, even after sleep.
                state.next_fallback_epoch = now + randint(*FALLBACK_RANGE)
                fallback_due = not live_count(old, now) or now - old.observed_epoch > quota.STALE_AFTER_SECONDS

            if not (state.last_stop_epoch or state.pending_resets or fallback_due):
                result = "idle"
            elif now < state.blocked_until:
                result = "backoff"
            elif len(state.starts) >= DAILY_LIMIT:
                result = "budget"
            elif state.starts and now - state.starts[-1] < COOLDOWN:
                result = "cooldown"
            else:
                result = "attempt"
            if result != "attempt":
                if previous != asdict(state):
                    save_state(state_path, state)
                return result

            state.starts.append(now)
            # Pre-charge both the rolling budget and the pessimistic crash outcome.
            failures_before = state.failures
            record_failure(state, now)
            state.last_result, state.last_run_epoch, state.last_latency_ms = INTERRUPTED, now, 0
            save_state(state_path, state)
            begin = time.monotonic()
            try:
                result, sample = refresh(old, now)
            except (OSError, subprocess.TimeoutExpired):
                result, sample = "executor_error", None
            finished = int(clock())
            current = quota.read_snapshot(source, finished)
            reconcile(state, current, finished)
            if result == "sample":
                if (sample is None or sample.observed_epoch < now
                        or not quota.active_candidate(sample, current, finished)):
                    result = "rejected"
                else:
                    result = ingest(source, sample)
            finished = int(clock())
            if result == "published":
                state.failures = state.blocked_until = 0
                state.last_result = "renewed" if current and current.windows == sample.windows else "ok"
                # Even if immediately superseded, ingest proved this sample was current.
                reconcile(state, sample, finished)
                reconcile(state, quota.read_snapshot(source, finished), finished)
            else:
                state.failures = failures_before
                record_failure(state, finished, pause=result in PAUSE_SIGNALS)
                if result not in ATTEMPT_RESULTS:
                    raise ValueError("invalid refresh result")
                state.last_result = result
            state.last_latency_ms = round((time.monotonic() - begin) * 1000)
            save_state(state_path, state)

            windows = sample.windows if sample else ()
            print(json.dumps({"result": state.last_result, "latency_ms": state.last_latency_ms,
                              "known": sum(w.state == "known" for w in windows),
                              "disabled": sum(w.state == "disabled" for w in windows),
                              "unknown": sum(w.state == "unknown" for w in windows),
                              "live": live_count(sample, finished)}, separators=(",", ":")))
            return result
    except BlockingIOError:
        return "busy"
    except (OSError, ValueError, RecursionError):
        return "state_error"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    mark_parser = sub.add_parser("mark", help="record a local Stop without reading stdin")
    tick_parser = sub.add_parser("tick", help="run one local scheduling check")
    for command in (mark_parser, tick_parser):
        command.add_argument("--state", type=Path, required=True, help="scheduler state file; parent must exist")
    tick_parser.add_argument("--source", type=Path, required=True, help="local v1 quota snapshot")
    tick_parser.add_argument("--agy", type=Path, required=True, help="absolute path to the official CLI")
    tick_parser.add_argument("--fallback-enabled", action="store_true", help="opt in to idle fallback")
    args = parser.parse_args()
    if args.mode == "mark":
        mark(args.state)
        return 0
    if not args.agy.is_absolute():
        tick_parser.error("--agy must be absolute")
    if ({args.state.resolve(), lock_path(args.state).resolve()}
            & {args.source.resolve(), lock_path(args.source).resolve()}):
        tick_parser.error("--state and --source must use separate files and locks")
    stopped = False

    def cancel(_signum, _frame):
        nonlocal stopped
        stopped = True

    def refresh(old, now):
        result = run_pty(args.agy, old, now, cancelled=lambda: stopped)
        return (INTERRUPTED, None) if stopped else result

    signal.signal(signal.SIGTERM, cancel)
    signal.signal(signal.SIGINT, cancel)
    result = tick(args.state, args.source, refresh, fallback_enabled=args.fallback_enabled)
    if result == "state_error":
        print('{"result":"state_error"}', file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
