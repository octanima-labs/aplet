# Getting Started

## Install For Development

From the repository root, activate the virtual environment and install the project:

```bash
source .venv/bin/activate
python3 -m pip install -e .
```

Run the CLI from the repository root:

```bash
python3 -m aplet --help
python3 -m aplet inv
python3 -m aplet inv search -n sublime-text
```

After installation, the console script is also available as:

```bash
aplet --help
```

Run `aplet` alone in a terminal to browse the catalog and install apps from the [terminal UI](tui.md).

## Runtime Files

Aplet creates user runtime files when needed:

- Config: `~/.config/aplet/config.yaml`, created when you first save it with `aplet conf` or change a setting such as `aplet inv source add`; until then Aplet uses its built-in defaults
- User inventory: `~/.config/aplet/inventory.yml`, created on the first `aplet inv add`, or by hand in any editor (`aplet inv new ~/.config/aplet/inventory.yml` writes the inventory header for you)
- Install state: `~/.local/state/aplet/state.yml`
- Logs: `~/.local/state/aplet/aplet.log`

Paths are for Linux; see [](configuration.md) for other platforms. Out of the box, `aplet inv` lists the inventory bundled with Aplet; your own apps go in the user inventory, and shared inventories are added with `aplet inv source add`.

For local smoke tests that should not read or write the real home directory, run commands with `HOME=$PWD`:

```bash
HOME=$PWD python3 -m aplet --help
HOME=$PWD python3 -m aplet inv
```

Do not use `python3 -m aplet install ...` as a routine smoke test. Install commands can call real package managers and write to system locations.

## Troubleshooting

When something does not work as expected, start with:

```bash
aplet doctor
```

It checks your config file, your inventories, the install state, and the package managers without changing anything, and prints a hint for each problem, such as the command that fixes it. It exits with status 1 when it finds an error. See [Doctor](cli.md#doctor).

- **Invalid config file**: every command except `aplet conf`, `aplet info`, and `aplet doctor` stops. Open the file with `aplet conf`, which shows it exactly as it is, and fix it.
- **Warnings while loading inventories** (a missing source, an invalid entry, an app several sources define): `aplet doctor` lists them all at once with how to settle each.
- **An inventory you edited by hand**: check it with `aplet doctor --inventory PATH` before sharing or registering it.
- **A bug report**: include the output of `aplet info` and `aplet doctor`. Both show paths under your home directory with `~`; review the output before sharing it.

## Supported Managers

Aplet currently has adapters for:

- `apt`
- `pacman`
- `yay`
- `yum`
- `dnf`
- `zypper`
- `brew`
- `choco`
- `scoop`
- `winget`
- `gitnest` (release assets from GitHub, GitLab, and other forges)
- `flatpak`
- `snap`
- `npm`
- `pip`
- `pipx`

`apk` is not implemented yet.
