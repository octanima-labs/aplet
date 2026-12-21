"""Environment report shown by ``aplet info``.

:func:`collect_info` gathers how Aplet sees the host (system facts, the
platform tokens used to match installers, package managers, and Aplet's own
files) into a JSON-compatible mapping. :func:`render_text` prints that mapping
for humans. Collection never raises: values that cannot be determined are
``None``. Hostname and user name are never collected, and paths under the
home directory are reported relative to ``~``.
"""

from pathlib import Path
import os
import platform
import re
import shutil
import sys

from rich.console import Console
from rich.markup import escape

from . import elevation
from . import state
from . import utils as ut


logger = ut.get_logger(__name__)

WSL_DRIVE_PATTERN = re.compile(r'^/mnt/[a-zA-Z]/')
UNKNOWN = 'unknown'


def _mask_path(path: str | Path | None) -> str | None:
    """Return ``path`` as text, relative to ``~`` when it lives under the home directory."""
    if path is None:
        return None
    candidate = Path(path)
    try:
        relative = candidate.relative_to(Path.home())
    except ValueError:
        return str(candidate)
    return str(Path('~').joinpath(relative))


def _is_wsl() -> bool:
    if platform.system() != 'Linux':
        return False
    return 'microsoft' in platform.release().lower() or 'WSL_DISTRO_NAME' in os.environ


def _in_virtualenv() -> bool:
    return sys.prefix != sys.base_prefix


def _is_admin() -> bool | None:
    if os.name == 'nt':
        try:
            import ctypes

            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except (AttributeError, OSError):
            return None
    if hasattr(os, 'geteuid'):
        return os.geteuid() == 0
    return None


def _sudo_available() -> bool | None:
    if os.name == 'nt':
        return None
    return shutil.which('sudo') is not None


def _elevation_tool() -> str | None:
    """Return the tool Aplet elevates with: ``sudo``, ``doas``, or ``None`` (root, Windows, no tool)."""
    if os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0):
        return None
    return elevation.tool()


def _distribution(system: str) -> tuple[str | None, str | None]:
    if system == 'Linux':
        release = ut.Platform.os_release()
        return release.get('NAME') or None, release.get('VERSION_ID') or None
    if system == 'Darwin':
        return 'macOS', platform.mac_ver()[0] or None
    if system == 'Windows':
        return 'Windows', platform.win32_ver()[0] or None
    return None, None


def _system_section() -> dict:
    system = platform.system() or None
    distribution, version = _distribution(system or '')
    bundled = ut.standalone_executable() is not None
    return {
        'os': system,
        'distribution': distribution,
        'version': version,
        'kernel': platform.release() or None,
        'architecture': platform.machine() or None,
        'wsl': _is_wsl(),
        'python': {
            'version': platform.python_version(),
            'executable': _mask_path(sys.executable) if sys.executable else None,
            'virtualenv': not bundled and _in_virtualenv(),
            'bundled': bundled,
        },
        'privileges': {'admin': _is_admin(), 'sudo': _sudo_available(), 'elevation': _elevation_tool()},
    }


def _platform_section() -> dict:
    os_release = None
    if platform.system() == 'Linux':
        release = ut.Platform.os_release()
        distro_id = release.get('ID') or None
        id_like = release.get('ID_LIKE', '').split()
        ids = ([distro_id] if distro_id else []) + id_like
        os_release = {
            'id': distro_id,
            'id_like': id_like,
            'unrecognized': [
                value for value in ids if ut.Platform.maybe_normalize_installer_token(value) is None
            ],
        }
    return {
        'install_tokens': sorted(ut.Platform.host_install_tokens()),
        'os_release': os_release,
        'libc': ut.Platform.host_libc(),
    }


def _effective_default(configured: str | None, quiet: bool = False) -> str | None:
    from .managers import _select_installed_manager, usable_managers

    try:
        return _select_installed_manager(
            usable_managers(ut.Platform.detect_package_managers(announce=False)), configured, quiet=quiet
        )
    except RuntimeError:
        return None


def _manager_version(name: str) -> str | None:
    from .managers import MANAGERS

    manager = MANAGERS.get(name)
    return manager.version() if manager is not None else None


