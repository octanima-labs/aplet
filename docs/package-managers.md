# Package Managers

Package-manager entries define how an inventory app maps to one or more backend adapters. Backends are selected by availability and preference order.

## Package sources and upgrades

Installing an app never upgrades other installed software or the package manager itself. Before an install, Aplet adds the GPG key and repo the entry declares, then refreshes the manager's package sources only when the install needs them:

- **apt** refreshes its sources (`apt-get update`) before every install.
- **pacman** syncs its databases (`pacman -Sy`) only when the install has just added a repo or changed an existing one; otherwise it installs against the databases already on the host. Syncing without upgrading is a partial upgrade, which Arch does not support, so the sync is limited to the case where a repo has no usable local database yet; packages from that repo may still pull newer dependencies. When the local databases are stale and a mirror no longer serves a package, the install fails with pacman's error and the host is left as it was: run `pacman -Syu` yourself when you are ready to upgrade.
- **Every other manager** runs no separate refresh: dnf, yum, zypper, apk, and winget refresh missing or expired metadata on their own; brew, scoop, flatpak, and cargo fetch what the install needs; choco, npm, pip, pipx, snap, yay, and gitnest have no sources to refresh.

In the library API (`aplet.managers`), every adapter separates two operations:

- `update()` refreshes the package sources (indexes, databases, metadata) and leaves installed software unchanged. Adapters without sources do nothing.
- `upgrade()` installs newer versions of installed software: everything, or only the given targets where the manager supports them. brew, scoop, choco, and gitnest have no upgrade operation and raise `NotImplementedError`; cargo raises it when no target is given.

| Manager | `update()` | `upgrade()` |
|---|---|---|
| apt | `apt-get update` | `apt-get update`, then `apt-get upgrade -y` |
| pacman | `pacman -Sy` | `pacman -Syu` |
| yay | `yay -Sy` | `yay -Syu` |
| yum | `yum makecache` | `yum update -y` |
| dnf | `dnf makecache` | `dnf upgrade --refresh -y` |
| zypper | `zypper refresh` | `zypper update` |
| apk | `apk update` | `apk upgrade [TARGETS]` |
| brew | `brew update` | not supported |
| scoop | `scoop update` | not supported |
| flatpak | `flatpak update --appstream` | `flatpak update [TARGETS]` |
| npm | nothing | `npm update [TARGETS]` |
| pip | nothing | `pip install --upgrade TARGETS`, or pip itself |
| pipx | nothing | `pipx upgrade TARGETS`, or `pipx upgrade-all` |
| cargo | nothing | `cargo install --locked TARGETS`; no targets is not supported |
| snap | nothing | `snap refresh [TARGETS]` |
| winget | `winget source update` | `winget upgrade --id ID --exact` for each target, or `winget upgrade --all` |
| choco, gitnest | nothing | not supported |

## Exact versions

