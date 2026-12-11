#!/bin/sh
# Copyright (C) 2026 LunaCreatoris
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Run by `just roles-check` in a Docker CLI container, against the host's Docker and the image
# `just image` built. The image holds every role; this proves each container still gets only its own:
# 1. No role, an unknown one (a space or a glob in it too, or 2.0's webhook) and a runtime role
#    given an argument are refused (exit 2), and nothing starts.
# 2. The sentinel runs as PID 1 with NET_ADMIN only, on a read-only root, and stops on SIGTERM.
# 3. go2rtc runs under tini (PID 1), as the upstream image did.
# 4. nft (the sentinel's) works with NET_ADMIN and fails without it: no file in the image carries
#    a capability or a setuid bit that would give a role more than its service grants.
# 5. The render role runs as any user, with no capability, no network and a read-only root, and
#    renders a stack that names this image and carries its build sources.
# 6. With a webhook, the sentinel's sender (the child that posts) runs as 65534 with no capability
#    in any set but the bounding one, and no_new_privs, while the sentinel keeps NET_ADMIN.
# 7. Without SETUID and SETGID the sender cannot drop them: it sends nothing, the webhook stays off,
#    and the sentinel goes on.
set -eu

image=${IMAGE:?IMAGE names the Moonie-Cams image}
name=moonie-cams-roles-check
cleanup() { docker rm -f "$name" >/dev/null 2>&1 || true; }
trap cleanup EXIT
fail() {
    echo "FAIL $*" >&2
    exit 1
}

# 1. Refused roles
refused() {
    status=0
    out=$(docker run --rm "$image" "$@" 2>&1) || status=$?
    [ "$status" -eq 2 ] || fail "role '$*' exited $status, want 2: $out"
    case $out in
        *"moonie-cams: "*"usage: ROLE"*) ;;
        *) fail "role '$*' was refused without the usage line: $out" ;;
    esac
}
refused
refused nope
refused "go2rtc sentinel"
refused "*"
refused webhook
refused sentinel extra
refused go2rtc -config /etc/passwd
echo "OK no role, unknown roles and runtime arguments are refused"

# 2. sentinel: PID 1, with NET_ADMIN only on a read-only root, and it stops at once on SIGTERM
docker run -d --name "$name" --cap-drop ALL --cap-add NET_ADMIN --read-only --network none \
    --security-opt no-new-privileges:true -e MIRROR_HOST=192.0.2.10 -e MIRROR_PORT=554 -e WATCH_PORT=1 \
    "$image" sentinel >/dev/null
sleep 2
pid1=$(docker exec "$name" cat /proc/1/cmdline | tr '\0' ' ')
case $pid1 in
    "python /app/sentinel/sentinel.py ") ;;
    *) docker logs "$name" >&2; fail "sentinel's PID 1 is '$pid1'" ;;
esac
start=$(date +%s)
docker stop -t 20 "$name" >/dev/null
[ $(($(date +%s) - start)) -lt 10 ] || fail "sentinel ignored SIGTERM"
cleanup
echo "OK sentinel runs as PID 1 with NET_ADMIN only and stops on SIGTERM"

# 3. go2rtc under tini
docker run -d --name "$name" "$image" go2rtc >/dev/null
sleep 2
pid1=$(docker exec "$name" cat /proc/1/cmdline | tr '\0' ' ')
case $pid1 in
    "tini -- sh /app/go2rtc/check-secrets.sh go2rtc -config /config/go2rtc.yaml ") ;;
    *) fail "go2rtc's PID 1 is '$pid1'" ;;
esac
cleanup
echo "OK go2rtc runs under tini"

# 4. nft needs NET_ADMIN; no file capability, no setuid file
docker run --rm --cap-drop ALL --cap-add NET_ADMIN --network none --entrypoint nft "$image" list ruleset >/dev/null ||
    fail "nft failed with NET_ADMIN"
if docker run --rm --cap-drop ALL --network none --entrypoint nft "$image" list ruleset >/dev/null 2>&1; then
    fail "nft worked without NET_ADMIN"
