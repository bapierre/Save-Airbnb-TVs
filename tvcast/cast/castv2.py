"""Just enough of the Google Cast v2 wire protocol to launch a receiver and load a URL.

Cast devices listen on TLS port 8009. Each message is a 4-byte big-endian length followed
by a `CastMessage` protobuf with six fields; the payload we use is always a JSON string.
Encoding those six fields by hand keeps tvcast stdlib-only.

    1 protocol_version  enum   (0 = CASTV2_1_0)
    2 source_id         string
    3 destination_id    string
    4 namespace         string
    5 payload_type      enum   (0 = STRING)
    6 payload_utf8      string

TLS note: every Cast device presents a self-signed device certificate, so there is no CA
chain to verify against; every LAN Cast sender skips verification. We only send control
messages (a URL on our own LAN) over this socket, never secrets.
"""
import json
import socket
import ssl
import struct
import time

NS_CONNECTION = "urn:x-cast:com.google.cast.tp.connection"
NS_HEARTBEAT = "urn:x-cast:com.google.cast.tp.heartbeat"
NS_RECEIVER = "urn:x-cast:com.google.cast.receiver"
NS_MEDIA = "urn:x-cast:com.google.cast.media"

# Google's stock web receiver: plays a URL in a Chrome <video> element. On the TCL C06
# (CrKey 1.56, Chrome 92) it plays live fragmented MP4 but refuses raw MPEG-TS.
DEFAULT_MEDIA_RECEIVER = "CC1AD845"
CAST_PORT = 8009

_REQUEST_NAMESPACES = (NS_RECEIVER, NS_MEDIA)


def encode_varint(n):
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _string_field(num, text):
    data = text.encode("utf-8")
    return encode_varint(num << 3 | 2) + encode_varint(len(data)) + data


def encode_message(source, destination, namespace, payload):
    body = (encode_varint(1 << 3) + encode_varint(0)
            + _string_field(2, source) + _string_field(3, destination)
            + _string_field(4, namespace)
            + encode_varint(5 << 3) + encode_varint(0)
            + _string_field(6, json.dumps(payload, ensure_ascii=False)))
    return struct.pack(">I", len(body)) + body


def _read_varint(buf, i):
    value = shift = 0
    while True:
        byte = buf[i]
        i += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return value, i


def decode_message(body):
    """Parse a CastMessage body (without the length prefix)."""
    fields = {}
    i = 0
    while i < len(body):
        key, i = _read_varint(body, i)
        num, wire_type = key >> 3, key & 7
        if wire_type == 0:
            fields[num], i = _read_varint(body, i)
        elif wire_type == 2:
            length, i = _read_varint(body, i)
            fields[num] = body[i:i + length]
            i += length
        else:  # fixed32/fixed64: not used by CastMessage, skip to stay robust
            i += 4 if wire_type == 5 else 8

    def text(num):
        value = fields.get(num, b"")
        return value.decode("utf-8", "replace") if isinstance(value, bytes) else ""

    try:
        payload = json.loads(text(6) or "{}")
    except ValueError:
        payload = {}
    return {"source": text(2), "destination": text(3), "namespace": text(4),
            "payload": payload if isinstance(payload, dict) else {}}


class Channel:
    """A Cast connection over any socket-like object. Answers heartbeats by itself."""

    def __init__(self, sock):
        self.sock = sock
        self.request_id = 0
        self._buf = b""

    def send(self, destination, namespace, payload, source="sender-0"):
        payload = dict(payload)
        if namespace in _REQUEST_NAMESPACES and "requestId" not in payload:
            self.request_id += 1
            payload["requestId"] = self.request_id
        self.sock.sendall(encode_message(source, destination, namespace, payload))

    def recv(self, timeout):
        """Next non-heartbeat message, or None if nothing arrives within `timeout` seconds."""
        deadline = time.monotonic() + timeout
        while True:
            msg = self._next_frame(deadline)
            if msg is None:
                return None
            if msg["namespace"] == NS_HEARTBEAT:
                if msg["payload"].get("type") == "PING":
                    self.send(msg["source"], NS_HEARTBEAT, {"type": "PONG"},
                              source=msg["destination"] or "sender-0")
                continue
            return msg

    def _next_frame(self, deadline):
        while True:
            if len(self._buf) >= 4:
                (length,) = struct.unpack(">I", self._buf[:4])
                if len(self._buf) >= 4 + length:
                    body, self._buf = self._buf[4:4 + length], self._buf[4 + length:]
                    return decode_message(body)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            self.sock.settimeout(remaining)
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                return None
            if not chunk:
                raise ConnectionError("Cast device closed the connection")
            self._buf += chunk

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def connect(host, port=CAST_PORT, timeout=5.0):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # self-signed device certificate; see module docstring
    raw = socket.create_connection((host, port), timeout=timeout)
    try:
        return Channel(ctx.wrap_socket(raw))
    except (OSError, ssl.SSLError):
        raw.close()
        raise
