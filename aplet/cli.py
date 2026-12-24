from argparse import ArgumentParser, RawDescriptionHelpFormatter
from contextlib import contextmanager
import logging
from pathlib import Path
import sys

import yaml

from rich.console import Console
from rich.logging import RichHandler
from rich.text import Text

from . import doctor
from . import jsonout
from . import listing
from . import render
from . import runs
from . import sysinfo
from . import utils as ut
from .inventory import (
    CHANGED,
    AppInventory,
    ConfirmationUnavailable,
    InstallPlan,
    describe_repeated_key,
    is_inventory_file,
)
from .inventory_file import InventoryFile
from .patterns import parse_patterns
from .outcomes import EXIT_CODES, CANCELLED


logger = ut.get_logger(__name__)
EDIT_CANCELLED = 130
NEEDS_YES = 'confirmation requires an interactive terminal or --yes'
INVENTORY: AppInventory | None = None


def initialize_runtime(
    load_inventory: bool = True,
    log_level: str = 'INFO',
    *,
    log_stream=None,
    strict_config: bool = True,
    load_config: bool = True,
    console: bool = True,
) -> AppInventory | None:
    """Configure logging, load the config, and optionally load the inventory.

    Args:
        load_inventory: Load the combined inventory into ``INVENTORY``.
        log_level: Root log level name.
        log_stream: Console log stream; ``None`` keeps the default (stdout).
        strict_config: When false, a config file that fails to load is
            tolerated and left unloaded instead of raising.
        load_config: When false, the config is not loaded at all, so a
            broken config file cannot stop the command (``aplet conf``).
        console: When false, no console log handler is installed (the TUI
            shows messages itself); the diagnostic log is still written.

    Raises:
        ConfigError: The config file is invalid and ``strict_config`` is true.
    """
    global INVENTORY
    if console:
        ut.configure_logging(level=log_level, stream=log_stream)
    else:
        ut.configure_logging(level=log_level, stream=log_stream, console=False)
    if not load_config:
        return INVENTORY
    if not ut.Config.data:
        try:
            ut.Config.load()
        except ut.ConfigError:
            if strict_config:
                raise
    for message in ut.Config.load_warnings:
        logger.warning(message)
    for _key, problem, hint in ut.Config.obsolete_key_notes():
        logger.warning(f"{problem}. {hint}")
    if load_inventory and INVENTORY is None:
        with _busy('Loading inventory…'):
            INVENTORY = AppInventory().load()
    return INVENTORY


def _is_utf(encoding: str | None) -> bool:
    return (encoding or '').lower().replace('-', '').replace('_', '').startswith('utf')


def _spinner_for(console: Console) -> str:
    """Return the spinner ``console`` can draw: braille dots on UTF consoles, ``-\\|/`` otherwise."""
    return 'dots' if _is_utf(console.encoding) else 'line'


def tolerate_unencodable_output() -> None:
    """Print ``?`` for characters standard output and error cannot encode, instead of failing.

    A redirected stream or a legacy console on Windows encodes in the local
    code page (such as cp1252), which lacks symbols Aplet prints (spinners,
    marks, icons). UTF streams are left unchanged.
    """
    for stream in (sys.stdout, sys.stderr):
        if stream is None or _is_utf(getattr(stream, 'encoding', None)):
            continue
        try:
            stream.reconfigure(errors='replace')
        except (AttributeError, ValueError, OSError):
            pass


@contextmanager
def _busy(message: str):
    """Show a transient spinner while slow work runs.

    The spinner uses the console of the log handler, so log lines emitted
    meanwhile print cleanly above it, and it follows the log stream (standard
    error with ``--json``). It is only shown when that stream is a terminal,
    and is drawn in ASCII when the terminal cannot encode Unicode.
    """
    handler = next((h for h in logging.getLogger().handlers if isinstance(h, RichHandler)), None)
    console = handler.console if handler is not None else Console(stderr=True)
    if not console.is_terminal:
        yield
        return
    with console.status(message, spinner=_spinner_for(console)):
        yield


def _require_terminal() -> bool:
    """Return whether stdin and stdout are interactive terminals, reporting when they are not."""
    if sys.stdin.isatty() and sys.stdout.isatty():
        return True
    logger.error('Editing needs an interactive terminal; run the command without redirecting input or output')
    return False


def _plan_confirmation(args, verb: str):
    """Return the callback that asks the user to approve an install or uninstall plan.

    The renderer has already shown the planned apps (``Targets (N): …``)
    and any provider uninstall warning; the callback asks one yes/no
    question, yes by default, or no by default when the plan has that
    warning. Without an interactive terminal, or with ``--json``, it raises
    :class:`ConfirmationUnavailable`: such runs need ``--yes``.
    """
    interactive = sys.stdin.isatty() and not getattr(args, 'json', False)

    def confirm(plan: InstallPlan) -> bool:
        if not interactive:
            raise ConfirmationUnavailable(NEEDS_YES)
        if plan.warning:
            answer = logger.prompt(f"Confirm {len(plan.entries)} {verb}? [y/N]:").strip().lower()
            return answer in {'y', 'yes'}
        answer = logger.prompt(f"Confirm {len(plan.entries)} {verb}? [Y/n]:").strip().lower()
        return answer in {'', 'y', 'yes'}

    return confirm


def _render_options(args) -> render.Options:
    """Return what the install display shows for ``-v``/``-q`` and the ``OUTPUT_LINES`` setting."""
    return render.Options(
        verbose=getattr(args, 'verbose', 0) > 0,
        quiet=getattr(args, 'quiet', False),
        lines=ut.Config.data.get('OUTPUT_LINES') or ut.Config.DEFAULT_OUTPUT_LINES,
    )


def _run_apps(args, command: str, runner) -> int:
    """Run an install or uninstall inside a session and show it; with ``--json``, print its result.

    The session log records the run; the renderer chosen by
    :func:`aplet.render.choose` shows it and ends with the summary. The
    elevation credential obtained for the run (``sudo`` or ``doas``, see
    :mod:`aplet.elevation`) is released when it ends.

    Args:
        command: ``install`` or ``uninstall``.
        runner: Called with the ``prepare`` hook inside the run; returns the
            :class:`aplet.outcomes.RunResult`.

    Returns:
        The command's exit status (0 completed, 1 failed, 130 cancelled).
    """
    result = runs.execute(
        command,
        runner,
        inventory=INVENTORY,
        sinks=[render.choose(command, json=getattr(args, 'json', False), options=_render_options(args))],
    )
    if getattr(args, 'json', False):
        jsonout.emit(jsonout.envelope(command, result.status, result.to_dict(), result.log_path))
    return result.exit_code


def _report_not_saved() -> int:
    logger.warning('Edit cancelled; no changes were saved')
    return EDIT_CANCELLED


def _print_effective_config() -> int:
    """Print every setting with its value and origin; return the exit status."""
    try:
        settings = ut.Config.effective_settings()
    except ut.ConfigError as exc:
        _report_config_error(exc)
        return 1
    for message in ut.Config.load_warnings:
        logger.warning(message)
    width = max(len(key) for key, _, _ in settings)
    for key, value, origin in settings:
        print(f"{ut.Display.color_key(key.ljust(width))}  {_format_setting(value)}  {ut.Display.color_dim(f'({origin})')}")
    return 0


