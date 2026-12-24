from dataclasses import dataclass
from pathlib import Path
import platform
import re
import shlex
import subprocess

from . import placeholders as ph
from . import session
from . import utils as ut
from . import versions as vs
from .placeholders import PlaceholderError, ScriptContext


logger = ut.get_logger(__name__)
SCRIPT_OK = 0
SCRIPT_ERROR = 1
SCRIPT_INTERRUPTED = 2

ActionPayload = str | list[str] | dict[str, str]

__all__ = ['Action', 'InstallContext', 'PlaceholderError', 'Probe', 'Script', 'Status', 'VersionCheck', 'VersionContext']


class Status(int):
    """A ``SCRIPT_*`` status that can carry a one-line reason and an outcome.

    It compares and behaves as the plain integer status, so code that checks
    ``status != SCRIPT_OK`` keeps working, while the reason travels with the
    status to the place that reports it.

    Attributes:
        reason: Why the step ended this way, or ``None``.
        outcome: Outcome the status stands for when it is not implied by the
            code (``skipped`` or ``incomplete``), else ``None``.
    """

    reason: str | None
    outcome: str | None

    def __new__(cls, code: int, reason: str | None = None, outcome: str | None = None) -> 'Status':
        status = super().__new__(cls, int(code))
        status.reason = reason
        status.outcome = outcome
        return status

    def __repr__(self) -> str:
        return f"Status({int(self)}, reason={self.reason!r}, outcome={self.outcome!r})"

    @classmethod
    def of(cls, value) -> 'Status':
        """Return ``value`` as a :class:`Status`; ``None`` means ``SCRIPT_OK``."""
        if isinstance(value, Status):
            return value
        return cls(SCRIPT_OK if value is None else value)


@dataclass(frozen=True)
class VersionContext:
    """The version a custom installer installs.

    Attributes:
        name: Version name, such as ``latest`` or ``20``.
        value: Fixed or resolved value; expands ``{{app:version}}``. ``None``
            when the version has no value (``latest`` not declared).
    """

    name: str
    value: str | None = None


@dataclass(frozen=True)
class InstallContext:
    """What a post-install script knows about the install that just finished.

    Attributes:
        method: Manager or custom installer that installed the app.
        destination: Directory the method installed the app into, or ``None``
            when the method reports none. Expands ``{{install:destination}}``.
        version_name: Version that was installed.
        version_value: Value the method received, or ``None`` when it
            received none. Expands ``{{app:version}}``.
    """

    method: str
    destination: Path | None = None
    version_name: str | None = None
    version_value: str | None = None


