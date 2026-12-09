"""Exact-version installs per package manager. Commands are captured, never run."""

import pytest

from tests.conftest import completed


@pytest.fixture
def commands(modules, monkeypatch):
    captured = []
    monkeypatch.setattr(modules.managers.ut.Shell, 'run', lambda cmd, **kwargs: captured.append(cmd) or completed())
    monkeypatch.setattr(modules.managers.ut.platform, 'system', lambda: 'Linux')
    monkeypatch.setattr(modules.managers.os, 'geteuid', lambda: 0, raising=False)
    return captured


@pytest.mark.parametrize('manager, entry, candidate, version, command', [
    ('apt', {}, 'htop', '3.3.0-1', 'apt-get install -y htop=3.3.0-1'),
    ('zypper', {}, 'htop', '3.3.0', 'zypper --non-interactive install htop=3.3.0'),
    ('dnf', {}, 'htop', '3.3.0', 'dnf install -y htop-3.3.0'),
    ('yum', {}, 'htop', '3.3.0', 'yum install -y htop-3.3.0'),
    ('choco', {}, 'git', '2.47.1', 'choco install -y git --version 2.47.1'),
    ('npm', {}, '@fission-ai/openspec@latest', '1.0.0', 'npm install -g @fission-ai/openspec@1.0.0'),
    ('npm', {}, 'typescript', '5.9.0', 'npm install -g typescript@5.9.0'),
    ('pipx', {}, 'httpie', '3.2.4', 'pipx install httpie==3.2.4'),
])
def test_exact_version_command(modules, commands, manager, entry, candidate, version, command):
    adapter = modules.managers.MANAGERS[manager]

    assert adapter.SUPPORTS_VERSION is True
    adapter.install_target(entry, candidate, version=version)

    assert commands == [command]


@pytest.mark.parametrize('manager, candidate, command', [
    ('apt', 'htop', 'apt-get install -y htop'),
    ('dnf', 'htop', 'dnf install -y htop'),
    ('npm', 'typescript', 'npm install -g typescript'),
    ('pipx', 'httpie', 'pipx install httpie'),
])
def test_newest_version_command_is_unchanged(modules, commands, manager, candidate, command):
    modules.managers.MANAGERS[manager].install_target({}, candidate)

    assert commands == [command]


def test_pipx_force_reinstalls_at_the_version(modules, commands):
    modules.managers.Pipx.install_target({}, 'httpie', force=True, version='3.2.4')

    assert commands == ['pipx install --force httpie==3.2.4']


def test_gitnest_version_is_the_release_tag(modules, monkeypatch):
    targets = []
    monkeypatch.setattr(modules.managers.Gitnest, '_install', classmethod(lambda cls, target, links=None, asset_names=None, **kwargs: targets.append(target)))

    modules.managers.Gitnest.install_target({'candidate': 'github/o/r', 'asset': '.zip'}, 'r', version='v1.2.0')

    assert targets == ['github/o/r/-/v1.2.0/.zip']


@pytest.mark.parametrize('manager', ['pacman', 'yay', 'brew', 'scoop', 'flatpak', 'snap'])
def test_managers_without_version_support_refuse_a_version(modules, commands, manager):
    adapter = modules.managers.MANAGERS[manager]

    assert adapter.SUPPORTS_VERSION is False
    with pytest.raises(ValueError, match='cannot install a specific version'):
        adapter.install_target({'candidate': 'demo'}, 'demo', version='1.0')

    assert commands == []


def test_a_version_needs_a_single_package(modules, commands):
    with pytest.raises(ValueError, match='single package'):
        modules.managers.Apt.install_target({}, 'docker docker-compose', version='1.0')

    assert commands == []


def test_unsafe_versions_are_quoted(modules, commands):
    modules.managers.Apt.install_target({}, 'htop', version='1;rm')

    assert commands == ["apt-get install -y 'htop=1;rm'"]
