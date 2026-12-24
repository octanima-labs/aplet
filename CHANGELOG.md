# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.0] - 2026-12-24

### Breaking Changes

- The Linux standalone executables are named after the C library they need. The glibc builds, published as `aplet-VERSION-<arch>-unknown-linux-musl` up to v0.1.0, are now `aplet-VERSION-<arch>-unknown-linux-gnu`, and `-linux-musl` names the new musl builds. Scripts that download a Linux executable by name must switch to `-linux-gnu`; `install.sh` handles both and still installs v0.1.0 on glibc hosts.

### Added

- `apk` package manager for Alpine Linux: installs through apk-tools 3 without prompts, and is usable only where apk manages the system (`/etc/apk/world`, apk-tools 3 or later). It ranks after `zypper` in the default `PREFERENCE`, a new `alpine` platform token selects Alpine-specific keys, and the bundled inventory installs 27 apps through it.
- Elevation through `doas` as well as `sudo`: the `ELEVATION_TOOL` setting (`auto`, `sudo`, or `doas`; `auto` prefers `sudo`) picks the tool, and `sudo` in scripts keeps working on `doas` hosts and as root. With `doas`, Aplet asks for the password once and requires a `persist` or `nopass` rule. `aplet info` reports the tool, `aplet doctor` warns when the configured one is missing, and the TUI Preference settings edit it.
- Installed versions: Aplet reads the versions on the host from every manager an app declares (every installed gitnest tag, with the active one marked). `inv list` and `inv search` accept `-V/--installed-versions` for an INSTALLED VERSION column (`installed_versions` in JSON); detail blocks, `inv show`, and the TUI details always show them. The new `version_check` inventory field runs a read-only command to find the version when no manager reports one.
- `aplet doctor` reports version drift of managed apps, each warning with a fix: version drift, pin drift, apps installed twice, install records with no install behind them, and shadowed commands (another copy first on `PATH`).
- Bundled apps: `code-oss`; the AI coding agents `pi`, `hermes-agent` and `orca-ide`; the agent skills and plugins `ponytail`, `impeccable`, `walkthrough`, `understand-anything` and `rea`, installed into every agent found (opencode, pi, hermes; Linux and macOS); `jadx` and `jadx-mcp`; `android-studio` and `android-cli`; `artcraft-launcher`; and `asciinema`, which installs asciinema 3 through the native managers that ship it, the upstream static binary on Debian, Ubuntu, and Kali (whose apt still ships 2.x), and cargo elsewhere.
- Standalone executables for musl-based Linux (x86_64 and aarch64; musl 1.2.3 or later, such as Alpine 3.17 or later), installed by `install.sh` on musl hosts.
- `cargo` package manager: installs Rust crates for the current user with `cargo install --locked`, with `features`, `no_default_features`, `locked`, and Git sources (`git` with `tag`, `branch`, or `rev`) per entry; exact versions (`CRATE@VERSION`) replace an installed version in place. It ranks after `pipx` in the default `PREFERENCE`, and `~/.cargo/bin` joins the directories Aplet adds to its `PATH` after a bootstrap.
- Bundled app `rustup`, the provider of `cargo`: installs the stable Rust toolchain with the official installer on every platform, after the C toolchain cargo needs to link crates (`gcc` and the C library headers on Linux, the Xcode Command Line Tools on macOS, the Visual Studio 2022 Build Tools on Windows).
- Platform tokens `glibc` and `musl`: a Linux host also matches the token of its system C library, detected from `/bin/sh`. They work in installer, uninstaller, post-install, and probe keys and combine with distribution and OS tokens (`glibc_macos`, `musl_arch`); a key that mixes them with `linux` is invalid. `aplet info` shows the C library (`platform.libc` in JSON).

### Changed

