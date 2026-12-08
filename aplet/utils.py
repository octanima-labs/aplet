from dataclasses import dataclass
from pathlib import Path

import json
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tuning
import warnings
import yaml
from confease import DEF, SYS, USR, Confease, ConfeaseWarning


PACKAGE_DIR: Path = Path(__file__).parent
RESOURCE_DIR: Path = PACKAGE_DIR / 'resources'
LOG_FILE: Path = Path.home() / '.local' / 'state' / 'aplet' / 'aplet.log'


def configure_logging(level: str = 'INFO', stream=None) -> None:
    """Configure file and console logging.

    Args:
        level: Root log level name.
        stream: Console stream; ``None`` keeps the default (stdout). Pass
            ``sys.stderr`` when stdout must carry only machine-readable output.
    """
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    tuning.basicConfig(
        filename=str(LOG_FILE),
        console=True,
        level=level,
        max_bytes='10 MB',
        backup_count=3,
        stream=stream,
    )


def get_logger(name: str):
    return tuning.getLogger(name)


def error_text(exc: BaseException) -> str:
    """Return the message of ``exc`` ready to log.

    Aplet's errors start with ``[-] `` so they read well when raised; the
    logger adds its own level marker, so log messages drop that prefix.
    """
    return str(exc).removeprefix('[-] ')


class Display:
    ANSI_RESET = '\033[0m'
    ANSI_BOLD = '\033[1m'
    ANSI_BOLD_GREEN = '\033[1;92m'
    ANSI_DIM = '\033[90m'
    ANSI_RED = '\033[91m'
    ANSI_KEY = '\033[92m'
    ANSI_VALUE = '\033[96m'
    ANSI_SPECIAL = '\033[93m'
    ANSI_WARNING = '\033[95m'

    @staticmethod
    def supports_color() -> bool:
        return sys.stdout.isatty() and 'NO_COLOR' not in os.environ

    @staticmethod
    def apply(text: str, color: str, *, force: bool = False) -> str:
        if not force and not Display.supports_color():
            return text
        return f"{color}{text}{Display.ANSI_RESET}"

    @staticmethod
    def color_key(text: str, *, force: bool = False) -> str:
        return Display.apply(text, Display.ANSI_KEY, force=force)

    @staticmethod
    def color_value(text: str, *, force: bool = False) -> str:
        return Display.apply(text, Display.ANSI_VALUE, force=force)

    @staticmethod
    def color_special(text: str, *, force: bool = False) -> str:
        return Display.apply(text, Display.ANSI_SPECIAL, force=force)

    @staticmethod
    def color_warning(text: str, *, force: bool = False) -> str:
        """Color text that needs attention but is not an error, such as a manager to install first."""
        return Display.apply(text, Display.ANSI_WARNING, force=force)

    @staticmethod
    def color_dim(text: str, *, force: bool = False) -> str:
        return Display.apply(text, Display.ANSI_DIM, force=force)

    @staticmethod
    def color_red(text: str, *, force: bool = False) -> str:
        return Display.apply(text, Display.ANSI_RED, force=force)

    @staticmethod
    def bold(text: str, *, force: bool = False) -> str:
        return Display.apply(text, Display.ANSI_BOLD, force=force)

    @staticmethod
    def bold_green(text: str, *, force: bool = False) -> str:
        return Display.apply(text, Display.ANSI_BOLD_GREEN, force=force)

    @staticmethod
    def print_list(*args) -> None:
        if len(args) == 0:
            print('<empty list>')
            return
        if len(args) == 1 and isinstance(args[0], list):
            values = args[0]
        else:
            values = list(args)
        for ind, val in enumerate(values, 1):
            print(f"{ind:>3d}. {val}")


class Yaml:
    @staticmethod
    def load(path: str | Path):
        with open(path, 'r') as file:
            return yaml.safe_load(file)


class Shell:
    @staticmethod
    def quote(value: str) -> str:
        """Quote ``value`` as one argument for the shell :meth:`run` uses (bash, or PowerShell on Windows)."""
        if platform.system() == 'Windows':
            return "'" + value.replace("'", "''") + "'"
        return shlex.quote(value)

    @staticmethod
    def run(cmd: str, **kwargs) -> subprocess.CompletedProcess:
        capture_output = kwargs.pop('capture_output', True)
        check = kwargs.pop('check', True)
        timeout = kwargs.pop('timeout', None)
        input_data = kwargs.pop('input', None)
        kwargs.setdefault('text', True)
        if kwargs['text']:
            # Windows PowerShell writes in the console's OEM code page (cp850 on a
            # Spanish system), not UTF-8; never let an odd byte crash the reader.
            if platform.system() == 'Windows':
                kwargs.setdefault('encoding', 'oem')
            kwargs.setdefault('errors', 'replace')
        if capture_output:
            kwargs.setdefault('stdout', subprocess.PIPE)
            kwargs.setdefault('stderr', subprocess.PIPE)
        if input_data is not None:
            kwargs.setdefault('stdin', subprocess.PIPE)
        if platform.system() == 'Windows':
            popen_args = (['powershell.exe', '-NoProfile', '-Command', cmd],)
            use_process_group = False
        else:
            popen_args = (cmd,)
            kwargs.setdefault('shell', True)
            kwargs.setdefault('executable', 'bash')
            use_process_group = kwargs.get('start_new_session') is True
        process = subprocess.Popen(*popen_args, **kwargs)
        try:
            stdout, stderr = process.communicate(input=input_data, timeout=timeout)
        except KeyboardInterrupt:
            if use_process_group:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            else:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                if use_process_group:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    process.kill()
                process.wait()
            raise
        except subprocess.TimeoutExpired as exc:
            process.kill()
            stdout, stderr = process.communicate()
            exc.output = stdout
            exc.stderr = stderr
            raise

        result = subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)
        if check and result.returncode != 0:
            raise subprocess.CalledProcessError(
                result.returncode,
                result.args,
                output=result.stdout,
                stderr=result.stderr,
            )
        return result


