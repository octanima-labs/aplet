<p align="center">
  <img src="docs/_static/full_logo.png" alt="Aplet" width="360">
</p>

# An Application Library Easibily Tunable

Aplet is a customizable application inventory. It allows you to install/uninstall applications automatically from different sources, being cross-platform ready. You can also define custom automatizations for your apps.

Available applications are declared in a YAML inventory. When the user run `install`, aplet detects available package managers on the current host, chooses an installation method by preference order and executes it. 

## Install

Aplet ships as a single executable that needs no Python, so it can be the first thing you install on a fresh machine.

Linux (x86_64, aarch64) and macOS (Apple silicon):

```bash
curl -LsSf https://octanima-labs.github.io/aplet/install.sh | sh
```

Windows (x86_64; ARM64 runs it under emulation), in PowerShell:

```powershell
irm https://octanima-labs.github.io/aplet/install.ps1 | iex
```

On Windows the first run can take up to a minute while Microsoft Defender checks the new executable; later runs start in under a second.

The executables are not code-signed. Install them from the command line as shown: files downloaded through a browser are blocked by macOS Gatekeeper and flagged by Windows SmartScreen. Re-run the same command to upgrade.

With Python 3.11 or later, Aplet is also on PyPI:

```bash
pipx install aplet
```

See [Getting Started](https://octanima-labs.github.io/aplet/getting-started.html) for pinned versions, custom locations, verifying downloads, and uninstalling.

## Documentation

Full documentation is published with GitHub Pages:

https://octanima-labs.github.io/aplet/

Build it locally with:

```bash
hatch run docs:build
```

Important local pages:

- Terminal UI: `docs/tui.md`
- Inventory format: `docs/inventory.md`
- Configuration: `docs/configuration.md`
- Custom installers: `docs/custom-installers.md`
- Package-manager notes: `docs/package-managers.md`
- Taxonomy guide: `docs/taxonomies.md`
- Python API: `docs/api.md`

## Supported Managers

- `apt`
- `pacman`
- `yay`
- `yum`
- `dnf`
- `zypper`
- `apk` (Alpine Linux 3.23 or later)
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
- `cargo` (Rust crates; the bundled `rustup` app installs the toolchain)

On Alpine, install Aplet with pipx, enable the community repository, and give regular users `sudo`; see [Alpine Linux](https://octanima-labs.github.io/aplet/getting-started.html#alpine-linux).

## Quick Start

From the repository root:

```bash
source .venv/bin/activate
python3 -m pip install -e .
python3 -m aplet --help
```

Useful non-mutating smoke tests:

```bash
HOME=$PWD python3 -m aplet --help
HOME=$PWD python3 -m aplet inv
HOME=$PWD python3 -m aplet inv search -n sublime-text
HOME=$PWD python3 -m aplet info
```

Avoid using `python3 -m aplet install ...` for routine smoke tests because install commands can invoke real package managers and write to system locations.

## Examples

Open the terminal UI to browse, search, install, uninstall, and switch app versions:

```bash
aplet
```

List installed apps, or every app in the inventory:

```bash
aplet inv
aplet inv list --all
aplet inv list --all --all-methods --icons
aplet inv list --json
```

Search inventory entries:

```bash
aplet inv search -n firefox neovim
aplet inv search -c "development > editors" -t favorite --show-tags
```

Show the details of one or more apps, including what Aplet recorded when it installed them:

```bash
aplet inv show firefox
aplet inv show nodejs neovim --json
```

Install and uninstall apps from the inventory:

```bash
aplet install firefox
aplet install --needed pyenv
aplet uninstall firefox
```

See how Aplet sees your system (OS, matched platform tokens, available package managers). The output hides your hostname and user name, so include it when reporting a bug:

```bash
aplet info
aplet info --json --versions
```

## Minimal Inventory

```yaml
### APLET INVENTORY ###
apps:
  firefox:
    candidate: firefox
    category: [internet, browsers]
    tags: [gui, browser, popular]
    managers:
      apt:
      flatpak:
        candidate: org.mozilla.firefox
```

See `docs/inventory.md` and `docs/taxonomies.md` for the full format and classification guidance.

## Development

Run syntax checks and tests:

```bash
hatch run python3 -m py_compile aplet/*.py
hatch run pytest
```

Real package-manager integration tests are opt-in and run in disposable containers. See `docs/development.md`.
