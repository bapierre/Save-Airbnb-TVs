import http.client
import io
import threading
import unittest

from tvcast.cast.server import StreamServer, DLNA_HEADERS


class FakeCapture:
    def __init__(self, payload):
        self.buf = io.BytesIO(payload)
        self.stopped = threading.Event()

    def read(self, n):
        return self.buf.read(n)

    def stop(self):
        self.stopped.set()


class TestStreamServer(unittest.TestCase):
    def setUp(self):
        self.captures = []

        def factory():
            cap = FakeCapture(b"\x47" * 188 * 10)
            self.captures.append(cap)
            return cap

        self.server = StreamServer(factory, host="127.0.0.1", port=0)
        self.port = self.server.start()

    def tearDown(self):
        self.server.stop()

    def test_head_returns_dlna_headers_without_body(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("HEAD", self.server.path)
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Content-Type"), "video/mpeg")
        for k, v in DLNA_HEADERS.items():
            self.assertEqual(resp.getheader(k), v)
        self.assertIsNone(resp.getheader("Content-Length"))
        self.assertEqual(self.captures, [])
        self.assertEqual(self.server.requests[-1]["method"], "HEAD")
        self.assertEqual(self.server.requests[-1]["client"], "127.0.0.1")

    def test_get_streams_capture_then_stops_it(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", self.server.path, headers={"Range": "bytes=0-"})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        body = resp.read()
        self.assertEqual(len(body), 188 * 10)
        self.assertTrue(self.captures[0].stopped.wait(5))
        self.assertEqual(self.server.requests[-1]["headers"].get("Range"), "bytes=0-")

    def test_client_disconnect_stops_capture(self):
        class Endless:
            def __init__(self):
                self.stopped = threading.Event()

            def read(self, n):
                return b"\x47" * n

            def stop(self):
                self.stopped.set()

        cap = Endless()
        server = StreamServer(lambda: cap, host="127.0.0.1", port=0)
        port = server.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", server.path)
            resp = conn.getresponse()
            resp.read(1000)
            resp.close()  # the response holds the socket open until it is closed too
            conn.close()
            self.assertTrue(cap.stopped.wait(5))
        finally:
            server.stop()

    def test_unknown_path_is_404(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/nope")
        self.assertEqual(conn.getresponse().status, 404)


    def test_path_carries_a_random_128_bit_token(self):
        token = self.server.token
        self.assertEqual(self.server.path, f"/{token}/screen.ts")
        self.assertGreaterEqual(len(token), 22)  # 16 bytes, URL-safe base64
        self.assertRegex(token, r"^[A-Za-z0-9_-]+$")
        other = StreamServer(lambda: None, host="127.0.0.1")
        self.assertNotEqual(other.token, token)

    def test_guessable_paths_are_404_and_start_no_capture(self):
        for path in ("/screen.ts", "/screen.mp4", f"/{self.server.token}",
                     f"/{self.server.token}x/screen.ts", f"/x{self.server.path}"):
            for method in ("HEAD", "GET"):
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
                conn.request(method, path)
                self.assertEqual(conn.getresponse().status, 404, (method, path))
        self.assertEqual(self.captures, [])

    def test_non_ascii_path_is_404_not_a_crash(self):
        import socket
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall("GET /\u00e9cran.ts HTTP/1.0\r\n\r\n".encode("utf-8"))
            self.assertIn(b" 404 ", s.recv(100))

    def test_query_string_is_ignored(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("HEAD", self.server.path + "?t=1")
        self.assertEqual(conn.getresponse().status, 200)

    def test_default_host_is_loopback_not_all_interfaces(self):
        self.assertEqual(StreamServer(lambda: None).host, "127.0.0.1")


class TestAllowedClients(unittest.TestCase):
    def _get(self, allowed):
        made = []

        def factory():
            made.append(1)
            return FakeCapture(b"x")

        server = StreamServer(factory, host="127.0.0.1", port=0, allowed_clients=allowed)
        port = server.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", server.path)
            return conn.getresponse().status, made
        finally:
            server.stop()

    def test_other_clients_are_refused_without_capturing(self):
        status, made = self._get({"192.168.1.42"})
        self.assertEqual(status, 404)
        self.assertEqual(made, [])

    def test_listed_client_is_served(self):
        status, made = self._get({"127.0.0.1"})
        self.assertEqual(status, 200)
        self.assertEqual(made, [1])


class TestMp4Server(unittest.TestCase):
    def test_path_and_content_type_follow_container(self):
        server = StreamServer(lambda: FakeCapture(b"x" * 100), host="127.0.0.1", port=0,
                              container="mp4")
        port = server.start()
        try:
            self.assertTrue(server.path.endswith("/screen.mp4"))
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", server.path)
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.getheader("Content-Type"), "video/mp4")
            self.assertEqual(resp.read(), b"x" * 100)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", server.path.replace(".mp4", ".ts"))
            self.assertEqual(conn.getresponse().status, 404)
        finally:
            server.stop()


if __name__ == "__main__":
    unittest.main()
