import getpass
import importlib
import json
from pathlib import Path

import pytest
from rich.console import Console


@pytest.fixture
def sysinfo(modules):
    return importlib.import_module('aplet.sysinfo')


@pytest.fixture
def linux_host(sysinfo, monkeypatch, fake_platform, host_libc):
    """Arch-based glibc Linux host, regular user with sudo, outside WSL and venvs."""
    fake_platform('Linux')
    host_libc('glibc')
    monkeypatch.setattr(sysinfo.platform, 'release', lambda: '6.18.65-1-lts')
    monkeypatch.setattr(sysinfo.platform, 'machine', lambda: 'x86_64')
    monkeypatch.setattr(
        sysinfo.platform,
        'freedesktop_os_release',
        lambda: {'NAME': 'EndeavourOS', 'ID': 'endeavouros', 'ID_LIKE': 'arch'},
    )
    monkeypatch.delenv('WSL_DISTRO_NAME', raising=False)
    monkeypatch.setattr(sysinfo.sys, 'prefix', sysinfo.sys.base_prefix)
    return set_which(monkeypatch, {'sudo': '/usr/bin/sudo'})


def set_which(monkeypatch, paths):
    """Make ``shutil.which`` resolve only ``paths``; return the mapping for later edits."""
    monkeypatch.setattr('shutil.which', lambda name: paths.get(name))
    return paths


def managers_by_name(report):
    return {entry['name']: entry for entry in report['package_managers']['managers']}


def render(sysinfo, report):
    console = Console(record=True, width=200, no_color=True)
    sysinfo.render_text(report, console=console)
    return console.export_text()


class TestSystemAndPlatform:
    def test_linux_derivative(self, sysinfo, linux_host):
        report = sysinfo.collect_info()

        system = report['system']
        assert system['os'] == 'Linux'
        assert system['distribution'] == 'EndeavourOS'
        assert system['kernel'] == '6.18.65-1-lts'
        assert system['architecture'] == 'x86_64'
        assert system['wsl'] is False
        assert system['privileges'] == {'admin': False, 'sudo': True, 'elevation': 'sudo'}
        assert report['platform'] == {
            'install_tokens': ['arch', 'glibc', 'linux'],
            'os_release': {'id': 'endeavouros', 'id_like': ['arch'], 'unrecognized': ['endeavouros']},
            'libc': 'glibc',
        }
        text = render(sysinfo, report)
        assert 'user, elevates with sudo' in text
        assert 'endeavouros (not recognized), arch' in text
        assert 'Install tokens  arch, glibc, linux\n' in text
        assert 'C library       glibc\n' in text
        assert json.loads(json.dumps(report))['platform']['libc'] == 'glibc'

    def test_musl_host(self, sysinfo, linux_host, monkeypatch, host_libc):
        monkeypatch.setattr(sysinfo.platform, 'freedesktop_os_release', lambda: {'NAME': 'Alpine Linux', 'ID': 'alpine'})
        host_libc('musl')

        report = sysinfo.collect_info()

        assert report['platform']['install_tokens'] == ['alpine', 'linux', 'musl']
        assert report['platform']['libc'] == 'musl'
        assert 'C library       musl\n' in render(sysinfo, report)
        assert json.loads(json.dumps(report))['platform']['libc'] == 'musl'

    def test_unknown_c_library(self, sysinfo, linux_host, host_libc):
        host_libc(None)

        report = sysinfo.collect_info()

        assert report['platform']['install_tokens'] == ['arch', 'linux']
        assert report['platform']['libc'] is None
        assert 'C library       unknown\n' in render(sysinfo, report)
        assert json.loads(json.dumps(report))['platform']['libc'] is None

    def test_root(self, sysinfo, linux_host, monkeypatch, fake_platform):
        fake_platform('Linux', euid=0)

        report = sysinfo.collect_info()

        assert report['system']['privileges']['admin'] is True
        assert 'root, sudo available' in render(sysinfo, report)

    def test_root_uses_no_elevation(self, sysinfo, linux_host, fake_platform, elevation_tools):
        fake_platform('Linux', euid=0)
        elevation_tools('sudo')

        assert sysinfo.collect_info()['system']['privileges']['elevation'] is None

    def test_doas_without_sudo(self, sysinfo, linux_host, monkeypatch, elevation_tools):
        linux_host.clear()
        linux_host['doas'] = '/usr/bin/doas'
        elevation_tools('doas')

        report = sysinfo.collect_info()

        assert report['system']['privileges'] == {'admin': False, 'sudo': False, 'elevation': 'doas'}
        assert 'user, elevates with doas' in render(sysinfo, report)
        payload = json.loads(json.dumps(report))
        assert payload['system']['privileges']['elevation'] == 'doas'

    def test_no_elevation_tool(self, sysinfo, linux_host, elevation_tools):
        linux_host.clear()
        elevation_tools()

        report = sysinfo.collect_info()

        assert report['system']['privileges'] == {'admin': False, 'sudo': False, 'elevation': None}
        assert 'user, no sudo or doas' in render(sysinfo, report)

    def test_windows_privileges(self, sysinfo, linux_host, monkeypatch, fake_platform):
        fake_platform('Windows')
        monkeypatch.setattr(sysinfo, '_is_admin', lambda: False)

        report = sysinfo.collect_info()

        assert report['system']['privileges'] == {'admin': False, 'sudo': None, 'elevation': None}
        assert 'Privileges      user\n' in render(sysinfo, report)

    def test_wsl_from_kernel_release(self, sysinfo, linux_host, monkeypatch):
        monkeypatch.setattr(sysinfo.platform, 'release', lambda: '5.15.167.4-microsoft-standard-WSL2')

        assert sysinfo.collect_info()['system']['wsl'] is True

    def test_macos(self, sysinfo, linux_host, monkeypatch, fake_platform):
        fake_platform('Darwin')
        monkeypatch.setattr(sysinfo.platform, 'mac_ver', lambda: ('15.1', ('', '', ''), 'arm64'))

        report = sysinfo.collect_info()

        assert report['system']['distribution'] == 'macOS'
        assert report['system']['version'] == '15.1'
        assert report['platform'] == {'install_tokens': ['macos'], 'os_release': None, 'libc': None}
        assert 'C library' not in render(sysinfo, report)

    def test_windows(self, sysinfo, linux_host, monkeypatch, fake_platform):
        fake_platform('Windows')
        monkeypatch.setattr(sysinfo.platform, 'win32_ver', lambda: ('11', '10.0.26100', 'SP0', 'Multiprocessor Free'))

        report = sysinfo.collect_info()

        assert report['system']['distribution'] == 'Windows'
        assert report['system']['version'] == '11'
        assert report['platform']['install_tokens'] == ['win']
        assert report['platform']['libc'] is None
        assert json.loads(json.dumps(report))['platform']['libc'] is None
        assert 'C library' not in render(sysinfo, report)


