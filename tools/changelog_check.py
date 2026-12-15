"""Check the guide's changelog pages (wiki/guide/<lang>/changelog.md) against each other and the git tags.

Rules:

- Each page opens with its front matter (title, description, order), has no h1 and no raw HTML, and every `##` or
  `###` heading carries an explicit anchor, unique in the page.
- The French and English pages have the same sections and the same anchors.
- An optional `## Unreleased {#unreleased}` comes first, then `## X.Y.Z - YYYY-MM-DD {#vX-Y-Z}` sections, strictly
  descending by version, dates never increasing (two versions may share a date).
- Inside a section, the only groups are Breaking, New and Fixed, anchored `<section>-breaking`, `-new`, `-fixed`.
- Every `vX.Y.Z` git tag has its section, and every dated section from the oldest tag on has its tag (older
  versions, released before the tags were kept, are exempt).
- With no tag, the pages hold only Unreleased and the index pages say `status: Unreleased`; otherwise they say
  `status: Version <latest tag>`.

The tags come from `git tag`, or from the CHANGELOG_TAGS variable (white-space separated) when it is set: the recipe
reads them on the host, since a worktree's git folder is outside the folder the container mounts.

Run it from anywhere: `python tools/changelog_check.py [repository root]` (`just changelog-check`).
"""

import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LANGUAGES = ("fr", "en")
FRONT_MATTER_KEYS = ("title", "description", "order")
# Heading text of each group and of the Unreleased section, per language; the anchors are the same everywhere
GROUPS = {
    "en": {"breaking": "Breaking", "new": "New", "fixed": "Fixed"},
    "fr": {"breaking": "Changements incompatibles", "new": "Nouveautés", "fixed": "Corrections"},
}
UNRELEASED = {"en": "Unreleased", "fr": "Pas encore publié"}
TAGS_ENV = "CHANGELOG_TAGS"
TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
HEADING = re.compile(r"^(#+)\s+(.*?)\s*$")
ANCHORED = re.compile(r"^(.*?)\s+\{#([a-z0-9-]+)\}$")
VERSION_SECTION = re.compile(r"^(\d+)\.(\d+)\.(\d+) - (\d{4}-\d{2}-\d{2})$")
HTML = re.compile(r"<(?:[a-zA-Z][\w-]*|/[a-zA-Z][\w-]*|!--)[\s>/]")
FENCE = re.compile(r"^\s*(```|~~~)")
INLINE_CODE = re.compile(r"`[^`]*`")

Version = tuple[int, int, int]


class CheckError(Exception):
    """The check cannot run at all (git missing, not a checkout)."""


@dataclass
class Section:
    anchor: str
    version: Version | None = None  # None: Unreleased
    released: date | None = None
    groups: list[str] = field(default_factory=list)


@dataclass
class Page:
    sections: list[Section]
    anchors: list[str]


def version_text(version: Version) -> str:
    return ".".join(map(str, version))


def version_anchor(version: Version) -> str:
    return "v" + "-".join(map(str, version))


def parse_tags(names) -> list[Version]:
    """The vX.Y.Z tags among names, oldest first; other tags are ignored."""
    tags = []
    for name in names:
        found = TAG.match(name.strip())
        if found:
            tags.append(tuple(int(part) for part in found.groups()))
    return sorted(tags)


def read_tags(root: Path, environ=os.environ) -> list[Version]:
    """The release tags: from CHANGELOG_TAGS (white-space separated) when it is set, even empty, else from git."""
    if TAGS_ENV in environ:
        return parse_tags(environ[TAGS_ENV].split())
    return git_tags(root)


def git_tags(root: Path, git: str = "git") -> list[Version]:
    """The vX.Y.Z tags of the checkout at root, oldest first."""
    try:
        # safe.directory: the tool container's user does not own the mounted checkout
        result = subprocess.run(
            [git, "-c", "safe.directory=*", "tag", "--list"], cwd=root, capture_output=True, text=True, check=False
        )
    except FileNotFoundError as error:
        raise CheckError(
            f"git is not installed (or not on PATH): the check reads the release tags with it ({error})"
        ) from error
    if result.returncode != 0:
        raise CheckError(f"git tag failed in {root}, the check needs a git checkout: {result.stderr.strip()}")
    return parse_tags(result.stdout.splitlines())


