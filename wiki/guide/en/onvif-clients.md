---
title: Add to a client
description: Add a copy to an ONVIF client by its IP address, the account every output asks for, what the client sees afterwards, and read its stream over RTSP.
order: 2
---

## Before you add {#before-you-add}

- The copy needs an `onvif` output and an `ip` address on the same local network as the client.
- Keep the host clock right (NTP): ONVIF clients may check the camera time.
- In [proxy mode](proxy-mode.md), first remove the real camera from every client that read it directly: the copy
  holds the only RTSP session of each stream.

## Add by IP address {#add-by-ip}

1. In the client, add an ONVIF camera by its address: the copy's, ONVIF on port 80.
2. Give the copy's account:
    - in default or copy mode: the user `cams` and the password from `secrets/NAME_OUTPUT_PASSWORD`;
    - in proxy mode: the real camera's account.

The copy asks for this account for ONVIF as well as RTSP: the client must keep it for both. See
[The outputs' account](#output-account).

Cams does no WS-Discovery: a copy does not always show up in the client's search on its own, but adding by IP
address always works.

Clients actually tried, with their steps, are described in [Tested setups](tested-setups.md).

## What the client sees {#what-the-client-sees}

- **The name**: in default or copy mode, the copy announces itself as `cams-NAME`, manufacturer `Moonie-Cams`, model
  `Cams`, the same name `docker ps` and `just logs` show. In proxy mode, the client sees the real camera's model and
  firmware, with the copy's address and MAC.
- **The streams**: each stream is one ONVIF profile. With `source_sub`, the client also gets a low-quality stream.
- **Size, frame rate and bitrate**: those of the real stream while it runs, otherwise the camera's `size`, `fps` and
  `bitrate` values. A re-encoded MJPEG stream is capped at 10 frames per second and 600 kbit/s by default.
- **Offline**: when the real camera goes down, the copy goes dark too, and the client sees it disconnected rather
  than online with no picture. See [The state mirror](state-mirror.md).

Some clients keep the profile values they saw when the camera was added. If the streams, the size or the bitrate
change, remove the camera from the client and add it again. See
[Troubleshooting](troubleshooting.md#cached-profile-values).

## The outputs' account {#output-account}

Every output asks for the copy's account: the user `cams` (or `output_user`) and the password of
`secrets/NAME_OUTPUT_PASSWORD`, or the real camera's account in proxy mode.

| Output | How the client gives the account |
|---|---|
| ONVIF | WS-Security or HTTP Digest, as with a real ONVIF camera |
| RTSP | in the address, `rtsp://cams:PASSWORD@IP:554/NAME` |
| MJPEG, HLS, snapshot | HTTP Basic or Digest: the client's user and password fields, or the address `http://cams:PASSWORD@IP/api/stream.mjpeg?src=NAME` |
| WebRTC | HTTP Basic or Digest on the opening exchange; the picture only flows after it |

Without the account, a copy only answers the ONVIF calls the standard opens to everyone (the clock, the services, the
host name): a client uses them to set its clock before it logs in.

For a client that cannot log in at all (an MJPEG picture on a display page), `output_auth: false` on that camera
opens ONVIF, MJPEG, HLS, WebRTC and the snapshot to the whole local network again; RTSP keeps its account. The render
warns about it each time. Only do it on a network that trusted devices alone reach.

## Upgrade an install {#upgrade-output-auth}

Before this version, ONVIF and the HTTP outputs asked for no account. Before you start the copies again:

1. Create `secrets/NAME_OUTPUT_PASSWORD` for each camera that had none, even one with only MJPEG, HLS or WebRTC
   outputs. Without this file, Docker Compose does not start the copy.
2. In each ONVIF client (a recorder, Home Assistant's ONVIF integration, ONVIF Device Manager), check that the camera
   has the user `cams` and the password of `secrets/NAME_OUTPUT_PASSWORD` (in proxy mode, the real camera's account).
   A client that already gave this account for RTSP has nothing to change. Otherwise, edit the camera in the client,
   or remove it and add it again with this account. In Home Assistant: Settings > Devices & services > ONVIF > the
   camera > Reconfigure.
3. Give the same account to every MJPEG, HLS, WebRTC or snapshot client: a browser, a dashboard card, a recorder.
4. Start the copies again, then check in each client that the picture comes back.

## Read the stream over RTSP {#read-over-rtsp}

An RTSP client reads the copy without going through ONVIF:

- in default or copy mode, `rtsp://cams:PASSWORD@198.51.100.20:554/NAME` (`NAME_sub` for the small stream);
- in proxy mode, with the real camera's account, or over ONVIF to get pan-tilt and events too. See
  [Proxy mode](proxy-mode.md).
