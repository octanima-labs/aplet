"""The cargo adapter (Rust crates). Commands are captured, never run."""

import pytest
import yaml

from tests.conftest import completed


pytestmark = pytest.mark.host('Linux')

# `cargo install --list`, cargo 1.100.1: a crates.io crate, a Git install, a path install, and Windows executables.
INSTALL_LIST = '''bat v0.24.0:
    bat
sd v1.0.0:
    sd.exe
tool v0.1.0 (https://github.com/owner/tool#0123abc):
    tool
    tool-helper
local-thing v0.2.0 (/home/user/src/local-thing):
    local-thing
'''


def usable(modules, version='1.100.1'):
    modules.managers.Cargo._status = modules.managers.CargoStatus(path='cargo', version=version)


def load(modules, apps):
    modules.inventory_path.write_text('### APLET INVENTORY ###\n' + yaml.safe_dump({'apps': apps}, sort_keys=False))
    return modules.inventory.AppInventory().load(modules.inventory_path)


def parse(modules, name, data):
    return modules.inventory.AppInventory().parse_app_item(name, data)


@pytest.fixture
def commands(modules, monkeypatch):
    """Argument lists of the cargo commands that change the system."""
    usable(modules)
    captured = []
    monkeypatch.setattr(
        modules.managers.ut.Shell, 'run_args', lambda args, **kwargs: captured.append(list(args)) or completed()
    )
    return captured


class TestCommands:
    def test_empty_entry_installs_locked_without_elevation(self, modules, commands):
        modules.managers.Cargo.install_target({}, 'sd')

        assert commands == [['cargo', 'install', '--locked', 'sd']]

    def test_several_crates_install_in_one_command(self, modules, commands):
        modules.managers.Cargo.install_target({}, 'sd tokei')

        assert commands == [['cargo', 'install', '--locked', 'sd', 'tokei']]

    def test_unlocked_build(self, modules, commands):
        modules.managers.Cargo.install_target({'locked': False}, 'sd')

        assert commands == [['cargo', 'install', 'sd']]

    @pytest.mark.parametrize('features', ['postgres,rustls', 'postgres rustls', ['postgres', 'rustls']])
    def test_features_and_no_default_features(self, modules, commands, features):
        modules.managers.Cargo.install_target({'features': features, 'no_default_features': True}, 'sqlx-cli')

        assert commands == [[
            'cargo', 'install', '--locked', '--features', 'postgres,rustls', '--no-default-features', 'sqlx-cli',
        ]]

    @pytest.mark.parametrize('ref', ['tag', 'branch', 'rev'])
    def test_git_source_with_a_reference(self, modules, commands, ref):
        entry = {'git': 'https://example.org/tool.git', ref: 'v1.2.0'}

        modules.managers.Cargo.install_target(entry, 'tool')

        assert commands == [[
            'cargo', 'install', '--locked', '--git', 'https://example.org/tool.git', f'--{ref}', 'v1.2.0', 'tool',
        ]]

    def test_force_rebuilds(self, modules, commands):
        modules.managers.Cargo.install_target({}, 'sd', force=True)

        assert commands == [['cargo', 'install', '--locked', '--force', 'sd']]

    def test_exact_version(self, modules, commands):
        modules.managers.Cargo.install_target({}, 'sd', version='0.7.6')

        assert commands == [['cargo', 'install', '--locked', 'sd@0.7.6']]

    def test_replace_needs_no_extra_flag(self, modules, commands):
        modules.managers.Cargo.install_target({}, 'sd', version='0.7.6', replace=True)

        assert commands == [['cargo', 'install', '--locked', 'sd@0.7.6']]

    def test_exact_version_of_several_crates_is_refused(self, modules, commands):
        with pytest.raises(ValueError, match='single package'):
            modules.managers.Cargo.install_target({}, 'sd tokei', version='1.0.0')

        assert commands == []

    def test_exact_version_of_a_git_source_is_refused(self, modules, commands):
        with pytest.raises(ValueError, match="a Git source installs only 'latest'"):
            modules.managers.Cargo.install_target({'git': 'https://example.org/tool.git'}, 'tool', version='1.0.0')

        assert commands == []

    def test_uninstall(self, modules, commands):
        modules.managers.Cargo.uninstall_target({}, 'sd tokei')

        assert commands == [['cargo', 'uninstall', 'sd', 'tokei']]

    def test_script_actions_split_their_targets(self, modules, commands):
        modules.managers.Cargo.install('sd tokei')
        modules.managers.Cargo.uninstall('sd', 'tokei')

        assert commands == [['cargo', 'install', '--locked', 'sd', 'tokei'], ['cargo', 'uninstall', 'sd', 'tokei']]

    def test_upgrade_targets(self, modules, commands):
        modules.managers.Cargo.upgrade('sd', 'tokei')

        assert commands == [['cargo', 'install', '--locked', 'sd', 'tokei']]

    def test_upgrade_without_targets_is_unsupported(self, modules, commands):
        with pytest.raises(NotImplementedError, match='cannot upgrade every crate'):
            modules.managers.Cargo.upgrade()

        assert commands == []

    def test_update_and_prepare_run_nothing(self, modules, commands):
        modules.managers.Cargo.update()
        modules.managers.Cargo.prepare({})
        modules.managers.Cargo.cleanup({}, remove_repo=True)

        assert modules.managers.Cargo.UPDATE_BEFORE_INSTALL == 'never'
        assert commands == []

    def test_runs_the_executable_found_on_path(self, modules, commands):
        modules.managers.Cargo._status = modules.managers.CargoStatus(path='/home/user/.cargo/bin/cargo', version='1.100.1')

        modules.managers.Cargo.install_target({}, 'sd')

        assert commands[0][0] == '/home/user/.cargo/bin/cargo'

    def test_failure_raises_the_command_error(self, modules, monkeypatch):
        usable(modules)

        def fail(args, **kwargs):
            raise modules.utils.CommandError(101, args, stderr="error: linker `cc` not found")

        monkeypatch.setattr(modules.managers.ut.Shell, 'run_args', fail)

        with pytest.raises(modules.utils.CommandError):
            modules.managers.Cargo.install_target({}, 'sd')


