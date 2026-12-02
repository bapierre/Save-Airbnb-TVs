"""Find DLNA renderers (SSDP) and Google Cast TVs (mDNS) with the probe's code, and pick
the local IP the TV can reach."""
import socket

from ..probe import mdns, ssdp
from .session import Target


def find_renderers(timeout=4.0):
    found = ssdp.discover(timeout=timeout, targets=[
        "urn:schemas-upnp-org:device:MediaRenderer:1",
        "urn:schemas-upnp-org:service:AVTransport:1"])
    ssdp.describe_all(found)
    targets = []
    for ip, entry in sorted(found.items()):
        ctl = entry.get("avtransport_control")
        if ctl:
            targets.append(Target(ip, entry.get("friendly_name") or "(unnamed renderer)", ctl))
    return targets


CAST_SERVICE = "_googlecast._tcp.local."


def find_cast_devices(timeout=4.0):
    """Cast devices that can show video. Speakers and groups (no display) are skipped."""
    targets = []
    for entry in mdns.browse(timeout=timeout, services=[CAST_SERVICE]).values():
        txt = entry.get("txt") or {}
        addresses = sorted(entry.get("addresses") or ())
        if not addresses:
            continue
        try:
            caps = int(txt.get("ca", "5"))
        except ValueError:
            caps = 5
        if not caps & 1:  # capability bit 0 = video out
            continue
        name = txt.get("fn") or txt.get("md") or "(unnamed Cast device)"
        targets.append(Target(addresses[0], name, "", kind="cast",
                              port=entry.get("port") or 8009))
    return sorted(set(targets), key=lambda t: t.ip)


def local_ip_for(target_ip):
    """The address of the interface that routes to the TV (no packets are sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target_ip, 9))
        return s.getsockname()[0]
    finally:
        s.close()
