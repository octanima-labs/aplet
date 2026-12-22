"""App versions: declarations, requests, and resolvers.

An inventory app may declare named versions::

    versions:
      latest: {resolve: {github: nvm-sh/nvm}}   # resolved at install time
      lts: 'lts/*'                               # fixed value
      "20":                                      # value equals the name
    default_version: lts                         # 'latest' when absent

The version *name* is what users type (``aplet install nodejs@20``); the
version *value* is what a custom installer receives through
``{{app:version}}``. Package managers never use app-level values: they get
their own ``managers.<manager>.versions`` value, or the name (see
:meth:`aplet.inventory.AppInventory.version_value_for`).

A resolver turns a version into a concrete value when a custom installer
needs it: the newest release tag of a GitHub, GitLab, or Codeberg project, the
first ``regex`` match in a fetched URL, or the output of a command.

:func:`compare_versions` tells whether a requested version upgrades,
downgrades, or matches the installed one, so installs can switch installed
apps safely. :func:`versions_match` tells whether a version found on the host
is the expected one, tolerating packaging differences, for ``aplet doctor``.

:class:`InstalledVersion` is one version of an app found on the host (by a
package manager or the app's ``version_check`` command), and
:func:`parse_version_output` finds a version in a command's output.
"""

from dataclasses import dataclass
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from importlib import metadata

from . import session
from . import utils as ut


logger = ut.get_logger(__name__)

LATEST = 'latest'
VERSION_NAME_PATTERN = re.compile(r'^[^\s@]+$')
FORGE_SOURCES = ('github', 'gitlab', 'codeberg')
RESOLVER_SOURCES = (*FORGE_SOURCES, 'url', 'cmd')
RESOLVER_KEYS = frozenset({*RESOLVER_SOURCES, 'regex'})
HTTP_TIMEOUT = 30
TOKEN_VARIABLES = {'github': 'GITHUB_TOKEN', 'gitlab': 'GITLAB_TOKEN', 'codeberg': 'CODEBERG_TOKEN'}
FORGE_HOSTS = {'github': 'api.github.com', 'gitlab': 'gitlab.com', 'codeberg': 'codeberg.org'}


class ResolutionError(RuntimeError):
    """A version could not be turned into a concrete value."""


def is_version_name(value: object) -> bool:
    """Return whether ``value`` is a valid version name: a non-empty string without whitespace or ``@``."""
    return isinstance(value, str) and VERSION_NAME_PATTERN.fullmatch(value) is not None


@dataclass(frozen=True)
class VersionRequest:
    """The version an install asks for.

    Attributes:
        name: Version name, such as ``latest``, ``lts``, or ``3.2.4``.
        origin: Where the version comes from, in decreasing precedence:
            ``cli`` (``APP@VERSION``), ``pin`` (the ``VERSIONS`` setting),
            or ``default`` (the app's ``default_version``, else ``latest``).
    """

    name: str
    origin: str = 'default'

    @property
    def explicit(self) -> bool:
        """Whether the user asked for this version (on the command line or with a pin).

        Only explicit versions switch an app that is already installed.
        """
        return self.origin != 'default'


EQUAL = 'equal'
UPGRADE = 'upgrade'
DOWNGRADE = 'downgrade'
UNKNOWN = 'unknown'
VERSION_SEPARATORS = re.compile(r'[._+-]')


