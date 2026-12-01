"""Offline AGY source, relay boundary, and /v3 compatibility tests."""
import argparse
import datetime as dt
import http.client
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agy_quota as agy
from quota_dashboard import DashboardStore, normalize_quota_dashboard
import quota_service as service


NOW = 1_796_030_609
TOKEN = "fixture_token_do_not_use"


def iso(when):
    return dt.datetime.fromtimestamp(when, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def fixture(fraction=0.90801615, *, remaining=None, at=NOW):
    return {"observed_epoch": at,
            "session_id": "sensitive-must-not-transfer",
            "quota": {"gemini-5h": {"remaining_fraction": fraction, "reset_time": iso(at+695),
                                    "reset_in_seconds": 695 if remaining is None else remaining},
                      "gemini-weekly": {"remaining_fraction": 0, "reset_time": iso(at+569495)},
                      "3p-5h": {"remaining_fraction": 1, "reset_time": iso(0)},
                      "3p-weekly": {"remaining_amount": 5000, "reset_time": iso(at+500)},
                      "unknown-model": {"remaining_fraction": 1, "reset_time": iso(at+500)}}}


def encode(obj):
    return json.dumps(obj).encode("ascii")


def cli(source, mode, raw=b"", *options, now=None):
    script = ([agy.__file__] if now is None else ["-c", f"import runpy, time; time.time = lambda: {now}; "
                                                f"runpy.run_path({agy.__file__!r}, run_name='__main__')"])
    return subprocess.run([sys.executable, *script, "--source", str(source), *options, mode],
                          input=raw, capture_output=True, timeout=10)


def file_identity(path):
    info = path.stat()
    return info.st_ino, info.st_mtime_ns, path.read_bytes()


class AgySnapshotTests(unittest.TestCase):
    def test_explicit_active_ingest_rechecks_current_file_without_changing_passive_heartbeat(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "quota.json"
            now = int(time.time()) - 10
            first = agy.normalize_event(encode(fixture(at=now-5)), now-5)
            candidate = agy.Snapshot(now-1, first.windows)
            self.assertEqual(cli(target, "ingest", first.encode()).returncode, 0)
            self.assertEqual(cli(target, "ingest", candidate.encode()).returncode, 0)
            self.assertEqual(agy.read_snapshot(target, now), first)
            self.assertEqual(cli(target, "ingest", candidate.encode(), "--active").returncode, 0)
            self.assertEqual(agy.read_snapshot(target, now), candidate)

            # A passive callback arrives between the executor's observation
            # and ingest. Even the later active timestamp must not lose its slot.
            extra = agy.Window("known", 3000, now+600)
            passive = agy.Snapshot(now, first.windows[:2] + (extra, agy.UNKNOWN))
            self.assertEqual(agy.save_snapshot(target, passive, now), "changed")
            older = agy.Snapshot(now-2, passive.windows)
            for rejected, code in ((older, 2), (agy.Snapshot(now+1, candidate.windows), 0)):
                with self.subTest(observed=rejected.observed_epoch):
                    self.assertEqual(cli(target, "ingest", rejected.encode(), "--active").returncode, code)
                    self.assertEqual(agy.read_snapshot(target, now), passive)
            self.assertEqual(json.loads(target.with_suffix(".json.health.json").read_bytes())["last_result"],
                             "stale_regression")

    def test_observed_fixture_preserves_zero_and_drops_raw_data(self):
        snap = agy.normalize_event(encode(fixture()), NOW)
        self.assertEqual([w.remaining_bp for w in snap.windows], [9080, 0, None, None])
        self.assertEqual([w.state for w in snap.windows], ["known", "known", "unknown", "unknown"])
        encoded = snap.encode()
        for token in (b"remaining_fraction", b"remaining_amount", b"reset_in_seconds", b"sensitive", b"unknown-model"):
            self.assertNotIn(token, encoded)
        self.assertEqual(agy.decode_snapshot(encoded, NOW), snap)

    def test_unusable_fraction_epoch_and_disabled(self):
        for value in (True, -1, 2, "0.8", None):
            self.assertIsNone(agy.normalize_event(encode({"quota": {"gemini-5h": {
                "remaining_fraction": value, "reset_time": iso(NOW+200)}}}), NOW))
        for date in (iso(0), "", "2026-11-30T08:00:00", iso(NOW+7*86400)):
            self.assertIsNone(agy.normalize_event(encode({"quota": {"gemini-5h": {
                "remaining_fraction": 1, "reset_time": date}}}), NOW))
        snap = agy.normalize_event(encode({"quota": {"3p-5h": {"disabled": True}}}), NOW)
        self.assertEqual(snap.windows, (agy.UNKNOWN, agy.UNKNOWN, agy.DISABLED, agy.UNKNOWN))

    def test_status_expiry_and_freshness_are_independent(self):
        snap = agy.normalize_event(encode(fixture()), NOW)
        early, known = agy.quota_status(snap, NOW)
        self.assertTrue(known)
        self.assertEqual(early["state"], "observed")
        self.assertEqual(early["upstream_epoch"], None)
        self.assertEqual(early["groups"][0]["windows"]["5h"]["remaining_bp"], 9080)
        expired, known = agy.quota_status(snap, NOW+1000)
        self.assertTrue(known)
        self.assertEqual(expired["state"], "stale")
        self.assertEqual(expired["groups"][0]["windows"]["5h"],
                         {"state": "expired", "reset_epoch": NOW+695, "remaining_bp": None})
        self.assertEqual(expired["groups"][0]["windows"]["7d"]["remaining_bp"], 0)
        self.assertFalse(agy.quota_status(snap, NOW+569495)[1])
        self.assertEqual(agy.quota_status(None, NOW)[0]["state"], "not_seen")

    def test_atomic_monotonic_dedup_excludes_countdown(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "agy.json"
            first = agy.normalize_event(encode(fixture()), NOW)
            same = agy.normalize_event(encode(fixture(remaining=693)), NOW+2)
            newer = agy.normalize_event(encode(fixture(0.8)), NOW+3)
            self.assertEqual(agy.save_snapshot(path, first, NOW), "changed")
            self.assertEqual(agy.save_snapshot(path, same, NOW+2), "unchanged")
            self.assertEqual(agy.read_snapshot(path, NOW+2).observed_epoch, NOW)
            self.assertEqual(agy.save_snapshot(path, newer, NOW+3), "changed")
            self.assertEqual(agy.save_snapshot(path, first, NOW+3), "unchanged")
            self.assertEqual(agy.read_snapshot(path, NOW+3), newer)
            path.write_bytes(b"\x00" * (agy.MAX_SNAPSHOT+1))
            self.assertIsNone(agy.read_snapshot(path, NOW+3))

    def test_oversize_duplicate_and_unauthorized_shape_rejected(self):
        for raw in (b" " * (agy.MAX_EVENT+1), b'{"quota":{},"quota":{}}', b"null"):
            with self.assertRaises(ValueError):
                agy.normalize_event(raw, NOW)
        snap = agy.normalize_event(encode(fixture()), NOW)
        doc = json.loads(snap.encode())
        doc["extra"] = "not allowed"
        with self.assertRaises(ValueError):
            agy.decode_snapshot(encode(doc), NOW)
        self.assertEqual(agy.normalize_event(encode(fixture()), NOW+20, replay=True).observed_epoch, NOW)
        with self.assertRaises(ValueError):
            agy.normalize_event(encode(fixture()), NOW-1000, replay=True)

    def test_relay_command_is_pinned_to_known_host_and_separate_input(self):
        args = argparse.Namespace(host="MacMiniM4", remote_python="python3", remote_tool="/a path/agy.py;bad",
                                  remote_snapshot="/some path/agy.json", ssh=agy.SYSTEM_SSH)
        cmd = agy.relay_args(args)
        self.assertEqual(cmd[-2:], ["MacMiniM4", "python3 '/a path/agy.py;bad' --source '/some path/agy.json' ingest"])
        self.assertIn("StrictHostKeyChecking=yes", cmd)
        self.assertIn("BatchMode=yes", cmd)
        args.host="-F"
        with self.assertRaises(ValueError):
            agy.relay_args(args)

    def test_unchanged_event_can_repair_failed_publish_but_not_spam_ssh(self):
        with tempfile.TemporaryDirectory() as folder:
            args = argparse.Namespace(host="MacMiniM4", remote_python="python3", remote_tool="/agy.py",
                remote_snapshot="/agy.json", ssh=agy.SYSTEM_SSH, source=Path(folder)/"agy.json")
            first = agy.normalize_event(encode(fixture()), NOW)
            agy.save_snapshot(args.source, first, NOW)
            with patch.object(agy, "_start_relay") as launch:
                self.assertTrue(agy.schedule_relay(args, NOW))
                self.assertFalse(agy.schedule_relay(args, NOW+1))
                self.assertTrue(agy.schedule_relay(args, NOW+agy.RELAY_COOLDOWN))
                with patch.object(agy.subprocess, "run", return_value=Mock(returncode=0)) as send:
                    self.assertTrue(agy.publish(args))
                    self.assertEqual(send.call_args.kwargs["input"], first.encode())
                    self.assertEqual(send.call_args.kwargs["timeout"], 12)
                self.assertFalse(agy.schedule_relay(args, NOW+600))
                next_snap = agy.normalize_event(encode(fixture(remaining=42)), NOW+601)
                self.assertEqual(agy.save_snapshot(args.source, next_snap, NOW+601), "unchanged")
                self.assertTrue(agy.schedule_relay(args, NOW+601))
                self.assertFalse(agy.schedule_relay(args, NOW+602))
                self.assertEqual(launch.call_count, 3)


class CaptureHealthTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / "agy.json"
        self.health = self.source.with_suffix(".json.health.json")

    def capture(self, raw, when):
        agy.capture(argparse.Namespace(source=self.source, host=None), io.BytesIO(raw), when)

    def test_macmini_20261201_stale_exit_does_not_overwrite_capture_or_ingest(self):
        def event(*slots):
            return encode({"quota": {key: {"remaining_fraction": bp / 10000, "reset_time": iso(reset)}
                                     for key, bp, reset in slots}})

        first, later = 1796128159, 1796128681
        self.capture(event(("gemini-5h", 8289, 1796141110), ("gemini-weekly", 9048, 1796709910),
                           ("3p-weekly", 9929, 1796676533)), first)
        stale = event(("gemini-5h", 8619, 1796072617), ("gemini-weekly", 6700, 1796600105))
        snapshot = agy.normalize_event(stale, later)
        original = file_identity(self.source)
        for mode, raw, options in (("capture", stale, ()), ("ingest", snapshot.encode(), ()),
                                   ("ingest", snapshot.encode(), ("--active",))):
            with self.subTest(mode=mode, options=options):
                self.health.unlink(missing_ok=True)
                run = cli(self.source, mode, raw, *options, now=later)
                self.assertEqual((run.returncode, run.stdout, run.stderr), (0, b"", b""))
                self.assertEqual(file_identity(self.source), original)
                self.assertEqual(agy.read_snapshot(self.source, later).observed_epoch, first)
                self.assertEqual(json.loads(self.health.read_bytes())["last_result"], "stale_regression")

    def test_live_reset_guard_and_legitimate_passive_evolution(self):
        first = agy.Window("known", 9000, NOW+20)
        weekly = agy.Window("known", 8000, NOW+600)
        old = agy.Snapshot(NOW, (first, weekly, agy.UNKNOWN, agy.UNKNOWN))
        for label, when, five_hour, other, result in (
            ("weekly backstep", NOW+1, first, agy.Window("known", 7000, NOW+539), "stale_regression"),
            ("expired within 60s", NOW+1, agy.Window("known", 9000, NOW+1), weekly, "stale_regression"),
            ("unknown with no evolution", NOW+1, agy.UNKNOWN, weekly, "stale_regression"),
            ("unknown with consumption", NOW+1, agy.UNKNOWN, agy.Window("known", 7999, NOW+600), "changed"),
            ("consumption", NOW+1, agy.Window("known", 8999, NOW+20), weekly, "changed"),
            ("jitter at 60s", NOW+1, first, agy.Window("known", 8000, NOW+540), "changed"),
            ("advanced reset", NOW+1, agy.Window("known", 10000, NOW+900), weekly, "changed"),
            ("recovery after expiry", NOW+20, agy.Window("known", 10000, NOW+900), weekly, "changed"),
        ):
            with self.subTest(label=label):
                self.source.write_bytes(old.encode())
                candidate = agy.Snapshot(when, (five_hour, other, agy.UNKNOWN, agy.UNKNOWN))
                self.assertEqual(agy.save_snapshot(self.source, candidate, when), result)
                self.assertEqual(agy.read_snapshot(self.source, when), candidate if result == "changed" else old)

    def test_first_change_and_unchanged_heartbeat_use_separate_timestamps(self):
        self.capture(encode(fixture()), NOW)
        snapshot_id, health_id = file_identity(self.source), file_identity(self.health)
        self.assertEqual(json.loads(health_id[2]), {"last_callback_epoch": NOW,
                         "last_valid_epoch": NOW, "last_changed_epoch": NOW, "last_result": "changed"})
        self.assertEqual(set(json.loads(snapshot_id[2])), {"version", "observed_epoch", "windows"})

        same = encode(fixture(0.90801, remaining=123))
        self.capture(same, NOW+agy.HEARTBEAT_INTERVAL-1)
        self.assertEqual(file_identity(self.source), snapshot_id)
        self.assertEqual(file_identity(self.health), health_id)

        heartbeat = NOW+agy.HEARTBEAT_INTERVAL
        self.capture(same, heartbeat)
        before, after = json.loads(snapshot_id[2]), json.loads(self.source.read_bytes())
        self.assertEqual(after, dict(before, observed_epoch=heartbeat))
        self.assertEqual(json.loads(self.health.read_bytes()), {"last_callback_epoch": heartbeat,
                         "last_valid_epoch": heartbeat, "last_changed_epoch": NOW, "last_result": "unchanged"})

        # Real changes are not delayed by the heartbeat throttle.
        self.capture(encode(fixture(0.8)), heartbeat+1)
        self.assertEqual(agy.read_snapshot(self.source, heartbeat+1).windows[0].remaining_bp, 8000)
        self.assertEqual(json.loads(self.health.read_bytes()), {"last_callback_epoch": heartbeat+1,
                         "last_valid_epoch": heartbeat+1, "last_changed_epoch": heartbeat+1, "last_result": "changed"})

    def test_no_valid_windows_do_not_refresh_or_clear_old_sample(self):
        self.capture(encode(fixture()), NOW)
        original = file_identity(self.source)
        events = ({}, {"quota": {"gemini-5h": {"reset_in_seconds": 100}}},
                  {"quota": {"gemini-5h": {"remaining_amount": 5000, "reset_time": iso(NOW+100)}}})
        for i, event in enumerate(events, 1):
            when = NOW + i * agy.HEARTBEAT_INTERVAL
            self.capture(encode(event), when)
            self.assertEqual(file_identity(self.source), original)
            self.assertEqual(json.loads(self.health.read_bytes()), {"last_callback_epoch": when,
                             "last_valid_epoch": NOW, "last_changed_epoch": NOW, "last_result": "no_quota"})

    def test_invalid_json_and_duplicate_keys_quietly_preserve_old_snapshot(self):
        self.capture(encode(fixture()), NOW)
        original = file_identity(self.source)
        invalid = (b'{"secret-fixture":', b'{"quota":{},"quota":{}}', b'{"secret":Infinity}')
        for i, raw in enumerate(invalid, 1):
            with self.subTest(case=i):
                when = NOW + i * agy.HEARTBEAT_INTERVAL
                self.capture(raw, when)
                self.assertEqual(file_identity(self.source), original)
                self.assertEqual(json.loads(self.health.read_bytes()), {"last_callback_epoch": when,
                                 "last_valid_epoch": NOW, "last_changed_epoch": NOW,
                                 "last_result": "invalid_payload"})
        outcome = cli(self.source, "capture", invalid[0])
        self.assertEqual((outcome.returncode, outcome.stdout, outcome.stderr), (0, b"", b""))
        self.assertEqual(file_identity(self.source), original)

    def test_write_lock_contention_does_not_confirm_or_replace_old_snapshot(self):
        now = int(time.time())
        self.capture(encode(fixture(at=now-100)), now-100)
        original = file_identity(self.source)
        with agy.file_lock(self.source.with_suffix(".json.lock")):
            outcome = cli(self.source, "capture", encode(fixture(0.8, at=now)))
        self.assertEqual((outcome.returncode, outcome.stdout, outcome.stderr), (0, b"", b""))
        self.assertEqual(file_identity(self.source), original)
        health = json.loads(self.health.read_bytes())
        self.assertEqual(health["last_result"], "write_error")
        self.assertEqual(health["last_valid_epoch"], health["last_callback_epoch"])
        self.assertEqual(health["last_changed_epoch"], now-100)

    def test_health_io_failure_does_not_affect_capture_or_reading(self):
        self.health.mkdir()
        now = int(time.time())
        outcome = cli(self.source, "capture", encode(fixture(at=now)))
        self.assertEqual((outcome.returncode, outcome.stdout), (0, b""))
        self.assertEqual(outcome.stderr.strip(), b"AGY could not write callback health")
        body, available = agy.AgyQuotaStore(self.source).status(now)
        self.assertTrue(available)
        self.assertEqual(body["state"], "observed")

    def test_publish_failure_is_diagnostic_not_a_confirmation(self):
        now = int(time.time())
        self.capture(encode(fixture(at=now)), now)
        original = file_identity(self.source)
        # A missing executable gives a real relay failure with no network traffic.
        outcome = cli(self.source, "publish", b"", "--host", "fixture-host",
                      "--remote-tool", "/agy.py", "--remote-snapshot", "/agy.json",
                      "--ssh", str(self.source.parent / "absent-ssh"))
        self.assertEqual((outcome.returncode, outcome.stdout, outcome.stderr), (1, b"", b""))
        self.assertEqual(file_identity(self.source), original)
        self.assertEqual(json.loads(self.health.read_bytes()), {"last_callback_epoch": now,
                         "last_valid_epoch": now, "last_changed_epoch": now, "last_result": "relay_error"})


class Version3Tests(unittest.TestCase):
    def request(self, factory, path, auth=TOKEN):
        # Exercise actual HTTP handler routing/encoding without needing network.
        h = object.__new__(factory)
        h.path = path
        h.headers = {"Authorization": "Bearer " + auth} if auth else {}
        h.send_error = Mock()
        h.send_response = Mock()
        h.send_header = Mock()
        h.end_headers = Mock()
        h.wfile = io.BytesIO()
        with patch.object(service.time, "time", return_value=NOW+1):
            h.do_GET()
        if h.send_error.called:
            return int(h.send_error.call_args.args[0]), None
        body = h.wfile.getvalue()
        self.assertIn(unittest.mock.call("Content-Length", str(len(body))), h.send_header.call_args_list)
        self.assertLessEqual(len(body), 8192)
        return int(h.send_response.call_args.args[0]), json.loads(body)

    def test_config_absent_or_under_owner_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg = Path(folder) / "config.json"
            cfg.write_bytes(encode({"device_token": TOKEN}))
            self.assertIsNone(service.load_config(cfg).agy_snapshot_path)
            cfg.write_bytes(encode({"device_token": TOKEN, "agy_snapshot_path": "samples/agy.json"}))
            self.assertEqual(service.load_config(cfg).agy_snapshot_path, cfg.parent.resolve()/"samples"/"agy.json")
            for invalid in ("../agy.json", ".", "", str(cfg.resolve()), 3, "bad\0path"):
                with self.subTest(invalid=invalid):
                    cfg.write_bytes(encode({"device_token": TOKEN, "agy_snapshot_path": invalid}))
                    with self.assertRaises(service.BridgeError):
                        service.load_config(cfg)

    def test_no_data_503_is_json_and_cannot_be_changed_by_http(self):
        handler = service.make_handler(service.SnapshotStore(), TOKEN)
        self.assertEqual(self.request(handler, "/v3/status", None), (401, None))
        self.assertEqual(self.request(handler, "/v3/status?x=1"), (404, None))
        self.assertFalse(hasattr(handler, "do_POST"))
        code, body = self.request(handler, "/v3/status")
        self.assertEqual(code, 503)
        self.assertEqual((body["version"], body["server_epoch"], body["available"]), (3,NOW+1,False))
        self.assertEqual(body["agy"]["state"], "not_seen")

    def test_agy_only_200_cold_codex_unchanged_and_bad_file_isolated(self):
        with tempfile.TemporaryDirectory() as folder:
            filename = Path(folder) / "agy.json"
            agy.save_snapshot(filename, agy.normalize_event(encode(fixture()), NOW), NOW)
            dashboard = DashboardStore(wall_now=lambda: NOW, monotonic_now=lambda: 0)
            handler = service.make_handler(service.SnapshotStore(), TOKEN, dashboard=dashboard,
                                           agy=agy.AgyQuotaStore(filename))
            code, body = self.request(handler, "/v3/status")
            self.assertEqual(code, 200)
            self.assertFalse(body["available"])
            self.assertEqual(body["agy"]["groups"][0]["windows"]["5h"]["remaining_bp"], 9080)
            code, body = self.request(handler, "/v2/status")
            self.assertEqual(code, 503)
            self.assertNotIn("agy", body)
            filename.write_bytes(b"{broken")
            dashboard.save(normalize_quota_dashboard({"rateLimits": {"limitId": "codex"}}, NOW))
            code, body = self.request(handler, "/v3/status")
            self.assertEqual(code, 200)
            self.assertTrue(body["available"])
            self.assertEqual(body["agy"]["state"], "not_seen")

    def test_legacy_ingest_heartbeat_is_fresh_for_v3_and_leaves_v2_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            remote = Path(folder) / "ingest.json"
            local = Path(folder) / "capture.json"
            now = int(time.time())
            old = now - agy.STALE_AFTER_SECONDS - 10
            raw = encode(fixture(at=old))
            agy.capture(argparse.Namespace(source=local, host=None), io.BytesIO(raw), old)
            # Same v1 bytes as an old sender; receiver does not need health metadata.
            legacy = json.loads(local.read_bytes())
            self.assertEqual(set(legacy), {"version", "observed_epoch", "windows"})
            self.assertEqual(legacy["version"], 1)
            self.assertEqual(cli(remote, "ingest", local.read_bytes()).returncode, 0)
            handler = service.make_handler(service.SnapshotStore(), TOKEN, agy=agy.AgyQuotaStore(remote))

            def get(path):
                with service.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
                    server.timeout = 3
                    thread = threading.Thread(target=server.handle_request)
                    thread.start()
                    conn = http.client.HTTPConnection(*server.server_address, timeout=3)
                    try:
                        conn.request("GET", path, headers={"Authorization": "Bearer " + TOKEN})
                        response = conn.getresponse()
                        return response.status, json.load(response)
                    finally:
                        conn.close()
                        thread.join()

            code, before = get("/v3/status")
            self.assertEqual((code, before["agy"]["state"]), (200, "stale"))
            self.assertEqual(before["agy"]["observed_epoch"], old)
            _, v2_before = get("/v2/status")

            # A leading sender clock still projects an epoch old firmware accepts.
            confirmed = now + agy.HEARTBEAT_INTERVAL
            agy.capture(argparse.Namespace(source=local, host=None), io.BytesIO(raw), confirmed)
            self.assertEqual(cli(remote, "ingest", local.read_bytes()).returncode, 0)
            self.assertEqual(json.loads(remote.read_bytes()), dict(legacy, observed_epoch=confirmed))
            code, after = get("/v3/status")
            self.assertEqual((code, after["agy"]["state"]), (200, "observed"))
            self.assertEqual(set(after["agy"]), {"state", "observed_epoch", "upstream_epoch", "groups"})
            self.assertGreater(after["agy"]["observed_epoch"], old)
            self.assertLessEqual(after["agy"]["observed_epoch"], after["server_epoch"])
            self.assertEqual(after["agy"]["groups"], before["agy"]["groups"])
            code, v2_after = get("/v2/status")
            self.assertEqual(code, 503)
            self.assertEqual(v2_after, v2_before)

            unchanged = file_identity(remote)
            too_soon = dict(legacy, observed_epoch=confirmed+1)
            self.assertEqual(cli(remote, "ingest", encode(too_soon)).returncode, 0)
            self.assertEqual(cli(remote, "ingest", encode(legacy)).returncode, 0)
            unknown = {key: agy.UNKNOWN.wire() for key in legacy["windows"]}
            self.assertEqual(cli(remote, "ingest", encode(dict(too_soon, windows=unknown))).returncode, 1)
            self.assertEqual(file_identity(remote), unchanged)


if __name__ == "__main__":
    unittest.main()
