"""Exercise the firmware HTTP stream and chunk retry loop against real localhost TCP."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest

import quota_service
from ota_release import ImmutableReleaseStore, METADATA

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "ota-test-token-0123456789"
MANIFEST = "/v1/ota/manifest"

# The SDK shims only adapt timers, allocation and the MicroLink TCP API to
# the host. Requests, response framing, EOF and socket lifetime are real.
NATIVE = r'''
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cassert>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <strings.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <unistd.h>
#define private public
#include "tailscale_transport.h"
#undef private

struct microlink_s {};
struct microlink_tcp_socket { int fd; };
static unsigned liveSockets, connects, closes, retries;
using portMUX_TYPE = int;
static portMUX_TYPE fetchDiagnosticsMux;
#define portENTER_CRITICAL(p) ((void)(p))
#define portEXIT_CRITICAL(p) ((void)(p))
#define pdMS_TO_TICKS(ms) (ms)
constexpr int ESP_OK = 0, MALLOC_CAP_SPIRAM = 1;
static int64_t esp_timer_get_time() {
    using namespace std::chrono;
    return duration_cast<microseconds>(steady_clock::now().time_since_epoch()).count();
}
static void vTaskDelay(unsigned ms) { assert(ms == (300U << retries++)); }
static bool microlink_is_connected(microlink_s*) { return true; }
static void* heap_caps_calloc(size_t count, size_t size, int) { return std::calloc(count, size); }
namespace MosaicoOta { bool downloadActive() { return true; } }

static microlink_tcp_socket_t* microlink_tcp_connect(microlink_s*, uint32_t, uint16_t port, unsigned) {
    assert(liveSockets == 0);
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    assert(fd >= 0);
    sockaddr_in dest{};
    dest.sin_family = AF_INET;
    dest.sin_port = htons(port);
    dest.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    assert(connect(fd, reinterpret_cast<sockaddr*>(&dest), sizeof(dest)) == 0);
    ++liveSockets;
    ++connects;
    return new microlink_tcp_socket{fd};
}
static int microlink_tcp_send(microlink_tcp_socket_t* s, const char* data, size_t len) {
    while (len) {
        const auto n = send(s->fd, data, len, 0);
        if (n <= 0) return -1;
        data += n;
        len -= n;
    }
    return ESP_OK;
}
static int microlink_tcp_recv(microlink_tcp_socket_t* s, char* body, size_t size, unsigned timeoutMs) {
    timeval timeout{static_cast<long>(timeoutMs / 1000), 0};
    assert(setsockopt(s->fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) == 0);
    const auto n = recv(s->fd, body, size, 0);
    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return 0;
    return n > 0 ? static_cast<int>(n) : -1; // MicroLink reports EOF and hard read errors as -1.
}
static void microlink_tcp_close(microlink_tcp_socket_t* s) {
    assert(liveSockets == 1);
    --liveSockets;
    ++closes;
    close(s->fd);
    delete s;
}
'''

DRIVER = r'''
int main(int argc, char** argv) {
    assert(argc >= 5);
    signal(SIGPIPE, SIG_IGN);
    TailnetQuota transport;
    microlink_s client;
    transport._client = &client;
    std::strcpy(transport._host, "127.0.0.1");
    transport._port = std::atoi(argv[1]);
    auto requestJson = [&](const char* path, char* body, size_t cap, int& used, int* status,
                           TailnetQuota::OtaConnection* connection) {
        const bool ok = transport.fetch(argv[2], body, cap, used, path, status, connection);
        if (!ok) assert(liveSockets == 0 && used == 0);
        return ok;
    };
    {
        TailnetQuota::OtaConnection connection;
        constexpr size_t BodyCapacity = 8192;
        char body[BodyCapacity];
        int used = 0;
        if (!requestJson(argv[4], body, BodyCapacity, used, nullptr, &connection)) return 1;
        std::puts(body);
        const int64_t deadline = esp_timer_get_time() + 10000000;
        RETRY_LOOP
        for (int i = 5; i < argc; ++i) {
            const bool ok = fetchChunk(argv[i]);
            if (!ok) {
                assert(argv[3][0] == '1' && retries == 2 && i == argc - 1);
                break;
            }
            assert(argv[3][0] == '0');
            std::puts(body);
        }
    }
    assert(liveSockets == 0 && connects == closes);
    std::printf("%u %u\n", connects, retries);
}
'''


@unittest.skipUnless(os.name == "posix", "requires POSIX sockets for the native MicroLink adapter")
class OtaHttpKeepAliveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        directory = Path(temp.name)
        (directory / "wireguardif_rx_stats.h").write_text("struct wireguardif_rx_stats_t;\n")
        (directory / "microlink.h").write_text(
            "struct microlink_tcp_connect_diag_t;\n"
            "using microlink_tcp_socket_t = struct microlink_tcp_socket;\n")
        transport = (ROOT / "main/host/tailscale_transport.cpp").read_text()
        transport = transport[transport.index("TailnetQuota::FetchDiagnostics TailnetQuota::fetchDiagnostics("):]
        network = (ROOT / "main/host/network_quota.cpp").read_text()
        retry = network[network.index("    const auto fetchChunk = "):].split("\n    };", 1)[0] + "\n    };"
        source = directory / "client.cpp"
        source.write_text(NATIVE + transport + DRIVER.replace("RETRY_LOOP", retry))
        cls.client = directory / "client"
        compiler = shutil.which("c++")
        if not compiler:
            raise unittest.SkipTest("native POSIX C++ compiler required for the real socket harness")
        subprocess.run([compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                        "-I", str(directory), "-I", str(ROOT / "main/host"),
                        str(source), "-o", str(cls.client)], check=True)

    def run_download(self, fault=None):
        with tempfile.TemporaryDirectory() as directory:
            release = Path(directory)
            image = bytes(range(256)) * 34
            sha = hashlib.sha256(image).hexdigest()
            manifest = dict(METADATA, size=len(image), sha256=sha,
                            signature=base64.b64encode(bytes.fromhex("3006020101020101")).decode())
            (release / "firmware.bin").write_bytes(image)
            (release / "manifest.json").write_text(json.dumps(manifest))
            store = ImmutableReleaseStore(release)
            paths = [MANIFEST] + [f"/v1/ota/chunk?sha256={sha}&offset={n}" for n in range(0, len(image), 4096)]
            seen = []
            handler = quota_service.make_handler(quota_service.SnapshotStore(), TOKEN, release_store=store)
            request_headers = []

            class Handler(handler):
                def do_GET(self):
                    seen.append((self.client_address, self.path))
                    request_headers.append(self.headers.get("Connection"))
                    if self.path == paths[2] and (fault == "exhaust" or
                            (fault == "truncated" and sum(p == self.path for _, p in seen) == 1)):
                        payload = store.response(self.path)
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(payload)))
                        self.end_headers()
                        self.wfile.write(payload[:len(payload) // 2])
                        self.close_connection = True
                    else:
                        super().do_GET()
                        if fault == "silent" and self.path == paths[1]:
                            self.close_connection = True

                def end_headers(self):
                    if fault == "close" and self.path == paths[1]:
                        self.send_header("Connection", "keep-alive, ClOsE")
                        self.close_connection = True
                    super().end_headers()

            with quota_service.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
                thread.start()
                try:
                    fail = fault == "exhaust"
                    # Exhaustion only needs a manifest and the block that will always fail.
                    args = [paths[0], paths[2]] if fail else paths
                    result = subprocess.run([str(self.client), str(server.server_port), TOKEN, str(int(fail)), *args],
                                            capture_output=True, text=True, timeout=20, check=True)
                finally:
                    server.shutdown()
                    thread.join()

            self.assertEqual(request_headers, ["keep-alive"] * len(seen))
            replies = result.stdout.splitlines()
            connects, retries = map(int, replies.pop().split())
            self.assertEqual(json.loads(replies.pop(0)), manifest)
            if not fail:
                chunks = [json.loads(reply) for reply in replies]
                self.assertEqual([c["offset"] for c in chunks], [0, 4096, 8192])
                self.assertEqual(b"".join(base64.b64decode(c["data"], validate=True) for c in chunks), image)
            by_connection = {}
            for peer, path in seen:
                by_connection.setdefault(peer, []).append(paths.index(path))
            self.assertEqual(connects, len(by_connection))
            return list(by_connection.values()), retries

    def test_reuses_one_tcp_connection_for_manifest_and_three_chunks(self):
        self.assertEqual(self.run_download(), ([[0, 1, 2, 3]], 0))

    def test_honors_connection_close_without_a_failed_attempt(self):
        self.assertEqual(self.run_download("close"), ([[0, 1], [2, 3]], 0))

    def test_unannounced_close_retries_the_current_chunk_on_a_new_socket(self):
        self.assertEqual(self.run_download("silent"), ([[0, 1], [2, 3]], 1))

    def test_truncated_chunk_retries_the_identical_offset(self):
        self.assertEqual(self.run_download("truncated"), ([[0, 1, 2], [2, 3]], 1))

    def test_repeated_eof_stops_after_three_attempts(self):
        self.assertEqual(self.run_download("exhaust"), ([[0, 2], [2], [2]], 2))


if __name__ == "__main__":
    unittest.main()
