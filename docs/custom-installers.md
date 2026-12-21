# Custom Installers

Custom installers are named YAML scripts for install flows that cannot be represented by a package-manager entry alone.

Package-manager wrappers remain the default install path. A custom installer can be forced explicitly with `aplet install --installer <name> <app>`, but otherwise installer selection is preference-driven.

Custom installer names are platform tokens joined with `_`, such as `linux`, `ubuntu_debian`, `macos`, `win`, or `macos_linux`. Uninstallers, post-install hooks, and probes use the same keys. The tokens are:

- `linux`, `macos`, and `win` (alias `windows`).
- Linux distributions: `ubuntu`, `debian`, `kali`, `arch` (alias `archlinux`), `manjaro`, `fedora`, `rhel`, `centos`, `opensuse`, and `alpine`. Distribution tokens combine with each other (`alpine_arch`), but a key that mixes one with `linux` (`linux_alpine`) is invalid.
- C libraries: `glibc` and `musl` (see [C Library Tokens](#c-library-tokens)). They follow the distribution-token rules: they combine with distribution and OS tokens (`glibc_macos`, `musl_arch`), but a key that mixes one with `linux` (`linux_glibc`) is invalid.

A key applies on a host that matches any of its tokens. On Linux, distro-specific installer matching is based primarily on distribution family compatibility from `ID_LIKE`, and only secondarily on exact distro `ID`. Downstream distros like EndeavourOS can therefore match `arch` installers, and postmarketOS (`ID_LIKE=alpine`) matches `alpine` ones. `aplet info` shows the tokens the host matches.

## C Library Tokens

Every Linux host matches `linux`, whatever its C library. Most Linux distributions use glibc; Alpine, postmarketOS, Void Linux (musl variant), and Chimera use musl, and programs built for glibc do not start there. A Linux host also matches the token of its C library:

| Token | Matches | Use it for |
|---|---|---|
| `linux` | Every Linux host | Steps that work on any C library: package-manager actions, scripts that build from source, upstream installers that pick a musl build on musl hosts |
| `glibc` | Linux hosts whose system C library is glibc | Steps that download programs built only for glibc: prebuilt binaries, AppImages, installers that refuse musl |
| `musl` | Linux hosts whose system C library is musl | Steps that need a musl build on any musl distribution, not only Alpine |

Aplet tells the C library from the program interpreter of the system shell, `/bin/sh`: `ld-musl-*` means musl; `ld-linux*`, `ld64.so.*`, or `ld.so.*` means glibc. A Debian host with the musl tools installed still matches `glibc`. When the shell is statically linked, a glibc Python running Aplet still identifies glibc; otherwise, the C library is unknown and the host matches neither token: `glibc` steps are skipped there, and `linux` steps still apply. `aplet info` shows the C library it detected. macOS and Windows hosts match neither token.

Key a step on `glibc` when it would install something that cannot run on musl. On a musl host, an app whose only methods for Linux are `glibc` steps has no install method there, so Aplet reports that instead of installing a program that does not start:

```yaml
apps:
  notes:
    installers:
      alpine:                 # tried first: Alpine packages the app
        - apk: notes
      glibc_macos:            # the upstream builds need glibc on Linux
        - cmd: curl -fsSL https://example.org/notes/install.sh | sh
```

## Choosing a Hook

- Use a **custom installer** when no declared manager can install the app alone: external repositories, keys, builds, bootstrap scripts. Steps that only make sense after this installer go at the end of it.
- Use a **manager entry** when a manager installs the app by itself, even if some configuration follows. Aplet records the manager, so uninstall works without a custom uninstaller.
- Use **`managers.<manager>.post_install`** for steps tied to that manager, such as building from `{{install:destination}}` after gitnest.
- Use the app-level **`post_install`** for configuration that applies however the app was installed: services, groups, shell setup. It runs after managers and custom installers alike.

See [Install Hooks](inventory.md#install-hooks) for the run order and failure handling.

## Actions

Custom installer actions currently support:

- `cmd`: runs shell commands, either as a list of independent steps or as one script (see [Command Actions](#command-actions)).
- `patch_file`: patches a file using an Aplet-managed tagged block (see [Managed File Blocks](#managed-file-blocks)).
- Any implemented package manager key: `apt`, `pacman`, `yay`, `yum`, `dnf`, `zypper`, `apk`, `brew`, `choco`, `scoop`, `winget`, `flatpak`, `snap`, `npm`, `pip`, `pipx`, `cargo`, `gitnest`. A `winget` action takes exact WinGet package IDs and installs each from the `winget` source. A `gitnest` action takes gitnest release targets (`PROVIDER/OWNER/REPO[/-/TAG][/SELECTOR]`) and installs them without launchers; in uninstallers it takes `PROVIDER/OWNER/REPO` and removes every gitnest record of that repository. A `cargo` action takes crate names and installs them with `cargo install --locked`.

Package-manager actions accept either a space-separated string or a list of package names. Both forms install the same packages:

```yaml
- pacman: base-devel openssl
- pacman:
  - base-devel   # list form allows a comment per package
  - openssl
```

Linux distro package-manager actions such as `apt`, `pacman`, `yum`, `dnf`, `zypper`, and `apk` are automatically executed with the elevation tool (`sudo`, or `doas` where Aplet elevates with it; see [Elevation](configuration.md#elevation)) when Aplet does not run as root. `brew`, `scoop`, `choco`, and `winget` are not auto-elevated. Write `sudo` in `cmd` steps: on hosts that elevate with `doas`, and as root without `sudo`, it works unchanged (see [`sudo` In Scripts](configuration.md#sudo-in-scripts)).

Actions run in order, and an installer stops at the first action that fails. The failure is reported in one line naming the script, the app, and the step, for example `Installer 'ubuntu' for 'docker' failed at step 6/7 (apt): ...`. Run with `-v` to also log the traceback.

## Example

```yaml
apps:
  demo:
    preference:
      - linux
      - apt
    managers:
      apt:
        candidate: demo
    installers:
      linux:
        - cmd:
          - "curl -fsSL https://pyenv.run | bash"
        - patch_file:
            path: ~/.bashrc
            id: pyenv-init
            content: |
              export PYENV_ROOT="$HOME/.pyenv"
              [[ -d $PYENV_ROOT/bin ]] && export PATH="$PYENV_ROOT/bin:$PATH"
              eval "$(pyenv init - bash)"
        - apt:
          - make
          - build-essential
```

## Managed File Blocks

Custom installers often need to modify `PATH` or other shell config files. To avoid duplicate injections, Aplet owns each managed block using app and block identifiers.

Managed blocks look like this:

```text
### APLET - {APP_NAME}:{BLOCK_ID} ###
[...] # custom lines here
### END - {APP_NAME}:{BLOCK_ID} ###
```

A `patch_file` action is a mapping with three required keys:

- `path`: target file. `~` and environment variables are expanded.
- `id`: block identifier, unique per app and file.
- `content`: the block body, usually written as a `|` block scalar.

```yaml
- patch_file:
    path: /etc/apt/sources.list.d/docker.sources
    id: docker
    content: |
      Types: deb
      URIs: https://download.docker.com/linux/debian
      Suites: {{cmd:. /etc/os-release && echo "$VERSION_CODENAME"}}
      Components: stable
      Signed-By: /etc/apt/keyrings/docker.asc
```

Unknown keys, missing keys, and empty values are rejected when the inventory loads.

If the same app and block id are patched again, Aplet updates that block in place instead of appending a duplicate.

Each line of `content` is written verbatim, including blank lines. Lines starting with `#` are file content, not YAML comments, so they end up in the target file. That is useful for shell config files, but avoid it for formats without `#` comments, such as JSON.

`patch_file` content is written literally. Aplet does not auto-expand `$VAR` or `$(...)` inside file patches. If a line needs command output at install time, use an explicit placeholder:

```yaml
content: |
  Architectures: {{cmd:dpkg --print-architecture}}
```

Placeholder commands are executed through Aplet's shell runner when the patch is applied. Malformed placeholders fail fast. Placeholder command output must be a single line.

`patch_file` automatically uses a privileged helper when the target file cannot be patched directly with the current user's permissions. Placeholder commands are still resolved before that helper is invoked, so `{{cmd:...}}` runs in the invoking user's context.

## Command Actions

`cmd` accepts two forms with different execution semantics. Both stop at the first failing command.

**List: independent steps.** Each item runs in its own shell process. Shell state such as the working directory, variables, or a freshly sourced file does not carry over between items. Aplet logs each step separately.

```yaml
- cmd:
  - pyenv update
  - pyenv install 3.11 3.14   # YAML comments are allowed between steps
  - pyenv global 3.14
```

**String: one script.** A single-line or multiline string runs as one script in a single shell session. Lines share state, and shell `#` comments document the steps inside the script:

```yaml
- cmd: |
    # Build yay from the AUR
    git clone https://aur.archlinux.org/yay-bin.git ~/.local/share/yay-bin
    cd ~/.local/share/yay-bin
    makepkg -si --noconfirm
```

To stop at the first failing command, Aplet prepends a stop-on-failure preamble to the script:

- Unix-like systems: `set -e`. Commands in `if`/`while` conditions, commands on the left side of `&&`/`||`, and all but the last command of a pipeline do not stop the script. This matches the list form, where `curl … | bash` only fails when the last command fails. Add `set -o pipefail` at the top of your script if you need stricter behavior.
- Windows: `$ErrorActionPreference = 'Stop'; $PSNativeCommandUseErrorActionPreference = $true`. Under Windows PowerShell 5.1, a native executable (`.exe`) that exits with an error does not stop the script; only failing cmdlets do. PowerShell 7.3 or later also stops on failing native executables. On Windows PowerShell 5.1, use the list form when each native command must be checked.

On Unix-like systems Aplet runs `cmd` actions through `bash`, or through `/bin/sh` where `bash` is not installed (stock Alpine Linux ships only BusyBox `sh`). On Windows Aplet runs them through PowerShell. Write scripts meant for hosts without `bash` in POSIX shell: `[ … ]` instead of `[[ … ]]`, `.` instead of `source`, no arrays. The bundled inventory's scripts are POSIX shell. An installer that pipes into `bash` (`curl … | bash`) still needs `bash` on the host; that is the upstream script's requirement.

## Install Destination

Manager post-install scripts (`managers.<manager>.post_install`) run after that manager installs the app, and can use `{{install:destination}}`: the directory the manager put the app in. Today only the [`gitnest` manager](package-managers.md#gitnest) reports one (the release directory gitnest installed or extracted into); `.deb`/`.rpm` packages installed through gitnest have none.

In `cmd` steps the path is passed as one shell argument, quoted when it contains spaces or other characters the shell would interpret (`bash` or `sh`, or PowerShell on Windows); in `patch_file` content it is inserted as is. This builds an app from its release source archive:

```yaml
apps:
  tool:
    managers:
      gitnest:
        candidate: github/OWNER/tool
        asset: .tar.gz          # the source archive when the release has no matching asset
        post_install:
          linux:
            - cmd: |
                cd {{install:destination}}/*/
                make && make PREFIX="$HOME/.local" install
```

Placeholders are checked before any step runs. The script fails without running anything when the manager reports no destination (the error names the placeholder, the app, and the manager), when the key is unknown, or when the placeholder appears in an installer, an uninstaller, or a probe.

The placeholder is accepted only in manager post-install scripts. An app-level `post_install` that uses it makes the app invalid: Aplet skips that app with a warning when loading the inventory, and `aplet inv add` rejects the source.

## App Placeholders

`cmd` steps and `patch_file` content can also use:

| Placeholder | Value | Available in |
|---|---|---|
| `{{app:name}}` | The app name | Every script: installers, uninstallers, post-install scripts, probes |
| `{{app:version}}` | The version value the installing method received | Custom installers, manager and app post-install scripts |

Values follow the same quoting as `{{install:destination}}`: in `cmd` steps they are quoted only when they contain characters the shell would interpret (`lts/*` becomes `'lts/*'`), and in `patch_file` content they are inserted as is. Keep `{{app:version}}` outside quoted strings in your commands, so a quoted value stays valid in `bash`, `sh`, and PowerShell.

One installer can then serve every version the app [declares](inventory.md#versions):

```yaml
apps:
  pyenv:
    versions: ['2.4.0', '2.5.0']
    default_version: '2.5.0'
    installers:
      linux:
        - cmd:
          - git clone -b v{{app:version}} https://github.com/pyenv/pyenv ~/.pyenv
```

`aplet install pyenv@2.4.0` clones `v2.4.0`. An installer that never uses `{{app:version}}` installs only the default version.

In a custom installer, `{{app:version}}` is the version's fixed or resolved value. In a post-install script it is the value the installing method received: the installer's value, or the manager's value (`managers.<manager>.versions`, else the version name). A manager that installs its newest version receives no value. A script that uses `{{app:version}}` without a value fails before running any step, with an error naming the placeholder, the app, the version, and the method.

These checks run when the inventory loads, and `aplet inv add` applies the same checks:

- An unknown key such as `{{app:arch}}` makes the app invalid.
- A custom installer that uses `{{app:version}}` while the default version has no value (`latest` not declared) makes the app invalid. Declare the version or set `default_version`.

`{{app:version}}` in an uninstaller or a probe makes that script fail before running anything.

Text in other namespaces, such as `{{foo:bar}}`, is left as written.

## Version Resolvers

A version value can be computed at install time instead of written down. This is how `latest` becomes a concrete release tag for an installer that downloads a release:

```yaml
apps:
  tool:
    versions:
      latest:
        resolve:
          github: OWNER/tool          # newest published release, drafts and pre-releases excluded
      '1.4': v1.4.2
    installers:
      linux:
        - cmd: |
            curl -fsSLo /tmp/tool.tar.gz https://github.com/OWNER/tool/releases/download/{{app:version}}/tool-linux.tar.gz
            tar -xzf /tmp/tool.tar.gz -C ~/.local/bin
```

`resolve` takes exactly one source:

| Source | Value | Example |
|---|---|---|
| `github` | Tag of the newest published release on github.com | `github: nvm-sh/nvm` |
| `gitlab` | Tag of the newest release on gitlab.com; nested groups allowed | `gitlab: group/subgroup/project` |
| `codeberg` | Tag of the newest published release on codeberg.org | `codeberg: forgejo/forgejo` |
| `url` | First match of `regex` in the body of an HTTP or HTTPS URL; `regex` is required | `url: https://nodejs.org/dist/index.json` |
| `cmd` | The single output line of a script, run like a [`cmd` script](#command-actions) | `cmd: git ls-remote --tags --refs https://example.org/r.git \| tail -n1 \| cut -d/ -f3` |

`regex` is optional for every other source. When present, the value is its first capture group, or the whole match when the pattern has no group. It applies to the tag name (forges), the response body (`url`), or the output (`cmd`):

```yaml
versions:
  latest:
    resolve:
      github: jqlang/jq
      regex: 'jq-(.+)'                # tag jq-1.8.1 gives 1.8.1
  lts:
    resolve:
      url: https://nodejs.org/dist/index.json
      regex: '"version":"(v[0-9.]+)"'
```

Behavior:

- Aplet resolves a version only when a custom installer is about to install it. This happens once per app and version per run, before any installer step. Package managers never trigger a resolution.
- A failed resolution fails that app's install before anything runs and leaves its recorded state unchanged. Failures include: the host is offline, the forge reports no release, the regex does not match, or the command fails, prints nothing, or prints several lines. The error names the app, the version, the source, and the reason.
- Forges are queried anonymously, which is subject to their rate limits (60 requests per hour on GitHub). Set `GITHUB_TOKEN`, `GITLAB_TOKEN`, or `CODEBERG_TOKEN` to authenticate; each token is sent only to its own forge, and never to `url` sources. A rate-limit error names the variable to set.
- The resolved value is recorded in the [install state](inventory.md#install-state) as `version_value`.
- Invalid resolvers are rejected when the inventory loads, naming the app, the version, and the field: no source or several sources, unknown keys, `url` without `regex`, or a `regex` that does not compile.