class Action:
    """One executable action inside an installer, uninstaller, or probe.

    Payload shapes by action type:

    - ``cmd`` as a list of strings: independent steps. Each step runs in its own
      shell, so state such as the working directory or variables is not shared,
      and the script stops at the first step that fails.
    - ``cmd`` as a string (single-line or multiline): one script run in a single
      shell session. Lines share state, ``#`` comments are allowed, and the script
      stops at the first failing command (``set -e`` on POSIX;
      ``$ErrorActionPreference = 'Stop'`` on Windows, where Windows PowerShell 5.1
      only stops on failing cmdlets).
    - ``patch_file`` as a mapping with ``path``, ``id`` and ``content``: each line
      of ``content`` is written verbatim inside the Aplet-managed block.
    - Package-manager actions as a space-separated string or a list of package
      names; both are normalized to a list.

    ``cmd`` steps and ``patch_file`` content may use placeholders (see
    :mod:`aplet.placeholders`): ``{{app:name}}`` everywhere,
    ``{{app:version}}`` in installers and post-install scripts, and
    ``{{install:destination}}`` in manager post-install scripts. Values are
    shell-quoted in ``cmd`` when needed and verbatim in ``patch_file``. See
    :meth:`expanded`.

    Args:
        type: Action type, such as ``cmd``, ``patch_file``, or a package-manager
            adapter name.
        payload: Normalized action payload (see shapes above).
    """

    BUILTIN_ACTIONS: set[str] = {'cmd', 'patch_file'}
    PATCH_FILE_KEYS: tuple[str, ...] = ('path', 'id', 'content')
    POSIX_SCRIPT_PREAMBLE = 'set -e'
    WINDOWS_SCRIPT_PREAMBLE = "$ErrorActionPreference = 'Stop'; $PSNativeCommandUseErrorActionPreference = $true"

    def __init__(self, type: str, payload: ActionPayload):
        self._type = type
        self._payload = self._copy_payload(payload)

    @property
    def type(self) -> str:
        return self._type

    @property
    def payload(self) -> ActionPayload:
        return self._payload

    def __str__(self) -> str:
        if isinstance(self._payload, dict):
            preview = self._payload['path']
        elif isinstance(self._payload, str):
            preview = next(iter(self._payload.strip().splitlines()), '')
        else:
            preview = ' '.join(self._payload)
        return f"{self.type}({preview[:30]}...)"

    def __repr__(self) -> str:
        if isinstance(self._payload, dict):
            return f"<{self.type}(path={self._payload['path']!r}, id={self._payload['id']!r})>"
        if isinstance(self._payload, str):
            return f"<{self.type}(script, lines={len(self._payload.splitlines())})>"
        return f"<{self.type}(steps={len(self._payload)})>"

    def to_dict(self) -> dict[str, ActionPayload]:
        """Return the action in its authored inventory shape."""
        return {self.type: self._copy_payload(self._payload)}

    @staticmethod
    def _copy_payload(payload: ActionPayload) -> ActionPayload:
        if isinstance(payload, dict):
            return dict(payload)
        if isinstance(payload, str):
            return payload
        return list(payload)

    @classmethod
    def script_command(cls, script: str) -> str:
        """Return ``script`` prefixed with the platform's stop-on-failure preamble."""
        preamble = cls.WINDOWS_SCRIPT_PREAMBLE if platform.system() == 'Windows' else cls.POSIX_SCRIPT_PREAMBLE
        return f"{preamble}\n{script}"

    def _placeholder_texts(self) -> list[str]:
        if self._type == 'cmd':
            return [self._payload] if isinstance(self._payload, str) else list(self._payload)
        if self._type == 'patch_file':
            return [self._payload['content']]
        return []

    def placeholders(self) -> list[ph.Placeholder]:
        """Return the ``{{install:...}}`` and ``{{app:...}}`` placeholders of this action, in order."""
        return [placeholder for text in self._placeholder_texts() for placeholder in ph.find(text)]

    def uses_placeholder(self, namespace: str, key: str | None = None) -> bool:
        """Return whether this action uses a ``namespace`` placeholder (with ``key``, when given)."""
        return any(
            placeholder.namespace == namespace and (key is None or placeholder.key == key)
            for placeholder in self.placeholders()
        )

    def has_install_placeholder(self) -> bool:
        """Return whether a ``cmd`` step or ``patch_file`` content uses ``{{install:...}}``."""
        return self.uses_placeholder(ph.INSTALL)

    def expanded(self, context: ScriptContext) -> 'Action':
        """Return this action with its placeholders expanded for ``context``.

        Actions without placeholders are returned unchanged.

        Raises:
            PlaceholderError: A placeholder is unknown, unavailable in this
                kind of script, or has no value for this run.
        """
        if not self.placeholders():
            return self
        if self._type == 'cmd':
            if isinstance(self._payload, str):
                return Action('cmd', ph.expand(self._payload, context, quote=True))
            return Action('cmd', [ph.expand(step, context, quote=True) for step in self._payload])
        patch = dict(self._payload)
        patch['content'] = ph.expand(patch['content'], context, quote=False)
        return Action('patch_file', patch)

    def execute(self, **kwargs) -> None:
        manager_map = kwargs['manager_map']
        operation = kwargs.get('operation', 'install')
        if self._type == 'cmd':
            if isinstance(self._payload, str):
                logger.trace(f"cmd: {self._payload}")
                ut.Shell.run(self.script_command(self._payload))
                return
            for command in self._payload:
                logger.trace(f"cmd: {command}")
                ut.Shell.run(command)
            return
        if self._type == 'patch_file':
            patch = self._payload
            logger.trace(f"patch_file: {patch['path']} {patch['id']}")
            session.emit(session.ActionApplied(action='patch_file', params=dict(patch)))
            ut.Files.patch_file(patch['path'], patch['id'], patch['content'].splitlines(), app_name=kwargs['app_name'])
            return
        if operation == 'uninstall':
            manager_map[self._type].uninstall(*self._payload)
            return
        manager_map[self._type].install(*self._payload)

    @classmethod
    def from_dict(
        cls,
        data: dict,
        allowed_manager_actions: set[str] | None = None,
        allowed_builtin_actions: set[str] | None = None,
    ) -> 'Action':
        if len(data) != 1:
            raise ValueError('[-] Actions must define exactly one key')
        action_type, payload = next(iter(data.items()))
        builtin_actions = cls.BUILTIN_ACTIONS if allowed_builtin_actions is None else set(allowed_builtin_actions)
        allowed_actions = builtin_actions | set(allowed_manager_actions or ())
        if action_type not in allowed_actions:
            allowed = ', '.join(sorted(allowed_actions))
            raise ValueError(f"[-] Unknown action '{action_type}'. Allowed: {allowed}")
        return cls(action_type, cls._normalize_payload(action_type, payload))

    @classmethod
    def _normalize_payload(cls, action_type: str, payload) -> ActionPayload:
        if action_type == 'patch_file':
            return cls._normalize_patch_file(payload)
        if action_type == 'cmd':
            if isinstance(payload, str):
                return payload
            if isinstance(payload, list) and all(isinstance(step, str) for step in payload):
                return list(payload)
            raise TypeError("[-] 'cmd' expects a string or list of strings")
        if isinstance(payload, str):
            return shlex.split(payload)
        if isinstance(payload, list) and all(isinstance(step, str) for step in payload):
            return list(payload)
        raise TypeError(f"[-] '{action_type}' expects a string or list of strings")

    @classmethod
    def _normalize_patch_file(cls, payload) -> dict[str, str]:
        expected = "[-] 'patch_file' expects a mapping with 'path', 'id' and 'content'"
        if not isinstance(payload, dict):
            raise TypeError(expected)
        unknown = [key for key in payload if key not in cls.PATCH_FILE_KEYS]
        if unknown:
            raise ValueError(f"[-] 'patch_file' has unknown key(s): {', '.join(map(str, unknown))}")
        missing = [key for key in cls.PATCH_FILE_KEYS if key not in payload]
        if missing:
            raise ValueError(f"[-] 'patch_file' is missing required key(s): {', '.join(missing)}")
        for key in cls.PATCH_FILE_KEYS:
            if not isinstance(payload[key], str) or not payload[key].strip():
                raise ValueError(f"[-] 'patch_file' key '{key}' must be a non-empty string")
        return {key: payload[key] for key in cls.PATCH_FILE_KEYS}


