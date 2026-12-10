from argparse import ArgumentParser, RawDescriptionHelpFormatter
from pathlib import Path
import sys

import yaml

from rich.console import Console

from . import elevation
from . import jsonout
from . import render
from . import session
from . import session_log
from . import sysinfo
from . import utils as ut
from .inventory import (
    AppInventory,
    ConfirmationUnavailable,
    InstallPlan,
    check_inventory_text,
    is_inventory_file,
    orphan_details,
    orphan_label,
)
from .inventory_file import InventoryFile
from .outcomes import EXIT_CODES, CANCELLED, RunResult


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

    Raises:
        ConfigError: The config file is invalid and ``strict_config`` is true.
    """
    global INVENTORY
    ut.configure_logging(level=log_level, stream=log_stream)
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
    if ut.Config.obsolete_inventory_path is not None:
        obsolete = ut.Config.obsolete_inventory_path
        logger.warning(
            f"Config key '{ut.Config.OBSOLETE_INVENTORY_KEY}' is no longer used (value: '{obsolete}'). "
            f"Register that inventory with 'aplet inv source add NAME {obsolete}', or move it to "
            f"'{ut.Config._display_path(ut.Config.user_inventory_path())}', then remove the key from "
            f"'{ut.Config._display_path(ut.Config.FILE)}'"
        )
    if ut.Config.obsolete_repo_dir:
        logger.warning(
            f"Config key '{ut.Config.OBSOLETE_REPO_DIR_KEY}' is no longer used: Aplet no longer clones "
            "repositories (release assets install through the 'gitnest' manager). Remove it with 'aplet conf'"
        )
    if load_inventory and INVENTORY is None:
        INVENTORY = AppInventory().load()
    return INVENTORY


def _require_terminal() -> bool:
    """Return whether stdin and stdout are interactive terminals, reporting when they are not."""
    if sys.stdin.isatty() and sys.stdout.isatty():
        return True
    logger.error('Editing needs an interactive terminal; run the command without redirecting input or output')
    return False


def _plan_confirmation(args, verb: str):
    """Return the callback that asks the user to approve an install or uninstall plan.

    The renderer has already shown the planned apps (``Targets (N): …``);
    the callback asks one yes/no question, yes by default. Without an
    interactive terminal, or with ``--json``, it raises
    :class:`ConfirmationUnavailable`: such runs need ``--yes``.
    """
    interactive = sys.stdin.isatty() and not getattr(args, 'json', False)

    def confirm(plan: InstallPlan) -> bool:
        if not interactive:
            raise ConfirmationUnavailable(NEEDS_YES)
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
    :func:`aplet.render.choose` shows it and ends with the summary. The sudo
    credential obtained for the run (see :mod:`aplet.elevation`) is released
    when it ends.

    Args:
        command: ``install`` or ``uninstall``.
        runner: Called with the ``prepare`` hook inside the run; returns the
            :class:`aplet.outcomes.RunResult`.

    Returns:
        The command's exit status (0 completed, 1 failed, 130 cancelled).
    """
    sinks: list[session.Sink] = []
    try:
        log_sink = session_log.SessionLogSink.create(
            command, retention_days=ut.Config.data.get('LOG_RETENTION_DAYS', ut.Config.DEFAULT_LOG_RETENTION_DAYS)
        )
        sinks.append(log_sink)
    except OSError as exc:
        logger.warning(f"No session log for this run: {exc}")
        log_sink = None
    sinks.append(render.choose(command, json=getattr(args, 'json', False), options=_render_options(args)))
    sudo = elevation.SudoSession()
    try:
        with session.Run(command, sinks):
            session.emit(session.RunStarted(
                command=command,
                argv=session_log.argv(),
                version=sysinfo._aplet_version() or 'unknown',
                platform_tokens=session_log.platform_tokens(),
                admin=session_log.is_admin(),
            ))
            try:
                result = runner(elevation.prepare_hook(INVENTORY, sudo))
            except KeyboardInterrupt:
                logger.warning('Execution interrupted by user')
                result = RunResult(command, cancelled=True)
            result.log_path = log_sink.path if log_sink is not None else None
            session.emit(session.RunFinished(result=result))
    finally:
        sudo.stop()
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
    return 0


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