def _manager_unavailable_reason(name: str) -> str | None:
    """Return why a manager found on ``PATH`` is still unusable, for managers that check (gitnest)."""
    from .managers import MANAGERS

    reason_for = getattr(MANAGERS.get(name), 'unavailable_reason', None)
    return reason_for() if reason_for is not None else None


def _manager_path(name: str, located: str | None) -> str | None:
    """Return the executable a manager runs: its own choice when it makes one (gitnest), else ``located``."""
    from .managers import MANAGERS

    executable_for = getattr(MANAGERS.get(name), 'executable_path', None)
    chosen = executable_for() if located is not None and executable_for is not None else None
    return chosen or located


def package_managers_report(include_versions: bool = False, *, quiet: bool = False) -> dict:
    """Return how Aplet sees the package managers of the host.

    Used by ``aplet info`` and ``aplet doctor``. The settings come from
    :class:`~aplet.utils.Config` (built-in defaults when it is not loaded).

    Args:
        include_versions: Also query each manager found for its version.
        quiet: Log at debug level that the configured default manager is
            unavailable, instead of as an error.

    Returns:
        A mapping with ``preference`` (the method order), ``configured_default``
        (``DEFAULT_PACKAGE_MANAGER`` or ``None``), ``default`` (the manager
        Aplet uses, or ``None`` when none is usable), and ``managers``: every
        supported manager in preference order, with ``name``, ``available``,
        ``unavailable_reason`` (why a manager found on ``PATH`` is unusable),
        ``path`` (relative to ``~`` under the home directory), ``virtualenv``,
        ``wsl_interop``, and, with ``include_versions``, ``version``.
    """
    located = ut.Platform.locate_package_managers()
    preference = list(ut.Config.get('PREFERENCE') or ut.Config.DEFAULT_PREFERENCE)
    ordered = [name for name in preference if name in located]
    ordered += [name for name in located if name not in ordered]
    configured = ut.Config.get('DEFAULT_PACKAGE_MANAGER') or None
    wsl = _is_wsl()
    in_venv = _in_virtualenv()
    managers = []
    for name in ordered:
        reason = _manager_unavailable_reason(name) if located[name] is not None else None
        path = _manager_path(name, located[name])
        entry = {
            'name': name,
            'available': path is not None and reason is None,
            'unavailable_reason': reason,
            'path': _mask_path(path),
            'virtualenv': bool(path) and in_venv and Path(path).is_relative_to(Path(sys.prefix)),
            'wsl_interop': bool(path) and wsl and WSL_DRIVE_PATTERN.match(path) is not None,
        }
        if include_versions:
            entry['version'] = _manager_version(name) if path is not None else None
        managers.append(entry)
    return {
        'preference': preference,
        'configured_default': configured,
        'default': _effective_default(configured, quiet),
        'managers': managers,
    }


def _config_status() -> str:
    """Return ``ok``, ``missing``, or ``invalid`` for the user config file, loading it when needed.

    ``missing`` means Aplet runs on built-in defaults (and any system config
    file); the settings, including the sources, are still known.
    """
    if not ut.Config.data:
        try:
            ut.Config.load()
        except Exception as exc:  # any load failure means the file is unusable
            logger.debug(f"Unable to load config file: {exc}")
            return 'invalid'
    return 'ok' if ut.Config.FILE.exists() else 'missing'


def _file_entry(path: Path) -> dict:
    return {'path': _mask_path(path), 'exists': path.exists()}


def _aplet_section(config_status: str) -> dict:
    executable = ut.standalone_executable()
    return {
        'version': ut.aplet_version(),
        'installation': 'standalone' if executable is not None else 'python',
        'executable': _mask_path(executable),
        'config': {'path': _mask_path(ut.Config.FILE), 'status': config_status},
        'user_inventory': _file_entry(ut.Config.user_inventory_path()),
        'state': _file_entry(state.default_state_path()),
        'logs': _file_entry(ut.log_dir()),
        'sources': len(ut.Config.sources()) if config_status != 'invalid' else None,
    }


