# Development

## Setup

Aplet uses [Hatch](https://hatch.pypa.io/) to manage development environments. Hatch creates and syncs them on first use:

- `default`: the project plus the `dev` extra (pytest, build, twine).
- `docs`: the project plus the `docs` extra (Sphinx and extensions).

## Verification

Run the lightweight syntax check:

```bash
hatch run python3 -m py_compile aplet/*.py
```

Run the test suite (extra arguments are passed to pytest):

```bash
hatch run pytest
hatch run test -k inventory
```

Build documentation with warnings treated as errors:

```bash
hatch run docs:build
```

Useful smoke tests that avoid system mutation. `env HOME="$PWD"` applies only to the Aplet process, so Hatch keeps using its own data directories while Aplet reads and writes its config and inventory under the repository (`.config/`, `.local/`):

```bash
hatch run env HOME="$PWD" python3 -m aplet --help
hatch run env HOME="$PWD" python3 -m aplet inv
hatch run env HOME="$PWD" python3 -m aplet inv search -n sublime-text
```

Do not use `python3 -m aplet install ...` for routine verification. The install path can invoke real package managers and write to system locations.

## Docker Integration Tests

Real package-manager install/remove tests live under `tests/integration/` and are opt-in. They refuse to run unless `APLET_REAL_INSTALL_TESTS=1` is set and the test process is inside a container.

Run all current Linux manager targets:

```bash
scripts/docker-integration
```

Run selected targets:

```bash
scripts/docker-integration apt
scripts/docker-integration dnf pacman
```

Current targets are `apt-debian`, `apt-ubuntu`, `dnf`, `yum`, `zypper`, and `pacman`. The tests call the manager classes directly and verify real package install, installed-state query, uninstall, repo listing, and GPG listing against disposable containers.