def cli_parser() -> ArgumentParser:
    parser = ArgumentParser(
        prog='aplet',
        description=(
            'Manage apps from your inventory. List, search, install, uninstall, '
            'or edit app definitions and config.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inventory\n'
            '  aplet inventory search -n firefox neovim\n'
            '  aplet install firefox\n'
            '  aplet uninstall firefox\n'
            '  aplet info\n'
            '  aplet conf --read-only'
        ),
        formatter_class=RawDescriptionHelpFormatter,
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
    subparsers = parser.add_subparsers(dest='cmd', required=True, title='commands')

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
            'remove the related repository definition.'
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
        help='approve the removal without asking (required without an interactive terminal)',
    )
    uninstall_parser.add_argument(
        '--json', action='store_true', help='print the result as one JSON document (needs --yes)'
    )

    inv_parser = subparsers.add_parser(
        'inventory',
        aliases=['inv'],
        help='list, search, or modify the inventory',
        description=(
            'List inventory entries, search by name/category/tag, modify your '
            'inventory, or manage inventory sources. Apps from every source and '
            'from your user inventory are combined. With no subcommand, all '
            'entries are shown.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inventory\n'
            '  aplet inventory list\n'
            '  aplet inventory search -n firefox neovim\n'
            '  aplet inventory search -c "dev > editors" -t favorite\n'
            '  aplet inventory edit\n'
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
        help='list all inventory entries',
        description=(
            'List all app entries from every inventory layer, plus orphaned apps: '
            'apps recorded as installed that no inventory defines anymore.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inventory list\n'
            '  aplet inventory list --details\n'
            '  aplet inventory list --categories\n'
            '  aplet inventory list --categories --show-tags\n'
            '  aplet inventory list --categories --show-methods\n'
            '  aplet inventory list --tags\n'
            '  aplet inventory list --tag-groups\n'
            '  aplet inventory list --all\n'
            '  aplet inv list'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    inv_list_view_group = inv_list_parser.add_mutually_exclusive_group()
    inv_list_view_group.add_argument(
        '-d',
        '--details',
        action='store_true',
        help='show managers, installers, uninstallers, post-install scripts, probes, installed state, dependencies, category, and tags for each app',
    )
    inv_list_view_group.add_argument(
        '-c',
        '--categories',
        action='store_true',
        help='show apps grouped by category hierarchy',
    )
    inv_list_view_group.add_argument(
        '-t',
        '--tags',
        action='store_true',
        help='show tags for each app on a single line',
    )
    inv_list_view_group.add_argument(
        '-T',
        '--tag-groups',
        action='store_true',
        help='show tags grouped with their related apps',
    )
    inv_list_view_group.add_argument(
        '-a',
        '--all',
        action='store_true',
        help='show all defined installation methods, including unavailable ones',
    )
    inv_list_parser.add_argument(
        '--show-tags',
        action='store_true',
        help='when used with --categories, append tags to app leaves',
    )
    inv_list_parser.add_argument(
        '--show-methods',
        action='store_true',
        help='when used with --categories, append available methods to app leaves',
    )
    inv_list_parser.add_argument(
        '-i',
        '--icons',
        action='store_true',
        help='show icons for apps, categories, or tags depending on the selected list view',
    )
    inv_list_parser.add_argument(
        '-I',
        '--installed',
        action='store_true',
        help='show only installed apps',
    )

    inv_search_parser = inv_subparsers.add_parser(
        'search',
        help='search inventory entries',
        description='Search apps by partial name, category path prefix, or tags.',
        epilog=(
            'Examples:\n'
            '  aplet inventory search -n http\n'
            '  aplet inventory search -c "dev > editors"\n'
            '  aplet inventory search -t recommended favorite\n'
            '  aplet inventory search -n code -t favorite --exclusive\n'
            '  aplet inv search -d -n sublime'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    inv_search_parser.add_argument(
        '-d',
        '--details',
        action='store_true',
        help='show managers, installers, uninstallers, post-install scripts, probes, installed state, dependencies, category, and tags for each app',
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

    inv_rm_parser = inv_subparsers.add_parser(
        'rm',
        help='remove an app from your inventory',
        description=(
            'Remove a single app entry from your user inventory, or from the '
            'inventory given with --inventory.'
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
        '-f', '--force', action='store_true', help='remove without prompting for confirmation'
    )
    _add_inventory_target_argument(inv_rm_parser)

    inv_edit_parser = inv_subparsers.add_parser(
        'edit',
        help='edit your inventory in the built-in editor',
        description=(
            'Edit your user inventory, or the inventory given with --inventory, in the '
            'built-in terminal editor. Invalid YAML or app entries are reported in the editor '
            'and saved only once fixed; accepted text is saved exactly as written. A missing '
            'user inventory opens with the inventory header and is created when you accept. '
            'F2/F3 accept, Ctrl+Q cancels, F1 shows every key.'
        ),
        epilog=(
            'Examples:\n'
            '  aplet inventory edit\n'
            '  aplet inventory edit --inventory ~/shared/alice.yml'
        ),
        formatter_class=RawDescriptionHelpFormatter,
    )
    _add_inventory_target_argument(inv_edit_parser)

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
            '"builtin" without a path registers the inventory bundled with Aplet.'
        ),
    )
    source_add_parser.add_argument('name', metavar='NAME', help='unique source name (lowercase letters, digits, - or _)')
    source_add_parser.add_argument('path', metavar='PATH', nargs='?', help='path to an Aplet inventory file')
    source_rm_parser = source_subparsers.add_parser(
        'rm',
        help='unregister an inventory source',
        description='Unregister a source. Its file and installed apps are left untouched.',
    )
    source_rm_parser.add_argument('name', metavar='NAME', help='source name to unregister')
    source_subparsers.add_parser(
        'list',
        help='list inventory sources',
        description='List sources from lowest to highest priority, followed by your user inventory.',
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
            '                           priority first; manage with `aplet inv source add|rm|list`\n'
            '  DEFAULT_PACKAGE_MANAGER  package manager to prefer, or null to detect it\n'
            '  PREFERENCE               installation method order\n'
            '  ICON_OVERRIDES           icons for `aplet inv list --icons`; sections defaults,\n'
            '                           apps, categories, tags, keywords; "" disables an icon\n'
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

    return parser


def _print_inventory_apps(apps, detailed: bool = False, tag_labels: bool = False) -> None:
    if not apps:
        ut.Display.print_list()
        return
    installed_states = [INVENTORY.is_app_installed(app) for app in apps]
    if detailed:
        ut.Display.print_list([
            _inventory_details(app, installed=installed)
            for app, installed in zip(apps, installed_states)
        ])
        return
    if tag_labels:
        ut.Display.print_list([
            app.inventory_tag_label(installed=installed)
            for app, installed in zip(apps, installed_states)
        ])
        return
    ut.Display.print_list([
        app.inventory_label(
            INVENTORY._ordered_available_methods_for_status(app, installed),
            installed=installed,
            custom_methods=INVENTORY._custom_method_names_for_status(app, installed),
            bootstrap_methods=INVENTORY._bootstrap_method_names_for_status(app, installed),
        )
        for app, installed in zip(apps, installed_states)
    ])


def _inventory_detail_with_icon(app, icon_resolver: ut.IconResolver, *, installed: bool = False) -> str:
    details = _inventory_details(app, installed=installed)
    lines = details.splitlines()
    if not lines:
        return details
    lines[0] = icon_resolver.iconify_app_label(app, lines[0])
    return '\n'.join(lines)


def _inventory_details(app, *, installed: bool) -> str:
    """Return the detail view of ``app``, naming the provider of each manager it must install first."""
    return app.inventory_details(installed=installed, bootstrap=INVENTORY._bootstrap_providers_for_status(app, installed))


def _installed_state_map(apps):
    installed_states = {}
    for app in apps:
        if app not in installed_states:
            installed_states[app] = INVENTORY.is_app_installed(app)
    return installed_states


def _installed_state_list(apps, installed_state_map=None):
    if installed_state_map is None:
        return [INVENTORY.is_app_installed(app) for app in apps]
    return [installed_state_map[app] if app in installed_state_map else INVENTORY.is_app_installed(app) for app in apps]


def _filter_inventory_apps(apps, *, installed_only: bool = False, installed_state_map=None):
    if not installed_only:
        return list(apps)
    if installed_state_map is None:
        return [app for app in apps if INVENTORY.is_app_installed(app)]
    return [app for app in apps if installed_state_map.get(app, False)]


def _print_inventory_list(
    apps,
    *,
    detailed: bool = False,
    tag_labels: bool = False,
    icons: bool = False,
    all_methods: bool = False,
    installed_state_map=None,
    orphans=(),
) -> None:
    if not apps and not orphans:
        ut.Display.print_list()
        return
    icon_resolver = ut.IconResolver() if icons else None
    installed_states = _installed_state_list(apps, installed_state_map)
    orphan_values = [orphan_details(record) if detailed else orphan_label(record) for record in orphans]
    if detailed:
        values = [
            _inventory_detail_with_icon(app, icon_resolver, installed=installed)
            if icon_resolver else _inventory_details(app, installed=installed)
            for app, installed in zip(apps, installed_states)
        ]
        ut.Display.print_list(values + orphan_values)
        return
    if tag_labels:
        values = [
            app.inventory_tag_label(installed=installed)
            for app, installed in zip(apps, installed_states)
        ]
        if icon_resolver:
            values = [icon_resolver.iconify_app_label(app, label) for app, label in zip(apps, values)]
        ut.Display.print_list(values + orphan_values)
        return
    if all_methods:
        values = [
            app.inventory_all_methods_label(
                INVENTORY._ordered_defined_methods_for_status(app, installed),
                INVENTORY._available_method_names_for_status(app, installed),
                installed=installed,
                custom_methods=INVENTORY._custom_method_names_for_status(app, installed),
                bootstrap_methods=INVENTORY._bootstrap_method_names_for_status(app, installed),
            )
            for app, installed in zip(apps, installed_states)
        ]
        if icon_resolver:
            values = [icon_resolver.iconify_app_label(app, label) for app, label in zip(apps, values)]
        ut.Display.print_list(values + orphan_values)
        return
    values = [
        app.inventory_label(
            INVENTORY._ordered_available_methods_for_status(app, installed),
            installed=installed,
            custom_methods=INVENTORY._custom_method_names_for_status(app, installed),
            bootstrap_methods=INVENTORY._bootstrap_method_names_for_status(app, installed),
        )
        for app, installed in zip(apps, installed_states)
    ]
    if icon_resolver:
        values = [icon_resolver.iconify_app_label(app, label) for app, label in zip(apps, values)]
    ut.Display.print_list(values + orphan_values)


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
    """Return the inventory file an edit command modifies, or ``None`` when it is refused.

    Without ``--inventory`` the target is the user inventory, created first
    when ``create`` is true (``add``); ``edit`` passes false and creates it
    only when the edit is accepted. With ``--inventory`` the file must be an
    existing, writable Aplet inventory.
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


def _handle_edit(args) -> int:
    """Edit an inventory in the built-in editor and save it only when accepted and valid."""
    import edital

    target = _edit_target(args, create=False)
    if target is None:
        return 0
    if not _require_terminal():
        return 1
    missing = not target.exists()
    initial = InventoryFile.initial_text() if missing else target.read_bytes().decode('utf-8')
    try:
        result = edital.edit_text(initial, title=str(target), validator=check_inventory_text)
    except ValueError as exc:  # mixed or bare-CR line endings in the file
        logger.error(f"Cannot edit '{target}': {ut.error_text(exc)}")
        return 1
    if result.outcome != 'accepted' or result.text is None:
        return _report_not_saved()
    try:
        InventoryFile.install_text(target, result.text, create_only=missing)
    except FileExistsError as exc:
        logger.error(f"{ut.error_text(exc)}; your edit was not saved")
        return 1
    logger.success(f"Saved {_target_label(target)}")
    _warn_undefined_dependencies(result.text)
    return 0


def _warn_undefined_dependencies(text: str) -> None:
    """Reload the catalog and warn about dependencies in ``text`` that no inventory defines."""
    apps = (yaml.safe_load(text) or {}).get('apps') or {}
    INVENTORY.reload()
    known = {app.name for app in INVENTORY.apps} | set(apps)
    for name, entry in apps.items():
        for dependency in (entry or {}).get('dependencies') or []:
            if dependency not in known:
                logger.warning(f"'{name}' depends on the undefined app '{dependency}'")


def _target_label(target: Path) -> str:
    if target == ut.Config.user_inventory_path():
        return 'your user inventory'
    return f"'{target}'"


def _overridden_source(app) -> str | None:
    """Return the highest-priority layer below the user inventory that defines ``app``."""
    if app is None:
        return None
    if app.source != ut.Config.USER_LAYER:
        return app.source
    return app.hidden_sources[-1] if app.hidden_sources else None


def _handle_rm(args) -> None:
    target = _edit_target(args, create=False)
    if target is None:
        return
    catalog_app = INVENTORY.get_app(args.name)
    if args.name not in InventoryFile(target).app_names():
        if catalog_app is not None and catalog_app.source is not None:
            logger.warning(
                f"'{args.name}' is defined by '{catalog_app.source}', not by {_target_label(target)}; nothing was removed"
            )
        else:
            logger.warning(f"No app match for '{args.name}' in {_target_label(target)}")
        return
    if not args.force:
        answer = logger.prompt(f"Remove '{args.name}' from {_target_label(target)}? [y/N]:").strip().lower()
        if answer not in {'y', 'yes'}:
            logger.debug('Removal cancelled')
            return
    InventoryFile(target).remove(args.name)
    logger.success(f"Removed '{args.name}' from inventory")
    target_layer = INVENTORY.layer_for_path(target)
    if (
        catalog_app is not None
        and target_layer is not None
        and catalog_app.source == target_layer.name
        and catalog_app.hidden_sources
    ):
        logger.info(f"The definition of '{args.name}' from '{catalog_app.hidden_sources[-1]}' is now active")
    INVENTORY.reload()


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
    source_data = ut.Yaml.load(source_path)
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
            removed = ut.Config.remove_source(args.name)
        except KeyError:
            logger.warning(f"No inventory source named '{args.name}'")
            return
        logger.success(f"Unregistered inventory source '{removed.name}'")
        return
    name, path = args.name, args.path
    if name != ut.Config.BUILTIN_SOURCE or path is not None:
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
        added = ut.Config.add_source(name, path)
    except ValueError as exc:
        logger.warning(ut.error_text(exc))
        return
    logger.success(f"Registered inventory source '{added.name}' at '{added.path}'")


def _print_sources() -> None:
    layers = {layer.name: layer for layer in INVENTORY.layers}
    status_labels = {'ok': 'loaded', 'missing': 'file not found', 'invalid': 'invalid'}
    rows: list[str] = []
    for source in ut.Config.sources():
        layer = layers.get(source.name)
        location = ut.Config.BUILTIN_SOURCE if source.builtin else str(source.path)
        if layer is None:
            rows.append(f"{ut.Display.bold(source.name)}  {location}  ({ut.Display.color_dim('not loaded')})")
            continue
        status = status_labels.get(layer.status, layer.status)
        rows.append(f"{ut.Display.bold(source.name)}  {location}  ({len(layer.apps)} apps, {status})")
    user_layer = layers.get(ut.Config.USER_LAYER)
    user_path = ut.Config.user_inventory_path()
    if user_layer is None or user_layer.status == 'missing':
        user_status = 'not created yet'
    else:
        user_status = f"{len(user_layer.apps)} apps, {status_labels.get(user_layer.status, user_layer.status)}"
    rows.append(f"{ut.Display.bold(ut.Config.USER_LAYER)}  {user_path}  ({user_status})")
    print('Inventory layers, lowest priority first:')
    ut.Display.print_list(rows)


def _handle_info(args) -> int:
    report = sysinfo.collect_info(include_versions=args.versions)
    if args.json:
        jsonout.emit(jsonout.envelope('info', 'completed', report))
    else:
        sysinfo.render_text(report)
    return 0


def _main(argv: list[str] | None = None) -> int:
    ARGS = cli_parser().parse_args(argv)
    is_info = ARGS.cmd == 'info'
    initialize_runtime(
        load_inventory=ARGS.cmd not in {'conf', 'info'},
        log_level=_log_level_from_verbosity(ARGS.verbose),
        log_stream=sys.stderr if getattr(ARGS, 'json', False) else None,
        strict_config=not is_info,
        load_config=ARGS.cmd != 'conf',
    )

    if is_info:
        return _handle_info(ARGS)

    if ARGS.cmd == 'conf':
        return _handle_conf(ARGS)

    if ARGS.cmd in {'inventory', 'inv'}:
        if ARGS.inv_cmd == 'edit':
            return _handle_edit(ARGS)
        if ARGS.inv_cmd == 'rm':
            _handle_rm(ARGS)
            return 0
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
            if ARGS.name is None and ARGS.category is None and ARGS.tags is None:
                logger.warning('Specify at least one search filter with --name, --category, or --tags')
                return 0
            try:
                matches = INVENTORY.search_apps(
                    names=ARGS.name,
                    categories=ARGS.category,
                    tags=ARGS.tags,
                    exclusive=ARGS.exclusive,
                )
            except (TypeError, ValueError) as exc:
                logger.warning(ut.error_text(exc))
                return 0
            _print_inventory_apps(matches, detailed=ARGS.details)
            return 0

        if ARGS.inv_cmd == 'list' and (ARGS.show_tags or ARGS.show_methods) and not ARGS.categories:
            logger.warning('--show-tags and --show-methods can only be used with --categories')
            return 0

        installed_state_map = (
            _installed_state_map(INVENTORY._apps)
            if getattr(ARGS, 'installed', False) else None
        )

        list_apps = _filter_inventory_apps(
            INVENTORY._apps,
            installed_only=getattr(ARGS, 'installed', False),
            installed_state_map=installed_state_map,
        )
        orphans = list(getattr(INVENTORY, 'orphans', []))

        if ARGS.inv_cmd == 'list' and ARGS.categories:
            icon_resolver = ut.IconResolver() if ARGS.icons else None
            Console().print(
                INVENTORY.render_category_tree(
                    apps=list_apps,
                    show_tags=ARGS.show_tags,
                    show_methods=ARGS.show_methods,
                    icon_resolver=icon_resolver,
                    show_installed=True,
                    installed_states=installed_state_map,
                    orphans=orphans,
                )
            )
            return 0

        if ARGS.inv_cmd == 'list' and ARGS.tag_groups:
            icon_resolver = ut.IconResolver() if ARGS.icons else None
            Console().print(
                INVENTORY.render_tag_groups(
                    apps=list_apps,
                    icon_resolver=icon_resolver,
                    show_installed=True,
                    installed_states=installed_state_map,
                    orphans=orphans,
                )
            )
            return 0

        if ARGS.inv_cmd == 'list' and ARGS.details:
            _print_inventory_list(
                list_apps,
                detailed=True,
                icons=ARGS.icons,
                installed_state_map=installed_state_map,
                orphans=orphans,
            )
            return 0

        if ARGS.inv_cmd == 'list' and ARGS.tags:
            _print_inventory_list(
                list_apps,
                tag_labels=True,
                icons=ARGS.icons,
                installed_state_map=installed_state_map,
                orphans=orphans,
            )
            return 0

        if ARGS.inv_cmd == 'list' and ARGS.all:
            _print_inventory_list(
                list_apps,
                all_methods=True,
                icons=ARGS.icons,
                installed_state_map=installed_state_map,
                orphans=orphans,
            )
            return 0

        _print_inventory_list(
            list_apps,
            icons=getattr(ARGS, 'icons', False),
            installed_state_map=installed_state_map,
            orphans=orphans,
        )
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
