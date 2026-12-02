"""Tell a TV to play a URL. Ships DLNA AVTransport and Google Cast launchers.

A launcher has three methods: play(url, title), stop(), state(), plus a `container`
attribute naming the stream format its TVs decode ("mpegts" or "mp4"). Future transports
(Roku ECP, ADB intents) implement the same.

XML note: responses are parsed with the stdlib ElementTree. They come from a device on
the LAN that we chose to talk to, and expat does not resolve external entities, so the
usual XXE concern does not apply; a hostile renderer could at worst waste our CPU.
"""
import re
import socket
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from . import castv2

SERVICE_NS = "urn:schemas-upnp-org:service:{service}:1"
STATES = {"PLAYING", "STOPPED", "TRANSITIONING", "PAUSED_PLAYBACK", "NO_MEDIA_PRESENT"}


class LauncherError(Exception):
    """The TV refused or could not be reached. `code` is None when it was unreachable."""

    def __init__(self, code, description):
        super().__init__(f"{code}: {description}" if code else description)
        self.code, self.description = code, description


class UpnpError(LauncherError):
    def __init__(self, code, description, http_status=None):
        super().__init__(code, description)
        if code:
            self.args = (f"UPnP error {code}: {description}",)
        self.http_status = http_status


def soap_envelope(service, action, args):
    ns = SERVICE_NS.format(service=service)
    body = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in args.items())
    return ('<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="{ns}">{body}</u:{action}></s:Body></s:Envelope>')


def _local(tag):
    return tag.split("}", 1)[-1]


def parse_soap_response(body):
    """Return the child elements of the first *Response element as {name: text}."""
    out = {}
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return out
    for elem in root.iter():
        if _local(elem.tag).endswith("Response"):
            for child in elem:
                out[_local(child.tag)] = (child.text or "").strip()
            break
    return out


def parse_upnp_fault(body):
    code = re.search(r"<errorCode>(\d+)</errorCode>", body)
    desc = re.search(r"<errorDescription>(.*?)</errorDescription>", body, re.S)
    return (int(code.group(1)) if code else None,
            desc.group(1).strip() if desc else body[:200])


def didl_lite(url, title, mime="video/mpeg"):
    """Metadata for SetAVTransportURI. Some renderers refuse to play without it."""
    return ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" '
            'xmlns:dlna="urn:schemas-dlna-org:metadata-1-0/">'
            f'<item id="0" parentID="-1" restricted="1"><dc:title>{escape(title)}</dc:title>'
            '<upnp:class>object.item.videoItem</upnp:class>'
            f'<res protocolInfo="http-get:*:{mime}:DLNA.ORG_OP=00;DLNA.ORG_CI=0;'
            'DLNA.ORG_FLAGS=01700000000000000000000000000000">'
            f'{escape(url)}</res></item></DIDL-Lite>')


