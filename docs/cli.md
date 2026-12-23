# CLI Reference

Run the CLI as `aplet ...` after [installation](getting-started.md#install), or as `python3 -m aplet ...` from the repository root.

## Global Options

```bash
aplet [-v|-vv|-q] <command> ...
aplet [-v|-vv|-q]               # opens the TUI
aplet --version
```

`aplet --version` prints the Aplet version, such as `0.2.0`, and exits.

Without a command, in an interactive terminal, `aplet` opens the [terminal UI](tui.md). Without an interactive terminal (a pipe, CI), it prints the usage error and exits with status 2.

Verbosity levels:

- No `-v`: `INFO`
- `-v`: `DEBUG`; `install` and `uninstall` keep every output line on screen, read-only checks included.
- `-vv` or higher: `TRACE`
- `-q`: `install` and `uninstall` show only the progress, the finished apps, and the summary. It cannot be combined with `-v`.

Whatever the verbosity, the [session log](#session-logs) of an install or uninstall records the whole run.

## Install

```bash
aplet install [--installer NAME] [--force] [--yes] [--needed] [--fail-fast] [--json] [--venv PATH] TARGET[@VERSION] [TARGET[@VERSION] ...]
```

Examples:

```bash
aplet install firefox
aplet install firefox neovim
aplet install nodejs@lts httpie@3.2.4
aplet install --force --yes nodejs@20     # downgrade without asking
aplet install poetry --installer pip
aplet install black --venv .venv
aplet install --needed pyenv
aplet install --yes --json tmux           # for scripts and agents
```

Aplet first plans the whole run, then asks once, and only then installs anything (see [Plan and confirmation](#plan-and-confirmation)).

`APP@VERSION` installs that version; without `@VERSION`, the app's default version is installed (`latest` unless the inventory sets `default_version`). Custom installers install only the versions the app [declares](inventory.md#versions). Package managers that support exact versions also accept any other version, passed to them unchanged. Aplet uses the first method in preference order that can install the version. When none can, it installs nothing for that target and reports the declared versions and why each method was skipped. Pip-style specifiers such as `pyyaml==6.0.3` or `requests>=2.31` are rejected with a hint to write `pyyaml@6.0.3`; version ranges are not supported. A rejected target does not stop the other targets, and the command exits with an error status.

### Plan and confirmation

Before changing anything, Aplet resolves every target into a plan:

- Targets that need no work are reported first and left out of the plan, each with its reason: already installed, no installation method on this host, or missing dependencies or a missing package manager without `--needed`.
- Targets that cannot be installed are reported as failed: an app no inventory defines, a target such as `pyyaml==6.0.3`, a refused version switch, or a dependency cycle.
- With `--needed`, each missing dependency and each provider of a missing package manager joins the plan before the app that needs it, once even when several targets need it.

Aplet then lists the plan and asks once, with yes as the default answer:

```text
[-] tmux skipped: already installed via 'pacman'
[*] Targets (4): pyenv[bootstrap] python@3.13 pipx[dep] httpie
<<< Confirm 4 install? [Y/n]:
```

- `[dep]` marks a dependency, `[bootstrap]` the provider of a missing package manager, `[dependent]` an app uninstalled before its manager's provider (see [Uninstalling a provider](#uninstalling-a-provider)), and `[upgrade 20.18.0 -> 22]` a [version switch](#switching-versions).
- Answering no installs nothing; the command exits with status 130.
- `--yes` approves the plan without asking.
- Without an interactive terminal (CI, redirected input) or with `--json`, nobody can answer: without `--yes`, Aplet installs nothing, says that `--yes` is needed, and exits with status 1.
- The approved plan is followed as shown: each app installs with the method listed, even if another one becomes available during the run.
- When the plan needs administrator rights (a package manager such as apt, pacman, or apk, a script that runs `sudo` or `doas`, or a `patch_file` on a file you cannot write), Aplet asks for your password once, through `sudo` or `doas` (see [Elevation](configuration.md#elevation)), right after the confirmation, and keeps it valid until the run ends, so no password prompt interrupts the display. If the password is refused, or `doas` would ask again because `doas.conf` has no `persist` rule, nothing is installed and the run fails. This applies to a regular user on Linux or macOS with an interactive terminal; as root, on Windows, or in CI (which needs passwordless elevation) nothing is asked in advance. A step that elevates another way, such as `pkexec`, still asks during the run.

### Progress

In an interactive terminal, Aplet shows a progress line and, above it, the latest lines (10 by default, see [`OUTPUT_LINES`](configuration.md#settings)) of the app being installed, dimmed. Each command appears as `$` followed by the exact command, `sudo` or `doas` included, then its output; a `patch_file` appears with its `path`, `id`, and `content`:

```text
✓ pyenv (00:41)
  $ pyenv install 3.13.1
  Downloading Python-3.13.1.tar.xz...
  Installing Python-3.13.1...
⠹ Installing ━━━━━━━━━━━━╺━━━━━━━━━━━━━━━  1/4 0:03:12 python@3.13
```

- A finished app leaves one line with its mark and duration, and its output disappears. A failed or incomplete app leaves its last output lines on screen.
- Warnings and errors raised while an app runs appear among its output.
- `-v` keeps every output line, read-only checks such as `pacman -Qi` included; `-q` shows no output at all.

When standard output is not a terminal (CI, a pipe), Aplet prints one plain line per event instead, without redrawing or colors:

```text
[*] Targets (2): tmux htop
[*] tmux via pacman
$ sudo pacman -S --noconfirm --needed tmux
resolving dependencies...
[+] tmux (00:04)
[*] htop via pacman
...
```

With `--json`, nothing but the JSON document is printed.

### Summary

Every run ends with a summary, also when it was cancelled:

```text
[!] Install failed
    Logs: ~/.local/state/aplet/log/sessions/2026-12-10T09-12-03_install.log
    Successful [2]: pyenv nodejs:node,npm,npx
    Failed [1]:
        pipx: installer 'macos_linux' failed at step 1/1 (cmd): $ pipx ensurepath exited with status 1
    Skipped [1]:
        tmux: already installed via 'pacman'
    Not run [1]:
        httpie: needs 'pipx', which failed
```

- The title is `Install completed`, `Install failed`, or `Install cancelled` (`Uninstall …` for uninstall).
- Successful apps share one line; an app whose [commands](inventory.md#app-fields) differ from its name shows them, such as `nodejs:node,npm,npx`.
- Every other app has its own line with its reason. The full output of each command is in the session log.

### Results and exit status

Apps install in plan order. Each one ends with one outcome:

| Outcome | Meaning |
|---|---|
| `success` | Installed, post-install scripts included. |
| `incomplete` | Installed and recorded, but a post-install script failed. |
| `failed` | Could not be installed; the reason names the failed step, the command, its exit status, and its last output line. |
| `skipped` | Not installed on purpose, with the reason. |
| `not run` | Planned but not started: an app it needs failed or did not run, `--fail-fast` stopped the run, or the run was cancelled. |

- When an app fails, Aplet goes on with the apps that do not need it. `--fail-fast` stops at the first failed app instead.
- Ctrl+C stops the running command; that app fails as interrupted and the rest is not run.
- The command exits with status 0 when every app succeeded or was skipped, 130 when the plan was declined or the run interrupted, and 1 otherwise.

Commands that Aplet runs never read your keyboard: a command that asks a question gets no answer and fails at once instead of waiting. `sudo` and `doas` still ask for your password on the terminal.

### Session logs

Every `aplet install` and `aplet uninstall` writes one log file, named after its start time and command, such as `~/.local/state/aplet/log/sessions/2026-12-09T10-22-31_install.log` on Linux (see [](configuration.md) for other platforms). The run's [summary](#summary) shows its path. The log holds the whole run, whatever the verbosity: the plan and the answer, every command with its full output, exit status and duration, read-only checks included, the parameters of each `patch_file`, Aplet's messages, and each app's outcome.

Runs confirmed in the [TUI](tui.md) write a log too (a plan dialog closed without confirming writes none); their first line names the equivalent command, such as `tui, as install --needed httpie`, instead of `argv: ...`.

```text
2026-12-09T10:22:31.104+01:00 RUN    aplet 0.2.0 | argv: install tmux | platform: arch linux | admin: no
2026-12-09T10:22:31.400+01:00 PLAN   tmux via pacman
2026-12-09T10:22:33.120+01:00 ANSWER approved (confirmed)
2026-12-09T10:22:33.121+01:00 APP    tmux (requested) via pacman
2026-12-09T10:22:33.130+01:00 EXEC   $ sudo pacman -S --noconfirm --needed tmux
2026-12-09T10:22:35.002+01:00 OUT    resolving dependencies...
2026-12-09T10:22:36.700+01:00 EXIT   0 (3.57s)
2026-12-09T10:22:36.710+01:00 RESULT tmux success
2026-12-09T10:22:36.711+01:00 END    completed
```

- Tags: `RUN`, `PLAN`, `ANSWER`, `APP`, `EXEC` (changes the system), `READ` (read-only check), `OUT`/`ERR` (stdout/stderr lines), `EXIT`, `ACTION`, `LOG`, `RESULT`, `END`.
- A line that a command redraws, such as a progress bar, is logged once, in its final state. Colors are removed.
- On Linux and macOS only you can read the file. The values of `GH_TOKEN`, `GITHUB_TOKEN`, and `GITLAB_TOKEN` are written as `***`; other secrets that a command prints stay in the log.
- Logs older than [`LOG_RETENTION_DAYS`](configuration.md#settings) (30 by default) are deleted when a new run starts.

### Switching Versions

`aplet install APP` leaves an installed app as it is. Only a version you asked for, through `APP@VERSION` or a [pin](configuration.md#version-pins), moves an installed app to another version:

| Requested vs. installed | Without options | `--yes` | `--force` | `--force --yes` |
|---|---|---|---|---|
| Same version | nothing to do | nothing to do | reinstall | reinstall |
| Newer (upgrade) | ask | switch | ask | switch |
| Older (downgrade) | refused | refused | ask | switch |
| Not comparable or unknown | refused | refused | ask | switch |

- Aplet compares the version value the selected method would receive with the value recorded at install time. Equal texts are equal. Otherwise both values drop one leading `v`, split on `.`, `-`, `_`, and `+`, and compare as numbers, so `v1.2` equals `1.2.0` and `22.1` is newer than `v20.18.0`. Any part that is not a number (`1.3.0-rc1`, `lts/*`, distribution epochs such as `1:2.3-1`) makes the versions not comparable.
- The installed version is unknown for apps installed before Aplet recorded versions, or when a manager installed its newest version without one. A refused switch names both versions and suggests `--force`, counts as a failed target, and leaves the other targets alone.
- Switches are part of the [plan confirmation](#plan-and-confirmation): each one is listed with its installed version, requested version, and direction. Declining installs and switches nothing.
- A switch leaves one version installed, except through gitnest, which keeps several versions of an app: there the requested version becomes the active one, an installed but inactive version is activated without a download, and earlier versions stay installed for switching back (see [gitnest](package-managers.md#gitnest)). A manager that can move a package between versions in place does so: apt (`--allow-downgrades`), zypper (`--oldpackage`), choco (`upgrade --allow-downgrade`), winget (`--force`), pipx (`--force`), pip, and npm. Otherwise, and when the new version installs through another method, Aplet first removes the installed version through the recorded method. A custom installer's install is removed with the uninstaller of the same name. Without one, the new version installs over it and Aplet warns that the previous version may remain on the system.
- When the removal fails, the app stays installed at the old version. When the new install fails after the removal, the app is recorded as not installed.
- Dependencies that are already installed are never switched.

`--needed` plans, before each target, the missing dependencies it declares and the missing package manager it needs when an inventory app provides that manager. For example, on a host without gitnest or pipx, `aplet install --needed APP` for an app that installs only through gitnest installs `pyenv`, `pipx`, and `gitnest` first. Without `--needed`, Aplet installs nothing for such a target and names what is missing. See [Manager bootstrap](package-managers.md#manager-bootstrap).

## Uninstall

```bash
aplet uninstall [--remove-repo] [--yes] [--json] [--venv PATH] TARGET [TARGET ...]
```

Examples:

```bash
aplet uninstall firefox
aplet uninstall firefox neovim
aplet uninstall my-python-tool --venv .venv
aplet uninstall vscode --remove-repo
```

Targets are app names only: `aplet uninstall nodejs@20` is rejected, because uninstall removes the app whatever version is installed.

Uninstall plans and confirms like install: it lists the apps it will remove and asks once (`--yes` skips the question, and runs without an interactive terminal need it). Apps that are not installed are skipped. Outcomes, exit status, `--json`, and the session log work as for [install](#results-and-exit-status).

Uninstall follows the method recorded at install time. An app installed through a package manager is removed with the recorded package, even when its current definition lists other methods or no inventory defines it anymore. An app installed through a custom installer is uninstalled only while the same inventory still defines it.

### Uninstalling a provider

An app can provide a package manager: `rustup` provides `cargo`, `nodejs` provides `npm`, and `pipx` and `gitnest` provide the managers named like them (see [Provided Managers](inventory.md#provided-managers)). Removing it removes that manager, so `aplet uninstall` first uninstalls, through the manager, every app recorded as installed through it, orphans included. The chain is followed: when `gitnest` was installed through pipx, `aplet uninstall pipx` also uninstalls the apps installed through gitnest, before gitnest. Apps installed through a custom installer are never dependents, even when their steps used the manager.

The plan marks those apps as `[dependent]`, a warning names them and the packages the manager holds that Aplet does not manage, and the question defaults to no:

```text
[*] Targets (3): sd[dependent] oldtool[dependent][orphan] rustup
[!] Uninstalling 'rustup' removes the 'cargo' manager. This cannot be undone.
    Uninstalled first, through cargo: sd, oldtool (orphaned)
    Also installed through cargo, not managed by Aplet: tokei
    Aplet leaves them as they are; they may stop working or be deleted with 'rustup'.
<<< Confirm 3 uninstall? [y/N]:
```

- Pressing Enter cancels: only `y` or `yes` approves. `--yes` approves without asking, dependents included.
- When a dependent cannot be uninstalled, the provider is not run, with a reason naming the dependent that is still installed (`'sd' is still installed through 'cargo'`); the other apps of the plan continue. This also happens when the manager is unavailable, such as right after a bootstrap in a shell whose `PATH` does not include it yet.
- Packages that Aplet does not manage are listed only when the manager is available and can list them. What happens to them depends on the provider; see [Uninstalling a provider](package-managers.md#uninstalling-a-provider).

## Inventory

The `inventory` command has the alias `inv`.

```bash
aplet inventory
aplet inv list
aplet inv search -n firefox neovim
aplet inv search -c "development > editors" -t favorite
aplet inv show firefox
aplet inv hide 'tag:games'
aplet inv add --source ./apps/firefox.yml
aplet inv rm firefox
aplet inv new ~/shared/alice.yml
```

Listings combine apps from every inventory source and from your user inventory.

### Listing Apps

`aplet inv list` (and `aplet inv` alone) lists the **installed** apps: catalog apps detected as installed on this host, whether Aplet installed them or not. `--all` lists every catalog app.

```text
$ aplet inv list --all
[*] Showing all 7 apps (3 installed)
    NAME    METHOD
 ●  bat     pacman
 ○  docker  +yay
 ●  git     gitnest
 ○  pyenv   x:arch
 ●  nodejs  none
[!] 1 orphaned app: neovim (installed from 'alice' via apt)
╭─ Legend ──────────────────────────────────────────────────────────────────────────────────╮
│ ●       installed                                                                         │
│ ○       not installed                                                                     │
│ x:arch  custom installer or uninstaller: the inventory's own commands, no package manager │
│ +yay    manager not on this host yet: Aplet installs it first, then the app               │
╰───────────────────────────────────────────────────────────────────────────────────────────╯
```

- `METHOD` is the method Aplet would use now: for an installed app, the one `aplet uninstall` would use (the method recorded at install time when known); otherwise the one `aplet install APP` would use, taking a pinned version into account. `none` means Aplet would use none, including when an uninstall would be refused because another inventory now defines the app.
- `x:NAME` marks a custom installer or uninstaller: commands the inventory defines for a platform key (`arch`, `glibc_macos`, …) instead of a package manager. `+NAME` marks a package manager that is not on this host yet but that an app of the catalog provides: Aplet installs that app first, then the app you asked for (see [package managers](package-managers.md)). A `Legend` panel after the table explains the markers shown, each method marker with an example taken from the listing; `--no-legend` leaves it out.
- Apps are sorted by name. Apps recorded as installed that no inventory defines anymore (orphaned) are named after the table.
- [Hidden apps](#hiding-apps) are left out of the table, the counts, and the header. When the listing leaves some out, it ends with a note such as `[i] 2 installed apps are hidden (run 'aplet inv list --hidden')`.
- Every piece of information is written as text or symbols; colors only reinforce it, so the output reads the same with `NO_COLOR`.

| Option | Effect |
|---|---|
| `-a`, `--all` | List every catalog app and add the status column, without header: `●` installed, `○` not installed (`*` and `-` when the terminal encoding cannot show them). |
| `-A`, `--all-methods` | Replace `METHOD` with `METHODS` (usable on this host, in preference order, starting with the method `METHOD` would show) and `UNAVAILABLE METHODS`. For an installed app they are uninstall methods. |
| `-i`, `--icons` | Add the `ICON` column (see [icons](configuration.md#icons)). |
| `-d`, `--details` | Show one block per app instead of the table. Cannot be combined with `--all-methods`. |
| `-V`, `--installed-versions` | Add the `INSTALLED VERSION` column (see [Installed versions](#installed-versions)). |
| `--hidden` | List only [hidden apps](#hiding-apps) (installed ones, or all with `--all`), with the `HIDDEN BY` column: the pattern that hides each one. |
| `--no-legend` | Leave out the `Legend` panel. |
| `--json` | Print one JSON document (see below). |

When standard output is not a terminal, each app is one line of tab-separated cells, without header, colors, or the legend, and the orphan and hidden-app notes go to standard error:

```bash
aplet inv list | wc -l              # number of installed apps
aplet inv list --all | cut -f2      # every app name
```

`--details` shows one block of aligned `key  value` lines per app, separated by an empty line: `description` and `homepage` when the inventory declares them, `installed`, `installed_versions` (see [Installed versions](#installed-versions)), `method` (marked `(recorded)` when it comes from the install record), `methods`, `unavailable`, `versions`, `managers` (naming the provider of each manager Aplet installs first), `installers`, `uninstallers`, `post_install`, `probes`, `dependencies`, `provides`, `preference`, `category`, `tags`, then `commands` when they differ from the app name, `source`, `overrides` when the definition hides other inventories, and `hidden` with the pattern that hides the app when it is hidden. Empty values show `none`.

```text
git
  description         Distributed version control system.
  homepage            https://git-scm.com
  installed           yes
  installed_versions  2.47.1-1 (pacman)
  method              pacman (recorded)
  methods             pacman, gitnest
  unavailable         apt, dnf, zypper, brew, choco
  versions            latest (default)
  …
```

`aplet inv search` filters by partial name or candidate (`-n`), category path prefix (`-c`), and tags (`-t`); `-e` requires every given filter to match. Matches use the same table, always with the status column, and accept `--all-methods`, `--icons`, `--details`, `--installed-versions`, `--no-legend`, and `--json`. `--show-tags` adds a `TAGS` column, after `INSTALLED VERSION`. Search results leave orphaned apps out.

```bash
aplet inv search -n code --show-tags
aplet inv search -d -n sublime
```

With `--json`, `inv list` and `inv search` print the [JSON envelope](#results-and-exit-status) with `command` `inventory list` or `inventory search`. They select the same apps as without `--json`; `--icons`, `--all-methods`, and `--details` do not change the document. Each entry of `result.apps` has `name`, `installed` (detected on the host), `managed` (Aplet has an install record), `description` and `homepage` (`null` when not declared), `method`, `methods`, `unavailable_methods`, `custom_methods`, `bootstrap` (manager → provider app), `versions` (`declared`, `default`, `pinned`), `managers`, `installers`, `uninstallers`, `post_install`, `probes`, `dependencies`, `provides`, `preference`, `category`, `tags`, `commands`, `source`, and `overrides`. With `-V`, `--installed-versions` only, each entry also has `installed_versions`: one object per [installed version](#installed-versions), with `source` (a manager name or `version_check`), `package` (`null` for `version_check`), `version` (`null` when unknown), and `active`; an empty list for an app that is not installed or has no entries. Method names carry no `x:` or `+` marker. `inv list` also reports `result.orphans`, each with `name`, `source`, `method`, `package`, and `excluded_by` (the layers that still define the app but exclude it; empty otherwise).

Options removed in this release, and what replaces them:

| Old option | Now |
|---|---|
| `inv list -a`, `--all` (every defined method) | `inv list -A`, `--all-methods` |
| `inv list -I`, `--installed` | the default |
| `inv list -t`, `--tags` | `inv search --show-tags` |
| `inv list -c`, `--categories`; `-T`, `--tag-groups`; `--show-tags`; `--show-methods` | removed; a future interactive view replaces them |

### Installed Versions

The **installed versions** are the versions found on this host, unlike the declared `versions` (the names you can install). Aplet reads them each time they are shown and stores none:

- Every package manager the app declares that is available here and has its packages installed reports one entry per package, whether or not Aplet installed the app. The versions come from the same package lists Aplet reads to tell what is installed (`dpkg-query`, `pacman -Qi`, `rpm -qa`, `brew info`, `flatpak list`, `pip list`, and so on), written as the manager writes them, such as `1:2.47.1-1`.
- [gitnest](package-managers.md) reports every installed tag of the app's repository and marks the active one.
- When no manager reports a known version, the app's [`version_check`](inventory.md#app-fields) command runs.

The `installed_versions` line writes each entry as `VERSION (SOURCE)`, separated by commas: `1.2.4-1 (apt), 1.3.0 (snap)`. A manager whose packages differ in version lists them, as in `foo 1.2.4-1, foo-data 1.2.3-1 (apt)`; gitnest writes `v20.18.1 (gitnest, active), v18.20.4 (gitnest)`. `?` stands for a version the source cannot tell, `unknown` for an installed app that no source reports (for example one found only on the `PATH`), and `none` for an app that is not installed.

The `INSTALLED VERSION` column of `-V` shows one version: the recorded install method's when it reports the app, otherwise the first method in preference order that does, otherwise `version_check`'s; `+N` follows when N other sources also have the app, such as `1.18.0 +1`. It is empty for apps that are not installed.

```text
$ aplet inv list -V
[*] Showing 3 installed apps
NAME    METHOD   INSTALLED VERSION
git     pacman   2.47.1-1
hatch   pipx     1.18.0 +1
pyenv   x:arch   2.4.17
```

Finding the versions asks every package manager the listed apps declare, including for apps Aplet installed, so `-V` and `--details` can take longer than a plain listing. Listings without them run no extra command.

### Showing Apps

`aplet inv show NAME [NAME ...]` shows the detail block of each named app, in the order given. Names match app names exactly, so `aplet inv show git` does not show `gitnest`; use `inv search` for partial matches. There is no `[*]` line.

The block has the lines of `--details` plus `managed`, right after `installed` and before `installed_versions`: whether Aplet installed the app. `yes:` is followed by what Aplet recorded then, as the method, `package P`, `version N` (followed by the value the method received, such as `(v20.18.1)`, when it differs), `venv PATH`, and `from 'LAYER'`, each only when recorded. An installed app without an install record shows `no (installed outside Aplet)`, for example one the distribution or another tool installed; an app that is not installed shows `no`. The JSON keeps the record as `record` (see below).

Next to the recorded version name, `installed_versions` shows what the host has now:

```text
$ aplet inv show nodejs
nodejs
  installed           yes
  managed             yes: gitnest, version 20 (v20.18.1), from 'builtin'
  installed_versions  v20.18.1 (gitnest, active), v18.20.4 (gitnest)
  method              gitnest (recorded)
  …
```

An orphaned app (recorded as installed, defined by no inventory) gets a short block:

```text
neovim
  installed           yes (orphaned: no inventory defines it)
  managed             yes: apt, package neovim, from 'alice'
```

An unknown name is reported on standard error with up to five suggestions from a partial-name search, such as `No app named 'vi' in the inventory; did you mean: neovim, vim?`. The other names are still shown, and the exit status is 1.

| Option | Effect |
|---|---|
| `-i`, `--icons` | Show each app's icon before its name. |
| `--no-legend` | Leave out the `Legend` panel. |
| `--json` | Print one JSON document (see below). |

When standard output is not a terminal, the blocks are printed without colors or the legend.

`aplet inv show --json` prints the envelope with `command` `inventory show`; `--icons` does not change it. `result.apps` holds the named apps in the order given, with the fields of `inv list --json` entries, `installed_versions` always included, plus `record`: `null` without an install record, otherwise `source`, `method`, `package`, `venv`, `version`, and `version_value` (`null` when not recorded). `result.orphans` holds the named orphaned apps with `name`, the same record fields, and `excluded_by`, and `result.missing` each unknown name with its `suggestions`. `status` is `failed` (exit status 1) when `missing` is not empty.

### Editing Inventories

`add` and `rm` modify your user inventory (`~/.config/aplet/inventory.yml` on Linux). `add` creates it when it does not exist yet.

```bash
aplet inv add --source ./docker.yml                                   # overrides another source's docker
aplet inv add --source ./neovim.yml --inventory ~/shared/alice.yml    # author a shared inventory
aplet inv rm neovim --inventory ~/shared/alice.yml
aplet doctor --inventory ~/shared/alice.yml                           # check a file edited by hand
```

To make other changes, edit the inventory file in any editor, then check it: `aplet doctor` checks your user inventory and every registered source, and `aplet doctor --inventory PATH` checks a file that is not registered.

- `--inventory PATH` targets another existing Aplet inventory, registered or not. The built-in inventory is read-only and is refused, also through symbolic links.
- `--force` on `add` is needed only when the target file already defines the app.
- `rm` removes the app only from the target file. When another source defines the app, Aplet names that source; when your entry was overriding a source, Aplet reports that the source's definition is active again.
- `rm` refuses, with exit status 1, to remove an app recorded as installed from the target file through one of its custom installers: without the entry, Aplet could no longer uninstall it. Uninstall it first (`aplet uninstall NAME`), then remove the entry, then install it again with the definition that becomes active. `--force` removes the entry anyway and prints the same advice as a warning. Apps installed through a package manager are not guarded; they are uninstalled with the recorded package.
- `new PATH` creates an empty inventory file, with the inventory header, without registering it.

### Reviewing Overrides

```bash
aplet inv overrides
aplet inv overrides --reviewed abc
aplet inv overrides --reviewed
```

An app that your user inventory defines and a registered source also defines is a **user override**. The first time a command loads such an override, Aplet remembers a fingerprint of each definition it hides, in `overrides.yml` next to the install state file. The fingerprint covers content only: comments, blank lines, indentation, quoting, and key order do not change it. When a hidden definition changes afterwards, for example because an Aplet release adds an install method, the override has **upstream changes**. `aplet doctor` reads the fingerprints but never records new ones.

`aplet inv overrides` lists every user override, sorted by name, with each hidden source and whether its definition is `unchanged` or `changed`. For a changed definition it shows the install methods that definition offers on this host. When the app is installed with a custom installer that only your definition provides, it says so:

```text
abc  overrides builtin (changed: winget available here)
     installed with 'script', which only your definition provides
Mark overrides as reviewed with: aplet inv overrides --reviewed [NAME...]
```

`--reviewed NAME...` remembers the current definitions of the named overrides, so they are `unchanged` again; without names it does so for every override with upstream changes. A name that is not a user override is reported, the other names are still marked, and the exit status is 1.

`aplet inv list` ends with a note when overrides have upstream changes: `[!] 1 override has upstream changes: abc (run 'aplet inv overrides')`. Like the orphan note, it goes to standard error when standard output is not a terminal, and is left out with `--json`. Apps that two registered sources define are not overrides; they get a clash warning instead. See [Reviewing an override](inventory.md#reviewing-an-override) for the workflow.

### Hiding Apps

```bash
aplet inv hide docker 'tag:games' 'category:graphics > 3d'
aplet inv list --hidden --all
aplet inv unhide docker
```

`aplet inv hide PATTERN...` adds [app patterns](configuration.md#app-patterns) to `HIDDEN_APPS` in your config file, and `aplet inv unhide PATTERN...` removes them. Hidden apps only disappear from `aplet inv list` and `aplet inv search`; they still install by name, satisfy dependencies, provide package managers, and keep receiving changes from their inventory. See [Hiding Apps](configuration.md#hiding-apps).

- Both commands write only `HIDDEN_APPS` and keep the rest of your config file, comments included. They start from the list in effect, so patterns set in the system config file are kept.
- `hide` skips patterns already in the list, rejects an invalid pattern (such as `tgas:games`) without saving anything, and warns about patterns that match no app while still adding them.
- `unhide` of a name that is not in the list but names an app hidden by another pattern reports that pattern, for example `'steam' is hidden by 'tag:games'`, and exits with status 1. After removing a pattern, it says when the app is still hidden by another one.

### Inventory Sources

```bash
aplet inv source list
aplet inv source add alice ~/shared/alice.yml
aplet inv source add builtin
aplet inv source rm alice
```

- `add NAME PATH` registers a local inventory file as the highest-priority source, below your user inventory. `add builtin` without a path registers the bundled inventory. A name already used by an enabled source, the name `user`, and a file without the Aplet inventory header are rejected.
- `add NAME` on a disabled source enables it, writing to your config file only what that needs (for a source the system config file disables, `enabled: true`). A path may be given only if it is the source's own path.
- `rm NAME` removes the entry of a source that only your config file declares. A source that the system config file or the built-in default declares (such as `builtin`) is disabled with `enabled: false` in your config file instead, keeping your filters for it. Either way its file and installed apps are untouched; installed apps it defined appear as orphaned.
- `add` and `rm` write only your own entries to your config file and never copy entries from the system config file or the built-in default. See [Inventory Sources](configuration.md#inventory-sources) for how entries combine and for `include`/`exclude` filters.
- `list` shows each source from lowest to highest priority with its location, app count, the number of apps its filters exclude (when any), and its status (`loaded`, `disabled`, `file not found`, `invalid`), followed by your user inventory. It then warns about every filter pattern, including `USER_INVENTORY.exclude`, that matches no app of a loaded layer.

## Info

```bash
aplet info
aplet info --versions
aplet info --json
```

`aplet info` reports how Aplet sees the host, so you can predict what `aplet install` will pick:

- **System**: OS, distribution and release, kernel, architecture, WSL, the Python running Aplet (marked `bundled` when it is the standalone executable's own Python, which is never reported as a virtual environment), whether you run as root/administrator and have `sudo`, and, for a regular user on Linux or macOS, the [elevation tool](configuration.md#elevation) Aplet uses (`elevates with sudo`, `elevates with doas`, or `no sudo or doas`).
- **Platform matching**: the install tokens the host matches. These decide which inventory `installers:` and probe keys apply. On Linux, distribution IDs Aplet does not recognize are marked, so a derivative distribution (for example `endeavouros`, matched through `arch`) is easy to spot, and the C library row shows `glibc`, `musl`, or `unknown` (see [C Library Tokens](custom-installers.md#c-library-tokens)).
- **Package managers**: every supported manager in your `PREFERENCE` order, whether it is available and where it was found, and the one Aplet uses by default. Managers found inside a virtual environment, or Windows binaries reached through WSL interop, are flagged.
- **Aplet**: version, how Aplet was installed (`standalone` for the [standalone executable](getting-started.md#install), with its location, or `python` for a Python package), the config, user inventory, install state, and log locations, and the number of registered inventory sources.

The report leaves out your hostname and user name and shows paths under your home directory with `~`, so you can paste it into a bug report. It never loads the inventory and always exits with status 0. Values that cannot be determined are shown as `unknown`.

```text
System
  OS              Linux
  Distribution    EndeavourOS
  Kernel          6.18.65-1-lts
  Architecture    x86_64
  WSL             no
  Python          3.13.1 (~/.venv/bin/python3, virtualenv)
  Privileges      user, elevates with sudo

Platform matching
  Install tokens  arch, glibc, linux
  Distro IDs      endeavouros (not recognized), arch
  C library       glibc

Package managers
  ✓ pacman    /usr/bin/pacman  default
  ✓ yay       /usr/bin/yay
  ✗ apt
  ...

Aplet
  Version         0.1.0
  Installation    python
  Config          ~/.config/aplet/config.yaml
  User inventory  ~/.config/aplet/inventory.yml (not created yet)
  State           ~/.local/state/aplet/state.yml
  Logs            ~/.local/state/aplet/log
  Sources         1
```

`--versions` adds each available manager's version. It is off by default because it runs one command per manager.

`--json` prints the report in the [JSON envelope](json-output.md) on standard output; log messages go to standard error. Its `result` holds the sections `system`, `platform`, `package_managers`, and `aplet`; `system.python.bundled` tells whether the standalone executable's own Python runs Aplet, `system.privileges.sudo` whether `sudo` is installed, `system.privileges.elevation` the elevation tool Aplet uses (`"sudo"`, `"doas"`, or `null` as root, on Windows, or without either), `platform.libc` the C library of a Linux host (`"glibc"`, `"musl"`, or `null` when unknown or on other systems), and `aplet.installation` is `standalone` or `python`, with `aplet.executable` the standalone executable's location (`null` for a Python package). Unknown values are `null`, and manager `version` keys appear only with `--versions`.

```json
{
  "schema_version": 2,
  "command": "info",
  "status": "completed",
  "log": null,
  "result": {
    "system": {"os": "Linux", "distribution": "EndeavourOS", "architecture": "x86_64", "wsl": false, "...": "..."},
    "platform": {"install_tokens": ["arch", "glibc", "linux"], "os_release": {"id": "endeavouros", "id_like": ["arch"], "unrecognized": ["endeavouros"]}, "libc": "glibc"},
    "package_managers": {"default": "pacman", "managers": [{"name": "pacman", "available": true, "path": "/usr/bin/pacman"}]},
    "aplet": {"version": "0.1.0", "installation": "python", "executable": null, "config": {"path": "~/.config/aplet/config.yaml", "status": "ok"}, "logs": {"path": "~/.local/state/aplet/log", "exists": true}, "sources": 1}
  }
}
```

## Doctor

```bash
aplet doctor
aplet doctor --inventory ~/shared/alice.yml
aplet doctor --inventory ./team.yml --strict
aplet doctor --json
```

`aplet doctor` checks your setup and explains how to fix each problem. It changes nothing: it writes no file other than the diagnostic log every command writes (`aplet.log` in the user log directory), installs, removes, or bootstraps nothing, and never asks a question. It only reads the host, including the package managers and [`version_check`](inventory.md#version-command) commands of the apps Aplet installed (see [Version checks](#version-checks)). It runs even when your config file is invalid.

Findings are grouped, and each one is an **error** (a configured part of Aplet is unusable) or a **warning** (Aplet works around it, or only some apps are affected). Each names its subject (a file, a source, an app, a pattern, or a package manager), describes the problem, and gives a hint such as a command to run. Findings about app entries end with where each entry starts, such as `(~/shared/alice.yml:12, :88)` for an app defined twice in one file.

| Group | Errors | Warnings |
|---|---|---|
| `config` | invalid user config file | unreadable system config file; obsolete keys (`DEFAULT_INVENTORY_PATH`, `DEFAULT_REPO_DIR`) |
| `inventories` | source file missing, unreadable, not valid YAML, without the inventory header or the `apps` mapping; invalid app entries, including apps defined more than once in a file and entries that repeat a key (except entries the source's filters exclude); dependencies no inventory defines | dependencies every inventory excludes; apps several sources define (clashes); filter patterns that match no app; [user overrides](#reviewing-overrides) with upstream changes |
| `state` | unreadable state file | orphaned apps (recorded as installed, defined by no inventory); apps installed through a package manager that is no longer available, so uninstalling them would fail; [version checks](#version-checks): version drift, pin drift, installed twice, record without install, shadowed command |
| `managers` | no supported package manager | `DEFAULT_PACKAGE_MANAGER` unavailable; `ELEVATION_TOOL` names a tool that is not installed; manager found but unusable (such as a gitnest below the supported minimum); manager from a virtual environment; Windows binary reached through WSL interop |

A missing user inventory is not a problem. The managers group also lists the available managers in preference order with their versions, marking the default one; it runs one command per manager, like `aplet info --versions`.

The problems that other commands log as warnings while loading the configuration and the inventories appear here only as findings. When your config file is invalid, doctor reports it, skips the `inventories` and `state` groups, and checks the managers with the built-in defaults.

```text
Config
  ok       no problems found

Inventories
  error    alice: file not found: '~/shared/alice.yml'
           hint: Restore the file, or unregister the source with 'aplet inv source rm alice'
  warning  dokcer: filter pattern of 'builtin' matches no app
           hint: Fix or remove the pattern with 'aplet conf'

State
  ok       no problems found

Managers
  ok       no problems found
  Available, in preference order:
    pacman   7.1.0   default
    flatpak  1.16.0

1 error, 1 warning
```

The severity words carry the meaning; colors only reinforce them and are left out with `NO_COLOR` or when standard output is not a terminal.

`--inventory PATH` checks only that inventory file, registered or not, as an author would before sharing it: the file itself, its entries, and its dependencies. A dependency counts as defined when the file or one of your configured inventories defines it. The other groups do not run.

The exit status is 0 when doctor finds no error and 1 when it finds at least one. With `--strict`, warnings also give exit status 1, for CI pipelines that validate shared inventories.

`--json` prints the findings in the [JSON envelope](json-output.md#doctor).

### Version Checks

For each app Aplet recorded as installed, the `state` group compares the [versions found on the host](#installed-versions) with the install record and the [pin](configuration.md#version-pins). Apps without an install record are not checked, so doctor reads only the package managers those apps declare, once each, and runs their `version_check` commands even when a manager reports a version. Apps installed through a manager that is not available get only the warning about that manager. Each problem is a warning naming the app:

| Warning | When | Hint |
|---|---|---|
| Version drift | The install method reports a version other than the recorded one, such as after an upgrade outside Aplet. For gitnest, the active tag counts, and the message says when the recorded tag is still installed but inactive. For custom installers, `version_check` reports the version. Apps recorded at a version without a value, such as `latest`, are not checked. | `aplet install --force NAME@VERSION`, with the recorded version, to return to it (the record already holds that version, so a plain install would do nothing); a gitnest tag that is still installed becomes active again without a download |
| Pin drift | `VERSIONS` pins a version other than the recorded one, and the installed version does not match the pin. Pins whose value a [resolver](inventory.md#versions) computes are not checked, so doctor needs no network. | `aplet install --force NAME` to apply the pin (the switch may be a downgrade, or of unknown direction) |
| Installed twice | More than one package manager has the app; the message names each with its version. | Remove the copies you do not want with their package managers |
| Record without install | The recorded package manager is available but no longer finds the app, such as after removing it with that manager directly. | `aplet install --force NAME` |
| Shadowed command | The app's `version_check` reports a version other than the one its package manager reports: another copy of the command probably comes first on `PATH`. | Remove the other copy, or put the directory of the manager's copy first on `PATH` |

Versions match when they are equal as [version switching](#switching-versions) compares them, or when they are equal after dropping a leading `v`, an epoch (`1:`), and the revision the package manager adds (the Debian or RPM release after the last `-`, pacman's `pkgrel`, apk's `-rN`, Homebrew's `_N`), or when the expected version's parts (split on `.`, `-`, `_`, and `+`, ignoring case) start the detected version: `20` matches `v20.18.1`, and `2.47.1` matches apt's `1:2.47.1-1ubuntu2`. Versions made only of numbers that match none of these differ. A version that is unknown or has other parts, such as `1.3.0-rc1`, never produces a warning.

## Config

```bash
aplet conf
aplet conf --read-only
```

`aplet conf` edits your config file in the built-in terminal editor. A missing file opens with every default as a commented example, and settings Aplet cannot use are reported in the editor before anything is saved. It opens even an invalid file, so it is the way to repair one.

`aplet conf --read-only` prints every setting in effect with its value and where it comes from: `default`, `system`, or `user`. See [](configuration.md).
