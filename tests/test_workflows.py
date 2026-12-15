"""The published image and the GitHub Actions workflows: one image, built from the root, tagged with the release;
every action is pinned by its full commit, least privilege, GITHUB_TOKEN only."""

import fnmatch
import re
import subprocess
from pathlib import Path

import pytest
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


def ignored_patterns(root: Path) -> list[str]:
    """The plain patterns of the root .gitignore, without negations, comments or trailing slashes."""
    gitignore = root / ".gitignore"
    if not gitignore.is_file():
        return []
    lines = (line.strip() for line in gitignore.read_text(encoding="utf-8").splitlines())
    return [line.rstrip("/") for line in lines if line and not line.startswith(("#", "!"))]


def repository_files(root: Path, name: str) -> list[str]:
    """The files called `name` that git tracks or would track (not ignored), as sorted POSIX paths.

    Generated output (`just copy-check`, renders) is git-ignored and never counts. When git cannot read the
    checkout (a worktree mounted alone in the test container), walk the tree and skip every path the root
    .gitignore ignores instead.
    """
    # safe.directory: the tool container's user does not own the mounted checkout
    result = subprocess.run(
        ["git", "-c", "safe.directory=*", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if result.returncode == 0:
        names = (entry for entry in result.stdout.decode().split("\0") if entry)
        return sorted({entry for entry in names if Path(entry).name == name and (root / entry).is_file()})
    patterns = [*ignored_patterns(root), ".git"]
    found = []
    for path in root.rglob(name):
        parts = path.relative_to(root).parts
        if any(fnmatch.fnmatch(part, pattern) for part in parts for pattern in patterns):
            continue
        found.append(path.relative_to(root).as_posix())
    return sorted(found)


def write_tree_with_ignored_output(root: Path) -> None:
    (root / ".gitignore").write_text("# Render output\n.copy-check/\ngenerated/\n*.tmp\n!keep.tmp\n", encoding="utf-8")
    for relative in ("Dockerfile", ".copy-check/out/go2rtc/Dockerfile", "generated/Dockerfile", "a.tmp/Dockerfile"):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("FROM scratch\n", encoding="utf-8")


def test_repository_files_skip_ignored_output_without_git(tmp_path):
    write_tree_with_ignored_output(tmp_path)
    # tmp_path is no git checkout: the .gitignore walk answers
    assert repository_files(tmp_path, "Dockerfile") == ["Dockerfile"]


def test_repository_files_skip_ignored_output_with_git(tmp_path):
    write_tree_with_ignored_output(tmp_path)
    try:
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError) as error:
        pytest.skip(f"git is not available here: {error}")
    assert repository_files(tmp_path, "Dockerfile") == ["Dockerfile"]


def test_one_image_is_published_from_the_root():
    # One Dockerfile in the repository, at the root, and one image; git-ignored output does not count
    assert repository_files(ROOT, "Dockerfile") == ["Dockerfile"]
    assert app.PUBLISHED_IMAGES == {app.IMAGE: "."}
    assert app.IMAGE == f"{app.REGISTRY}/moonie-cams:{app.VERSION}"


def test_the_image_carries_the_release_version():
    assert app.published_images() == [
        {"image": f"{app.REGISTRY}/moonie-cams", "name": "moonie-cams", "tag": app.VERSION, "context": "."}
    ]


def test_the_rendered_compose_names_the_published_image(tmp_path):
    app.render(ROOT / "cameras.example.yaml", tmp_path, allow_placeholders=True, env={"CAMS_WEBHOOK_URL": ""})
    compose = yaml.safe_load((tmp_path / "compose.yml").read_text(encoding="utf-8"))
    services = compose["services"].values()
    assert {service["image"] for service in services} == {app.IMAGE}
    # Each service keeps the image's build folder, so compose builds what it cannot pull
    assert {service["build"] for service in services} == {"./image"}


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
    # The build context comes from `just images`: the repository root, where the one Dockerfile is
    assert 'docker buildx build "$CONTEXT"' in text
    assert re.search(r"^images: tools$", JUSTFILE, re.MULTILINE)
    # The release notes link every published image
    for image in app.published_images():
        assert f"pkgs/container/{image['name']}" in text


def test_a_published_tag_is_never_pushed_again():
    text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    # Every image carries the release's own tag: one already published fails the release, nothing is skipped
    assert "skipped" not in text and ".release" not in text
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


def test_the_guide_states_this_version():
    for lang in ("fr", "en"):
        text = (ROOT / "wiki" / "guide" / lang / "index.md").read_text(encoding="utf-8")
        assert f"\nstatus: Version {app.VERSION}\n" in text, lang


def test_the_gate_checks_the_changelog_with_every_tag():
    ci = re.search(r"^ci: (.*)$", JUSTFILE, re.MULTILINE).group(1).split()
    assert "changelog-check" in ci
    recipe = re.search(r"^changelog-check:.*\n((?:    .*\n)+)", JUSTFILE, re.MULTILINE).group(1).splitlines()
    # git is checked first, so a host without it fails on that line, not with an empty tag list
    guard = (
        'git --version >/dev/null 2>&1 || { echo "changelog-check: git is required to read the release tags" >&2;'
        " exit 2; }"
    )
    assert recipe[0].strip().lstrip("@") == guard
    tags = r'    .*-e CHANGELOG_TAGS="\$\(git tag --list\)" .*python tools/changelog_check\.py'
    assert re.fullmatch(tags, recipe[-1])


def test_every_job_running_the_gate_fetches_the_tags():
    # A shallow checkout has no tag: the changelog check would fail on every dated section
    gates = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job_name, job in (load(path.name).get("jobs") or {}).items():
            steps = job.get("steps") or []
            if not any(re.search(r"\bjust ci\b", step.get("run", "")) for step in steps):
                continue
            gates.append(f"{path.name}:{job_name}")
            checkouts = [step for step in steps if "actions/checkout" in step.get("uses", "")]
            assert checkouts, f"{path.name}:{job_name} runs just ci without a checkout"
            for checkout in checkouts:
                assert (checkout.get("with") or {}).get("fetch-depth") == 0, f"{path.name}:{job_name}"
    assert gates, "no workflow job runs just ci"
