"""Tests for manager bootstrap: providers, bootstrap plans, the install flow, and listings.

No real package manager or installer runs: availability is patched per manager
and installs are recorded by stubs.
"""

import sys

import pytest
import yaml


def write_inventory(modules, apps):
    path = modules.inventory_path
    path.write_text('### APLET INVENTORY ###\n' + yaml.safe_dump({'apps': apps}, sort_keys=False))
    return path


def load_inventory(modules, apps):
    return modules.inventory.AppInventory().load(write_inventory(modules, apps))


def bundled_inventory(modules):
    return modules.inventory.AppInventory().load(modules.repo_root.joinpath('aplet', 'resources', 'inventory.yml'))


class TestProvidesKey:
    def test_valid_provides(self, modules):
        app = modules.inventory.AppInventory().parse_app_item('nodejs', {'provides': ['npm', 'npm']})

        assert app.provides == ['npm']

    @pytest.mark.parametrize('value', ['npm', [1], {'npm': None}])
    def test_provides_must_be_a_list_of_names(self, modules, value):
        with pytest.raises(TypeError) as exc:
            modules.inventory.AppInventory().parse_app_item('tool', {'provides': value})

        assert "'tool'" in str(exc.value)
        assert "'provides'" in str(exc.value)

    def test_unknown_manager_names_the_app_field_and_manager(self, modules):
        with pytest.raises(ValueError) as exc:
            modules.inventory.AppInventory().parse_app_item('tool', {'provides': ['conda']})

        assert "'tool'" in str(exc.value)
        assert "'provides'" in str(exc.value)
        assert 'conda' in str(exc.value)

    def test_invalid_entry_is_skipped_and_others_load(self, modules, caplog):
        api = load_inventory(modules, {
            'tool': {'provides': ['conda']},
            'htop': {'managers': {'pacman': None}},
        })

        assert api.get_app('tool') is None
        assert api.get_app('htop') is not None
        assert "Skipping app 'tool'" in caplog.text
        assert 'conda' in caplog.text

    def test_inv_add_rejects_unknown_manager(self, modules, monkeypatch, tmp_path, caplog):
        source = tmp_path.joinpath('item.yml')
        source.write_text(yaml.safe_dump({'tool': {'provides': ['conda']}}))
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'add', '--source', str(source)])

        modules.main.main()

        assert 'conda' in caplog.text
        assert 'tool' not in modules.inventory_path.read_text()


class TestProviderResolution:
    def test_provider_by_name_in_bundled_inventory(self, modules):
        api = bundled_inventory(modules)

        assert api.manager_provider('gitnest').name == 'gitnest'

    def test_provider_through_provides_in_bundled_inventory(self, modules):
        api = bundled_inventory(modules)

        assert api.manager_provider('npm').name == 'nodejs'

    def test_name_match_wins(self, modules, caplog):
        api = load_inventory(modules, {
            'pipx': {'installers': {'linux': [{'cmd': ['true']}]}},
            'pytools': {'provides': ['pipx']},
        })

        assert api.manager_provider('pipx').name == 'pipx'
        assert 'provided by several apps' not in caplog.text

    def test_clash_leaves_no_provider_and_warns_once(self, modules, caplog):
        api = load_inventory(modules, {
            'node-lts': {'provides': ['npm']},
            'node-latest': {'provides': ['npm']},
        })

        assert api.manager_provider('npm') is None
        assert api.manager_provider('npm') is None
        api.reload()
        assert api.manager_provider('npm') is None
        assert caplog.text.count("Manager 'npm' is provided by several apps") == 1
        assert "'node-lts'" in caplog.text and "'node-latest'" in caplog.text

    def test_no_provider(self, modules):
        api = load_inventory(modules, {'htop': {'managers': {'pacman': None}}})

        assert api.manager_provider('snap') is None


class TestBundledChain:
    def test_pipx_runs_on_pyenv(self, modules):
        api = bundled_inventory(modules)
        pipx = api.get_app('pipx')

        assert pipx.dependencies == ['pyenv']
        assert 'brew' not in pipx.managers and 'scoop' not in pipx.managers
        assert set(pipx.installers) == {'macos_linux', 'win'}

    def test_pyenv_installs_its_own_tools_and_gitnest_uses_pipx(self, modules):
        api = bundled_inventory(modules)
        pyenv = api.get_app('pyenv')

        assert pyenv.dependencies == []
        assert all('git' in installer.to_data()[0].get(manager, [])
                   for installer, manager in [(pyenv.installers['arch'], 'pacman'), (pyenv.installers['ubuntu_debian'], 'apt')])
        assert 'winget' in api.get_app('git').managers
        assert list(api.get_app('gitnest').managers) == ['pipx']
        assert api.get_app('nodejs').provides == ['npm']
        assert 'gitnest' in api.get_app('joplin').managers