def _format_setting(value) -> str:
    if isinstance(value, Path):
        value = ut.Config._display_path(value)
    return yaml.safe_dump(value, default_flow_style=True, width=10**6).strip().removesuffix('...').strip()


def _report_config_error(exc: ut.ConfigError) -> None:
    logger.error(f"Invalid config file '{ut.Config._display_path(exc.path)}': {exc.reason}")
    logger.info('Fix it with: aplet conf')


def _handle_conf(args) -> int:
    if args.read_only:
        return _print_effective_config()
    if not _require_terminal():
        return 1
    if ut.Config.edit() == 'cancelled':
        return _report_not_saved()
    logger.success(f"Saved '{ut.Config._display_path(ut.Config.FILE)}'")
    _check_saved_config()
    return 0


def _check_saved_config() -> None:
    """Load the saved config and the catalog, and warn about filter and hidden patterns that match no app."""
    try:
        ut.Config.load()
    except ut.ConfigError as exc:
        _report_config_error(exc)
        return
    for message in ut.Config.load_warnings:
        logger.warning(message)
    with _busy('Loading inventory…'):
        inventory = AppInventory().load()
    _warn_unmatched_patterns(inventory)
    for pattern in inventory.hidden_unmatched:
        logger.warning(f"Hidden pattern '{pattern}' matches no app")


def _log_level_from_verbosity(verbosity: int) -> str:
    if verbosity <= 0:
        return 'INFO'
    if verbosity == 1:
        return 'DEBUG'
    return 'TRACE'


def _add_inventory_target_argument(parser: ArgumentParser) -> None:
    parser.add_argument(
        '--inventory',
        dest='inventory_path',
        metavar='PATH',
        help='modify this local inventory file instead of your user inventory',
    )


def _add_no_legend_argument(parser: ArgumentParser) -> None:
    parser.add_argument(
        '--no-legend',
        action='store_true',
        help='leave out the Legend panel that explains the markers shown (printed only in a terminal)',
    )


def _add_listing_arguments(parser: ArgumentParser) -> None:
    """Add the display options shared by ``inv list`` and ``inv search``."""
    view = parser.add_mutually_exclusive_group()
    view.add_argument(
        '-A',
        '--all-methods',
        action='store_true',
        help='replace METHOD with METHODS (usable here, in preference order) and UNAVAILABLE METHODS',
    )
    view.add_argument(
        '-d',
        '--details',
        action='store_true',
        help=(
            'show one block per app: installed state, installed versions, methods, versions, managers, '
            'installers, uninstallers, post-install scripts, probes, dependencies, provides, preference, '
            'category, tags, commands, and source'
        ),
    )
    parser.add_argument(
        '-V',
        '--installed-versions',
        action='store_true',
        help=(
            'add the INSTALLED VERSION column: the version found on this host (not the declared '
            'versions), +N when other managers also have the app, ? when unknown; asks every '
            'package manager, so it can be slower. With --json, adds installed_versions'
        ),
    )
    parser.add_argument(
        '-i',
        '--icons',
        action='store_true',
        help='add the ICON column',
    )
    _add_no_legend_argument(parser)
    parser.add_argument(
        '--json',
        action='store_true',
        help='print the apps as one JSON document; display options other than -V do not change it',
    )


