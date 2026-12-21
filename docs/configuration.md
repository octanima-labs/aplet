# Configuration

Aplet works without any config file: every setting has a built-in default. Settings combine per key from three places, lowest priority first:

1. **Built-in defaults**, shipped with Aplet.
2. **System config file**, for administrators. Aplet only reads it.
3. **Your config file**, which wins. It only needs the settings you change.

| Platform | Your config file | System config file |
|---|---|---|
| Linux, macOS | `~/.config/aplet/config.yaml` (or `$XDG_CONFIG_HOME/aplet/config.yaml`) | `/etc/xdg/aplet/config.yaml` (each `$XDG_CONFIG_DIRS` entry; the first listed wins) |
| Windows | `%LOCALAPPDATA%\aplet\config.yaml` | `%PROGRAMDATA%\aplet\config.yaml` |

- A setting missing from a file keeps its value from the level below.
- A list, such as `PREFERENCE`, comes whole from the highest file that defines it. `INVENTORY_SOURCES` is the exception: its entries combine by name (see [Inventory Sources](#inventory-sources)).
- A mapping, such as `VERSIONS` or `USER_INVENTORY`, combines per key: your file overrides the system file's entries one by one.
- A malformed system file is skipped with a warning naming it.
- Your config file is created the first time something saves it: `aplet conf`, or a command that changes a setting such as `aplet inv source add`.

Aplet uses these files:

| File | Default location (Linux) | Written by |
|---|---|---|
| Configuration | `~/.config/aplet/config.yaml` | You through `aplet conf`, plus `aplet inv source add` / `aplet inv source rm` |
| User inventory | `~/.config/aplet/inventory.yml`, always next to your config file | You, in any editor (check it with `aplet doctor`), plus `aplet inv add` / `aplet inv rm` |
| Install state | `~/.local/state/aplet/state.yml` | `aplet install` / `aplet uninstall` |
| Diagnostic log | `~/.local/state/aplet/log/aplet.log` | Every command |
| Session logs | `~/.local/state/aplet/log/sessions/` | `aplet install` / `aplet uninstall`, one file per run |

The log directory is the platform's user log directory for `aplet` (`~/Library/Logs/aplet` on macOS, `%LOCALAPPDATA%\aplet\Logs` on Windows); `aplet info` shows it. See [Session logs](cli.md#session-logs).

See [](inventory.md) for how inventories combine and for the install state file on other platforms.

## Editing The Config

`aplet conf` opens your config file in Aplet's built-in terminal editor; no external editor is needed.

- A missing file opens with every built-in default as a commented example. Uncomment a setting, together with its parent section for nested settings, to override it. Accepting the examples unchanged creates a file that changes nothing.
- **F2** or **F3** accepts and saves, **Ctrl+Q** cancels, **F1** lists every key, **F4**/**F5** find and replace.
- Before saving, Aplet checks the text: invalid YAML or a setting Aplet cannot use (an unknown `PREFERENCE` entry, an invalid source name, …) is reported in the editor, and nothing is saved until you fix it or cancel. Accepted text is saved exactly as you wrote it, comments included.
- Cancelling leaves the file as it was and exits with status 130.
- The editor needs an interactive terminal; with redirected input or output, `aplet conf` exits with an error.
- `aplet conf` opens even an invalid file, so it is always the way to repair it. `aplet doctor` reports it as an error. Other commands except `aplet info` stop on an invalid config file, name it, and suggest `aplet conf`.

Commands that change a setting (`aplet inv source add|rm`) write only that setting and keep the rest of your file, comments included.

The checks judge the combined result of all three levels, so a system file holding a value Aplet cannot use makes every edit fail until the administrator fixes it.

## Showing The Effective Configuration

`aplet conf --read-only` prints every setting Aplet uses, its value, and where the value comes from:

```text
INVENTORY_SOURCES.builtin.path     builtin  (default)
INVENTORY_SOURCES.company.path     /srv/aplet/company.yml  (system)
INVENTORY_SOURCES.company.exclude  [steam]  (user)
USER_INVENTORY.exclude             []  (default)
HIDDEN_APPS                        ['tag:games']  (user)
DEFAULT_PACKAGE_MANAGER    flatpak  (system)
PREFERENCE                 [pacman, flatpak]  (user)
ICON_OVERRIDES.apps        {}  (default)
...
```

Nested settings use dotted keys. Each field of each inventory source has its own line, `INVENTORY_SOURCES.<name>.<field>`, in source priority order, with the file that sets that field. Nothing is created or opened.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `INVENTORY_SOURCES` | only `builtin` | Inventories combined with your user inventory; see below. |
| `USER_INVENTORY` | `{exclude: []}` | App patterns your user inventory leaves out; see [Excluding Your Own Apps](#excluding-your-own-apps). |
| `HIDDEN_APPS` | `[]` | App patterns that listings and searches leave out, without changing the catalog; see [Hiding Apps](#hiding-apps). |
| `DEFAULT_PACKAGE_MANAGER` | `null` | Package manager to prefer; `null` detects it. |
| `ELEVATION_TOOL` | `auto` | Tool that runs privileged steps on Linux and macOS: `auto`, `sudo`, or `doas`; see [Elevation](#elevation). |
| `PREFERENCE` | see [Preference Order](#preference-order) | Installation method order. |
| `VERSIONS` | empty | App versions to install when none is requested; see [Version Pins](#version-pins). |
| `ICON_OVERRIDES` | empty sections | Icons for the `ICON` column of `aplet inv list --icons`; see [Icons](#icons). |
| `OUTPUT_LINES` | `10` | Output lines of the running app shown above the install [progress](cli.md#progress) line. |
| `LOG_RETENTION_DAYS` | `30` | Days a [session log](cli.md#session-logs) is kept; older ones are deleted when a new install or uninstall starts. `null` keeps every log. |

The TUI's [Settings](tui.md#settings) edit `INVENTORY_SOURCES`, `USER_INVENTORY`, `HIDDEN_APPS`, `VERSIONS`, `PREFERENCE`, `DEFAULT_PACKAGE_MANAGER`, and `ELEVATION_TOOL`, showing where each value comes from. Use `aplet conf` for the other settings.

## Version Pins

`VERSIONS` pins apps to a version, so every machine that shares the config installs the same versions without typing them:

```yaml
VERSIONS:
  nodejs: '20'        # quote numbers so YAML keeps them as text
  httpie: 3.2.4
```

- The version Aplet installs is, in order: `APP@VERSION` on the command line, the pin, the app's `default_version`, then `latest`.
- A pin follows the same [version rules](inventory.md#versions) as `APP@VERSION`: custom installers install only versions the app declares, and package managers with exact-version support accept any version. When no method can install the pinned version, Aplet installs nothing for that app and says the version comes from `VERSIONS`.
- Pins apply to dependencies installed with `aplet install --needed`, and to apps installed first to provide a missing package manager. Dependencies that are already installed are never switched to their pin.
- A pin counts as a version you asked for: `aplet install APP` on an app installed at another version switches it, with the same confirmation and `--force` rules as `APP@VERSION` (see [Install](cli.md#install)).
- Pins combine per app: your file overrides the system file's pin for the same app, and the pins for other apps still apply.
- A pin for an app that no inventory defines has no effect.
- `aplet inv show APP` marks the pinned version on the `versions` line, and `aplet conf --read-only` shows each pin with its origin, for example `VERSIONS.nodejs  20  (user)`.
- A pin that is not a string version (for example an unquoted number), or a `VERSIONS` value that is not a mapping, makes the config file invalid.

## Inventory Sources

`INVENTORY_SOURCES` lists the inventories Aplet combines with your user inventory, lowest priority first:

```yaml
INVENTORY_SOURCES:
  - name: builtin
    path: builtin            # the inventory bundled with Aplet
  - name: alice
    path: ~/shared/alice.yml
```

- Without the key in any config file, only `builtin` is registered.
- Each name is unique and uses lowercase letters, digits, `-`, or `_`. `user` is reserved for your user inventory, and the name `builtin` always goes with the path `builtin`.
- When two sources define the same app, the later one wins. Your user inventory is always above every source.
- Manage the list with `aplet inv source add|rm|list`, edit entries with `aplet conf`, or use [Settings in the TUI](tui.md#settings), which also previews the apps each filter pattern affects.

Each entry accepts these fields:

| Field | Meaning |
|---|---|
| `name` | Source name; required. |
| `path` | Inventory file, or `builtin`. Required where the source is first declared. |
| `include` | [App patterns](#app-patterns): the source contributes only the apps they match. Omit it to contribute every app. |
| `exclude` | App patterns the source leaves out, even when `include` matches them. |
| `enabled` | `false` registers the source without loading it. Defaults to `true`. |

### Combining Sources Across Files

The entries of the built-in default, the system config file, and your config file combine by `name`:

- An entry keeps the position of the lowest file that declares it. Entries that only your file declares follow, in your file's order.
- Your file may declare an entry the system file (or the built-in default) already declares, with only `name` and the fields you change: `include`, `exclude`, or `enabled`. Each field you set replaces the system value. You may repeat the same `path`; a different `path` makes the config file invalid.
- An administrator's later changes to the system file, such as a new source or a new `exclude`, reach you unless your file sets the same field.
- `aplet inv source add|rm` write only your own entries and keep every field of them; they never copy entries from the system file or the built-in default. Removing a source that the system file or the built-in default declares disables it with `enabled: false` in your file; `aplet inv source add NAME` enables it again.

### App Patterns

`include`, `exclude`, `USER_INVENTORY.exclude`, and `HIDDEN_APPS` hold app patterns:

| Pattern | Matches |
|---|---|
| `NAME` | App names, case-sensitively: `*` matches any run of characters, `?` one character, and `[...]` one character from a set; a pattern without them matches that exact name. |
| `tag:GLOB` | Apps with a tag that matches `GLOB`, with the same rules, for example `tag:games` or `tag:lang-*`. |
| `category:A > B` | Apps whose category path starts with `A > B`, as `aplet inv search -c` does: `category:development` matches `development > editors > terminal`. |

```yaml
INVENTORY_SOURCES:
  - name: builtin
    exclude: ['tag:games', 'category:graphics > 3d', docker]
```

- `tag:` and `category:` patterns match only valid entries; an invalid entry can only be left out with a name pattern.
- Any other text before a `:` (for example `tgas:games`), a prefix with nothing after it, or a category path with an empty or non-lowercase segment makes the config file invalid.

### Filters

- Filters apply to their source before layers are resolved. When the highest-priority definition of an app is excluded, the next definition that is not excluded is used, and no duplicate-definition warning is shown.
- An app that every layer excludes is absent from listings and searches, cannot be installed, does not satisfy dependencies, and does not provide a package manager. An install that depends on it fails, naming the layers that exclude it.
- An installed app whose definitions are all excluded is listed as orphaned, marked as excluded. `aplet uninstall` still uses the excluded definition of the layer it was installed from, custom uninstallers included.
- An empty `include` list is invalid; use `exclude: ['*']` to leave out every app, or remove the source.
- `aplet inv source list` and `aplet conf` (after you accept changes) warn about patterns that match no app of a loaded source, so typos show up. Other commands stay quiet about them.

### Excluding Your Own Apps

`USER_INVENTORY.exclude` holds [app patterns](#app-patterns) that your user inventory leaves out of the catalog while keeping their definitions in the file. The user inventory accepts no `include`.

```yaml
USER_INVENTORY:
  exclude: [mytool, docker]   # docker: try the definition of a source instead of my override
```

### Hiding Apps

`HIDDEN_APPS` holds [app patterns](#app-patterns) for apps you never want to see. It only changes what you see:

```yaml
HIDDEN_APPS: [docker, 'tag:games']
```

- `aplet inv list` and `aplet inv search` leave hidden apps out. When installed apps are hidden, `aplet inv list` ends with a note such as `[i] 2 installed apps are hidden (run 'aplet inv list --hidden')`.
- `aplet inv list --hidden` lists only hidden apps, with the pattern that hides each one, and `aplet inv show NAME` adds a `hidden` line.
- Hidden apps stay in the catalog: they install by name, satisfy dependencies, provide package managers, and keep receiving changes from their inventory, because no entry of your user inventory is involved.
- Patterns match the definition in use: hiding `tag:beta` does not hide an app whose active definition (for example your override) has no `beta` tag.
- Manage the list with `aplet inv hide PATTERN...` and `aplet inv unhide PATTERN...` (see [CLI](cli.md#hiding-apps)).
- `HIDDEN_APPS` is a personal setting: like other lists, your file's list replaces the system file's whole list. `aplet inv hide` starts from the list in effect, so the administrator's patterns are kept in your file, but later changes to the system list no longer reach you.
- `aplet doctor` and `aplet conf` (after you accept changes) warn about hidden patterns that match no app.

Excluding and hiding differ:

| | Exclude (`INVENTORY_SOURCES[].exclude`, `USER_INVENTORY.exclude`) | Hide (`HIDDEN_APPS`) |
|---|---|---|
| Purpose | Curate which definitions exist | Choose what you see |
| Catalog | The definition is left out; a lower layer's definition shows through | Unchanged |
| `aplet install NAME`, dependencies, managers | Only through another definition | Work as usual |

### Example: A Shared Family Setup

The administrator registers a family inventory and an optional games inventory in the system config file:

```yaml
# /etc/xdg/aplet/config.yaml
INVENTORY_SOURCES:
  - name: family
    path: /srv/aplet/family.yml
    exclude: [steam]
  - name: games
    path: /srv/aplet/games.yml
    enabled: false
```

One user takes only some family apps, skips two built-in apps, enables the games, and adds their own source:

```yaml
# ~/.config/aplet/config.yaml
INVENTORY_SOURCES:
  - name: builtin
    exclude: [docker, 'vscode*']
  - name: family
    include: [neovim, 'python-*']
  - name: games
    enabled: true             # what `aplet inv source add games` writes
  - name: alice
    path: ~/shared/alice.yml
```

The sources are `builtin`, `family`, `games`, and `alice`, in that order. `family` contributes `neovim` and the `python-*` apps; the system's `exclude: [steam]` still applies, because the user's entry does not set `exclude`.

## Migrating To Combined Source Lists

`INVENTORY_SOURCES` used to come whole from the highest file that defined it. These changes are breaking:

- Source lists now combine by name across the built-in default, the system config file, and your config file. A copy of the system list in your file is accepted, since repeating the same `path` is allowed, and its entries keep the system positions. A system or default source that you had removed by leaving it out of your list is back; run `aplet inv source rm NAME` to disable it.
- `aplet inv source rm` of a source that the system config file or the built-in default declares, such as `builtin`, now writes `enabled: false` to your config file instead of removing the entry.
- `aplet inv source add|rm` write only your own entries; your file no longer receives copies of the system or default entries.
- Older Aplet versions reject config files with `include`, `exclude`, `enabled`, entries without `path`, or `USER_INVENTORY`. After downgrading, clean them up with `aplet conf`.

## Migrating To `config.yaml`

This release replaces Aplet's own config handling. These changes are breaking:

- The config file is now `config.yaml`. `aplet.conf` is no longer read; copy the settings you changed into `config.yaml` with `aplet conf`.
- On macOS, the config file and the user inventory now live in `~/.config/aplet/`; on Windows, in `%LOCALAPPDATA%\aplet\`. Files in the previous locations are not read.
- Aplet no longer creates a config file on first run. A file copied from the old template sets every setting explicitly, so later changes to Aplet's defaults do not reach it; keep only the settings you changed.
- `aplet conf` uses the built-in terminal editor instead of `$EDITOR`.
- `aplet conf --read-only` shows the effective settings with their origin instead of printing the file.

## Migrating From Single-Inventory Versions

Earlier versions used one active inventory selected with `DEFAULT_INVENTORY_PATH` and `aplet inv set`. These changes are breaking:

- `DEFAULT_INVENTORY_PATH` is no longer used. When it is present, Aplet warns on every run and ignores it. Keep your inventory by either:
  - moving it to the user inventory path: `mv ~/.local/share/aplet/inventory.yml ~/.config/aplet/inventory.yml`, or
  - registering it as a source: `aplet inv source add mine ~/.local/share/aplet/inventory.yml`.

  Then remove the key from your config file. If your old inventory was a copy of the bundled one, also consider `aplet inv source rm builtin` to avoid duplicate-definition warnings, or simply delete the copy.
- `aplet inv set` and the scan of your home directory for inventories are removed; register inventories with `aplet inv source add`.
- `aplet inv new --inherit` is removed, and `aplet inv new` no longer activates the new file.
- `aplet install` exits with an error status when an app depends on an app that no inventory defines.

## Migrating From The Git Manager

The `git` manager was replaced by the [`gitnest` manager](package-managers.md#gitnest), and Aplet no longer clones repositories:

- `DEFAULT_REPO_DIR` is no longer used. When it is present, Aplet warns on every run and ignores it; remove it with `aplet conf`.
- A `git` entry in `PREFERENCE` makes the config file invalid; replace it with `gitnest`.
- Inventory entries that declare `managers: git:` are skipped with an error; see [Migrating from `git`](package-managers.md#migrating-from-git).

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
- apk
- brew
- choco
- scoop
- winget
- gitnest
- npm
- pip
- pipx
- cargo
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
- If no methods are available, `aplet inv list` shows `none` in the `METHOD` column.
- `aplet install -f ...` skips already-installed checks and runs the selected install command anyway. This is not guaranteed to be a true reinstall for every manager or custom installer.

## Elevation

Some steps need administrator rights: package managers such as apt, pacman, or apk, flatpak's system-wide changes, a `patch_file` on a file you cannot write, and script commands written with `sudo`. On Linux and macOS, Aplet runs them through one elevation tool, chosen by `ELEVATION_TOOL`:

| Value | Tool |
|---|---|
| `auto` (default) | `sudo` when it is installed, otherwise `doas`, otherwise none. |
| `sudo` | `sudo`. |
| `doas` | `doas` (OpenDoas on Alpine and most Linux distributions). |

When the chosen tool is not installed, Aplet warns, names the tool it uses instead, and elevates as `auto` would; [`aplet doctor`](cli.md#doctor) reports it too. As root, Aplet runs privileged steps directly, and on Windows the setting has no effect. [`aplet info`](cli.md#info) shows the tool in use.

```yaml
ELEVATION_TOOL: doas
```

### Asking Once

When an install or uninstall needs administrator rights, Aplet asks for your password once, right after you confirm the plan, and keeps it valid until the run ends, so no prompt interrupts the run's display. This applies to a regular user with an interactive terminal; as root, without a terminal (CI needs passwordless elevation), or without `sudo` or `doas`, nothing is asked in advance.

With `doas`, the password is remembered only by a `persist` rule. Right after the password, Aplet checks that doas would not ask again; when it would, Aplet installs nothing and the run fails with a reason naming the rule to add. On Alpine, allow the `wheel` group in `/etc/doas.conf` or in a file of `/etc/doas.d/`, and add your user to `wheel`:

```text
permit persist :wheel
```

A `nopass` rule (`permit nopass :wheel`) also works: then nothing is asked. doas remembers the password for 5 minutes, and Aplet renews it while the run goes on.

### `sudo` In Scripts

Inventory scripts keep writing `sudo` (custom installers, uninstallers, and post-install hooks). During a run on a host where Aplet elevates through `doas`, or where Aplet runs as root and `sudo` is not installed, a private `sudo` comes first on `PATH` for the run's script steps and the programs they start, such as upstream install scripts:

- With `doas`, the command runs through `doas`, without asking for the password again, also inside compound commands and upstream scripts. A private `doas` does the same for scripts that call `doas` directly. doas remembers a password only for the program that asked for it, so Aplet starts these `doas` commands itself on the scripts' behalf, with their input and output.
- As root without `sudo`, the command runs directly; `-u USER` with another user runs it as that user through `su`.

| `sudo` option | Behavior |
|---|---|
| `-u USER` | Runs the command as `USER`. |
| `-s` | Runs a shell, or the command through `sh -c`. |
| `-v` | Checks the credential, running nothing. |
| `-n`, `-E`, `--preserve-env`, `-H`, `-k`, `--` | Accepted, with no further effect. |
| anything else | The step fails with a message naming the option, such as `aplet: sudo option -i is not supported with doas`. |

Outside install and uninstall runs, and on hosts where Aplet elevates through `sudo`, `sudo` is the host's own. A script step that calls `doas` directly also counts as a step that needs administrator rights.

## Icons

`aplet inventory list --icons` and `aplet inventory search --icons` add an `ICON` column with each app's icon, and the [TUI](tui.md) shows it before each app's name. Categories and tags have no icon of their own: they lend theirs to the apps that have none.

Built-in icons live in `aplet/resources/icons.yml`, grouped by icon. Each group gives its `icon` to every word in `targets`; the group name is only a label:

```yaml
snake:
  icon: "🐍"
  targets: [python, pycharm, py, pip, pipx]
```

A word can be an app name or any keyword, and is listed in one group only. Words are written in singular unless they are naturally plural (`settings`, `analytics`). Every built-in icon is a single emoji two terminal cells wide, so the table stays aligned. Aplet removes the emoji variation selector (U+FE0F) from icons before showing them, because terminals disagree on its width; an icon such as `⚙️` then shows in its text style. Prefer emoji that are wide without it, such as `🔧` instead of `🛠️`.

Your config file can override those defaults with a nested `ICON_OVERRIDES` section:

```yaml
ICON_OVERRIDES:
  defaults:
    app: "📦"

  apps:
    firefox: "🦊"
    vscode: ""

  categories:
    development: "🔧"

  tags:
    recommended: "👍"

  keywords:
    browser: "🌐"
    favorite: "⭐"
```

Notes:

- `apps`, `categories`, and `tags` use exact case-insensitive matches.
- `keywords` are laid over the built-in words: a config keyword wins over the built-in icon of the same word, including a built-in app name.
- A keyword matches a whole value or a word inside it (`obs` matches `obs-studio`), as written or as a plural: `passwords` matches `password`, `utilities` matches `utility`. The word as written is tried first, so `redis` keeps its own icon.
- Unknown keys under `ICON_OVERRIDES` are ignored.
- A blank string means "no icon" at its level and ends the lookup.

Resolution order, where the first level with a match decides:

1. The app: an exact `apps` match on its name or candidate, then keywords on them.
2. Its category, one segment at a time from the most specific to the broadest: an exact `categories` match, then keywords. An app in `development > python > runtimes` tries `runtimes`, then `python`, then `development`.
3. Its tags: an exact `tags` match, then keywords.
4. The `app` default of your config file, then the built-in default (`📦`).

When a config match resolves to `""`, Aplet stops there and shows the app without an icon instead of falling back to lower levels. `defaults` accepts only `app`; other keys are ignored.
