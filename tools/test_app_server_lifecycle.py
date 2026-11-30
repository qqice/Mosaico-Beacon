"""Local real pipes with a fake Codex app-server; no credentials/network."""
import errno
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from stopwatch_bridge import AppServerClient, BridgeError


HELPER = r"""
import json, sys
mode = sys.argv[1]
for line in sys.stdin:
    msg = json.loads(line)
    if 'id' not in msg:
        continue
    if mode == 'timeout':
        continue
    reply = {'id': msg['id']}
    if mode == 'reject':
        reply['error'] = {'code': -32000}
    else:
        reply['result'] = {'ready': True}
    print(json.dumps(reply), flush=True)
"""


class AppServerLifecycleTests(unittest.TestCase):
    def run_fake(self, mode, action):
        children = []
        popen = subprocess.Popen

        def launch(argv, **kwargs):
            self.assertEqual(argv[1:], ["app-server", "--stdio"])
            process = popen([sys.executable, "-u", "-c", HELPER, mode], **kwargs)
            children.append(process)
            return process

        with patch("stopwatch_bridge.subprocess.Popen", side_effect=launch):
            action()
        self.assertTrue(children)
        # Hold references to every Popen: GC must not be needed to close pipes.
        for process in children:
            self.assertTrue(process.stdin.closed)
            self.assertTrue(process.stdout.closed)
            self.assertIsNotNone(process.poll())

    def test_repeated_reconnect_releases_both_pipes(self):
        def cycles():
            for _ in range(10):
                client = AppServerClient(Path("fixture"))
                client.start()
                self.assertEqual(client._request("sample"), {"ready": True})
                reader = client._reader
                client.close()
                client.close()
                self.assertFalse(reader.is_alive())
                self.assertIsNone(client._process)

        self.run_fake("success", cycles)

    def test_failed_initialize_releases_child_before_caller_close(self):
        for mode, text in (("reject", "rejected initialize"), ("timeout", "timed out")):
            with self.subTest(mode=mode):
                client = AppServerClient(Path("fixture"), timeout=1)

                def fail_start():
                    with self.assertRaisesRegex(BridgeError, text):
                        client.start()
                    self.assertIsNone(client._process)

                self.run_fake(mode, fail_start)

    def test_spawn_error_reports_numeric_errno_without_source_text(self):
        client = AppServerClient(Path("fixture"))
        with patch("stopwatch_bridge.subprocess.Popen",
                   side_effect=OSError(errno.EMFILE, "private error")):
            with self.assertRaisesRegex(BridgeError, r"app-server \(errno=24\)$"):
                client.start()
        client.close()


if __name__ == "__main__":
    unittest.main()
