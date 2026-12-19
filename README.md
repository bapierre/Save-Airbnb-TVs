# tvcast

Mirror your Mac screen, with sound, to the old smart TV in your rental.

You arrive at an Airbnb. The TV says "screen mirroring" but it means Miracast, which a
Mac cannot speak. AirPlay is nowhere. `tvcast` finds out what the TV *does* speak on the
Wi-Fi and streams your screen to it in one command.

```
$ tvcast
→ looking for TVs (4s)…
→ target: HiDPTAndroid Hi3751V350_DMR at 192.168.1.42 via dlna
→ capture: ScreenCaptureKit 1108x720 with system audio
→ serving http://192.168.1.10:8090/Hk3x…Q9/screen.ts
→ asking the TV to play (Ctrl-C to stop)
TV: PLAYING
```

## Two ways to use it

- **Menu-bar app** (macOS, in `macapp/`). A native `TVCast.app`, no Python at runtime:
  pick your TV from the menu bar, press Play, and use Resync, a quality picker
  (Smooth / Balanced / Sharp), and Stop. Build it with `cd macapp && ./make-app.sh release`;
  `macapp/README.md` covers building, signing, and notarizing.
- **Command line** (the rest of this page). `tvprobe` and `tvcast`: scriptable, and the
  reference where new TV support is prototyped.

Both use the same technique and share the same hard-won behavior. The sections below cover
the command-line tools.

Two commands ship in the command-line package:

| Command | What it does |
|---|---|
| `tvprobe` | Scans the network and reports what each TV-looking device speaks: DLNA, Google Cast, AirPlay, Roku, Samsung, ADB, DIAL, plus Wi-Fi Direct groups. |
| `tvcast` | Captures the screen and system audio, serves it as a live stream (MPEG-TS for DLNA, fragmented MP4 for Google Cast), and tells the TV to play it. DLNA and Google Cast today; more transports on the roadmap. |

## Install

Requirements: macOS 13 or newer, Python 3.9 or newer, and ffmpeg.

```bash
brew install ffmpeg
git clone https://github.com/bapierre/Save-Airbnb-TVs.git
cd Save-Airbnb-TVs
pip install -e .          # or run without installing: python3 -m tvcast.cast
```

The first `tvcast` run compiles a small Swift helper for audio capture. That needs the
Xcode Command Line Tools (`xcode-select --install`). Without them tvcast still works,
either video only or with audio through a BlackHole loopback device.

macOS will ask for **Screen Recording** permission for your terminal the first time.
Grant it in System Settings, Privacy & Security, then run the command again.

## Quick start

1. Put the TV on the same Wi-Fi as your Mac (Settings, Network on the TV) and leave it on
   its home screen. Do not open its Miracast or "screen mirroring" mode: that shuts the
   TV's Wi-Fi off to become a Wi-Fi Direct receiver.
2. Run `tvprobe` to see what the TV speaks. If it lists `dlna` or `cast`, you are good.
3. Run `tvcast`. Play your show in a browser. Press Ctrl-C to stop; the TV returns to
   its home screen.

```
tvcast                          # auto-pick the only TV on the network (DLNA, else Google Cast)
tvcast --to 192.168.1.42        # several TVs, or discovery is flaky
tvcast --via cast               # force Google Cast (or --via dlna)
tvcast --quality 1080p          # default is 720p
tvcast --audio none             # video only
tvcast --audio "BlackHole"      # use a loopback audio device instead of the helper
tvcast --keep-mac-audio         # do not mute the Mac's speakers while casting
tvcast --nudge                  # experimental: try to keep the TV awake (see below)
tvcast --list-devices           # show what ffmpeg can capture
```

While sound is streaming to the TV, tvcast mutes the Mac's own speakers so the show does
not play twice a few seconds apart, and unmutes them when you stop.

While it runs in a terminal, press **Enter to resync** and **q then Enter to quit** (Ctrl-C
also stops). Resync re-establishes the stream so the TV drops its buffer and jumps back to
the live edge, erasing any delay that crept in. It does not end the session, so it is the
quick fix when you switch episodes and the picture is running behind.

## Latency

Expect a few seconds of delay between your screen and the TV. It is fine for watching a
show and useless for anything interactive.

