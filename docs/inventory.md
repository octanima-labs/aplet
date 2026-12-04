# Inventory Format

Aplet inventories are YAML files with an Aplet inventory header and an `apps` mapping.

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

## App Fields

Supported top-level app fields include:

- `candidate`: Default package, executable, or manager target. Defaults to the inventory app name.
- `preference`: Per-app install method preference tokens.
- `category`: Hierarchical category path as a YAML list.
- `tags`: Flat labels for search and grouping.
- `dependencies`: Other inventory app names to install first when using `aplet install --needed`.
- `managers`: Package-manager target definitions.
- `installers`: Custom installer scripts.
- `uninstallers`: Custom uninstaller scripts.
- `post_install`: Custom scripts to run after installation.
- `probes`: Read-only checks used to detect whether an app is already installed.

Install state is not an inventory field. See [Install State](#install-state).

## Install State

Aplet records whether each app is installed in a state file kept outside the inventory, in the platform's user state directory:

| Platform | Default location |
|---|---|
| Linux | `~/.local/state/aplet/state.yml` (or `$XDG_STATE_HOME/aplet/state.yml`) |
| macOS | `~/Library/Application Support/aplet/state.yml` |
| Windows | `%LOCALAPPDATA%\aplet\aplet\state.yml` |

```yaml
apps:
  docker:
    installed: true
  htop:
    installed: false
```

- A successful `aplet install` records the app as installed; a successful `aplet uninstall` records it as not installed.
- Entries are keyed by app name and shared across inventories: switching inventories with `aplet inv set` keeps the recorded state for apps with the same name.
- A recorded value takes precedence over detection. Without one, Aplet falls back to probes, manager queries, and `PATH` lookup. `aplet install -f` still bypasses the installed check.
- The file is machine-written. If it cannot be parsed, Aplet warns, names the file, and continues as if no state were recorded.

## Editing The Inventory

The inventory is a human-authored file. Install, uninstall, and other runtime operations never modify it.

`aplet inv add --source <file>` and `aplet inv rm <name>` edit the file in place and preserve comments, blank lines, `|` block scalars, and entry order:

- `inv add` appends the new app to the end of `apps`, together with the comments inside its definition in the source file. With `--force`, an existing app is replaced in its original position.
- `inv rm` removes only that app's entry. Comments placed directly after the removed entry, before the next app, belong to the removed entry and are removed with it.

Indentation is normalized to Aplet's style (two spaces per level, list items indented under their key) on the first edit; later edits do not reformat the file.

## Managers

Manager entries can be empty or define manager-specific fields:

```yaml
apps:
  vscode:
    candidate: code
    managers:
      apt:
        candidate: code
        repo: https://packages.microsoft.com/repos/code
      snap:
        candidate: code
        classic: true
```

An empty manager entry means the app-level `candidate` should be used:

```yaml
managers:
  apt:
```

## Dependencies

Dependencies must reference other apps in the same inventory:

```yaml
apps:
  yay:
    dependencies:
      - git
    installers:
      arch:
        - pacman: git base-devel
        - cmd: |
            git clone https://aur.archlinux.org/yay-bin.git ~/.local/share/yay-bin
            cd ~/.local/share/yay-bin
            makepkg -si
```

See [](custom-installers.md) for the action syntax (`cmd` list vs. script form, `patch_file`, package-manager actions).

Dependencies are installed only when requested with `aplet install --needed`.

## Classification

Use `category` for hierarchy and `tags` for cross-cutting filters. See [](taxonomies.md) for the recommended shared vocabulary.