- Uninstalling an app that provides a package manager (`rustup`, `pipx`, `gitnest`, `nodejs`, and any app with `provides`) first uninstalls the apps recorded as installed through that manager, marked `[dependent]` (role `dependent` in JSON). A warning lists them and the packages the manager holds outside Aplet, and the question defaults to no; `--yes` approves it. The provider is kept when a dependent cannot be uninstalled.
- TUI app details: the homepage moves to the bar, next to the app's name, without `https://` (the tooltip shows it whole); the category path and the tags share a row above the description. **Methods** is titled **Install methods** or **Uninstall methods** and shows `available` and `unavailable` with the candidate in brackets; **Definition** is now **Manifest**, which also holds `versions` and `preference` and writes managers Aplet installs first as `+NAME`; hovering over either section explains each `x:` and `+` method and names the app Aplet installs first. **Inventory** is now **Origin**, which marks each inventory `(rw)` or `(ro)` (the reason in its tooltip) and offers **Revert** instead of **Revert to upstream**.
- `aplet inv show` and the TUI: the `record` line is now `managed`: `yes: …` with what Aplet recorded, `no (installed outside Aplet)` for an installed app Aplet has no record of, `no` otherwise. The JSON keeps `record` and `managed`.
- `inv list --all` and `inv search` replace the INSTALLED column with a status mark: `●` installed, `○` not installed (`*` and `-` when the terminal cannot show them); piped rows carry the same marks and `--json` is unchanged. The legend becomes a `Legend` panel that explains each marker: `x:NAME` is a custom installer or uninstaller (the inventory's own commands, no package manager), and `+NAME` a manager not on this host yet that Aplet installs first, then the app. `--no-legend` leaves it out of `inv list`, `inv search`, and `inv show`.
- gitnest apps switch versions in place: an installed but inactive tag becomes active without a download, a new tag installs beside the others, and `--force` reinstalls only the active tag. Earlier versions stay as gitnest's `KEEP_VERSIONS` allows; `aplet uninstall` still removes them all.
- TUI: the detail bar's buttons carry icons (`↓ Install`, `⇅ Switch version`, `✕ Uninstall`, `◐ Hide`), and catalog rows drop the action symbols so app names get the whole row; names that still do not fit are shortened in the middle.
- The bundled installers of `android-cli`, `brave`, and `joplin` are keyed `glibc` instead of `linux`, and `nodejs`'s nvm installer `glibc_macos` instead of `macos_linux`: they download programs built for glibc, so musl hosts such as Alpine or Void Linux (musl) now report no install method through them instead of installing programs that cannot start.

### Fixed

- The bundled `opencode` app installs opencode 2 through npm, from `@opencode/cli`; the `opencode-ai` package stays on 1.x.
- Aplet works on hosts without `bash`, such as stock Alpine Linux: shell commands and `cmd` scripts run through `/bin/sh` there, so `apk` is no longer reported as unusable and installs no longer fail.
- `aplet install --force` of an installed gitnest app no longer fails.
- The bundled `fd` app installs through gitnest on Linux and macOS; its archives also ship `fd.ps1`, which made the link ambiguous.
- The bundled `vscode` app no longer counts any `code` on `PATH` as installed.
- A command that times out has its whole process tree killed.

## [0.1.0] - 2026-12-20

First public release.

### Added

- YAML application inventory that installs and uninstalls apps across Linux, macOS, and Windows, picking a package manager by preference order.
- Package managers: apt, pacman, yay, dnf, yum, zypper, Homebrew, Chocolatey, Scoop, WinGet, Flatpak, Snap, npm, pip, pipx, and gitnest (Git-hosted releases). Missing managers can be bootstrapped.
- Layered inventory sources with include/exclude filters, a user inventory, and review of user overrides whose upstream definition changed.
- App versions, version resolvers, version pins, and version switching.
- Per-manager and per-app post-install hooks, script-form `cmd` actions, and mapping-based `patch_file`.
- Planned, confirmed, and logged install runs with live progress and a final summary. Installs never upgrade; `update` and `upgrade` are separate.
- `inv list`, `inv search`, and `inv show`, with filtering by tag and category, hidden apps, and JSON output.
- `aplet info` to report how Aplet sees the host, and `aplet doctor` for a read-only diagnosis with `file:line` locations.
- Configuration managed with Confease and edited in place with `aplet conf`.
- Terminal UI to browse the catalog, run installs, edit apps, and manage settings (sources, filters, hidden apps, pins, preferences).
- Bundled inventory covering browsers, messaging, developer tools, notes, and disk-usage apps, with category-aware icons.
- Standalone executables for Linux (x86_64, aarch64), macOS (Apple silicon), and Windows (x86_64), with `install.sh` and `install.ps1` installers; the package is also published on PyPI.

### Fixed

- Adding multiple GPG keys with pacman.
- Crashes when the console cannot encode Unicode.
- Inventory text handling and Ctrl+C interrupts on Windows.

[Unreleased]: https://github.com/octanima-labs/aplet/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/octanima-labs/aplet/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/octanima-labs/aplet/releases/tag/v0.1.0