`aplet install APP@VERSION` installs an exact version through the managers that support it. Each manager receives its value from [`managers.<manager>.versions`](inventory.md#versions), otherwise the version name:

| Manager | Command for version `V` |
|---|---|
| apt | `apt-get install -y PKG=V` |
| zypper | `zypper install PKG=V` |
| dnf, yum | `dnf install -y PKG-V`, `yum install -y PKG-V` |
| choco | `choco install -y PKG --version V` |
| winget | `winget install --id ID --exact --version V` |
| npm | `npm install -g PKG@V` (a tag already in `candidate`, such as `@latest`, is replaced) |
| pip, pipx | `pip install PKG==V`, `pipx install PKG==V` |
| cargo | `cargo install --locked CRATE@V`; another installed version is replaced in place |
| gitnest | the release tagged `V` |

pacman, yay, apk, brew, scoop, flatpak, and snap install only `latest`, so Aplet skips them when another version is requested; so does a cargo entry with a `git` source. An exact version needs a `candidate` that names one package. The distribution managers can install only versions their repositories still carry; when the version is gone, the install fails with the manager's error and nothing is recorded.

## Manager bootstrap

A package manager that is missing on the host can be installed first, when an inventory app provides it. The app named like the manager provides it (the bundled `gitnest` app provides the `gitnest` manager), and so does an app that lists it in [`provides`](inventory.md#provided-managers) (the bundled `nodejs` app provides `npm`, and the bundled `rustup` app provides `cargo`). Such a manager is **bootstrappable** while its provider is not installed and can be installed on this host, directly or by bootstrapping another manager first.

- Methods available right now always win: a bootstrappable manager is used only when the app has no available manager or custom installer, following the preference order.
- `aplet install --needed APP` installs the provider first, before `APP`'s dependencies, then installs `APP` with the new manager. Without `--needed`, Aplet installs nothing for `APP` and tells you which manager is missing and how to get it.
- `aplet inv list --all` shows a bootstrappable manager as `+name` in the `METHOD` column (and among `METHODS` with `--all-methods`), and `aplet inv show APP` shows `MANAGER (installs 'PROVIDER' first)` on the `managers` line. The TUI's details show `+name` in both places and name the provider when you hover over the section.
- Aplet never upgrades or repairs a manager. When the provider is installed but the manager is still unusable (for example a gitnest that is too old), the manager is reported as unavailable with the reason.

After a provider installs, Aplet adds the user tool directories that exist to its own `PATH` for the rest of the run: `~/.local/bin`, cargo's `bin` directory (under `CARGO_HOME`, default `~/.cargo`), pyenv's `bin` and `shims` directories (under `PYENV_ROOT`, default `~/.pyenv`), and on Windows also pyenv-win's `bin` and `shims` directories and the per-user Python `Scripts` directories. It warns once for each directory it adds, because your shell does not include it yet: add it to your shell profile to use the tools installed there outside Aplet. Aplet never edits shell profiles.

Later Aplet commands in the same shell do not get these directories: until you open a new shell, an app installed through a bootstrapped manager cannot be uninstalled, and Aplet reports that the manager is unavailable instead of running anything.

A provider that puts its manager anywhere else on the `PATH` only for new shells cannot be used in the same run. For example, the bundled `nodejs` app installs Node.js through nvm, whose directory depends on the Node.js version: the install of the app that needs `npm` fails with a hint to open a new shell and rerun the command. `nodejs` stays recorded as installed, so the rerun goes straight to the app.

### Python tooling chain

On a bare host, `aplet install --needed APP` for an app that needs gitnest runs the chain `pyenv` → `pipx` → `gitnest` → `APP` in one run:

- The bundled `pipx` app depends on `pyenv` and installs pipx with `pip install --user` on pyenv's global Python, on every platform. pyenv's Python is not "externally managed" (PEP 668), so this works on Arch, Debian 12+, and other systems whose Python refuses user installs, and pipx apps can use any Python you add with pyenv (`pyenv install 3.12`, then `pipx install --python 3.12 APP`).
- The bundled `pyenv` app installs what pyenv needs on each platform (on Linux, `curl`, `git`, and the build packages; on Windows, nothing extra), installs pyenv, builds Python 3.14 (on Windows, pyenv-win downloads it), and sets it as the global version. Building Python takes several minutes, and Aplet shows no output while it runs; a failed build is reported without pyenv's error, which pyenv keeps in a `/tmp/python-build.*.log` file.
- On Windows, the bundled `pyenv` app installs pyenv-win (running its installer with the execution policy bypassed for that script only) and the bundled `pipx` app adds pip's user scripts directory (for example `%APPDATA%\Python\Python314\Scripts`) to your user `PATH`. Windows blocks PowerShell scripts by default, including pyenv-win's `pyenv.ps1`: run `pyenv.bat`, or allow local scripts with `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` as pyenv-win recommends. On Windows the bundled `git` app installs Git for Windows through winget when Chocolatey is missing, and the bundled `winget-client` app installs WinGet's PowerShell module, which speeds up listings (see [Faster install detection](#faster-install-detection)).
- pipx needs a global pyenv version. If you already use pyenv without one, run `pyenv global VERSION` first; otherwise the pipx install reaches the system Python and fails.
- pipx runs on the pyenv version that was global when it was installed. Removing that version with `pyenv uninstall` breaks pipx and its apps; reinstall pipx (`aplet install -f pipx`) and run `pipx reinstall-all`.

### Rust toolchain

`aplet install --needed APP` for an app that only cargo installs runs `rustup` → `APP` in one run. The bundled `rustup` app installs the stable toolchain with the official installer (`rustup-init`) on every platform, and first installs the C toolchain cargo needs to link any crate, because rustup itself installs without one and the first build would fail:

| Host | Installed first |
|---|---|
| Debian, Ubuntu, Kali | `gcc libc6-dev curl ca-certificates` (apt) |
| Fedora, RHEL, CentOS | `gcc` (dnf) |
| openSUSE | `gcc` (zypper) |
| Arch, Manjaro | `gcc` (pacman) |
| Alpine | `gcc musl-dev curl` (apk) |
| macOS | the Xcode Command Line Tools |
| Windows | the Visual Studio 2022 Build Tools, with the x64/x86 C++ tools and the Windows SDK |

- **macOS**: when the Command Line Tools are missing, the install opens Apple's installation dialog and fails, asking you to finish that install and rerun the command. This step has not been checked on a real Mac yet.
- **Windows**: the Build Tools are installed through winget, without questions, only when no Visual Studio installation provides the C++ tools. They take about 4 GB and 3 minutes, and need administrator rights: run Aplet from an elevated shell, or accept the Windows prompt.
- **PATH**: rustup adds `~/.cargo/bin` to your shell profile (on Windows, to your user `PATH`) for new shells; Aplet adds it to its own `PATH` for the rest of the run.
- Distribution packages of cargo are not used: Debian 12 ships Rust 1.63 and Ubuntu 24.04 Rust 1.75, too old for many current crates.

### Uninstalling a provider

Uninstalling an app that provides a manager first uninstalls, through that manager, every app recorded as installed through it, orphans included, and follows the chain (uninstalling `pipx` also uninstalls the apps installed through `gitnest` when gitnest was installed through pipx). The plan marks them as `[dependent]`, a warning names them, and the question defaults to no; `--yes` approves it. When a dependent cannot be uninstalled, the provider stays installed. See [Uninstalling a provider](cli.md#uninstalling-a-provider).

The warning also lists the packages the manager holds that Aplet does not manage, such as crates installed with `cargo install` by hand. Aplet leaves them as they are; what happens to them depends on the provider:

| Provider | Packages installed outside Aplet |
|---|---|
| `rustup` | Deleted: `rustup self uninstall` removes `~/.cargo/bin` with every crate in it. |
| `pipx` | Kept, and they keep working, but no `pipx` command is left to upgrade or remove them. |
| `nodejs` | Kept with the Node.js installation that holds them (with nvm, the Node.js version), but no `npm` command is left on the `PATH`. |
| `gitnest` | Kept with their gitnest records, and they keep working, but no `gitnest` command is left to manage them. |

## Flatpak

```yaml
apps:
  firefox:
    candidate: firefox
    managers:
      flatpak:
        candidate: org.mozilla.firefox
        # remote_name: flathub
        # repo: https://flathub.org/repo/flathub.flatpakrepo
        # user: false
```

Flatpak defaults:

- `remote_name`: `flathub`
- `repo`: `https://flathub.org/repo/flathub.flatpakrepo`
- `user`: `false`

If a custom Flatpak repo is used, `remote_name` must be set explicitly.

## apk

```yaml
apps:
  docker:
    managers:
      apk:
        candidate: docker docker-cli-compose
  ripgrep-by-command:
    managers:
      apk:
        candidate: cmd:rg
```

An `apk` entry is empty or sets `candidate`: one or more whitespace-separated Alpine package names, or names a package provides, such as `cmd:rg`. All of them install in one apk transaction, and the app counts as installed when every one is installed, whoever installed it.

- **Unattended**: Aplet runs `apk --no-interactive --no-progress add PKG…` and `… del PKG…`, so apk asks nothing even when `/etc/apk/interactive` exists. Uninstalling also removes the dependencies no other package needs. Both run through `sudo` unless Aplet runs as root.
- **Where it is usable**: on hosts whose system apk manages (it has `/etc/apk/world`) with apk-tools 3 or later (Alpine 3.23 on). Elsewhere `aplet info` and `aplet doctor` list `apk` as found but unusable, with the reason, and Aplet never chooses it. See [Alpine Linux](getting-started.md#alpine-linux) for the prerequisites.
- **Only `latest`**: `apk add PKG=VERSION` would pin the package in the system's world file for good, and an Alpine branch keeps one version of each package.
- **No repositories or keys**: an entry that declares `repo` or `gpg` is invalid; adding or removing apk repositories and signing keys is not supported yet. In the library API, `Apk.list_repos()` and `Apk.list_gpg()` read the configured ones.

## gitnest

`gitnest` installs apps published as release assets on GitHub, GitHub Enterprise, GitLab (gitlab.com and self-managed), and the other forges [gitnest](https://github.com/octanima-labs/gitnest) supports. gitnest picks the asset for the host's OS, architecture, and libc, extracts it, creates launchers if asked, and keeps its own install records. Aplet drives the gitnest CLI and reads its documented YAML output.

```yaml
apps:
  uv:
    managers:
      gitnest:
        candidate: github/astral-sh/uv       # PROVIDER/OWNER/REPO, required
        # asset: '*musl*.tar.gz'             # an extension (.tar.gz) or a file name pattern
        # asset_name: [musl]                 # substrings the asset must contain; '^x' excludes x
        # versions: {'0.9': 0.9.0}           # version name to release tag
        # links: [uv, uvx]                   # launchers, NAME or NAME:PATH; none when absent
  opencode:
    managers:
      gitnest:
        candidate: github/anomalyco/opencode
        asset_name: ['^desktop', '^baseline']  # skip the desktop app and the non-AVX2 builds
        links: [opencode]                      # opencode on Linux/macOS, opencode.exe on Windows
  joplin:
    managers:
      gitnest:
        candidate: github/laurent22/joplin
        links: [joplin]                        # the AppImage on Linux
        windows_installer:                     # Windows only: the setup instead of the portable build
          asset: '*Setup*.exe'
          args: /S /currentuser                # silent, per user; Aplet runs it
          program: Joplin                      # verifies the install
  glab:
    managers:
      gitnest:
        candidate: gitlab/gitlab-org/cli
  tool:
    managers:
      gitnest:
        candidate: gitlab/group/subgroup/tool   # nested groups are part of the owner
```

gitnest fields:

- `candidate` is required and names the repository as `PROVIDER/OWNER/REPO`. The app-level `candidate` is not used for gitnest.
- The release is the [requested version](inventory.md#versions): its `managers.gitnest.versions` value, otherwise the version name, is the release tag; `latest` uses the latest stable release. Tags may contain `/`. To pin a release, declare it in `versions` and set it as `default_version`. The former `tag` key is rejected with an error pointing to `versions`.
- `asset` narrows the asset: an extension such as `.tar.gz`, `.AppImage`, or `.zip`, or a quoted pattern such as `'*musl*.tar.gz'`. Without it, gitnest's own `assets.<os>.preferred_extensions` setting (`gitnest config`) chooses the kind.
- `asset_name` is a list of case-insensitive substrings the chosen asset must contain; a leading `^` excludes assets that contain the rest (`'^msi'`, `'^desktop'`). Each item is passed as gitnest `--asset-name`. Unlike a pattern in `asset`, the same filters work on every OS, so one entry serves Linux, macOS, and Windows. `asset` and `asset_name` combine.
- `links` lists launchers, each `NAME` or `NAME:PATH` (path inside the installed app). For `NAME` alone, gitnest picks the executable named `NAME`, ignoring case, `.AppImage`, and Windows suffixes such as `.exe`; otherwise the only executable it detects. So `links: [rg]` links `rg` on Linux and macOS and `rg.exe` on Windows, and `links: [joplin]` links the versioned Joplin AppImage. When neither rule picks exactly one executable, the install fails and gitnest lists the executables; use `NAME:PATH` then. Each launcher also gets a menu shortcut; on Linux, gitnest gives it the app's icon (from the AppImage, or an icon the archive ships). Without `links`, no launcher or menu shortcut is created. Install kinds without launchers, such as Windows installers, ignore `links`.
- `windows_installer` applies only on Windows hosts. gitnest never runs Windows installers (`.msi`, and `.exe` files whose name contains `setup`, `installer`, or `install`), and selects one only when asked, so by default it picks archives and standalone executables, such as a portable build. `windows_installer` asks for the installer and says how Aplet runs it:
  - `asset` (required) is the installer's extension or pattern (`.msi`, `'*Setup*.exe'`), used on Windows in place of `asset`.
  - `args` are the installer's own command-line switches for an unattended run, written exactly as the installer expects them (for example `/S /currentuser` for electron-builder setups, `/qn` for MSI, `/VERYSILENT` for Inno Setup). Aplet runs the installer with them (`msiexec /i FILE ARGS` for `.msi`), waits up to 30 minutes, and then records it with `gitnest install --confirm`. An installer that exits with an error, or is still running after 30 minutes (Aplet stops it), fails the install and nothing is recorded.
  - `program` is a name Windows lists for the installed program (Settings > Apps). The confirmation passes it as `--program`, so the install counts only when Windows lists it.
  - Without `args`, Aplet runs nothing: it shows gitnest's command to run the installer and confirm it, and reports the install as a manual step. After you run that command, the app counts as installed.

  Prefer per-user switches: an installer that needs administrator rights fails unless Aplet runs elevated.

To check an entry before adding it, ask gitnest which asset it would pick on each OS, without downloading:

```bash
gitnest install -D --dry-run --os windows --asset-name ^desktop --asset-name ^baseline github/anomalyco/opencode
```

### Installing gitnest

The `gitnest` manager is available only when `gitnest` 0.7.0 or later (YAML schema 2) is on `PATH`; 0.7.0 hands Windows installers off instead of running them. On Windows, Aplet runs gitnest only as an executable: when the first `gitnest` on `PATH` is a `.bat` or `.cmd` script (for example a pyenv-win shim), Aplet uses a `gitnest.exe` found later on `PATH`, and without one the manager is unavailable, because `cmd.exe` rewrites arguments such as `^portable` on their way through the script. `aplet install gitnest` installs gitnest with pipx, which creates `gitnest.exe`. Aplet checks it once per run with `gitnest --yaml --version`; `aplet info` shows `gitnest` as unavailable with the reason when it is missing, too old, or speaks an unknown YAML schema.

gitnest is published on PyPI. The bundled inventory defines a `gitnest` app that installs it through `pipx`, so `aplet install gitnest` installs it, and `aplet install --needed APP` installs it first when `APP` needs it (see [Manager bootstrap](#manager-bootstrap)). Outside Aplet, `pipx install gitnest` does the same. Aplet never upgrades gitnest: when the installed one is too old, upgrade it yourself (`pipx upgrade gitnest`).

### Behavior

- Aplet runs gitnest with stdin closed, so gitnest never asks a question. When gitnest cannot choose a single asset, the install fails and gitnest's list of candidates and hint are shown; set `asset` or `asset_name` to choose.
- Aplet runs gitnest with your environment. gitnest calls the forge APIs, and github.com allows 60 unauthenticated requests per hour, which a large batch can exhaust. gitnest reads a token from `GH_TOKEN` (then `GITHUB_TOKEN`) for github.com and `GITLAB_TOKEN` for gitlab.com, before its own `github.token`/`gitlab.token` setting (`gitnest config`). For one run: `GH_TOKEN="$(gh auth token)" aplet install --needed APP...`. A token exported for other tools (for example in CI) is sent to github.com too; `env -u GITHUB_TOKEN aplet ...` leaves it out.
- gitnest keeps several installed versions of an app side by side; the **active** one owns the launchers. An app counts as installed when gitnest has any version of its repository, active or inactive, also when it was installed with gitnest directly. Apps installed without `links` have no active version.
- gitnest's `KEEP_VERSIONS` setting (`gitnest config`, default `3`) decides how many versions stay installed; gitnest removes the oldest inactive ones after an install or update.
- Installing another version of an app that gitnest already has keeps the installed versions ([switching versions](cli.md#switching-versions) works the same way):
  - a version that is installed but inactive becomes active (`gitnest switch`), without a download;
  - a version that is not installed is installed beside the others and becomes active (`gitnest install --update -D`), with the entry's `asset`, `asset_name`, and `links`;
  - `--force` on the active version downloads and installs it again (`gitnest uninstall --tag`, then install), leaving the other versions as they are;
  - without a version (`latest`), Aplet first asks gitnest for the newest stable release (`gitnest release latest`, one API request) and applies the rules above to it.

  Entries without `links` have no active version: a version that is already installed counts as done. Installs that gitnest cannot switch, `.deb`/`.rpm` packages and Windows installers, are removed first and the requested version is installed instead. When gitnest's records do not show the requested version installed (and active, with `links`) afterwards, the install fails.
- `.deb`/`.rpm` assets: gitnest only downloads them. Aplet installs the package with its own `apt`, `dnf`, or `zypper` manager (with `sudo`), then records it with `gitnest install --confirm`. Uninstalling removes the package the same way and confirms with `gitnest uninstall --confirm`.
- Uninstalling removes every installed version of the repository in one step (`gitnest uninstall REPO -y`), including versions installed with gitnest directly, so no version is made active along the way.
- After every install that gitnest reports as successful, including confirmations, Aplet checks that gitnest recorded the repository. When it did not, the install fails and Aplet records nothing.
- Windows installers: uninstalling removes gitnest's record and marks the app uninstalled, but the program stays on the system; Aplet warns to remove it from Windows Settings.
- The entry's own post-install scripts (`managers.gitnest.post_install`) can use `{{install:destination}}`, the directory gitnest installed or extracted the release into (not set for `.deb`/`.rpm`). See [Custom Installers](custom-installers.md#install-destination).
- Python apps published on PyPI belong to the `pipx` manager; use `gitnest` for apps whose installable files exist only as release assets.
- In the bundled inventory, gitnest is a Linux-first fallback, and only for apps whose unpacked release runs with no further setup on every platform where it can be selected (neovim is left out because its Windows zip needs the Visual C++ runtime). Apps with a `gitnest` entry also list the native managers that ship them on every supported release of their platform (distribution managers, `brew`, `winget`), and the default `PREFERENCE` ranks those first. gitnest installs the upstream release where none of them is available, for example lazygit on Debian or Ubuntu. Distribution packages keep the distribution's names: on Debian and Ubuntu, `fd` is `fdfind` and `bat` is `batcat`.

### Migrating from `git`

The `git` manager was removed; Aplet no longer clones repositories, and the `DEFAULT_REPO_DIR` setting is obsolete. An inventory entry that still declares `git` is skipped with an error pointing to `gitnest`, and a `git` entry in `PREFERENCE` is rejected. Rewrite entries like this:

```yaml
# Before
neovim-nightly:
  managers:
    git:
      url: https://github.com/neovim/neovim.git
      release: nightly
      candidate: '*AppImage'

# After
neovim-nightly:
  versions: [nightly]
  default_version: nightly
  managers:
    gitnest:
      candidate: github/neovim/neovim
      asset: .AppImage
```

To build from source, install the release source archive with `asset: .tar.gz` and run the build in the entry's own `post_install` with `{{install:destination}}`. See [Install Destination](custom-installers.md#install-destination).

## npm

```yaml
apps:
  typescript:
    candidate: typescript
    managers:
      npm:
        candidate: typescript
```

npm notes:

- npm does not use Aplet-managed repo or GPG configuration.
- Inventory-driven npm installs always use global npm installs.
- `Npm.prepare()` is intentionally a no-op, so npm installs never upgrade other packages.
- Local npm install, uninstall, upgrade, and list-installed behavior remain available only through the direct `Npm` wrapper API using `global_install=False`.

## winget

`winget` installs Windows apps through [WinGet](https://learn.microsoft.com/windows/package-manager/winget/), the package manager that ships with Windows 10 (1809 and later) and Windows 11.

```yaml
apps:
  git:
    managers:
      winget:
        candidate: Git.Git      # exact WinGet package ID, required
        # source: winget        # winget (default), msstore, or another configured source
        # scope: user           # user or machine; WinGet's default when absent
        # versions: {'2': '2.47.1'}  # version name to exact WinGet version
```

winget fields:

- `candidate` is required and is the exact package ID (`winget search NAME` shows it). The app-level `candidate` is not used for winget.
- `source` and `scope` are optional.
- A [requested version](inventory.md#versions) reaches WinGet as `--version`: its `managers.winget.versions` value, otherwise the version name. Quote versions so YAML keeps them as text. The former `version` key is rejected with an error pointing to `versions`.

### Behavior

- Every command matches the ID exactly, runs the installer silently without prompts, and accepts the package and source agreements on your behalf.
- Installing a package that is already installed counts as installed. An install that needs a restart counts as installed, and Aplet warns that Windows must restart to finish it.
- `aplet install -f APP` reinstalls the package (`winget install --force`).
- An app counts as installed when WinGet reports its ID as installed (`winget list --id ID --exact`), also when it was installed by hand or by another tool that WinGet recognizes. Uninstalling removes it the same way. Listings check every WinGet app with one query when the WinGet PowerShell module is installed (see [Faster install detection](#faster-install-detection)), otherwise one app at a time.
- Installs run no separate source refresh; WinGet refreshes its own sources.
- WinGet sources are not managed by Aplet: add custom sources with `winget source add` yourself (it needs administrator rights).
- Aplet does not elevate winget. Installers that need administrator rights show the Windows elevation prompt; when it is declined or cannot be shown, the install fails with a hint to run Aplet from an elevated terminal or to set `scope: user` when the package supports it.
- In custom installer and uninstaller actions, a `winget` key takes a list of exact package IDs.

### Faster install detection

Listings (`aplet inv`, `inv list`, `inv search`, `inv show`) check whether each WinGet app is installed. Without help, Aplet asks `winget` about each app in turn, which takes about a second per app. With WinGet's PowerShell module, `Microsoft.WinGet.Client`, Aplet asks about all of them in one query with the same answers: on a test host with the 15 bundled WinGet apps, `aplet inv list --all` took 8 seconds instead of 15. Aplet uses the module automatically once it is installed, and works without it. Installs and uninstalls do not use it.

Install the module with Aplet:

```powershell
aplet install winget-client
```

It installs the module for your user only, without administrator rights and without questions; `aplet uninstall winget-client` removes it.

To install it yourself instead, also for your user only and without administrator rights:

- From Windows PowerShell (`powershell.exe`, built into Windows), which both PowerShell editions then load:

  ```powershell
  Install-Module Microsoft.WinGet.Client -Scope CurrentUser
  ```

  Keep `-Scope CurrentUser`: Windows PowerShell's default installs for all users, which needs administrator rights. It may first ask to install the NuGet provider and to trust the PowerShell Gallery; answer yes to both.
- From PowerShell 7 (`pwsh`), the same command or `Install-PSResource Microsoft.WinGet.Client`. Aplet then runs the module through `pwsh`, which must stay installed.

### Order and availability

`winget` ranks after `choco` and `scoop`, both in the default `PREFERENCE` and when Aplet picks the default package manager. A host where you installed Chocolatey or Scoop keeps using them; put `winget` first in `PREFERENCE` to prefer it.

The manager is available when `winget` is on `PATH`. WinGet is missing on Windows Server 2019 and 2022, on some LTSC images, in Windows Sandbox, and for services running as SYSTEM, and a new user profile gets it only a few minutes after the first sign-in. Aplet does not install WinGet.

## yay

```yaml
apps:
  visual-studio-code:
    candidate: code
    managers:
      yay:
        candidate: visual-studio-code-bin
```

yay notes:

- yay does not use Aplet-managed repo or GPG configuration.
- Inventory-driven yay installs neither sync the databases nor upgrade (`yay -Sy` / `yay -Syu`).
- Direct `Yay.install()` uses `--noconfirm --needed`.
- Direct `Yay.uninstall()` uses `--noconfirm`.
- `Yay.list_installed()` is available as a wrapper-only feature.

## snap

```yaml
apps:
  vscode:
    candidate: code
    managers:
      snap:
        candidate: code
        # channel: edge
        # classic: true
```

snap notes:

- snap does not use Aplet-managed repo or GPG configuration.
- Inventory-driven snap installs do not trigger `snap refresh`; `Snap.upgrade()` runs it.
- `channel` is optional and only affects install.
- `classic` is optional, defaults to `false`, and only affects install.
- `Snap.list_installed()` is available as a wrapper-only feature.

## pipx

```yaml
apps:
  httpie:
    candidate: httpie
    managers:
      pipx:
        candidate: httpie
        # global: false
        # include_deps: false
        # python: python3.12
        # fetch_missing_python: false
        # preinstall:
        #   - setuptools
        # index_url: https://pypi.org/simple
        # system_site_packages: false
        # editable: false
        # pip_args: "--pre"
        # include_injected: false
```

pipx notes:

- pipx does not use Aplet-managed repo or GPG configuration.
- Inventory-driven pipx installs do not trigger `pipx upgrade` or `pipx upgrade-all`.
- `aplet install -f ...` becomes a true `pipx reinstall` when the app is already installed.
- Inventory-managed pipx installs default to user scope; set `global: true` to use `pipx --global`.
- `suffix` is intentionally not supported yet in inventory entries.

## cargo

```yaml
apps:
  sd:
    managers:
      cargo:
  sqlx-cli:
    managers:
      cargo:
        features: [postgres, rustls]
        no_default_features: true
        # locked: true
  tool:
    managers:
      cargo:
        git: https://github.com/owner/tool
        tag: v1.2.0   # or branch: main, or rev: 0123abc
```

A `cargo` entry is empty or sets any of:

- `candidate`: one or more whitespace-separated crate names (the app-level `candidate`, else the app name, by default).
- `locked`: build with the crate's own `Cargo.lock` (`--locked`); `true` by default, as most crates recommend. Set `false` to let cargo resolve the dependencies again.
- `features`: features to enable, as a list or a string; `no_default_features: true` turns off the crate's default features.
- `git`: install from a Git repository instead of crates.io, with at most one of `tag`, `branch`, or `rev`. A Git source installs only `latest`.

cargo notes:

- **Source builds**: cargo compiles every crate, which takes from one to several minutes per crate. Crates that link native libraries (OpenSSL, SQLite…) also need those libraries and their headers installed, such as `libssl-dev` and `pkg-config` on Debian. That is why cargo ranks after the native managers and gitnest's prebuilt releases in the default `PREFERENCE`.
- **Per user, no elevation**: crates land in `~/.cargo/bin` (`$CARGO_HOME/bin`, or the install root your cargo configuration sets).
- **Detection**: one `cargo install --list` per command, without network access; a crate counts as installed whoever installed it.
- **Versions**: `CRATE@V` installs exactly `V`; another installed version is replaced in place, older ones included. `aplet install -f` rebuilds (`--force`).
- **Usability**: when `cargo --version` fails, `aplet info` and `aplet doctor` list cargo as found but unusable with the reason; a rustup without a default toolchain suggests `rustup default stable`.
- An entry that declares `repo` or `gpg` is invalid; alternate registries are not supported.
- The library call `Cargo.upgrade(CRATE…)` installs newer versions of the given crates; cargo has no command that upgrades every crate.

## pip

```yaml
apps:
  pyyaml:
    candidate: PyYAML
    managers:
      pip:
        candidate: PyYAML
        # venv: ~/.venvs/demo
```

pip notes:

- pip does not use Aplet-managed repo or GPG configuration.
- Inventory-driven pip installs never upgrade other packages.
- `venv` is an optional inventory field. A [requested version](inventory.md#versions) installs as `PKG==VERSION`; the former `version` key is rejected with an error pointing to `versions`.
- When `venv` is set and missing, Aplet creates the parent directories and runs `python -m venv <path>` before installing or upgrading.
- If `venv` is omitted, Aplet runs plain system `pip`, which may fail on hosts that block system-level installs.
- The library call `Pip.install(TARGET, version=V)` pins `V` only when exactly one target is given; targets that already carry a specifier such as `pkg==1.2.3` are kept as written.
- `Pip.upgrade()` is implemented but inventory-managed installs intentionally do not call it.
- `Pip.upgrade()` with no targets runs `pip install --upgrade pip`.
- The CLI supports `--venv PATH` on `aplet install` and `aplet uninstall`; it is honored only for pip-managed targets and ignored with a warning for other methods.
- The CLI takes exact versions as `aplet install pyyaml@6.0.3`. Pip-style specifiers such as `pyyaml==6.0.3` or `requests>=2.31` are rejected with a hint to use `APP@VERSION`; version ranges are not supported.