class TestDetection:
    def test_list_gives_crate_names_of_every_source(self, modules):
        assert modules.managers.Cargo.parse_install_list(INSTALL_LIST) == {
            'bat': '0.24.0', 'sd': '1.0.0', 'tool': '0.1.0', 'local-thing': '0.2.0',
        }

    def test_windows_line_endings(self, modules):
        assert modules.managers.Cargo.parse_install_list('sd v1.0.0:\r\n    sd.exe\r\n') == {'sd': '1.0.0'}

    def test_empty_list_means_no_crates(self, modules):
        assert modules.managers.Cargo.parse_install_list('') == {}

    @pytest.mark.parametrize('output', ['error: something', 'sd 1.0.0:\n    sd\n'])
    def test_unexpected_line_raises(self, modules, output):
        with pytest.raises(ValueError):
            modules.managers.Cargo.parse_install_list(output)

    def test_read_installed_runs_the_list_without_a_shell(self, modules, monkeypatch):
        usable(modules)
        calls = []
        monkeypatch.setattr(
            modules.managers.ut.Shell, 'run_args',
            lambda args, **kwargs: calls.append(list(args)) or completed(stdout=INSTALL_LIST),
        )

        assert 'sd' in modules.managers.Cargo.read_installed()
        assert calls == [['cargo', 'install', '--list']]

    @pytest.mark.parametrize('candidate, installed', [
        ('sd', True),
        ('sd bat', True),
        ('sd tokei', False),
        ('ripgrep', False),
    ])
    def test_every_crate_of_the_candidate_must_be_installed(self, modules, monkeypatch, candidate, installed):
        usable(modules)
        monkeypatch.setattr(modules.managers.ut.Shell, 'run_args', lambda args, **kwargs: completed(stdout=INSTALL_LIST))

        assert modules.managers.Cargo.is_installed_target({}, candidate) is installed

    def test_list_is_read_once_per_command(self, modules, monkeypatch):
        usable(modules)
        calls = []
        monkeypatch.setattr(
            modules.managers.ut.Shell, 'run_args',
            lambda args, **kwargs: calls.append(args) or completed(stdout=INSTALL_LIST),
        )

        modules.managers.Cargo.is_installed_target({}, 'sd')
        modules.managers.Cargo.is_installed_target({}, 'tokei')

        assert len(calls) == 1

    def test_unreadable_list_gives_an_unknown_state(self, modules, monkeypatch):
        usable(modules)
        monkeypatch.setattr(modules.managers.ut.Shell, 'run_args', lambda args, **kwargs: completed(stdout='garbage'))

        assert modules.managers.Cargo.is_installed_target({}, 'sd') is None