class FakeHost:
    """A host whose package managers are fake executables on an isolated ``PATH``.

    Installs are recorded instead of run. Installing an app runs its effect,
    usually creating the executable of the manager it provides.
    """

    def __init__(self, modules, bin_dir):
        self.modules = modules
        self.bin_dir = bin_dir
        self.home = modules.home
        self.installs: list[tuple[str, str]] = []
        self.effects: dict[str, object] = {}
        self.failing: set[str] = set()

    def tool(self, name, directory=None):
        """Create an executable ``name`` in ``directory`` (the host ``PATH`` by default)."""
        directory = directory or self.bin_dir
        directory.mkdir(parents=True, exist_ok=True)
        names = [name, f'{name}.exe'] if sys.platform == 'win32' else [name]
        for file_name in names:
            path = directory.joinpath(file_name)
            path.write_text('#!/bin/sh\n')
            path.chmod(0o755)
        return directory

    def local_bin(self):
        return self.home.joinpath('.local', 'bin')

    def installs_to(self, app_name, tool_name, directory=None):
        self.effects[app_name] = lambda: self.tool(tool_name, directory)

    def install(self, app, method):
        self.installs.append((app.name, method))
        if app.name in self.failing:
            return False
        effect = self.effects.get(app.name)
        if effect is not None:
            effect()
        return True


@pytest.fixture
def host(modules, monkeypatch, tmp_path):
    import shutil
    import subprocess

    bin_dir = tmp_path.joinpath('host-bin')
    bin_dir.mkdir()
    monkeypatch.setenv('PATH', str(bin_dir))
    monkeypatch.delenv('PYENV_ROOT', raising=False)
    fake = FakeHost(modules, bin_dir)
    tokens = {'linux', 'arch'}
    fake.tokens = tokens
    inventory = modules.inventory
    managers = modules.managers
    runners = modules.runners

    monkeypatch.setattr(modules.utils.Platform, 'host_install_tokens', classmethod(lambda cls: set(fake.tokens)))

    def gitnest_status(cls):
        path = shutil.which('gitnest')
        if path is None:
            return managers.GitnestStatus(path=None, reason='gitnest is not installed')
        return managers.GitnestStatus(path=path, version='0.7.0', schema=2)

    monkeypatch.setattr(managers.Gitnest, 'status', classmethod(gitnest_status))

    def install_via_manager(self, app, manager_name, **kwargs):
        if not fake.install(app, manager_name):
            raise subprocess.CalledProcessError(1, f'{manager_name} install {app.name}')

    def run_installer(self, app, installer_name, version=None):
        return runners.SCRIPT_OK if fake.install(app, installer_name) else runners.SCRIPT_ERROR

    monkeypatch.setattr(inventory.AppInventory, '_install_via_named_manager', install_via_manager)
    monkeypatch.setattr(inventory.AppInventory, '_run_installer', run_installer)
    monkeypatch.setattr(inventory.AppInventory, '_is_installed_via_named_manager', lambda self, app, name: False)
    return fake


def gitnest_entry(repo='tool'):
    return {'managers': {'gitnest': {'candidate': f'github/o/{repo}'}}}


LINUX_INSTALLER = {'linux': [{'cmd': ['true']}]}


