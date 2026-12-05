# Configuration

Aplet reads runtime configuration from `aplet.conf` in the platform's user config directory. When the file is missing, it is created from `aplet/resources/aplet.conf`.

| Platform | Config directory |
|---|---|
| Linux | `~/.config/aplet/` (or `$XDG_CONFIG_HOME/aplet/`) |
| macOS | `~/Library/Application Support/aplet/` |
| Windows | `%LOCALAPPDATA%\aplet\aplet\` |

Aplet uses these files:

| File | Default location (Linux) | Written by |
|---|---|---|
| Configuration | `~/.config/aplet/aplet.conf` | You, plus `aplet inv source add` / `aplet inv source rm` |
| User inventory | `~/.config/aplet/inventory.yml` | You, plus `aplet inv add` / `aplet inv rm` / `aplet inv edit` |
| Install state | `~/.local/state/aplet/state.yml` | `aplet install` / `aplet uninstall` |

See [](inventory.md) for how inventories combine and for the install state file on other platforms.

## Inventory Sources

`INVENTORY_SOURCES` lists the inventories Aplet combines with your user inventory, lowest priority first:

```yaml
INVENTORY_SOURCES:
  - name: builtin
    path: builtin            # the inventory bundled with Aplet
  - name: alice
    path: ~/shared/alice.yml
```

- A fresh config registers only `builtin`. A config without the key behaves the same way.
- Each name is unique and uses lowercase letters, digits, `-`, or `_`. `user` is reserved for your user inventory, and the name `builtin` always goes with the path `builtin`.
- When two sources define the same app, the later one wins. Your user inventory is always above every source.
- Manage the list with `aplet inv source add|rm|list`, or reorder entries by editing the file.

## Migrating From Single-Inventory Versions

Earlier versions used one active inventory selected with `DEFAULT_INVENTORY_PATH` and `aplet inv set`. These changes are breaking:

- `DEFAULT_INVENTORY_PATH` is no longer used. When it is present, Aplet warns on every run and ignores it. Keep your inventory by either:
  - moving it to the user inventory path: `mv ~/.local/share/aplet/inventory.yml ~/.config/aplet/inventory.yml`, or
  - registering it as a source: `aplet inv source add mine ~/.local/share/aplet/inventory.yml`.

  Then remove the key from `aplet.conf`. If your old inventory was a copy of the bundled one, also consider `aplet inv source rm builtin` to avoid duplicate-definition warnings, or simply delete the copy.
- `aplet inv set` and the scan of your home directory for inventories are removed; register inventories with `aplet inv source add`.
- `aplet inv new --inherit` is removed, and `aplet inv new` no longer activates the new file.
- On macOS and Windows, `aplet.conf` moved to the platform config directory listed above. Move an existing `~/.config/aplet/aplet.conf` there.
- `aplet install` exits with an error status when an app depends on an app that no inventory defines.

## Preference Order

Aplet resolves installation methods by runtime preference order. The default global order is:

```yaml
PREFERENCE:
- apt
- pacman
- yay
- yum
- dnf
- zypper
- brew
- choco
- scoop
- git
- npm
- pip
- pipx
- flatpak
- snap
- custom_installers
```

Per-app preference can prepend and override the global order:

```yaml
apps:
  my-app:
    candidate: myapp
    preference:
      - apt
      - ubuntu_debian
      - flatpak
      - snap
    managers:
      apt:
      flatpak:
        candidate: org.example.MyApp
      snap:
    installers:
      ubuntu_debian:
        - cmd:
          - 'echo install me'
```

Rules:

- App-level `preference` is prepended to global `PREFERENCE`.
- `custom_installers` expands to all declared custom installers not already explicitly listed.
- Only methods available on the current host are considered.
- If no methods are available, inventory listing shows `<app> (installation unavailable)`.
- `aplet install -f ...` skips already-installed checks and runs the selected install command anyway. This is not guaranteed to be a true reinstall for every manager or custom installer.

## Icons

`aplet inventory list --icons` can prepend icons to apps, categories, and tag labels depending on the selected list view.

Built-in app and keyword icon mappings live in `aplet/resources/icons.yml`.

`aplet.conf` can override those defaults with a nested `ICON_OVERRIDES` section:

```yaml
ICON_OVERRIDES:
  defaults:
    app: "📦"
    category: "📁"
    tag: "🏷️"

  apps:
    firefox: "🦊"
    vscode: ""

  categories:
    development: "🛠️"

  tags:
    recommended: "👍"

  keywords:
    browser: "🌐"
    favorite: "⭐"
```

Notes:

- `apps`, `categories`, and `tags` use exact case-insensitive matches.
- `keywords` are shared fallback heuristics used after exact matches.
- Exact config matches override `aplet/resources/icons.yml` icon mappings.
- Unknown keys under `ICON_OVERRIDES` are ignored.
- Blank strings disable the icon for that specific match level.

Resolution order:

- Apps: config exact app match, built-in exact app match, config keyword match, built-in keyword match, config app default, built-in app default.
- Categories: config exact category match, config keyword match, built-in keyword match, config category default, built-in category default.
- Tags: config exact tag match, config keyword match, built-in keyword match, config tag default, built-in tag default.

When a config match resolves to `""`, Aplet stops there and leaves the label unprefixed instead of falling back to lower-priority matches.
