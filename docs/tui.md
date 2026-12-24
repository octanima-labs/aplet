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
 APLET       ⇄  ⚠ 2  +  ⚙   🔧 neovim ↗ neovim.io     [✎ Edit] [✕ Uninstall] [◐ Hide]
 [⌕ Search          ] [≡ 1]
╭─ Apps · 12/36 ───────────╮  development › editors      cli   tui   editor
│ ▼ development            │
│   ▼ editors              │  Hyperextensible Vim-based text editor.
│     ● neovim             │
│    ✔○ helix              │  Status                     Manifest
│ ▶ internet               │  ────────────────────────   ──────────────────────────
│                          │  installed  yes             versions  latest
│                          │  managed    yes: pacman     managers  apt, pacman
╰───────────── 1 selected ─╯  ...                        ...
```

- The navigation column, on the left, shows the logo, the view switch `⇄`, a badge with the problems found while loading, the search box, and the filter button `≡` with the number of active filter values. Below them, the catalog panel counts the apps in its title (`12/36` while a search or filters leave out some) and shows the selection, and `… detecting` while detection runs, in its bottom border. Its border lights up while it has the focus.
- The main panel, on the right, shows the highlighted app under a bar with its name, its homepage, `✎ Edit`, and the buttons of its actions (`↓ Install`, `⇅ Switch version`, `✕ Uninstall`, `◐ Hide`); see [App details](#app-details). When the panel is narrow, Edit shows only `✎` and the other buttons only their text.
- The terminal must be at least 80 columns by 24 rows; in a smaller one, the TUI asks you to enlarge it.
- When the terminal's encoding cannot show symbols, every control uses plain text instead (for example `+ Install` and `x Uninstall`).

## Catalog

Each row shows whether the app is selected (`✔`), its state, its icon, and its name. Installed apps have a green marker, hidden apps a yellow one, and orphans a red one, in the colors of the theme. The name takes the rest of the row; a name too long for it is shortened in the middle, keeping its start and end (`understa…nything`), and the detail panel shows it whole.

| Marker | State |
|---|---|
| `●` | Installed |
| `○` | Not installed |
| `◌` | Orphaned: recorded as installed, but no inventory defines it |
| `◐` | Hidden by `HIDDEN_APPS` (shown only with the hidden filter) |
| `…` | Still being detected |

The detail panel's buttons and the shortcuts act on the highlighted app; Install and Uninstall act on the selected apps when there are any:

| Action | Key | Offered when |
|---|---|---|
| `↓ Install` | `i` | The app is not installed and a method is usable on this host |
| `⇅ Switch version` | `s` | The app is installed and another version can be installed |
| `✕ Uninstall` | `u` | The app is installed, or is an orphan Aplet can uninstall |
| `✎ Edit` | `e` | Any app an inventory defines (see [Editing apps](#editing-apps)) |

A `Δ` after the name marks an [override whose upstream definition changed](#reviewing-overrides).

The TUI opens as soon as the inventories are loaded and detects which apps are installed in the background; rows show `…` until their state is known, and the detail panel offers the app's actions then.

### App details

The main panel shows the same fields as `aplet inv show`, arranged for reading:

- The bar shows the homepage next to the app's name, without `https://`; a homepage too long for the bar ends in `…`. Hover over it to see the whole address, and click it to open it in the browser.
- First the category path and the tags, side by side, then the description.
- Then one section per kind of field:
  - **Status**: `installed`; `managed` for an installed app (whether Aplet installed it, see [Showing apps](cli.md#showing-apps)); `installed_versions` (the [versions found on this host](cli.md#installed-versions)); and `hidden`.
  - **Install methods**, or **Uninstall methods** for an installed app: `available` and `unavailable`, the methods of `aplet inv show`'s `methods` and `unavailable` lines, with the method Aplet would use now in brackets (`apt, [flatpak]`). Custom installers show as `x:NAME`, and managers Aplet installs first as `+NAME`; hover over the section to see what each marked method means and, for `+NAME`, which app Aplet installs first.
  - **Manifest**: `versions`, `managers` (`+NAME` for those Aplet installs first, explained on hover), `installers`, `uninstallers`, `post_install`, `probes`, `preference`, and `commands`.
  - **Relations**: `dependencies` and `provides`.
  - **Origin**: `inventory`, the inventory that defines the app, marked `(rw)` when you can edit it, with **Rename** and **Remove** links, or `(ro)` when it is read-only; and `upstream`, the [override review](#reviewing-overrides). Hover over the section to see why each read-only inventory is read-only.
  - **Other**: any field no other section shows.

The installed versions of an installed app are found in the background the first time you highlight it, so browsing never waits for them; until then the line reads `detecting`. Fields without a value and sections without fields are left out. On a wide panel the category path and the tags, and the sections, take two columns. On a narrow one they stack, and the bar shortens its buttons to `✎` and `Switch`. Until an app is highlighted, the panel shows a sleeping cat and the keys to get started.

### Views

- **Tree**: apps grouped by category path, in groups you can collapse. Groups show only their name; each app keeps its [icon](configuration.md#icons). Apps without a category go to `Uncategorized`, orphans to `Orphaned`.
- **List**: every app in one list, by name.

`⇄` or `v` switches views and keeps the search, the filters, and the selection.

### Search and filters

The search box matches approximately: the typed characters must appear in order, not necessarily together, in an app's name, description, categories, or tags. `lzgt` finds `lazygit`. Names rank above tags and categories, and those above descriptions; in the tree view only the groups with matches are shown, expanded.

The filter dialog (`≡` or `f`) narrows the catalog by category (shown as a tree; a category matches its subcategories too), tag, inventory (the layer whose definition is in use), method (the method Aplet would use), and state (installed, not installed, orphaned, hidden, upstream changed). Values of the same kind are alternatives; different kinds must all match. Choosing the hidden state shows the hidden apps, each with the pattern that hides it.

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

Uninstalling an app that provides a package manager also plans, before it, the apps installed through that manager, marked `[dependent]`, and the dialog shows the same warning as the [CLI](cli.md#uninstalling-a-provider). In that case `Cancel` has the focus, so Enter closes the dialog without uninstalling anything.

While the run goes on, the TUI shows the app that is running, its commands and output, and each finished app with its outcome and duration; nothing else can be done until the run ends. `Cancel` or `ctrl+c` stops the run as Ctrl+C stops `aplet install`. The run ends with the summary and the path of its session log; `Close` or `escape` returns to the catalog, which shows the new state of the apps.

When the run needs administrator rights, the TUI steps aside: the terminal shows sudo's password prompt once, and the TUI comes back for the rest of the run.

### Switching versions

`s` (or **Switch version**) on an installed app opens the version picker. It lists `latest` and the declared versions that a usable method can install, each with the value its method receives, the method, and the direction compared with the installed version; the installed, default, and pinned versions are marked. A value computed by a [resolver](custom-installers.md#version-resolvers) shows as "resolved at install", and the plan shows its direction. When a usable package manager accepts any version, you can also type one.

The [switching rules](cli.md#switching-versions) apply: an upgrade continues to the plan, a downgrade or a switch whose direction is unknown needs Force, and the installed version is nothing to do without Force.

When `VERSIONS` pins the app to another version, a later plain install would move it back to the pin, so the picker offers to pin the chosen version too. The pin is written to your config file only when the switch succeeds.

## Editing apps

The TUI edits your inventories without writing YAML by hand, and checks every change as you type with the rules `aplet doctor --inventory` applies.

### Which inventories you can edit

You can edit your user inventory, even before its file exists, and the sources that only your config file registers, when Aplet can write their file. The built-in inventory, the sources of the system config file, and files you cannot write are read-only. The **Origin** section of each app's details names the inventory that defines it, marked `(rw)` when you can edit it and `(ro)` otherwise (hover over the section for the reason). Editing an app of a read-only inventory saves a copy to your user inventory (see [Editing an app](#editing-an-app)). In Settings, the details of each inventory say the same.

### Editing an app

`e` or `✎ Edit` opens the editor on the highlighted app.

- For an app of an editable inventory, the editor changes its entry in place.
- For an app of a read-only inventory, the editor works on a copy of the whole definition, comments included. Saving adds the copy to your user inventory, where it [overrides](inventory.md#inventory-layers) the original, and the original file is unchanged. When `USER_INVENTORY.exclude` leaves the app out of your user inventory, the editor says so: the copy is used only after you remove that pattern. If your user inventory already defines the app but excludes it (while you [try upstream](#reviewing-overrides)), the editor opens your entry instead.

```text
| ＜ Edit tmux ●    | General ⓘ                                        |
|   → user inventory| What the app is and how Aplet finds it...        |
|                   | Example                                          |
|                   |   description: Microsoft's extensible code editor|
|                   | Docs: https://octanima-labs.github.io/aplet/...  |
+-------------------+--------------------------------------------------+
| General           | Description                                      |
| Versions          | [Terminal multiplexer                          ] |
| Managers          | Homepage                 Candidate               |
| Installers        | [example.com           ] [                     ] |
| Uninstallers      | must be an absolute ...                          |
| Post-install      | Category                 Tags                    |
| Probes            | [                      ] [cli, terminal        ] |
| Other             | ...                                              |
| [Save] [Discard]  |                                                  |
```

The navigation column shows the inventory that saving writes to (also in the tooltip of `Save`), `●` while there are unsaved changes, and the sections in a panel like the catalog's; `ctrl+up` and `ctrl+down` move between them. Above each section, a header explains it with a real example and a link to its documentation; `ⓘ` or `f2` hides or shows it, and the choice holds for the session:

- **General**: the description (up to three lines), homepage, candidate, category, tags, dependencies, provided managers, commands, method preference, and the [version command](inventory.md#app-fields) with its optional pattern (an invalid pattern is highlighted on the pattern field). Lists are comma-separated. Each empty field shows an example value, and the field that has the focus explains what it holds. On a narrow terminal the fields stack in one column.
- **Versions**: one row per version name with its optional value, and the default version. A value such as `{resolve: {github: OWNER/REPO}}` uses a [resolver](custom-installers.md#version-resolvers).
- **Managers**, **Installers**, **Uninstallers**, **Post-install**, and **Probes**: the field as YAML, with syntax highlighting, starting with its key (`managers:`). Comments are kept as you write them.
- **Other**: keys the editor has no field for. They are kept.

Warnings about the entry, such as editing a copy or overriding another inventory's app, appear above the section. An invalid field shows its error below it, a YAML section shows the error with its line, and `⚠` marks each section that holds an error. `Save` (`ctrl+s`) is available when there are changes and nothing is invalid; it also refuses a dependency that no inventory defines. `Discard` (`ctrl+r`) drops the changes.

Saving writes only that entry. Every other line of the file stays as it was, and the fields you did not change keep their text and comments. When the entry changed in the file since the editor opened it, the TUI asks whether to reload it, which drops your changes, or to overwrite it; changes to other entries are kept either way. After saving, the catalog loads the inventories again and highlights the app. Leaving the editor (`escape`), quitting, or refreshing with unsaved changes asks whether to save, discard, or stay.

### Creating an app

`n`, `+`, or the `+` button opens the editor on a new app; in Settings, `New app` (`n`) does the same for the highlighted inventory. Choose the inventory (your user inventory by default) and a name. An app with only a name is valid, but it has no install method until you add one.

When another inventory defines the same name, the editor warns before you save: the new app would override that definition, and you can edit a copy of it instead; or, when that inventory has a higher priority, its definition would hide the new app.

### Removing and renaming

`delete` (the **Remove** link of the app's details) removes the highlighted app from its editable inventory after a confirmation; the rest of the file is unchanged. When your entry was hiding a definition from another inventory, the TUI tells you that definition is now active. When the app is installed with a custom installer that only that entry provides, the confirmation explains that Aplet could no longer uninstall it and suggests uninstalling it first; the default answer is Cancel.

`r` (the **Rename** link) asks for the new name and previews every place that names the app, marking each as updated or not:

- Updated: the entry, keeping its position and comments; the install record; your config file's `VERSIONS`, `ICON_OVERRIDES.apps`, `HIDDEN_APPS`, `USER_INVENTORY.exclude`, and the include and exclude patterns of the sources, when they name the app exactly; and the dependencies on the app in every inventory you can edit.
- Not updated, with the reason: values of the system config file, dependencies in read-only inventories, and `tag:`, `category:`, or glob patterns whose match changes with the new name.

Rename refuses an installed app (uninstall it, rename it, and install it again), an app that another inventory also defines (remove your entry or create a new app instead), and a name that an inventory already uses. In a shared inventory, the preview reminds you that other people's configurations may still use the old name. If writing one of the files fails, the files already written are restored.

### Reviewing overrides

The details of an app of your user inventory that hides definitions from other inventories (an [override](inventory.md#reviewing-an-override)) list each hidden inventory on the `upstream` line of **Origin**, with its status, `changed` or `unchanged`, and offer:

- **Compare** (`o`): your definition and the upstream one side by side, with the differing lines marked. Comments, formatting, and key order never count as differences. When several inventories are hidden, choose which one to compare with.
- **Mark reviewed**: like `aplet inv overrides --reviewed NAME`; the `Δ` marker goes away.
- **Try upstream**: adds the app to `USER_INVENTORY.exclude`, so the upstream definition becomes active while your entry stays in your file. The app's details then offer **Use mine again**, which removes that name from `USER_INVENTORY.exclude`. Installed apps are left as they are.
- **Revert**: removes your entry, so the upstream definition becomes active again, with the confirmation of Remove.

## Settings

`⚙` in the catalog, or `,`, opens Settings. The navigation column lists the sections and the main panel shows the selected one; `＜` or `escape` returns to the catalog as you left it.

```text
 ＜ Settings ●            Inventories ⓘ
╭─ Sections ─────────╮   The inventories Aplet combines, highest priority first…
│ Inventories      ● │   Docs: https://octanima-labs.github.io/aplet/configuration.html#…
│ Hidden apps        │  ───────────────────────────────────────────────────────────
│ Version pins       │   + Register  ▲  ▼
│ Preference         │  ╭─ Inventories · 4 ─────────────────────────────────────╮
│ Doctor             │  │ ● user      user                                       │
│ System info        │  │ ● alice     user    new                                │
│ Session logs       │  │ ● company   system                                     │
╰────────────────────╯  │ ○ builtin   default                                    │
                        ╰────────────────────────── highest priority first ─────╯
                          Include…  Exclude…  Enable  Unregister  New app
                          Source                       Filters
                          ─────────────────────────    ──────────────────────────
 [Save]  [Discard]        path    ~/shared/alice.yml   exclude  tag:games  user ●
```

Above each section, a header explains what it configures, with an example of the config file keys and a link to their documentation. `ⓘ` or `f2` hides or shows it; the choice holds for the session and is shared with the [app editor](#editing-an-app). Lists sit in bordered panels that count their rows in the title, and the origin of each value (`user`, `system`, or `default`) is a colored tag.

### Saving and discarding

Every change in Settings stays pending until you save it. A `●` marks the sections with pending changes, the values that change, and the Settings title.

- `Save` (`ctrl+s`) writes all the pending changes at once. Only the settings that changed are written; every other setting, comment, and blank line of your config file stays. It is available only when every field is valid.
- `Discard` (`ctrl+r`) drops all the pending changes.

Leaving Settings, quitting, or refreshing (`F5`) with pending changes asks whether to save all, discard all, or stay. As elsewhere in the TUI, saving first checks whether the config file changed since it was loaded. After a save, the TUI loads the configuration and the inventories again, so the catalog shows the result.

### Inventories

The section lists the [inventory layers](configuration.md#inventory-sources), highest priority first:

1. `user`, your user inventory, always first.
2. Your own sources, the ones only your config file declares.
3. The sources of the system config file and the built-in default, in fixed positions.

Each row shows the layer's status marker (`●` loaded, `○` disabled, `⚠` missing, `✗` unreadable), its name, and where it is declared. The details of the highlighted layer come in sections:

- **Source**: its path, where it is declared, its status with the reason, and whether you can create apps in it.
- **Filters**: its include and exclude patterns, each with where its value comes from.
- **Apps**: how many apps it defines, how many its filters leave out, and how many higher layers override.
- **Invalid entries**: its entries that fail to load, with their `file:line`.

| Key | Action |
|---|---|
| `a`, `+`, `+ Register` | Register a source: a name and the path of an inventory file. When the file does not exist, an empty inventory is created there when you save. |
| `shift+up`, `shift+down`, `▲`, `▼` | Move one of your own sources up or down. Other sources keep their positions. |
| `space` | Enable or disable a source of the system config file or the built-in default. A disabled source stays listed so you can enable it again. |
| `x` | Unregister one of your own sources, after a confirmation. Its file and your installed apps stay untouched. |
| `i`, `e` | Edit the include or exclude patterns. For `user`, `e` edits `USER_INVENTORY.exclude`. |
| `n` | Create an app in the highlighted inventory, when you can edit it (see [Creating an app](#creating-an-app)). |

### Pattern editor

The pattern editor takes one [pattern](configuration.md#app-patterns) per line in its `Patterns` panel: an app name or glob, `tag:PATTERN`, or `category:PATH`. Each line is checked as you type, and an invalid one shows the reason that `aplet conf` gives. The `Preview` panel lists the apps each pattern matches, marks the patterns that match nothing, and shows which apps the layer lets through and which it leaves out. `ctrl+o` (`Pick apps…`) adds app names picked from a list.

- `ctrl+s` (`Apply`) keeps the patterns in the pending changes, and `escape` cancels.
- `ctrl+t` (`Reset`) removes your value, so the value of the system config file or the built-in default applies again. It is offered when your config file sets the field of a source declared elsewhere.
- Removing every include pattern lets every app through. When the system config file sets `include` for that source, your config file gets `include: ['*']`, because a value set elsewhere cannot be removed from your file. Reset removes it again.

### Hidden apps

The section edits [`HIDDEN_APPS`](configuration.md#hiding-apps) in the same editor, and the preview lists the catalog apps each pattern hides. The list starts from the patterns in effect, so the patterns of the system config file stay unless you remove them. `ctrl+t` (`Reset`) removes your list.

### Version pins

The section lists the [pins](configuration.md#version-pins) in effect with where each comes from. A pin for an app that no inventory defines is marked as having no effect.

- `a` (`Add`) picks an app, then a version.
- `c` (`Change`) picks another version. The versions are those the version picker offers. When a usable package manager accepts any version, you can also type one.
- `x` (`Remove`) removes your pin. A pin of the system config file cannot be removed, only replaced by your own; removing your replacement restores it.

### Preference

The section starts with `DEFAULT_PACKAGE_MANAGER`: choose among the package managers available on this host, or automatic detection; `t` (`Reset`) removes your choice. On Linux and macOS, [`ELEVATION_TOOL`](configuration.md#elevation) follows: `auto` shows the tool it resolves to on this host (such as `auto (uses doas)`), and `sudo` or `doas` is marked `unavailable` when it is not installed; `e` (`Reset`) removes your choice. Below them, the `Method order` panel shows [`PREFERENCE`](configuration.md#preference-order) in order. `shift+up` and `shift+down` move the highlighted method, and `r` (`Reset order`) removes your order.

### Doctor, system info, and session logs

- **Doctor** runs the checks of [`aplet doctor`](cli.md#doctor) on the configuration and the inventories the TUI loaded, and shows the findings with their locations and hints, as the command prints them, in a panel titled `aplet doctor`. With pending changes, a notice reminds you that the findings describe the saved configuration. `r` runs the checks again.
- **System info** shows the report of `aplet info` in a panel titled with the command. `v` adds the package manager versions, as `aplet info --versions` does, and `r` collects it again.
- **Session logs** lists the [session logs](cli.md#session-logs), newest first, and shows the contents of the highlighted one in a panel titled with its file name. `r` lists them again.

## Problems and refreshing

The problems that other commands print while loading appear behind the `⚠` badge instead (`p`), each with its location and hint: skipped system config files, obsolete settings, missing or invalid inventory files, invalid entries with their `file:line`, apps that several sources define, and an unreadable state file. Warnings that appear while the TUI is open show as notifications.

`F5` loads the configuration and the inventories again and detects the installed apps again, keeping the view, the search, the filters, and the selection. Use it after changing your setup outside the TUI.

Before the TUI writes your config file (hiding an app, pinning a version), it checks whether the file changed since it was loaded; when it did, it asks whether to reload the file, which discards the change, or to overwrite it.

## Shortcuts

`F1` shows the shortcuts of the current screen. In the app editor: `ctrl+s` saves, `ctrl+r` discards, `ctrl+up` and `ctrl+down` move between sections, `f2` hides or shows the section help, and `escape` goes back.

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
| `e` | Edit the app (see [Editing apps](#editing-apps)) |
| `n`, `+` | New app |
| `r` | Rename the app |
| `delete` | Remove the app from its inventory |
| `o` | Compare an override with upstream |
| `p` | Problems found while loading |
| `,` | Settings (see [Settings](#settings) for their shortcuts) |
| `F5` | Refresh |
| `F1` | Shortcuts |
| `q`, `ctrl+q` | Quit (not during a run) |
| `ctrl+c` | Cancel the run |
