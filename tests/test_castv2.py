import json
import struct
import unittest

from tvcast.cast import castv2 as C
from tvcast.cast import launcher as L

DMR = C.DEFAULT_MEDIA_RECEIVER


class TestWire(unittest.TestCase):
    def test_varint(self):
        self.assertEqual(C.encode_varint(0), b"\x00")
        self.assertEqual(C.encode_varint(127), b"\x7f")
        self.assertEqual(C.encode_varint(300), b"\xac\x02")

    def test_frame_round_trip(self):
        frame = C.encode_message("sender-0", "receiver-0", C.NS_RECEIVER,
                                 {"type": "LAUNCH", "appId": DMR, "title": "Đây là TV"})
        (length,) = struct.unpack(">I", frame[:4])
        self.assertEqual(length, len(frame) - 4)
        msg = C.decode_message(frame[4:])
        self.assertEqual(msg["source"], "sender-0")
        self.assertEqual(msg["destination"], "receiver-0")
        self.assertEqual(msg["namespace"], C.NS_RECEIVER)
        self.assertEqual(msg["payload"], {"type": "LAUNCH", "appId": DMR, "title": "Đây là TV"})

    def test_long_payload_uses_multibyte_length(self):
        frame = C.encode_message("a", "b", "ns", {"x": "y" * 500})
        self.assertEqual(C.decode_message(frame[4:])["payload"]["x"], "y" * 500)

    def test_decode_skips_unknown_fields_and_bad_json(self):
        body = (C.encode_varint(2 << 3 | 2) + C.encode_varint(1) + b"s"
                + C.encode_varint(9 << 3 | 0) + C.encode_varint(5)
                + C.encode_varint(6 << 3 | 2) + C.encode_varint(3) + b"{{{")
        msg = C.decode_message(body)
        self.assertEqual(msg["source"], "s")
        self.assertEqual(msg["payload"], {})


class FakeSock:
    """A byte pipe: what the code sends goes to `sent`, `recv` serves queued frames."""

    def __init__(self, frames=()):
        self.inbox = b"".join(frames)
        self.sent = []
        self.closed = False

    def sendall(self, data):
        self.sent.append(C.decode_message(data[4:]))

    def recv(self, n):
        if not self.inbox:
            raise C.socket.timeout()
        chunk, self.inbox = self.inbox[:n], self.inbox[n:]
        return chunk

    def settimeout(self, t):
        pass

    def close(self):
        self.closed = True


class TestChannel(unittest.TestCase):
    def test_answers_ping_and_returns_next_real_message(self):
        sock = FakeSock([C.encode_message("receiver-0", "sender-0", C.NS_HEARTBEAT, {"type": "PING"}),
                         C.encode_message("receiver-0", "sender-0", C.NS_RECEIVER, {"type": "X"})])
        ch = C.Channel(sock)
        msg = ch.recv(timeout=1)
        self.assertEqual(msg["payload"]["type"], "X")
        self.assertEqual(sock.sent[0]["payload"], {"type": "PONG"})

    def test_recv_returns_none_on_timeout(self):
        self.assertIsNone(C.Channel(FakeSock()).recv(timeout=0.01))

    def test_request_ids_increment_on_request_namespaces(self):
        sock = FakeSock()
        ch = C.Channel(sock)
        ch.send("receiver-0", C.NS_RECEIVER, {"type": "GET_STATUS"})
        ch.send("receiver-0", C.NS_CONNECTION, {"type": "CONNECT"})
        ch.send("t-1", C.NS_MEDIA, {"type": "GET_STATUS"})
        self.assertEqual(sock.sent[0]["payload"]["requestId"], 1)
        self.assertNotIn("requestId", sock.sent[1]["payload"])
        self.assertEqual(sock.sent[2]["payload"]["requestId"], 2)


