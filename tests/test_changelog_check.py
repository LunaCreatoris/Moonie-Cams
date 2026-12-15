"""tools/changelog_check.py: the guide's changelog pages agree with each other and with the git tags."""

import shutil
import subprocess
from pathlib import Path

import pytest

import changelog_check

ROOT = Path(__file__).resolve().parent.parent

EN = """---
title: Changelog
description: What changed.
order: 8
---

Intro.

## Unreleased {#unreleased}

### New {#unreleased-new}

- Something.

## 2.1.0 - 2026-12-11 {#v2-1-0}

### Breaking {#v2-1-0-breaking}

- Do this.

### Fixed {#v2-1-0-fixed}

- Fixed `<project>` naming.

## 2.0.0 - 2026-12-11 {#v2-0-0}

### New {#v2-0-0-new}

- A thing.

```text
## Not a heading
<b>not html either</b>
```

## 1.0.0 - 2026-11-23 {#v1-0-0}

### New {#v1-0-0-new}

- First.
"""

FR = (
    EN.replace("title: Changelog", "title: Journal des versions")
    .replace("## Unreleased {", "## Pas encore publié {")
    .replace("### New {", "### Nouveautés {")
    .replace("### Breaking {", "### Changements incompatibles {")
    .replace("### Fixed {", "### Corrections {")
)

INDEX = "---\ntitle: App\ndescription: An app.\nstatus: {status}\norder: 4\n---\n\n## Text {{#text}}\n"
TAGS = [(2, 0, 0), (2, 1, 0)]


def write_guide(root: Path, en: str = EN, fr: str = FR, status: str = "Version 2.1.0") -> Path:
    for lang, text in (("en", en), ("fr", fr)):
        folder = root / "wiki" / "guide" / lang
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "changelog.md").write_text(text, encoding="utf-8")
        (folder / "index.md").write_text(INDEX.format(status=status), encoding="utf-8")
    return root


def errors_for(tmp_path: Path, tags=TAGS, **pages) -> list[str]:
    return changelog_check.check(write_guide(tmp_path, **pages), tags)


def both(old: str, new: str) -> dict:
    return {"en": EN.replace(old, new), "fr": FR.replace(old, new)}


def assert_one_error(errors: list[str], *words: str) -> None:
    assert errors, "expected an error"
    assert any(all(word in error for word in words) for error in errors), errors


def test_a_good_page_passes(tmp_path):
    assert errors_for(tmp_path) == []


def test_the_repository_changelog_passes():
    # The tags are read from git when the checkout has them; the pages must hold every one
    try:
        tags = changelog_check.git_tags(ROOT)
    except changelog_check.CheckError as error:
        pytest.skip(f"no git checkout to read the tags from: {error}")
    if not tags:
        pytest.skip("this clone has no tag (fetch them with git fetch --tags)")
    assert changelog_check.check(ROOT, tags) == []


def test_the_languages_must_have_the_same_anchors(tmp_path):
    fr = FR.replace("### Corrections {#v2-1-0-fixed}\n\n- Fixed `<project>` naming.\n", "")
    assert_one_error(errors_for(tmp_path, fr=fr), "changelogs differ", "v2-1-0-fixed")


def test_the_languages_must_have_the_same_order(tmp_path):
    fr = FR.replace("### Changements incompatibles {#v2-1-0-breaking}\n\n- Do this.\n\n", "")
    fr = fr.replace(
        "- Fixed `<project>` naming.\n",
        "- Fixed `<project>` naming.\n\n### Changements incompatibles {#v2-1-0-breaking}\n\n- Do this.\n",
    )
    assert_one_error(errors_for(tmp_path, fr=fr), "another order")


def test_a_missing_page_fails(tmp_path):
    write_guide(tmp_path)
    (tmp_path / "wiki" / "guide" / "fr" / "changelog.md").unlink()
    assert_one_error(changelog_check.check(tmp_path, TAGS), "fr/changelog.md", "missing")


def test_unreleased_must_come_first(tmp_path):
    block = "## Unreleased {#unreleased}\n\n### New {#unreleased-new}\n\n- Something.\n\n"
    en = EN.replace(block, "").replace("## 1.0.0", block + "## 1.0.0")
    fr_block = block.replace("Unreleased {", "Pas encore publié {").replace("New {", "Nouveautés {")
    fr = FR.replace(fr_block, "").replace("## 1.0.0", fr_block + "## 1.0.0")
    assert_one_error(errors_for(tmp_path, en=en, fr=fr), "Unreleased must be the first")


