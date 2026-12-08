from contextlib import chdir
from pathlib import Path
from textwrap import dedent, indent

from click import echo
from click_log import simple_verbosity_option
from cloup import Context, group, option, pass_context
from git.diff import Diff
from mitol.release_tools.apps import App, require_apps
from mitol.release_tools.changes import Changes
from mitol.release_tools.decorators import app_option, pass_app, pass_project
from mitol.release_tools.project import Project
from scriv.changelog import Fragment
from scriv.collect import collect
from scriv.create import create
from scriv.format import SectionDict
from scriv.scriv import Scriv


@group("changelog")
@pass_context
def changelog(ctx):
    """Manage application changelogs"""
    ctx.ensure_object(Project)


changelog.add_command(app_option(create))
changelog.add_command(app_option(collect))


@changelog.command("list")
@app_option
@pass_app
@pass_context
def list_all(_ctx: Context, app: App):
    """Print out the current set of changes"""
    scriv = Scriv()
    fragments = scriv.fragments_to_combine()

    if not fragments:
        echo("No changelog fragments present.")

    echo(f"Changelog fragments for {app.name}")
    for fragment in fragments:
        echo(fragment.path)


def _echo_change(change: Diff):
    """Echo the change to stdout"""

    line = [change.change_type, change.a_path]

    if change.renamed_file:
        line.extend(["->", change.b_path])

    echo(indent(" ".join(line), "\t"))


def _fragment_sections(scriv: Scriv, fragment: Fragment) -> SectionDict | None:
    """Return a fragment's sections, or None if scriv can't parse it

    scriv's reStructuredText parser asserts on headings it doesn't support, and
    `scriv collect` would fail on the same fragment, so it's reported by path
    rather than as a traceback.
    """
    try:
        return scriv.sections_from_fragment(fragment)
    except AssertionError:
        return None


def _report_empty_fragments(app: App) -> bool:
    """Report an app's changelog fragments that have no content or don't parse"""
    # Parsed as scriv would collect it, so a fragment left as the template
    # `changelog create` writes, all comments, counts as empty.
    with chdir(app.absolute_path):
        scriv = Scriv()
        parsed = [
            (fragment, _fragment_sections(scriv, fragment))
            for fragment in scriv.fragments_to_combine()
        ]

    unparseable = [fragment for fragment, sections in parsed if sections is None]
    empty_fragments = [fragment for fragment, sections in parsed if sections == {}]

    for heading, fragments in (
        ("could not be parsed by scriv", unparseable),
        ("have no content", empty_fragments),
    ):
        if fragments:
            echo(f"Changelog(s) are present in {app.relative_path} but {heading}:")
            for fragment in fragments:
                echo(f"\t{fragment.path}")
            echo("")

    return bool(unparseable or empty_fragments)


def _report_mixed_release(app: App, changes: Changes) -> bool:
    """Report an app whose release is being cut in the same PR as code changes"""
    if not (changes.has_changelog_md_changes and changes.has_code_changes):
        return False

    echo(
        f"CHANGELOG.md is being rewritten in {app.relative_path} alongside "
        "code changes:"
    )

    for change in changes.code_changes:
        _echo_change(change)

    echo(
        indent(
            "Cut the release in its own PR. Code changes ship with a\n"
            "changelog.d fragment; collecting those fragments into\n"
            "CHANGELOG.md is a separate change.",
            "\t",
        )
    )
    echo("")

    return True


@changelog.command()
@option(
    "-b",
    "--base",
    help="The base ref to diff against for changes.",
    default="origin/main",
)
@option(
    "-t",
    "--target",
    help="The target ref to diff against the base.",
    default="HEAD",
)
@simple_verbosity_option()
@pass_project
@pass_context
def check(ctx: Context, project: Project, base: str, target: str):
    """Check for missing changelogs"""
    base_commit = project.repo.commit(base)
    target_commit = project.repo.commit(target)

    is_error = False

    for app in require_apps(project):
        changes = app.get_changes(base_commit=base_commit, target_commit=target_commit)

        if changes.has_source_changes and not changes.has_entry_changes:
            echo(f"Changelog(s) are missing in {app.relative_path} for these changes:")
            for change in changes.source_changes:
                _echo_change(change)
            is_error = True
            echo("")
        elif (
            not changes.has_source_changes
            and not changes.has_top_level_dependency_changes
            and changes.has_new_changelogd_fragments
        ):
            echo(
                f"Changelog(s) are present in {app.relative_path} but there are no source changes:"  # noqa: E501
            )
            for change in changes.new_changelogd_fragments:
                _echo_change(change)
            is_error = True
            echo("")

        if _report_mixed_release(app, changes):
            is_error = True

        if _report_empty_fragments(app):
            is_error = True

    if is_error:
        ctx.exit(1)


@changelog.command("create-renovate")
@option(
    "-m",
    "--message",
    help="The message for the changelog line",
    required=True,
)
@pass_project
def create_renovate(project: Project, message: str):
    """Create a changelog for renovate"""
    for changed in project.repo.head.commit.diff(None):
        if not changed.a_path.endswith("pyproject.toml"):
            continue

        echo(f"Adding changelog for: {changed.a_path}")

        with chdir(Path(changed.a_path).parent):
            scriv = Scriv()
            frag = scriv.new_fragment()

            frag.content = dedent(
                f"""
                ### Changed

                - {message}"""
            )
            frag.write()
