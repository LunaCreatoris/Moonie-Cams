# Moonie-Cams: one go2rtc per camera, rendered from cameras.yaml.
# Every step runs in Docker, so the recipes behave the same on macOS, Linux and Windows.

set windows-shell := ["powershell.exe", "-NoLogo", "-Command"]

# The test stage of the Dockerfile (lint, test, render the example), a local tag never published
tools := "moonie-cams-test"
# The image every rendered service runs, built locally under its published name. Keep in step with IMAGE in app.py
# (a test checks it). The checks' compose files read it as CAMS_IMAGE.
image := "ghcr.io/lunacreatoris/moonie-cams:2.1.2"
export CAMS_IMAGE := image
# The linter of the GitHub Actions workflows, pinned by tag and digest; its image ships ShellCheck too
actionlint_image := "rhysd/actionlint:1.7.12@sha256:b1934ee5f1c509618f2508e6eb47ee0d3520686341fec936f3b79331f9315667"
run := "docker run --rm -v " + quote(justfile_directory()) + ":/work -w /work " + tools
compose := "docker compose --env-file .env -f generated/compose.yml"
netns := "docker compose -f " + quote(justfile_directory() / "tests" / "netns" / "compose.yml")
mirror := "docker compose -f " + quote(justfile_directory() / "tests" / "mirror" / "compose.yml")
webhook := "docker compose -f " + quote(justfile_directory() / "tests" / "webhook" / "compose.yml")

# List the recipes
default:
    @just --list

# Build the test stage of the image (the image's Python and packages, plus the lint and test tools)
tools:
    docker build -q --target test -t {{tools}} .

# Lint and run every test
test: tools
    {{run}} sh -c "ruff check . && ruff format --check . && pytest"

# Test, then render the example and validate the result with docker compose
check: test
    {{run}} python app.py render cameras.example.yaml .check --allow-placeholders --env=.env.example
    docker compose --env-file .env.example -f .check/compose.yml config --quiet
    docker compose -f tools/compose.yml config --quiet

# Lint the GitHub Actions workflows (actionlint) and their scripts (ShellCheck)
lint-workflows:
    docker run --rm -v {{quote(justfile_directory())}}:/repo:ro -w /repo {{actionlint_image}}
    docker run --rm -v {{quote(justfile_directory())}}:/repo:ro -w /repo --entrypoint sh {{actionlint_image}} -c "shellcheck .github/scripts/*.sh"

# Check the guide's changelog pages: every language agrees, versions descend, every vX.Y.Z tag (read on the host, git checked first) has its section
changelog-check: tools
    git --version >/dev/null 2>&1 || { echo "changelog-check: git is required to read the release tags" >&2; exit 2; }
    docker run --rm -v {{quote(justfile_directory())}}:/work -w /work -e CHANGELOG_TAGS="$(git tag --list)" {{tools}} python tools/changelog_check.py

# The merge gate, the same on a workstation and on GitHub Actions: the workflows, the changelog, lint, every test, then render and validate the example
ci: lint-workflows changelog-check check

# Print, as JSON, the image a release publishes (app.py's PUBLISHED_IMAGES): what the release workflow builds
images: tools
    @{{run}} python -c 'import json, app; print(json.dumps(app.published_images()))'

# Render cameras.yaml into generated/ (one go2rtc config per camera, plus compose.yml), as tools/compose.yml does without just
render:
    docker compose -f {{quote(justfile_directory() / "tools" / "compose.yml")}} run --rm render

# Render, then start (or update) every camera copy
up: render
    {{compose}} up -d --remove-orphans

# Stop every camera copy
down:
    {{compose}} down

# Follow the logs (all, or one service: just logs cam-c100, just logs cams-webhook)
logs *service:
    {{compose}} logs -f --tail 100 {{service}}

# Scan the tracked files for your private words (PRIVATE_WORDS_FILE: your own list, kept outside the repo)
privacy-check: tools
    docker run --rm -v {{quote(justfile_directory())}}:/work -v {{quote(join(invocation_directory(), env_var("PRIVATE_WORDS_FILE")))}}:/run/private-words:ro -e PRIVATE_WORDS_FILE=/run/private-words -w /work {{tools}} pytest -rs tests/test_no_deployment_details.py

# Build the image from source, go2rtc patched and tested included (optionally for one platform: just image linux/amd64)
image platform="":
    docker build {{ if platform == "" { "" } else { "--platform " + platform } }} -t {{image}} .

# Check that each role starts only what it should: unknown roles and arguments refused, nft only with NET_ADMIN, the webhook sender as 65534 with no capability
roles-check: image
    docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v {{quote(justfile_directory() / "tests" / "roles_check")}}:/check:ro -e IMAGE={{image}} {{docker_cli}} sh /check/check.sh