def test_versions_must_strictly_descend(tmp_path):
    assert_one_error(
        errors_for(tmp_path, **both("## 1.0.0 - 2026-11-23 {#v1-0-0}", "## 2.0.0 - 2026-11-23 {#v2-0-0}")),
        "strictly descend",
    )


def test_versions_out_of_order_fail(tmp_path):
    pages = both("## 2.1.0 - 2026-12-11 {#v2-1-0}", "## 1.5.0 - 2026-12-11 {#v1-5-0}")
    pages = {lang: text.replace("{#v2-1-0-", "{#v1-5-0-") for lang, text in pages.items()}
    assert_one_error(errors_for(tmp_path, tags=[(2, 0, 0)], **pages), "2.0.0 comes after 1.5.0", "strictly descend")


def test_dates_must_not_increase(tmp_path):
    assert_one_error(
        errors_for(tmp_path, **both("## 1.0.0 - 2026-11-23", "## 1.0.0 - 2026-12-24")), "dated after", "not increase"
    )


def test_an_invalid_date_fails(tmp_path):
    assert_one_error(errors_for(tmp_path, **both("## 1.0.0 - 2026-11-23", "## 1.0.0 - 2026-13-40")), "valid date")


def test_a_section_needs_its_version_anchor(tmp_path):
    assert_one_error(errors_for(tmp_path, **both("{#v1-0-0}", "{#first}")), "anchored #v1-0-0")


def test_a_section_title_must_be_a_version_or_unreleased(tmp_path):
    assert_one_error(errors_for(tmp_path, **both("## 1.0.0 - 2026-11-23 {#v1-0-0}", "## Old {#v1-0-0}")), "neither")


def test_only_breaking_new_and_fixed_groups(tmp_path):
    pages = {"en": EN.replace("### New {#v2-0-0-new}", "### Changed {#v2-0-0-changed}")}
    pages["fr"] = FR.replace("### Nouveautés {#v2-0-0-new}", "### Changed {#v2-0-0-changed}")
    assert_one_error(errors_for(tmp_path, **pages), "v2-0-0-changed", "breaking, -new or -fixed")


def test_a_group_title_must_match_its_language(tmp_path):
    fr = FR.replace("### Nouveautés {#v2-0-0-new}", "### New {#v2-0-0-new}")
    assert_one_error(errors_for(tmp_path, fr=fr), "fr/changelog.md", "'Nouveautés'")


def test_a_group_twice_fails(tmp_path):
    pages = both("### Fixed {#v2-1-0-fixed}", "### New {#v2-1-0-new}\n\n- One.\n\n### New {#v2-1-0-new}")
    pages["fr"] = FR.replace(
        "### Corrections {#v2-1-0-fixed}", "### Nouveautés {#v2-1-0-new}\n\n- Un.\n\n### Nouveautés {#v2-1-0-new}"
    )
    errors = errors_for(tmp_path, **pages)
    assert_one_error(errors, "used twice")
    assert_one_error(errors, "twice in #v2-1-0")


def test_every_heading_needs_an_anchor(tmp_path):
    assert_one_error(errors_for(tmp_path, **both("### New {#v1-0-0-new}", "### New")), "without an explicit anchor")


def test_no_h1_and_no_deep_heading(tmp_path):
    errors = errors_for(tmp_path, **both("Intro.\n", "# Changelog\n\n#### Deep {#deep}\n"))
    assert_one_error(errors, "h1")
    assert_one_error(errors, "deeper than ###")


def test_no_raw_html(tmp_path):
    assert_one_error(errors_for(tmp_path, **both("- First.", "- First.<br>")), "raw HTML")


def test_a_less_than_sign_before_a_letter_at_the_end_of_a_line_is_raw_html(tmp_path):
    # The rule is `<` followed by a letter or `/`, whatever comes after
    assert_one_error(errors_for(tmp_path, **both("- First.", "- First a <b")), "raw HTML")
    assert_one_error(errors_for(tmp_path, **both("- First.", "- First </")), "raw HTML")