class Platform:
    PACKAGE_MANAGERS = {
        'apt': 'Debian/Ubuntu/Kali',
        'dnf': 'Fedora/RHEL/CentOS',
        'yum': 'RHEL/CentOS (Older)',
        'pacman': 'Arch/Manjaro',
        'yay': 'Arch/Manjaro (AUR)',
        'zypper': 'openSUSE',
        'brew': 'macOS (Homebrew)',
        'choco': 'Windows (Chocolatey)',
        'scoop': 'Windows (Scoop)',
        'winget': 'Windows (WinGet)',
        'flatpak': 'Flatpak',
        'snap': 'Snap',
        'npm': 'npm',
        'pip': 'pip',
        'pipx': 'pipx',
    }
    INSTALLER_ALIASES = {
        'windows': 'win',
        'archlinux': 'arch',
    }
    VALID_INSTALLER_TOKENS = {
        'linux',
        'ubuntu',
        'debian',
        'arch',
        'manjaro',
        'centos',
        'fedora',
        'rhel',
        'opensuse',
        'kali',
        'macos',
        'win',
    }
    LINUX_DISTRO_TOKENS = {
        'ubuntu',
        'debian',
        'arch',
        'manjaro',
        'centos',
        'fedora',
        'rhel',
        'opensuse',
        'kali',
    }

    @classmethod
    def detect_package_managers(cls, announce: bool = True) -> list[str] | None:
        found: list[str] = []
        for cmd in cls.PACKAGE_MANAGERS:
            if shutil.which(cmd):
                found.append(cmd)
        if announce:
            get_logger(__name__).debug(f"Package managers found: {', '.join(found)}")
        return found if found else None

    @classmethod
    def normalize_installer_token(cls, token: str) -> str:
        normalized = cls.INSTALLER_ALIASES.get(token.lower(), token.lower())
        if normalized not in cls.VALID_INSTALLER_TOKENS:
            raise ValueError(f"[-] Unknown installer platform token '{token}'")
        return normalized

    @classmethod
    def maybe_normalize_installer_token(cls, token: str) -> str | None:
        normalized = cls.INSTALLER_ALIASES.get(token.lower(), token.lower())
        return normalized if normalized in cls.VALID_INSTALLER_TOKENS else None

    @classmethod
    def installer_tokens(cls, name: str) -> list[str]:
        tokens = [cls.normalize_installer_token(token) for token in name.split('_') if token]
        if not tokens:
            raise ValueError(f"[-] Invalid installer name '{name}'")
        if 'linux' in tokens and any(token in cls.LINUX_DISTRO_TOKENS for token in tokens if token != 'linux'):
            raise ValueError(f"[-] Installer '{name}' cannot mix 'linux' with Linux distro-specific tokens")
        return tokens

    @classmethod
    def os_release(cls) -> dict[str, str]:
        """Return the host's freedesktop OS release data.

        Returns:
            The parsed ``os-release`` key/value pairs, or an empty mapping when
            the host provides no such file (non-Linux hosts, minimal containers).
        """
        try:
            return dict(platform.freedesktop_os_release())
        except OSError:
            return {}

    @classmethod
    def locate_package_managers(cls) -> dict[str, str | None]:
        """Return every supported package manager mapped to its resolved executable path.

        Covers the names in :attr:`PACKAGE_MANAGERS` plus ``gitnest``. Managers that
        are not found on ``PATH`` map to ``None``.
        """
        names = [*cls.PACKAGE_MANAGERS, 'gitnest']
        return {name: shutil.which(name) for name in names}

    @classmethod
    def user_tool_dirs(cls) -> list[Path]:
        """Return the per-user directories where bootstrapped package managers usually land.

        On every platform this is ``~/.local/bin`` (pip's user scheme on POSIX
        and pipx's app directory). On POSIX hosts it adds pyenv's ``bin`` and
        ``shims`` directories under ``PYENV_ROOT`` (default ``~/.pyenv``). On
        Windows it adds pyenv-win's ``bin`` and ``shims`` directories and every
        per-user Python ``Scripts`` directory under ``%APPDATA%\\Python``.
        The directories may not exist; see :meth:`extend_process_path`.
        """
        home = Path.home()
        dirs = [home.joinpath('.local', 'bin')]
        if platform.system() == 'Windows':
            pyenv_win = home.joinpath('.pyenv', 'pyenv-win')
            dirs += [pyenv_win.joinpath('bin'), pyenv_win.joinpath('shims')]
            appdata = os.environ.get('APPDATA')
            if appdata:
                dirs += sorted(Path(appdata).joinpath('Python').glob('*/Scripts'))
            return dirs
        pyenv_root = Path(os.environ.get('PYENV_ROOT') or home.joinpath('.pyenv')).expanduser()
        return dirs + [pyenv_root.joinpath('bin'), pyenv_root.joinpath('shims')]

    @staticmethod
    def extend_process_path(dirs: list[Path]) -> list[Path]:
        """Append each existing directory that is not on ``PATH`` yet to this process's ``PATH``.

        Only Aplet's own environment changes (and so ``shutil.which`` and the
        commands it starts); shell profiles are left untouched. Entries already
        on ``PATH`` keep their priority.

        Returns:
            The directories that were added, in order.
        """
        def key(path) -> str:
            return os.path.normcase(os.path.realpath(os.path.expanduser(str(path))))

        entries = [entry for entry in os.environ.get('PATH', '').split(os.pathsep) if entry]
        present = {key(entry) for entry in entries}
        added: list[Path] = []
        for directory in dirs:
            if not directory.is_dir() or key(directory) in present:
                continue
            entries.append(str(directory))
            present.add(key(directory))
            added.append(directory)
        if added:
            os.environ['PATH'] = os.pathsep.join(entries)
        return added

    @classmethod
    def host_install_tokens(cls) -> set[str]:
        """Return the platform tokens this host matches for installer and probe keys.

        On Linux the set always contains ``linux`` plus every recognized token
        from the OS release ``ID`` and ``ID_LIKE`` fields; Windows yields
        ``win`` and macOS ``macos``.
        """
        system = platform.system().lower()
        if system == 'linux':
            tokens = {'linux'}
            release_data = cls.os_release()
            id_like = release_data.get('ID_LIKE', '')
            for token in id_like.split():
                normalized = cls.maybe_normalize_installer_token(token)
                if normalized is not None:
                    tokens.add(normalized)
            distro_id = release_data.get('ID')
            if distro_id:
                normalized = cls.maybe_normalize_installer_token(distro_id)
                if normalized is not None:
                    tokens.add(normalized)
            return tokens
        if system == 'windows':
            return {'win'}
        if system == 'darwin':
            return {'macos'}
        return {system}