class TestPackageManagers:
    def test_default_marked_and_preference_order(self, sysinfo, linux_host):
        linux_host.update({'pacman': '/usr/bin/pacman', 'yay': '/usr/bin/yay', 'flatpak': '/usr/bin/flatpak'})

        report = sysinfo.collect_info()

        managers = report['package_managers']
        names = [entry['name'] for entry in managers['managers']]
        expected_order = [n for n in sysinfo.ut.Config.DEFAULT_PREFERENCE if n != 'custom_installers']
        assert names == expected_order
        assert managers['default'] == 'pacman'
        available = {name for name, entry in managers_by_name(report).items() if entry['available']}
        assert available == {'pacman', 'yay', 'flatpak'}
        assert managers_by_name(report)['pacman']['path'] == str(Path('/usr/bin/pacman'))
        pacman_line = next(line for line in render(sysinfo, report).splitlines() if 'pacman' in line)
        assert pacman_line.rstrip().endswith('default')

    def test_configured_default_not_installed(self, sysinfo, linux_host, monkeypatch):
        linux_host.update({'pacman': '/usr/bin/pacman'})
        monkeypatch.setitem(sysinfo.ut.Config.data, 'DEFAULT_PACKAGE_MANAGER', 'snap')

        managers = sysinfo.collect_info()['package_managers']

        assert managers['configured_default'] == 'snap'
        assert managers['default'] == 'pacman'

    def test_no_managers(self, sysinfo, linux_host):
        report = sysinfo.collect_info()

        assert report['package_managers']['default'] is None
        assert not any(entry['available'] for entry in report['package_managers']['managers'])

    def test_pip_from_virtualenv(self, sysinfo, linux_host, monkeypatch, tmp_path):
        venv = tmp_path.joinpath('venv')
        monkeypatch.setattr(sysinfo.sys, 'prefix', str(venv))
        linux_host['pip'] = str(venv.joinpath('bin', 'pip'))

        pip = managers_by_name(sysinfo.collect_info())['pip']

        assert pip['available'] is True
        assert pip['virtualenv'] is True

    def test_windows_binary_from_wsl(self, sysinfo, linux_host, monkeypatch):
        monkeypatch.setattr(sysinfo.platform, 'release', lambda: '5.15.167.4-microsoft-standard-WSL2')
        linux_host['npm'] = '/mnt/c/Program Files/nodejs/npm'

        report = sysinfo.collect_info()

        assert managers_by_name(report)['npm']['wsl_interop'] is True
        assert 'Windows binary (WSL interop)' in render(sysinfo, report)


