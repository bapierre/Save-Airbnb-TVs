# TV report: TCL Smart TV C06 (Android TV 11, Google Cast built-in)

## The TV

- **Brand and model (required):** TCL, reported by the TV itself as manufacturer `TCL`,
  model `Smart TV`, product `C06` (Cast `eureka_info` on port 8443). The back-label model
  number was not checked; `C06` is the platform name TCL reports, not the retail SKU.
- **Platform and version (required):** Android TV 11, build `AR2101` (from the receiver's
  User-Agent and `eureka_info`). Cast firmware 3.72.446070, receiver runtime
  CrKey 1.56 / Chrome 92.
- **Chipset, if visible:** unknown; nothing on the network names it.
- **Year or firmware version:** build `AR2101`, Cast 3.72.446070.
- **Built-in casting the TV advertises:** Google Cast (`_googlecast._tcp`, ports
  8008/8009/8443). No DLNA renderer answers SSDP, so stock `tvcast` (DLNA only) found
  nothing before this change.

## The network fingerprint (required)

`tvprobe --report --no-wifi`, trimmed to the TV under test. The same rental's Wi-Fi had two
more TCL C06 sets in other rooms and a Chromecast; their entries are left out because
their names belong to other people. The Cast instance id is redacted.

```json
{
  "tvcast_version": "0.1.0",
  "platform": "Darwin 27.2.0 (arm64)",
  "p2p_supported": false,
  "candidates": [
    {
      "ip": "172.16.1.129",
      "mac": null,
      "name": "Living Room TV",
      "model": "Smart TV",
      "transports": ["cast", "dial"],
      "avtransport_control": null,
      "open_ports": [8008, 8009],
      "score": 6,
      "reasons": ["speaks cast", "name mentions 'tv'"]
    }
  ],
  "hosts": [
    {
      "ip": "172.16.1.129",
      "mac": null,
      "open_ports": [8008, 8009],
      "cast_info": {"name": "Living Room TV", "model": null, "manufacturer": null},
      "mdns_instances": ["Smart-TV-<cast-id redacted>._googlecast._tcp.local"],
      "mdns_services": ["_googlecast._tcp.local"],
      "model": "Smart TV",
      "friendly_name": "Living Room TV",
      "has_avtransport": false,
      "has_dial": true,
      "avtransport_control": null,
      "manufacturer": "TCL"
    }
  ]
}
```

## What worked (required)

- **Transport that played a picture:** cast (Google Cast v2, Default Media Receiver
  `CC1AD845`, `LOAD` with `streamType: LIVE`) fetching live **fragmented MP4** over HTTP.
  Added to `tvcast` as `CastLauncher`; `tvcast` picks it automatically when a TV speaks
  Cast but not DLNA.
- **Exact command(s), copy-pasted:**

```
python3 -m tvcast.cast --to 172.16.1.129
```

  (`--via cast` forces Cast; without `--to`, auto-pick works when only one Cast TV is on
  the network. This Wi-Fi had three, so `--to` was needed.)

- **Sound:** yes via ScreenCaptureKit helper. The human reported it "a little out of sync
  but ok". The offset was not measured.
- **Latency estimate:** 2 to 5 s (human's estimate, not measured with a stopwatch).
- **How long it stayed stable:** about 3 minutes with a browser video playing, no drop
  (`TV: PLAYING` throughout, a single HTTP GET). Not yet tested for a full episode.
- **Anything the TV needed first:** nothing. The TV was on and awake. No confirmation
  dialog appeared (`LAUNCH_STATUS: USER_ALLOWED` came back automatically).

## What did not work (required, keep it short)

- Raw MPEG-TS (`video/mp2t`, what DLNA TVs get) through the Default Media Receiver: the
  TV fetched about 1 MB, then `LOAD_FAILED`, `idleReason: ERROR`. The Chrome 92 receiver
  plays TS only inside HLS.
- Stock `tvcast` (before this change): "no DLNA renderer found"; the TV has no DLNA.
- ffmpeg `drawtext` for labelled test cards: Homebrew ffmpeg 9.0.2 here has no freetype.
  Solid-colour cards per TV were used to work out which TV was in the room.
- 172.16.1.212 (another C06 on the same Wi-Fi) dropped off the network ("Host is down")
  while cards were being flashed. It was not the TV under test, and nothing more was tried.

## Your setup (required)

- **Mac model and macOS version:** Mac16,8 (Apple silicon MacBook Pro), macOS 27.2.1
- **ffmpeg version:** ffmpeg version 9.0.2
- **tvcast commit or version:** branched from `70bb902`, plus the Cast launcher in this branch
- **Written with a coding agent?** yes, Claude Code (Claude Opus 5.5)

## Files in this folder

Only this report. The working code went straight into `tvcast`:
`tvcast/cast/castv2.py` (wire protocol), `CastLauncher` in `tvcast/cast/launcher.py`,
the `mp4` container in `tvcast/cast/ffmpeg.py`, and Cast discovery in
`tvcast/cast/discovery.py`.

## Notes for maintainers

- Cast needs no pairing, PIN or developer mode: a TLS socket to 8009, `CONNECT`, `LAUNCH
  CC1AD845`, `LOAD`. Device certificates are self-signed, so the sender skips TLS
  verification, as every LAN Cast sender does.
- The receiver keeps playing after the sender disconnects, so `CastLauncher` opens a short
  connection per call (play / state / stop) instead of keeping a heartbeat socket.
- The fMP4 flags that played: `-movflags frag_keyframe+empty_moov+default_base_moof
  -frag_duration 500000`. The receiver's GET carries `Range: bytes=0-`; a 200 response with
  no Content-Length is fine.
- `tvprobe`'s `cast_info` (plain HTTP on 8008) comes back with null model and manufacturer
  on this firmware. `https://<ip>:8443/setup/eureka_info?params=device_info` has them.
  Worth a probe fix.
- Ideas to cut latency (not yet tried): shorter fragments (`-frag_duration 200000`), a
  shorter GOP, or a custom receiver with a low-latency MSE player.
- The native macOS app (`macapp/`) is still DLNA-only. Porting `CastLauncher` to Swift is
  the next step for app users.