class TestBootstrapPlan:
    def test_bootstrappable_by_name(self, modules, host):
        host.tool('pipx')
        api = load_inventory(modules, {'gitnest': {'managers': {'pipx': None}}, 'tool': gitnest_entry()})

        plan = api._bootstrap_plan('gitnest')

        assert plan.ok and plan.provider.name == 'gitnest'
        assert api._select_install_plan(api.get_app('tool')) == ('gitnest', plan)

    def test_bootstrappable_through_provides(self, modules, host):
        api = load_inventory(modules, {'nodejs': {'provides': ['npm'], 'installers': LINUX_INSTALLER}})

        plan = api._bootstrap_plan('npm')

        assert plan.ok and plan.provider.name == 'nodejs'

    def test_chained_providers(self, modules, host):
        api = load_inventory(modules, {
            'pipx': {'installers': {'macos_linux': [{'cmd': ['true']}]}},
            'gitnest': {'managers': {'pipx': None}},
        })

        assert api._bootstrap_plan('pipx').ok
        assert api._bootstrap_plan('gitnest').ok

    def test_installed_but_too_old(self, modules, host, monkeypatch, caplog):
        host.tool('gitnest')
        managers = modules.managers
        old = managers.GitnestStatus(
            path='gitnest', version='0.3.0', schema=1, reason='gitnest 0.3.0 is too old; gitnest 0.7.0 or later is required'
        )
        monkeypatch.setattr(managers.Gitnest, 'status', classmethod(lambda cls: old))
        host.tool('pipx')
        api = load_inventory(modules, {'gitnest': {'managers': {'pipx': None}}, 'tool': gitnest_entry()})

        plan = api._bootstrap_plan('gitnest')
        api.install('tool', needed=True)

        assert not plan.ok and plan.reason == 'provider installed'
        assert host.installs == []
        assert "Skipped 'tool': no installation method on this host" in caplog.text
        assert 'gitnest 0.3.0 is too old; gitnest 0.7.0 or later is required' in caplog.text

    def test_provider_not_installable_here(self, modules, host):
        host.tokens.clear()
        host.tokens.add('macos')
        api = load_inventory(modules, {'flatpak': {'installers': {'ubuntu_debian': [{'cmd': ['true']}]}}})

        plan = api._bootstrap_plan('flatpak')

        assert not plan.ok and plan.reason == 'not installable'

    def test_cycle(self, modules, host, caplog):
        api = load_inventory(modules, {
            'pipx': gitnest_entry('pipx'),
            'gitnest': {'managers': {'pipx': None}},
            'tool': gitnest_entry(),
        })

        status = api.install('tool', needed=True)

        assert status.exit_code == 1
        assert status.get('tool').outcome == 'failed'
        assert host.installs == []
        assert api._bootstrap_plan('gitnest').cycle == ('gitnest', 'pipx', 'gitnest')
        assert 'provider cycle gitnest -> pipx -> gitnest' in caplog.text

    def test_available_method_wins_over_higher_ranked_bootstrap(self, modules, host):
        host.tool('flatpak')
        host.tool('pipx')
        modules.utils.Config.data['PREFERENCE'] = ['gitnest', 'flatpak', 'pipx']
        api = load_inventory(modules, {
            'gitnest': {'managers': {'pipx': None}},
            'joplin': {'managers': {'gitnest': {'candidate': 'github/laurent22/joplin'}, 'flatpak': None}},
        })

        assert api.install('joplin', needed=True).exit_code == 0

        assert host.installs == [('joplin', 'flatpak')]

    def test_preference_order_among_bootstrappable_managers(self, modules, host):
        host.tool('pipx')
        modules.utils.Config.data['PREFERENCE'] = ['npm', 'gitnest', 'pipx', 'custom_installers']
        api = load_inventory(modules, {
            'gitnest': {'managers': {'pipx': None}},
            'nodejs': {'provides': ['npm'], 'installers': LINUX_INSTALLER},
            'tool': {'managers': {'gitnest': {'candidate': 'github/o/tool'}, 'npm': None}},
        })

        method, plan = api._select_install_plan(api.get_app('tool'))

        assert method == 'npm' and plan.provider.name == 'nodejs'


class TestUserToolDirs:
    def test_posix_defaults(self, modules, monkeypatch, fake_platform):
        fake_platform('Linux')
        monkeypatch.delenv('PYENV_ROOT', raising=False)
        monkeypatch.delenv('CARGO_HOME', raising=False)
        home = modules.home

        assert modules.utils.Platform.user_tool_dirs() == [
            home.joinpath('.local', 'bin'),
            home.joinpath('.cargo', 'bin'),
            home.joinpath('.pyenv', 'bin'),
            home.joinpath('.pyenv', 'shims'),
        ]

    def test_posix_pyenv_root(self, modules, monkeypatch, tmp_path, fake_platform):
        fake_platform('Linux')
        root = tmp_path.joinpath('pyenv-root')
        monkeypatch.setenv('PYENV_ROOT', str(root))

        dirs = modules.utils.Platform.user_tool_dirs()

        assert dirs[2:] == [root.joinpath('bin'), root.joinpath('shims')]

    def test_cargo_home(self, modules, monkeypatch, tmp_path, fake_platform):
        fake_platform('Linux')
        cargo_home = tmp_path.joinpath('rust', 'cargo')
        monkeypatch.setenv('CARGO_HOME', str(cargo_home))

        assert modules.utils.Platform.user_tool_dirs()[1] == cargo_home.joinpath('bin')

    def test_windows(self, modules, monkeypatch, tmp_path, fake_platform):
        fake_platform('Windows')
        appdata = tmp_path.joinpath('Roaming')
        scripts = appdata.joinpath('Python', 'Python314', 'Scripts')
        scripts.mkdir(parents=True)
        monkeypatch.setenv('APPDATA', str(appdata))
        monkeypatch.delenv('CARGO_HOME', raising=False)
        home = modules.home

        assert modules.utils.Platform.user_tool_dirs() == [
            home.joinpath('.local', 'bin'),
            home.joinpath('.cargo', 'bin'),
            home.joinpath('.pyenv', 'pyenv-win', 'bin'),
            home.joinpath('.pyenv', 'pyenv-win', 'shims'),
            scripts,
        ]

    def test_extend_process_path(self, modules, monkeypatch, tmp_path):
        import os

        present = tmp_path.joinpath('present')
        new = tmp_path.joinpath('new')
        missing = tmp_path.joinpath('missing')
        present.mkdir()
        new.mkdir()
        monkeypatch.setenv('PATH', str(present))

        added = modules.utils.Platform.extend_process_path([present, new, missing])

        assert added == [new]
        assert os.environ['PATH'].split(os.pathsep) == [str(present), str(new)]
        assert modules.utils.Platform.extend_process_path([new]) == []