class Files:

    @staticmethod
    def expand_path(path: str | Path) -> Path:
        return Path(os.path.expanduser(os.path.expandvars(str(path))))

    @staticmethod
    def _expand_patch_placeholders(lines: list[str]) -> list[str]:
        """Expand ``{{cmd:...}}`` in each line (see :func:`aplet.placeholders.expand_commands`)."""
        from .placeholders import expand_commands

        return [expand_commands(line) for line in lines]

    @staticmethod
    def _nearest_existing_parent(path: Path) -> Path:
        current = path
        while not current.exists():
            if current.parent == current:
                return current
            current = current.parent
        return current

    @staticmethod
    def _can_create_directly(path: Path) -> bool:
        existing_parent = Files._nearest_existing_parent(path.parent)
        return os.access(existing_parent, os.W_OK | os.X_OK)

    @staticmethod
    def _can_patch_directly(path: Path) -> bool:
        if path.exists():
            return os.access(path, os.R_OK) and os.access(path, os.W_OK)
        return Files._can_create_directly(path)

    @staticmethod
    def _can_write_directly(path: Path) -> bool:
        if path.exists():
            return os.access(path, os.W_OK)
        return Files._can_create_directly(path)

    @staticmethod
    def _can_remove_directly(path: Path) -> bool:
        if not path.exists():
            return True
        parent = Files._nearest_existing_parent(path.parent)
        return os.access(parent, os.W_OK | os.X_OK)

    @staticmethod
    def _run_privileged_helper(payload: dict) -> None:
        if platform.system() == 'Windows':
            raise PermissionError('[!] Automatic elevated file operations are not supported on Windows; run Aplet from an elevated PowerShell')

        helper_cmd = [sys.executable, '-m', 'aplet.file_helper']
        if not hasattr(os, 'geteuid') or os.geteuid() != 0:
            helper_cmd.insert(0, 'sudo')
        subprocess.run(helper_cmd, input=json.dumps(payload), text=True, check=True)

    @staticmethod
    def write_text(path: str | Path, content: str, create_parents: bool = False) -> None:
        target_path = Files.expand_path(path)
        if Files._can_write_directly(target_path):
            try:
                from . import file_helper
                file_helper.write_text_impl(target_path, content, create_parents=create_parents)
                return
            except PermissionError:
                pass
        Files._run_privileged_helper(
            {
                'action': 'write_text',
                'path': str(target_path),
                'content': content,
                'create_parents': create_parents,
            }
        )

    @staticmethod
    def remove_path(path: str | Path, missing_ok: bool = False) -> None:
        target_path = Files.expand_path(path)
        if Files._can_remove_directly(target_path):
            try:
                from . import file_helper
                file_helper.remove_path_impl(target_path, missing_ok=missing_ok)
                return
            except PermissionError:
                pass
        Files._run_privileged_helper(
            {
                'action': 'remove_path',
                'path': str(target_path),
                'missing_ok': missing_ok,
            }
        )

    @staticmethod
    def patch_file(path: str | Path, block_id: str, patch: str | list[str], app_name: str = 'PATCH') -> None:
        target_path = Files.expand_path(path)
        if isinstance(patch, str):
            lines = [patch]
        elif isinstance(patch, list) and all(isinstance(line, str) for line in patch):
            lines = list(patch)
        else:
            raise TypeError(f"Unsupported type for param 'patch' ({type(patch)})")
        lines = Files._expand_patch_placeholders(lines)
        if Files._can_patch_directly(target_path):
            try:
                from . import file_helper
                file_helper.patch_file_impl(target_path, app_name, block_id, lines)
                return
            except PermissionError:
                pass
        Files._run_privileged_helper(
            {
                'action': 'patch_file',
                'path': str(target_path),
                'app_name': app_name,
                'block_id': block_id,
                'lines': lines,
            }
        )