class Script:
    """A named sequence of installer, uninstaller, or post-install actions.

    Actions run in order and the script stops at the first failing action. See
    :class:`Action` for the accepted payload shapes and their semantics.

    Args:
        name: Script name, usually a platform or custom installer token.
        actions: Optional actions to execute in order.
    """

    def __init__(self, name: str, actions: list[Action] | None = None):
        self.name = name
        self._actions = list(actions or [])

    @property
    def actions(self) -> list[Action]:
        return self._actions

    def add_action(self, action: Action) -> None:
        self._actions.append(action)

    def has_install_placeholder(self) -> bool:
        """Return whether any action uses an ``{{install:...}}`` placeholder."""
        return any(action.has_install_placeholder() for action in self.actions)

    def placeholders(self) -> list[ph.Placeholder]:
        """Return the ``{{install:...}}`` and ``{{app:...}}`` placeholders of every action, in order."""
        return [placeholder for action in self.actions for placeholder in action.placeholders()]

    def uses_placeholder(self, namespace: str, key: str | None = None) -> bool:
        """Return whether any action uses a ``namespace`` placeholder (with ``key``, when given)."""
        return any(action.uses_placeholder(namespace, key) for action in self.actions)

    def to_data(self) -> list[dict[str, ActionPayload]]:
        return [action.to_dict() for action in self.actions]

    def run(
        self,
        *,
        app_name: str,
        manager_map: dict[str, object],
        operation: str = 'install',
        label: str | None = None,
        context: InstallContext | None = None,
        version: VersionContext | None = None,
    ) -> int:
        """Run the actions in order and return a :class:`Status`.

        A failing action is reported in one line naming the script, the app,
        and the step; the same line is the status's ``reason``. The traceback
        is logged only at debug level (``-v``).

        Placeholders are expanded before any step runs, so one that cannot be
        expanded fails the script without side effects.

        Args:
            app_name: App the script belongs to; expands ``{{app:name}}``.
            manager_map: Package managers by name, for manager actions.
            operation: ``install`` or ``uninstall``.
            label: Script kind shown in messages.
            context: Given only for post-install scripts: the install that
                just finished, for ``{{install:...}}`` and ``{{app:version}}``.
            version: Given for custom installers: the version being
                installed, for ``{{app:version}}``.
        """
        if label is None:
            label = 'uninstaller' if operation == 'uninstall' else 'installer'
        script_context = self._script_context(app_name, operation, context, version)
        try:
            actions = [action.expanded(script_context) for action in self.actions]
        except ValueError as exc:
            logger.error(f"{label.capitalize()} '{self.name}' for '{app_name}': {ut.error_text(exc)}")
            return Status(SCRIPT_ERROR, f"{label} '{self.name}': {ut.error_text(exc)}")
        total = len(actions)
        index, action = 0, None
        try:
            logger.info(f"Running {label} '{self.name}' for '{app_name}'")
            for index, action in enumerate(actions, 1):
                session.raise_if_cancelled()
                logger.debug(f"({index}/{total}) {action.type}")
                action.execute(app_name=app_name, manager_map=manager_map, operation=operation)
            logger.success(f"{label.capitalize()} completed")
            return Status(SCRIPT_OK)
        except KeyboardInterrupt:
            logger.warning(f"{label.capitalize()} '{self.name}' interrupted by user")
            return Status(SCRIPT_INTERRUPTED, f"{label} '{self.name}' interrupted by user")
        except Exception as exc:
            step = f" at step {index}/{total} ({action.type})" if action is not None else ''
            logger.error(f"{label.capitalize()} '{self.name}' for '{app_name}' failed{step}: {ut.error_text(exc)}")
            logger.debug('Traceback of the failed step', exc_info=True)
            return Status(SCRIPT_ERROR, f"{label} '{self.name}' failed{step}: {ut.error_text(exc)}")

    def _script_context(
        self,
        app_name: str,
        operation: str,
        context: InstallContext | None,
        version: VersionContext | None,
    ) -> ScriptContext:
        if context is not None:
            return ScriptContext(
                app_name=app_name,
                kind='post_install',
                method=context.method,
                destination=context.destination,
                version_name=context.version_name,
                version_value=context.version_value,
            )
        if operation == 'uninstall':
            return ScriptContext(app_name=app_name, kind='uninstaller', method=self.name)
        return ScriptContext(
            app_name=app_name,
            kind='installer',
            method=self.name,
            version_name=version.name if version is not None else None,
            version_value=version.value if version is not None else None,
        )

    @classmethod
    def from_data(
        cls,
        name: str,
        data: list[dict],
        allowed_manager_actions: set[str] | None = None,
    ) -> 'Script':
        if not isinstance(data, list):
            raise TypeError(f"[-] Installer '{name}' expects a list of actions")
        actions = [
            Action.from_dict(action, allowed_manager_actions=allowed_manager_actions)
            for action in data
        ]
        return cls(name=name, actions=actions)


