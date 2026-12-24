# Development

## Setup

Aplet uses [Hatch](https://hatch.pypa.io/) to manage development environments. Hatch creates and syncs them on first use:

- `default`: the project plus the `dev` extra (pytest, build, twine).
- `docs`: the project plus the `docs` extra (Sphinx and extensions).

CI does not test pushes to `main`; enable the repository's hooks once per clone so a direct push runs the test suite first:

```bash
git config core.hooksPath .githooks
```

`.githooks/pre-push` acts only on pushes to `main`: it requires a clean working tree whose `HEAD` is the pushed commit, then runs `hatch run pytest -q -x -n auto` and aborts the push on failure. It skips the slow TUI screen tests (marker `tui`) unless the push changes `aplet/tui/`, `tests/test_tui*`, `tests/conftest.py`, or `pyproject.toml`; the release runs them in any case. Skip the hook once with `git push --no-verify`.

## Verification

Run the lightweight syntax check:

```bash
hatch run python3 -m py_compile aplet/*.py
```

Run the test suite (extra arguments are passed to pytest):

```bash
hatch run pytest
hatch run test -k inventory
hatch run pytest -n auto           # in parallel (pytest-xdist)
hatch run pytest -m 'not tui'      # without the slow Textual screen tests
hatch run pytest -p no:randomly    # in file order
```

Tests run in random order (pytest-randomly). The header prints the seed; rerun a failing order with `--randomly-seed=N`, or `--randomly-seed=last` for the previous run's seed.

Aplet is imported once per test process. Before each test, the autouse `restore_aplet_bindings` fixture in `tests/conftest.py` gives every `aplet` module and class the attributes of a fresh import: it rebinds changed names, deletes added ones, and puts back the contents of module- and class-level dicts, lists, and sets. Tests may therefore assign Aplet state directly (`modules.main.INVENTORY = ...`), although `monkeypatch` remains clearer. Two limits:

- The content restore is shallow: a list inside a recorded dict, or a mutable object of another type, keeps its changes. Clear such state in the test.
- Import-time code must not read the environment, the home directory, or the platform, since the single import happens before any test isolates them.

To check that a module is not imported as a side effect, use a subprocess (`python -c 'import aplet.utils, sys; ...'`); in the test process every `aplet` module is already loaded.

The suite passes on Linux, macOS, and Windows, and CI runs it on all three. To keep it portable:

- Pin the platform Aplet sees with the `fake_platform` fixture (`fake_platform('Linux', euid=0)`), or mark a test or module with `@pytest.mark.host('Windows')`. Both patch `platform.system()` and `os.name`, `os.geteuid`, and `os.killpg` as Aplet's modules see them. Do not patch these attributes directly: `os.geteuid` and `os.killpg` do not exist on Windows.
- Build expected paths with `Path` (`str(Path('/opt/tool'))`, `tmp_path.joinpath(...)`), not slash-separated strings.
- Run real commands with `Shell.run_args([sys.executable, '-c', ...])`, not bash. Mark tests of POSIX behavior itself with `posix_only` from `tests/conftest.py`.
- Read and write non-ASCII test files with `encoding='utf-8'`; Windows uses a legacy code page by default.

To find text I/O without an explicit encoding, run the affected tests with `hatch run python -X warn_default_encoding -m pytest -W error::EncodingWarning ...`.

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

Current targets are `apt-debian`, `apt-ubuntu`, `dnf`, `yum`, `zypper`, `pacman`, `apk` (`alpine:latest`), `apk-edge` (`alpine:edge`), `doas` (`alpine:latest` with OpenDoas and no `sudo`), `cargo` (`debian:stable-slim` without a C compiler or Rust), and `doctor` (`debian:bookworm` with pipx). The tests call the manager classes directly and verify real package install, installed-state query, uninstall, repo listing, and GPG listing against disposable containers. The apk targets also check that every apk package the bundled inventory names still resolves (`apk --simulate add`, failures named by app), and that detection works as a regular user. The `doas` target also runs the apk tests, then (`APLET_TEST_ELEVATION=doas`) drives a regular user through a pseudo-terminal with a `persist`, a `nopass`, and a plain `permit` rule in `/etc/doas.conf`: the password is asked once for an apk install and removal and a script step with `sudo true`, never with `nopass`, and without `persist` nothing is installed and the run names the rule to add. The `cargo` target also runs the apt tests, then (`APLET_TEST_CARGO=1`) drives the real CLI: `aplet install --needed` of an app whose only method is cargo must bootstrap the bundled `rustup` app (which installs `gcc` first) and build the crate, and `aplet uninstall rustup` must uninstall that crate first as a dependent. It builds a crate from source, so it takes several minutes.

Every native target also checks `aplet doctor` against a hand-written install state over its real manager: version drift, pin drift, a record without install, an orphan, a missing manager, and a `version_check` command shadowed by another copy on `PATH`, while apps recorded at their real version report nothing, so the manager's real version strings exercise the version matching. The `doctor` target also runs the apt tests, then (`APLET_TEST_DOCTOR=1`) installs for real and changes the apps outside Aplet: an upgrade with pipx, a `VERSIONS` pin, an apt package removed with apt, a second copy from apt, and a `gitnest switch` (gitnest is bootstrapped through pipx). Each warning must name the change, and running its hint must clear it. Every doctor run must leave the config, inventory, and state files byte-identical. The gitnest scenario calls the GitHub API; the script passes `GITHUB_TOKEN` to the containers when it is set, to avoid the anonymous rate limit.

The Windows side of the `rustup` app (Visual Studio Build Tools, `rustup-init.exe`) has no container target: check it by hand on a clean Windows VM. Remove the Build Tools afterwards with the Visual Studio Installer (`setup.exe uninstall --installPath PATH --quiet --force`); `winget uninstall` waits for a confirmation dialog that never shows in a remote session.

### apk drift

`.github/workflows/apk-drift.yml` runs `scripts/docker-integration apk apk-edge` every Monday and on manual dispatch, so changes in apk-tools output or renamed and dropped Alpine packages surface without anyone running the targets by hand. When a target fails, the workflow opens an issue labeled `apk-drift` with the failing targets and a link to the run, or comments on the `apk-drift` issue already open, so a failure streak stays in one issue. Close the issue once the targets pass again. A failure only on `apk-edge` gives warning before the change reaches a stable Alpine release.

## Continuous Integration

`.github/workflows/tests.yml` runs on every pull request and, through `workflow_call`, in every release:

- the test suite on Linux, macOS, and Windows with Python 3.11 and 3.14;
- `scripts/lock-standalone --check`, which fails when `requirements/standalone.txt` no longer matches `pyproject.toml`;
- ShellCheck and PSScriptAnalyzer on the installers, and the `tests/installers` behavior tests.

Branch protection on `main` requires every one of these jobs to pass on a branch that is up to date with `main` before a pull request merges, so the merge commit holds exactly the tree that was tested and a push to `main` runs nothing. Admins may still push to `main` directly; the `pre-push` hook (see [Setup](#setup)) runs the suite locally first. The release runs the whole suite again on the tagged commit before publishing anything.

The required checks are listed by job name. After renaming a job or changing the test matrix, update them in the repository settings (**Branches → main**), or a pull request waits forever for a check that no longer exists.

## Dependency Lock

The standalone executables bundle the exact dependencies pinned, with hashes, in `requirements/standalone.txt`. The PyPI packages keep the open ranges of `pyproject.toml`. After changing dependencies in `pyproject.toml`, regenerate the lock (requires [uv](https://docs.astral.sh/uv/)) and commit both files together:

```bash
scripts/lock-standalone                            # after editing pyproject.toml
scripts/lock-standalone --upgrade-package rich     # move one pin
scripts/lock-standalone --upgrade                  # move every pin
```

## Standalone Executables

Each release builds six targets: `x86_64-unknown-linux-gnu` and `aarch64-unknown-linux-gnu` (glibc), `x86_64-unknown-linux-musl` and `aarch64-unknown-linux-musl` (musl, such as Alpine), `aarch64-apple-darwin`, and `x86_64-pc-windows-msvc`. The target name is the asset name; it says which host the executable needs, not how the launcher is built (every Linux launcher is a static musl binary).

`scripts/build-standalone` builds the executable for one target on a machine of that target's OS and architecture, in two stages:

- `runtime`: download a pinned python-build-standalone CPython, install the lock and the Aplet wheel into it, remove the parts Aplet never uses (C headers, Tcl/Tk and tkinter, IDLE, turtle demos; see `UNUSED_RUNTIME_PARTS`), check the imports, and pack it as `build/standalone/runtime-TARGET.tar.gz`. It runs that CPython, so it needs a host with the target's C library.
- `launcher`: embed the packed runtime in a pinned [PyApp](https://ofek.dev/pyapp/) launcher. It needs a Rust toolchain with the launcher's Rust triple added and, on Linux, `musl-gcc` (`musl-tools`).

`--stage all` (the default) runs both and refuses a target whose C library differs from the host's. On a glibc host, build a musl target with the runtime stage in Alpine and the launcher stage on the host.

Some locked packages publish no musllinux wheel for aarch64, so the `aarch64-unknown-linux-musl` runtime stage compiles them with `gcc` (`apk add build-base` in Alpine): `tree-sitter` from its hashed sdist in the lock, and the grammars in `GRAMMAR_ARCHIVES` from pinned GitHub release archives, because their PyPI sdists lack the C headers. When a lock update moves one of those grammars, the build stops until its entry in `GRAMMAR_ARCHIVES` (version and SHA-256) moves too.

```bash
python -m build --wheel
python scripts/build-standalone --wheel dist/aplet-*.whl             # this machine's target

# musl target from a glibc host (aarch64 also needs: apk add build-base, as root)
docker run --rm --user "$(id -u):$(id -g)" --env HOME=/tmp/home --volume "$PWD:/src" --workdir /src \
    python:3.14-alpine python scripts/build-standalone --stage runtime \
    --target x86_64-unknown-linux-musl --wheel dist/aplet-*.whl
python scripts/build-standalone --stage launcher --target x86_64-unknown-linux-musl --wheel dist/aplet-*.whl \
    --runtime build/standalone/runtime-x86_64-unknown-linux-musl.tar.gz

EXE=dist/standalone/aplet-X.Y.Z-TARGET VERSION=X.Y.Z sh scripts/smoke-standalone
```

The pinned CPython, PyApp, and grammar archive versions and their SHA-256 digests live at the top of `scripts/build-standalone`; bump them there. The Alpine image of the release's runtime stage is pinned by digest in `.github/workflows/release.yml` (`ALPINE_PYTHON_IMAGE`).

## Releasing

1. Set the new version in `pyproject.toml` and commit.
2. Optionally dry-run: start the **Release** workflow by hand with `publish` off. It builds, tests, and smoke-tests everything and leaves a draft GitHub Release; download its assets to check them, then delete the draft.
3. Tag and push: `git tag vX.Y.Z && git push origin vX.Y.Z`.

The tag runs `.github/workflows/release.yml`:

1. It checks that the tag matches the `pyproject.toml` version and runs the test suite.
2. It builds the wheel and sdist, then the six executables on native runners; the musl targets build their runtime in a `python:3.14-alpine` container pinned by digest (`ALPINE_PYTHON_IMAGE`) and the launcher on the runner. Each executable is smoke-tested offline: the glibc builds in a Rocky Linux 8 container without network, the musl builds in `alpine:3.17` (the oldest supported musl) and `alpine:latest` containers without network, macOS and Windows behind a dead proxy.
3. It creates a draft GitHub Release with the executables, `SHA256SUMS`, and build provenance attestations.
4. It publishes the wheel and sdist to PyPI through trusted publishing (environment `pypi`).
5. It makes the release public; the installers then pick it up as the latest.

A failure in any step before PyPI publishes nothing public. To roll back a published release, delete the GitHub Release (the installers fall back to the previous one) and yank the version on PyPI.
