"""``{{namespace:key}}`` placeholders in inventory scripts.

One scanner serves every namespace:

- ``{{install:destination}}``: the directory the installing manager reported;
  manager post-install scripts only.
- ``{{app:name}}``: the app name, in every script.
- ``{{app:version}}``: the version value the installing method received; in
  custom installers and post-install scripts.
- ``{{cmd:COMMAND}}``: the single output line of ``COMMAND``; ``patch_file``
  content only, expanded when the file is patched.

Text in any other namespace is left untouched, so shell or template syntax
inside scripts keeps working. Expanded values are shell-quoted in ``cmd``
steps (only when they contain characters the shell would interpret) and
inserted verbatim in ``patch_file`` content.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
import re

from . import session
from . import utils as ut


INSTALL = 'install'
APP = 'app'
CMD = 'cmd'
SCRIPT_NAMESPACES = (INSTALL, APP)
KEYS = {INSTALL: ('destination',), APP: ('name', 'version')}
OPENING = re.compile(r'\{\{([a-z]+):')
CLOSING = '}}'

INSTALL_DESTINATION = '{{install:destination}}'
APP_VERSION = '{{app:version}}'
INSTALL_ONLY_MESSAGE = f"[-] '{INSTALL_DESTINATION}' is available only in manager post-install scripts"
VERSION_ONLY_MESSAGE = f"[-] '{APP_VERSION}' is available only in installers and post-install scripts"


class PlaceholderError(ValueError):
    """A placeholder cannot be expanded for this script."""


@dataclass(frozen=True)
class Placeholder:
    """One placeholder found in a text.

    Attributes:
        namespace: Text before ``:``, such as ``app``.
        key: Text after ``:`` (stripped, except for ``cmd``).
        raw: The whole placeholder as written, braces included.
        start: Index of the opening braces.
        end: Index just past the closing braces.
    """

    namespace: str
    key: str
    raw: str
    start: int
    end: int


@dataclass(frozen=True)
class ScriptContext:
    """What placeholders expand to in one script run.

    Attributes:
        app_name: App the script belongs to.
        kind: ``installer``, ``post_install``, ``uninstaller``, or ``probe``.
        method: Install method the script follows or belongs to.
        destination: Directory the installing manager reported, for
            ``{{install:destination}}``.
        version_name: Version being installed.
        version_value: Value the installing method received, or ``None``
            when it received none.
    """

    app_name: str
    kind: str
    method: str | None = None
    destination: Path | None = None
    version_name: str | None = None
    version_value: str | None = None


def find(text: str, namespaces: Iterable[str] = SCRIPT_NAMESPACES) -> list[Placeholder]:
    """Return the placeholders of ``namespaces`` in ``text``, in order.

    Raises:
        ValueError: A placeholder of a handled namespace has no closing
            braces, or a ``cmd`` placeholder is empty or nested.
    """
    handled = set(namespaces)
    found: list[Placeholder] = []
    cursor = 0
    while True:
        match = OPENING.search(text, cursor)
        if match is None:
            return found
        namespace = match.group(1)
        if namespace not in handled:
            cursor = match.end()
            continue
        close = text.find(CLOSING, match.end())
        label = 'patch placeholder' if namespace == CMD else 'placeholder'
        if close < 0:
            raise ValueError(f"[-] Malformed {label} in line: {text!r}")
        key = text[match.end():close]
        if namespace == CMD:
            if not key.strip() or '{{cmd:' in key:
                raise ValueError(f"[-] Malformed {label} in line: {text!r}")
        else:
            key = key.strip()
        found.append(Placeholder(namespace, key, text[match.start():close + len(CLOSING)], match.start(), close + len(CLOSING)))
        cursor = close + len(CLOSING)


def substitute(text: str, namespaces: Iterable[str], value_for: Callable[[Placeholder], str]) -> str:
    """Return ``text`` with each placeholder of ``namespaces`` replaced by ``value_for(placeholder)``."""
    placeholders = find(text, namespaces)
    if not placeholders:
        return text
    parts: list[str] = []
    cursor = 0
    for placeholder in placeholders:
        parts.append(text[cursor:placeholder.start])
        parts.append(value_for(placeholder))
        cursor = placeholder.end
    parts.append(text[cursor:])
    return ''.join(parts)


def expand(text: str, context: ScriptContext, *, quote: bool) -> str:
    """Expand ``install`` and ``app`` placeholders of ``text`` for ``context``.

    Args:
        text: A ``cmd`` step or script, or ``patch_file`` content.
        context: The script run.
        quote: Shell-quote values (``cmd``) or insert them verbatim (``patch_file``).

    Raises:
        PlaceholderError: A placeholder is unknown, unavailable in this kind
            of script, or has no value for this run.
    """
    def value_for(placeholder: Placeholder) -> str:
        value = _value(placeholder, context)
        return quote_value(value) if quote else value

    return substitute(text, SCRIPT_NAMESPACES, value_for)


def quote_value(value: str) -> str:
    """Shell-quote ``value`` only when it contains characters the shell would interpret."""
    if value and re.fullmatch(r'[\w@%+=:,./-]+', value):
        return value
    return ut.Shell.quote(value)


def _value(placeholder: Placeholder, context: ScriptContext) -> str:
    if placeholder.key not in KEYS[placeholder.namespace]:
        raise PlaceholderError(f"[-] Unknown placeholder '{placeholder.raw}' in '{context.app_name}'")
    if placeholder.namespace == INSTALL:
        if context.kind != 'post_install':
            raise PlaceholderError(INSTALL_ONLY_MESSAGE)
        if context.destination is None:
            raise PlaceholderError(
                f"[-] '{placeholder.raw}' cannot be expanded for '{context.app_name}': "
                f"method '{context.method}' reports no install destination"
            )
        return str(context.destination)
    if placeholder.key == 'name':
        return context.app_name
    if context.kind not in ('installer', 'post_install'):
        raise PlaceholderError(VERSION_ONLY_MESSAGE)
    if context.version_value is None:
        raise PlaceholderError(
            f"[-] '{placeholder.raw}' has no value for '{context.app_name}': version "
            f"'{context.version_name or 'latest'}' installs through '{context.method}' without a version value"
        )
    return context.version_value


def expand_commands(line: str) -> str:
    """Replace each ``{{cmd:COMMAND}}`` in ``line`` with the single output line of ``COMMAND``.

    Raises:
        ValueError: A placeholder is malformed or its command prints more
            than one line.
    """
    def value_for(placeholder: Placeholder) -> str:
        with session.read_only():
            output = ut.Shell.run(placeholder.key).stdout.rstrip('\n')
        if '\n' in output:
            raise ValueError(f"[-] Patch placeholder command returned multiple lines: {placeholder.key}")
        return output

    return substitute(line, (CMD,), value_for)
