# CLI Reference

Run the CLI as `python3 -m aplet ...` from the repository root, or as `aplet ...` after installation.

## Global Options

```bash
aplet [-v|-vv] <command> ...
```

Verbosity levels:

- No `-v`: `INFO`
- `-v`: `DEBUG`
- `-vv` or higher: `TRACE`

## Install

```bash
aplet install [--installer NAME] [--force] [--needed] [--venv PATH] TARGET[@VERSION] [TARGET[@VERSION] ...]
```

Examples:

```bash
aplet install firefox
aplet install firefox neovim
aplet install nodejs@lts httpie@3.2.4
aplet install poetry --installer pip
aplet install black --venv .venv
aplet install --needed pyenv
```

`APP@VERSION` installs that version; without `@VERSION`, the app's default version is installed (`latest` unless the inventory sets `default_version`). Custom installers install only the versions the app [declares](inventory.md#versions). Package managers that support exact versions also accept any other version, passed to them unchanged. Aplet uses the first method in preference order that can install the version. When none can, it installs nothing for that target and reports the declared versions and why each method was skipped. Pip-style specifiers such as `pyyaml==6.0.3` or `requests>=2.31` are rejected with a hint to write `pyyaml@6.0.3`; version ranges are not supported. A rejected target does not stop the other targets, and the command exits with an error status.

