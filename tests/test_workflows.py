"""The published images and the GitHub Actions workflows: every image has its build folder and the release publishes
each one; every action is pinned by its full commit, least privilege, GITHUB_TOKEN only."""

import re
from pathlib import Path

import yaml

import app

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
JUSTFILE = (ROOT / "justfile").read_text(encoding="utf-8")


def load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def triggers(workflow: dict) -> dict:
    # PyYAML reads the bare key `on` as the boolean True
    return workflow[True]


def test_every_image_with_a_dockerfile_is_published_from_its_folder():
    folders = {"."} | {path.parent.name for path in ROOT.glob("*/Dockerfile")}
    assert set(app.PUBLISHED_IMAGES.values()) == folders
    for ref in app.PUBLISHED_IMAGES:
        assert re.fullmatch(r"ghcr\.io/lunacreatoris/moonie-cams-[a-z0-9-]+:[\w.-]+", ref), ref
    names = [ref.rsplit(":", 1)[0] for ref in app.PUBLISHED_IMAGES]
    assert len(set(names)) == len(names)


def test_only_the_tool_image_carries_the_release_version():
    images = app.published_images()
    assert {image["name"] for image in images if image["release"]} == {"moonie-cams-tools"}
    assert app.TOOLS_IMAGE == f"{app.REGISTRY}/moonie-cams-tools:{app.VERSION}"
    for image in images:
        assert f"{image['image']}:{image['tag']}" in app.PUBLISHED_IMAGES
        assert image["name"] == image["image"].rsplit("/", 1)[1]


def test_the_rendered_compose_names_the_published_images(tmp_path):
    app.render(ROOT / "cameras.example.yaml", tmp_path, allow_placeholders=True)
    compose = yaml.safe_load((tmp_path / "compose.yml").read_text(encoding="utf-8"))
    used = {service["image"] for service in compose["services"].values()}
    assert used and used <= set(app.PUBLISHED_IMAGES)
    # Each service keeps its build folder, so compose builds what it cannot pull
    assert all("build" in service for service in compose["services"].values())


def test_every_action_is_pinned_by_its_full_commit():
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for line in path.read_text(encoding="utf-8").splitlines():
            found = re.match(r"^\s*(?:- )?uses: (\S+)(.*)$", line)
            if not found or found.group(1).startswith("./"):
                continue
            action, comment = found.groups()
            assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", action), f"{path.name}: {action} is not pinned"
            assert re.fullmatch(r" # v\d+(\.\d+)*", comment), f"{path.name}: {action} lacks its version comment"


def test_no_secret_but_the_github_token():
    for path in sorted(WORKFLOWS.glob("*.yml")):
        assert set(re.findall(r"secrets\.(\w+)", path.read_text(encoding="utf-8"))) <= {"GITHUB_TOKEN"}


def test_ci_runs_just_ci_on_arm64_linux():
    ci = load("ci.yml")
    assert set(triggers(ci)) == {"push", "pull_request", "workflow_call"}
    assert triggers(ci)["push"] == {"branches": ["main"]}
    assert ci["permissions"] == {"contents": "read"}
    job = ci["jobs"]["ci"]
    assert job["runs-on"] == "ubuntu-24.04-arm"
    # The workflow only installs just: every check is a recipe
    assert [step["run"] for step in job["steps"] if "run" in step] == ["just ci"]


def test_the_release_job_permissions_are_the_least_each_needs():
    release = load("release.yml")
    assert release["permissions"] == {}
    jobs = release["jobs"]
    assert all("permissions" in job for job in jobs.values())
    writes = {
        (name, scope) for name, job in jobs.items() for scope, level in job["permissions"].items() if level == "write"
    }
    assert writes == {("build", "packages"), ("publish", "packages"), ("release", "contents")}


def test_the_release_builds_what_just_images_lists_for_both_platforms():
    release = load("release.yml")
    assert triggers(release) == {"push": {"tags": ["v*.*.*"]}}
    jobs = release["jobs"]
    assert jobs["gate"]["uses"] == "./.github/workflows/ci.yml"
    assert set(jobs["build"]["needs"]) == {"gate", "preflight"}
    text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    assert "just images | tail -n 1" in text
    assert '{arch: "amd64", runner: "ubuntu-24.04"}' in text
    assert '{arch: "arm64", runner: "ubuntu-24.04-arm"}' in text
    assert re.search(r"^images: tools$", JUSTFILE, re.MULTILINE)
    # The release notes link every published image
    for image in app.published_images():
        assert f"pkgs/container/{image['name']}" in text


def test_a_published_tag_is_never_pushed_again():
    text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    # Checked while picking the images to build, then again right before the tags are written
    assert 'bash .github/scripts/ghcr-tag-absent.sh "$image" "$tag"' in text
    assert 'bash .github/scripts/ghcr-tag-absent.sh "$IMAGE" "$TAG"' in text
    script = (ROOT / ".github" / "scripts" / "ghcr-tag-absent.sh").read_text(encoding="utf-8")
    assert "200) " in script and "404) " in script and "exit 2" in script


def test_the_registry_check_keeps_its_token_off_the_command_line():
    # A process's arguments are readable by every user of the runner (ps, /proc): the token and the
    # bearer it buys reach curl through a config on stdin only.
    script = (ROOT / ".github" / "scripts" / "ghcr-tag-absent.sh").read_text(encoding="utf-8")
    curls = [line for line in script.splitlines() if "curl " in line and not line.lstrip().startswith("#")]
    assert len(curls) == 2
    for line in curls:
        assert "-K -" in line
        assert not re.search(r"GITHUB_TOKEN|\$\{?token|-u |--user|Authorization", line), line


def test_the_gate_lints_the_workflows():
    ci = re.search(r"^ci: (.*)$", JUSTFILE, re.MULTILINE).group(1).split()
    assert "lint-workflows" in ci
    assert re.search(r'^actionlint_image := "rhysd/actionlint:[0-9.]+@sha256:[0-9a-f]{64}"$', JUSTFILE, re.MULTILINE)
