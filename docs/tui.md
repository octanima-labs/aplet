# Terminal UI

Run `aplet` without a command in an interactive terminal to open the terminal UI (TUI):

```bash
aplet
aplet -v      # run output also shows read-only checks
aplet -q      # run output shows only progress and the summary
```

The TUI shows the whole catalog, every app of every inventory layer, and runs installs, uninstalls, and version switches through the same plans, confirmations, outcomes, and [session logs](cli.md#session-logs) as `aplet install` and `aplet uninstall`.

Without an interactive terminal, for example when output goes to a pipe, `aplet` without a command still prints the usage error and exits with status 2. When the config file is invalid, Aplet reports it as other commands do and exits with status 1 without opening the TUI; fix the file with `aplet conf`.

## Layout

```text
| Catalog        ⇄  ⚠ 2 | 🔧 neovim      [Switch version] [Uninstall] [Hide] |
+-----------------------+---------------------------------------------------+
| [⌕ Search        ] [≡] | description  Vim-based text editor.               |
| 36 apps · 1 selected  | installed    yes                                  |
| ▼ development         | method       pacman                               |
|   ▼ editors           | versions     latest (default)                     |
|     ● neovim     ↺ ✕  | ...                                               |
|     ○ helix      ↓    |                                                   |
```

- The navigation column, on the left, lists the catalog with the search box, the filter button `≡`, the view switch `⇄`, and a badge with the problems found while loading.
- The main panel, on the right, shows the highlighted app as `aplet inv show` does, with buttons for its actions.
- The terminal must be at least 80 columns by 24 rows; in a smaller one, the TUI asks you to enlarge it.
- When the terminal's encoding cannot show symbols, every control uses plain text instead (for example `i` for install and `x` for uninstall).

## Catalog

Each row shows whether the app is selected, its state, its icon, its name, and the actions that apply to it. Click an action symbol, use the detail panel's buttons, or use the shortcuts.

| Marker | State |
|---|---|
| `●` | Installed |
| `○` | Not installed |
| `◌` | Orphaned: recorded as installed, but no inventory defines it |
| `◐` | Hidden by `HIDDEN_APPS` (shown only with the hidden filter) |
| `…` | Still being detected |

| Action | Shown when |
|---|---|
| `↓` install | The app is not installed and a method is usable on this host |
| `↺` switch version | The app is installed and another version can be installed |
| `✕` uninstall | The app is installed, or is an orphan Aplet can uninstall |

The TUI opens as soon as the inventories are loaded and detects which apps are installed in the background; rows show `…` until their state is known, and their actions appear then.

### Views

- **Tree**: apps grouped by category path, in groups you can collapse. Apps without a category go to `Uncategorized`, orphans to `Orphaned`.
- **List**: every app in one list, by name.

`⇄` or `v` switches views and keeps the search, the filters, and the selection.

### Search and filters

The search box matches approximately: the typed characters must appear in order, not necessarily together, in an app's name, description, categories, or tags. `lzgt` finds `lazygit`. Names rank above tags and categories, and those above descriptions; in the tree view only the groups with matches are shown, expanded.

The filter dialog (`≡` or `f`) narrows the catalog by category (a category matches its subcategories too), tag, inventory (the layer whose definition is in use), method (the method Aplet would use), and state (installed, not installed, orphaned, hidden). Values of the same kind are alternatives; different kinds must all match. Choosing the hidden state shows the hidden apps, each with the pattern that hides it.

### Selecting and hiding

`space` selects or deselects the highlighted app; `escape` clears the selection. Install, uninstall, and hide act on the selection when it is not empty, otherwise on the highlighted app.

`h` hides the app, adding its name to `HIDDEN_APPS` as [`aplet inv hide`](cli.md#hiding-apps) does. On a hidden app it unhides it; when another pattern hides it, such as `tag:games`, the TUI names that pattern and changes nothing.

## Runs

Install (`i`) and uninstall (`u`) open the plan dialog. One run does one action: install acts on the targets that are not installed, uninstall on those that are installed and on orphans; the others are listed as skipped, with their reason.

The plan dialog shows each app with its role, method, and version, as the [plan confirmation](cli.md#plan-and-confirmation) of the CLI does, and these options:

| Option | Equivalent | Default |
|---|---|---|
| Install missing dependencies | `aplet install --needed` | on |
| Force | `aplet install --force` | off |
| Method (one app only) | the method to install with | the one Aplet would choose |
| Also remove the repository | `aplet uninstall --remove-repo` | off |

Changing an option plans the run again. Closing the dialog changes nothing and writes no session log. `Confirm` starts the run.

While the run goes on, the TUI shows the app that is running, its commands and output, and each finished app with its outcome and duration; nothing else can be done until the run ends. `Cancel` or `ctrl+c` stops the run as Ctrl+C stops `aplet install`. The run ends with the summary and the path of its session log; `Close` or `escape` returns to the catalog, which shows the new state of the apps.

When the run needs administrator rights, the TUI steps aside: the terminal shows sudo's password prompt once, and the TUI comes back for the rest of the run.

### Switching versions

`s` (or `↺`) on an installed app opens the version picker. It lists `latest` and the declared versions that a usable method can install, each with the value its method receives, the method, and the direction compared with the installed version; the installed, default, and pinned versions are marked. A value computed by a [resolver](custom-installers.md#version-resolvers) shows as "resolved at install", and the plan shows its direction. When a usable package manager accepts any version, you can also type one.

The [switching rules](cli.md#switching-versions) apply: an upgrade continues to the plan, a downgrade or a switch whose direction is unknown needs Force, and the installed version is nothing to do without Force.

When `VERSIONS` pins the app to another version, a later plain install would move it back to the pin, so the picker offers to pin the chosen version too. The pin is written to your config file only when the switch succeeds.

## Problems and refreshing

The problems that other commands print while loading appear behind the `⚠` badge instead (`p`), each with its location and hint: skipped system config files, obsolete settings, missing or invalid inventory files, invalid entries with their `file:line`, apps that several sources define, and an unreadable state file. Warnings that appear while the TUI is open show as notifications.

`F5` loads the configuration and the inventories again and detects the installed apps again, keeping the view, the search, the filters, and the selection. Use it after changing your setup outside the TUI.

Before the TUI writes your config file (hiding an app, pinning a version), it checks whether the file changed since it was loaded; when it did, it asks whether to reload the file, which discards the change, or to overwrite it.

## Shortcuts

`F1` shows the shortcuts of the current screen.

| Key | Action |
|---|---|
| `/` | Search |
| `f` | Filters |
| `ctrl+x` | Clear the filters |
| `v` | Tree or list view |
| `enter` | Expand or collapse a group |
| `space` | Select or deselect |
| `escape` | Clear the selection; close a dialog |
| `i` | Install |
| `u` | Uninstall |
| `s` | Switch version |
| `h` | Hide or unhide |
| `p` | Problems found while loading |
| `F5` | Refresh |
| `F1` | Shortcuts |
| `q`, `ctrl+q` | Quit (not during a run) |
| `ctrl+c` | Cancel the run |