def _safe(name: str, builder, fallback: dict, *args) -> dict:
    try:
        return builder(*args)
    except Exception as exc:  # the report must never stop on one section
        logger.debug(f"Unable to collect '{name}' info: {exc}")
        return fallback


def collect_info(include_versions: bool = False) -> dict:
    """Collect the ``aplet info`` report.

    Args:
        include_versions: Also query each available package manager for its
            version. When false, the only package manager command that runs
            is ``gitnest --yaml --version``, once, to decide whether gitnest is usable.

    Returns:
        A JSON-compatible mapping with the sections ``system``, ``platform``,
        ``package_managers``, and ``aplet`` (the ``result`` of the
        ``aplet info --json`` envelope, see :mod:`aplet.jsonout`). Values
        that cannot be determined are ``None``. The inventory is never loaded.
        ``aplet.installation`` is ``standalone`` when the standalone
        executable runs Aplet (``aplet.executable`` is then its location and
        ``system.python.bundled`` is true; a bundled interpreter is never
        reported as a virtual environment) and ``python`` otherwise, with
        ``aplet.executable`` ``None``. ``system.privileges.elevation`` is the
        tool Aplet elevates with (``sudo`` or ``doas``, see
        :func:`aplet.elevation.tool`), ``None`` as root, on Windows, or when
        neither is available; ``system.privileges.sudo`` says whether ``sudo``
        is installed. ``platform.libc`` is the C library of a Linux host
        (``glibc`` or ``musl``, see :meth:`aplet.utils.Platform.host_libc`),
        ``None`` when unknown or on other systems.
    """
    config_status = _safe('config', lambda: {'status': _config_status()}, {'status': 'invalid'})['status']
    return {
        'system': _safe('system', _system_section, {
            'os': None, 'distribution': None, 'version': None, 'kernel': None,
            'architecture': None, 'wsl': None,
            'python': {'version': None, 'executable': None, 'virtualenv': None, 'bundled': None},
            'privileges': {'admin': None, 'sudo': None, 'elevation': None},
        }),
        'platform': _safe('platform', _platform_section, {'install_tokens': [], 'os_release': None, 'libc': None}),
        'package_managers': _safe(
            'package_managers',
            package_managers_report,
            {'preference': [], 'configured_default': None, 'default': None, 'managers': []},
            include_versions,
        ),
        'aplet': _safe('aplet', _aplet_section, {
            'version': None,
            'installation': None,
            'executable': None,
            'config': {'path': None, 'status': config_status},
            'user_inventory': {'path': None, 'exists': None},
            'state': {'path': None, 'exists': None},
            'logs': {'path': None, 'exists': None},
            'sources': None,
        }, config_status),
    }


def _value(value) -> str:
    return UNKNOWN if value is None or value == '' else str(value)


def _privileges_label(system: dict) -> str:
    """Return the privileges row of the text report.

    A regular user on POSIX gets the elevation tool (``user, elevates with
    doas``, or ``user, no sudo or doas``); root gets whether ``sudo`` is
    installed (``root, sudo available``); Windows gets ``user`` or
    ``administrator`` alone.
    """
    privileges = system['privileges']
    admin = privileges['admin']
    if admin is None:
        label = UNKNOWN
    elif admin:
        label = 'administrator' if system['os'] == 'Windows' else 'root'
    else:
        label = 'user'
    sudo = privileges['sudo']
    if admin is False and sudo is not None:
        tool = privileges.get('elevation')
        return f"{label}, elevates with {tool}" if tool else f"{label}, no sudo or doas"
    if sudo is True:
        label += ', sudo available'
    elif sudo is False:
        label += ', no sudo'
    return label


def _system_rows(system: dict) -> list[tuple[str, str]]:
    distribution = _value(system['distribution'])
    if system['version']:
        distribution += f" {system['version']}"
    python = system['python']
    python_label = _value(python['version'])
    flags = ('bundled' if python.get('bundled') else None, 'virtualenv' if python['virtualenv'] else None)
    details = [value for value in (python['executable'], *flags) if value]
    if details:
        python_label += f" ({', '.join(details)})"
    return [
        ('OS', _value(system['os'])),
        ('Distribution', distribution),
        ('Kernel', _value(system['kernel'])),
        ('Architecture', _value(system['architecture'])),
        ('WSL', _value(None if system['wsl'] is None else ('yes' if system['wsl'] else 'no'))),
        ('Python', python_label),
        ('Privileges', _privileges_label(system)),
    ]