Almost all of that delay is the TV's own receive buffer, not the Mac. Measured on the
pipeline, the first byte leaves the Mac about 0.3 s after capture and the stream's clock
tracks real time exactly. A cheap TV then prebuffers several seconds before it shows the
first frame and holds that offset for the whole session. How much it buffers is the TV's
decision; tvcast already sends every packet the instant it is ready and never holds a
frame back. Lowering `--bitrate` does not reduce this delay, because the buffer is a
number of seconds, not of bytes. If your TV's delay is large, the only real levers are on
the TV: some sets have a "low latency" or "game" picture mode that shrinks the buffer.

## How it works

Old smart TVs cannot accept a screen stream pushed at them, but almost all of them can
*fetch and play a video from a URL*. tvcast exploits that:

1. **Probe.** SSDP finds UPnP MediaRenderers and reads their description XML. A device
   only counts if it exposes an AVTransport service, which is what lets us hand it a URL.
   Routers answer SSDP too; they do not play video. At the same time, mDNS finds Google
   Cast devices with a screen (`_googlecast._tcp`). A TV that speaks both gets DLNA.
2. **Capture.** A ScreenCaptureKit helper grabs the display and the system audio mix
   (no virtual audio driver) and feeds ffmpeg, which encodes with the hardware
   VideoToolbox H.264 encoder and AAC into MPEG-TS for DLNA, or fragmented MP4 for Cast
   (Cast's Chrome-based receiver refuses raw MPEG-TS).
3. **Serve.** A tiny HTTP server on the Mac streams it at `/<token>/screen.ts` (or
   `.mp4`). The token is 128 random bits per run, the server listens only on the
   interface that reaches the TV, and it answers only the TV's address; anything else
   gets a 404, so other guests on the Wi-Fi cannot watch. It answers the TV's `HEAD` request and sends the DLNA transfer headers real TVs insist on.
4. **Launch.** DLNA: `SetAVTransportURI` plus `Play`. Google Cast: a TLS connection to
   port 8009 launches Google's Default Media Receiver and `LOAD`s the URL as a live
   stream. Either way, the TV fetches the stream itself.
5. **Watch.** tvcast polls the TV and relaunches if playback drops. Ctrl-C stops the TV,
   the server, and the capture.

### Things you should know

**macOS cannot send Miracast.** Not with any library, not ever: Miracast rides on Wi-Fi
Direct and macOS exposes no Wi-Fi Direct client or group-owner mode to user space. Apps
that advertise "Miracast for Mac" use DLNA, AirPlay or Google Cast underneath. The good
news: nearly every Miracast TV also speaks DLNA once it is on normal Wi-Fi.

**DRM video captures black.** Netflix, Disney+ and friends in Safari use FairPlay, which
blanks screen capture. In Chrome most services capture fine at 720p. YouTube, Plex,
Jellyfin, browsers and local players all work.

**A sleeping TV will not play.** If the TV is in standby or on a screensaver, its player
accepts the URL and then stops. tvcast retries a few times and tells you to press a
button on the remote.

**Turn off the TV's sleep timer before an episode.** This is the reliable fix, and it
takes ten seconds. Cheap Android sets go to sleep a few minutes after the last remote
press even while they are playing a DLNA stream, and some restart their DLNA service on a
new port when they wake (tvcast re-discovers the TV when that happens). Look in Settings,
then Device Preferences, then Screen saver, for "Put device to sleep" and set it to Never;
also switch off any Sleep timer or Auto power off. On other platforms the same setting
lives under Settings, then Power, or Timer. Once it is off, a run lasts as long as you
leave it.

**Or try `tvcast --nudge` (experimental).** If you would rather not change the TV's
settings, `--nudge` sends a harmless DLNA command every few minutes (`--nudge 180` for
every 180 seconds) to simulate activity. It is standard UPnP and safe on any renderer,
but whether it actually holds off the screensaver depends on the TV; several sets, ours
included, ignore network activity and sleep anyway. The settings change is what we
recommend. There is no reliable way to keep an arbitrary TV awake purely from the Mac.

**Wi-Fi Direct scan on modern macOS.** `tvprobe` looks for `DIRECT-*` networks, but since
macOS 14 the OS hides Wi-Fi names from programs without Location Services permission.
tvprobe says so instead of pretending nothing is there. The name is on the TV's
mirroring screen anyway.

## Troubleshooting

| Symptom | What it means |
|---|---|
| `no DLNA renderer or Google Cast TV found` | The TV is not on this Wi-Fi, or is in Miracast mode, or speaks neither DLNA nor Google Cast. Run `tvprobe` to see what is there. |
| `LOAD_FAILED` (Google Cast) | The TV's Cast receiver could not play the stream. Note what `tvprobe` says about the TV and open a TV report. |
| `TV never fetched http://…` | The TV cannot reach your Mac. Check the macOS firewall (allow incoming for python or ffmpeg), or the Wi-Fi may isolate clients from each other. |
| `TV fetched the stream … but never reported PLAYING` | The TV is asleep, on a screensaver, or cannot decode the stream. Press a button on the remote. If that is not it, try `--fps 25` or `--bitrate 2M`. |
| `ffmpeg lists no 'Capture screen' device` | Screen Recording permission is missing for your terminal app. |
| No sound on the TV | The helper did not build (see the messages at startup), so tvcast fell back to video only. Install the Command Line Tools, or install BlackHole and use `--audio BlackHole`. |
| The TV shows a black screen | You are playing DRM content in Safari. Use Chrome, or a non-DRM source. |
| Playback stops after 5 to 15 minutes and the TV then refuses every URL | The TV went to sleep. Press a remote button, then disable its sleep timer and screensaver (see above). |

## tvprobe

```
tvprobe                        # scan the current subnet
tvprobe --sweep                # ping every address (slower, finds sleeping devices)
tvprobe -n 192.168.1.0/24      # scan a specific subnet
tvprobe --vendor               # look up MAC vendors online
tvprobe --json                 # machine-readable output
tvprobe --no-wifi              # skip the Wi-Fi Direct scan (slow on macOS)
```

| Probe | Looking for |
|---|---|
| mDNS / DNS-SD | Google Cast, AirPlay, RAOP, Android TV remote, Fire TV, Vizio |
| SSDP + description XML | DLNA renderers, and specifically whether **AVTransport** exists; DIAL |
| TCP ports | ADB (5555), Cast (8008/8009), Roku ECP (8060), AirPlay (7000), Samsung (8001) |
| HTTP fingerprints | Device name, model and OS from Cast, Roku, Samsung and AirPlay endpoints |
| ARP | MAC addresses, and whether they are randomized (phones and laptops, not TVs) |
| Wi-Fi scan | `DIRECT-*` groups, meaning an active Miracast sink |

## Tested TVs

| TV | Platform | Transport | Result |
|---|---|---|---|
| "Weier" no-name set, HiSilicon Hi3751V350 | Android 9, stagefright player | DLNA | Works with sound. About 2 s latency. Only speaks DLNA (no ADB, Cast or DIAL). Its player gives up if the first byte takes more than a second or two. |
| TCL Smart TV C06 | Android TV 11, Cast built-in (CrKey 1.56) | Google Cast | Works with sound (slightly out of sync). 2 to 5 s latency. No DLNA. Plays live fragmented MP4, refuses raw MPEG-TS. See `hacks/tcl-c06/`. |

Add yours: open a [TV report](https://github.com/bapierre/Save-Airbnb-TVs/issues/new?template=tv_report.yml)
or send a pull request with a `hacks/<brand>-<model>/` folder. `CONTRIBUTING.md` explains
what a report must contain; `tvprobe --report` produces the sanitized fingerprint to paste.

## Roadmap

- Roku ECP launcher
- ADB launcher for Android TVs with debugging enabled (push VLC, fire an intent)
- TV web browser fallback: an HLS page you type into the TV's browser
- DIAL: launch the TV's own YouTube app with a video
- Linux capture (PipeWire) so the probe and cast both run on Linux

The native macOS menu-bar app is already built (see `macapp/`); notarizing it for
distribution and bundling a static ffmpeg are the remaining steps there.

## Contributing

Hack your rental's TV, then tell us everything: model, platform, `tvprobe --report`
output, the exact commands, sound, latency, what failed. Rough code is welcome in
`hacks/`; the report is mandatory. Complete reports get merged, reproduced reports get
a row above, and the good techniques get promoted into `tvcast` with tests. Read
`CONTRIBUTING.md`, and point your coding agent at `AGENTS.md`.

```bash
python3 -m unittest discover -s tests -t . -v
```

Stdlib only, no third-party Python packages. Tests need neither the network nor ffmpeg.

## Licence

MIT.
