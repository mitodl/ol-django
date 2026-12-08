"""What `changelog check` accepts as a change's changelog entry"""

from contextlib import chdir

import pytest
from click.testing import CliRunner
from git import Repo
from mitol.release_tools.cli import cli
from mitol.release_tools.project import Project
from scriv.scriv import Scriv

from tests.release_tools.conftest import add_package, write


@pytest.fixture
def alpha(repo_root):
    """Commit a package with one fragment already on main"""
    package = add_package(
        repo_root, "alpha", dist_name="mitol-alpha", version="2026.1.1", module="alpha"
    )
    write(package / "changelog.d" / "scriv.ini", "[scriv]\nformat = md\n")
    write(package / "changelog.d" / "20260101_existing.md", "- An earlier change.\n")
    repo = Repo(repo_root)
    repo.git.add(A=True)
    repo.index.commit("base")

    return package


def check_after(repo_root, change):
    """Commit a change, then run `changelog check` over it"""
    repo = Repo(repo_root)
    base = repo.head.commit
    change()
    repo.git.add(A=True)
    repo.index.commit("change")

    return CliRunner().invoke(
        cli, ["changelog", "check", "-b", base.hexsha, "-t", "HEAD"], obj=Project()
    )


def edit_code(package):
    write(package / "alpha" / "api.py", "x = 1\n")


def test_a_code_change_with_a_fragment_passes(repo_root, alpha):
    def change():
        edit_code(alpha)
        write(alpha / "changelog.d" / "20260102_api.md", "- Adds the API.\n")

    result = check_after(repo_root, change)

    assert result.exit_code == 0, result.output


def test_deleting_a_fragment_is_not_an_entry(repo_root, alpha):
    """Otherwise a code change passes by removing someone else's fragment"""

    def change():
        edit_code(alpha)
        (alpha / "changelog.d" / "20260101_existing.md").unlink()

    result = check_after(repo_root, change)

    assert result.exit_code == 1
    assert "Changelog(s) are missing" in result.output


def test_a_release_still_deletes_its_fragments(repo_root, alpha):
    """Collecting fragments into CHANGELOG.md deletes them, and must pass"""

    def release():
        pyproject = alpha / "pyproject.toml"
        pyproject.write_text(pyproject.read_text().replace("2026.1.1", "2026.1.2"))
        write(alpha / "alpha" / "__init__.py", '__version__ = "2026.1.2"\n')
        write(alpha / "CHANGELOG.md", "# Changelog\n\n- An earlier change.\n")
        (alpha / "changelog.d" / "20260101_existing.md").unlink()

    result = check_after(repo_root, release)

    assert result.exit_code == 0, result.output


def test_an_unedited_template_is_empty(repo_root, alpha):
    """The fragment `changelog create` writes is all comments until edited"""

    def change():
        edit_code(alpha)
        with chdir(alpha):
            fragment = Scriv().new_fragment()
        write(alpha / "changelog.d" / "20260102_api.md", fragment.content)

    result = check_after(repo_root, change)

    assert result.exit_code == 1
    assert "have no content" in result.output
    assert "20260102_api.md" in result.output


def test_renaming_a_fragment_is_not_an_entry(repo_root, alpha):
    """Git reports a pure move as a rename, not a delete and an add"""

    def change():
        edit_code(alpha)
        changelog_d = alpha / "changelog.d"
        (changelog_d / "20260101_existing.md").rename(changelog_d / "20260102_api.md")

    result = check_after(repo_root, change)

    assert result.exit_code == 1
    assert "Changelog(s) are missing" in result.output


def test_an_unparseable_fragment_is_reported(repo_root, alpha):
    """Scriv's rst parser asserts on unsupported headings; report the file instead"""

    def change():
        edit_code(alpha)
        write(
            alpha / "changelog.d" / "20260102_api.rst",
            "Title\n=====\nSub\n-----\nbody\n=====\n",
        )

    result = check_after(repo_root, change)

    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "could not be parsed by scriv" in result.output
    assert "20260102_api.rst" in result.output
    assert "have no content" not in result.output


def test_converting_a_fragment_is_not_an_entry(repo_root, alpha):
    """A rewrite past git's rename threshold shows as a deletion and an addition"""

    def change():
        edit_code(alpha)
        changelog_d = alpha / "changelog.d"
        (changelog_d / "20260101_existing.md").unlink()
        write(
            changelog_d / "20260101_existing.rst",
            "Changed\n-------\n\n- A wholly different wording.\n",
        )

    result = check_after(repo_root, change)

    assert result.exit_code == 1
    assert "Changelog(s) are missing" in result.output