class TestUsability:
    @pytest.fixture
    def cargo_host(self, modules, monkeypatch):
        """A cargo on PATH whose ``cargo --version`` prints ``state['stdout']``/``state['stderr']``."""
        state = {'which': '/home/user/.cargo/bin/cargo', 'stdout': 'cargo 1.100.1 (3acc79c0c 2026-11-05)\n',
                 'stderr': '', 'returncode': 0, 'calls': []}
        monkeypatch.setattr(modules.managers.shutil, 'which', lambda name: state['which'] if name == 'cargo' else None)

        def run_args(args, **kwargs):
            state['calls'].append(list(args))
            if state.get('raise'):
                raise state['raise']
            return completed(stdout=state['stdout'], stderr=state['stderr'], returncode=state['returncode'])

        monkeypatch.setattr(modules.managers.ut.Shell, 'run_args', run_args)
        modules.managers.Cargo.refresh()
        return state

    def test_working_cargo(self, modules, cargo_host):
        assert modules.managers.Cargo.available_on_host() is True
        assert modules.managers.Cargo.unavailable_reason() is None
        assert modules.managers.Cargo.version() == '1.100.1'
        assert cargo_host['calls'] == [['/home/user/.cargo/bin/cargo', '--version']]

    def test_cargo_missing_from_path(self, modules, cargo_host):
        cargo_host['which'] = None

        assert modules.managers.Cargo.available_on_host() is False
        assert modules.managers.Cargo.unavailable_reason() == 'cargo is not installed'
        assert cargo_host['calls'] == []

    def test_rustup_without_a_default_toolchain(self, modules, cargo_host):
        cargo_host.update(stdout='', returncode=1, stderr=(
            "error: rustup could not choose a version of cargo to run, because one wasn't specified explicitly, "
            "and no default is configured.\n"
            "help: run 'rustup default stable' to download the latest stable release of Rust and set it as your default toolchain.\n"
        ))

        assert modules.managers.Cargo.available_on_host() is False
        assert modules.managers.Cargo.unavailable_reason() == "rustup has no default toolchain; run 'rustup default stable'"
        assert modules.managers.Cargo.status().path == '/home/user/.cargo/bin/cargo'

    def test_other_failure_reports_the_last_line(self, modules, cargo_host):
        cargo_host.update(stdout='', stderr='error while loading shared libraries: libz.so.1\n', returncode=127)

        assert modules.managers.Cargo.unavailable_reason() == (
            "'cargo --version' failed: error while loading shared libraries: libz.so.1"
        )

    def test_timeout(self, modules, cargo_host):
        import subprocess

        cargo_host['raise'] = subprocess.TimeoutExpired(['cargo', '--version'], 5)

        assert modules.managers.Cargo.available_on_host() is False
        assert "'cargo --version' failed" in modules.managers.Cargo.unavailable_reason()

    def test_output_without_a_version(self, modules, cargo_host):
        cargo_host['stdout'] = 'cargo\n'

        assert modules.managers.Cargo.unavailable_reason() == 'cargo does not report its version'

    def test_status_is_cached_until_refresh(self, modules, cargo_host):
        assert modules.managers.Cargo.available_on_host() is True
        cargo_host['which'] = None

        assert modules.managers.Cargo.available_on_host() is True
        modules.managers.Cargo.refresh()
        assert modules.managers.Cargo.available_on_host() is False

    def test_unusable_cargo_is_not_a_usable_manager(self, modules, cargo_host):
        cargo_host.update(stdout='', stderr='rustup: no default toolchain configured\n', returncode=1)

        assert modules.managers.usable_managers(['cargo', 'pacman']) == ['pacman']

    def test_cargo_follows_pipx_in_detection_and_preference(self, modules):
        for order in (list(modules.utils.Platform.PACKAGE_MANAGERS), modules.utils.Config.DEFAULT_PREFERENCE):
            assert order[order.index('pipx') + 1] == 'cargo'
        assert 'cargo' in modules.managers.IMPLEMENTED
        assert modules.managers.MANAGERS['cargo'] is modules.managers.Cargo