def test_a_less_than_sign_before_anything_else_is_not_html(tmp_path):
    # `<!` is not followed by a letter or `/`, and inline code is never checked
    page = "- First <!-- c --> a < b, 1<2, `<b>` in code."
    assert errors_for(tmp_path, **both("- First.", page)) == []


def test_the_front_matter_is_required(tmp_path):
    errors = errors_for(tmp_path, **both("order: 8\n", ""))
    assert_one_error(errors, "lacks order")
    no_front = EN.split("---\n", 2)[2]
    assert_one_error(errors_for(tmp_path, en=no_front), "no front matter")


def test_the_languages_must_have_the_same_dates(tmp_path):
    fr = FR.replace("## 1.0.0 - 2026-11-23", "## 1.0.0 - 2026-11-22")
    assert_one_error(errors_for(tmp_path, fr=fr), "fr", "#v1-0-0", "2026-11-22", "2026-11-23")


def test_groups_must_come_in_order(tmp_path):
    # Fixed before Breaking, in both languages so that the outlines still agree
    pages = {}
    for lang, text, breaking, fixed in (
        ("en", EN, "### Breaking {#v2-1-0-breaking}", "### Fixed {#v2-1-0-fixed}"),
        ("fr", FR, "### Changements incompatibles {#v2-1-0-breaking}", "### Corrections {#v2-1-0-fixed}"),
    ):
        pages[lang] = text.replace(breaking, "@@").replace(fixed, breaking).replace("@@", fixed)
    assert_one_error(errors_for(tmp_path, **pages), "#v2-1-0-breaking", "breaking, new, fixed")


def test_a_section_without_a_group_fails(tmp_path):
    pages = both("### New {#v1-0-0-new}\n\n", "")
    pages["fr"] = FR.replace("### Nouveautés {#v1-0-0-new}\n\n", "")
    assert_one_error(errors_for(tmp_path, **pages), "#v1-0-0", "no group")


def test_the_page_title_is_fixed_per_language(tmp_path):
    fr = FR.replace("title: Journal des versions", "title: Changelog")
    assert_one_error(errors_for(tmp_path, fr=fr), "fr/changelog.md", "'Journal des versions'")


def test_the_front_matter_takes_known_keys_only(tmp_path):
    assert_one_error(errors_for(tmp_path, **both("order: 8\n", "order: 8\nauthor: x\n")), "unknown key", "author")


def test_the_front_matter_entries_are_one_line(tmp_path):
    pages = both("description: What changed.\n", "description: What\n  changed.\n")
    assert_one_error(errors_for(tmp_path, **pages), "not a one-line key: value")


def test_the_front_matter_must_open_the_page(tmp_path):
    assert_one_error(errors_for(tmp_path, en="\n" + EN), "en/changelog.md", "no front matter")


def test_the_languages_are_discovered_from_their_index(tmp_path):
    write_guide(tmp_path)
    # A folder without index.md is no language: it is ignored
    (tmp_path / "wiki" / "guide" / "assets").mkdir()
    assert changelog_check.check(tmp_path, TAGS) == []
    assert changelog_check.languages(tmp_path / "wiki" / "guide") == ["en", "fr"]


def test_a_language_with_an_index_but_no_changelog_fails(tmp_path):
    write_guide(tmp_path)
    folder = tmp_path / "wiki" / "guide" / "it"
    folder.mkdir()
    (folder / "index.md").write_text(INDEX.format(status="Version 2.1.0"), encoding="utf-8")
    assert_one_error(changelog_check.check(tmp_path, TAGS), "it/changelog.md", "missing")


def test_a_language_without_known_titles_fails(tmp_path):
    write_guide(tmp_path)
    folder = tmp_path / "wiki" / "guide" / "de"
    folder.mkdir()
    (folder / "index.md").write_text(INDEX.format(status="Version 2.1.0"), encoding="utf-8")
    (folder / "changelog.md").write_text(EN, encoding="utf-8")
    assert_one_error(changelog_check.check(tmp_path, TAGS), "no titles known for de")


def test_a_guide_without_any_language_fails(tmp_path):
    (tmp_path / "wiki" / "guide").mkdir(parents=True)
    assert_one_error(changelog_check.check(tmp_path, []), "no language folder")


def test_every_tag_needs_its_section(tmp_path):
    assert_one_error(errors_for(tmp_path, tags=[*TAGS, (2, 2, 0)]), "tag v2.2.0 has no section")


