# Roadmap

What is deferred, and why. Each item says what it is and the reason it waits, was kept as an idea or was dropped.

## Planned

- **Drop the proxy's DAC_OVERRIDE once the account is read.** The proxy only needs it to open its secret files at
  start; a capset call (through ctypes) before serving would leave it with NET_BIND_SERVICE alone.
- **Tapo `Renew` answered with 400 through the proxy.** Find out whether it is a Tapo quirk or the rewritten
  `wsa:To`: compare with UniFi Protect talking to a Tapo directly. PullPoint events still work meanwhile.

### Minor

- **XML-escape the remaining go2rtc ONVIF `r.Host` sinks** (GetCapabilities, GetServices, GetStreamUri,
  GetSnapshotUri), as the identity patch already does for its own fields.
- **Sentinel stop during a slow name resolution**: the sentinel can be killed before it reopens the copy. Use IP
  sources, or add a `stop_grace_period` or a resolver timeout.
- **Pull the published images by digest, not by tag.** Deployments pull `ghcr.io/...:<version>`, a tag the
  registry would let a new push move; only the release workflow refuses to push a version twice. Waits because
  the digest is known only once the release has run: `app.py` would need a second, generated pin per image.
- **A literal proxy password ends up in the container environment** (`docker inspect` shows it). A `${KEY}`
  secret file is already the documented way and the literal form is discouraged; refusing it would break
  existing configs, so it waits for a breaking release.
- **go2rtc's own HTTP Digest does not track `nc`**: a captured response is replayable for the nonce's 10
  minutes, with any body. The ONVIF proxy already accepts each response once; doing the same in the patch
  needs a bounded cache like the WS-Security one.
- **One image gives every role the tools of the others.** Since 2.1.0 the onvif-proxy, sentinel and render
  containers also carry curl, ffmpeg, pip and nft (and go2rtc carries nft), which a compromised process could use.
  Kept because the capabilities each service grants, not the files present, bound what a role can do (no setuid
  file, no file capability, checked by `just roles-check`), and one published image is simpler to release and pin.
  Later, if needed: slimmer per-role stages of the same Dockerfile, each with only its own program.
- **go2rtc's default WebRTC STUN servers are public** (Google, Cloudflare): pin or empty them if the `webrtc` output is
  used.

## Dropped

- **A low-quality sub stream for MJPEG cameras**: out of scope, no client needs it.
- **WS-Discovery**: third-party adoption is by IP, and discovery is not the project's aim.