def read_index_status(path: Path) -> str | None:
    front = front_matter(path.read_text(encoding="utf-8"))
    return None if front is None else front.get("status")


def front_matter(text: str) -> dict[str, str] | None:
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        return None
    values = {}
    for line in lines[1:]:
        if line == "---":
            return values
        key, sep, value = line.partition(":")
        if sep:
            values[key.strip()] = value.strip()
    return None


def body_lines(text: str):
    """Yield (line number, line, in a code block) for every line after the front matter."""
    lines = text.splitlines()
    start = 0
    if lines and lines[0] == "---":
        start = next((i + 1 for i, line in enumerate(lines[1:], 1) if line == "---"), len(lines))
    fenced = False
    for number, line in enumerate(lines[start:], start + 1):
        if FENCE.match(line):
            fenced = not fenced
            yield number, line, True
            continue
        yield number, line, fenced


def parse_page(text: str, lang: str, name: str, errors: list[str]) -> Page:
    """Read one changelog page; every rule broken inside the page goes to errors."""
    sections: list[Section] = []
    anchors: list[str] = []
    front = front_matter(text)
    if front is None:
        errors.append(f"{name}: no front matter (--- title, description, order ---)")
    else:
        for key in FRONT_MATTER_KEYS:
            if not front.get(key):
                errors.append(f"{name}: front matter lacks {key}")
    groups = GROUPS.get(lang, GROUPS["en"])
    unreleased = UNRELEASED.get(lang, UNRELEASED["en"])
    for number, line, code in body_lines(text):
        where = f"{name}:{number}"
        if code:
            continue
        if HTML.search(INLINE_CODE.sub("", line)):
            errors.append(f"{where}: raw HTML, the page is Markdown only")
        heading = HEADING.match(line)
        if not heading:
            continue
        level, title = len(heading.group(1)), heading.group(2)
        if level == 1:
            errors.append(f"{where}: h1 heading, the title comes from the front matter")
            continue
        if level > 3:
            errors.append(f"{where}: heading deeper than ###")
            continue
        anchored = ANCHORED.match(title)
        if not anchored:
            errors.append(f"{where}: heading without an explicit anchor {{#...}}")
            continue
        label, anchor = anchored.groups()
        if anchor in anchors:
            errors.append(f"{where}: anchor #{anchor} used twice")
        anchors.append(anchor)
        if level == 2:
            sections.append(parse_section(label, anchor, unreleased, where, errors))
            continue
        if not sections:
            errors.append(f"{where}: group heading before any section")
            continue
        section = sections[-1]
        kind = anchor.removeprefix(section.anchor + "-") if anchor.startswith(section.anchor + "-") else None
        if kind not in groups:
            errors.append(f"{where}: group #{anchor} is not {section.anchor}-breaking, -new or -fixed")
        elif label != groups[kind]:
            errors.append(f"{where}: group #{anchor} must be titled {groups[kind]!r}, not {label!r}")
        elif kind in section.groups:
            errors.append(f"{where}: group {groups[kind]!r} twice in #{section.anchor}")
        else:
            section.groups.append(kind)
    return Page(sections, anchors)


def parse_section(label: str, anchor: str, unreleased: str, where: str, errors: list[str]) -> Section:
    if anchor == "unreleased":
        if label != unreleased:
            errors.append(f"{where}: section #unreleased must be titled {unreleased!r}, not {label!r}")
        return Section(anchor)
    found = VERSION_SECTION.match(label)
    if not found:
        errors.append(f"{where}: section {label!r} is neither {unreleased!r} nor 'X.Y.Z - YYYY-MM-DD'")
        return Section(anchor)
    version = tuple(int(part) for part in found.groups()[:3])
    try:
        released = date.fromisoformat(found.group(4))
    except ValueError:
        errors.append(f"{where}: {found.group(4)} is not a valid date")
        released = None
    if anchor != version_anchor(version):
        errors.append(f"{where}: section {version_text(version)} must be anchored #{version_anchor(version)}")
    return Section(anchor, version, released)