class Probe:
    """A named read-only check used to detect installed applications.

    Probes accept only ``cmd`` actions, in list or string form, with the same
    semantics as installers. The probe succeeds only when every command succeeds.

    Args:
        name: Probe name, usually a manager or platform token.
        actions: Optional command actions to execute in order.
    """

    def __init__(self, name: str, actions: list[Action] | None = None):
        self.name = name
        self._actions = list(actions or [])

    @property
    def actions(self) -> list[Action]:
        return self._actions

    def add_action(self, action: Action) -> None:
        self._actions.append(action)

    def to_data(self) -> list[dict[str, ActionPayload]]:
        return [action.to_dict() for action in self.actions]

    def placeholders(self) -> list[ph.Placeholder]:
        """Return the ``{{install:...}}`` and ``{{app:...}}`` placeholders of every action, in order."""
        return [placeholder for action in self.actions for placeholder in action.placeholders()]

    def check(self, app_name: str | None = None) -> bool:
        """Return whether every command succeeds.

        Args:
            app_name: App the probe belongs to; expands ``{{app:name}}``.
                Defaults to the probe name.

        A placeholder that is unavailable in probes (``{{install:...}}``,
        ``{{app:version}}``) makes the probe fail before running anything.
        """
        context = ScriptContext(app_name=app_name or self.name, kind='probe', method=self.name)
        try:
            actions = [action.expanded(context) for action in self.actions]
        except ValueError as exc:
            logger.error(f"Probe '{self.name}': {ut.error_text(exc)}")
            return False
        try:
            with session.read_only():
                for action in actions:
                    action.execute(app_name=self.name, manager_map={})
        except Exception:
            return False
        return True

    @classmethod
    def from_data(cls, name: str, data: list[dict]) -> 'Probe':
        if not isinstance(data, list):
            raise TypeError(f"[-] Probe '{name}' expects a list of actions")
        actions = [
            Action.from_dict(action, allowed_builtin_actions={'cmd'})
            for action in data
        ]
        return cls(name=name, actions=actions)


