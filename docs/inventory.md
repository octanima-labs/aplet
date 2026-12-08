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

## Inventory Layers

Aplet combines several inventories into one catalog. From lowest to highest priority:

1. The registered sources, in the order of `INVENTORY_SOURCES` in the config file. By default this is only `builtin`, the inventory bundled with Aplet. See [](configuration.md).
2. Your user inventory, `inventory.yml` next to the config file (`~/.config/aplet/inventory.yml` on Linux). It is always active and always wins.

Every app from every layer is listed and installable by name. Dependencies can name apps from any layer.

When several layers define the same app name, Aplet uses the **whole entry** from the highest-priority layer; no field of a lower entry is merged in. `aplet inv list --details` shows the layer that defines each app (`source`) and the layers it hides (`overrides`).

- An entry in your user inventory overriding a source is intentional: Aplet reports it when you add it and stays quiet afterwards.
- Two sources defining the same app, without a user entry, produce a warning on every run naming the winner and the hidden sources. Define the app in your user inventory, or remove a source, to settle it.

A broken layer does not stop Aplet:

- A missing or unreadable source file, or a file without an `apps` mapping, is skipped with a warning; `aplet inv source list` shows its status.
- An invalid app entry is skipped with a warning naming the layer and the app; the other entries of that layer are kept. `aplet inv add` still rejects invalid entries.
- An app whose dependency no layer defines is listed normally, but `aplet install` of that app fails with an error naming the missing dependency.

## App Fields

Supported top-level app fields include:

- `candidate`: Default package, executable, or manager target. Defaults to the inventory app name.
- `preference`: Per-app install method preference tokens.
- `category`: Hierarchical category path as a YAML list.
- `tags`: Flat labels for search and grouping.
- `dependencies`: Other inventory app names to install first when using `aplet install --needed`.
- `provides`: Package managers this app installs, besides the one named like the app. See [Provided Managers](#provided-managers).
- `managers`: Package-manager target definitions. Each entry may carry its own `post_install`. See [Install Hooks](#install-hooks).
- `installers`: Custom installer scripts.
- `uninstallers`: Custom uninstaller scripts.
- `post_install`: Scripts that run after any successful install method. See [Install Hooks](#install-hooks).
- `probes`: Read-only checks used to detect whether an app is already installed.

Install state is not an inventory field. See [Install State](#install-state).

## Install Hooks

An app can define three kinds of install scripts, each with its own scope:

| Hook | Where | Runs | Use it for |
|---|---|---|---|
| Custom installer | `installers.<platform>` | As the install method itself | Software that no declared manager installs alone: external repositories, keys, builds, bootstrap scripts |
| Manager post-install | `managers.<manager>.post_install.<platform>` | Only after that manager installs the app | Steps tied to one method, such as building a gitnest source archive from `{{install:destination}}` |
| App post-install | `post_install.<platform>` | After any manager or custom installer | Configuration that applies however the app was installed: services, groups, shell setup |

After a manager install, Aplet runs that manager's post-install and then the app post-install. After a custom installer, only the app post-install runs. Steps that belong to one custom installer go at the end of that installer. Within each hook, Aplet runs the first declared platform key that matches the host, and skips the hook when no key matches. Hooks run only when Aplet actually installs the app, not when it is already installed.

If a post-install fails, the remaining post-install is skipped, the app stays recorded as installed, and the command reports an error that names the failed post-install, for example `gitnest/linux`.

```yaml
apps:
  docker:
    managers:
      pacman:
        candidate: docker docker-compose
    installers:
      ubuntu:
        - ...             # repository setup and apt packages
    post_install:         # after pacman on Arch and after the ubuntu installer
      linux:
        - cmd:
          - sudo systemctl enable --now docker.socket
          - sudo usermod -aG docker $(whoami)
  tool:
    managers:
      gitnest:
        candidate: github/OWNER/tool
        asset: .tar.gz
        post_install:     # only after gitnest installs the app
          linux:
            - cmd: make -C {{install:destination}}
```

Prefer a manager entry plus an app post-install over a custom installer that only wraps a manager action and some commands: Aplet then records the manager, so `aplet uninstall` works without a custom uninstaller.

`aplet inv search -d` lists both levels on the `post_install` line, with manager hooks shown as `MANAGER/PLATFORM`.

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
    source: builtin       # layer whose definition was used
    method: apt           # package manager or custom installer used
    package: docker.io    # package-manager installs only
    manager: {}           # manager settings used, package-manager installs only
  mytool:
    installed: true
    source: user
    method: linux
  htop:
    installed: false
```

- A successful `aplet install` records the app as installed, together with the layer and method used. A successful `aplet uninstall` records it as not installed.
- Entries are keyed by app name and apply to whichever layer currently defines that name, so moving a definition between layers keeps its recorded state.
- `aplet uninstall` follows the recorded method: a package-manager install is removed with the recorded package and settings; a custom-installer install runs the uninstaller of the same name only while the same layer still defines the app. Without a recorded method, the uninstall method is selected from the current definition.
- An app recorded as installed that no layer defines is **orphaned**. Orphans appear in every `aplet inv list` view. Orphans installed through a package manager can still be uninstalled; the others are reported and left untouched.
- A recorded value takes precedence over detection. Without one, Aplet falls back to probes, manager queries, and `PATH` lookup. `aplet install -f` still bypasses the installed check.
- The file is machine-written. If it cannot be parsed, Aplet warns, names the file, and continues as if no state were recorded.

## Editing The Inventory

Inventories are human-authored files. Install, uninstall, and other runtime operations never modify them.

`aplet inv add --source <file>` and `aplet inv rm <name>` edit your user inventory, or the file given with `--inventory PATH`, in place. The built-in inventory is read-only. Edits preserve comments, blank lines, `|` block scalars, and entry order:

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

## Provided Managers

An app can install a package manager that other apps use. With `aplet install --needed`, Aplet installs that app first when an app needs a missing manager (see [Manager bootstrap](package-managers.md#manager-bootstrap)).

The app named like a manager provides it, with no extra field: the bundled `gitnest` app provides the `gitnest` manager. An app whose name differs lists the managers in `provides`:

```yaml
apps:
  nodejs:
    provides:
      - npm
    installers:
      macos_linux:
        - cmd: ...
```

`provides` takes names of managers Aplet supports; any other value makes the entry invalid. When an app is named like the manager, it is the provider and `provides` declarations of other apps are ignored. Otherwise the single app that lists the manager is the provider. When several apps list it, none is used, and Aplet warns about the clash on each run: keep `provides` in one app, or name one app like the manager.

## Classification

Use `category` for hierarchy and `tags` for cross-cutting filters. See [](taxonomies.md) for the recommended shared vocabulary.