class TestEntries:
    def test_empty_entry(self, modules):
        app = parse(modules, 'sd', {'managers': {'cargo': None}})

        assert app.managers['cargo'] == {}

    def test_full_entry(self, modules):
        entry = {'candidate': 'tool', 'locked': False, 'features': ['a', 'b'], 'no_default_features': True,
                 'git': 'https://example.org/tool.git', 'rev': '0123abc'}

        app = parse(modules, 'tool', {'managers': {'cargo': entry}})

        assert app.managers['cargo'] == entry

    @pytest.mark.parametrize('entry, field', [
        ({'locked': 'yes'}, 'locked'),
        ({'no_default_features': 1}, 'no_default_features'),
        ({'features': 3}, 'features'),
        ({'features': ['a', 1]}, 'features'),
        ({'git': ''}, 'git'),
        ({'git': 'https://example.org/tool.git', 'tag': 5}, 'tag'),
    ])
    def test_wrong_types_are_invalid(self, modules, entry, field):
        with pytest.raises(TypeError) as exc:
            parse(modules, 'tool', {'managers': {'cargo': entry}})

        assert "'tool'" in str(exc.value)
        assert f"'{field}'" in str(exc.value)

    @pytest.mark.parametrize('ref', ['tag', 'branch', 'rev'])
    def test_reference_without_git_is_invalid(self, modules, ref):
        with pytest.raises(ValueError, match=f"'{ref}' needs 'git'"):
            parse(modules, 'tool', {'managers': {'cargo': {ref: 'v1'}}})

    def test_two_references_are_invalid(self, modules):
        with pytest.raises(ValueError) as exc:
            parse(modules, 'tool', {'managers': {'cargo': {'git': 'https://example.org/tool.git', 'tag': 'v1', 'branch': 'main'}}})

        assert "'tag', 'branch'" in str(exc.value)
        assert 'at most one' in str(exc.value)

    @pytest.mark.parametrize('field', ['repo', 'gpg'])
    def test_repo_and_gpg_are_invalid(self, modules, field):
        with pytest.raises(ValueError) as exc:
            parse(modules, 'sd', {'managers': {'cargo': {field: 'https://example.org'}}})

        assert "'sd'" in str(exc.value)
        assert f"'{field}'" in str(exc.value)

    def test_exact_versions_are_accepted(self, modules):
        app = parse(modules, 'sd', {'managers': {'cargo': {'versions': {'old': '0.7.6'}}}})

        assert app.manager_versions == {'cargo': {'old': '0.7.6'}}


class TestInstallThroughInventory:
    @pytest.fixture
    def host(self, modules, monkeypatch):
        """A host where cargo is the only usable manager; returns the ``(manager, candidate, version)`` installs."""
        usable(modules)
        installs = []
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda *args, **kwargs: ['cargo'])
        monkeypatch.setattr(modules.inventory.shutil, 'which', lambda name: None)
        for manager in modules.managers.MANAGERS.values():
            monkeypatch.setattr(manager, 'is_installed_target', classmethod(lambda cls, target_mgr, candidate: False))

            def install_target(cls, target_mgr, candidate, force=False, version=None, venv=None, replace=False):
                installs.append((cls.NAME, candidate, version))

            monkeypatch.setattr(manager, 'install_target', classmethod(install_target))
        return installs

    def test_undeclared_exact_version_is_passed_unchanged(self, modules, host):
        api = load(modules, {'sd': {'managers': {'cargo': None}}})

        api.install('sd@0.7.6')

        assert host == [('cargo', 'sd', '0.7.6')]

    def test_git_source_installs_only_latest(self, modules, host, caplog):
        api = load(modules, {'tool': {'managers': {'cargo': {'git': 'https://example.org/tool.git'}}}})

        assert api.install('tool@1.0.0').exit_code == 1

        assert host == []
        assert "cargo: a Git source installs only 'latest'" in caplog.text

    def test_gitnest_wins_over_cargo_by_default(self, modules, host, monkeypatch):
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda *args, **kwargs: ['cargo', 'gitnest'])
        monkeypatch.setattr(modules.managers.Gitnest, 'available_on_host', classmethod(lambda cls: True))
        monkeypatch.setattr(modules.managers.Gitnest, 'unavailable_reason', classmethod(lambda cls: None))
        api = load(modules, {'tool': {'managers': {'cargo': None, 'gitnest': {'candidate': 'github/o/tool'}}}})

        api.install('tool')

        assert host == [('gitnest', 'github/o/tool', None)]

    def test_custom_action_with_cargo_targets(self, modules, monkeypatch, commands):
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda *args, **kwargs: ['cargo'])
        monkeypatch.setattr(modules.inventory.shutil, 'which', lambda name: None)
        api = load(modules, {'tools': {'installers': {'linux': [{'cargo': 'sd tokei'}]}}})

        api.install('tools')

        assert ['cargo', 'install', '--locked', 'sd', 'tokei'] in commands