class Icons:
    FILE = RESOURCE_DIR / 'icons.yml'
    OVERRIDE_SECTIONS = {'defaults', 'apps', 'categories', 'tags', 'keywords'}
    _ICON_SETS: dict[str, dict[str, str]] | None = None

    @staticmethod
    def _normalize_override_value(value: str) -> str:
        stripped = value.strip()
        return stripped if stripped else ''

    @classmethod
    def _normalize_override_mapping(cls, section_name: str, mapping: object) -> dict[str, str]:
        if not isinstance(mapping, dict):
            raise TypeError(f"[-] Config key 'ICON_OVERRIDES.{section_name}' must be a mapping")
        normalized: dict[str, str] = {}
        for key, value in mapping.items():
            if not isinstance(key, str):
                raise TypeError(f"[-] Config key 'ICON_OVERRIDES.{section_name}' must use string keys")
            if not isinstance(value, str):
                raise TypeError(f"[-] Config key 'ICON_OVERRIDES.{section_name}.{key}' must be a string")
            normalized[key.strip().lower()] = cls._normalize_override_value(value)
        return normalized

    @classmethod
    def normalize_overrides(cls, overrides: object) -> dict[str, dict[str, str]]:
        if overrides is None:
            return {}
        if not isinstance(overrides, dict):
            raise TypeError("[-] Config key 'ICON_OVERRIDES' must be a mapping")
        normalized: dict[str, dict[str, str]] = {}
        for section_name, section_value in overrides.items():
            if not isinstance(section_name, str):
                continue
            section_key = section_name.strip().lower()
            if section_key not in cls.OVERRIDE_SECTIONS:
                continue
            normalized[section_key] = cls._normalize_override_mapping(section_key, section_value)
        return normalized

    @classmethod
    def _normalize_file_mapping(cls, section_name: str, mapping: object) -> dict[str, str]:
        if mapping is None:
            return {}
        if not isinstance(mapping, dict):
            raise TypeError(f"[-] Icon file section '{section_name}' must be a mapping")
        normalized: dict[str, str] = {}
        for key, value in mapping.items():
            if not isinstance(key, str):
                raise TypeError(f"[-] Icon file section '{section_name}' must use string keys")
            if not isinstance(value, str):
                raise TypeError(f"[-] Icon file section '{section_name}.{key}' must be a string")
            normalized[key.strip().lower()] = cls._normalize_override_value(value)
        return normalized

    @classmethod
    def _load_icon_sets(cls) -> dict[str, dict[str, str]]:
        icon_data = Yaml.load(cls.FILE) or {}
        if not isinstance(icon_data, dict):
            raise TypeError(f"[-] Icon file '{cls.FILE.name}' must contain a mapping")
        return {
            'apps': cls._normalize_file_mapping('apps', icon_data.get('apps')),
            'keywords': cls._normalize_file_mapping('keywords', icon_data.get('keywords')),
        }

    @classmethod
    def icon_sets(cls) -> dict[str, dict[str, str]]:
        if cls._ICON_SETS is None:
            cls._ICON_SETS = cls._load_icon_sets()
        return cls._ICON_SETS


@dataclass(frozen=True)
class InventorySource:
    """A registered inventory source from the config file.

    Attributes:
        name: Unique source name shown to the user and recorded in install state.
        path: Resolved location of the inventory file.
        builtin: Whether the source is the inventory bundled with Aplet.
    """

    name: str
    path: Path
    builtin: bool = False


class ConfigError(ValueError):
    """The config file cannot be loaded or holds settings Aplet cannot use.

    Attributes:
        path: Config file that was being loaded.
        reason: Human-readable cause, without the ``[-]`` log prefix.
    """

    def __init__(self, path: Path, reason: object):
        self.path = path
        self.reason = error_text(reason).strip()
        super().__init__(f"Invalid config file '{path}': {self.reason}")


