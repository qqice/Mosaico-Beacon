"""Offline scheduler, real ingest, and real PTY/process-group tests; never run AGY."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

import agy_quota as quota
import agy_refresh as refresh


def known(reset, remaining=5000):
    return quota.Window("known", remaining, reset)


def sample(observed, gemini=quota.UNKNOWN, weekly=quota.UNKNOWN, third=quota.UNKNOWN):
    return quota.Snapshot(observed, (gemini, weekly, third, quota.UNKNOWN))


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state = self.root / "refresh.json"
        self.source = self.root / "snapshot.json"
        self.now = int(time.time())
        self.log = []

    def clock(self):
        return self.now

    def state_value(self):
        return refresh.load_state(self.state)

    def write(self, value):
        # Test fixtures model the atomic writes of an ordinary callback.
        quota._atomic_write(self.source, value.encode())

    def forbid_launch(self, old, now):
        self.fail("unexpected refresh launch")

    def tick(self, run=None, **options):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = refresh.tick(self.state, self.source, run or self.forbid_launch, clock=self.clock, **options)
        if out.getvalue():
            self.log.append(json.loads(out.getvalue()))
        return result

    def mark(self):
        self.assertEqual(refresh.mark(self.state, clock=self.clock), "marked")

    def mark_cli(self, *, child=False):
        env = os.environ.copy()
        env.pop(refresh.CHILD_FLAG, None)
        if child:
            env[refresh.CHILD_FLAG] = "1"
        with subprocess.Popen([sys.executable, refresh.__file__, "mark", "--state", str(self.state)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=env) as proc:
            try:
                # The pipe is still open and holds no data: reading stdin would block.
                self.assertEqual(proc.wait(timeout=2), 0)
                self.assertEqual((proc.stdout.read(), proc.stderr.read()), (b"", b""))
            finally:
                if proc.poll() is None:
                    proc.kill()

    def test_stop_child_guard_atomic_mark_and_passive_confirmation(self):
        self.mark_cli(child=True)
        self.assertEqual(list(self.root.iterdir()), [])
        self.mark_cli()
        self.assertGreaterEqual(self.state_value().last_stop_epoch, self.now)
        self.now = self.state_value().last_stop_epoch
        before = self.state.stat().st_ino
        self.now += 1
        self.mark()
        self.assertEqual(self.state_value().last_stop_epoch, self.now)
        self.assertNotEqual(self.state.stat().st_ino, before)
        self.now += 1
        self.write(sample(self.now, known(self.now + 200)))
        self.assertEqual(self.tick(), "idle")
        self.assertEqual((self.state_value().last_stop_epoch, self.state_value().starts), (0, []))

    def test_lock_held_across_processes_and_through_execution(self):
        self.now -= 5
        self.mark()
        self.now += 5
        raw = self.state.read_bytes()
        with quota.file_lock(refresh.lock_path(self.state)):
            self.assertEqual(self.tick(), "busy")  # separate open file description
            self.mark_cli()  # separate process
            self.assertEqual(self.state.read_bytes(), raw)

        def during_execution(old, now):
            self.assertEqual(self.state_value().starts, [now])  # before external work
            self.assertEqual(refresh.mark(self.state, clock=self.clock), "busy")
            self.assertEqual(self.tick(), "busy")
            return "timeout", None

        self.assertEqual(self.tick(during_execution), "timeout")

    def test_reset_boundary_two_slots_dedup_and_independent_evolution(self):
        first, second = self.now - 59, self.now - 58
        self.write(sample(first - 1, known(first), known(self.now - 70), known(second)))
        self.assertEqual(self.tick(), "idle")  # reset+59, 7d ignored
        self.assertEqual(self.state_value().pending_resets, [])
        failure = lambda *_: ("timeout", None)
        self.now += 1
        self.assertEqual(self.tick(failure), "timeout")  # reset+60
        self.assertEqual(self.state_value().pending_resets, [["gemini-5h", first]])
        self.now += 1
        self.mark()
        self.assertEqual(self.tick(), "backoff")  # first reset+61, second reset+60
        pending = [["3p-5h", second], ["gemini-5h", first]]
        self.assertEqual(self.state_value().pending_resets, pending)
        self.assertEqual(self.tick(), "backoff")
        self.assertEqual(self.state_value().pending_resets, pending)

        # A newer observation consumes Stop but cannot stand in for either reset.
        self.write(sample(self.now, known(first), known(self.now + 300), quota.DISABLED))
        self.assertEqual(self.tick(), "backoff")
        self.assertEqual(self.state_value().last_stop_epoch, 0)
        self.assertEqual(self.state_value().pending_resets, pending)
        self.write(sample(self.now, known(self.now), known(self.now + 300), known(self.now + 120)))
        self.assertEqual(self.tick(), "backoff")  # newer-but-expired Gemini reset isn't proof
        self.assertEqual(self.state_value().pending_resets, [["gemini-5h", first]])
        self.write(sample(self.now, known(self.now + 120)))
        self.assertEqual(self.tick(), "idle")
        self.assertEqual(self.state_value().pending_resets, [])

    def test_b_persistent_jitter_skips_fresh_and_does_not_replay_sleep(self):
        entered = []

        def draw(low, high):
            self.assertEqual((low, high), (1200, 1800))
            value = high if len(entered) == 1 else low
            entered.append(value)
            return value

        self.assertEqual(self.tick(randint=draw), "idle")
        self.assertEqual(self.state_value().next_fallback_epoch, 0)
        opts = {"fallback_enabled": True, "randint": draw}
        self.assertEqual(self.tick(**opts), "idle")
        due = self.now + 1200
        self.now = due - 1
        self.assertEqual(self.tick(**opts), "idle")
        self.assertEqual((self.state_value().next_fallback_epoch, entered), (due, [1200]))
        self.now = due
        self.write(sample(due - 1, weekly=known(due + 300)))
        self.assertEqual(self.tick(**opts), "idle")
        self.assertEqual(self.state_value().next_fallback_epoch, due + 1800)
        self.now += 8 * 3600
        self.assertEqual(self.tick(lambda *_: ("timeout", None), **opts), "timeout")
        self.assertEqual(self.state_value().starts, [self.now])
        self.assertEqual(self.state_value().next_fallback_epoch, self.now + 1200)
        self.assertEqual(self.tick(**opts), "idle")
        self.assertEqual(entered, [1200, 1800, 1200])
        self.assertEqual(self.tick(), "idle")
        self.assertEqual(self.state_value().next_fallback_epoch, 0)

    def test_stop_reset_and_fallback_coalesce_and_share_cooldown(self):
        reset = self.now - 60
        self.write(sample(reset - 1, known(reset), known(self.now + 400)))
        refresh.save_state(self.state, refresh.State(next_fallback_epoch=self.now))
        self.mark()
        attempt = self.now
        newer = sample(attempt, known(attempt + 100), known(attempt + 400))
        self.assertEqual(self.tick(lambda *_: ("sample", newer), fallback_enabled=True), "published")
        self.assertEqual(self.state_value().pending_resets, [])
        self.assertEqual(self.state_value().last_stop_epoch, 0)
        self.assertEqual(self.state_value().starts, [attempt])
        self.now += 599
        self.mark()
        self.assertEqual(self.tick(), "cooldown")
        self.now += 1
        self.assertEqual(self.tick(lambda *_: ("timeout", None)), "timeout")
        self.assertEqual(self.state_value().starts, [attempt, attempt + 600])

    def test_rolling_budget_failure_counts_and_exact_24h_boundary(self):
        failure = lambda *_: ("timeout", None)
        first = self.now - refresh.DAY + 601
        starts = [first + i * refresh.COOLDOWN for i in range(47)]
        refresh.save_state(self.state, refresh.State(starts=starts))
        self.mark()
        self.assertEqual(self.tick(failure), "timeout")
        self.assertEqual(self.state_value().starts, starts + [self.now])
        self.now = first + refresh.DAY - 1
        self.assertEqual(self.tick(), "budget")
        self.now += 1
        self.assertEqual(self.tick(failure), "timeout")
        self.assertEqual(self.state_value().starts[0], starts[1])
        self.assertEqual(len(self.state_value().starts), 48)

    def test_backoff_pause_trial_and_valid_recovery(self):
        self.now -= 3 * refresh.DAY
        self.mark()
        failure = lambda *_: ("timeout", None)
        for attempt, delay in enumerate((600, 1200, 2400, 4800, refresh.DAY, refresh.DAY), 1):
            with self.subTest(attempt=attempt):
                self.assertEqual(self.tick(failure), "timeout")
                state = self.state_value()
                self.assertEqual((state.failures, state.blocked_until), (min(attempt, 5), self.now + delay))
                self.now = state.blocked_until - 1
                self.assertEqual(self.tick(), "backoff")
                self.now = state.blocked_until
        valid = sample(self.now, weekly=known(self.now + 6 * refresh.DAY))
        self.assertEqual(self.tick(lambda *_: ("sample", valid)), "published")
        self.assertEqual((self.state_value().failures, self.state_value().blocked_until), (0, 0))

    def test_immediate_pauses_and_corrupt_state_does_not_stop_passive_ingest(self):
        for category in ("login", "rate_limit", "incompatible"):
            with self.subTest(category=category):
                self.mark()
                self.assertEqual(self.tick(lambda *_: (category, None)), category)
                self.assertEqual(self.state_value().blocked_until, self.now + refresh.DAY)
                self.now += refresh.DAY - 1
                self.assertEqual(self.tick(), "backoff")
                self.now += 1
        current = int(time.time())
        valid = sample(current, known(current + 7200))
        for broken in (b"{", b'{"version":1}', b" " * (quota.MAX_SNAPSHOT + 1)):
            with self.subTest(size=len(broken)):
                self.state.write_bytes(broken)
                self.assertEqual(refresh.mark(self.state, clock=self.clock), "state_error")
                self.assertEqual(self.tick(fallback_enabled=True), "state_error")
                self.assertEqual(self.state.read_bytes(), broken)
        code = subprocess.run([sys.executable, quota.__file__, "--source", str(self.source), "ingest"],
                              input=valid.encode(), timeout=5).returncode
        self.assertEqual((code, self.source.read_bytes()), (0, valid.encode()))

    def test_real_ingest_renews_even_within_passive_heartbeat(self):
        old = sample(self.now - 1, known(self.now + 400), quota.DISABLED)
        self.write(old)
        self.mark()
        new = sample(self.now, *old.windows[:3])
        self.assertEqual(self.tick(lambda *_: ("sample", new)), "published")
        self.assertEqual(quota.read_snapshot(self.source, self.now), new)
        summary = self.log[-1]
        self.assertEqual(set(summary), {"result", "latency_ms", "known", "disabled", "unknown", "live"})
        self.assertEqual((summary["result"], summary["known"], summary["unknown"]), ("renewed", 1, 2))
        state = self.state_value()
        self.assertEqual((state.last_result, state.last_run_epoch), ("renewed", self.now))
        self.assertEqual(state.last_latency_ms, summary["latency_ms"])
        self.assertGreaterEqual(state.last_latency_ms, 0)
        self.assertEqual(self.tick(), "idle")
        self.assertEqual(self.state_value(), state)
        self.assertIsNone(quota.AgyQuotaStore(self.source).status(self.now)[0]["upstream_epoch"])

    def test_legacy_state_keeps_pause_and_budget_then_records_only_enum(self):
        before = dict(version=1, last_stop_epoch=self.now, pending_resets=[], next_fallback_epoch=0,
                      starts=[self.now-800], failures=1, blocked_until=self.now+1)
        self.state.write_text(json.dumps(before))
        self.assertIsNone(self.state_value().last_result)
        self.assertEqual(self.tick(), "backoff")
        self.assertEqual(json.loads(self.state.read_text()), before)
        self.now += 1
        self.assertEqual(self.tick(lambda *_: ("login", None)), "login")
        doc = json.loads(self.state.read_text())
        self.assertEqual(set(doc) - set(before), {"last_result", "last_latency_ms", "last_run_epoch"})
        self.assertEqual((doc["last_result"], doc["last_run_epoch"], doc["starts"]),
                         ("login", self.now, before["starts"]+[self.now]))
        self.assertGreaterEqual(doc["last_latency_ms"], 0)
        self.assertEqual(doc["blocked_until"], self.now + refresh.DAY)
        doc["last_result"] = "fixture-not-an-enum"
        self.state.write_text(json.dumps(doc))
        self.assertEqual(self.tick(), "state_error")

    def test_active_sample_cannot_leave_any_known_5h_slot_expired(self):
        expired = self.now - 60
        self.write(sample(expired - 1, known(expired), known(self.now + 100), known(expired)))
        fresh = sample(self.now, known(self.now + 100), known(self.now + 100), known(expired))
        before = self.source.read_bytes()
        self.assertEqual(self.tick(lambda *_: ("sample", fresh)), "rejected")
        self.assertEqual(self.state_value().pending_resets, [["3p-5h", expired], ["gemini-5h", expired]])
        self.assertEqual(self.source.read_bytes(), before)

        self.now += refresh.COOLDOWN
        fresh = sample(self.now, known(self.now + 100), known(self.now + 100), known(self.now + 100))
        self.assertEqual(self.tick(lambda *_: ("sample", fresh)), "published")
        self.assertEqual(self.state_value().pending_resets, [])

    def test_macmini_20261201_stale_exit_is_rejected_and_landed_expiry_can_self_heal(self):
        healthy = quota.Snapshot(1796128159, (known(1796141110, 8289), known(1796709910, 9048),
                                             quota.UNKNOWN, known(1796676533, 9929)))
        stale = sample(1796128681, known(1796072617, 8619), known(1796600105, 6700))
        self.now = stale.observed_epoch
        self.write(healthy)
        self.mark()
        info = self.source.stat()
        self.assertEqual(self.tick(lambda *_: ("sample", stale)), "stale_regression")
        self.assertEqual(self.state_value().last_result, "stale_regression")
        health = self.source.with_suffix(".json.health.json")
        self.assertEqual(json.loads(health.read_bytes())["last_result"], "stale_regression")
        self.assertEqual(quota.read_snapshot(self.source, self.now), healthy)
        self.assertEqual((self.source.stat().st_ino, self.source.stat().st_mtime_ns, self.source.read_bytes()),
                         (info.st_ino, info.st_mtime_ns, healthy.encode()))

        # Model the same stale snapshot having landed before the fix.
        self.write(stale)
        refresh.save_state(self.state, refresh.State(starts=[1796128153]))
        for _ in range(2):
            self.assertEqual(self.tick(), "cooldown")
            self.assertEqual(self.state_value().pending_resets, [["gemini-5h", 1796072617]])
        self.now = 1796128153 + refresh.COOLDOWN
        recovered = quota.Snapshot(self.now, healthy.windows)
        self.assertEqual(self.tick(lambda *_: ("sample", recovered)), "published")
        state = self.state_value()
        self.assertEqual((state.last_result, state.failures, state.blocked_until, state.pending_resets),
                         ("ok", 0, 0, []))
        self.assertEqual(state.starts, [1796128153, self.now])
        self.assertEqual(quota.read_snapshot(self.source, self.now), recovered)
        self.assertEqual(self.tick(), "idle")

    def test_rejected_samples_leave_snapshot_untouched(self):
        old = sample(self.now - 2, known(self.now + 400), known(self.now + 600))
        for reason, candidate, result in (
            ("missing", None, "rejected"),
            ("degraded", sample(self.now, weekly=old.windows[1], third=known(self.now + 800)), "rejected"),
            ("unknown", sample(self.now), "stale_regression"),
            ("only disabled", sample(self.now, quota.DISABLED), "rejected"),
            ("expired", sample(self.now, known(self.now), known(self.now - 1)), "stale_regression"),
            ("one live slot became expired", sample(self.now, known(self.now), old.windows[1]), "stale_regression"),
            ("reset back by 1s", sample(self.now, known(self.now + 399), old.windows[1]), "stale_regression"),
            ("older", sample(self.now - 3, *old.windows[:3]), "rejected"),
            ("same epoch", old, "rejected"),
        ):
            with self.subTest(reason=reason):
                self.state.unlink(missing_ok=True)
                self.write(old)
                info = self.source.stat()
                self.mark()
                self.assertEqual(self.tick(lambda *_: ("sample", candidate)), result)
                self.assertEqual(self.source.read_bytes(), old.encode())
                self.assertEqual((self.source.stat().st_ino, self.source.stat().st_mtime_ns),
                                 (info.st_ino, info.st_mtime_ns))


class PtyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="fake agy ")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.fake = self.root / "fake-agy"
        self.trace = self.root / "fixture-trace.json"

    def run_fake(self, script, timeout=2, old=None):
        self.fake.write_text(
            f"#!{sys.executable}\n"
            "import json, os, select, shlex, signal, subprocess, sys, time\n"
            "from pathlib import Path\n"
            f"trace = Path({str(self.trace)!r})\n"
            "trace.write_text(json.dumps([str(Path.cwd()), os.getpid()]))\n"
            "assert len(sys.argv) == 3 and sys.argv[1] == '--settings'\n"
            "assert os.environ['MOSAICO_AGY_REFRESH_CHILD'] == '1'\n"
            "assert all(os.isatty(fd) for fd in (0, 1, 2))\n"
            "assert not select.select([0], [], [], 0)[0]\n"
            "assert os.getpgrp() == os.getpid()\n"
            "settings = Path(sys.argv[2])\n"
            "assert set(p.name for p in Path.cwd().iterdir()) == {'settings.json'}\n"
            "assert settings.parent == Path.cwd()\n"
            + textwrap.dedent(script),
            encoding="utf-8",
        )
        self.fake.chmod(0o755)
        result = refresh.run_pty(self.fake, old, int(time.time()), timeout=timeout)
        self.assertTrue(self.trace.is_file(), f"fake AGY did not reach Python: {result[0]}")
        root, *pids = json.loads(self.trace.read_text())
        self.assertFalse(Path(root).exists(), "isolated settings/spool not cleaned")
        for pid in pids:
            deadline = time.monotonic() + 2
            while True:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                self.assertLess(time.monotonic(), deadline, f"fixture process {pid} survived group cleanup")
                time.sleep(0.02)
        return result

    def test_real_capture_bootstrap_login_hint_then_valid_snapshot_and_clean_exit(self):
        result, payload = self.run_fake("""
            import datetime as dt
            config = json.loads(settings.read_text())
            assert set(config) == {'statusLine'}
            assert config['statusLine']['enabled'] is True
            argv = shlex.split(config['statusLine']['command'])
            assert argv[2] == '--source' and argv[4:] == ['capture']
            spool = Path(argv[3])
            assert spool.parent == Path.cwd()
            os.write(1, b'Not logged in. Please sign in to CLI\\n')
            subprocess.run(argv, input=b'{}', check=True)
            assert not spool.exists()
            health = spool.with_name(spool.name + '.health.json')
            assert json.loads(health.read_text())['last_result'] == 'no_quota'
            time.sleep(0.18)
            reset = dt.datetime.fromtimestamp(time.time() + 300, dt.timezone.utc).isoformat()
            event = {'quota': {'gemini-5h': {'remaining_fraction': 0.42, 'reset_time': reset}}}
            subprocess.run(argv, input=json.dumps(event).encode(), check=True)
        """, timeout=8)
        self.assertEqual(result, "sample")
        self.assertEqual(payload.windows[0].remaining_bp, 4200)

    def test_generic_login_hint_is_not_authentication_failure_on_exit(self):
        self.assertEqual(self.run_fake("""
            os.write(1, b'Not logged into Antigravity\\n')
            sys.exit(1)
        """), ("child_exit", None))

    def test_real_pty_authentication_evidence_controls_scheduler_pause(self):
        cases = (
            ("timeout", """
                os.write(1, b'Not logged in. Please sign in to CLI\\n')
                time.sleep(8)
            """, 1, 600),
            ("login", """
                os.write(2, b'Authentication required (HTTP 401)\\n')
                sys.exit(1)
            """, refresh.MAX_FAILURES, refresh.DAY),
        )
        for result, script, failures, backoff in cases:
            with self.subTest(result=result):
                state = self.root / f"{result}-refresh.json"
                source = self.root / f"{result}-snapshot.json"
                now = int(time.time())
                clock = lambda: now
                self.assertEqual(refresh.mark(state, clock=clock), "marked")
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(refresh.tick(
                        state, source, lambda old, _now: self.run_fake(script, timeout=1, old=old),
                        clock=clock,
                    ), result)
                after = refresh.load_state(state)
                self.assertEqual((after.last_result, after.failures, after.blocked_until),
                                 (result, failures, now + backoff))
                self.assertFalse(source.exists())

    def test_real_pty_discards_late_cached_sample(self):
        now = int(time.time())
        old = sample(now - 1, known(now + 600))
        self.assertEqual(self.run_fake("""
            import datetime as dt
            argv = shlex.split(json.loads(settings.read_text())['statusLine']['command'])
            stale = dt.datetime.fromtimestamp(time.time() - 600, dt.timezone.utc).isoformat()
            event = {'quota': {'gemini-5h': {'remaining_fraction': 0.8, 'reset_time': stale}}}
            subprocess.run(argv, input=json.dumps(event).encode(), check=True)
        """, old=old), ("stale_regression", None))

    def test_timeout_signals_and_reaps_leader_without_input(self):
        status, payload = self.run_fake("""
            def stop(*_):
                trace.with_suffix('.term').touch()
                sys.exit(0)
            signal.signal(signal.SIGTERM, stop)
            assert not select.select([0], [], [], 5)[0]
        """, timeout=0.75)
        self.assertEqual((status, payload), ("timeout", None))
        self.assertTrue(self.trace.with_suffix(".term").exists())

    def test_reaps_group_when_leader_exits_and_grandchild_ignores_term(self):
        self.assertEqual(self.run_fake("""
            r, w = os.pipe()
            descendant = os.fork()
            if descendant == 0:
                os.close(r)
                with open(os.devnull, 'r+b', buffering=0) as null:
                    for fd in (0, 1, 2):
                        os.dup2(null.fileno(), fd)
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                os.write(w, b'x')
                os.close(w)
                time.sleep(6)
                os._exit(0)
            os.close(w)
            assert os.read(r, 1) == b'x'
            os.close(r)
            trace.write_text(json.dumps([str(Path.cwd()), os.getpid(), descendant]))
        """), ("child_exit", None))

    def test_real_pty_classifies_split_colored_tui_failures(self):
        for category, fragments in {
            "login": (b"\x1b[31mHTTP ", b"401\x1b[0m"),
            "rate_limit": (b"HTTP ", b"429"),
            "incompatible": (b"Unknown opt", b"ion --settings"),
        }.items():
            with self.subTest(category=category):
                self.assertEqual(self.run_fake(f"""
                    os.write(1, {fragments[0]!r})
                    time.sleep(0.08)
                    os.write(1, {fragments[1]!r})
                    time.sleep(4)
                """), (category, None))


if __name__ == "__main__":
    unittest.main()
