"""tvcast: mirror this Mac's screen to a TV on the LAN."""
import argparse
import signal
import sys
import threading

from . import capture, discovery, ffmpeg as ff, macaudio, sckcap
from .launcher import CastLauncher, DlnaLauncher
from .server import StreamServer
from .session import SelectionError, Session, merge_targets, select_target

QUALITY = {"720p": (1280, 720), "1080p": (1920, 1080)}


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def find_targets(timeout, via):
    """DLNA (SSDP) and Cast (mDNS) discovery, run side by side so they share the wait."""
    results = {"dlna": [], "cast": []}
    jobs = {"dlna": lambda: discovery.find_renderers(timeout),
            "cast": lambda: discovery.find_cast_devices(timeout)}

    def run(kind):
        try:
            results[kind] = jobs[kind]()
        except OSError as e:
            log(f"  {kind} discovery failed: {e}")

    threads = [threading.Thread(target=run, args=(k,), daemon=True)
               for k in jobs if via in ("auto", k)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout + 10)
    return merge_targets(results["dlna"], results["cast"], via)


def make_launcher(target):
    if target.kind == "cast":
        return CastLauncher(target.ip, target.port or 8009)
    return DlnaLauncher(target.control_url)


def choose_audio(args, devices):
    """Return (audio_index_or_None, description) for the avfoundation path."""
    if args.audio == "none":
        return None, "video only (--audio none)"
    if args.audio == "auto":
        idx = ff.find_audio_device(devices, "blackhole")
        if idx is not None:
            return idx, f"audio from BlackHole device {idx}"
        return None, ("video only: the ScreenCaptureKit helper is unavailable and no BlackHole "
                      "device exists. Run `xcode-select --install` for the helper, or install "
                      "BlackHole (`brew install blackhole-2ch`), or use --audio NAME")
    idx = ff.find_audio_device(devices, args.audio)
    if idx is None:
        names = ", ".join(n for _, n in devices["audio"]) or "none"
        raise SystemExit(f"no audio device matching '{args.audio}'. Available: {names}")
    return idx, f"audio device {idx} ({args.audio})"


def main(argv=None):
    p = argparse.ArgumentParser(prog="tvcast", description=__doc__)
    p.add_argument("--to", metavar="IP", help="TV address (skip auto-pick)")
    p.add_argument("--via", choices=["auto", "dlna", "cast"], default="auto",
                   help="how to reach the TV (default auto: DLNA if it speaks it, else Google Cast)")
    p.add_argument("--audio", default="auto",
                   help="auto | sck | none | substring of an audio device name (default auto: "
                        "the ScreenCaptureKit helper, else BlackHole, else video only)")
    p.add_argument("--quality", choices=sorted(QUALITY), default="720p")
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--bitrate", default="3M",
                   help="video bitrate, also the burst cap (default 3M; try 2M on busy Wi-Fi)")
    p.add_argument("--port", type=int, default=8090)
    p.add_argument("--timeout", type=float, default=4.0, help="discovery seconds (SSDP and mDNS)")
    p.add_argument("--nudge", nargs="?", type=int, const=240, default=0, metavar="SECONDS",
                   help="experimental: every SECONDS (default 240) send a harmless DLNA command "
                        "to try to keep the TV awake. Prefer turning off the TV's screensaver.")
    p.add_argument("--keep-mac-audio", action="store_true",
                   help="do not mute the Mac's speakers while the TV plays the sound")
    p.add_argument("--list-devices", action="store_true", help="show capture devices and exit")
    args = p.parse_args(argv)

    ffmpeg = ff.find_ffmpeg()
    if not ffmpeg:
        log(ff.INSTALL_HINT)
        return 2
    devices = ff.list_devices(ffmpeg)
    if args.list_devices:
        for kind in ("video", "audio"):
            print(f"{kind}:")
            for idx, name in devices[kind]:
                print(f"  [{idx}] {name}")
        return 0
    screen = ff.screen_index(devices)
    if screen is None:
        log("ffmpeg lists no 'Capture screen' device. Grant Screen Recording permission to your "
            "terminal in System Settings > Privacy & Security, then retry.")
        return 2

    log(f"→ looking for TVs ({args.timeout:.0f}s)…")
    try:
        target = select_target(find_targets(args.timeout, args.via), args.to)
    except SelectionError as e:
        log(str(e))
        return 1
    launcher = make_launcher(target)
    log(f"→ target: {target.name} at {target.ip} via {launcher.name}")

    w, h = QUALITY[args.quality]
    spec = ff.VideoSpec(width=w, height=h, fps=args.fps, bitrate=args.bitrate,
                        container=launcher.container)
    factory = None
    streaming_audio = False
    if args.audio in ("auto", "sck"):
        helper = sckcap.ensure_helper(log)
        if helper:
            size = sckcap.fit_size(*sckcap.display_size(), w, h)
            factory = capture.make_sck_factory(ffmpeg, helper, spec, size)
            streaming_audio = True
        elif args.audio == "sck":
            log("the ScreenCaptureKit helper could not be built; see the messages above")
            return 2
    if factory is None:
        audio_idx, audio_desc = choose_audio(args, devices)
        log(f"→ {audio_desc}")
        factory = capture.make_avfoundation_factory(ffmpeg, screen, audio_idx, spec)
        streaming_audio = audio_idx is not None
    log(f"→ capture: {factory.description}")

    local_ip = discovery.local_ip_for(target.ip)
    # Listen only on the interface that reaches the TV, only for the TV, at a secret path.
    server = StreamServer(factory, host=local_ip, port=args.port,
                          log=lambda m: log(f"  http: {m}"), container=spec.container,
                          allowed_clients={target.ip})
    try:
        port = server.start()
    except OSError as e:
        log(f"cannot listen on port {args.port}: {e}. Try --port 0 for any free port.")
        return 2
    url = f"http://{local_ip}:{port}{server.path}"
    log(f"→ serving {url}")

    stop = threading.Event()
    resync = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())

    interactive = sys.stdin is not None and sys.stdin.isatty()
    if interactive:
        log("→ playing. Press Enter to resync (drop the delay, e.g. between episodes), "
            "q then Enter to stop, or Ctrl-C.")
        _start_key_reader(stop, resync)
    else:
        log("→ asking the TV to play (Ctrl-C to stop)")

    session = Session(launcher, server, url, log, stop, nudge_interval=args.nudge)
    session.resync_event = resync

    def rediscover():
        found = [t for t in find_targets(args.timeout, target.kind) if t.ip == target.ip]
        return make_launcher(found[0]) if found else None

    session.rediscover = rediscover
    with macaudio.MutedWhileCasting(enabled=streaming_audio and not args.keep_mac_audio, log=log):
        return session.run()


def _start_key_reader(stop, resync):
    """Read keys from the terminal: Enter resyncs, 'q' quits. Runs on a daemon thread."""
    def loop():
        try:
            for line in sys.stdin:
                if stop.is_set():
                    break
                if line.strip().lower() == "q":
                    stop.set()
                    break
                resync.set()  # Enter (or any other line) triggers a resync
        except (OSError, ValueError):
            pass
    threading.Thread(target=loop, daemon=True).start()


if __name__ == "__main__":
    sys.exit(main())
