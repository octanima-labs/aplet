"""Theme colors for Rich text: tags, markers, and the origin of a setting.

Widgets style themselves with CSS variables such as ``$accent``, but option
prompts and tables are Rich text, which needs real colors. :func:`color`
resolves a theme variable of the running app; :func:`chip` and
:func:`origin_tag` build the small labels the Settings panes show.
"""

from rich.style import Style
from rich.text import Text

ORIGIN_THEMES = {'user': 'accent', 'system': 'secondary'}
"""Theme color of each origin label; ``default`` and others are dimmed."""


def color(app, name: str) -> str | None:
    """Return the theme color ``name`` (``accent``, ``text-secondary``…) as ``#RRGGBB``, or ``None``."""
    try:
        value = app.get_css_variables().get(name)
    except Exception:
        return None
    return value if isinstance(value, str) and value.startswith('#') and len(value) == 7 else None


def chip(app, label: str, theme: str | None) -> Text:
    """Return ``label`` as a chip: the theme's text color on its muted background, or dimmed without ``theme``."""
    foreground = color(app, f'text-{theme}') if theme else None
    background = color(app, f'{theme}-muted') if theme else None
    if foreground is None or background is None:
        return Text(label, style='dim')
    return Text(f' {label} ', style=Style(color=foreground, bgcolor=background))


def origin_tag(app, origin: str | None, *, pending: bool = False, modified: str = '●') -> Text:
    """Return where a value comes from as a chip (``user``, ``system``, ``default``), then ``modified`` when unsaved."""
    text = Text()
    if origin:
        text.append_text(chip(app, origin, ORIGIN_THEMES.get(origin)))
    if pending:
        if text:
            text.append(' ')
        text.append(modified, style=Style(color=color(app, 'warning') or 'yellow'))
    return text
