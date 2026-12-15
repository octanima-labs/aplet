"""App patterns shared by inventory filters and hidden apps.

A pattern selects apps in one of three ways:

- ``NAME``: an app-name glob, matched case-sensitively (``*``, ``?``,
  ``[...]``); text without these characters matches that exact name.
- ``tag:GLOB``: matches an app when any of its tags matches ``GLOB``.
- ``category:A > B``: matches an app whose category path starts with
  ``A > B``, as ``aplet inv search -c`` does.

Any other text before a ``:`` is an invalid prefix. ``tag:`` and
``category:`` patterns match only valid entries, whose tags and categories
are known. This module has no Aplet dependencies, so configuration
validation and inventory loading share it.
"""

from dataclasses import dataclass
from fnmatch import fnmatchcase
import re

METADATA_TOKEN_PATTERN = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*$')
NAME, TAG, CATEGORY = 'name', 'tag', 'category'
PREFIXES = (TAG, CATEGORY)


@dataclass(frozen=True)
class AppPattern:
    """A parsed app pattern.

    Attributes:
        text: The pattern as written.
        kind: ``name``, ``tag``, or ``category``.
        glob: The glob of ``name`` and ``tag`` patterns.
        path: The category path segments of ``category`` patterns.
    """

    text: str
    kind: str
    glob: str = ''
    path: tuple[str, ...] = ()

    def matches(self, name: str, tags=None, category=None) -> bool:
        """Return whether the pattern selects the app called ``name``.

        Args:
            name: App name.
            tags: The app's tags, or ``None`` when its entry is invalid.
            category: The app's category path, or ``None`` when its entry is
                invalid.
        """
        if self.kind == NAME:
            return fnmatchcase(name, self.glob)
        if self.kind == TAG:
            return tags is not None and any(fnmatchcase(tag, self.glob) for tag in tags)
        return category is not None and tuple(category[: len(self.path)]) == self.path

    def matches_app(self, app) -> bool:
        """Return whether the pattern selects a parsed app (anything with ``name``, ``tags``, ``category``)."""
        return self.matches(app.name, app.tags, app.category)


def parse_category_path(value: str, *, subject: str = 'Category path') -> tuple[str, ...]:
    """Split ``A > B`` into lowercase category tokens.

    Raises:
        ValueError: A segment is empty or not a lowercase token.
    """
    segments = [segment.strip() for segment in value.split('>')]
    if any(not segment for segment in segments):
        raise ValueError(f"[-] {subject} '{value}' has an empty segment")
    for segment in segments:
        if not METADATA_TOKEN_PATTERN.fullmatch(segment):
            raise ValueError(
                f"[-] {subject} '{value}' has invalid segment '{segment}': use lowercase letters, digits and '-'"
            )
    return tuple(segments)


def parse_pattern(text: str) -> AppPattern:
    """Parse one pattern.

    Raises:
        TypeError: ``text`` is not a non-empty string.
        ValueError: The prefix is not ``tag:`` or ``category:``, nothing
            follows the prefix, or a category path is malformed.
    """
    if not isinstance(text, str) or not text.strip():
        raise TypeError("[-] A pattern must be a non-empty string")
    head, separator, rest = text.partition(':')
    if not separator:
        return AppPattern(text, NAME, glob=text)
    if head not in PREFIXES:
        raise ValueError(f"[-] '{head}:' in pattern '{text}' is not a valid pattern prefix (use 'tag:' or 'category:')")
    value = rest.strip()
    if not value:
        raise ValueError(f"[-] Pattern '{text}' needs a value after '{head}:'")
    if head == TAG:
        return AppPattern(text, TAG, glob=value)
    return AppPattern(text, CATEGORY, path=parse_category_path(value, subject=f"Category path in pattern '{text}'"))


def parse_patterns(texts) -> tuple[AppPattern, ...]:
    """Parse every pattern of ``texts``, in order."""
    return tuple(parse_pattern(text) for text in texts)