class _RecordingEditor:
    """Embedded editor for Confease that remembers whether the last edit was accepted.

    Confease's ``edit_file()`` returns the same value for both outcomes, so
    Aplet assigns this editor to read the outcome afterwards.
    """

    def __init__(self):
        self.outcome: str | None = None

    def edit(self, initial_text: str, *, title: str, validator=None):
        import edital

        result = edital.edit_text(initial_text, title=title, validator=validator)
        self.outcome = result.outcome
        return result


class Config:
    """Aplet configuration: built-in defaults, a system file, and the user file.

    Settings combine per key in increasing priority: :meth:`defaults`, the
    system ``config.yaml`` (``$XDG_CONFIG_DIRS``/``/etc/xdg`` on Linux and
    macOS, ``%PROGRAMDATA%`` on Windows), and the user ``config.yaml``
    (``~/.config/aplet/config.yaml`` on Linux and macOS,
    ``%LOCALAPPDATA%\\aplet\\config.yaml`` on Windows). Lists are taken whole
    from the highest-priority file that defines them; mappings such as
    ``VERSIONS`` combine per key. The user file holds only
    the user's overrides and is created when first saved. The user inventory
    lives next to it.

    Loading and writing go through Confease; :meth:`_normalize` holds Aplet's
    rules and is used both to interpret the loaded configuration and to reject
    edits and writes that Aplet cannot use.
    """

    APP_NAME = 'aplet'
    FILE_NAME = 'config.yaml'
    FILE: Path  # user config file; set by _bind() from Confease.path
    BUILTIN_INVENTORY_PATH = RESOURCE_DIR / 'inventory.yml'
    USER_INVENTORY_FILE_NAME = 'inventory.yml'
    BUILTIN_SOURCE = 'builtin'
    USER_LAYER = 'user'
    SOURCE_NAME_PATTERN = re.compile(r'^[a-z0-9][a-z0-9_-]*$')
    OBSOLETE_INVENTORY_KEY = 'DEFAULT_INVENTORY_PATH'
    OBSOLETE_REPO_DIR_KEY = 'DEFAULT_REPO_DIR'
    REMOVED_PREFERENCE_TOKENS = {'git': 'gitnest'}
    DEFAULT_PREFERENCE = [
        'apt',
        'pacman',
        'yay',
        'yum',
        'dnf',
        'zypper',
        'brew',
        'choco',
        'scoop',
        'winget',
        'gitnest',
        'npm',
        'pip',
        'pipx',
        'flatpak',
        'snap',
        'custom_installers',
    ]
    VALID_PREFERENCE_TOKENS = set(DEFAULT_PREFERENCE)
    ORIGIN_LABELS = {DEF: 'default', SYS: 'system', USR: 'user'}
    data: dict[str, object] = {}
    obsolete_inventory_path: str | None = None
    obsolete_repo_dir: bool = False
    load_warnings: list[str] = []
    _conf: Confease | None = None

    @classmethod
    def defaults(cls) -> dict[str, object]:
        """Return the built-in value of every setting.

        ``ICON_OVERRIDES`` declares its empty sections so their structure
        shows in the commented defaults. ``VERSIONS`` maps app names to the
        version installed when none is requested (pins); pins from the system
        and user files combine per app.
        """
        return {
            'INVENTORY_SOURCES': [{'name': cls.BUILTIN_SOURCE, 'path': cls.BUILTIN_SOURCE}],
            'DEFAULT_PACKAGE_MANAGER': None,
            'PREFERENCE': list(cls.DEFAULT_PREFERENCE),
            'VERSIONS': {},
            'ICON_OVERRIDES': {section: {} for section in ('defaults', 'apps', 'categories', 'tags', 'keywords')},
        }

    @classmethod
    def system_files(cls) -> tuple[Path, ...]:
        """Return the system config files Aplet reads, most important first."""
        conf = cls._conf if cls._conf is not None else cls._bind()
        return conf.system_paths

    @classmethod
    def _bind(cls) -> Confease:
        """Create an unloaded Confease instance and refresh :attr:`FILE` from the environment."""
        cls._conf = Confease.for_app(
            cls.APP_NAME,
            cls.FILE_NAME,
            items=cls.defaults(),
            autoload=False,
            validator=cls._normalize,
        )
        cls.FILE = cls._conf.path
        return cls._conf

    @classmethod
    def user_inventory_path(cls) -> Path:
        """Return the fixed location of the user inventory, next to the user config file."""
        return cls.FILE.parent.joinpath(cls.USER_INVENTORY_FILE_NAME)

    @classmethod
    def is_read_only_inventory(cls, path: str | Path) -> bool:
        """Return whether ``path`` points inside Aplet's bundled resources.

        Symbolic links are resolved first, so a link to the built-in inventory
        is read-only too.
        """
        resolved = Files.expand_path(path).resolve()
        return resolved.is_relative_to(RESOURCE_DIR.resolve())

    @classmethod
    def validate_source_name(cls, name: object) -> str:
        """Return ``name`` when it is a valid, non-reserved source name.

        Raises:
            ValueError: The name is not a lowercase token or is reserved.
        """
        if not isinstance(name, str) or not cls.SOURCE_NAME_PATTERN.fullmatch(name):
            raise ValueError(
                f"[-] Invalid source name '{name}': use lowercase letters, digits, '-' or '_'"
            )
        if name == cls.USER_LAYER:
            raise ValueError(f"[-] Source name '{cls.USER_LAYER}' is reserved for the user inventory")
        return name

    @classmethod
    def _normalize_source_entry(cls, entry: object) -> InventorySource:
        if not isinstance(entry, dict) or set(entry) - {'name', 'path'}:
            raise TypeError("[-] Each 'INVENTORY_SOURCES' entry must be a mapping with 'name' and 'path'")
        name = cls.validate_source_name(entry.get('name'))
        raw_path = entry.get('path')
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise TypeError(f"[-] Inventory source '{name}' needs a 'path'")
        is_builtin = raw_path.strip().lower() == cls.BUILTIN_SOURCE
        if is_builtin != (name == cls.BUILTIN_SOURCE):
            raise ValueError(
                f"[-] The name '{cls.BUILTIN_SOURCE}' and the path '{cls.BUILTIN_SOURCE}' "
                "always go together"
            )
        path = cls.BUILTIN_INVENTORY_PATH if is_builtin else Files.expand_path(raw_path)
        return InventorySource(name=name, path=path, builtin=is_builtin)

    @classmethod
    def _normalize_sources(cls, value: object) -> list[InventorySource]:
        if value is None:
            return [InventorySource(cls.BUILTIN_SOURCE, cls.BUILTIN_INVENTORY_PATH, builtin=True)]
        if not isinstance(value, list):
            raise TypeError("[-] Config key 'INVENTORY_SOURCES' must be a list")
        sources = [cls._normalize_source_entry(entry) for entry in value]
        names = [source.name for source in sources]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError(f"[-] Duplicate inventory source names: {', '.join(duplicates)}")
        return sources

    @classmethod
    def _normalize(cls, effective: object) -> dict[str, object]:
        """Apply Aplet's rules to the effective configuration and return the normalized settings.

        Pure function: used as Confease's validator (before edits and writes
        are saved) and by :meth:`load`. The obsolete ``DEFAULT_INVENTORY_PATH``
        and ``DEFAULT_REPO_DIR`` keys are dropped here and reported by
        :meth:`load`. A removed preference token such as ``git`` is rejected
        with the name of its replacement.

        Args:
            effective: Merged settings from defaults, the system file, and the user file.

        Returns:
            Settings with sources as :class:`InventorySource` objects and
            validated preference and icons.

        Raises:
            TypeError: A setting has the wrong type.
            ValueError: A setting has a value Aplet cannot use.
        """
        if effective is None:
            effective = {}
        if not isinstance(effective, dict):
            raise TypeError(f"[-] Config file '{cls.FILE.name}' must contain a mapping")
        conf: dict[str, object] = dict(effective)
        conf.pop(cls.OBSOLETE_INVENTORY_KEY, None)
        conf.pop(cls.OBSOLETE_REPO_DIR_KEY, None)
        conf['INVENTORY_SOURCES'] = cls._normalize_sources(conf.get('INVENTORY_SOURCES'))
        if conf.get('DEFAULT_PACKAGE_MANAGER'):
            conf['DEFAULT_PACKAGE_MANAGER'] = str(conf['DEFAULT_PACKAGE_MANAGER']).lower()
        preference = conf.get('PREFERENCE')
        if preference is None:
            conf['PREFERENCE'] = list(cls.DEFAULT_PREFERENCE)
        elif isinstance(preference, list) and all(isinstance(item, str) for item in preference):
            invalid = [item for item in preference if item not in cls.VALID_PREFERENCE_TOKENS]
            if invalid:
                hints = [
                    f"'{item}' was removed, use '{cls.REMOVED_PREFERENCE_TOKENS[item]}'"
                    for item in invalid
                    if item in cls.REMOVED_PREFERENCE_TOKENS
                ]
                hint = f" ({'; '.join(hints)})" if hints else ''
                raise ValueError(f"[-] Invalid PREFERENCE entries: {', '.join(invalid)}{hint}")
            conf['PREFERENCE'] = list(preference)
        else:
            raise TypeError("[-] Config key 'PREFERENCE' must be a list of strings")
        conf['VERSIONS'] = cls._normalize_versions(conf.get('VERSIONS'))
        conf['ICON_OVERRIDES'] = Icons.normalize_overrides(conf.get('ICON_OVERRIDES'))
        return conf

    @staticmethod
    def _normalize_versions(value: object) -> dict[str, str]:
        """Validate ``VERSIONS``: app name to pinned version name.

        Raises:
            TypeError: The setting is not a mapping of strings to strings.
            ValueError: An app name is empty, or a version is not a valid
                version name (non-empty, without spaces or ``@``).
        """
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise TypeError("[-] Config key 'VERSIONS' must be a mapping from app name to version")
        pins: dict[str, str] = {}
        for app_name, version in value.items():
            if not isinstance(app_name, str) or not app_name.strip():
                raise TypeError("[-] Config key 'VERSIONS' must use app names as keys")
            if not isinstance(version, str):
                raise TypeError(f"[-] Config key 'VERSIONS.{app_name}' must be a string (quote version numbers)")
            if not re.fullmatch(r'[^\s@]+', version):
                raise ValueError(f"[-] Config key 'VERSIONS.{app_name}' has invalid version {version!r}")
            pins[app_name] = version
        return pins

    @classmethod
    def version_pin(cls, app_name: str) -> str | None:
        """Return the version ``VERSIONS`` pins for ``app_name``, or ``None``."""
        return (cls.data.get('VERSIONS') or {}).get(app_name)

    @classmethod
    def _read(cls, conf: Confease, keys) -> dict[str, object]:
        """Return ``{key: conf.get(key)}`` for ``keys``, collecting system-file warnings.

        Raises:
            ConfigError: The user config file cannot be read or parsed.
        """
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always', ConfeaseWarning)
            try:
                values = {key: conf.get(key) for key in keys}
            except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
                raise ConfigError(cls.FILE, exc) from exc
        cls.load_warnings = [
            str(warning.message) for warning in caught if issubclass(warning.category, ConfeaseWarning)
        ]
        return values

    @classmethod
    def load(cls) -> dict[str, object]:
        """Load the effective configuration into :attr:`data` without creating any file.

        Warnings about unusable system files are kept in :attr:`load_warnings`,
        an obsolete ``DEFAULT_INVENTORY_PATH`` value in
        :attr:`obsolete_inventory_path`, and the presence of the obsolete
        ``DEFAULT_REPO_DIR`` key in :attr:`obsolete_repo_dir`, for the caller
        to report once logging is configured.

        Raises:
            ConfigError: The user config file is unreadable, malformed, or
                holds settings Aplet cannot use.
        """
        conf = cls._bind()
        effective = cls._read(conf, [*cls.defaults(), cls.OBSOLETE_INVENTORY_KEY, cls.OBSOLETE_REPO_DIR_KEY])
        try:
            normalized = cls._normalize(effective)
        except (ValueError, TypeError) as exc:
            raise ConfigError(cls.FILE, exc) from exc
        obsolete = effective.get(cls.OBSOLETE_INVENTORY_KEY)
        cls.obsolete_inventory_path = None if obsolete is None else str(obsolete)
        cls.obsolete_repo_dir = effective.get(cls.OBSOLETE_REPO_DIR_KEY) is not None
        cls.data.clear()
        cls.data.update(normalized)
        return cls.data

    @classmethod
    def get(cls, key: str, default=None):
        return cls.data.get(key, default)

    @classmethod
    def sources(cls) -> list[InventorySource]:
        """Return the registered inventory sources, lowest priority first."""
        sources = cls.data.get('INVENTORY_SOURCES')
        if sources is None:
            return cls._normalize_sources(None)
        return list(sources)

    @classmethod
    def edit(cls) -> str:
        """Open the user config file in the built-in terminal editor.

        The file is opened with its exact contents even when it is invalid; a
        missing file opens with the built-in defaults as commented examples.
        Text is saved only when it is accepted and valid for Aplet.

        Returns:
            ``accepted`` or ``cancelled``.

        Raises:
            RuntimeError: No interactive terminal is available.
        """
        conf = cls._bind()
        editor = _RecordingEditor()
        conf.editor = editor
        conf.edit_file()
        return editor.outcome or 'cancelled'

    @classmethod
    def effective_settings(cls) -> list[tuple[str, object, str]]:
        """Return every setting Aplet uses with its value and origin.

        Nested settings are flattened to dotted keys; lists and empty sections
        are single entries. Nothing is created or modified.

        Returns:
            ``(key, value, origin)`` tuples in default-declaration order, where
            origin is ``default``, ``system``, or ``user``.

        Raises:
            ConfigError: The user config file cannot be read or parsed.
        """
        conf = cls._bind()
        values = cls._read(conf, cls.defaults())

        def leaves(prefix: str, value: object):
            if isinstance(value, dict) and value:
                for key, child in value.items():
                    yield from leaves(f"{prefix}.{key}", child)
            else:
                yield prefix, value

        settings: list[tuple[str, object, str]] = []
        for key, value in values.items():
            for dotted, leaf in leaves(key, value):
                item = conf.get_item(dotted)
                origin = item.origin if item is not None else DEF
                settings.append((dotted, leaf, cls.ORIGIN_LABELS.get(origin, origin.lower())))
        return settings

    @staticmethod
    def _display_path(path: Path) -> str:
        try:
            return f'~/{path.relative_to(Path.home()).as_posix()}'
        except ValueError:
            return str(path)

    @classmethod
    def _source_entry_for_file(cls, source: InventorySource) -> dict[str, str]:
        path = cls.BUILTIN_SOURCE if source.builtin else cls._display_path(source.path)
        return {'name': source.name, 'path': path}

    @classmethod
    def _write_sources(cls, sources: list[InventorySource]) -> None:
        """Save ``sources`` as ``INVENTORY_SOURCES`` in the user config file.

        Only that setting changes; other settings and comments stay, and the
        file is created when missing.

        Raises:
            confease.ConfigRejected: The resulting configuration is invalid;
                the file is unchanged.
        """
        conf = cls._conf if cls._conf is not None else cls._bind()
        try:
            conf.set('INVENTORY_SOURCES', [cls._source_entry_for_file(source) for source in sources])
            conf.save()
        except Exception:
            cls._conf = None  # drop the rejected in-memory value
            raise
        cls.data['INVENTORY_SOURCES'] = list(sources)

    @classmethod
    def add_source(cls, name: str, path: str | Path | None = None) -> InventorySource:
        """Register an inventory source with the highest source priority.

        Starts from the sources in effect (which may come from the system
        config file) and saves the result to the user config file.

        Args:
            name: Unique source name. ``builtin`` registers the bundled
                inventory and takes no path.
            path: Local inventory file for any other name.

        Raises:
            ValueError: The name is invalid, reserved, already registered, or
                the path is missing or unexpected.
        """
        cls.validate_source_name(name)
        sources = cls.sources()
        if any(source.name == name for source in sources):
            raise ValueError(f"[-] Inventory source '{name}' is already registered")
        if name == cls.BUILTIN_SOURCE:
            if path is not None and str(path).strip().lower() != cls.BUILTIN_SOURCE:
                raise ValueError(f"[-] Source '{cls.BUILTIN_SOURCE}' always points to the bundled inventory")
            source = InventorySource(cls.BUILTIN_SOURCE, cls.BUILTIN_INVENTORY_PATH, builtin=True)
        else:
            if path is None:
                raise ValueError(f"[-] Source '{name}' needs the path of an inventory file")
            source = InventorySource(name, Files.expand_path(path).resolve())
        cls._write_sources([*sources, source])
        return source

    @classmethod
    def remove_source(cls, name: str) -> InventorySource:
        """Unregister the source called ``name`` and return it.

        Starts from the sources in effect and saves the result to the user
        config file.

        Raises:
            KeyError: No source with that name is registered.
        """
        sources = cls.sources()
        for index, source in enumerate(sources):
            if source.name == name:
                cls._write_sources(sources[:index] + sources[index + 1:])
                return source
        raise KeyError(name)


