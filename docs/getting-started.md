# Getting Started

## Install

Aplet ships as a standalone executable that bundles its own Python, so it runs on a machine without Python and can bootstrap everything else. Its first run unpacks the bundled runtime once, without network access; later runs start directly. On Windows, that first run can take up to a minute: Microsoft Defender checks a new executable and scans the files it unpacks. The Windows installer runs it for you.

| Host | C library | Executable |
|---|---|---|
| Linux x86_64 (any x86-64-v2 CPU) | glibc 2.17 or later | `aplet-VERSION-x86_64-unknown-linux-gnu` |
| Linux aarch64 | glibc 2.17 or later | `aplet-VERSION-aarch64-unknown-linux-gnu` |
| Linux x86_64 (any x86-64-v2 CPU), such as Alpine | musl 1.2.3 or later (Alpine 3.17 or later) | `aplet-VERSION-x86_64-unknown-linux-musl` |
| Linux aarch64, such as Alpine | musl 1.2.3 or later (Alpine 3.17 or later) | `aplet-VERSION-aarch64-unknown-linux-musl` |
| macOS on Apple silicon | | `aplet-VERSION-aarch64-apple-darwin` |
| Windows x86_64, and Windows on ARM through x64 emulation | | `aplet-VERSION-x86_64-pc-windows-msvc.exe` |

macOS on Intel and 32-bit systems use the [Python package](#from-pypi) instead.

The Linux names say which C library the executable needs. Releases up to v0.1.0 had only the glibc executables and named them `-linux-musl`; scripts that download a Linux executable by name take the `-linux-gnu` one from later releases. The one-line installer handles both.

### One-line installer

Linux and macOS:

```bash
curl -LsSf https://octanima-labs.github.io/aplet/install.sh | sh
```

Windows, in PowerShell:

```powershell
irm https://octanima-labs.github.io/aplet/install.ps1 | iex
```

The installer picks the executable for your host, checks it against the release's `SHA256SUMS`, and prints where it installed it and the version. It needs neither Python nor administrator rights.

- Linux and macOS: the executable goes to `~/.local/bin/aplet`. When that directory is not on your `PATH`, the installer prints the line to add to your shell's startup file; it never edits those files itself.
- Windows: the executable goes to `%LOCALAPPDATA%\Programs\aplet\aplet.exe`, and the installer adds that directory to your user `PATH`. Open a new terminal afterwards.

Two environment variables change what the installer does:

| Variable | Effect | Example |
|---|---|---|
| `APLET_VERSION` | Install this release instead of the latest (with or without a leading `v`) | `curl -LsSf …/install.sh \| APLET_VERSION=0.2.0 sh` |
| `APLET_INSTALL_DIR` | Install into this directory, created when missing | `curl -LsSf …/install.sh \| APLET_INSTALL_DIR=/opt/tools/bin sh` |

In PowerShell, set them first: `$env:APLET_VERSION = '0.2.0'; irm … | iex`.

```{important}
The executables are not code-signed. Install them from the command line, as above: `curl` and `irm` downloads are not marked as coming from the internet, so macOS Gatekeeper and Windows SmartScreen let them run. A file downloaded through a browser is blocked or flagged instead.
```

### Upgrade

Run the installer again. It replaces the executable in place and deletes the unpacked runtime of the version it replaces; your config, inventories, install state, and logs stay. When the latest version is already installed, it says so and changes nothing.

### Uninstall

```bash
aplet self remove   # delete the unpacked runtime
rm ~/.local/bin/aplet
```

On Windows, run `aplet self remove`, delete `%LOCALAPPDATA%\Programs\aplet`, and remove that directory from your user `PATH`. To remove everything, also delete the config directory, the install state, and the logs listed in [Runtime Files](#runtime-files).

`aplet self` belongs to the standalone launcher: `aplet self remove` deletes the unpacked runtime, and `aplet self restore` unpacks it again.

### Verify A Download

Each release publishes `SHA256SUMS` and a build provenance attestation for every file. To install by hand, download your executable and `SHA256SUMS` from the [releases page](https://github.com/octanima-labs/aplet/releases), then:

```bash
sha256sum --check --ignore-missing SHA256SUMS        # shasum -a 256 -c on macOS
gh attestation verify aplet-VERSION-TARGET --repo octanima-labs/aplet
chmod +x aplet-VERSION-TARGET && mv aplet-VERSION-TARGET ~/.local/bin/aplet
```

### From PyPI

With Python 3.11 or later:

```bash
pipx install aplet
```

`aplet info` shows how Aplet was installed: `standalone` for the executable, `python` for a Python package.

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
- `apk` (Alpine Linux and distributions built on it; see [Alpine Linux](#alpine-linux))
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
- `cargo` (Rust crates, built from source; `aplet install --needed` installs the toolchain through the bundled `rustup` app, see [Rust toolchain](package-managers.md#rust-toolchain))

## Alpine Linux

The `apk` manager serves Alpine Linux and the distributions built on its package manager, such as postmarketOS. It needs:

- **apk-tools 3 or later**, which Alpine ships from 3.23 on. On older releases, and wherever an `apk` does not manage the system (Arch and openSUSE package `apk-tools` to build Alpine images), `aplet info` and `aplet doctor` list `apk` as found but unusable, with the reason.
- **Aplet**: the [one-line installer](#one-line-installer) installs the musl executable (Alpine 3.17 or later). The Python package works too: `apk add pipx`, then `pipx install aplet`.
- **No `bash`**: Aplet runs its commands and inventory scripts through BusyBox `sh` where `bash` is missing. Only apps whose upstream installer pipes into `bash` need it.
- **The community repository** for most bundled apps (`pipx` included). Alpine containers enable it; on an installed system, uncomment its line in `/etc/apk/repositories` and run `apk update`.
- **`doas` or `sudo` for a regular user**: Aplet runs apk through `sudo` when it is installed, otherwise through `doas`, unless it runs as root (see [Elevation](configuration.md#elevation)). With `doas` (`apk add doas`), allow the `wheel` group with a `persist` rule, so the password is asked once per run, and add your user to `wheel`. As root, replacing `alice` with your user name:

  ```bash
  echo 'permit persist :wheel' > /etc/doas.d/wheel.conf
  adduser alice wheel
  ```

  Inventory scripts written with `sudo` work unchanged. As root, for example in a container, neither tool is needed.

apk installs only the `latest` version of an app, and an `apk` inventory entry cannot declare `repo` or `gpg`; see [](package-managers.md).

Alpine uses the musl C library, and `aplet info` shows `musl` among the install tokens. Installers that download programs built only for glibc are keyed `glibc` and skipped on musl hosts: an app with no other method for the host, such as `android-cli`, is reported as having no install method for this host, and nothing is installed for it. See [C Library Tokens](custom-installers.md#c-library-tokens).
