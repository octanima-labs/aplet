"""Behavior of ``docs/_extra/install.ps1`` on Windows against a local server laid out like GitHub Releases.

Each release asset is a small console program compiled with Windows
PowerShell's ``Add-Type`` that answers ``--version``, ``info --json``, and
``self remove`` like the standalone executable. ``APLET_DOWNLOAD_URL`` points
the installer at the local server. The user ``PATH`` the installer edits is
restored after each test.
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

INSTALLER = Path(__file__).resolve().parents[2].joinpath('docs', '_extra', 'install.ps1')
TARGET = 'x86_64-pc-windows-msvc'
POWERSHELL = shutil.which('powershell.exe') or shutil.which('powershell')

pytestmark = pytest.mark.skipif(
    sys.platform != 'win32' or POWERSHELL is None, reason='install.ps1 runs on Windows PowerShell'
)

FAKE_SOURCE = r'''
using System;
using System.IO;

public static class FakeAplet {
    public static int Main(string[] args) {
        const string Version = "@VERSION@";
        if (args.Length > 0 && args[0] == "--version") {
            Console.WriteLine(Version);
        } else if (args.Length > 0 && args[0] == "info") {
            Console.WriteLine("{\"result\": {\"aplet\": {\"installation\": \"standalone\"}}}");
        } else if (args.Length > 1 && args[0] == "self" && args[1] == "remove") {
            File.AppendAllText(Environment.GetEnvironmentVariable("FAKE_APLET_LOG"), Version + "\n");
        }
        return 0;
    }
}
'''


def powershell(script: str, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(
        [POWERSHELL, '-NoProfile', '-NonInteractive', '-Command', script],
        capture_output=True, text=True, timeout=120, **kwargs,
    )


@pytest.fixture(scope='session')
def fake_executables(tmp_path_factory):
    """Return a function that compiles (once per version) a fake ``aplet.exe`` and returns its bytes."""
    directory = tmp_path_factory.mktemp('fake-aplet')
    cache: dict[str, bytes] = {}

    def build(version: str) -> bytes:
        if version not in cache:
            source = directory.joinpath(f'fake-{version}.cs')
            source.write_text(FAKE_SOURCE.replace('@VERSION@', version))
            output = directory.joinpath(f'fake-{version}.exe')
            result = powershell(
                f"Add-Type -TypeDefinition (Get-Content -Raw '{source}') "
                f"-OutputAssembly '{output}' -OutputType ConsoleApplication"
            )
            assert result.returncode == 0, result.stderr
            cache[version] = output.read_bytes()
        return cache[version]

    return build


class Releases:
    """A directory served over HTTP with the ``latest/download`` and ``download/vX`` layout."""

    def __init__(self, root: Path, build):
        self.root = root
        self.build = build

    def publish(self, version: str, *, latest: bool = True, corrupt: bool = False) -> None:
        directory = self.root.joinpath('download', f'v{version}')
        directory.mkdir(parents=True, exist_ok=True)
        asset = f'aplet-{version}-{TARGET}.exe'
        content = self.build(version)
        directory.joinpath(asset).write_bytes(content)
        digest = hashlib.sha256(b'tampered' if corrupt else content).hexdigest()
        sums = f'{digest}  {asset}\n{"0" * 64}  aplet-{version}-aarch64-apple-darwin\n'
        directory.joinpath('SHA256SUMS').write_text(sums, newline='\n')
        if latest:
            latest_dir = self.root.joinpath('latest', 'download')
            latest_dir.mkdir(parents=True, exist_ok=True)
            latest_dir.joinpath('SHA256SUMS').write_text(sums, newline='\n')


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 - signature from the base class
        pass


@pytest.fixture
def releases(tmp_path, fake_executables):
    root = tmp_path.joinpath('releases')
    root.mkdir()
    handler = functools.partial(_QuietHandler, directory=str(root))
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Releases(root, fake_executables), f'http://127.0.0.1:{server.server_address[1]}'
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def user_path():
    """Restore the user ``PATH`` (registry) after the test; return a reader for its entries."""
    read = "[Environment]::GetEnvironmentVariable('Path', 'User')"
    saved = powershell(read).stdout.rstrip('\r\n')

    def entries() -> list[str]:
        return [entry for entry in powershell(read).stdout.strip().split(';') if entry]

    yield entries
    escaped = saved.replace("'", "''")
    powershell(f"[Environment]::SetEnvironmentVariable('Path', '{escaped}', 'User')")


@pytest.fixture
def host(tmp_path, user_path):
    """Return a function that runs the installer with a temporary install directory."""
    install_dir = tmp_path.joinpath('Programs', 'aplet')
    log = tmp_path.joinpath('self-remove.log')

    def run(base_url: str, **env: str) -> subprocess.CompletedProcess:
        environment = dict(os.environ)
        environment.pop('APLET_VERSION', None)
        environment.update({
            'APLET_DOWNLOAD_URL': base_url,
            'APLET_INSTALL_DIR': str(install_dir),
            'FAKE_APLET_LOG': str(log),
            **env,
        })
        return subprocess.run(
            [POWERSHELL, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(INSTALLER)],
            env=environment, capture_output=True, text=True, timeout=120,
        )

    run.dest = install_dir.joinpath('aplet.exe')
    run.install_dir = install_dir
    run.log = log
    run.user_path = user_path
    return run


def succeeded(result: subprocess.CompletedProcess) -> subprocess.CompletedProcess:
    """Assert that the installer succeeded, showing its output otherwise."""
    assert result.returncode == 0, f'stdout:\n{result.stdout}\nstderr:\n{result.stderr}'
    return result


def installed_version(dest: Path) -> str:
    return subprocess.run([str(dest), '--version'], capture_output=True, text=True, check=True).stdout.strip()


def test_fresh_install_adds_the_directory_to_the_user_path(releases, host):
    server, url = releases
    server.publish('0.3.0')

    result = host(url)

    assert result.returncode == 0, result.stderr
    assert installed_version(host.dest) == '0.3.0'
    assert f'Installed Aplet 0.3.0 at {host.dest}' in result.stdout
    assert 'Open a new terminal' in result.stdout
    assert str(host.install_dir) in host.user_path()


def test_path_is_added_only_once(releases, host):
    server, url = releases
    server.publish('0.2.0')
    succeeded(host(url))
    server.publish('0.3.0')

    result = host(url)

    assert result.returncode == 0, result.stderr
    assert 'Open a new terminal' not in result.stdout
    assert host.user_path().count(str(host.install_dir)) == 1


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
    server.root.joinpath('download', 'v0.3.0', f'aplet-0.3.0-{TARGET}.exe').unlink()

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
    assert 'Checksum mismatch' in result.stderr
    assert installed_version(host.dest) == '0.2.0'
    assert not host.log.exists()


def test_failed_download_explains_and_installs_nothing(releases, host):
    _server, url = releases

    result = host(url, APLET_VERSION='9.9.9')

    assert result.returncode != 0
    assert 'Could not download' in result.stderr
    assert not host.dest.exists()
