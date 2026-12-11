#!/bin/sh
# Copyright (C) 2026 LunaCreatoris
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# The entrypoint of the Moonie-Cams image: every container runs one role, named by its first
# argument (the service's command in the rendered compose file), and nothing else. The image
# holds every role so that one image is published; each container still runs only its own
# program, with the capabilities its service gives it (app.py: *_HARDENING).
#
#   go2rtc       the camera copy: check-secrets.sh, then go2rtc on /config/go2rtc.yaml, under tini
#   onvif-proxy  the ONVIF proxy of mode proxy (proxy/onvif_proxy.py)
#   sentinel     the state sentinel of a copy (sentinel/sentinel.py, with nft; it posts to the webhook)
#   render       app.py render ARGS..., run from the working directory (tools/compose.yml)
#
# Every role is exec'd, so its program is PID 1 (or tini is, for go2rtc), as in the images each
# role had before 2.1.0. A role that is not in this list, or a runtime role given arguments, exits 2.
set -eu

app=$(cd "$(dirname "$0")" && pwd)
roles="go2rtc onvif-proxy sentinel render"

refuse() {
    echo "moonie-cams: $1 (usage: ROLE, one of: $roles; render takes app.py render's arguments)" >&2
    exit 2
}

[ "$#" -ge 1 ] || refuse "no role given"
role=$1
shift

if [ "$role" = render ]; then
    exec python "$app/app.py" render "$@"
fi

# Matched as plain words, so a role holding a space or a glob character is unknown too
case $role in
    go2rtc | onvif-proxy | sentinel) ;;
    *) refuse "unknown role '$role'" ;;
esac
[ "$#" -eq 0 ] || refuse "role $role takes no argument"

case $role in
    go2rtc)
        exec tini -- sh "$app/go2rtc/check-secrets.sh" go2rtc -config /config/go2rtc.yaml
        ;;
    onvif-proxy)
        exec python "$app/proxy/onvif_proxy.py"
        ;;
    sentinel)
        exec python "$app/sentinel/sentinel.py"
        ;;
esac
