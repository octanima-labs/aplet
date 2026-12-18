"""Control and state symbols of the TUI, with plain-text fallbacks.

Every glyph the TUI draws for a control or a state comes from :class:`Symbols`,
so a terminal whose output encoding cannot show them gets readable ASCII
instead. Unicode glyphs are single-width and carry no emoji variation selector
(U+FE0F), which terminals disagree on.
"""

import sys


VARIATION_SELECTOR = '️'

UNICODE = {
    'install': '↓',
    'uninstall': '✕',
    'switch': '↺',
    'filter': '≡',
    'views': '⇄',
    'warning': '⚠',
    'search': '⌕',
    'installed': '●',
    'not installed': '○',
    'orphaned': '◌',
    'hidden': '◐',
    'detecting': '…',
    'selected': '✔',
    'unselected': ' ',
    'success': '✓',
    'failed': '✗',
    'skipped': '-',
    'not run': '·',
    'incomplete': '!',
    'running': '▶',
    'settings': '⚙',
    'back': '＜',
    'edit': '✎',
    'new': '+',
    'upstream': 'Δ',
    'info': 'ⓘ',
    'modified': '●',
    'target': '→',
    'link': '↗',
    'path': '›',
}

ASCII = {
    'install': 'i',
    'uninstall': 'x',
    'switch': '@',
    'filter': '=',
    'views': '<>',
    'warning': '!',
    'search': '/',
    'installed': '*',
    'not installed': '-',
    'orphaned': '?',
    'hidden': 'h',
    'detecting': '.',
    'selected': '+',
    'unselected': ' ',
    'success': '+',
    'failed': 'x',
    'skipped': '-',
    'not run': '.',
    'incomplete': '!',
    'running': '>',
    'settings': 'S',
    'back': '<',
    'edit': 'e',
    'new': '+',
    'upstream': '~',
    'info': 'i',
    'modified': '*',
    'target': '->',
    'link': '',
    'path': '>',
}


def supports_unicode(encoding: str | None = None) -> bool:
    """Return whether ``encoding`` (standard output's by default) can show the Unicode symbols."""
    if encoding is None:
        encoding = getattr(sys.stdout, 'encoding', None) or ''
    return encoding.lower().replace('-', '').replace('_', '').startswith('utf')


class Symbols:
    """The symbol set in use.

    Args:
        unicode: Use the Unicode glyphs; by default, when standard output's
            encoding supports them.
    """

    def __init__(self, unicode: bool | None = None):
        self.unicode = supports_unicode() if unicode is None else unicode
        self._table = UNICODE if self.unicode else ASCII

    def __getitem__(self, name: str) -> str:
        return self._table[name]

    def icon(self, icon: str | None) -> str:
        """Return an app or category icon ready to draw: without the variation selector, or empty in ASCII mode."""
        if not icon or not self.unicode:
            return ''
        return icon.replace(VARIATION_SELECTOR, '')