class SoapClient:
    def __init__(self, control_url, opener=urllib.request.urlopen, timeout=10):
        self.control_url, self.opener, self.timeout = control_url, opener, timeout

    def call(self, service, action, args):
        ns = SERVICE_NS.format(service=service)
        req = urllib.request.Request(
            self.control_url, data=soap_envelope(service, action, args).encode("utf-8"),
            method="POST",
            headers={"Content-Type": 'text/xml; charset="utf-8"',
                     "SOAPAction": f'"{ns}#{action}"'})
        try:
            with self.opener(req, timeout=self.timeout) as resp:
                return parse_soap_response(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            code, desc = parse_upnp_fault(body)
            raise UpnpError(code, desc, http_status=e.code) from None
        except (urllib.error.URLError, OSError) as e:
            raise UpnpError(None, f"cannot reach {self.control_url}: {e}") from None


class DlnaLauncher:
    name = "dlna"
    container = "mpegts"

    def __init__(self, control_url, client=None):
        self.control_url = control_url
        self.client = client or SoapClient(control_url)

    def _avt(self, action, **args):
        return self.client.call("AVTransport", action, {"InstanceID": 0, **args})

    def play(self, url, title="Mac screen"):
        try:
            self._avt("Stop")
        except UpnpError as e:
            if e.code is None:
                raise  # unreachable, no point continuing
            # Some renderers fault on Stop when idle; that is fine.
        self._avt("SetAVTransportURI", CurrentURI=url, CurrentURIMetaData=didl_lite(url, title))
        self._avt("Play", Speed="1")

    def stop(self):
        self._avt("Stop")

    def nudge(self):
        """Re-issue Play on an already-playing renderer: a control command with no visible
        effect that some TVs count as activity, holding off their screensaver."""
        self._avt("Play", Speed="1")

    def state(self):
        try:
            s = self._avt("GetTransportInfo").get("CurrentTransportState", "UNKNOWN")
        except UpnpError:
            return "UNKNOWN"
        return s if s in STATES else "UNKNOWN"

    def position(self):
        try:
            return self._avt("GetPositionInfo").get("RelTime", "?")
        except UpnpError:
            return "?"


CAST_STATES = {"PLAYING": "PLAYING", "BUFFERING": "TRANSITIONING", "LOADING": "TRANSITIONING",
               "PAUSED": "PAUSED_PLAYBACK", "IDLE": "STOPPED"}


class CastLauncher:
    """Google Cast: launch the Default Media Receiver and LOAD our URL as a LIVE stream.

    Each call opens a fresh TLS connection and closes it again. The receiver keeps
    playing after we hang up, so nothing has to keep a socket alive between polls.
    """

    name = "cast"
    container = "mp4"

    def __init__(self, host, port=castv2.CAST_PORT, connect=None, timeout=15.0):
        self.host, self.port, self.timeout = host, port, timeout
        self._connect = connect or (lambda h, p: castv2.connect(h, p))
        self.control_url = f"cast://{host}:{port}"

    def _open(self):
        try:
            ch = self._connect(self.host, self.port)
        except OSError as e:
            raise LauncherError(None, f"cannot reach Cast device {self.host}:{self.port}: {e}")
        ch.send("receiver-0", castv2.NS_CONNECTION, {"type": "CONNECT"})
        return ch

    def _await(self, ch, want, what):
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            msg = ch.recv(max(0.0, remaining)) if remaining > 0 else None
            if msg is None:
                raise LauncherError("TIMEOUT", f"no {what} from the TV within {self.timeout:.0f} s")
            result = want(msg)
            if result is not None:
                return result

    @staticmethod
    def _media_app(msg):
        """The Default Media Receiver entry in a RECEIVER_STATUS, or False if absent."""
        p = msg["payload"]
        if p.get("type") != "RECEIVER_STATUS":
            return None
        for app in p.get("status", {}).get("applications", []) or []:
            if app.get("appId") == castv2.DEFAULT_MEDIA_RECEIVER and app.get("transportId"):
                return app
        return False

    def _call(self, fn):
        ch = self._open()
        try:
            return fn(ch)
        except (OSError, ConnectionError, socket.timeout) as e:
            raise LauncherError(None, f"lost the Cast connection to {self.host}: {e}")
        finally:
            ch.close()

    def play(self, url, title="Mac screen"):
        mime = "video/mp4" if self.container == "mp4" else "video/mp2t"

        def run(ch):
            ch.send("receiver-0", castv2.NS_RECEIVER,
                    {"type": "LAUNCH", "appId": castv2.DEFAULT_MEDIA_RECEIVER})
            app = self._await(ch, lambda m: self._media_app(m) or None, "receiver launch")
            transport = app["transportId"]
            ch.send(transport, castv2.NS_CONNECTION, {"type": "CONNECT"})
            ch.send(transport, castv2.NS_MEDIA, {
                "type": "LOAD", "autoplay": True, "currentTime": 0,
                "media": {"contentId": url, "contentType": mime, "streamType": "LIVE",
                          "metadata": {"metadataType": 0, "title": title}}})

            def loaded(m):
                if m["namespace"] != castv2.NS_MEDIA:
                    return None
                t = m["payload"].get("type")
                if t == "MEDIA_STATUS":
                    return True
                if t in ("LOAD_FAILED", "LOAD_CANCELLED", "INVALID_REQUEST"):
                    raise LauncherError(t, f"the TV's media receiver rejected {url}")
                return None
            self._await(ch, loaded, "media status after LOAD")
        self._call(run)

    def stop(self):
        def run(ch):
            ch.send("receiver-0", castv2.NS_RECEIVER, {"type": "GET_STATUS"})
            app = self._await(ch, self._media_app, "receiver status")
            if app:
                ch.send("receiver-0", castv2.NS_RECEIVER,
                        {"type": "STOP", "sessionId": app.get("sessionId")})
        self._call(run)

    def state(self):
        def run(ch):
            ch.send("receiver-0", castv2.NS_RECEIVER, {"type": "GET_STATUS"})
            app = self._await(ch, self._media_app, "receiver status")
            if not app:
                return "STOPPED"
            transport = app["transportId"]
            ch.send(transport, castv2.NS_CONNECTION, {"type": "CONNECT"})
            ch.send(transport, castv2.NS_MEDIA, {"type": "GET_STATUS"})

            def status(m):
                if m["namespace"] == castv2.NS_MEDIA and m["payload"].get("type") == "MEDIA_STATUS":
                    return m["payload"].get("status") or []
                return None
            entries = self._await(ch, status, "media status")
            if not entries:
                return "STOPPED"
            return CAST_STATES.get(entries[0].get("playerState"), "UNKNOWN")
        try:
            return self._call(run)
        except LauncherError:
            return "UNKNOWN"

    def nudge(self):
        """Cast receivers do not screensave while playing; nothing to do."""
