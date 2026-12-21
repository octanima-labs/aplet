"""Behavior of ``docs/_extra/install.sh`` against a local server laid out like GitHub Releases.

The host is stubbed as x86_64 Linux (glibc, or musl with a fake ``ldd``) through
fake ``uname`` and ``ldd`` commands, and each release asset is a small shell script that answers
``--version``, ``info --json``, and ``self remove`` like the standalone
executable. ``APLET_DOWNLOAD_URL`` points the installer at the local server.
"""

from __future__ import annotations

import functools
import hashlib
import http.server
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

INSTALLER = Path(__file__).resolve().parents[2].joinpath('docs', '_extra', 'install.sh')
TARGET = 'x86_64-unknown-linux-gnu'
MUSL_TARGET = 'x86_64-unknown-linux-musl'

pytestmark = pytest.mark.skipif(
    sys.platform == 'win32' or shutil.which('sh') is None or shutil.which('curl') is None,
    reason='install.sh runs on POSIX hosts with curl',
)

FAKE_EXECUTABLE = '''#!/bin/sh
case "$1" in
    --version) echo "{version}" ;;
    info) echo '{{"result": {{"aplet": {{"installation": "standalone"}}}}}}' ;;
    self) echo "{version}" >> "$FAKE_APLET_LOG" ;;
esac
'''


class Releases:
    """A directory served over HTTP with the ``latest/download`` and ``download/vX`` layout."""

    def __init__(self, root: Path):
        self.root = root

    def publish(self, version: str, *, latest: bool = True, corrupt: bool = False, legacy: bool = False) -> None:
        """Publish ``version`` with Linux executables for glibc and musl hosts.

        ``legacy`` lays it out like v0.1.0, before the Linux executables were
        named after their C library: one glibc-based Linux executable, named
        ``-linux-musl``.
        """
        directory = self.root.joinpath('download', f'v{version}')
        directory.mkdir(parents=True, exist_ok=True)
        content = FAKE_EXECUTABLE.format(version=version).encode()
        digest = hashlib.sha256(b'tampered' if corrupt else content).hexdigest()
        lines = []
        for target in [MUSL_TARGET] if legacy else [TARGET, MUSL_TARGET]:
            asset = f'aplet-{version}-{target}'
            directory.joinpath(asset).write_bytes(content)
            lines.append(f'{digest}  {asset}\n')
        sums = ''.join(lines) + f'{"0" * 64}  aplet-{version}-aarch64-apple-darwin\n'
        directory.joinpath('SHA256SUMS').write_text(sums)
        if latest:
            latest_dir = self.root.joinpath('latest', 'download')
            latest_dir.mkdir(parents=True, exist_ok=True)
            latest_dir.joinpath('SHA256SUMS').write_text(sums)


@pytest.fixture
def releases(tmp_path):
    root = tmp_path.joinpath('releases')
    root.mkdir()
    handler = functools.partial(_QuietHandler, directory=str(root))
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Releases(root), f'http://127.0.0.1:{server.server_address[1]}'
    finally:
        server.shutdown()
        server.server_close()


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 - signature from the base class
        pass


def _stub(directory: Path, name: str, body: str) -> None:
    path = directory.joinpath(name)
    path.write_text('#!/bin/sh\n' + body)
    path.chmod(0o755)


@pytest.fixture
def host(tmp_path):
    """Return a function that runs the installer on a stubbed x86_64 glibc Linux host."""
    stubs = tmp_path.joinpath('stubs')
    stubs.mkdir()
    _stub(stubs, 'uname', 'case "$1" in -s) echo Linux ;; -m) echo x86_64 ;; *) echo Linux ;; esac\n')
    _stub(stubs, 'ldd', 'echo "ldd (GNU libc) 2.39"\n')
    home = tmp_path.joinpath('home')
    home.mkdir()
    install_dir = tmp_path.joinpath('bin')
    log = tmp_path.joinpath('self-remove.log')

    def run(base_url: str, **env: str) -> subprocess.CompletedProcess:
        environment = {
            'PATH': os.pathsep.join([str(stubs), os.environ['PATH']]),
            'HOME': str(home),
            'APLET_DOWNLOAD_URL': base_url,
            'APLET_INSTALL_DIR': str(install_dir),
            'FAKE_APLET_LOG': str(log),
            **env,
        }
        return subprocess.run(['sh', str(INSTALLER)], env=environment, capture_output=True, text=True, timeout=60)

    run.stubs = stubs
    run.home = home
    run.dest = install_dir.joinpath('aplet')
    run.log = log
    return run


def succeeded(result: subprocess.CompletedProcess) -> subprocess.CompletedProcess:
    """Assert that the installer succeeded, showing its output otherwise."""
    assert result.returncode == 0, f'stdout:\n{result.stdout}\nstderr:\n{result.stderr}'
    return result


def installed_version(dest: Path) -> str:
    return subprocess.run([str(dest), '--version'], capture_output=True, text=True, check=True).stdout.strip()