class FakeTV:
    """Simulates a Cast device running (or launching) the Default Media Receiver."""

    def __init__(self, running=False, player_state="PLAYING", load_result="MEDIA_STATUS"):
        self.running = running
        self.player_state = player_state
        self.load_result = load_result
        self.sent = []
        self.queue = []
        self.closed = 0

    # Channel interface
    def send(self, dst, ns, payload, src="sender-0"):
        self.sent.append((dst, ns, dict(payload)))
        t = payload.get("type")
        if ns == C.NS_RECEIVER and t == "LAUNCH":
            self.running = True
            self.queue.append(self._receiver_status())
        elif ns == C.NS_RECEIVER and t == "GET_STATUS":
            self.queue.append(self._receiver_status())
        elif ns == C.NS_RECEIVER and t == "STOP":
            self.running = False
            self.queue.append(self._receiver_status())
        elif ns == C.NS_MEDIA and t == "LOAD":
            if self.load_result == "MEDIA_STATUS":
                self.queue.append(self._media_status("BUFFERING"))
            else:
                self.queue.append({"namespace": C.NS_MEDIA, "payload": {"type": self.load_result}})
        elif ns == C.NS_MEDIA and t == "GET_STATUS":
            self.queue.append(self._media_status(self.player_state))

    def recv(self, timeout):
        return self.queue.pop(0) if self.queue else None

    def close(self):
        self.closed += 1

    def _receiver_status(self):
        apps = [{"appId": DMR, "sessionId": "sess-1", "transportId": "t-1"}] if self.running else []
        return {"namespace": C.NS_RECEIVER,
                "payload": {"type": "RECEIVER_STATUS", "status": {"applications": apps}}}

    def _media_status(self, state):
        status = [{"mediaSessionId": 1, "playerState": state}] if state else []
        return {"namespace": C.NS_MEDIA, "payload": {"type": "MEDIA_STATUS", "status": status}}

    def types(self):
        return [(dst, p["type"]) for dst, _, p in self.sent]


class TestCastLauncher(unittest.TestCase):
    def make(self, tv):
        return L.CastLauncher("172.16.1.129", connect=lambda host, port: tv, timeout=1)

    def test_play_launches_receiver_and_loads_live_mp4(self):
        tv = FakeTV()
        self.make(tv).play("http://172.16.1.61:8090/screen.mp4", "Mac screen")
        self.assertEqual(tv.types(), [("receiver-0", "CONNECT"), ("receiver-0", "LAUNCH"),
                                      ("t-1", "CONNECT"), ("t-1", "LOAD")])
        load = tv.sent[-1][2]
        self.assertEqual(load["media"]["contentId"], "http://172.16.1.61:8090/screen.mp4")
        self.assertEqual(load["media"]["contentType"], "video/mp4")
        self.assertEqual(load["media"]["streamType"], "LIVE")
        self.assertEqual(load["media"]["metadata"]["title"], "Mac screen")
        self.assertTrue(load["autoplay"])
        self.assertEqual(tv.closed, 1)

    def test_load_failed_raises_with_code(self):
        tv = FakeTV(load_result="LOAD_FAILED")
        with self.assertRaises(L.LauncherError) as cm:
            self.make(tv).play("http://x/screen.mp4")
        self.assertEqual(cm.exception.code, "LOAD_FAILED")
        self.assertEqual(tv.closed, 1)

    def test_unreachable_tv_raises_without_code(self):
        def connect(host, port):
            raise OSError("Host is down")
        launcher = L.CastLauncher("172.16.1.129", connect=connect, timeout=1)
        with self.assertRaises(L.LauncherError) as cm:
            launcher.play("http://x/screen.mp4")
        self.assertIsNone(cm.exception.code)
        self.assertEqual(launcher.state(), "UNKNOWN")

    def test_receiver_that_never_launches_times_out(self):
        class Silent(FakeTV):
            def send(self, dst, ns, payload, src="sender-0"):
                self.sent.append((dst, ns, dict(payload)))
        with self.assertRaises(L.LauncherError):
            self.make(Silent()).play("http://x/screen.mp4")

    def test_state_maps_player_states(self):
        for cast_state, expected in [("PLAYING", "PLAYING"), ("BUFFERING", "TRANSITIONING"),
                                     ("PAUSED", "PAUSED_PLAYBACK"), ("IDLE", "STOPPED"),
                                     (None, "STOPPED")]:
            tv = FakeTV(running=True, player_state=cast_state)
            self.assertEqual(self.make(tv).state(), expected, cast_state)
            self.assertEqual(tv.closed, 1)

    def test_state_is_stopped_when_receiver_not_running(self):
        tv = FakeTV(running=False)
        self.assertEqual(self.make(tv).state(), "STOPPED")
        self.assertNotIn(("t-1", "GET_STATUS"), tv.types())

    def test_stop_closes_the_receiver_app(self):
        tv = FakeTV(running=True)
        self.make(tv).stop()
        stop = [p for _, ns, p in tv.sent if p["type"] == "STOP"]
        self.assertEqual(stop[0]["sessionId"], "sess-1")
        self.assertFalse(tv.running)

    def test_stop_when_nothing_running_is_quiet(self):
        tv = FakeTV(running=False)
        self.make(tv).stop()
        self.assertNotIn("STOP", [p["type"] for _, _, p in tv.sent])

    def test_launcher_declares_container(self):
        self.assertEqual(L.CastLauncher.container, "mp4")
        self.assertEqual(L.DlnaLauncher.container, "mpegts")

    def test_upnp_error_is_a_launcher_error(self):
        self.assertTrue(issubclass(L.UpnpError, L.LauncherError))


if __name__ == "__main__":
    unittest.main()
