"""The one image: moonie-cams.sh starts one role per container and refuses anything else, the image is built from the
files render copies, and the rendered stack is 2.0.0's with only the image lines changed."""

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

import app

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "moonie-cams.sh"
# Real shells the image's entrypoint runs under: busybox ash is the image's own sh
SHELLS = [["sh"], ["busybox", "sh"]]


@pytest.fixture(params=SHELLS, ids=lambda shell: " ".join(shell))
def shell(request):
    return request.param


@pytest.fixture
def stubs(tmp_path):
    """A PATH where python and tini only print what they were run with."""
    folder = tmp_path / "bin"
    folder.mkdir()
    for name in ("python", "tini"):
        stub = folder / name
        stub.write_text(f'#!/bin/sh\nprintf "%s\\n" {name} "$@"\n', encoding="utf-8")
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    return folder


def start(shell, stubs, *args):
    env = {**os.environ, "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}"}
    return subprocess.run([*shell, str(SCRIPT), *args], env=env, capture_output=True, text=True, check=False)


@pytest.mark.parametrize(
    ("role", "program"),
    [
        ("go2rtc", ["tini", "--", "sh", f"{ROOT}/go2rtc/check-secrets.sh", "go2rtc", "-config", "/config/go2rtc.yaml"]),
        ("onvif-proxy", ["python", f"{ROOT}/proxy/onvif_proxy.py"]),
        ("sentinel", ["python", f"{ROOT}/sentinel/sentinel.py"]),
    ],
)
def test_each_role_starts_its_own_program(shell, stubs, role, program):
    result = start(shell, stubs, role)
    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout.splitlines() == program


def test_render_takes_app_py_render_arguments(shell, stubs):
    result = start(shell, stubs, "render", "cameras.yaml", "generated", "--env=.env", "--host-dir=/opt/x")
    assert result.returncode == 0
    assert result.stdout.splitlines() == [
        "python",
        f"{ROOT}/app.py",
        "render",
        "cameras.yaml",
        "generated",
        "--env=.env",
        "--host-dir=/opt/x",
    ]


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["nope"],
        [""],
        ["*"],
        ["go2rtc sentinel"],
        ["GO2RTC"],
        ["webhook"],
        ["sentinel", "extra"],
        ["go2rtc", "-config", "/x"],
    ],
    ids=repr,
)
def test_unknown_roles_and_runtime_arguments_are_refused(shell, stubs, args):
    result = start(shell, stubs, *args)
    assert result.returncode == 2
    # Nothing was started
    assert result.stdout == ""
    assert result.stderr.startswith("moonie-cams: ")
    assert "usage: ROLE, one of: go2rtc onvif-proxy sentinel render" in result.stderr


def test_the_roles_are_app_py_s():
    text = SCRIPT.read_text(encoding="utf-8")
    assert f'roles="{" ".join(app.ROLES)}"' in text
    # Every rendered service names one of them
    rendered = {"go2rtc", "onvif-proxy", "sentinel"}
    assert rendered < set(app.ROLES)


def test_the_image_is_built_from_what_render_copies():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    copied = set()
    for line in dockerfile.splitlines():
        found = re.match(r"^COPY (?!--from)(.*) (\S+)$", line)
        if found:
            copied |= {name.rstrip("/").replace("/*.patch", "") for name in found.group(1).split()}
    # The test stage's own file is the only one render does not copy
    assert copied == set(app.IMAGE_SOURCES) | {"requirements-dev.txt"}
    # The build context lets in exactly those
    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    rules = [line for line in ignore if line and not line.startswith("#")]
    assert rules[0] == "*"
    assert {rule.removeprefix("!") for rule in rules[1:]} == copied


def test_the_image_has_no_default_role_and_no_volume():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.findall(r"^(ENTRYPOINT|CMD|VOLUME|USER)\b.*$", dockerfile, re.M) == ["ENTRYPOINT"]
    assert 'ENTRYPOINT ["sh", "/app/moonie-cams.sh"]' in dockerfile
    # The upstream image's files only: its VOLUME /config would give every container a writable /config
    assert "FROM scratch AS base\nCOPY --from=upstream / /\n" in dockerfile
    # The image is the last stage, so the default target
    assert dockerfile.rindex("\nFROM ") == dockerfile.index("\nFROM base\n")


def test_every_image_pin_has_a_digest():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    for line in re.findall(r"^FROM (?:--platform=\S+ )?(\S+)", dockerfile, re.M):
        assert line in {"scratch", "base"} or re.fullmatch(r"[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}", line), line
    for packages in re.findall(r"apk add --no-cache (.*)$", dockerfile, re.M):
        for package in packages.split():
            assert re.fullmatch(r"[a-z0-9-]+=[0-9][\w.-]*", package), package