class TestBundledRustup:
    @pytest.fixture
    def inventory(self, modules):
        path = modules.repo_root.joinpath('aplet', 'resources', 'inventory.yml')
        return modules.inventory.AppInventory().load(path, strict=True)

    def test_rustup_provides_cargo(self, inventory):
        rustup = inventory.get_app('rustup')

        assert inventory.manager_provider('cargo') is rustup
        assert inventory.get_app('cargo') is None
        assert rustup.provides == ['cargo']
        assert rustup.commands == ['rustup', 'cargo', 'rustc']

    def test_installers_install_the_linker_first(self, inventory):
        installers = inventory.get_app('rustup').installers

        first_steps = {name: script.to_data()[0] for name, script in installers.items()}

        assert first_steps == {
            'ubuntu_debian_kali': {'apt': ['gcc', 'libc6-dev', 'curl', 'ca-certificates']},
            'fedora_rhel_centos': {'dnf': ['gcc']},
            'opensuse': {'zypper': ['gcc']},
            'arch_manjaro': {'pacman': ['gcc']},
            'alpine': {'apk': ['gcc', 'musl-dev', 'curl']},
            'macos': first_steps['macos'],
            'win': first_steps['win'],
        }
        assert 'xcode-select -p' in first_steps['macos']['cmd']
        assert 'Microsoft.VisualStudio.Component.VC.Tools.x86.x64' in first_steps['win']['cmd']
        assert 'Microsoft.VisualStudio.2022.BuildTools' in first_steps['win']['cmd']

    def test_every_installer_runs_rustup_init_for_stable(self, inventory):
        for name, script in inventory.get_app('rustup').installers.items():
            last = script.to_data()[-1]['cmd']
            assert '--default-toolchain stable' in last, name
            assert '-y' in last, name

    @pytest.mark.parametrize('tokens, installer', [
        ({'linux', 'debian', 'glibc'}, 'ubuntu_debian_kali'),
        ({'linux', 'ubuntu', 'glibc'}, 'ubuntu_debian_kali'),
        ({'linux', 'fedora', 'glibc'}, 'fedora_rhel_centos'),
        ({'linux', 'opensuse', 'glibc'}, 'opensuse'),
        ({'linux', 'arch', 'glibc'}, 'arch_manjaro'),
        ({'linux', 'alpine', 'musl'}, 'alpine'),
        ({'macos'}, 'macos'),
        ({'win'}, 'win'),
    ])
    def test_installer_selection_per_host(self, modules, inventory, monkeypatch, tokens, installer):
        monkeypatch.setattr(modules.utils.Platform, 'host_install_tokens', classmethod(lambda cls: set(tokens)))

        assert inventory._ordered_available_methods(inventory.get_app('rustup')) == [installer]

    @pytest.mark.parametrize('tokens, managers, method', [
        # apt ships asciinema 2.x: the upstream 3.x binary wins over a cargo build.
        ({'linux', 'debian', 'glibc'}, ['apt', 'cargo'], 'ubuntu_debian_kali'),
        ({'linux', 'ubuntu', 'glibc'}, ['apt'], 'ubuntu_debian_kali'),
        ({'linux', 'arch', 'glibc'}, ['pacman', 'cargo'], 'pacman'),
        ({'linux', 'glibc'}, ['cargo'], 'cargo'),
    ])
    def test_asciinema_method_per_host(self, modules, inventory, monkeypatch, tokens, managers, method):
        usable(modules)
        monkeypatch.setattr(modules.utils.Platform, 'host_install_tokens', classmethod(lambda cls: set(tokens)))
        monkeypatch.setattr(modules.utils.Platform, 'detect_package_managers', lambda *args, **kwargs: managers)
        monkeypatch.setattr(modules.managers.Pacman, 'available_on_host', classmethod(lambda cls: 'pacman' in managers))

        assert inventory._ordered_available_methods(inventory.get_app('asciinema'))[0] == method

    def test_asciinema_never_installs_the_2x_line(self, inventory):
        asciinema = inventory.get_app('asciinema')

        assert not {'apt', 'pip', 'pipx'} & set(asciinema.managers)
        assert 'releases/latest/download/asciinema-$target' in asciinema.installers['ubuntu_debian_kali'].to_data()[0]['cmd']

    def test_uninstallers_and_probes(self, inventory):
        rustup = inventory.get_app('rustup')

        assert list(rustup.uninstallers) == ['macos_linux', 'win']
        assert all('self uninstall -y' in script.to_data()[0]['cmd'] for script in rustup.uninstallers.values())
        assert list(rustup.probes) == ['macos_linux', 'win']
