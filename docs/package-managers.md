# Package Managers

Package-manager entries define how an inventory app maps to one or more backend adapters. Backends are selected by availability and preference order.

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

## gtr

`gtr` installs apps published as release assets on GitHub, GitHub Enterprise, GitLab (gitlab.com and self-managed), and the other forges [gtr](https://github.com/octanima-labs/gtr) supports. gtr picks the asset for the host's OS, architecture, and libc, extracts it, creates launchers if asked, and keeps its own install records. Aplet drives the gtr CLI and reads its documented YAML output.

```yaml
apps:
  uv:
    managers:
      gtr:
        candidate: github/astral-sh/uv       # PROVIDER/OWNER/REPO, required
        # tag: 0.9.0                         # default: latest stable release
        # asset: '*musl*.tar.gz'             # an extension (.tar.gz) or a file name pattern
        # links: ['uv:uv', 'uvx:uvx']        # NAME:PATH launchers; none when absent
  glab:
    managers:
      gtr:
        candidate: gitlab/gitlab-org/cli
  tool:
    managers:
      gtr:
        candidate: gitlab/group/subgroup/tool   # nested groups are part of the owner
```

gtr fields:

- `candidate` is required and names the repository as `PROVIDER/OWNER/REPO`. The app-level `candidate` is not used for gtr.
- `tag` selects a release; without it gtr uses the latest stable release. Tags may contain `/`.
- `asset` narrows the asset: an extension such as `.tar.gz`, `.AppImage`, or `.zip`, or a quoted pattern such as `'*musl*.tar.gz'`. Without it, gtr's own `assets.<os>.preferred_extensions` setting (`gtr config`) chooses the kind.
- `links` lists launchers as `NAME:PATH` (path inside the extracted app). Without `links`, no launcher or menu shortcut is created.

### Installing gtr

The `gtr` manager is available only when `gtr` 0.4.0 or later (YAML schema 2) is on `PATH`. Aplet checks it once per run with `gtr --yaml --version`; `aplet info` shows `gtr` as unavailable with the reason when it is missing, too old, or speaks an unknown YAML schema. The bundled inventory does not define a `gtr` app, because the PyPI name `gtr` belongs to an unrelated project. gtr's repository is private for now, so installing it needs SSH access to it: `pipx install git+ssh://git@github.com/octanima-labs/gtr.git`. When one of your inventories defines an app named `gtr`, Aplet suggests `aplet install gtr` for apps that need it.

### Behavior

- Aplet runs gtr with stdin closed, so gtr never asks a question. When gtr cannot choose a single asset, the install fails and gtr's list of candidates and hint are shown; set `asset` to choose.
- gtr keeps several installed versions of an app side by side; the **active** one owns the launchers. An app counts as installed when gtr has any version of its repository, active or inactive, also when it was installed with gtr directly. Apps installed without `links` have no active version.
- gtr's `KEEP_VERSIONS` setting (`gtr config`, default `3`) decides how many versions stay installed; gtr removes the oldest inactive ones after an install or update.
- `.deb`/`.rpm` assets: gtr only downloads them. Aplet installs the package with its own `apt`, `dnf`, or `zypper` manager (with `sudo`), then records it with `gtr install --confirm`. Uninstalling removes the package the same way and confirms with `gtr uninstall --confirm`.
- Uninstalling removes every installed version of the repository in one step (`gtr uninstall REPO -y`), including versions installed with gtr directly, so no version is made active along the way.
- Windows installers (`.exe`/`.msi` that gtr runs): uninstalling removes gtr's launchers and record and marks the app uninstalled, but the program stays on the system; Aplet warns to remove it from Windows Settings.
- Post-install scripts can use `{{install:destination}}`, the directory gtr installed or extracted the release into (not set for `.deb`/`.rpm`). See [Custom Installers](custom-installers.md#install-destination).
- Python apps published on PyPI belong to the `pipx` manager; use `gtr` for apps whose installable files exist only as release assets.

### Migrating from `git`

The `git` manager was removed; Aplet no longer clones repositories, and the `DEFAULT_REPO_DIR` setting is obsolete. An inventory entry that still declares `git` is skipped with an error pointing to `gtr`, and a `git` entry in `PREFERENCE` is rejected. Rewrite entries like this:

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
  managers:
    gtr:
      candidate: github/neovim/neovim
      tag: nightly
      asset: .AppImage
```

To build from source, install the release source archive with `asset: .tar.gz` and run the build in a post-install script with `{{install:destination}}`.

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
- `Npm.prepare()` is intentionally a no-op, so npm installs do not trigger `npm update`.
- Local npm install, uninstall, update, and list-installed behavior remain available only through the direct `Npm` wrapper API using `global_install=False`.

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
- Inventory-driven yay installs do not trigger `yay update`.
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
- Inventory-driven snap installs do not trigger `snap refresh`.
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

## pip

```yaml
apps:
  pyyaml:
    candidate: PyYAML
    managers:
      pip:
        candidate: PyYAML
        # version: 1.1.1
        # venv: ~/.venvs/demo
```

pip notes:

- pip does not use Aplet-managed repo or GPG configuration.
- Inventory-driven pip installs do not trigger `pip update`.
- `version` and `venv` are both optional inventory fields.
- When `venv` is set and missing, Aplet creates the parent directories and runs `python -m venv <path>` before installing or updating.
- If `venv` is omitted, Aplet runs plain system `pip`, which may fail on hosts that block system-level installs.
- `version` is only applied automatically when exactly one target is being installed or updated; inline target specifiers like `pkg==1.2.3` are preserved as-is.
- `Pip.update()` is implemented but inventory-managed installs intentionally do not call it.
- `Pip.update()` with no targets runs `pip install --upgrade pip`.
- The CLI supports `--venv PATH` on `aplet install` and `aplet uninstall`; it is honored only for pip-managed targets and ignored with a warning for other methods.
- The CLI also supports inline pip-style target specifiers such as `aplet install pyyaml==6.0.3` or `aplet install requests>=2.31`; those specifiers only affect pip-managed targets and are ignored by other managers.
