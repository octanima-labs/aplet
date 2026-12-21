"""Elevation through a real OpenDoas, driven through a pseudo-terminal like a person at the keyboard.

Runs only in the ``doas`` target of ``scripts/docker-integration`` (Alpine with
``doas`` and no ``sudo``, see ``docker/integration/doas.Dockerfile``), where
``APLET_TEST_ELEVATION=doas`` is set. The tests run as root: each one writes
``/etc/doas.conf``, then starts a small driver as the regular user ``aplet``
on a new pseudo-terminal. The driver does what an install run does: it
obtains the credential with :class:`aplet.elevation.ElevationSession`,
installs and removes ``tree`` through apk, and runs a script step with
compound ``sudo`` and ``doas`` commands (one from a piped script) inside
:func:`aplet.elevation.sudo_shim`. The test answers the
first password prompt only, so a prompt that comes back shows up as one more
prompt instead of being answered.
"""

import os
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest


pytestmark = pytest.mark.integration

if os.environ.get('APLET_REAL_INSTALL_TESTS') != '1' or os.environ.get('APLET_TEST_ELEVATION') != 'doas':
    pytest.skip('real doas tests run only in the doas integration target', allow_module_level=True)

import pty  # noqa: E402 - POSIX only: importing it on Windows fails before the skip above

USER = 'aplet'
PASSWORD = 'aplet-it-password'
PROMPT = b'password:'
DEADLINE_SECONDS = 300

DRIVER = '''\
import subprocess
from aplet import elevation, utils as ut
from aplet.managers import Apk

ut.Config.load()
print('TOOL', elevation.tool(), flush=True)
session = elevation.ElevationSession(elevation.tool(), interval=1)
granted = session.start()
print('START', granted, session.reason, flush=True)
try:
    if granted:
        Apk.install_target({}, 'tree')
        print('INSTALLED', subprocess.run(['apk', 'info', '-e', 'tree'], capture_output=True).returncode == 0, flush=True)
        Apk.uninstall_target({}, 'tree')
        print('REMOVED', subprocess.run(['apk', 'info', '-e', 'tree'], capture_output=True).returncode != 0, flush=True)
        with elevation.sudo_shim() as shim:
            result = ut.Shell.run(
                'sudo true && echo "sudo -E true" | sh && doas true | cat && sudo -u root id -u', check=False
            )
        print('SCRIPT', shim is not None, result.returncode, result.stdout.strip(), flush=True)
        print('DONE', flush=True)
finally:
    session.stop()
'''


@pytest.fixture(scope='module')
def driver() -> Path:
    """Write the driver where the regular user can read it."""
    path = Path('/tmp/aplet-doas-driver.py')
    path.write_text(DRIVER, encoding='utf-8')
    path.chmod(0o644)
    return path


def configure_doas(rule: str) -> None:
    conf = Path('/etc/doas.conf')
    conf.write_text(f"{rule}\n", encoding='utf-8')
    conf.chmod(0o600)
    for extra in Path('/etc/doas.d').glob('*.conf') if Path('/etc/doas.d').is_dir() else ():
        extra.unlink()
    subprocess.run(['rm', '-rf', '/run/doas'], check=False)
    subprocess.run(['apk', 'del', '--no-interactive', 'tree'], check=False, capture_output=True)


def run_driver(driver: Path) -> tuple[int, str, int]:
    """Run the driver as the regular user on a new pseudo-terminal; return (prompts, output, exit status)."""
    command = f"HOME=/home/{USER} PATH={Path(sys.executable).parent}:/usr/sbin:/usr/bin:/sbin:/bin {sys.executable} {driver}"
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp('su', ['su', '-s', '/bin/sh', '-c', command, USER])
    output = b''
    prompts = 0
    deadline = time.monotonic() + DEADLINE_SECONDS
    try:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([fd], [], [], 1)
            if not ready:
                continue
            try:
                chunk = os.read(fd, 4096)
            except OSError:  # the driver ended and closed the terminal
                break
            if not chunk:
                break
            output += chunk
            seen = output.count(PROMPT)
            if seen > prompts:
                if prompts == 0:
                    os.write(fd, PASSWORD.encode() + b'\n')  # answer the first prompt only
                prompts = seen
        else:
            os.kill(pid, 9)
            pytest.fail(f"the driver did not finish within {DEADLINE_SECONDS} s:\n{output.decode(errors='replace')}")
    finally:
        _, status = os.waitpid(pid, 0)
        os.close(fd)
    return prompts, output.decode(errors='replace'), os.waitstatus_to_exitcode(status)


def lines(output: str, word: str) -> list[str]:
    return [line.strip() for line in output.splitlines() if line.strip().startswith(word)]


def test_persist_asks_once_for_the_whole_run(driver):
    configure_doas('permit persist :wheel')

    prompts, output, status = run_driver(driver)

    assert status == 0, output
    assert lines(output, 'TOOL') == ['TOOL doas'], output
    assert lines(output, 'START') == ['START True None'], output
    assert lines(output, 'INSTALLED') == ['INSTALLED True'], output
    assert lines(output, 'REMOVED') == ['REMOVED True'], output
    assert lines(output, 'SCRIPT') == ['SCRIPT True 0 0'], output
    assert lines(output, 'DONE'), output
    assert prompts == 1, output


def test_nopass_never_asks(driver):
    configure_doas('permit nopass :wheel')

    prompts, output, status = run_driver(driver)

    assert status == 0, output
    assert lines(output, 'START') == ['START True None'], output
    assert lines(output, 'SCRIPT') == ['SCRIPT True 0 0'], output
    assert lines(output, 'DONE'), output
    assert prompts == 0, output


def test_without_persist_installs_nothing_and_names_the_rule(driver):
    configure_doas('permit :wheel')

    prompts, output, status = run_driver(driver)

    assert status == 0, output
    [start] = lines(output, 'START')
    assert start.startswith('START False doas must remember the password'), output
    assert 'permit persist :wheel' in start
    assert not lines(output, 'INSTALLED'), output
    assert prompts == 2, output  # the password, then the check that doas asks again
    assert subprocess.run(['apk', 'info', '-e', 'tree'], capture_output=True).returncode != 0