class TestBootstrapInstall:
    def test_needed_installs_gitnest_then_the_app(self, modules, host):
        host.tool('pipx')
        host.installs_to('gitnest', 'gitnest')
        api = load_inventory(modules, {'gitnest': {'managers': {'pipx': None}}, 'tool': gitnest_entry()})

        assert api.install('tool', needed=True).exit_code == 0

        assert host.installs == [('gitnest', 'pipx'), ('tool', 'gitnest')]
        assert api.state.record('gitnest').installed and api.state.record('tool').installed

    def test_full_chain_on_a_bare_linux_host(self, modules, host, caplog):
        data = yaml.safe_load(modules.repo_root.joinpath('aplet', 'resources', 'inventory.yml').read_text())
        data['apps']['tool'] = gitnest_entry()
        modules.inventory_path.write_text('### APLET INVENTORY ###\n' + yaml.safe_dump(data, sort_keys=False))
        api = modules.inventory.AppInventory().load(modules.inventory_path)
        host.tool('pacman')
        host.installs_to('pyenv', 'pyenv', host.home.joinpath('.pyenv', 'bin'))
        host.installs_to('pipx', 'pipx', host.local_bin())
        host.installs_to('gitnest', 'gitnest', host.local_bin())

        assert api.install('tool', needed=True).exit_code == 0

        assert host.installs == [
            ('pyenv', 'arch'), ('pipx', 'macos_linux'), ('gitnest', 'pipx'), ('tool', 'gitnest'),
        ]
        assert caplog.text.count(f"Added '{host.local_bin()}' to Aplet's PATH") == 1

    def test_two_targets_share_one_bootstrap(self, modules, host, caplog):
        host.installs_to('pipx', 'pipx', host.local_bin())
        api = load_inventory(modules, {
            'pipx': {'installers': LINUX_INSTALLER},
            'tool1': {'managers': {'pipx': None}},
            'tool2': {'managers': {'pipx': None}},
        })

        assert api.install('tool1', 'tool2', needed=True).exit_code == 0

        assert host.installs == [('pipx', 'linux'), ('tool1', 'pipx'), ('tool2', 'pipx')]
        assert caplog.text.count(f"Added '{host.local_bin()}' to Aplet's PATH for this run") == 1

    def test_directory_already_on_path_is_not_reported(self, modules, host, monkeypatch, caplog):
        import os

        monkeypatch.setenv('PATH', os.pathsep.join([str(host.bin_dir), str(host.local_bin())]))
        host.installs_to('pipx', 'pipx', host.local_bin())
        api = load_inventory(modules, {'pipx': {'installers': LINUX_INSTALLER}, 'tool': {'managers': {'pipx': None}}})

        assert api.install('tool', needed=True).exit_code == 0

        assert "to Aplet's PATH" not in caplog.text

    def test_provider_failure_keeps_other_targets(self, modules, host, caplog):
        host.tool('pipx')
        host.tool('pacman')
        host.failing.add('gitnest')
        api = load_inventory(modules, {
            'gitnest': {'managers': {'pipx': None}},
            'tool': gitnest_entry(),
            'htop': {'managers': {'pacman': None}},
        })

        assert api.install('tool', 'htop', needed=True).exit_code == 1

        assert "Not run 'tool': the 'gitnest' manager could not be installed" in caplog.text
        assert ('htop', 'pacman') in host.installs
        assert ('tool', 'gitnest') not in host.installs

    def test_manager_still_unavailable_keeps_provider_recorded(self, modules, host, caplog):
        api = load_inventory(modules, {
            'nodejs': {'provides': ['npm'], 'installers': LINUX_INSTALLER},
            'eslint': {'managers': {'npm': None}},
        })

        assert api.install('eslint', needed=True).exit_code == 1

        assert api.state.record('nodejs').installed
        assert api.state.record('eslint') is None
        assert "the 'npm' manager is still unavailable after installing 'nodejs'" in caplog.text
        assert 'open a new shell and rerun the command' in caplog.text

    def test_without_needed_npm_through_nodejs(self, modules, host, caplog):
        api = load_inventory(modules, {
            'nodejs': {'provides': ['npm'], 'installers': LINUX_INSTALLER},
            'eslint': {'managers': {'npm': None}},
        })

        assert api.install('eslint').exit_code == 0

        assert host.installs == []
        assert "Skipped 'eslint': needs the 'npm' manager, which the 'nodejs' app provides" in caplog.text
        assert "'aplet install nodejs'" in caplog.text

    def test_no_method_names_every_missing_manager(self, modules, host, caplog):
        api = load_inventory(modules, {'tool': {'managers': {'snap': None, 'flatpak': None}}})

        api.install('tool', needed=True)

        assert "Skipped 'tool': no installation method on this host" in caplog.text
        assert "Manager 'snap' is unavailable: not installed" in caplog.text
        assert "Manager 'flatpak' is unavailable: not installed" in caplog.text

    def test_no_method_names_a_provider_not_installable_here(self, modules, host, caplog):
        api = load_inventory(modules, {
            'flatpak': {'installers': {'ubuntu_debian': [{'cmd': ['true']}]}},
            'tool': {'managers': {'flatpak': None}},
        })

        api.install('tool', needed=True)

        assert "Skipped 'tool': no installation method on this host" in caplog.text
        assert "its provider 'flatpak' cannot be installed on this host" in caplog.text