class TestVersions:
    def test_versions_reported(self, sysinfo, linux_host, monkeypatch):
        linux_host.update({'pacman': '/usr/bin/pacman', 'flatpak': '/usr/bin/flatpak'})
        registry = importlib.import_module('aplet.managers').MANAGERS
        monkeypatch.setattr(registry['pacman'], 'version', classmethod(lambda cls: '7.1.0'))
        monkeypatch.setattr(registry['flatpak'], 'version', classmethod(lambda cls: None))

        report = sysinfo.collect_info(include_versions=True)

        by_name = managers_by_name(report)
        assert by_name['pacman']['version'] == '7.1.0'
        assert by_name['flatpak']['version'] is None
        assert by_name['apt']['version'] is None
        assert json.loads(json.dumps(report))['package_managers']['managers'][1]['version'] == '7.1.0'
        text = render(sysinfo, report)
        assert '7.1.0' in text

    def test_no_versions_without_flag(self, sysinfo, linux_host, monkeypatch):
        linux_host.update({'pacman': '/usr/bin/pacman'})
        registry = importlib.import_module('aplet.managers').MANAGERS

        def forbidden(cls):
            raise AssertionError('version() must not run without --versions')

        for manager in registry.values():
            monkeypatch.setattr(manager, 'version', classmethod(forbidden))

        report = sysinfo.collect_info()

        assert all('version' not in entry for entry in report['package_managers']['managers'])


class TestInstallation:
    def test_python_package(self, sysinfo, linux_host, monkeypatch):
        monkeypatch.delenv('PYAPP', raising=False)

        report = sysinfo.collect_info()

        assert report['aplet']['installation'] == 'python'
        assert report['aplet']['executable'] is None
        assert report['system']['python']['bundled'] is False
        assert 'Installation    python\n' in render(sysinfo, report)

    def test_standalone_executable(self, sysinfo, linux_host, monkeypatch, modules):
        executable = modules.home.joinpath('.local', 'bin', 'aplet')
        executable.parent.mkdir(parents=True)
        executable.write_text('')
        monkeypatch.setenv('PYAPP', str(executable))
        # A bundled interpreter is not a virtual environment, even if its prefixes differ.
        monkeypatch.setattr(sysinfo.sys, 'prefix', str(modules.home.joinpath('runtime')))

        report = sysinfo.collect_info()

        masked = str(Path('~').joinpath('.local', 'bin', 'aplet'))
        assert report['aplet']['installation'] == 'standalone'
        assert report['aplet']['executable'] == masked
        assert report['system']['python']['bundled'] is True
        assert report['system']['python']['virtualenv'] is False
        text = render(sysinfo, report)
        assert f'Installation    standalone ({masked})' in text
        assert 'bundled' in text and 'virtualenv' not in text
        assert str(modules.home) not in json.dumps(report)


class TestPrivacy:
    def test_home_paths_masked_and_identity_absent(self, sysinfo, linux_host, monkeypatch, modules):
        home = modules.home
        linux_host['pacman'] = str(home.joinpath('bin', 'pacman'))
        monkeypatch.setattr(sysinfo.sys, 'executable', str(home.joinpath('venv', 'bin', 'python')))

        report = sysinfo.collect_info()
        outputs = [json.dumps(report), render(sysinfo, report)]

        assert managers_by_name(report)['pacman']['path'] == str(Path('~').joinpath('bin', 'pacman'))
        assert report['system']['python']['executable'] == str(Path('~').joinpath('venv', 'bin', 'python'))
        assert report['aplet']['config']['path'].startswith('~')
        for output in outputs:
            assert str(home) not in output
            assert getpass.getuser() not in output
            assert sysinfo.platform.node() not in output


class TestRobustness:
    def test_missing_os_release(self, sysinfo, linux_host, monkeypatch):
        def missing():
            raise OSError('no os-release')

        monkeypatch.setattr(sysinfo.platform, 'freedesktop_os_release', missing)

        report = sysinfo.collect_info()

        assert report['system']['distribution'] is None
        assert report['platform']['install_tokens'] == ['glibc', 'linux']
        assert 'Distribution    unknown' in render(sysinfo, report)

    def test_invalid_config(self, sysinfo, linux_host, monkeypatch):
        sysinfo.ut.Config.FILE.write_text('PREFERENCE: [unclosed\n')
        monkeypatch.setattr(sysinfo.ut.Config, 'data', {})

        report = sysinfo.collect_info()

        assert report['aplet']['config']['status'] == 'invalid'
        assert report['aplet']['sources'] is None
        assert report['system']['os'] == 'Linux'
        assert report['package_managers']['managers']
        assert '(invalid)' in render(sysinfo, report)

    def test_failing_section_falls_back_to_unknown(self, sysinfo, linux_host, monkeypatch):
        def broken():
            raise RuntimeError('boom')

        monkeypatch.setattr(sysinfo, '_system_section', broken)

        report = sysinfo.collect_info()

        assert report['system']['os'] is None
        assert report['platform']['install_tokens'] == ['arch', 'glibc', 'linux']
        assert 'OS              unknown' in render(sysinfo, report)