# Upgrade from 2.0.0: the same stack, only the image changes


def without_image_lines(service: dict) -> dict:
    return {key: value for key, value in service.items() if key not in {"build", "image", "command"}}


HOOK = {"CAMS_WEBHOOK_URL": "http://receiver.example:8080/webhook/x"}
ROLES_OF_THE_EXAMPLE = {
    "cam-c100": ["go2rtc"],
    "cam-c100-mirror": ["sentinel"],
    "cam-c210_a": ["go2rtc"],
    "cam-c210_a-onvif": ["onvif-proxy"],
    "cam-c210_a-mirror": ["sentinel"],
    "cam-esp32": ["go2rtc"],
    "cam-esp32-mirror": ["sentinel"],
    "cam-octoprint": ["go2rtc"],
    "cam-octoprint-mirror": ["sentinel"],
}


def as_2_1_0(compose: dict, posts: bool) -> dict:
    """2.0.0's stack with 2.1.0's only other changes: the webhook service, the state volume and the webhook network
    are gone, the sentinels write no state file, and with a URL each sentinel carries the webhook's settings and
    token itself, plus the opt-in for a token over http:// and the SETUID and SETGID its sender drops to nobody
    with. Since then, a proxy that reads secret files may read them past their mode (DAC_READ_SEARCH)."""
    hook = compose["services"].get("cams-webhook")
    services = {name: dict(service) for name, service in compose["services"].items() if name != "cams-webhook"}
    for name, service in services.items():
        if name.endswith("-onvif") and "secrets" in service:
            service["cap_add"] = [*service["cap_add"], "DAC_READ_SEARCH"]
        if name.endswith("-mirror"):
            service["environment"] = {k: v for k, v in service["environment"].items() if k != "STATE_DIR"}
            service.pop("volumes")
            if posts:
                moved = ("CAMS_WEBHOOK_URL", "CAMS_WEBHOOK_ON_START", "WEBHOOK_HOST")
                service["environment"].update({key: hook["environment"][key] for key in moved})
                service["environment"]["CAMS_WEBHOOK_INSECURE"] = "${CAMS_WEBHOOK_INSECURE:-false}"
                service["cap_add"] = [*service["cap_add"], "SETGID", "SETUID"]
                if "secrets" in hook:
                    service["secrets"] = hook["secrets"]
    out = {key: value for key, value in compose.items() if key != "volumes"}
    networks = {key: value for key, value in compose.get("networks", {}).items() if key != "webhook"}
    if networks:
        out["networks"] = networks
    out["services"] = services
    return out


@pytest.mark.parametrize(
    ("fixture", "env"),
    [("compose-2.0.0-webhook.yml", HOOK), ("compose-2.0.0.yml", {})],
    ids=["webhook", "no-webhook-url"],
)
def test_the_example_renders_as_2_0_0_did_but_for_the_image_and_the_webhook(tmp_path, fixture, env):
    env = {**app.read_env(ROOT / ".env.example"), **env}
    app.render(ROOT / "cameras.example.yaml", tmp_path, allow_placeholders=True, env=env)
    new = yaml.safe_load((tmp_path / "compose.yml").read_text(encoding="utf-8"))
    old = yaml.safe_load((ROOT / "tests" / "upgrade" / fixture).read_text(encoding="utf-8"))
    # 2.0.0 named one image and one build folder per role
    for service in old["services"].values():
        assert re.fullmatch(r"ghcr\.io/lunacreatoris/moonie-cams-[a-z0-9-]+:[\w.-]+", service["image"])
    expected = as_2_1_0(old, bool(env["CAMS_WEBHOOK_URL"]))
    assert {key: value for key, value in expected.items() if key != "services"} == {
        key: value for key, value in new.items() if key != "services"
    }
    assert list(expected["services"]) == list(new["services"])
    for name, service in new["services"].items():
        assert without_image_lines(service) == without_image_lines(expected["services"][name]), name
        # The image lines: the one image, its build folder, the role
        assert (service["build"], service["image"]) == ("./image", app.IMAGE)
        assert "user" not in service
    assert {name: service["command"] for name, service in new["services"].items()} == ROLES_OF_THE_EXAMPLE
    if env["CAMS_WEBHOOK_URL"]:
        assert new["services"]["cam-c100-mirror"]["environment"]["CAMS_WEBHOOK_URL"] == "${CAMS_WEBHOOK_URL:-}"
