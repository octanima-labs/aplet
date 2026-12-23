# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Bundled apps: the AI coding agents `pi`, `hermes-agent` and `orca-ide`; the agent skills and plugins `ponytail`, `impeccable`, `walkthrough`, `understand-anything` and `rea`, installed into every agent found (opencode, pi, hermes; Linux and macOS); `jadx` and `jadx-mcp`; `android-studio` and `android-cli`; `artcraft-launcher`; and `asciinema`, which installs asciinema 3 through the native managers that ship it, the upstream static binary on Debian, Ubuntu, and Kali (whose apt still ships 2.x), and cargo elsewhere.
- Standalone executables for musl-based Linux (x86_64 and aarch64; musl 1.2.3 or later, such as Alpine 3.17 or later), installed by `install.sh` on musl hosts.
- `cargo` package manager: installs Rust crates for the current user with `cargo install --locked`, with `features`, `no_default_features`, `locked`, and Git sources (`git` with `tag`, `branch`, or `rev`) per entry; exact versions (`CRATE@VERSION`) replace an installed version in place. It ranks after `pipx` in the default `PREFERENCE`, and `~/.cargo/bin` joins the directories Aplet adds to its `PATH` after a bootstrap.
- Bundled app `rustup`, the provider of `cargo`: installs the stable Rust toolchain with the official installer on every platform, after the C toolchain cargo needs to link crates (`gcc` and the C library headers on Linux, the Xcode Command Line Tools on macOS, the Visual Studio 2022 Build Tools on Windows).
- Platform tokens `glibc` and `musl`: a Linux host also matches the token of its system C library, detected from `/bin/sh`. They work in installer, uninstaller, post-install, and probe keys and combine with distribution and OS tokens (`glibc_macos`, `musl_arch`); a key that mixes them with `linux` is invalid. `aplet info` shows the C library (`platform.libc` in JSON).

### Changed

- Uninstalling an app that provides a package manager (`rustup`, `pipx`, `gitnest`, `nodejs`, and any app with `provides`) first uninstalls the apps recorded as installed through that manager, marked `[dependent]` (role `dependent` in JSON). A warning lists them and the packages the manager holds outside Aplet, and the question defaults to no; `--yes` approves it. The provider is kept when a dependent cannot be uninstalled.
- TUI app details: the homepage moves to the bar, next to the app's name, without `https://` (the tooltip shows it whole); the category path and the tags share a row above the description. **Methods** is titled **Install methods** or **Uninstall methods** and shows `available` and `unavailable` with the candidate in brackets; **Definition** is now **Manifest**, which also holds `versions` and `preference` and writes managers Aplet installs first as `+NAME`; hovering over either section explains each `x:` and `+` method and names the app Aplet installs first. **Inventory** is now **Origin**, which marks each inventory `(rw)` or `(ro)` (the reason in its tooltip) and offers **Revert** instead of **Revert to upstream**.
- `aplet inv show` and the TUI: the `record` line is now `managed`: `yes: …` with what Aplet recorded, `no (installed outside Aplet)` for an installed app Aplet has no record of, `no` otherwise. The JSON keeps `record` and `managed`.
- The `inv list` legend explains its markers: `x:NAME` is a custom installer or uninstaller (the inventory's own commands, no package manager), and `+NAME` a manager not on this host yet that Aplet installs first, then the app.
- The bundled installers of `android-cli`, `brave`, and `joplin` are keyed `glibc` instead of `linux`, and `nodejs`'s nvm installer `glibc_macos` instead of `macos_linux`: they download programs built for glibc, so musl hosts such as Alpine or Void Linux (musl) now report no install method through them instead of installing programs that cannot start.

- **BREAKING**: the Linux standalone executables are named after the C library they need. The glibc builds, published as `aplet-VERSION-<arch>-unknown-linux-musl` up to v0.1.0, are now `aplet-VERSION-<arch>-unknown-linux-gnu`, and `-linux-musl` names the new musl builds. Scripts that download a Linux executable by name must switch to `-linux-gnu`; `install.sh` handles both and still installs v0.1.0 on glibc hosts.

### Fixed

- The bundled `opencode` app installs opencode 2 through npm, from `@opencode/cli`; the `opencode-ai` package stays on 1.x.
- Aplet works on hosts without `bash`, such as stock Alpine Linux: shell commands and `cmd` scripts run through `/bin/sh` there, so `apk` is no longer reported as unusable and installs no longer fail.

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

[Unreleased]: https://github.com/octanima-labs/aplet/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/octanima-labs/aplet/releases/tag/v0.1.0