def _numeric_parts(value: str) -> tuple[int, ...] | None:
    """Return the numeric parts of ``value`` (one leading ``v``/``V`` dropped), or ``None`` when a part is not all digits."""
    text = value[1:] if value[:1] in ('v', 'V') else value
    parts = VERSION_SEPARATORS.split(text)
    if not parts or not all(part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def compare_versions(
    recorded_value: str | None,
    requested_value: str | None,
    *,
    recorded_name: str | None = None,
    requested_name: str | None = None,
) -> str:
    """Tell how a requested version relates to the installed one.

    Equal texts are equal. Otherwise each value drops one leading ``v`` or
    ``V``, splits on ``.``, ``-``, ``_``, and ``+``, and compares as numbers
    from left to right, missing trailing parts counting as ``0``; a part that
    is not all digits makes the values not comparable. When a value is
    unknown (``None``), the direction is not comparable, unless both names
    are the same version other than ``latest``.

    Args:
        recorded_value: Value recorded at install time, ``None`` when unknown.
        requested_value: Value the selected method would receive, ``None``
            when it receives none.
        recorded_name: Version name recorded at install time.
        requested_name: Version name requested now.

    Returns:
        :data:`EQUAL`, :data:`UPGRADE`, :data:`DOWNGRADE`, or :data:`UNKNOWN`.
    """
    if recorded_value is None or requested_value is None:
        if recorded_name is not None and recorded_name == requested_name and requested_name != LATEST:
            return EQUAL
        return UNKNOWN
    if recorded_value == requested_value:
        return EQUAL
    recorded, requested = _numeric_parts(recorded_value), _numeric_parts(requested_value)
    if recorded is None or requested is None:
        return UNKNOWN
    width = max(len(recorded), len(requested))
    recorded += (0,) * (width - len(recorded))
    requested += (0,) * (width - len(requested))
    if recorded == requested:
        return EQUAL
    return UPGRADE if requested > recorded else DOWNGRADE


EPOCH_PREFIX = re.compile(r'^\d+:')


def _strip_packaging(value: str, manager) -> str:
    """Return ``value`` without one leading ``v``/``V``, a leading ``DIGITS:`` epoch, and ``manager``'s revision."""
    text = value[1:] if value[:1] in ('v', 'V') else value
    text = EPOCH_PREFIX.sub('', text, count=1)
    if isinstance(manager, str):
        from .managers import MANAGERS

        manager = MANAGERS.get(manager)
    strip = getattr(manager, 'strip_revision', None)
    return strip(text) if strip is not None else text


def versions_match(expected: str | None, detected: str | None, *, manager=None) -> bool | None:
    """Tell whether a detected version is the expected one, tolerating packaging differences.

    The versions match when any of these holds:

    - they are equal as :func:`compare_versions` tells;
    - after dropping, from each, one leading ``v`` or ``V``, a leading epoch
      (``DIGITS:``), and ``manager``'s packaging revision (see
      :meth:`aplet.managers._PackageManager.strip_revision`), they are equal
      as above;
    - the parts of the expected version, split on ``.``, ``-``, ``_``, and
      ``+``, are the leading parts of the detected version, compared as text
      without regard to case (``20`` matches ``v20.18.1``).

    Otherwise they differ when both, so normalized, are made only of numeric
    parts. When either is unknown or has a part that is not numeric (such as
    ``1.3.0-rc1``), the comparison cannot tell.

    Args:
        expected: The version Aplet expects, such as the recorded value.
        detected: The version found on the host.
        manager: Package manager (name or adapter class) whose packaging
            revision to drop; ``None`` drops none.

    Returns:
        ``True`` when they match, ``False`` when they differ, ``None`` when
        the comparison cannot tell.
    """
    if not expected or not detected:
        return None
    if compare_versions(expected, detected) == EQUAL:
        return True
    expected_text, detected_text = _strip_packaging(expected, manager), _strip_packaging(detected, manager)
    if compare_versions(expected_text, detected_text) == EQUAL:
        return True
    expected_parts = VERSION_SEPARATORS.split(expected_text.casefold())
    detected_parts = VERSION_SEPARATORS.split(detected_text.casefold())
    if detected_parts[:len(expected_parts)] == expected_parts:
        return True
    if _numeric_parts(expected_text) is not None and _numeric_parts(detected_text) is not None:
        return False
    return None


VERSION_CHECK_SOURCE = 'version_check'
#: Sources that keep several versions of a package side by side, one active.
MULTI_VERSION_SOURCES = frozenset({'gitnest'})

#: The first dotted version in a command's output: two or more dot-separated
#: numbers, optionally preceded by ``v`` and followed by a pre-release or build
#: suffix (``-rc1``, ``+build5``, ``~beta``). Dates such as ``2023-10-17``,
#: architectures such as ``x86_64``, and years have no dot, so they never match.
VERSION_IN_OUTPUT = re.compile(
    r'(?<![\d.])[vV]?(?P<version>\d+(?:\.\d+)+(?:[-+~][0-9A-Za-z][0-9A-Za-z.+~-]*)?)'
)


@dataclass(frozen=True)
class InstalledVersion:
    """One version of an app found on the host.

    Attributes:
        source: Package manager that reports it, or ``version_check`` for the
            app's version command.
        package: Package the manager reports (one per package of a
            multi-package candidate); ``None`` for ``version_check``.
        version: The version as the source writes it, or ``None`` when the
            source finds the package but cannot tell its version.
        active: Whether it is the version in use. Sources that keep one
            version per package report every entry as active; gitnest marks
            only the version whose launchers are in use.
    """

    source: str
    package: str | None
    version: str | None
    active: bool = True

    def to_json(self) -> dict:
        """Return the JSON object of this entry: ``source``, ``package``, ``version``, and ``active``."""
        return {'source': self.source, 'package': self.package, 'version': self.version, 'active': self.active}


def parse_version_output(stdout: str | None, stderr: str | None = None, pattern: re.Pattern | None = None) -> str | None:
    """Return the version a command printed, or ``None`` when its output holds none.

    Standard output is searched first, then standard error.

    Args:
        stdout: The command's standard output.
        stderr: The command's standard error.
        pattern: A declared pattern: the version is its ``version`` group, or
            the whole match when it has no such group. Without it, the version
            is the first :data:`VERSION_IN_OUTPUT` match, its leading ``v``
            dropped.
    """
    regex = pattern or VERSION_IN_OUTPUT
    for text in (stdout, stderr):
        match = regex.search(text or '')
        if match is None:
            continue
        value = match.group('version') if 'version' in regex.groupindex else match.group(0)
        if value:
            return value.strip() or None
    return None


@dataclass(frozen=True)
class Resolver:
    """A declarative source that turns a version into a concrete value.

    Attributes:
        source: ``github``, ``gitlab``, ``codeberg``, ``url``, or ``cmd``.
        target: Project path (forges), URL (``url``), or script (``cmd``).
        regex: Optional pattern applied to the tag name, body, or output;
            its first group (or the whole match) is the value. Required for
            ``url``.
    """

    source: str
    target: str
    regex: re.Pattern | None = None

    def describe(self) -> str:
        """Return a short label such as ``github nvm-sh/nvm`` for messages."""
        if self.source == 'cmd':
            return 'cmd'
        return f"{self.source} {self.target}"

    def resolve(self) -> str:
        """Return the concrete value this resolver points to right now.

        Raises:
            ResolutionError: The source cannot be reached, answers with an
                error, or its answer does not yield exactly one value.
        """
        if self.source in FORGE_SOURCES:
            return self._extract(_latest_release_tag(self.source, self.target), what='tag')
        if self.source == 'url':
            return self._extract(_fetch_text(self.target), what='response')
        return self._extract(_command_output(self.target), what='output')

    def _extract(self, text: str, *, what: str) -> str:
        if self.regex is None:
            return text
        match = self.regex.search(text)
        if match is None:
            raise ResolutionError(f"the {what} does not match '{self.regex.pattern}'")
        value = match.group(1) if self.regex.groups else match.group(0)
        if not value:
            raise ResolutionError(f"'{self.regex.pattern}' matched an empty value in the {what}")
        return value


@dataclass(frozen=True)
class VersionSpec:
    """One version an app declares.

    Attributes:
        name: Version name users request.
        value: Fixed value passed to custom installers, or ``None`` when the
            version has a :attr:`resolver`.
        resolver: How to compute the value at install time, if any.
    """

    name: str
    value: str | None = None
    resolver: Resolver | None = None

    @property
    def has_value(self) -> bool:
        """Whether a custom installer gets a value for this version (fixed or resolved)."""
        return self.value is not None or self.resolver is not None

    def to_data(self):
        """Return the version value in its authored inventory shape."""
        if self.resolver is None:
            return self.value
        data: dict[str, str] = {self.resolver.source: self.resolver.target}
        if self.resolver.regex is not None:
            data['regex'] = self.resolver.regex.pattern
        return {'resolve': data}


def parse_versions(app_name: str, data) -> dict[str, VersionSpec]:
    """Validate an app's ``versions`` key and return its versions by name.

    Args:
        app_name: App the key belongs to, for error messages.
        data: A list of version names, or a mapping from version name to a
            string (fixed value), ``None`` (value equals the name), or a
            ``{resolve: ...}`` mapping.

    Raises:
        TypeError: ``data`` or one of its values has the wrong shape.
        ValueError: A version name or resolver is invalid.
    """
    if data is None:
        return {}
    subject = f"[-] Inventory entry '{app_name}' field 'versions'"
    if isinstance(data, list):
        items = [(name, None) for name in data]
    elif isinstance(data, dict):
        items = list(data.items())
    else:
        raise TypeError(f"{subject} must be a list of version names or a mapping from version name to value")
    versions: dict[str, VersionSpec] = {}
    for name, value in items:
        if not is_version_name(name):
            raise ValueError(
                f"{subject} has invalid version name {name!r}: use a quoted string without spaces or '@'"
            )
        if name in versions:
            raise ValueError(f"{subject} declares '{name}' twice")
        versions[name] = _parse_version_value(app_name, name, value)
    return versions


def _parse_version_value(app_name: str, name: str, value) -> VersionSpec:
    subject = f"[-] Inventory entry '{app_name}' version '{name}'"
    if value is None:
        return VersionSpec(name, value=name)
    if isinstance(value, str):
        if not value.strip():
            raise ValueError(f"{subject} has an empty value")
        return VersionSpec(name, value=value)
    if isinstance(value, dict):
        unknown = sorted(str(key) for key in value if key != 'resolve')
        if unknown or 'resolve' not in value:
            raise ValueError(f"{subject} field 'resolve' is required, and is the only key of a mapping value")
        return VersionSpec(name, resolver=parse_resolver(app_name, name, value['resolve']))
    raise TypeError(f"{subject} must be a string, empty, or a mapping with 'resolve' (quote version numbers)")


def parse_resolver(app_name: str, version_name: str, data) -> Resolver:
    """Validate a ``resolve`` mapping of version ``version_name``.

    Raises:
        TypeError: ``data`` is not a mapping or a field is not a string.
        ValueError: The mapping has no source, several sources, unknown
            keys, a ``url`` without ``regex``, or a ``regex`` that does not
            compile.
    """
    subject = f"[-] Inventory entry '{app_name}' version '{version_name}'"
    if not isinstance(data, dict):
        raise TypeError(f"{subject} field 'resolve' must be a mapping with one of: {', '.join(RESOLVER_SOURCES)}")
    unknown = sorted(str(key) for key in data if key not in RESOLVER_KEYS)
    if unknown:
        raise ValueError(f"{subject} field 'resolve' has unknown key(s): {', '.join(unknown)}")
    sources = [key for key in RESOLVER_SOURCES if key in data]
    if len(sources) != 1:
        raise ValueError(f"{subject} field 'resolve' needs exactly one of: {', '.join(RESOLVER_SOURCES)}")
    source = sources[0]
    target = data[source]
    if not isinstance(target, str) or not target.strip():
        raise TypeError(f"{subject} field 'resolve.{source}' must be a non-empty string")
    target = target.strip()
    if source in FORGE_SOURCES and len([part for part in target.strip('/').split('/') if part]) < 2:
        raise ValueError(f"{subject} field 'resolve.{source}' must be a project path such as OWNER/REPO")
    if source == 'url' and urllib.parse.urlparse(target).scheme not in ('http', 'https'):
        raise ValueError(f"{subject} field 'resolve.url' must be an http or https URL")
    pattern = data.get('regex')
    if source == 'url' and pattern is None:
        raise ValueError(f"{subject} field 'regex' is required with 'resolve.url'")
    regex = None
    if pattern is not None:
        if not isinstance(pattern, str) or not pattern:
            raise TypeError(f"{subject} field 'regex' must be a non-empty string")
        try:
            regex = re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"{subject} field 'regex' does not compile: {exc}") from exc
    return Resolver(source=source, target=target, regex=regex)