def check_order(page: Page, name: str, errors: list[str]) -> None:
    previous: Section | None = None
    for index, section in enumerate(page.sections):
        if section.version is None:
            if section.anchor == "unreleased" and index != 0:
                errors.append(f"{name}: Unreleased must be the first section")
            continue
        if previous is not None:
            if section.version >= previous.version:
                errors.append(
                    f"{name}: {version_text(section.version)} comes after {version_text(previous.version)}:"
                    " versions must strictly descend"
                )
            if section.released and previous.released and section.released > previous.released:
                errors.append(
                    f"{name}: {version_text(section.version)} is dated after {version_text(previous.version)}:"
                    " dates must not increase"
                )
        previous = section


def check(root: Path, tags: list[Version]) -> list[str]:
    """Every rule broken by the guide under root, given the checkout's tags; empty when all is well."""
    errors: list[str] = []
    guide = root / "wiki" / "guide"
    pages: dict[str, Page] = {}
    for lang in LANGUAGES:
        path = guide / lang / "changelog.md"
        name = path.relative_to(root).as_posix()
        if not path.is_file():
            errors.append(f"{name}: missing")
            continue
        page = parse_page(path.read_text(encoding="utf-8"), lang, name, errors)
        check_order(page, name, errors)
        pages[lang] = page
    if len(pages) == len(LANGUAGES):
        reference, *others = LANGUAGES
        for lang in others:
            if pages[lang].anchors != pages[reference].anchors:
                missing = sorted(set(pages[reference].anchors) - set(pages[lang].anchors))
                extra = sorted(set(pages[lang].anchors) - set(pages[reference].anchors))
                errors.append(
                    f"{lang} and {reference} changelogs differ: missing in {lang} {missing}, extra in {lang} {extra}"
                    + ("" if missing or extra else ", same anchors in another order")
                )
    page = pages.get(LANGUAGES[0]) or next(iter(pages.values()), None)
    if page is not None:
        check_tags(page, tags, errors)
    expected = f"Version {version_text(tags[-1])}" if tags else "Unreleased"
    for lang in LANGUAGES:
        index = guide / lang / "index.md"
        status = read_index_status(index) if index.is_file() else None
        if status != expected:
            errors.append(f"{index.relative_to(root).as_posix()}: status is {status!r}, expected {expected!r}")
    return errors


def check_tags(page: Page, tags: list[Version], errors: list[str]) -> None:
    dated = [section.version for section in page.sections if section.version is not None]
    if not tags:
        if dated:
            errors.append(
                f"the changelog has dated sections ({', '.join(map(version_text, dated))}) but git shows no vX.Y.Z"
                " tag: fetch the tags (git fetch --tags, or a full clone), or keep only Unreleased before the first"
                " release"
            )
        return
    for tag in tags:
        if tag not in dated:
            errors.append(f"tag v{version_text(tag)} has no section in the changelog")
    for version in dated:
        if version >= tags[0] and version not in tags:
            errors.append(f"section {version_text(version)} has no tag v{version_text(version)}")


def main(argv: list[str]) -> int:
    root = Path(argv[1]).resolve() if len(argv) > 1 else ROOT
    try:
        tags = read_tags(root)
    except CheckError as error:
        print(f"changelog check: {error}", file=sys.stderr)
        return 2
    errors = check(root, tags)
    for error in errors:
        print(f"changelog check: {error}", file=sys.stderr)
    if errors:
        return 1
    latest = f"v{version_text(tags[-1])}" if tags else "no tag yet"
    print(f"changelog check: fr and en agree, every tag has its section ({latest})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