# Build the image, check go2rtc's secret handling, ONVIF profile (env, then live), identity, and that the API cannot hijack a stream
onvif-check platform="": (image platform)
    docker run --rm {{ if platform == "" { "" } else { "--platform " + platform } }} -e ONVIF_WIDTH=1280 -e ONVIF_HEIGHT=720 -e ONVIF_FPS=10 -e ONVIF_BITRATE=600 -e ONVIF_NAME=cams-check -e ONVIF_MANUFACTURER=Moonie-Cams -e ONVIF_MODEL=Cams -e "ONVIF_LOCATION=Hall 2" -v {{quote(justfile_directory() / "tests" / "onvif")}}:/check:ro --entrypoint sh {{image}} /check/check.sh

# Check that the ONVIF proxy rejoins go2rtc's network namespace after go2rtc crashes and restarts
proxy-check: image
    {{netns}} down --volumes --remove-orphans
    {{netns}} up -d
    {{netns}} run --rm probe
    {{netns}} down --volumes --remove-orphans

# Check that a copy goes dark while its camera is down (an established client connection too), comes back with it (source given by name), and still does after go2rtc restarts or stays down
mirror-check: image
    {{mirror}} --profile client down --volumes --remove-orphans
    {{mirror}} up -d dns camera cam cam-mirror
    {{mirror}} run --rm client online
    {{mirror}} up -d held
    {{mirror}} kill camera
    {{mirror}} run --rm client offline
    {{mirror}} wait held
    {{mirror}} stop cam-mirror
    {{mirror}} run --rm client online 5
    {{mirror}} start cam-mirror
    {{mirror}} run --rm client offline 10
    {{mirror}} start camera
    {{mirror}} run --rm client online
    {{mirror}} restart -t 1 cam
    {{mirror}} kill camera
    {{mirror}} run --rm client offline 60
    {{mirror}} start camera
    {{mirror}} run --rm client online
    {{mirror}} stop cam
    -{{mirror}} wait cam-mirror
    {{mirror}} start cam
    {{mirror}} up -d cam-mirror
    {{mirror}} kill camera
    {{mirror}} run --rm client offline 60
    {{mirror}} start camera
    {{mirror}} run --rm client online
    {{mirror}} logs --no-log-prefix cam-mirror
    {{mirror}} --profile client down --volumes --remove-orphans

# Check webhook support: a camera goes down, then comes back, and its sentinel posts offline, then online to a fake endpoint (nothing at start)
webhook-check: image
    {{webhook}} --profile check down --volumes --remove-orphans
    {{webhook}} up -d camera cam receiver cam-mirror
    {{webhook}} run --rm expect quiet 6
    {{webhook}} kill camera
    {{webhook}} run --rm expect offline 60
    {{webhook}} start camera
    {{webhook}} run --rm expect online 60
    {{webhook}} logs --no-log-prefix cam-mirror
    {{webhook}} --profile check down --volumes --remove-orphans

# Health per output of one copy (mode: copy): source state, clients, kbit/s, drops (just health c200)
health name seconds="2":
    docker cp health.py cams-{{name}}:/tmp/health.py
    docker exec cams-{{name}} python3 /tmp/health.py {{seconds}}

# The Docker CLI (with compose) that plays a web editor's compose client. Pinned by tag and digest
docker_cli := "docker:28.5.2-cli@sha256:625d9431a9f54c5a2bc90f24f0e1c3d55b1349fd857dd85035f98c2c9acbdd4d"
webeditor_volume := "moonie-cams-webeditor-check"

# Deploy a stack rendered with --host-dir the way a web editor (Portainer's) does: compose text only, files on the host
webeditor-check: image
    docker volume create {{webeditor_volume}}
    docker run --rm -v {{quote(justfile_directory() / "tests" / "webeditor_check")}}:/check:ro -v {{webeditor_volume}}:/out --entrypoint sh {{image}} -c "mkdir -p /out/src && cp /check/cameras.check.yaml /out/src/"
    docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v {{quote(justfile_directory() / "tests" / "webeditor_check")}}:/check:ro -e IMAGE={{image}} -e CLI_IMAGE={{docker_cli}} {{docker_cli}} sh /check/check.sh

copy_check := "docker compose -p moonie-cams-copy-check -f .copy-check/out/compose.yml -f tests/copy_check/compose.override.yml"

# Copy a test source to 2 RTSP, MJPEG and HLS clients; freeze and kill MJPEG, check the rest keep going
copy-check: tools image
    {{run}} sh -c "python app.py render tests/copy_check/cameras.check.yaml .copy-check/out && mkdir -p .copy-check/secrets && printf copycheck > .copy-check/secrets/COPYCHECK_OUTPUT_PASSWORD"
    -{{copy_check}} down --remove-orphans
    {{copy_check}} up --abort-on-container-exit --exit-code-from checker
    {{copy_check}} down --remove-orphans