fi
special=$(docker run --rm --entrypoint sh "$image" -c 'find / -xdev \( -perm -4000 -o -perm -2000 \) -type f 2>/dev/null')
[ -z "$special" ] || fail "setuid or setgid files in the image: $special"
caps=$(docker run --rm --entrypoint python "$image" -c '
import os
found = []
for root, dirs, files in os.walk("/"):
    if root.startswith(("/proc", "/sys", "/dev")):
        dirs[:] = []
        continue
    for name in files:
        path = os.path.join(root, name)
        try:
            os.getxattr(path, "security.capability", follow_symlinks=False)
            found.append(path)
        except OSError:
            pass
print(" ".join(found))')
[ -z "$caps" ] || fail "files with capabilities in the image: $caps"
echo "OK nft only works with NET_ADMIN; no setuid file, no file capability"

# 5. render: any user, no capability, no network, read-only root
rendered=$(docker run --rm --user 12345:12345 --cap-drop ALL --read-only --network none \
    --security-opt no-new-privileges:true --tmpfs /out:uid=12345 -w /out --entrypoint sh "$image" -c '
cat > cameras.yaml <<EOF
cameras:
  - name: rolecheck
    input: rtsp
    source: rtsp://192.0.2.10:554/stream1
    outputs: [rtsp]
    mode: copy
    ports: {}
EOF
sh /app/moonie-cams.sh render cameras.yaml gen >/dev/null && cat gen/compose.yml && ls gen/image/Dockerfile gen/image/moonie-cams.sh')
case $rendered in
    *"image: $image"*"gen/image/Dockerfile"*) ;;
    *) fail "render did not name $image or copy its sources: $rendered" ;;
esac
echo "OK render runs unprivileged and names this image"

# 6. The webhook sender: nobody, no capability. The sentinel (PID 1) forks it at start; it is the only
#    process whose parent is PID 1. Nothing listens on the network (none), so it never posts.
webhook_env="-e MIRROR_HOST=192.0.2.10 -e MIRROR_PORT=554 -e WATCH_PORT=1 -e CAMERA=rolecheck"
webhook_env="$webhook_env -e CAMS_WEBHOOK_URL=http://192.0.2.50:8080/hook"
# shellcheck disable=SC2086 # the environment options are split on purpose
docker run -d --name "$name" --cap-drop ALL --cap-add NET_ADMIN --cap-add SETGID --cap-add SETUID --read-only \
    --network none --security-opt no-new-privileges:true $webhook_env "$image" sentinel >/dev/null
sleep 2
sender=$(docker exec "$name" sh -c '
for status in /proc/[0-9]*/status; do
    if grep -q "^PPid:[[:space:]]*1$" "$status"; then
        grep -E "^(Uid|Gid|Groups|CapInh|CapPrm|CapEff|CapAmb|NoNewPrivs):" "$status"
    fi
done')
expect() {
    echo "$sender" | grep -Eq "^$1:[[:space:]]+$2\$" || {
        docker logs "$name" >&2
        fail "webhook sender: want $1 $2, got: $sender"
    }
}
expect Uid "65534[[:space:]]+65534[[:space:]]+65534[[:space:]]+65534"
expect Gid "65534[[:space:]]+65534[[:space:]]+65534[[:space:]]+65534"
expect Groups ""
expect CapInh 0000000000000000
expect CapPrm 0000000000000000
expect CapEff 0000000000000000
expect CapAmb 0000000000000000
expect NoNewPrivs 1
# The sentinel itself: NET_ADMIN (bit 12), SETUID and SETGID (bits 7 and 6) to fork the sender, nothing else
parent=$(docker exec "$name" grep "^CapEff:" /proc/1/status)
echo "$parent" | grep -Eq "^CapEff:[[:space:]]+00000000000010c0$" || fail "the sentinel's capabilities: $parent"
cleanup
echo "OK the webhook sender runs as 65534 with no capability and no_new_privs; the sentinel keeps its own"

# 7. No SETUID/SETGID: the sender cannot drop its privileges, sends nothing, the sentinel goes on
# shellcheck disable=SC2086 # the environment options are split on purpose
docker run -d --name "$name" --cap-drop ALL --cap-add NET_ADMIN --read-only --network none \
    --security-opt no-new-privileges:true $webhook_env "$image" sentinel >/dev/null
waited=0
until docker logs "$name" 2>&1 | grep -q "the sender could not drop its privileges; not restarted"; do
    waited=$((waited + 1))
    [ "$waited" -lt 30 ] || { docker logs "$name" >&2; fail "the sender ran without dropping its privileges"; }
    sleep 1
done
logs=$(docker logs "$name" 2>&1)
case $logs in
    *"webhook off: the sender cannot drop its privileges"*) ;;
    *) fail "the sender did not say why it stopped: $logs" ;;
esac
case $logs in
    *Traceback*) fail "the sentinel crashed: $logs" ;;
esac
cleanup
echo "OK without SETUID and SETGID the webhook stays off and the sentinel goes on"