# Sources


def _user_agent() -> str:
    try:
        return f"aplet/{metadata.version('aplet')}"
    except metadata.PackageNotFoundError:
        return 'aplet'


def _http_get(url: str, headers: dict[str, str] | None = None, *, forge: str | None = None) -> str:
    """Fetch ``url`` and return the body as text.

    Raises:
        ResolutionError: The request fails, times out, or answers with an
            HTTP error; a rate limit names the forge's token variable.
    """
    request = urllib.request.Request(url, headers={'User-Agent': _user_agent(), **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
            charset = response.headers.get_content_charset() or 'utf-8'
            return response.read().decode(charset, errors='replace')
    except urllib.error.HTTPError as exc:
        remaining = exc.headers.get('X-RateLimit-Remaining') if exc.headers else None
        if forge is not None and (exc.code == 429 or (exc.code == 403 and remaining == '0')):
            raise ResolutionError(
                f"{forge} rate limit reached (HTTP {exc.code}); set {TOKEN_VARIABLES[forge]} to raise the limit"
            ) from exc
        raise ResolutionError(f"HTTP {exc.code} from {url}") from exc
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, 'reason', exc)
        raise ResolutionError(f"cannot reach {url}: {reason}") from exc


def _fetch_text(url: str) -> str:
    """Return the body of ``url``; no token is ever sent to arbitrary URLs."""
    return _http_get(url)


def _forge_request(forge: str, path: str) -> tuple[str, dict[str, str]]:
    """Return the latest-release API URL of ``path`` on ``forge`` and its headers.

    The forge's token, when its variable is set, goes only to that forge's host.
    """
    path = path.strip('/')
    token = os.environ.get(TOKEN_VARIABLES[forge])
    headers: dict[str, str] = {}
    if forge == 'github':
        url = f"https://{FORGE_HOSTS[forge]}/repos/{path}/releases/latest"
        headers['Accept'] = 'application/vnd.github+json'
        if token:
            headers['Authorization'] = f"Bearer {token}"
    elif forge == 'gitlab':
        project = urllib.parse.quote(path, safe='')
        url = f"https://{FORGE_HOSTS[forge]}/api/v4/projects/{project}/releases/permalink/latest"
        if token:
            headers['PRIVATE-TOKEN'] = token
    else:
        url = f"https://{FORGE_HOSTS[forge]}/api/v1/repos/{path}/releases/latest"
        if token:
            headers['Authorization'] = f"token {token}"
    return url, headers


def _latest_release_tag(forge: str, path: str) -> str:
    """Return the tag of the newest published release of ``path`` on ``forge`` (drafts and pre-releases excluded)."""
    url, headers = _forge_request(forge, path)
    body = _http_get(url, headers, forge=forge)
    try:
        document = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ResolutionError(f"{forge} answered with invalid JSON for '{path}'") from exc
    tag = document.get('tag_name') if isinstance(document, dict) else None
    if not isinstance(tag, str) or not tag:
        raise ResolutionError(f"{forge} reports no published release for '{path}'")
    return tag


def _command_output(script: str) -> str:
    """Run ``script`` like a ``cmd`` script action and return its single output line."""
    from .runners import Action

    with session.read_only():
        result = ut.Shell.run(Action.script_command(script), check=False)
    if result.returncode != 0:
        raise ResolutionError(f"the command exited with status {result.returncode}")
    output = (result.stdout or '').strip()
    if not output:
        raise ResolutionError('the command printed nothing')
    if '\n' in output:
        raise ResolutionError('the command printed more than one line')
    return output


class ResolutionCache:
    """Resolve each ``(app, version)`` at most once per run."""

    def __init__(self) -> None:
        self._values: dict[tuple[str, str], str] = {}

    def resolve(self, app_name: str, spec: VersionSpec) -> str:
        """Return the concrete value of ``spec`` for ``app_name``.

        Raises:
            ResolutionError: With a message naming the app, the version, the
                source, and the reason.
        """
        if spec.resolver is None:
            if spec.value is None:
                raise ResolutionError(f"'{app_name}' version '{spec.name}' has no value")
            return spec.value
        key = (app_name, spec.name)
        if key not in self._values:
            logger.info(f"Resolving '{app_name}' version '{spec.name}' from {spec.resolver.describe()}")
            try:
                self._values[key] = spec.resolver.resolve()
            except ResolutionError as exc:
                raise ResolutionError(
                    f"[-] Cannot resolve '{app_name}' version '{spec.name}' from {spec.resolver.source}: {exc}"
                ) from exc
            logger.debug(f"'{app_name}' version '{spec.name}' resolved to '{self._values[key]}'")
        return self._values[key]