def _platform_rows(platform_info: dict) -> list[tuple[str, str]]:
    rows = [('Install tokens', ', '.join(platform_info['install_tokens']) or UNKNOWN)]
    os_release = platform_info['os_release']
    if os_release is not None:
        ids = ([os_release['id']] if os_release['id'] else []) + os_release['id_like']
        labels = [
            f"{value} (not recognized)" if value in os_release['unrecognized'] else value
            for value in ids
        ]
        rows.append(('Distro IDs', ', '.join(labels) or UNKNOWN))
        # Only Linux hosts have OS release data, and a C library token to match.
        rows.append(('C library', _value(platform_info.get('libc'))))
    return rows


def _manager_line(entry: dict, default: str | None, symbols: bool) -> str:
    if symbols:
        mark = '[green]✓[/green]' if entry['available'] else '[dim]✗[/dim]'
    else:
        mark = 'yes' if entry['available'] else 'no '
    parts = [f"{mark} {escape(entry['name']):<8}"]
    if entry['available']:
        parts.append(escape(entry['path'] or UNKNOWN))
        if 'version' in entry:
            parts.append(escape(_value(entry['version'])))
        if entry['name'] == default:
            parts.append('[bold]default[/bold]' if symbols else 'default')
        if entry['virtualenv']:
            parts.append('(virtualenv)')
        if entry['wsl_interop']:
            parts.append('[yellow]⚠ Windows binary (WSL interop)[/yellow]' if symbols else 'Windows binary (WSL interop)')
    elif entry.get('unavailable_reason'):
        parts.append(escape(entry['path'] or UNKNOWN))
        parts.append(escape(f"({entry['unavailable_reason']})"))
    return '  '.join(parts).rstrip()


def _aplet_rows(aplet: dict) -> list[tuple[str, str]]:
    config = aplet['config']
    config_label = _value(config['path'])
    if config['status'] != 'ok':
        config_label += f" ({config['status']})"

    def file_label(entry: dict) -> str:
        label = _value(entry['path'])
        if entry['exists'] is False:
            label += ' (not created yet)'
        return label

    installation = _value(aplet.get('installation'))
    if aplet.get('executable'):
        installation += f" ({aplet['executable']})"
    return [
        ('Version', _value(aplet['version'])),
        ('Installation', installation),
        ('Config', config_label),
        ('User inventory', file_label(aplet['user_inventory'])),
        ('State', file_label(aplet['state'])),
        ('Logs', file_label(aplet['logs'])),
        ('Sources', _value(aplet['sources'])),
    ]


def render_text(report: dict, console: Console | None = None) -> None:
    """Print ``report`` (from :func:`collect_info`) as grouped, human-readable sections.

    Colors and symbols are used only when stdout is a terminal that supports
    them; otherwise the output is plain text suitable for pasting.
    """
    symbols = ut.Display.supports_color()
    console = console or Console(no_color=not symbols, highlight=False)

    def heading(title: str) -> None:
        console.print(f"[bold]{title}[/bold]" if symbols else title, soft_wrap=True)

    def rows(values: list[tuple[str, str]]) -> None:
        for label, value in values:
            console.print(f"  {label:<16}{escape(value)}", soft_wrap=True)

    heading('System')
    rows(_system_rows(report['system']))
    console.print()
    heading('Platform matching')
    rows(_platform_rows(report['platform']))
    console.print()
    heading('Package managers')
    managers = report['package_managers']
    if managers['configured_default']:
        rows([('Configured', managers['configured_default'])])
    for entry in managers['managers']:
        console.print(f"  {_manager_line(entry, managers['default'], symbols)}", soft_wrap=True)
    console.print()
    heading('Aplet')
    rows(_aplet_rows(report['aplet']))
