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
aplet install [--installer NAME] [--force] [--needed] [--venv PATH] TARGET [TARGET ...]
```

Examples:

```bash
aplet install firefox
aplet install firefox neovim
aplet install poetry --installer pip
aplet install black --venv .venv
aplet install --needed pyenv
```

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

`add`, `rm`, and `edit` modify your user inventory (`~/.config/aplet/inventory.yml` on Linux). `add` and `edit` create it when it does not exist yet.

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

## Config

```bash
aplet conf
aplet conf --read-only
```

`aplet conf --read-only` is meant for inspecting the current config without editing it.