Config._bind()  # resolve Config.FILE at import; deferred loading keeps this free of I/O


class IconResolver:
    DEFAULT_APP_ICON = '📦'
    DEFAULT_CATEGORY_ICON = '📁'
    DEFAULT_TAG_ICON = '🏷️'

    def __init__(self, overrides: dict | None = None):
        if overrides is None:
            overrides = Config.get('ICON_OVERRIDES', {})
        icon_sets = Icons.icon_sets()
        self._defaults = {
            'app': self.DEFAULT_APP_ICON,
            'category': self.DEFAULT_CATEGORY_ICON,
            'tag': self.DEFAULT_TAG_ICON,
        }
        self._defaults.update(overrides.get('defaults', {}))
        self._app_icons = dict(icon_sets['apps'])
        self._app_icons.update(overrides.get('apps', {}))
        self._category_icons = dict(overrides.get('categories', {}))
        self._tag_icons = dict(overrides.get('tags', {}))
        self._keyword_icons = dict(icon_sets['keywords'])
        self._keyword_icons.update(overrides.get('keywords', {}))

    def _normalize(self, value: str) -> str:
        return value.strip().lower()

    def _tokens(self, *values: str) -> list[str]:
        tokens: list[str] = []
        for value in values:
            if not value:
                continue
            normalized = self._normalize(value)
            tokens.extend(token for token in re.split(r'[^a-z0-9]+', normalized) if token)
        return tokens

    def _exact_override(self, mapping: dict[str, str], value: str) -> tuple[bool, str | None]:
        normalized = self._normalize(value)
        if normalized not in mapping:
            return False, None
        resolved = mapping[normalized]
        return True, resolved or None

    def _keyword_override(self, values: list[str]) -> tuple[bool, str | None]:
        for value in values:
            normalized = self._normalize(value)
            if normalized in self._keyword_icons:
                return True, self._keyword_icons[normalized] or None
            for token in self._tokens(normalized):
                if token in self._keyword_icons:
                    return True, self._keyword_icons[token] or None
        return False, None

    def app_icon(self, app) -> str | None:
        app_names = [app.name, getattr(app, 'candidate', '')]
        for name in app_names:
            found, icon = self._exact_override(self._app_icons, name)
            if found:
                return icon
        found, keyword_icon = self._keyword_override([
            *app_names,
            *getattr(app, 'category', []),
            *getattr(app, 'tags', []),
        ])
        if found:
            return keyword_icon
        return self._defaults.get('app') or None

    def category_icon(self, name: str) -> str | None:
        found, icon = self._exact_override(self._category_icons, name)
        if found:
            return icon
        found, icon = self._keyword_override([name])
        if found:
            return icon
        return self._defaults.get('category') or None

    def tag_icon(self, name: str) -> str | None:
        found, icon = self._exact_override(self._tag_icons, name)
        if found:
            return icon
        found, icon = self._keyword_override([name])
        if found:
            return icon
        return self._defaults.get('tag') or None

    def iconify_label(self, icon: str | None, label: str) -> str:
        if not icon:
            return label
        return f'{icon} {label}'

    def iconify_app_label(self, app, label: str) -> str:
        return self.iconify_label(self.app_icon(app), label)
