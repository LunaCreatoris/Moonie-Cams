# The one image of Moonie-Cams (app.py IMAGE): every role in one image, one role per container.
# moonie-cams.sh is the entrypoint and the service's command names the role: go2rtc (the camera
# copy), onvif-proxy, sentinel or render (see moonie-cams.sh). Stages:
#   go2rtc  go2rtc 1.9.15 built from source with every go2rtc/*.patch, its patched packages tested
#   base    the pinned upstream go2rtc image (Alpine, Python, ffmpeg), plus nft and the Python packages
#   test    base plus the lint and test tools: `just tools`, never published
#   (last)  base plus the patched go2rtc and the app: the image itself, the default target
# Everything is pinned by tag and digest, or by version: a moved tag or package fails the build.
# The patches: onvif-profile.patch makes go2rtc's ONVIF server advertise the stream's real size
# and frame rate (or the ONVIF_* env values) and refuses SystemReboot, health-endpoint.patch adds a
# read-only /api/health, no-api-source.patch stops API queries from creating, re-pointing or
# pushing into a stream, onvif-vendor-identity.patch announces the ONVIF_NAME, ONVIF_MANUFACTURER,
# ONVIF_MODEL and ONVIF_LOCATION values, and output-auth.patch makes the API take its account as
# HTTP Basic or Digest and the ONVIF server as WS-Security or HTTP auth (PRE_AUTH calls open).

# Go version required by go2rtc's go.mod (go 1.26.0). The builder runs on the build host's
# platform and cross-compiles, so an amd64 image builds fast on an arm64 Mac and vice versa.
FROM --platform=$BUILDPLATFORM golang:1.26.11-bookworm@sha256:dc40a13b61304647ed7e5d581d246b86413dfc29d63c6d018310feb93cd98fc0 AS go2rtc
ARG TARGETOS TARGETARCH
ARG GO2RTC_TAG=v1.9.15
# The full commit the tag must point to, compared exactly: a moved tag fails the build
ARG GO2RTC_COMMIT=7c05066c90ab6ad1fccb506d5f0408aa31ebe60f
WORKDIR /src
RUN git clone --depth 1 --branch "$GO2RTC_TAG" https://github.com/AlexxIT/go2rtc.git . \
    && if [ "$(git rev-parse HEAD)" = "$GO2RTC_COMMIT" ]; then :; else echo "go2rtc $GO2RTC_TAG is not commit $GO2RTC_COMMIT" >&2; exit 1; fi
RUN go mod download
# Every go2rtc/*.patch is applied, in sorted (byte) order; any patch that does not apply
# cleanly fails the build. Add a patch by dropping a new file in go2rtc/.
COPY go2rtc/*.patch /patches/
RUN set -e; ls /patches/*.patch > /dev/null; \
    for patch in $(ls /patches/*.patch | LC_ALL=C sort); do echo "apply $patch"; git apply "$patch"; done
# The patched packages run their tests (the patches' own included) on the build host, before
# the binary is built: a failing test fails the build. TestRecursion and TestTempate are
# upstream's and already fail on plain v1.9.15 (New refuses their sources, as no rtsp handler
# is registered in the test), and TestRecursion relies on GetOrPatch creating a stream, which
# no-api-source.patch removes on purpose; they are skipped by exact name.
RUN go test -count=1 -skip '^(TestRecursion|TestTempate)$' ./internal/streams/ ./pkg/h264/ ./pkg/onvif/ ./internal/mjpeg/ ./internal/webrtc/ ./internal/onvif/ ./internal/api/
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH go build -trimpath -ldflags "-s -w" -o /out/go2rtc .

# Pinned by tag and digest (multi-platform index, MIT, ships ffmpeg and Python 3.13 on Alpine):
# the official go2rtc runtime image.
FROM alexxit/go2rtc:1.9.15@sha256:e098de5c2f8040dc3d4784ed2d5cfdac3b0979f9349afe587ef6a670a14b9f4d AS upstream

# Its files only: copied onto an empty image, so that its VOLUME /config is not inherited (a
# volume would give every container, the read-only ones too, a writable /config).
FROM scratch AS base
COPY --from=upstream / /
ENV PATH=/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin \
    LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# nft, for the sentinel role only (it runs with NET_ADMIN, every other role without it); a moved
# Alpine package version fails the build instead of changing what is installed
RUN apk add --no-cache nftables=1.1.6-r1
COPY requirements.txt /tmp/requirements.txt
COPY proxy/requirements.txt /tmp/proxy/requirements.txt
# Every package is checked against its pinned hash, wheels only: a re-uploaded or tampered file,
# or a build from source, fails the build
RUN pip install --no-cache-dir --no-deps --require-hashes --only-binary=:all: -r /tmp/requirements.txt \
    && rm -r /tmp/requirements.txt /tmp/proxy

# `just tools`: lint, test and render the example. git: tests/test_no_deployment_details.py scans
# the tracked files (git ls-files). dash: tests/test_check_secrets.py runs check-secrets.sh under
# dash too, next to the image's own busybox sh.
FROM base AS test
RUN apk add --no-cache git=2.54.1-r0 dash=0.5.13.1-r2
COPY requirements.txt requirements-dev.txt /tmp/
COPY proxy/requirements.txt /tmp/proxy/requirements.txt
RUN pip install --no-cache-dir --no-deps --require-hashes --only-binary=:all: -r /tmp/requirements-dev.txt \
    && rm -r /tmp/requirements.txt /tmp/requirements-dev.txt /tmp/proxy
WORKDIR /work

# The image: the patched go2rtc over upstream's, and the app in /app (also the sources render
# copies next to the compose file, app.py IMAGE_SOURCES). Root, as go2rtc, the proxy (port 80) and
# the sentinel (nft) ran; compose drops the capabilities each role does not need.
FROM base
COPY --from=go2rtc /out/go2rtc /usr/local/bin/go2rtc
COPY Dockerfile moonie-cams.sh app.py requirements.txt /app/
COPY go2rtc/ /app/go2rtc/
COPY proxy/requirements.txt proxy/onvif_proxy.py /app/proxy/
COPY sentinel/sentinel.py sentinel/webhook.py /app/sentinel/
WORKDIR /config
# Run with sh: no executable bit is relied on. No default role: the command names it.
ENTRYPOINT ["sh", "/app/moonie-cams.sh"]