def test_every_dated_section_from_the_oldest_tag_needs_its_tag(tmp_path):
    errors = errors_for(tmp_path, tags=[(2, 0, 0)], status="Version 2.0.0")
    assert errors == ["section 2.1.0 has no tag v2.1.0"]


def test_sections_older_than_the_oldest_tag_are_exempt(tmp_path):
    # 1.0.0 has no tag, but it is older than v2.0.0, the oldest tag
    assert errors_for(tmp_path, tags=TAGS) == []


def test_the_index_states_the_latest_tag(tmp_path):
    errors = errors_for(tmp_path, status="Version 2.0.0")
    assert len(errors) == 2
    assert_one_error(errors, "fr/index.md", "'Version 2.1.0'")
    assert_one_error(errors, "en/index.md", "'Version 2.1.0'")


def test_no_tag_allows_only_unreleased(tmp_path):
    only_unreleased_en = EN.split("## 2.1.0")[0]
    only_unreleased_fr = FR.split("## 2.1.0")[0]
    assert errors_for(tmp_path, tags=[], en=only_unreleased_en, fr=only_unreleased_fr, status="Unreleased") == []


def test_no_tag_needs_the_unreleased_status(tmp_path):
    errors = errors_for(
        tmp_path, tags=[], en=EN.split("## 2.1.0")[0], fr=FR.split("## 2.1.0")[0], status="Version 1.0.0"
    )
    assert_one_error(errors, "en/index.md", "'Unreleased'")


def test_dated_sections_without_any_tag_fail_clearly(tmp_path):
    errors = errors_for(tmp_path, tags=[], status="Unreleased")
    assert errors == [
        "the changelog has dated sections (2.1.0, 2.0.0, 1.0.0) but git shows no vX.Y.Z tag: fetch the tags"
        " (fetch-depth: 0, git fetch --tags), or keep only Unreleased before the first release"
    ]


def test_the_tags_can_come_from_the_environment(tmp_path):
    environ = {"CHANGELOG_TAGS": "v2.1.0\nv2.0.0 other v1.0 v10.0.0"}
    assert changelog_check.read_tags(tmp_path, environ) == [(2, 0, 0), (2, 1, 0), (10, 0, 0)]
    # Set but empty: no tag, git is not asked
    assert changelog_check.read_tags(tmp_path, {"CHANGELOG_TAGS": ""}) == []


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "safe.directory=*", *args], cwd=cwd, check=True, capture_output=True)


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_tags_are_read_from_git(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "c")
    for tag in ("v2.1.0", "v1.0.0", "v10.0.0", "not-a-version", "v2.0", "v2.0.0-rc1"):
        git(tmp_path, "tag", tag)
    assert changelog_check.git_tags(tmp_path) == [(1, 0, 0), (2, 1, 0), (10, 0, 0)]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_a_folder_that_is_no_checkout_fails_clearly(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    with pytest.raises(changelog_check.CheckError, match="needs a git checkout"):
        changelog_check.git_tags(tmp_path)


def test_a_missing_git_fails_clearly(tmp_path):
    with pytest.raises(changelog_check.CheckError, match="git is not installed"):
        changelog_check.git_tags(tmp_path, git="git-that-does-not-exist")


def test_main_reports_and_exits(tmp_path, monkeypatch, capsys):
    write_guide(tmp_path, status="Version 2.0.0")
    monkeypatch.delenv("CHANGELOG_TAGS", raising=False)
    monkeypatch.setattr(changelog_check, "git_tags", lambda root: TAGS)
    assert changelog_check.main(["changelog_check.py", str(tmp_path)]) == 1
    assert "expected 'Version 2.1.0'" in capsys.readouterr().err
    write_guide(tmp_path)
    assert changelog_check.main(["changelog_check.py", str(tmp_path)]) == 0
    assert "v2.1.0" in capsys.readouterr().out


def test_main_exits_2_when_git_cannot_run(tmp_path, monkeypatch, capsys):
    def fail(root):
        raise changelog_check.CheckError("git is not installed")

    monkeypatch.delenv("CHANGELOG_TAGS", raising=False)
    monkeypatch.setattr(changelog_check, "git_tags", fail)
    assert changelog_check.main(["changelog_check.py", str(tmp_path)]) == 2
    assert "git is not installed" in capsys.readouterr().err
