"""Offline AGY source, relay boundary, and /v3 compatibility tests."""
import argparse
import datetime as dt
import io
import json
from pathlib import Path
import sys
import tempfile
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


def fixture(fraction=0.90801615, *, remaining=None):
    return {"observed_epoch": NOW,
            "session_id": "sensitive-must-not-transfer",
            "quota": {"gemini-5h": {"remaining_fraction": fraction, "reset_time": iso(NOW+695),
                                    "reset_in_seconds": 695 if remaining is None else remaining},
                      "gemini-weekly": {"remaining_fraction": 0, "reset_time": iso(NOW+569495)},
                      "3p-5h": {"remaining_fraction": 1, "reset_time": iso(0)},
                      "3p-weekly": {"remaining_amount": 5000, "reset_time": iso(NOW+500)},
                      "unknown-model": {"remaining_fraction": 1, "reset_time": iso(NOW+500)}}}


def encode(obj):
    return json.dumps(obj).encode("ascii")


class AgySnapshotTests(unittest.TestCase):
    def test_observed_fixture_preserves_zero_and_drops_raw_data(self):
        snap = agy.normalize_event(encode(fixture()), NOW)
        self.assertEqual([w.remaining_bp for w in snap.windows], [9080, 0, None, None])
        self.assertEqual([w.state for w in snap.windows], ["known", "known", "unknown", "unknown"])
        encoded = snap.encode()
        for token in (b"remaining_fraction", b"remaining_amount", b"reset_in_seconds", b"sensitive", b"unknown-model"):
            self.assertNotIn(token, encoded)
        self.assertEqual(agy.decode_snapshot(encoded, NOW), snap)

    def test_unusable_fraction_epoch_and_disabled(self):
        for value in (True, -1, 2, "0.8", None, float("nan")):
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
            self.assertTrue(agy.save_snapshot(path, first, NOW))
            self.assertFalse(agy.save_snapshot(path, same, NOW+2))
            self.assertEqual(agy.read_snapshot(path, NOW+2).observed_epoch, NOW)
            self.assertTrue(agy.save_snapshot(path, newer, NOW+3))
            self.assertFalse(agy.save_snapshot(path, first, NOW+3))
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
                next_snap = agy.normalize_event(encode(fixture(0.8)), NOW+601)
                agy.save_snapshot(args.source, next_snap, NOW+601)
                self.assertTrue(agy.schedule_relay(args, NOW+601))
                self.assertEqual(launch.call_count, 3)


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


if __name__ == "__main__":
    unittest.main()