class TestListings:
    @pytest.fixture
    def listed(self, modules, host, monkeypatch, capsys):
        """Run ``aplet inv ARGS`` on a catalog where ``tool`` is reachable only by bootstrapping gitnest.

        Returns the plain rows (or detail blocks) keyed by app name.
        """
        host.tool('pipx')
        host.tool('pacman')
        write_inventory(modules, {
            'gitnest': {'managers': {'pipx': None}},
            'tool': gitnest_entry(),
            'joplin': {'managers': {'gitnest': {'candidate': 'github/o/joplin'}, 'pacman': None}},
            'nodejs': {'provides': ['npm'], 'installers': LINUX_INSTALLER},
        })

        def run(*args):
            monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', *args])
            modules.main.INVENTORY = None
            modules.main.main()
            out = capsys.readouterr().out.rstrip('\n')
            if '--details' in args or '-d' in args:
                return {block.split('\n', 1)[0]: block for block in out.split('\n\n')}
            return {line.split('\t')[1]: line.split('\t')[2:] for line in out.splitlines()}

        return run

    def test_bootstrap_only_app_is_installable(self, listed):
        rows = listed('list', '--all')

        assert rows['tool'] == ['+gitnest']
        assert rows['joplin'] == ['pacman']

    def test_all_methods_marks_bootstrappable_managers(self, listed):
        rows = listed('list', '--all', '--all-methods')

        assert rows['tool'] == ['+gitnest', '']
        assert rows['joplin'] == ['pacman, +gitnest', '']

    def test_details_name_the_provider_and_provides(self, listed):
        details = listed('search', '-d', '-n', 'tool')['tool']
        nodejs = listed('search', '-d', '-n', 'nodejs')['nodejs']

        assert "  managers            gitnest (installs 'gitnest' first)" in details
        assert '  provides            npm' in nodejs


class TestUninstallWithoutManager:
    def test_recorded_manager_off_path_is_reported_without_traceback(self, modules, host, caplog):
        api = load_inventory(modules, {'fzf': gitnest_entry('fzf')})
        api.state.record_install(
            'fzf', source='user', method='gitnest', package='fzf', manager={'candidate': 'github/o/fzf'}
        )
        api.reload()

        assert api.uninstall('fzf').exit_code == 1

        assert "'fzf' was installed through 'gitnest', which is unavailable (gitnest is not installed)" in caplog.text
        assert 'open a new shell or add its directory to PATH' in caplog.text
        assert 'Traceback' not in caplog.text and 'FileNotFoundError' not in caplog.text
        assert api.state.record('fzf').installed