def cli_parser() -> ArgumentParser:
    parser = ArgumentParser(
        prog='aplet',
        description=(
            'Manage apps from your inventory. List, search, install, uninstall, '
            'or edit app definitions and config. Without a command, in an '
            'interactive terminal, open the terminal UI (TUI).'
        ),
        epilog=(
            'Examples:\n'
            '  aplet                       # open the TUI\n'
            '  aplet inventory\n'
            '  aplet inventory search -n firefox neovim\n'
            '  aplet inventory show firefox\n'
            '  aplet install firefox\n'
            '  aplet uninstall firefox\n'
            '  aplet info\n'
            '  aplet doctor\n'
            '  aplet conf --read-only'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        '--version',
        action='version',
        version=ut.aplet_version() or 'unknown',
        help='print the Aplet version and exit',
    )
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument(
        '-v',
        '--verbose',
        action='count',
        default=0,
        help='increase log verbosity: -v for DEBUG, -vv for TRACE; install and uninstall keep every command output line on screen',
    )
    verbosity.add_argument(
        '-q',
        '--quiet',
        action='store_true',
        help='install and uninstall show only the progress and the summary',
    )
    subparsers = parser.add_subparsers(dest='cmd', required=False, title='commands')

    install_parser = subparsers.add_parser(
        'install',
        help='install apps from the inventory',
        description=(
            'Install one or more apps by inventory name. Write APP@VERSION to '
            'install a specific version; without it, the app\'s default version '
            '(latest unless the inventory sets another) is installed. You can '
            'override the installer backend or use a virtual environment for '
            'Python installs.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet install firefox\n'
            '  aplet install firefox neovim\n'
            '  aplet install nodejs@20 httpie@3.2.4\n'
            '  aplet install --force --yes nodejs@20     # downgrade without asking\n'
            '  aplet install --yes --json tmux          # for scripts and agents\n'
            '  aplet install poetry --installer pip\n'
            '  aplet install black --venv .venv'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    install_parser.add_argument(
        'targets',
        nargs='+',
        metavar='TARGET',
        help='inventory app name(s) to install, optionally as APP@VERSION',
    )
    install_parser.add_argument(
        '-i', '--installer', help='use a specific installer backend'
    )
    install_parser.add_argument(
        '-f', '--force', action='store_true',
        help='reinstall installed apps, and allow version downgrades and switches whose direction is unknown',
    )
    install_parser.add_argument(
        '-y', '--yes', action='store_true',
        help='approve the plan without asking (required without an interactive terminal)',
    )
    install_parser.add_argument(
        '--fail-fast', action='store_true', help='stop at the first app that fails'
    )
    install_parser.add_argument(
        '--json', action='store_true', help='print the result as one JSON document (needs --yes)'
    )
    install_parser.add_argument(
        '-n', '--needed', action='store_true', help='install missing dependencies and missing package managers before installing targets'
    )
    install_parser.add_argument(
        '--venv', help='use this virtual environment for Python installs'
    )

    uninstall_parser = subparsers.add_parser(
        'uninstall',
        help='uninstall apps from the inventory',
        description=(
            'Uninstall one or more apps by inventory name, whatever version is '
            'installed (targets take no @VERSION). Some backends can also '
            'remove the related repository definition. Uninstalling an app '
            'that provides a package manager (rustup provides cargo) first '
            'uninstalls the apps installed through that manager, after a '
            'warning whose question defaults to no.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet uninstall firefox\n'
            '  aplet uninstall firefox neovim\n'
            '  aplet uninstall my-python-tool --venv .venv\n'
            '  aplet uninstall vscode --remove-repo'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    uninstall_parser.add_argument(
        'targets',
        nargs='+',
        metavar='TARGET',
        help='inventory app name(s) to uninstall',
    )
    uninstall_parser.add_argument(
        '-r',
        '--remove-repo',
        action='store_true',
        help='also remove the repository definition when supported',
    )
    uninstall_parser.add_argument(
        '--venv', help='use this virtual environment for Python installs'
    )
    uninstall_parser.add_argument(
        '-y', '--yes', action='store_true',
        help=(
            'approve the removal without asking, including the apps uninstalled first because a '
            'provider of their package manager is removed (required without an interactive terminal)'
        ),
    )
    uninstall_parser.add_argument(
        '--json', action='store_true', help='print the result as one JSON document (needs --yes)'
    )

    inv_parser = subparsers.add_parser(
        'inventory',
        aliases=['inv'],
        help='list, search, show, or modify the inventory',
        description=(
            'List inventory entries, search by name/category/tag, show the details '
            'of named apps, modify your '
            'inventory, or manage inventory sources. Apps from every source and '
            'from your user inventory are combined. With no subcommand, the '
            'installed apps are listed, as with `aplet inventory list`.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inventory\n'
            '  aplet inventory list\n'
            '  aplet inventory search -n firefox neovim\n'
            '  aplet inventory search -c "dev > editors" -t favorite\n'
            '  aplet inventory show firefox\n'
            '  aplet inventory overrides\n'
            "  aplet inventory hide 'tag:games'\n"
            '  aplet inventory rm firefox\n'
            '  aplet inventory add --source ./apps/firefox.yml\n'
            '  aplet inventory new ~/shared/alice.yml\n'
            '  aplet inventory source add alice ~/shared/alice.yml\n'
            '  aplet inventory source list'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    inv_subparsers = inv_parser.add_subparsers(
        dest='inv_cmd', required=False, title='inventory commands'
    )

    inv_list_parser = inv_subparsers.add_parser(
        'list',
        help='list installed apps (all apps with --all)',
        # '--installed' (a removed option) must not abbreviate '--installed-versions'.
        allow_abbrev=False,
        description=(
            'List the installed apps: catalog apps detected as installed on this host, '
            'whether or not Aplet installed them. With --all, list every catalog app.\n'
            '\n'
            'The table shows NAME and METHOD: the method `aplet uninstall` would use '
            'for an installed app (the recorded install method when known), or the '
            'method `aplet install` would use otherwise; `none` when Aplet would use '
            'none. -V/--installed-versions adds the versions found on this host, '
            'unlike the declared versions of --details. Custom installers and uninstallers are written x:NAME; a manager '
            'Aplet installs first is written +NAME. Apps recorded as installed that '
            'no inventory defines anymore (orphaned apps) are named after the table. '
            'Apps hidden with HIDDEN_APPS (`aplet inv hide`) are left out and counted '
            'in a note; --hidden lists only them, with the pattern that hides each one.\n'
            '\n'
            'When standard output is not a terminal, each app is one line of '
            'tab-separated cells, without header or colors.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inventory list\n'
            '  aplet inventory list --all\n'
            '  aplet inventory list --all --all-methods --icons\n'
            '  aplet inventory list --details\n'
            '  aplet inventory list -V\n'
            '  aplet inventory list --hidden --all\n'
            '  aplet inventory list --json\n'
            '  aplet inv list --all | cut -f2'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    inv_list_parser.add_argument(
        '-a',
        '--all',
        action='store_true',
        help='list every catalog app and add the status column (● installed, ○ not installed)',
    )
    inv_list_parser.add_argument(
        '--hidden',
        action='store_true',
        help='list only the apps HIDDEN_APPS hides, with the HIDDEN BY column',
    )
    _add_listing_arguments(inv_list_parser)

    inv_search_parser = inv_subparsers.add_parser(
        'search',
        help='search inventory entries',
        # '--installed' (a removed option) must not abbreviate '--installed-versions'.
        allow_abbrev=False,
        description=(
            'Search apps by partial name, category path prefix, or tags. Matches are '
            'shown in the table of `aplet inventory list --all`, with the status column.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inventory search -n http\n'
            '  aplet inventory search -c "dev > editors"\n'
            '  aplet inventory search -t recommended favorite --show-tags\n'
            '  aplet inventory search -n code -t favorite --exclusive\n'
            '  aplet inv search -d -n sublime'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    _add_listing_arguments(inv_search_parser)
    inv_search_parser.add_argument(
        '--show-tags',
        action='store_true',
        help='add the TAGS column',
    )
    inv_search_parser.add_argument(
        '-n',
        '--name',
        nargs='+',
        metavar='APP',
        help='search inventory entries by partial app name or candidate',
    )
    inv_search_parser.add_argument(
        '-c',
        '--category',
        nargs='+',
        metavar='CAT',
        help='search inventory entries by category path prefix, e.g. "dev > editors"',
    )
    inv_search_parser.add_argument(
        '-t',
        '--tags',
        nargs='+',
        metavar='TAG',
        help='search inventory entries by tags',
    )
    inv_search_parser.add_argument(
        '-e',
        '--exclusive',
        action='store_true',
        help='require all provided filter groups to match',
    )

    inv_show_parser = inv_subparsers.add_parser(
        'show',
        help='show the details of named apps',
        description=(
            'Show one detail block per named app, in the order given. Names match '
            'app names exactly (use `aplet inventory search` for partial matches).\n'
            '\n'
            'The block has the lines of `aplet inventory list --details` plus `managed`: '
            '`yes` and what Aplet recorded when it installed the app (method, package, '
            'version, venv, and the inventory layer it came from); `no (installed outside '
            'Aplet)` for an installed app Aplet has no install record of; `no` otherwise. The '
            '`installed_versions` line that follows lists the versions found on this host '
            'by every package manager (or the app\'s version_check command). An orphaned '
            'app (recorded as installed but defined by no inventory) gets a short block '
            'with its record.\n'
            '\n'
            'An unknown name is reported with up to five suggestions from a partial-name '
            'search; the other names are still shown and the exit status is 1.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inventory show git\n'
            '  aplet inventory show tmux neovim --icons\n'
            '  aplet inv show nodejs --json'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    inv_show_parser.add_argument('names', nargs='+', metavar='NAME', help='exact inventory app name(s)')
    inv_show_parser.add_argument('-i', '--icons', action='store_true', help="show each app's icon before its name")
    _add_no_legend_argument(inv_show_parser)
    inv_show_parser.add_argument(
        '--json',
        action='store_true',
        help='print the apps as one JSON document; --icons does not change it',
    )

    inv_overrides_parser = inv_subparsers.add_parser(
        'overrides',
        help='review the apps your user inventory overrides',
        description=(
            'List every app your user inventory defines that a registered source also '
            'defines (a user override), with each hidden source and whether its definition '
            'is unchanged or changed since Aplet first saw your override. For a changed '
            'definition, the install methods it offers on this host are shown. An app '
            'installed with a custom installer that only your definition provides is '
            'pointed out.\n'
            '\n'
            'After reviewing, mark overrides as reviewed with --reviewed: the named ones, '
            'or every changed one when no name is given.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inventory overrides\n'
            '  aplet inventory overrides --reviewed docker\n'
            '  aplet inventory overrides --reviewed'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    inv_overrides_parser.add_argument(
        '--reviewed',
        nargs='*',
        metavar='NAME',
        help='mark the named overrides, or every changed one, as reviewed',
    )

    inv_hide_parser = inv_subparsers.add_parser(
        'hide',
        help='hide apps from listings and searches',
        description=(
            'Add app patterns to HIDDEN_APPS in your config file. Hidden apps are left out '
            'of `aplet inv list` and `aplet inv search`, but stay in the catalog: they still '
            'install, satisfy dependencies, and receive updates from their inventory. '
            'Patterns are app names (with *, ?, [...]), tag:GLOB, or category:A > B. '
            'Patterns set in the system config file are kept.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inventory hide docker\n'
            "  aplet inventory hide 'tag:games' 'category:graphics > 3d'\n"
            '  aplet inventory list --hidden --all'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    inv_hide_parser.add_argument('patterns', nargs='+', metavar='PATTERN', help='app pattern to hide')

    inv_unhide_parser = inv_subparsers.add_parser(
        'unhide',
        help='show hidden apps again',
        description=(
            'Remove app patterns from HIDDEN_APPS and save the result to your config file. '
            'For an app hidden by another pattern (such as a tag), the patterns that hide it '
            'are named and nothing changes for it.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inventory unhide docker\n'
            "  aplet inventory unhide 'tag:games'"
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    inv_unhide_parser.add_argument('patterns', nargs='+', metavar='PATTERN', help='pattern to remove from HIDDEN_APPS')

    inv_rm_parser = inv_subparsers.add_parser(
        'rm',
        help='remove an app from your inventory',
        description=(
            'Remove a single app entry from your user inventory, or from the '
            'inventory given with --inventory. An app installed from that inventory '
            'through a custom installer could not be uninstalled once its entry is '
            'gone, so its removal is refused unless --force is given; uninstall it '
            'first.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inventory rm firefox\n'
            '  aplet inventory rm firefox --force\n'
            '  aplet inventory rm neovim --inventory ~/shared/alice.yml'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    inv_rm_parser.add_argument('name', metavar='TARGET', help='inventory app name to remove')
    inv_rm_parser.add_argument(
        '-f', '--force', action='store_true',
        help='remove without prompting for confirmation, even an app installed with its custom installer',
    )
    _add_inventory_target_argument(inv_rm_parser)

    inv_add_parser = inv_subparsers.add_parser(
        'add',
        help='add an app to your inventory from YAML',
        description=(
            'Add a single app entry from a YAML file to your user inventory, '
            'creating it when missing, or to the inventory given with --inventory. '
            'The source file must contain exactly one inventory item. An app that '
            'another source defines is overridden by your entry.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inventory add --source ./apps/firefox.yml\n'
            '  aplet inventory add --source ./tmp/new-app.yaml --force\n'
            '  aplet inventory add --source ./neovim.yml --inventory ~/shared/alice.yml'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    inv_add_parser.add_argument(
        '-f', '--force', action='store_true', help='replace an entry that the target inventory already defines'
    )
    inv_add_parser.add_argument(
        '-s',
        '--source',
        help='path to a YAML file with exactly one inventory item',
    )

    _add_inventory_target_argument(inv_add_parser)

    inv_new_parser = inv_subparsers.add_parser(
        'new',
        help='create a new inventory file',
        description=(
            'Create a new, empty inventory file. The file is not registered as a '
            'source; register it with "aplet inventory source add" to use its apps.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inv new ~/shared/alice.yml'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    inv_new_parser.add_argument(
        'path',
        metavar='INVENTORY_PATH',
        help='path to the new inventory file (must end in .yml or .yaml)',
    )

    inv_source_parser = inv_subparsers.add_parser(
        'source',
        help='manage inventory sources',
        description=(
            'Register, unregister, or list inventory sources. Apps from every '
            'source are combined; when two sources define the same app, the one '
            'registered later wins. Your user inventory always wins over sources.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inv source list\n'
            '  aplet inv source add alice ~/shared/alice.yml\n'
            '  aplet inv source add builtin\n'
            '  aplet inv source rm alice'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    source_subparsers = inv_source_parser.add_subparsers(
        dest='source_cmd', required=True, title='source commands'
    )
    source_add_parser = source_subparsers.add_parser(
        'add',
        help='register an inventory source',
        description=(
            'Register a local inventory file as the highest-priority source. '
            '"builtin" without a path registers the inventory bundled with Aplet. '
            'For a disabled source, enable it; give no path, or the path it already has.'
        ),
    )
    source_add_parser.add_argument('name', metavar='NAME', help='unique source name (lowercase letters, digits, - or _)')
    source_add_parser.add_argument('path', metavar='PATH', nargs='?', help='path to an Aplet inventory file')
    source_rm_parser = source_subparsers.add_parser(
        'rm',
        help='unregister or disable an inventory source',
        description=(
            'Unregister a source you registered, or disable a source that the system '
            'config file or the built-in default provides. Its file and installed apps '
            'are left untouched.'
        ),
    )
    source_rm_parser.add_argument('name', metavar='NAME', help='source name to unregister')
    source_subparsers.add_parser(
        'list',
        help='list inventory sources',
        description=(
            'List sources from lowest to highest priority, followed by your user inventory, '
            'with their app counts, excluded apps, and status (loaded, disabled, ...). '
            'Filter patterns that match no app are warned about.'
        ),
    )

    conf_parser = subparsers.add_parser(
        'conf',
        help='edit or show your configuration',
        description=(
            'Edit your config file (config.yaml) in the built-in terminal editor, or show '
            'the settings in effect with --read-only.\n\n'
            'Settings combine from the built-in defaults, the system config file, and '
            'your config file, which wins. Your file only needs the settings you change; '
            'a new file opens with every default as a commented example. Edits that Aplet '
            'cannot use are reported in the editor and saved only once fixed. '
            'F2/F3 accept, Ctrl+Q cancels, F1 shows every key.'
        ),
        epilog=(
            'Settings:\n'
            '  INVENTORY_SOURCES        inventories combined with your user inventory, lowest\n'
            '                           priority first; manage with `aplet inv source add|rm|list`.\n'
            '                           Entries combine by name with the system file: give only\n'
            '                           `name` and the fields you change. Fields: path, include\n'
            '                           and exclude (app patterns), enabled\n'
            '  USER_INVENTORY           exclude: app patterns your user inventory leaves out\n'
            '  HIDDEN_APPS              app patterns listings and searches leave out; manage\n'
            '                           with `aplet inv hide|unhide`\n'
            '                           App patterns: names with *, ?, [...]; tag:GLOB;\n'
            '                           category:A > B (category path prefix)\n'
            '  DEFAULT_PACKAGE_MANAGER  package manager to prefer, or null to detect it\n'
            '  PREFERENCE               installation method order\n'
            '  ICON_OVERRIDES           icons for `aplet inv list --icons` (sections defaults,\n'
            '                           apps, keywords) and for future grouped views\n'
            '                           (categories, tags); "" disables an icon\n'
            '\n'
            'Examples:\n'
            '  aplet conf\n'
            '  aplet conf --read-only'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    conf_parser.add_argument(
        '-r',
        '--read-only',
        action='store_true',
        help='show every setting in effect and where it comes from (default, system, or user)',
    )

    info_parser = subparsers.add_parser(
        'info',
        help='show how Aplet sees this system',
        description=(
            'Show system facts, the platform tokens used to match installers, '
            'the available package managers, and where Aplet keeps its files. '
            'Hostname and user name are left out, and paths under your home '
            'directory are shown with ~, so the output is safe to share.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet info\n'
            '  aplet info --versions\n'
            '  aplet info --json'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    info_parser.add_argument(
        '--json', action='store_true', help='print the report as a JSON document'
    )
    info_parser.add_argument(
        '--versions',
        action='store_true',
        help='include the version of each available package manager (runs one command per manager)',
    )

    doctor_parser = subparsers.add_parser(
        'doctor',
        help='diagnose your setup without changing anything',
        description=(
            'Check your configuration, inventories, install state, and package managers, '
            'and explain how to fix each problem. Nothing is written, installed, or removed, '
            'and nothing is asked.\n'
            '\n'
            'Each finding is an error (a part of Aplet is unusable) or a warning (Aplet works '
            'around it, or only some apps are affected). The exit status is 1 when there is '
            'an error, or a warning with --strict, and 0 otherwise.\n'
            '\n'
            'With --inventory, only that inventory file is checked, registered or not; '
            'dependencies that your configured inventories define count as defined.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet doctor\n'
            '  aplet doctor --inventory ~/shared/alice.yml\n'
            '  aplet doctor --inventory ./team.yml --strict    # in CI\n'
            '  aplet doctor --json'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    doctor_parser.add_argument(
        '--inventory',
        dest='inventory_path',
        metavar='PATH',
        help='check only this inventory file',
    )
    doctor_parser.add_argument(
        '--strict', action='store_true', help='exit with status 1 on warnings too',
    )
    doctor_parser.add_argument(
        '--json', action='store_true', help='print the findings as one JSON document',
    )

    return parser


def _listing_error(args, command: str, message: str) -> int:
    """Report a listing that cannot run: a JSON ``failed`` document with ``--json``, else a warning."""
    if getattr(args, 'json', False):
        jsonout.emit(jsonout.envelope(command, 'failed', {'apps': [], 'reason': message}))
        return 1
    logger.warning(message)
    return 0


def _show_listing(
    args, views, orphans, *, header: str, column_names: list[str], extra_notes: tuple[str | None, ...] = (),
) -> None:
    """Print a listing as a table or detail blocks (see :mod:`aplet.listing`).

    In an interactive terminal the listing starts with ``header`` and ends
    with the orphan note, ``extra_notes`` (the upstream-changes and
    hidden-apps notes of ``inv list``), and the marker legend. Otherwise only
    the rows (or blocks) go to standard output, without colors, and the notes
    go to standard error.
    """
    details = getattr(args, 'details', False)
    notes = [note for note in (listing.orphan_note(orphans), *extra_notes) if note]
    if not sys.stdout.isatty():
        if details:
            text = '\n\n'.join(block.plain for block in listing.detail_blocks(views))
        else:
            text = '\n'.join(listing.plain_rows(views, column_names))
        if text:
            print(text)
        for note in notes:
            print(note, file=sys.stderr)
        return
    console = Console(highlight=False)
    console.print(Text(header))
    if views and details:
        for index, block in enumerate(listing.detail_blocks(views)):
            if index:
                console.print()
            console.print(block)
    elif views:
        console.print(listing.table(views, column_names))
    for note in notes:
        console.print(Text(note, style='yellow'))
    legend = None if getattr(args, 'no_legend', False) else listing.legend(views, None if details else column_names)
    if legend:
        console.print(legend)


def _wants_versions(args) -> bool:
    """Return whether a listing detects installed versions.

    With ``--json``, only ``-V/--installed-versions`` asks for them, so the
    other display options leave the document unchanged; otherwise
    ``--details`` asks for them too, for the ``installed_versions`` line.
    """
    if getattr(args, 'installed_versions', False):
        return True
    return getattr(args, 'details', False) and not getattr(args, 'json', False)


def _handle_list(args) -> int:
    """Show ``aplet inv list``: the installed apps, or every catalog app with ``--all``.

    Also used for ``aplet inv`` without a subcommand, whose arguments carry
    none of the listing options.
    """
    all_apps = getattr(args, 'all', False)
    hidden = getattr(args, 'hidden', False)
    as_json = getattr(args, 'json', False)
    icons = getattr(args, 'icons', False) and not as_json
    versions = _wants_versions(args)
    with _busy('Checking installed apps…'):
        INVENTORY.prefetch_install_state(INVENTORY.apps, versions=versions)
        views = listing.build_views(
            INVENTORY, INVENTORY.apps, icon_resolver=ut.IconResolver() if icons else None, versions=versions,
        )
    catalog_size = sum((view.hidden_by is not None) == hidden for view in views)
    if not all_apps:
        views = [view for view in views if view.installed]
    left_out = sum(view.hidden_by is not None for view in views) if not hidden else 0
    # Hidden apps are a view preference: --hidden shows only them, otherwise they are left out.
    views = [view for view in views if (view.hidden_by is not None) == hidden]
    orphans = [] if hidden else listing.build_orphans(INVENTORY.orphans, INVENTORY.excluded_by)
    if as_json:
        jsonout.emit(jsonout.envelope('inventory list', 'completed', listing.to_json(views, orphans)))
        return 0
    installed = sum(view.installed for view in views) + len(orphans)
    if not all_apps and installed == 0:
        header = listing.empty_hint(catalog_size, hidden=hidden)
    else:
        header = listing.list_header(
            shown=len(views) + len(orphans), installed=installed, all_apps=all_apps, hidden=hidden,
        )
    column_names = listing.columns(
        status=all_apps, icons=icons, all_methods=getattr(args, 'all_methods', False), hidden=hidden,
        versions=getattr(args, 'installed_versions', False),
    )
    changed = [review.name for review in INVENTORY.override_reviews() if review.changed]
    _show_listing(
        args, views, orphans, header=header, column_names=column_names,
        extra_notes=(listing.override_note(changed), listing.hidden_note(left_out, installed_only=not all_apps)),
    )
    return 0


def _handle_search(args) -> int:
    """Show ``aplet inv search``: the matching apps, with the status column."""
    command = 'inventory search'
    if args.name is None and args.category is None and args.tags is None:
        return _listing_error(args, command, 'Specify at least one search filter with --name, --category, or --tags')
    try:
        matches = INVENTORY.search_apps(names=args.name, categories=args.category, tags=args.tags, exclusive=args.exclusive)
    except (TypeError, ValueError) as exc:
        return _listing_error(args, command, ut.error_text(exc))
    icons = args.icons and not args.json
    versions = _wants_versions(args)
    with _busy('Checking installed apps…'):
        INVENTORY.prefetch_install_state(matches, versions=versions)
        views = listing.build_views(INVENTORY, matches, icon_resolver=ut.IconResolver() if icons else None, versions=versions)
    views = [view for view in views if view.hidden_by is None]
    if args.json:
        jsonout.emit(jsonout.envelope(command, 'completed', listing.to_json(views)))
        return 0
    header = listing.search_header(shown=len(views), installed=sum(view.installed for view in views))
    column_names = listing.columns(
        status=True, icons=icons, all_methods=args.all_methods, tags=args.show_tags, versions=args.installed_versions,
    )
    _show_listing(args, views, [], header=header, column_names=column_names)
    return 0


SHOW_SUGGESTIONS = 5


def _show_suggestions(name: str) -> list[str]:
    """Return up to five app names, sorted, that a partial-name search for ``name`` finds."""
    try:
        matches = INVENTORY.search_apps(names=[name])
    except (TypeError, ValueError):
        return []
    names = sorted({app.name for app in matches}, key=lambda value: (value.casefold(), value))
    return names[:SHOW_SUGGESTIONS]


def _handle_show(args) -> int:
    """Show ``aplet inv show``: one detail block, with the ``managed`` line, per named app.

    Names match exactly and are shown in the order given, each once. A name
    that only an orphaned install record carries gets an orphan block. Unknown
    names are reported on standard error with suggestions; the others are
    still shown, and the exit status is 1.
    """
    names = list(dict.fromkeys(args.names))
    icons = args.icons and not args.json
    resolver = ut.IconResolver() if icons else None
    orphan_records = {record.name: record for record in INVENTORY.orphans}
    items: list = []
    missing: dict[str, list[str]] = {}
    with _busy('Checking installed apps…'):
        INVENTORY.prefetch_install_state([app for app in map(INVENTORY.get_app, names) if app is not None], versions=True)
        for name in names:
            app = INVENTORY.get_app(name)
            if app is not None:
                items.append(listing.build_view(INVENTORY, app, icon_resolver=resolver, versions=True))
            elif name in orphan_records:
                items.append(listing.build_orphans([orphan_records[name]], INVENTORY.excluded_by)[0])
            else:
                missing[name] = _show_suggestions(name)
    views = [item for item in items if isinstance(item, listing.AppView)]
    orphans = [item for item in items if isinstance(item, listing.OrphanView)]
    if args.json:
        status = 'failed' if missing else 'completed'
        jsonout.emit(jsonout.envelope('inventory show', status, listing.show_json(views, orphans, missing)))
    else:
        _print_show_blocks(items, views, legend=not args.no_legend)
    for name, suggestions in missing.items():
        logger.error(_unknown_app_message(name, suggestions))
    return 1 if missing else 0


def _print_show_blocks(items: list, views: list, *, legend: bool = True) -> None:
    """Print the ``inv show`` blocks: with Rich and (with ``legend``) the legend in a terminal, plain text otherwise."""
    blocks = [
        listing.detail_block(item, record=True) if isinstance(item, listing.AppView) else listing.orphan_block(item)
        for item in items
    ]
    if not blocks:
        return
    if not sys.stdout.isatty():
        print('\n\n'.join(block.plain for block in blocks))
        return
    console = Console(highlight=False)
    for index, block in enumerate(blocks):
        if index:
            console.print()
        console.print(block)
    panel = listing.legend(views) if legend else None
    if panel:
        console.print(panel)


def _unknown_app_message(name: str, suggestions: list[str]) -> str:
    message = f"No app named '{name}' in the inventory"
    if suggestions:
        message += f"; did you mean: {', '.join(suggestions)}?"
    return message


def _handle_new(args):
    new_path = Path(args.path)
    if new_path.suffix.lower() not in {'.yml', '.yaml'}:
        logger.warning("INVENTORY_PATH must end in .yml or .yaml")
        return
    new_path = ut.Files.expand_path(new_path)
    if new_path.exists():
        logger.warning(f"File already exists: '{new_path}'")
        return
    InventoryFile.create(new_path)
    logger.success(f"Created new inventory at '{new_path}'")
    logger.info(f"Register it to use its apps: aplet inv source add NAME {new_path}")


def _edit_target(args, *, create: bool) -> Path | None:
    """Return the inventory file ``inv add`` or ``inv rm`` modifies, or ``None`` when it is refused.

    Without ``--inventory`` the target is the user inventory, created first
    when ``create`` is true (``add``); ``rm`` passes false and never creates
    it. With ``--inventory`` the file must be an existing, writable Aplet
    inventory.
    """
    raw_path = getattr(args, 'inventory_path', None)
    if raw_path is None:
        target = ut.Config.user_inventory_path()
        if create and not target.exists():
            InventoryFile.create(target)
            logger.info(f"Created your user inventory at '{target}'")
        return target
    target = ut.Files.expand_path(raw_path)
    if ut.Config.is_read_only_inventory(target):
        logger.warning(f"The built-in inventory is read-only: '{raw_path}'")
        return None
    if not target.exists():
        logger.warning(f"Inventory file not found: '{raw_path}'")
        return None
    if not is_inventory_file(target):
        logger.warning(f"Not an Aplet inventory file: '{raw_path}'")
        return None
    return target


def _target_label(target: Path) -> str:
    if target == ut.Config.user_inventory_path():
        return 'your user inventory'
    return f"'{target}'"


def _target_problem(target: Path) -> str | None:
    """Explain why ``target`` cannot be edited because it repeats an app or a key, or return ``None``."""
    problem = InventoryFile(target).problem()
    if problem is None:
        return None
    return (
        f"Cannot edit {_target_label(target)}: {problem}. Nothing was changed; "
        f"check the file with 'aplet doctor --inventory {ut.Config._display_path(target)}'"
    )


def _overridden_source(app) -> str | None:
    """Return the highest-priority layer below the user inventory that defines ``app``."""
    if app is None:
        return None
    if app.source != ut.Config.USER_LAYER:
        return app.source
    return app.hidden_sources[-1] if app.hidden_sources else None


def _installer_guard(name: str, target: Path) -> str | None:
    """Explain why removing ``name`` from ``target`` would strand its install, or return ``None``.

    That is the case when the app is recorded as installed from the
    target's layer through a custom installer: its uninstaller lives in the
    entry. Package-manager installs are removed with the recorded package.
    """
    layer = INVENTORY.layer_for_path(target)
    installer = INVENTORY.custom_installer_guard(name, layer.name) if layer is not None else None
    if installer is None:
        return None
    return (
        f"'{name}' is installed with the custom installer '{installer}' from {_target_label(target)}; "
        f"without its entry Aplet can no longer uninstall it. Uninstall it first ('aplet uninstall {name}'), "
        f"then remove the entry ('aplet inv rm {name}'), and install it again with the definition that "
        f"becomes active ('aplet install {name}')"
    )


def _handle_rm(args) -> int:
    target = _edit_target(args, create=False)
    if target is None:
        return 0
    problem = _target_problem(target)
    if problem is not None:
        logger.error(problem)
        return 1
    catalog_app = INVENTORY.get_app(args.name)
    if args.name not in InventoryFile(target).app_names():
        if catalog_app is not None and catalog_app.source is not None:
            logger.warning(
                f"'{args.name}' is defined by '{catalog_app.source}', not by {_target_label(target)}; nothing was removed"
            )
        else:
            logger.warning(f"No app match for '{args.name}' in {_target_label(target)}")
        return 0
    guard = _installer_guard(args.name, target)
    if guard is not None and not args.force:
        logger.error(f"{guard}. Nothing was removed; use --force to remove the entry anyway")
        return 1
    if not args.force:
        answer = logger.prompt(f"Remove '{args.name}' from {_target_label(target)}? [y/N]:").strip().lower()
        if answer not in {'y', 'yes'}:
            logger.debug('Removal cancelled')
            return 0
    InventoryFile(target).remove(args.name)
    logger.success(f"Removed '{args.name}' from inventory")
    if guard is not None:
        logger.warning(guard)
    target_layer = INVENTORY.layer_for_path(target)
    if (
        catalog_app is not None
        and target_layer is not None
        and catalog_app.source == target_layer.name
        and catalog_app.hidden_sources
    ):
        logger.info(f"The definition of '{args.name}' from '{catalog_app.hidden_sources[-1]}' is now active")
    INVENTORY.reload()
    return 0


def _handle_add(args) -> None:
    if args.source is None:
        logger.error('Interactive inventory add is not implemented yet')
        return
    source_path = Path(args.source)
    if not source_path.exists():
        logger.warning(f"Source file not found: '{args.source}'")
        return
    if source_path.suffix.lower() not in {'.yml', '.yaml'}:
        logger.warning(f"Source must be a YAML file: '{args.source}'")
        return
    source = ut.Yaml.document(source_path.read_text(encoding='utf-8'))
    if source.duplicates:
        logger.warning(f"Source {describe_repeated_key(source.duplicates[0])}: '{args.source}'")
        return
    source_data = source.data
    if not isinstance(source_data, dict) or len(source_data) != 1:
        logger.warning(f"Source must contain exactly one inventory item: '{args.source}'")
        return
    app_name, app_data = next(iter(source_data.items()))
    try:
        INVENTORY.parse_app_item(app_name, app_data)
    except (TypeError, ValueError) as exc:
        logger.warning(ut.error_text(exc))
        return
    target = _edit_target(args, create=True)
    if target is None:
        return
    problem = _target_problem(target)
    if problem is not None:
        logger.error(problem)
        return
    if app_name in InventoryFile(target).app_names() and not args.force:
        logger.error(f"App '{app_name}' already defined in {_target_label(target)}; use --force to replace it")
        return
    overridden = (
        _overridden_source(INVENTORY.get_app(app_name))
        if target == ut.Config.user_inventory_path() else None
    )
    InventoryFile(target).add_from_source(app_name, source_path)
    logger.success(f"Added '{app_name}' to inventory")
    if overridden is not None:
        logger.info(f"'{app_name}' in your user inventory overrides the definition from '{overridden}'")
    INVENTORY.reload()


def _handle_source(args) -> None:
    if args.source_cmd == 'list':
        _print_sources()
        return
    if args.source_cmd == 'rm':
        try:
            source, action = ut.Config.remove_source(args.name)
        except KeyError:
            logger.warning(f"No inventory source named '{args.name}'")
            return
        except ValueError as exc:
            logger.warning(ut.error_text(exc))
            return
        if action == 'disabled':
            logger.success(
                f"Disabled inventory source '{source.name}'; enable it again with "
                f"'aplet inv source add {source.name}'"
            )
        else:
            logger.success(f"Unregistered inventory source '{source.name}'")
        return
    name, path = args.name, args.path
    # A registered name is checked by Config.add_source: in use, or disabled and enabled at its own path.
    registered = any(source.name == name for source in ut.Config.sources())
    if not registered and (name != ut.Config.BUILTIN_SOURCE or path is not None):
        if path is None:
            logger.warning(f"Source '{name}' needs the path of an inventory file")
            return
        expanded = ut.Files.expand_path(path)
        if not expanded.exists():
            logger.warning(f"File not found: '{path}'")
            return
        if not is_inventory_file(expanded):
            logger.warning(f"Not an Aplet inventory file: '{path}'")
            return
    try:
        added, action = ut.Config.add_source(name, path)
    except ValueError as exc:
        logger.warning(ut.error_text(exc))
        return
    if action == 'enabled':
        logger.success(f"Enabled inventory source '{added.name}'")
    else:
        logger.success(f"Registered inventory source '{added.name}' at '{added.path}'")


def _handle_overrides(args) -> int:
    """Show ``aplet inv overrides``, first marking overrides as reviewed with ``--reviewed``.

    Returns:
        1 when ``--reviewed`` names an app that is not a user override, or the
        fingerprints cannot be saved; 0 otherwise.
    """
    status = 0
    if args.reviewed is not None:
        try:
            marked, unknown = INVENTORY.mark_overrides_reviewed(args.reviewed or None)
        except OSError as exc:
            logger.error(f"Cannot save the reviewed overrides: {exc}")
            return 1
        for name in unknown:
            logger.error(f"'{name}' is not an app your user inventory overrides")
            status = 1
        if marked:
            logger.success(f"Marked as reviewed: {', '.join(marked)}")
        elif not args.reviewed:
            logger.info('No override has upstream changes')
    _print_overrides()
    return status


def _handle_hide(args) -> int:
    """Add patterns to ``HIDDEN_APPS`` (``aplet inv hide``); warn about new patterns that match no app."""
    try:
        added, present = ut.Config.hide_patterns(args.patterns)
    except (TypeError, ValueError) as exc:
        logger.error(f"{ut.error_text(exc)}; nothing was hidden")
        return 1
    if present:
        logger.info(f"Already hidden: {', '.join(present)}")
    if not added:
        return 0
    logger.success(f"Hidden: {', '.join(added)}")
    INVENTORY.reload()
    for pattern in INVENTORY.hidden_unmatched:
        if pattern in added:
            logger.warning(f"Hidden pattern '{pattern}' matches no app")
    return 0


def _hiding_patterns(name: str) -> list[str]:
    """Return every ``HIDDEN_APPS`` pattern that hides the catalog app ``name``."""
    app = INVENTORY.get_app(name)
    if app is None:
        return []
    return [pattern.text for pattern in parse_patterns(ut.Config.hidden_apps()) if pattern.matches_app(app)]


def _handle_unhide(args) -> int:
    """Remove patterns from ``HIDDEN_APPS`` (``aplet inv unhide``).

    Returns:
        1 when a name is not in ``HIDDEN_APPS``, reporting the patterns that
        hide it when it names a hidden app; 0 otherwise.
    """
    try:
        removed, missing = ut.Config.unhide_patterns(args.patterns)
    except (TypeError, ValueError) as exc:
        logger.error(ut.error_text(exc))
        return 1
    if removed:
        logger.success(f"Removed from HIDDEN_APPS: {', '.join(removed)}")
        INVENTORY.reload()
        for name in removed:
            hiding = _hiding_patterns(name)
            if hiding:
                logger.info(f"'{name}' is still hidden by {', '.join(repr(pattern) for pattern in hiding)}")
    for name in missing:
        hiding = _hiding_patterns(name)
        if hiding:
            patterns = ', '.join(f"'{pattern}'" for pattern in hiding)
            logger.error(f"'{name}' is hidden by {patterns}; unhide {'it' if len(hiding) == 1 else 'them'} instead")
        else:
            logger.error(f"'{name}' is not in HIDDEN_APPS and no pattern hides an app with that name")
    return 1 if missing else 0


def _print_overrides() -> None:
    """Print one block per user override: its hidden layers with their status, and a user-only installer."""
    reviews = INVENTORY.override_reviews()
    if not reviews:
        print('Your user inventory overrides no app')
        return
    width = max(len(review.name) for review in reviews)
    for review in reviews:
        layers = []
        for definition in review.hidden:
            if definition.status == CHANGED:
                methods = INVENTORY.methods_here(definition.app)
                here = f"{', '.join(methods)} available here" if methods else 'no method available here'
                layers.append(f"{definition.layer} ({ut.Display.color_warning('changed')}: {here})")
            else:
                layers.append(f"{definition.layer} (unchanged)")
        print(f"{ut.Display.bold(review.name.ljust(width))}  overrides {', '.join(layers)}")
        installer = INVENTORY.user_only_installer(review)
        if installer is not None:
            print(f"{' ' * width}  installed with '{installer}', which only your definition provides")
    print(ut.Display.color_dim('Mark overrides as reviewed with: aplet inv overrides --reviewed [NAME...]'))


def _warn_unmatched_patterns(inventory: AppInventory) -> None:
    """Warn about every filter pattern that matches no app of its loaded layer."""
    for layer in inventory.layers:
        if not layer.loaded:
            continue
        for pattern in layer.unmatched:
            logger.warning(f"Filter pattern '{pattern}' of '{layer.name}' matches no app")


def _layer_counts(layer) -> str:
    """Return ``N apps`` with ``, M excluded`` when the layer's filters leave apps out."""
    defined = len(layer.apps) + len(layer.excluded)
    counts = f"{defined} apps"
    if layer.excluded:
        counts += f", {len(layer.excluded)} excluded"
    return counts


def _print_sources() -> None:
    layers = {layer.name: layer for layer in INVENTORY.layers}
    status_labels = {'ok': 'loaded', 'missing': 'file not found', 'invalid': 'invalid'}
    rows: list[str] = []
    for source in ut.Config.sources():
        layer = layers.get(source.name)
        location = ut.Config.BUILTIN_SOURCE if source.builtin else str(source.path)
        if not source.enabled:
            rows.append(f"{ut.Display.bold(source.name)}  {location}  ({ut.Display.color_dim('disabled')})")
            continue
        if layer is None:
            rows.append(f"{ut.Display.bold(source.name)}  {location}  ({ut.Display.color_dim('not loaded')})")
            continue
        status = status_labels.get(layer.status, layer.status)
        rows.append(f"{ut.Display.bold(source.name)}  {location}  ({_layer_counts(layer)}, {status})")
    user_layer = layers.get(ut.Config.USER_LAYER)
    user_path = ut.Config.user_inventory_path()
    if user_layer is None or user_layer.status == 'missing':
        user_status = 'not created yet'
    else:
        user_status = f"{_layer_counts(user_layer)}, {status_labels.get(user_layer.status, user_layer.status)}"
    rows.append(f"{ut.Display.bold(ut.Config.USER_LAYER)}  {user_path}  ({user_status})")
    print('Inventory layers, lowest priority first:')
    ut.Display.print_list(rows)
    _warn_unmatched_patterns(INVENTORY)


def _handle_info(args) -> int:
    report = sysinfo.collect_info(include_versions=args.versions)
    if args.json:
        jsonout.emit(jsonout.envelope('info', 'completed', report))
    else:
        sysinfo.render_text(report)
    return 0


def _handle_doctor(args) -> int:
    """Run ``aplet doctor``: print the report (or its JSON document) and return the exit status."""
    with _busy('Checking your setup…'):
        report = doctor.run(args.inventory_path, strict=args.strict)
    if args.json:
        jsonout.emit(jsonout.envelope('doctor', report.status, report.to_dict()))
    else:
        doctor.render_text(report)
    return report.exit_code


def _open_tui(parser: ArgumentParser, args) -> int:
    """Open the TUI for ``aplet`` without a command, or report the usage error without a terminal.

    The configuration and the inventory load before the TUI starts, without
    console logging, so their warnings reach the TUI's problems list instead
    of the screen. An invalid config file is reported on the terminal and
    the TUI does not open.
    """
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.error('the following arguments are required: cmd')
    level = _log_level_from_verbosity(args.verbose)
    try:
        initialize_runtime(log_level=level, console=False)
    except ut.ConfigError:
        ut.configure_logging(level=level, force=True)
        raise
    from .tui import run_tui

    return run_tui(INVENTORY, verbose=args.verbose, quiet=args.quiet)


def _main(argv: list[str] | None = None) -> int:
    ut.detach_launcher_environment()
    tolerate_unencodable_output()
    parser = cli_parser()
    ARGS = parser.parse_args(argv)
    if ARGS.cmd is None:
        return _open_tui(parser, ARGS)
    is_info = ARGS.cmd == 'info'
    initialize_runtime(
        load_inventory=ARGS.cmd not in {'conf', 'info', 'doctor'},
        log_level=_log_level_from_verbosity(ARGS.verbose),
        log_stream=sys.stderr if getattr(ARGS, 'json', False) else None,
        strict_config=not is_info,
        load_config=ARGS.cmd not in {'conf', 'doctor'},
    )

    if is_info:
        return _handle_info(ARGS)

    if ARGS.cmd == 'doctor':
        return _handle_doctor(ARGS)

    if ARGS.cmd == 'conf':
        return _handle_conf(ARGS)

    if ARGS.cmd in {'inventory', 'inv'}:
        if ARGS.inv_cmd == 'rm':
            return _handle_rm(ARGS)
        if ARGS.inv_cmd == 'hide':
            return _handle_hide(ARGS)
        if ARGS.inv_cmd == 'unhide':
            return _handle_unhide(ARGS)
        if ARGS.inv_cmd == 'overrides':
            return _handle_overrides(ARGS)
        if ARGS.inv_cmd == 'add':
            _handle_add(ARGS)
            return 0
        if ARGS.inv_cmd == 'new':
            _handle_new(ARGS)
            return 0
        if ARGS.inv_cmd == 'source':
            _handle_source(ARGS)
            return 0

        if ARGS.inv_cmd == 'search':
            return _handle_search(ARGS)
        if ARGS.inv_cmd == 'show':
            return _handle_show(ARGS)
        return _handle_list(ARGS)
    elif ARGS.cmd == 'install':
        return _run_apps(ARGS, 'install', lambda prepare: INVENTORY.install(
            *ARGS.targets,
            installer=ARGS.installer,
            force=ARGS.force,
            venv=ARGS.venv,
            needed=ARGS.needed,
            yes=ARGS.yes,
            confirm=_plan_confirmation(ARGS, 'install'),
            fail_fast=ARGS.fail_fast,
            prepare=prepare,
        ))
    elif ARGS.cmd == 'uninstall':
        return _run_apps(ARGS, 'uninstall', lambda prepare: INVENTORY.uninstall(
            *ARGS.targets,
            remove_repo=ARGS.remove_repo,
            venv=ARGS.venv,
            yes=ARGS.yes,
            confirm=_plan_confirmation(ARGS, 'uninstall'),
            prepare=prepare,
        ))
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except ut.ConfigError as exc:
        _report_config_error(exc)
        return 1
    except KeyboardInterrupt:
        Console().print()
        logger.warning("Execution interrupted by user")
        return EXIT_CODES[CANCELLED]


if __name__ == '__main__':
    raise SystemExit(main())
