---
title: Changelog
description: What changed in each version of Cams, newest first, and what to do when you upgrade.
order: 8
---

Each version lists what changes for you, newest first. Read the **Breaking** lines of every version between yours and
the new one before you upgrade: each one says what to do. The upgrade steps themselves are in
[Update](getting-started.md#update).

## 2.1.2 - 2026-12-21 {#v2-1-2}

### Fixed {#v2-1-2-fixed}

- Security update of go2rtc's build: it is now compiled with Go 1.26.12, which fixes flaws in the code behind its web
  API.
- Security update of the ONVIF proxy's HTTP library (urllib3 2.8.1): a compromised camera can no longer exhaust the
  proxy's memory or block it with a crafted answer.
- Security update of the YAML library that reads `cameras.yaml` (PyYAML 6.0.5).

## 2.1.1 - 2026-12-20 {#v2-1-1}

### Fixed {#v2-1-1-fixed}

- In proxy mode, a camera whose account user is kept in `secrets/` (`${NAME_SOURCE_USER}` in `source`) starts
  again: its ONVIF proxy used to receive a blank user and stopped at once. Render again, then run `up -d`.
- In proxy mode, the ONVIF proxy reads its secret files when they are mode 0600 and belong to another user, as
  the guide advises; it used to stop with `cannot be read`. Render again, then run `up -d`.

## 2.1.0 - 2026-12-11 {#v2-1-0}

This version is numbered as a minor one, but it carries breaking changes: read them before you upgrade.

### Breaking {#v2-1-0-breaking}

- One image, `ghcr.io/lunacreatoris/moonie-cams`, replaces the five images of 2.0.0, and the `cams-webhook` service
  and its `state` volume are removed. Render again, remove `CAMS_WEBHOOK_NETWORK` from `.env` (it is no longer used,
  the render says so), make sure each camera's network reaches the webhook's address, then run
  `docker compose --env-file .env -f generated/compose.yml up -d --remove-orphans` (or `just up`). See
  [Upgrading to 2.1](getting-started.md#upgrade-2-1).
- A webhook token is refused over plain `http://`. Move the webhook to `https://`, or, only for an endpoint you trust
  the path to, set `CAMS_WEBHOOK_INSECURE=true` in `.env`, then render again.

### New {#v2-1-0-new}

- Each sentinel sends its camera's up and down alerts to the webhook itself, only when `CAMS_WEBHOOK_URL` is set.
  `CAMS_WEBHOOK_URL`, `CAMS_WEBHOOK_ON_START` and `secrets/CAMS_WEBHOOK_TOKEN` work as before.
- The render warns about a webhook over plain `http://`.
- For contributors: `just image` builds the image from source, and `just roles-check` checks that each container
  starts only its own role.

### Fixed {#v2-1-0-fixed}

- The webhook alert is sent by a process with no privilege and no capability, never as root.
- A malformed `CAMS_WEBHOOK_URL` stops the render with a clear error, instead of making the sentinel restart in a
  loop, which kept the copy from ever going dark.
- Each webhook alert gives up after 10 seconds in all, and ignores the environment's proxy settings.

## 2.0.0 - 2026-12-11 {#v2-0-0}

### Breaking {#v2-0-0-breaking}

- Every output of a copy now asks for its account: RTSP as before, and now ONVIF, MJPEG, HLS, WebRTC and the
  snapshot. Before you upgrade, create `secrets/NAME_OUTPUT_PASSWORD` for every camera that has an output, even one
  with only MJPEG, HLS or WebRTC outputs (without it, the copy does not start). Then give the user `cams` and that
  password to every client. In proxy mode, the clients use the real camera's account: there is nothing to create. A
  client that cannot log in at all needs `output_auth: false` on its camera, only on a network that trusted hosts
  alone reach. See [Upgrading to 2.0](getting-started.md#upgrade-2-0) and
  [Upgrade an install](onvif-clients.md#upgrade-output-auth).
- Two guide pages were renamed, and their anchors changed: `unifi-protect` is now
  [Add to a client](onvif-clients.md), and `tapo-proxy` is now [Proxy mode](proxy-mode.md). Update your bookmarks and
  the links that point to them.

### New {#v2-0-0-new}

- The images are published on GitHub's container registry, for amd64 and arm64. The rendered compose file and
  `tools/compose.yml` pull them, and build from the checkout only when they cannot. Updating is now `git pull`, render,
  then `up -d`: see [Update](getting-started.md#update).
- Deploy without just: render with `tools/compose.yml`, then start the copies with Docker Compose, or as a Portainer
  stack from its web editor. just is now only needed by contributors. See
  [Two ways to deploy](getting-started.md#two-ways).
- The guide has an [Update](getting-started.md#update) section with the notes of each version, and a
  [Tested setups](tested-setups.md) page.

### Fixed {#v2-0-0-fixed}

- An empty ONVIF request with no account gets a login challenge, no longer an error.
- In proxy mode, only the ONVIF calls the standard leaves open are answered without an account, and only in their
  plain form. A signed ONVIF request is accepted once, within 5 minutes. The proxy relays only ONVIF paths and the
  camera's own.
- A copy accepts a signed ONVIF request once, within 5 minutes, and refuses an ONVIF request larger than 1 MiB.

## 1.0.1 - 2026-11-23 {#v1-0-1}

The first version published on GitHub, under the AGPL-3.0-or-later licence.

### Breaking {#v1-0-1-breaking}

- The webhook's container is now named `<project>-cams-webhook-1` instead of `cams-webhook`, where the project is
  `COMPOSE_PROJECT_NAME` from `.env` (`moonie-cams` by default). Anything that reached the container by its old name
  must use the new one. The copies keep their `cams-NAME` names.

### New {#v1-0-1-new}

- The `COMPOSE_PROJECT_NAME` setting, to run several stacks on one Docker host, for example one per camera network.

### Fixed {#v1-0-1-fixed}

- Two stacks on one Docker host no longer fail with "container name already in use".

## 1.0.0 - 2026-11-23 {#v1-0-0}

The first version.

### New {#v1-0-0-new}

- Cams turns `cameras.yaml` into one go2rtc copy per camera, each with its own container and its own address on the
  local network. Passwords are kept in secret files.
- Inputs: RTSP and MJPEG. Outputs: ONVIF, RTSP, MJPEG, HLS, WebRTC and RTMP push. A copy refuses an output in its
  input's own format.
- ONVIF announces the stream's real size and frame rate, and each copy its own identity. Each camera can set its
  `fps` (10 by default), `bitrate` (600 kbit/s by default) and `size`.
- [Copy mode](copy-mode.md): one connection to the source, shared by every output, and `just health` to follow each
  output.
- [Proxy mode](proxy-mode.md): a camera's own ONVIF, pan-tilt and events included, shared by several clients.
- [The state mirror](state-mirror.md): a copy goes dark while its camera is offline, and an optional webhook is told
  of each change.
- Camera passwords may hold `@`, `^`, `:` and `/`. The two-way audio channel stays off unless `backchannel: true`.
- The guide, in French and English.
