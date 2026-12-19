"""HTTP server that streams live MPEG-TS (DLNA) or fragmented MP4 (Cast) to a TV.

What the real TV (Android stagefright) taught us: it sends HEAD first, then a ranged
GET. It is happy with HTTP/1.0 framing, no Content-Length, no Range support, as long
as the DLNA transfer headers are present.
"""
import http.server
import secrets
import socketserver
import threading

from .ffmpeg import CONTAINERS

DLNA_HEADERS = {
    "transferMode.dlna.org": "Streaming",
    "contentFeatures.dlna.org": ("DLNA.ORG_OP=00;DLNA.ORG_CI=0;"
                                 "DLNA.ORG_FLAGS=01700000000000000000000000000000"),
    "Accept-Ranges": "none",
}
CHUNK = 188 * 64


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):  # keep stderr for our own log
        pass

    def _record(self):
        rec = {"method": self.command, "path": self.path, "client": self.client_address[0],
               "headers": dict(self.headers.items())}
        self.server.requests.append(rec)
        if self.server.log:
            self.server.log(f"{self.client_address[0]} {self.command} {self.path} "
                            f"UA={self.headers.get('User-Agent', '-')}")

    def _send_headers(self):
        self.send_response(200)
        self.send_header("Content-Type", self.server.content_type)
        for k, v in DLNA_HEADERS.items():
            self.send_header(k, v)
        self.send_header("Connection", "close")
        self.end_headers()

    def _wanted(self):
        allowed = self.server.allowed_clients
        if allowed and self.client_address[0] not in allowed:
            if self.server.log:
                self.server.log(f"refused {self.client_address[0]}: not the TV")
            return False
        got = self.path.split("?")[0].encode("utf-8", "replace")
        return secrets.compare_digest(got, self.server.path.encode("ascii"))

    def do_HEAD(self):
        self._record()
        if not self._wanted():
            self.send_error(404)
            return
        self._send_headers()

    def do_GET(self):
        self._record()
        if not self._wanted():
            self.send_error(404)
            return
        self._send_headers()
        capture = self.server.capture_factory()
        sent = 0
        try:
            while True:
                chunk = capture.read(CHUNK)
                if not chunk:
                    break
                self.wfile.write(chunk)
                sent += len(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            capture.stop()
            if self.server.log:
                self.server.log(f"{self.client_address[0]} disconnected after {sent} bytes")


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class StreamServer:
    """Serves the live screen at /<token>/screen.<ext> and 404s everything else.

    The token is 128 random bits per server, so a neighbour on the same Wi-Fi cannot
    guess the URL. Bind `host` to the interface that reaches the TV (not 0.0.0.0), and
    pass `allowed_clients={tv_ip}` to refuse every other address.
    """

    def __init__(self, capture_factory, host="127.0.0.1", port=0, log=None, container="mpegts",
                 token=None, allowed_clients=None):
        self.capture_factory = capture_factory
        self.token = token or secrets.token_urlsafe(16)
        self.path = f"/{self.token}/screen." + CONTAINERS[container]["ext"]
        self.content_type = CONTAINERS[container]["mime"]
        self.host, self.port, self.log = host, port, log
        self.allowed_clients = frozenset(allowed_clients or ())
        self.requests = []
        self._srv = None
        self._thread = None

    def start(self):
        self._srv = _Server((self.host, self.port), _Handler)
        self._srv.capture_factory = self.capture_factory
        self._srv.requests = self.requests
        self._srv.log = self.log
        self._srv.path = self.path
        self._srv.content_type = self.content_type
        self._srv.allowed_clients = self.allowed_clients
        self.port = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()
        return self.port

    def stop(self):
        if self._srv:
            self._srv.shutdown()
            self._srv.server_close()
            self._srv = None