def test_fresh_install_prints_location_version_and_path_hint(releases, host):
    server, url = releases
    server.publish('0.3.0')
    rc_file = host.home.joinpath('.bashrc')
    rc_file.write_text('# untouched\n')

    result = host(url)

    assert result.returncode == 0, result.stderr
    assert installed_version(host.dest) == '0.3.0'
    assert f'Installed Aplet 0.3.0 at {host.dest}' in result.stdout
    assert f'export PATH="{host.dest.parent}:$PATH"' in result.stdout
    assert rc_file.read_text() == '# untouched\n'


def test_no_path_hint_when_the_directory_is_on_path(releases, host):
    server, url = releases
    server.publish('0.3.0')
    path = os.pathsep.join([str(host.stubs), str(host.dest.parent), os.environ['PATH']])

    result = host(url, PATH=path)

    assert result.returncode == 0, result.stderr
    assert 'export PATH' not in result.stdout


def test_pinned_version_with_leading_v(releases, host):
    server, url = releases
    server.publish('0.2.0', latest=False)
    server.publish('0.3.0')

    result = host(url, APLET_VERSION='v0.2.0')

    assert result.returncode == 0, result.stderr
    assert installed_version(host.dest) == '0.2.0'


def test_same_version_is_left_alone(releases, host):
    server, url = releases
    server.publish('0.3.0')
    succeeded(host(url))
    server.root.joinpath('download', 'v0.3.0', f'aplet-0.3.0-{TARGET}').unlink()

    result = host(url)

    assert result.returncode == 0, result.stderr
    assert 'Aplet 0.3.0 is already installed' in result.stdout


def test_upgrade_removes_the_previous_runtime(releases, host):
    server, url = releases
    server.publish('0.2.0')
    succeeded(host(url))
    server.publish('0.3.0')

    result = host(url)

    assert result.returncode == 0, result.stderr
    assert installed_version(host.dest) == '0.3.0'
    assert host.log.read_text().split() == ['0.2.0']


def test_checksum_mismatch_keeps_the_existing_executable(releases, host):
    server, url = releases
    server.publish('0.2.0')
    succeeded(host(url))
    server.publish('0.3.0', corrupt=True)

    result = host(url)

    assert result.returncode != 0
    assert 'checksum mismatch' in result.stderr
    assert installed_version(host.dest) == '0.2.0'
    assert not host.log.exists()


def test_failed_download_explains_and_installs_nothing(releases, host):
    _server, url = releases

    result = host(url, APLET_VERSION='9.9.9')

    assert result.returncode != 0
    assert 'could not download' in result.stderr
    assert not host.dest.exists()


def musl_host(host) -> None:
    _stub(host.stubs, 'ldd', 'echo "musl libc (x86_64)"; exit 1\n')


def test_glibc_host_installs_the_glibc_executable(releases, host):
    server, url = releases
    server.publish('0.3.0')

    result = succeeded(host(url))

    assert f'Downloading Aplet 0.3.0 for {TARGET}' in result.stdout
    assert installed_version(host.dest) == '0.3.0'


def test_musl_host_installs_the_musl_executable(releases, host):
    server, url = releases
    server.publish('0.3.0')
    musl_host(host)

    result = succeeded(host(url))

    assert f'Downloading Aplet 0.3.0 for {MUSL_TARGET}' in result.stdout
    assert installed_version(host.dest) == '0.3.0'


def test_glibc_host_installs_the_launcher_named_executable_of_an_older_release(releases, host):
    server, url = releases
    server.publish('0.1.0', legacy=True)

    result = succeeded(host(url, APLET_VERSION='0.1.0'))

    assert f'Downloading Aplet 0.1.0 for {MUSL_TARGET}' in result.stdout
    assert installed_version(host.dest) == '0.1.0'


def test_musl_host_is_refused_for_an_older_release_with_a_pipx_hint(releases, host):
    server, url = releases
    server.publish('0.1.0', legacy=True)
    musl_host(host)

    result = host(url, APLET_VERSION='0.1.0')

    assert result.returncode != 0
    assert 'musl-based Linux (x86_64)' in result.stderr
    assert 'pipx install aplet' in result.stderr
    assert not host.dest.exists()


def test_32_bit_linux_is_refused_with_a_pipx_hint(releases, host):
    server, url = releases
    server.publish('0.3.0')
    _stub(host.stubs, 'uname', 'case "$1" in -s) echo Linux ;; -m) echo i686 ;; *) echo Linux ;; esac\n')

    result = host(url)

    assert result.returncode != 0
    assert 'Linux i686' in result.stderr
    assert 'pipx install aplet' in result.stderr
    assert not host.dest.exists()


def test_unknown_system_is_refused(releases, host):
    server, url = releases
    server.publish('0.3.0')
    _stub(host.stubs, 'uname', 'case "$1" in -s) echo FreeBSD ;; -m) echo amd64 ;; esac\n')

    result = host(url)

    assert result.returncode != 0
    assert 'FreeBSD amd64' in result.stderr
    assert 'pipx install aplet' in result.stderr
