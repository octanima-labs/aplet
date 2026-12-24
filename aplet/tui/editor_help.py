"""Help texts of the app editor: what each section and field holds, with real examples.

:data:`SECTION_HELP` feeds the collapsible header above each section, and
:data:`FIELDS` the labels, placeholders, and help lines of the General form.
The examples come from the documentation and the bundled inventory; a test
loads them together as one entry, so they stay valid as the format evolves.
"""

from dataclasses import dataclass

from . import entry_draft as ed

DOCS_URL = 'https://octanima-labs.github.io/aplet/'


@dataclass(frozen=True)
class SectionHelp:
    """The header of one editor section.

    Attributes:
        summary: What the section holds, in one or two sentences.
        example: Entry keys as YAML at column 0, or ``''`` for none.
        doc: Documentation page and anchor, relative to :data:`DOCS_URL`.
    """

    summary: str
    example: str
    doc: str

    @property
    def url(self) -> str:
        return DOCS_URL + self.doc


@dataclass(frozen=True)
class FieldHelp:
    """A field of the General form.

    Attributes:
        label: Short label shown above the input.
        example: Placeholder shown while the field is empty.
        help: One line shown on hover and while the field has the focus.
    """

    label: str
    example: str
    help: str


SECTION_HELP = {
    ed.GENERAL: SectionHelp(
        'What the app is and how Aplet finds, classifies, and orders it. Lists are comma-separated.',
        """\
description: Microsoft's extensible code editor.
homepage: https://code.visualstudio.com
candidate: code
category: [development, editors]
tags: [gui, editor]
commands: code
version_check: code --version
""",
        'inventory.html#app-fields',
    ),
    ed.VERSIONS: SectionHelp(
        'Versions users can request with APP@VERSION. Each name maps to the value custom installers receive; '
        'leave the value empty to use the name. A value such as {resolve: {github: OWNER/REPO}} is resolved '
        'at install time.',
        """\
versions:
  latest: node
  lts: lts/*
  '22':
default_version: lts
""",
        'inventory.html#versions',
    ),
    'Managers': SectionHelp(
        "Package managers that install the app, with their settings. An empty entry uses the app's candidate.",
        """\
managers:
  dnf:
  brew:
    candidate: visual-studio-code
  snap:
    classic: true
""",
        'inventory.html#managers',
    ),
    'Installers': SectionHelp(
        'Custom installers for what no manager installs alone: one list of actions per platform name '
        '(linux, arch, ubuntu_debian, macos, win…). Actions are cmd, patch_file, or a package manager.',
        """\
installers:
  arch:
    - pacman: git base-devel
    - cmd:
      - git clone https://aur.archlinux.org/yay-bin.git ~/.local/share/yay-bin
      - cd ~/.local/share/yay-bin && makepkg -si
""",
        'custom-installers.html#actions',
    ),
    'Uninstallers': SectionHelp(
        'Undo a custom installer: one list of actions under the same name. Apps installed by a package manager '
        'need none.',
        """\
uninstallers:
  win:
    - cmd: Uninstall-Module -Name Microsoft.WinGet.Client -AllVersions -Force
""",
        'custom-installers.html',
    ),
    'Post-install': SectionHelp(
        'Configuration that runs after any successful install, whatever the method: services, groups, shell '
        'setup. The first platform name that matches the host runs.',
        """\
post_install:
  linux:
    - cmd:
      - sudo systemctl enable --now docker.socket
      - sudo usermod -aG docker $(whoami)
""",
        'inventory.html#install-hooks',
    ),
    'Probes': SectionHelp(
        'How Aplet detects that the app is installed. An empty entry asks the manager of the same name; '
        'a platform name runs read-only commands that must all succeed.',
        """\
probes:
  snap:
  linux:
    - cmd: code --version
""",
        'probes.html',
    ),
    ed.OTHER: SectionHelp(
        'Keys the editor has no field for. They are kept as written.',
        '',
        'inventory.html#app-fields',
    ),
}

FIELDS = {
    'inventory': FieldHelp('Inventory', '', 'The inventory the new app is saved to.'),
    'name': FieldHelp('Name', 'mytool', 'What `aplet install NAME` uses. It cannot contain @.'),
    'description': FieldHelp(
        'Description', "Microsoft's extensible code editor.", 'What the app is: one sentence, or up to three lines.',
    ),
    'homepage': FieldHelp(
        'Homepage', 'https://code.visualstudio.com', 'Web page or source repository, as an http:// or https:// URL.',
    ),
    'candidate': FieldHelp(
        'Candidate', 'code', 'Package name every manager uses unless its entry sets one; the app name by default.',
    ),
    'category': FieldHelp('Category', 'development, editors', 'Category path, from broad to specific.'),
    'tags': FieldHelp('Tags', 'gui, editor', 'Flat labels for search and filters.'),
    'dependencies': FieldHelp('Dependencies', 'git', 'Apps installed first by `aplet install --needed`.'),
    'provides': FieldHelp('Provides', 'npm', 'Package managers this app installs, besides the one named like it.'),
    'commands': FieldHelp('Commands', 'code', 'Executables it puts on the PATH, when they differ from the app name.'),
    'preference': FieldHelp('Method preference', 'snap, linux', 'Install methods to try first, for this app only.'),
    'version_check': FieldHelp(
        'Version command', 'code --version',
        'Read-only command that prints the installed version, when no package manager reports it.',
    ),
    'version_check_pattern': FieldHelp(
        'Version pattern', r'Release (?P<version>\S+)',
        'Optional regular expression; its version group is the version. Empty: Aplet finds it.',
    ),
}