#: Seconds a ``version_check`` command may run before it is stopped.
VERSION_CHECK_TIMEOUT = 10


@dataclass(frozen=True)
class VersionCheck:
    """The read-only command an app declares to report its installed version (``version_check``).

    The same command runs on every platform, through the shell ``cmd``
    actions use. Aplet reads its output and finds the version itself (see
    :func:`aplet.versions.parse_version_output`).

    Attributes:
        cmd: The command; it may use ``{{app:name}}``.
        pattern: Declared regular expression whose ``version`` group (or
            whole match) is the version; ``None`` for the default search.
    """

    cmd: str
    pattern: re.Pattern | None = None

    def to_data(self) -> str | dict[str, str]:
        """Return the field in its authored inventory shape: the command, or ``{cmd, pattern}``."""
        if self.pattern is None:
            return self.cmd
        return {'cmd': self.cmd, 'pattern': self.pattern.pattern}

    @classmethod
    def from_data(cls, app_name: str, data) -> 'VersionCheck':
        """Validate an app's ``version_check`` value: a command string, or a mapping with ``cmd`` and optional ``pattern``.

        Raises:
            TypeError: The value, ``cmd``, or ``pattern`` has the wrong type.
            ValueError: The command is empty, the mapping has unknown keys or
                no ``cmd``, the pattern does not compile, or the command uses
                a placeholder other than ``{{app:name}}``.
        """
        subject = f"[-] Inventory entry '{app_name}' field 'version_check'"
        pattern_text = None
        if isinstance(data, dict):
            unknown = sorted(str(key) for key in data if key not in ('cmd', 'pattern'))
            if unknown:
                raise ValueError(f"{subject} has unknown key(s): {', '.join(unknown)}; use 'cmd' and 'pattern'")
            if 'cmd' not in data:
                raise ValueError(f"{subject} needs 'cmd', the command that prints the version")
            command, pattern_text = data['cmd'], data.get('pattern')
        else:
            command = data
        if not isinstance(command, str):
            raise TypeError(f"{subject} must be a command, or a mapping with 'cmd' and an optional 'pattern'")
        if not command.strip():
            raise ValueError(f"{subject} has an empty command")
        try:
            placeholders = ph.find(command)
        except ValueError as exc:
            raise ValueError(f"{subject}: {ut.error_text(exc)}") from exc
        for placeholder in placeholders:
            if (placeholder.namespace, placeholder.key) != (ph.APP, 'name'):
                raise ValueError(f"{subject} uses '{placeholder.raw}'; only '{{{{app:name}}}}' is available here")
        pattern = None
        if pattern_text is not None:
            if not isinstance(pattern_text, str) or not pattern_text:
                raise TypeError(f"{subject} field 'pattern' must be a non-empty regular expression")
            try:
                pattern = re.compile(pattern_text)
            except re.error as exc:
                raise ValueError(f"{subject} field 'pattern' is not a valid regular expression: {exc}") from exc
        return cls(cmd=command.strip(), pattern=pattern)

    def run(self, app_name: str) -> str | None:
        """Run the command for ``app_name`` and return the version it prints, or ``None``.

        The command runs read-only, without elevation, with standard input
        closed, in its own process group, and for at most
        :data:`VERSION_CHECK_TIMEOUT` seconds. Its exit status is ignored:
        standard output, then standard error, are searched for a version.
        A command that cannot start, times out, or prints no version yields
        ``None``; this method never raises for those.
        """
        context = ScriptContext(app_name=app_name, kind='version_check')
        try:
            command = ph.expand(self.cmd, context, quote=True)
        except ValueError as exc:
            logger.debug(f"Version command of '{app_name}' not run: {ut.error_text(exc)}")
            return None
        try:
            with session.read_only():
                result = ut.Shell.run(command, check=False, timeout=VERSION_CHECK_TIMEOUT, start_new_session=True)
        except subprocess.TimeoutExpired:
            logger.debug(f"Version command of '{app_name}' did not finish within {VERSION_CHECK_TIMEOUT} seconds")
            return None
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug(f"Version command of '{app_name}' could not run: {exc}")
            return None
        return vs.parse_version_output(result.stdout, result.stderr, self.pattern)
