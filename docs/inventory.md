# Inventory Format

Aplet inventories are YAML files with an Aplet inventory header and an `apps` mapping.

```yaml
### APLET INVENTORY ###
apps:
  firefox:
    description: Mozilla's open-source web browser.
    homepage: https://www.mozilla.org/firefox/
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

1. The registered sources, in the order of `INVENTORY_SOURCES` in the config file. By default this is only `builtin`, the inventory bundled with Aplet. See [](configuration.md). The TUI's [Settings](tui.md#settings) list the layers with their status, invalid entries, and filters.
2. Your user inventory, `inventory.yml` next to the config file (`~/.config/aplet/inventory.yml` on Linux). It is always active and always wins.

Every app from every layer is listed and installable by name. Dependencies can name apps from any layer.

The bundled inventory covers common desktop apps, the package managers Aplet can bootstrap (`pyenv`, `pipx`, `gitnest`, `nodejs`, `rustup`), WinGet's PowerShell module (`winget-client`, which speeds up listings on Windows), and command-line tools such as `ripgrep`, `fd`, `bat`, `fzf`, `lazygit`, `neovim`, `uv`, and `asciinema`. Its entries list the native managers first (distribution managers, `brew`, `winget`); [gitnest](package-managers.md#gitnest) installs the upstream release only where no native package is available. Run `aplet inv` to see every bundled app and the method Aplet would use on your host. Its source, [`aplet/resources/inventory.yml`](https://github.com/octanima-labs/aplet/blob/main/aplet/resources/inventory.yml), is a complete working example of this format.

When several layers define the same app name, Aplet uses the **whole entry** from the highest-priority layer; no field of a lower entry is merged in. `aplet inv list --details` (with `--all` for apps that are not installed) shows the layer that defines each app (`source`) and the layers it hides (`overrides`).

- An entry in your user inventory overriding a source is intentional: Aplet reports it when you add it and stays quiet afterwards, until the hidden definition changes upstream (see [Reviewing an override](#reviewing-an-override)).
- Two sources defining the same app, without a user entry, produce a warning on every run naming the winner and the hidden sources. Define the app in your user inventory, or remove a source, to settle it.

### Reviewing an override

You often override a bundled or shared app to fill a gap, such as a missing install method for your platform. When a later release fills that gap, your override would keep hiding the improvement, so Aplet tells you: `aplet inv list` ends with `[!] 1 override has upstream changes: abc (run 'aplet inv overrides')`, and `aplet doctor` reports it as a warning. `aplet inv overrides` shows which sources changed and the install methods their new definitions offer on your host.

To decide whether to keep your entry:

1. Try the upstream definition without deleting yours: leave your entry out with `USER_INVENTORY.exclude` in `aplet conf` (see [Filters](configuration.md#filters)). The source's definition becomes active; check it with `aplet inv show abc`.
2. If it works for you, remove your entry with `aplet inv rm abc` and drop the exclude pattern. When the app is installed with a custom installer that only your entry provides, `aplet inv rm` refuses until you uninstall it first; then install it again with the upstream definition.
3. If you prefer yours, drop the exclude pattern. Excluding your entry made Aplet forget the override, so it is remembered again, as `unchanged`, the next time a command loads it. Without trying, `aplet inv overrides --reviewed abc` marks it as reviewed directly.

The TUI offers the same steps from the app's details, with a side-by-side comparison: see [Reviewing overrides](tui.md#reviewing-overrides).

Aplet only notices changes made after it first sees your override. Changes to sources that two registered sources define, without a user entry, are not tracked: they produce a clash warning instead.

A broken layer does not stop Aplet:

- A missing or unreadable source file, or a file without an `apps` mapping, is skipped with a warning; `aplet inv source list` shows its status.
- An invalid app entry is skipped with a warning naming the layer, the app, and where the entry starts as `file:line`; the other entries of that layer are kept. `aplet inv add` still rejects invalid entries.
- Each app is defined once per file. An app defined more than once in the same file is an invalid entry: every definition of it in that file is skipped, the warning names the line of each one, and the definition from the next lower layer, if any, is used. For example: `Skipping app 'docker' in inventory 'alice' (~/shared/alice.yml:12, :88): defined twice in the same file`.
- An app entry that repeats a key, such as two `apt` keys under `managers`, is an invalid entry too; the warning names the key and its line: `repeats the key 'apt' in 'managers' at line 9 (first at line 8)`.
- An app whose dependency no layer defines is listed normally, but `aplet install` of that app fails with an error naming the missing dependency.

## App Fields

Supported top-level app fields include:

- `description`: What the app is, as text. Keep it short: one sentence, or up to about three lines with a YAML block (`|`). Line breaks are kept; leading and trailing blank space is dropped. `aplet inv show` and `--details` show it first.
- `homepage`: The app's web page or source repository, as an absolute `http://` or `https://` URL (for example `https://github.com/jesseduffield/lazygit`). Terminals that support links make it clickable.
- `candidate`: Default package, executable, or manager target. Defaults to the inventory app name.
- `preference`: Per-app install method preference tokens.
- `category`: Hierarchical category path as a YAML list.
- `tags`: Flat labels for search and grouping.
- `dependencies`: Other inventory app names to install first when using `aplet install --needed`.
- `provides`: Package managers this app installs, besides the one named like the app. See [Provided Managers](#provided-managers).
- `commands`: The executables the app puts on your `PATH`, as one name (`commands: subl`) or a list (`commands: [node, npm, npx]`). Names have no path. Install results report them, and `aplet inv list --details` shows them when they differ from the app name. Without it, an app installed through gitnest reports the names of its gitnest `links`, and any other app reports its own name. Declare it whenever the command differs from the app name, such as `nvim` for `neovim`.
- `version_check`: A read-only command that prints the installed version, used for apps no package manager reports, such as apps installed by custom installers. See [Version Command](#version-command).
- `versions`: Versions users can request with `aplet install APP@VERSION`. See [Versions](#versions).
- `default_version`: Version installed when none is requested; `latest` when absent. See [Versions](#versions).
- `managers`: Package-manager target definitions. Each entry may carry its own `post_install` and `versions`. See [Install Hooks](#install-hooks) and [Versions](#versions).
- `installers`: Custom installer scripts.
- `uninstallers`: Custom uninstaller scripts.
- `post_install`: Scripts that run after any successful install method. See [Install Hooks](#install-hooks).
- `probes`: Read-only checks used to detect whether an app is already installed.

An entry whose `description` is blank or whose `homepage` is not such a URL is skipped with a warning naming the app and field; the rest of the inventory still loads.

```yaml
  lazygit:
    description: |
      Simple terminal UI for git commands.
      Stage hunks, rebase and resolve conflicts from one screen.
    homepage: https://github.com/jesseduffield/lazygit
```

Install state is not an inventory field. See [Install State](#install-state).

## Versions

An app can offer several versions from one definition. Users pick one with `aplet install APP@VERSION`; without `@VERSION`, Aplet installs the app's default version.

```yaml
apps:
  nodejs:
    versions:                 # version name: value the custom installer receives
      latest: node            # nvm's name for the newest Node.js
      lts: lts/*
      '22':                   # empty: the value equals the name
      '20':
    default_version: lts      # 'latest' when absent
    installers:
      macos_linux:            # one installer serves every version
        - cmd: nvm install {{app:version}}
    managers:
      winget:
        candidate: OpenJS.NodeJS
        versions:             # what winget receives for each name
          lts: 22.11.0
          '22': 22.11.0
          '20': 20.18.0
```

- `versions` is a list of names (each value equals its name) or a mapping from name to value. A value is a string, empty, or a [resolver](custom-installers.md#version-resolvers) that computes it at install time. Quote numeric names such as `'22'` so YAML keeps them as text. Names cannot contain spaces or `@`.
- `default_version` must name a declared version or `latest`.
- `latest` exists for every app, declared or not. An app without `versions` installs exactly as it always did.
- Version values feed custom installers only, through [`{{app:version}}`](custom-installers.md#app-placeholders). Package managers never see them: a manager receives its own `managers.<manager>.versions` value for the name, otherwise the name itself, and nothing for `latest` (the manager installs its newest version).

Which methods can install a version:

| Method | `latest` | Declared version | Any other version |
|---|---|---|---|
| Custom installer using `{{app:version}}` | yes | yes | no |
| Custom installer without `{{app:version}}` | only when it is the default | only when it is the default | no |
| apt, dnf, yum, zypper, choco, winget, npm, pip, pipx, cargo, gitnest | yes | yes | yes, passed unchanged |
| pacman, yay, apk, brew, scoop, flatpak, snap, cargo with a `git` source | yes | no | no |

An installer that never uses `{{app:version}}` installs the same thing whatever you ask for, so Aplet uses it only for the default version. Aplet picks the first method in preference order that can install the requested version, skipping the others. When none can, it installs nothing for that app and reports the declared versions and why each method was skipped. `managers.<manager>.versions` on a manager that cannot install versions accepts only `latest`.

Dependencies installed with `--needed`, and managers installed first through a [provider](#provided-managers), install their [pinned](configuration.md#version-pins) version, else their default version, whatever version you request for the app that needs them. An installed app moves to another version only when you ask for one; see [Switching Versions](cli.md#switching-versions).

`aplet inv show APP` and `aplet inv list --details` show the versions on the `versions` line, with the default marked.

### Migrating version keys

The gitnest `tag` key and the winget and pip `version` keys were removed. An entry that still uses them is skipped with an error that points here. Declare the version on the app instead:

```yaml
# Before
uv:
  managers:
    gitnest:
      candidate: github/astral-sh/uv
      tag: 0.9.0

# After
uv:
  versions: ['0.9.0']
  default_version: '0.9.0'
  managers:
    gitnest:
      candidate: github/astral-sh/uv
```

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

Choose the platform key by what the step needs, not by where you tested it. Key on `linux` the steps that work on every Linux host, and on `glibc` the steps that download programs built only for glibc (prebuilt binaries, AppImages, installers that stop without glibc), so musl hosts such as Alpine report no method instead of installing a program that cannot start. Uninstallers and probes that only remove or look for files usually stay on `linux`. See [C Library Tokens](custom-installers.md#c-library-tokens).

`aplet inv show APP` lists both levels on the `post_install` line, with manager hooks shown as `MANAGER/PLATFORM`.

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
    version: latest       # version name installed
  mytool:
    installed: true
    source: user
    method: linux
    version: '2.0'
    version_value: v2.0.1 # value the method received; absent when it received none
  htop:
    installed: false
```

- A successful `aplet install` records the app as installed, together with the layer and method used, the version name installed, and the version value the method received (fixed, resolved, or the manager's value). A manager installing its newest version receives no value, so none is recorded. A successful `aplet uninstall` records it as not installed.
- Entries are keyed by app name and apply to whichever layer currently defines that name, so moving a definition between layers keeps its recorded state.
- `aplet uninstall` follows the recorded method: a package-manager install is removed with the recorded package and settings; a custom-installer install runs the uninstaller of the same name only while the same layer still defines the app. Without a recorded method, the uninstall method is selected from the current definition.
- An app recorded as installed that no layer defines without excluding it is **orphaned**. `aplet inv list` names orphans after the listing, marking those a layer still defines but [excludes](configuration.md#filters), and `aplet inv list --json` reports them in `result.orphans`. Orphans installed through a package manager can still be uninstalled, and so can orphans whose recorded layer still defines them but excludes them, with that definition; the others are reported and left untouched.
- A recorded value takes precedence over detection. Without one, Aplet falls back to probes, manager queries, and `PATH` lookup. `aplet install -f` still bypasses the installed check.
- The file is machine-written. If it cannot be parsed, Aplet warns, names the file, and continues as if no state were recorded.
- The state file records the version **name** Aplet installed (such as `latest`), not the version on the host. The versions actually installed are read from the host each time they are shown; see [Installed versions](cli.md#installed-versions).

### Version Command

Package managers tell Aplet which version of an app they installed. For apps that no manager reports, such as those installed by custom installers, declare `version_check`: a read-only command that prints the installed version. Aplet runs it and finds the version in its output; you do not parse it yourself.

```yaml
apps:
  pyenv:
    version_check: pyenv --version          # prints "pyenv 2.4.17"
  mytool:
    version_check:
      cmd: mytool info                       # prints "Release 2024.1-b3"
      pattern: 'Release (?P<version>\S+)'
```

- The short form is the command. The extended form takes `cmd` and an optional `pattern`, a regular expression whose `version` group (or whole match, without that group) is the version; use it when the output is unusual.
- Without `pattern`, the version is the first dotted version in the output, such as `2.47.1`, `v20.11.1`, or `1.3.0-rc1`, with the leading `v` dropped. Standard output is searched first, then standard error, whatever the exit status.
- The same command runs on every platform, through the shell of [`cmd` actions](custom-installers.md). It may use `{{app:name}}`; other placeholders make the entry invalid, as do an empty command, a mapping without `cmd`, or a pattern that is not a valid regular expression.
- It runs without elevation, with standard input closed, and stops after 10 seconds. A command that fails to start, times out, or prints no version leaves the version unknown (`?`), without failing anything.
- It runs when versions are shown (`aplet inv list -V`, `--details`, `aplet inv show`, the TUI details) for an installed app whose package managers report no version, and in `aplet doctor` for every app Aplet installed, to find [version drift and shadowed commands](cli.md#version-checks). Keep it read-only: it must not change anything.

[Probes](probes.md) tell whether an app is installed; `version_check` tells which version. Use both when you need both.

## Editing The Inventory

Inventories are human-authored files. Install, uninstall, and other runtime operations never modify them.

`aplet inv add --source <file>` and `aplet inv rm <name>` edit your user inventory, or the file given with `--inventory PATH`, in place. The built-in inventory is read-only. Edits preserve comments, blank lines, `|` block scalars, and entry order:

- `inv add` appends the new app to the end of `apps`, together with the comments inside its definition in the source file. With `--force`, an existing app is replaced in its original position.
- `inv rm` removes only that app's entry. Comments placed directly after the removed entry, before the next app, belong to the removed entry and are removed with it.

Indentation is normalized to Aplet's style (two spaces per level, list items indented under their key) on the first edit; later edits do not reformat the file.

Both commands refuse a file that defines an app more than once or repeats a key, naming the lines and suggesting `aplet doctor --inventory PATH`, and leave every file unchanged. `inv add` also refuses a source file that repeats a key.

The TUI's [app editor](tui.md#editing-apps) creates, edits, renames, and removes apps with a form and validation as you type. It changes only the edited entry: every other line of the file, indentation included, stays as it was. Editing an app of a read-only inventory saves a copy, comments included, to your user inventory.

### Validating an inventory

After editing an inventory by hand, check it with `aplet doctor --inventory PATH`. It works on any inventory file, registered or not, and reports a missing header or `apps` mapping, invalid YAML, invalid app entries (including apps defined more than once and repeated keys, with their lines), and dependencies that neither the file nor your configured inventories define. Add `--strict` to fail on warnings too, for example in the CI pipeline of a shared inventory:

```bash
aplet doctor --inventory ~/shared/alice.yml
aplet doctor --inventory ./team.yml --strict
```

`aplet doctor` without `--inventory` checks every configured inventory together with your config, install state, and package managers. See [Doctor](cli.md#doctor).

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
  rustup:
    provides:
      - cargo
```

`provides` takes names of managers Aplet supports; any other value makes the entry invalid. When an app is named like the manager, it is the provider and `provides` declarations of other apps are ignored. Otherwise the single app that lists the manager is the provider. When several apps list it, none is used, and Aplet warns about the clash on each run: keep `provides` in one app, or name one app like the manager.

Uninstalling a provider first uninstalls the apps recorded as installed through the managers it provides; see [Uninstalling a provider](package-managers.md#uninstalling-a-provider).

## Classification

Use `category` for hierarchy and `tags` for cross-cutting filters. See [](taxonomies.md) for the recommended shared vocabulary.

Categories and tags also drive [app patterns](configuration.md#app-patterns), so consistent ones make a large inventory easy to curate: `exclude: ['tag:games']` on a source leaves out every game, `include: ['category:development']` keeps only development tools, and `aplet inv hide 'tag:beta'` hides beta apps from your listings without removing them from the catalog.
