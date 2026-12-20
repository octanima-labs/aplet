"""Help texts of Settings: what each section configures, with a real example and its documentation.

:data:`SETTINGS_HELP` feeds the collapsible header above each section, as
:data:`~aplet.tui.editor_help.SECTION_HELP` does in the app editor. The
examples are config file keys; a test loads each one through the config
validator, so they stay valid as the format evolves.
"""

from . import draft as d
from .editor_help import SectionHelp

SETTINGS_HELP = {
    d.INVENTORIES_SECTION: SectionHelp(
        'The inventories Aplet combines, highest priority first: your user inventory, then the sources of '
        'INVENTORY_SOURCES. Include and exclude patterns choose the apps each one contributes; '
        'USER_INVENTORY.exclude leaves out apps of your own.',
        """\
INVENTORY_SOURCES:
  - name: family
    path: ~/shared/family.yml
    exclude: ['tag:games']
USER_INVENTORY:
  exclude: [docker]
""",
        'configuration.html#inventory-sources',
    ),
    d.HIDDEN_SECTION: SectionHelp(
        'Apps you never want to see in listings and searches (HIDDEN_APPS). Hidden apps stay in the catalog: '
        'they still install by name and satisfy dependencies.',
        """\
HIDDEN_APPS: [docker, 'tag:games']
""",
        'configuration.html#hiding-apps',
    ),
    d.PINS_SECTION: SectionHelp(
        'The version each app installs when none is requested (VERSIONS). Your pins combine with the system '
        "file's pins, app by app.",
        """\
VERSIONS:
  nodejs: '20'
  httpie: 3.2.4
""",
        'configuration.html#version-pins',
    ),
    d.PREFERENCE_SECTION: SectionHelp(
        'The order Aplet tries installation methods in (PREFERENCE), the package manager to prefer '
        '(DEFAULT_PACKAGE_MANAGER; automatic detection picks the system one), and, on Linux and macOS, '
        'the tool that runs privileged steps (ELEVATION_TOOL): auto uses sudo when it is installed, '
        'otherwise doas.',
        """\
PREFERENCE: [pacman, yay, flatpak, custom_installers]
DEFAULT_PACKAGE_MANAGER: pacman
ELEVATION_TOOL: doas
""",
        'configuration.html#preference-order',
    ),
    'doctor': SectionHelp(
        'What `aplet doctor` finds: problems in the config file, the inventories, the install state, and '
        'the package managers, with how to fix each one.',
        '',
        'cli.html#doctor',
    ),
    'info': SectionHelp(
        'What `aplet info` reports: the system, the package managers Aplet detects, and where Aplet keeps '
        'its config, inventories, and state.',
        '',
        'cli.html#info',
    ),
    'logs': SectionHelp(
        'Every install and uninstall writes a session log with its plan, commands, and outcome. Logs older '
        'than LOG_RETENTION_DAYS are deleted when a new run starts.',
        '',
        'cli.html#session-logs',
    ),
}