`--needed` installs, before each target, the missing dependencies it declares and the missing package manager it needs when an inventory app provides that manager. For example, on a host without gitnest or pipx, `aplet install --needed APP` for an app that installs only through gitnest installs `pyenv`, `pipx`, and `gitnest` first. Without `--needed`, Aplet installs nothing for such a target and names what is missing. See [Manager bootstrap](package-managers.md#manager-bootstrap).

## Uninstall

```bash
aplet uninstall [--remove-repo] [--venv PATH] TARGET [TARGET ...]
```

Examples:

```bash
aplet uninstall firefox
aplet uninstall firefox neovim
aplet uninstall my-python-tool --venv .venv
aplet uninstall vscode --remove-repo
```

Targets are app names only: `aplet uninstall nodejs@20` is rejected, because uninstall removes the app whatever version is installed.

Uninstall follows the method recorded at install time. An app installed through a package manager is removed with the recorded package, even when its current definition lists other methods or no inventory defines it anymore. An app installed through a custom installer is uninstalled only while the same inventory still defines it.

## Inventory

The `inventory` command has the alias `inv`.

```bash
aplet inventory
aplet inv list
aplet inv search -n firefox neovim
aplet inv search -c "development > editors" -t favorite
aplet inv edit
aplet inv add --source ./apps/firefox.yml
aplet inv rm firefox
aplet inv new ~/shared/alice.yml
```

Listings combine apps from every inventory source and from your user inventory. Apps recorded as installed that no inventory defines anymore are listed as `orphaned`.

### Editing Inventories

`add`, `rm`, and `edit` modify your user inventory (`~/.config/aplet/inventory.yml` on Linux). `add` creates it when it does not exist yet.

```bash
aplet inv add --source ./docker.yml                                   # overrides another source's docker
aplet inv add --source ./neovim.yml --inventory ~/shared/alice.yml    # author a shared inventory
aplet inv rm neovim --inventory ~/shared/alice.yml
aplet inv edit --inventory ~/shared/alice.yml
```

- `--inventory PATH` targets another existing Aplet inventory, registered or not. The built-in inventory is read-only and is refused, also through symbolic links.
- `--force` on `add` is needed only when the target file already defines the app.
- `rm` removes the app only from the target file. When another source defines the app, Aplet names that source; when your entry was overriding a source, Aplet reports that the source's definition is active again.
- `new PATH` creates an empty inventory file without registering it.
- `edit` opens the file in Aplet's built-in terminal editor (**F2**/**F3** accept, **Ctrl+Q** cancels, **F1** lists every key). Invalid YAML, a missing inventory header or `apps` mapping, and invalid app entries are reported in the editor, naming the app, and nothing is saved until you fix them or cancel. Accepted text is saved exactly as written. After saving, Aplet warns about dependencies that no inventory defines. A missing user inventory opens with the inventory header and is created only when you accept. Cancelling exits with status 130; the editor needs an interactive terminal.

### Inventory Sources

```bash
aplet inv source list
aplet inv source add alice ~/shared/alice.yml
aplet inv source add builtin
aplet inv source rm alice
```

- `add NAME PATH` registers a local inventory file as the highest-priority source, below your user inventory. `add builtin` without a path registers the bundled inventory.
- `rm NAME` unregisters the source. Its file and installed apps are untouched; installed apps it defined appear as orphaned.
- `list` shows each source from lowest to highest priority with its location, app count, and load status, followed by your user inventory.

List views:

```bash
aplet inv list --details
aplet inv list --categories
aplet inv list --categories --show-tags --show-methods
aplet inv list --tags
aplet inv list --tag-groups
aplet inv list --all
aplet inv list --icons
```

## Info

```bash
aplet info
aplet info --versions
aplet info --json
```

`aplet info` reports how Aplet sees the host, so you can predict what `aplet install` will pick:

- **System**: OS, distribution and release, kernel, architecture, WSL, the Python running Aplet, and whether you run as root/administrator and have `sudo`.
- **Platform matching**: the install tokens the host matches. These decide which inventory `installers:` and probe keys apply. On Linux, distribution IDs Aplet does not recognize are marked, so a derivative distribution (for example `endeavouros`, matched through `arch`) is easy to spot.
- **Package managers**: every supported manager in your `PREFERENCE` order, whether it is available and where it was found, and the one Aplet uses by default. Managers found inside a virtual environment, or Windows binaries reached through WSL interop, are flagged.
- **Aplet**: version, the config, user inventory, and install state locations, and the number of registered inventory sources.

The report leaves out your hostname and user name and shows paths under your home directory with `~`, so you can paste it into a bug report. It never loads the inventory and always exits with status 0. Values that cannot be determined are shown as `unknown`.

```text
System
  OS              Linux
  Distribution    EndeavourOS
  Kernel          6.18.65-1-lts
  Architecture    x86_64
  WSL             no
  Python          3.13.1 (~/.venv/bin/python3, virtualenv)
  Privileges      user, sudo available

Platform matching
  Install tokens  arch, linux
  Distro IDs      endeavouros (not recognized), arch

Package managers
  ✓ pacman    /usr/bin/pacman  default
  ✓ yay       /usr/bin/yay
  ✗ apt
  ...

Aplet
  Version         0.1.0
  Config          ~/.config/aplet/config.yaml
  User inventory  ~/.config/aplet/inventory.yml (not created yet)
  State           ~/.local/state/aplet/state.yml
  Sources         1
```

`--versions` adds each available manager's version. It is off by default because it runs one command per manager.

`--json` prints the same report as a JSON document on standard output; log messages go to standard error. The document has a top-level `schema_version` and the sections `system`, `platform`, `package_managers`, and `aplet`; unknown values are `null`, and manager `version` keys appear only with `--versions`.

```json
{
  "schema_version": 1,
  "system": {"os": "Linux", "distribution": "EndeavourOS", "architecture": "x86_64", "wsl": false, "...": "..."},
  "platform": {"install_tokens": ["arch", "linux"], "os_release": {"id": "endeavouros", "id_like": ["arch"], "unrecognized": ["endeavouros"]}},
  "package_managers": {"default": "pacman", "managers": [{"name": "pacman", "available": true, "path": "/usr/bin/pacman"}]},
  "aplet": {"version": "0.1.0", "config": {"path": "~/.config/aplet/config.yaml", "status": "ok"}, "sources": 1}
}
```

New fields can appear without notice and keep the same `schema_version`. Renaming or removing a field, or changing its meaning, increases `schema_version`.

## Config

```bash
aplet conf
aplet conf --read-only
```

`aplet conf` edits your config file in the built-in terminal editor. A missing file opens with every default as a commented example, and settings Aplet cannot use are reported in the editor before anything is saved. It opens even an invalid file, so it is the way to repair one.

`aplet conf --read-only` prints every setting in effect with its value and where it comes from: `default`, `system`, or `user`. See [](configuration.md).
