"""App versions: declaration, the ``APP@VERSION`` request, method selection, and recorded versions.

No real package manager or script runs: manager installs go through stubs and
shell commands are captured.
"""

import logging

import pytest
import yaml


def parse(modules, name, data):
    return modules.inventory.AppInventory().parse_app_item(name, data)


def load(modules, apps):
    modules.inventory_path.write_text('### APLET INVENTORY ###\n' + yaml.safe_dump({'apps': apps}, sort_keys=False))
    return modules.inventory.AppInventory().load(modules.inventory_path)


@pytest.fixture
def host(modules, monkeypatch):
    """A Linux host whose managers are stubbed; ``host.installs`` collects manager installs."""
    state = {'managers': [], 'tokens': {'linux'}, 'installs': [], 'commands': []}

    monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda *args, **kwargs: list(state['managers']))
    monkeypatch.setattr(modules.managers.ut.Platform, 'host_install_tokens', lambda: set(state['tokens']))
    monkeypatch.setattr(modules.runners.ut.Shell, 'run', lambda command, **kwargs: state['commands'].append(command))
    # Nothing counts as installed because it happens to be on this machine's PATH.
    monkeypatch.setattr(modules.inventory.shutil, 'which', lambda name: None)
    for manager in modules.managers.MANAGERS.values():
        monkeypatch.setattr(manager, 'is_installed_target', classmethod(lambda cls, target_mgr, candidate: False))
        monkeypatch.setattr(manager, 'prepare', classmethod(lambda cls, target_mgr: None))

        def install_target(cls, target_mgr, candidate, force=False, version=None, venv=None):
            state['installs'].append((cls.NAME, candidate, version))

        monkeypatch.setattr(manager, 'install_target', classmethod(install_target))

    class Host:
        def __getattr__(self, name):
            return state[name]

        def use(self, *managers, tokens=('linux',)):
            state['managers'] = list(managers)
            state['tokens'] = set(tokens)

    return Host()


class TestDeclaration:
    def test_list_form_values_equal_names(self, modules):
        app = parse(modules, 'nodejs', {'versions': ['22', '20']})

        assert list(app.versions) == ['22', '20']
        assert app.versions['20'].value == '20'
        assert app.default_version == 'latest'

    def test_mapping_form_with_value_null_and_resolver(self, modules):
        app = parse(modules, 'nodejs', {'versions': {
            'latest': 'node',
            'lts': 'lts/*',
            '20': None,
            'next': {'resolve': {'github': 'nodejs/node'}},
        }})

        assert app.versions['latest'].value == 'node'
        assert app.versions['lts'].value == 'lts/*'
        assert app.versions['20'].value == '20'
        assert app.versions['next'].resolver.source == 'github'

    @pytest.mark.parametrize('versions', [20, 'latest', [20], ['bad name'], ['x@1'], {'1': 1.0}, {'1': {'value': 'x'}}])
    def test_malformed_versions_name_the_app_and_field(self, modules, versions):
        with pytest.raises((TypeError, ValueError)) as exc:
            parse(modules, 'nodejs', {'versions': versions})

        assert "'nodejs'" in str(exc.value)
        assert 'version' in str(exc.value)

    def test_explicit_default(self, modules):
        app = parse(modules, 'nodejs', {'versions': ['lts', '22'], 'default_version': 'lts'})

        assert app.default_version == 'lts'

    def test_unknown_default_is_invalid(self, modules):
        with pytest.raises(ValueError) as exc:
            parse(modules, 'nodejs', {'versions': ['22'], 'default_version': '18'})

        assert "'nodejs'" in str(exc.value)
        assert "'default_version'" in str(exc.value)

    def test_app_names_cannot_contain_at(self, modules):
        with pytest.raises(ValueError) as exc:
            parse(modules, 'tool@1', {})

        assert "'@'" in str(exc.value)

    def test_manager_versions_are_kept_apart_from_the_entry(self, modules):
        app = parse(modules, 'tool', {
            'versions': ['20'],
            'managers': {'npm': {'candidate': 'tool', 'versions': {'20': '20.1.0'}}},
        })

        assert app.managers['npm'] == {'candidate': 'tool'}
        assert app.manager_versions == {'npm': {'20': '20.1.0'}}

    def test_manager_versions_on_a_manager_without_version_support(self, modules):
        with pytest.raises(ValueError) as exc:
            parse(modules, 'tool', {'managers': {'pacman': {'versions': {'20': '20.1'}}}})

        assert "'tool'" in str(exc.value)
        assert "'pacman'" in str(exc.value)
        assert "'versions'" in str(exc.value)

    def test_latest_override_is_allowed_on_any_manager(self, modules):
        app = parse(modules, 'tool', {'managers': {'pacman': {'versions': {'latest': 'tool-git'}}}})

        assert app.manager_versions == {'pacman': {'latest': 'tool-git'}}

    def test_invalid_entry_is_skipped_when_loading(self, modules, caplog):
        api = load(modules, {'bad': {'versions': 20}, 'good': {'managers': {'pacman': None}}})

        assert api.get_app('bad') is None
        assert api.get_app('good') is not None
        assert "Skipping app 'bad'" in caplog.text


class TestTargets:
    @pytest.mark.parametrize('target, name, version', [
        ('nodejs', 'nodejs', None),
        ('nodejs@20', 'nodejs', '20'),
        ('nodejs@lts/*', 'nodejs', 'lts/*'),
    ])
    def test_parse_target(self, modules, target, name, version):
        parsed_name, request = modules.inventory.parse_target(target)

        assert parsed_name == name
        assert (request.name if request else None) == version

    @pytest.mark.parametrize('target, message', [
        ('nodejs@', "'nodejs@' has no version"),
        ('pyyaml==6.0.3', "use 'pyyaml@6.0.3'"),
        ('requests>=2.31', "'>='"),
    ])
    def test_invalid_targets(self, modules, target, message):
        with pytest.raises(modules.inventory.TargetError) as exc:
            modules.inventory.parse_target(target)

        assert message in str(exc.value)

    def test_legacy_specifier_installs_nothing(self, modules, host, caplog):
        host.use('pip')
        api = load(modules, {'pyyaml': {'managers': {'pip': {'candidate': 'PyYAML'}}}})

        assert api.install('pyyaml==6.0.3') == modules.runners.SCRIPT_ERROR

        assert host.installs == []
        assert "use 'pyyaml@6.0.3'" in caplog.text

    def test_empty_version_installs_nothing(self, modules, host, caplog):
        host.use('npm')
        api = load(modules, {'nodejs': {'managers': {'npm': None}}})

        assert api.install('nodejs@') == modules.runners.SCRIPT_ERROR

        assert host.installs == []
        assert "'nodejs@' has no version" in caplog.text

    def test_bad_target_leaves_other_targets_installable(self, modules, host):
        host.use('npm')
        api = load(modules, {'tool': {'managers': {'npm': None}}})

        assert api.install('tool==1', 'tool') == modules.runners.SCRIPT_ERROR

        assert host.installs == [('npm', 'tool', None)]

    def test_uninstall_rejects_versions(self, modules, host, monkeypatch, caplog):
        host.use('npm')
        api = load(modules, {'nodejs': {'managers': {'npm': None}}})
        modules.state.StateStore().set_installed('nodejs', True)
        api.reload()
        removed = []
        monkeypatch.setattr(api, '_uninstall_via_named_manager', lambda *args, **kwargs: removed.append(args))

        assert api.uninstall('nodejs@20') == modules.runners.SCRIPT_ERROR

        assert removed == []
        assert 'uninstall takes app names without a version' in caplog.text


class TestMethodsAndValues:
    def test_requested_version_reaches_a_supporting_manager(self, modules, host):
        host.use('pipx')
        api = load(modules, {'httpie': {'managers': {'pipx': None}}})

        api.install('httpie@3.2.4')

        assert host.installs == [('pipx', 'httpie', '3.2.4')]

    def test_app_without_versions_installs_as_before(self, modules, host):
        host.use('apt')
        api = load(modules, {'htop': {'managers': {'apt': None}}})

        api.install('htop')

        assert host.installs == [('apt', 'htop', None)]

    def test_app_values_never_reach_managers(self, modules, host):
        host.use('npm')
        api = load(modules, {'nodejs': {'versions': {'latest': 'node'}, 'managers': {'npm': None}}})

        api.install('nodejs')

        assert host.installs == [('npm', 'nodejs', None)]

    def test_manager_override_wins(self, modules, host):
        host.use('npm')
        api = load(modules, {'nodejs': {
            'versions': ['20'],
            'managers': {'npm': {'versions': {'20': '20.18.0'}}},
        }})

        api.install('nodejs@20')

        assert host.installs == [('npm', 'nodejs', '20.18.0')]

    def test_name_reaches_manager_without_override(self, modules, host):
        host.use('npm')
        api = load(modules, {'nodejs': {'versions': {'lts': 'lts/*'}, 'managers': {'npm': None}}})

        api.install('nodejs@lts')

        assert host.installs == [('npm', 'nodejs', 'lts')]

    def test_preferred_manager_without_version_support_is_skipped(self, modules, host, monkeypatch):
        host.use('pacman', 'npm')
        modules.utils.Config.data['PREFERENCE'] = ['pacman', 'npm', 'custom_installers']
        api = load(modules, {'nodejs': {'versions': ['20'], 'managers': {'pacman': None, 'npm': None}}})

        api.install('nodejs@20')

        assert host.installs == [('npm', 'nodejs', '20')]

    def test_latest_uses_the_preferred_manager(self, modules, host):
        host.use('pacman', 'npm')
        modules.utils.Config.data['PREFERENCE'] = ['pacman', 'npm', 'custom_installers']
        api = load(modules, {'nodejs': {'versions': ['20'], 'managers': {'pacman': None, 'npm': None}}})

        api.install('nodejs')

        assert host.installs == [('pacman', 'nodejs', None)]

    def test_no_method_can_install_the_version(self, modules, host, caplog):
        host.use('pacman', 'flatpak')
        api = load(modules, {'tool': {'managers': {'pacman': None, 'flatpak': {'candidate': 'org.tool'}}}})

        assert api.install('tool@1.0') == modules.runners.SCRIPT_ERROR

        assert host.installs == []
        assert "No method can install 'tool' version '1.0'" in caplog.text
        assert "pacman: 'pacman' cannot install a specific version" in caplog.text
        assert "flatpak: 'flatpak' cannot install a specific version" in caplog.text

    def test_installers_accept_only_declared_versions(self, modules, host, caplog):
        api = load(modules, {'pyenv': {
            'versions': ['latest', '2.4.0'],
            'installers': {'linux': [{'cmd': ['echo {{app:version}}']}]},
        }})

        assert api.install('pyenv@2.3.0') == modules.runners.SCRIPT_ERROR

        assert host.commands == []
        assert "'2.3.0' is not declared for 'pyenv'" in caplog.text
        assert 'Declared versions: latest, 2.4.0' in caplog.text

    def test_installer_receives_the_declared_value(self, modules, host):
        api = load(modules, {'pyenv': {
            'versions': ['2.4.0', '2.5.0'],
            'default_version': '2.4.0',
            'installers': {'linux': [{'cmd': ['git clone -b v{{app:version}} https://github.com/pyenv/pyenv ~/.pyenv']}]},
        }})

        api.install('pyenv@2.5.0')

        assert host.commands == ['git clone -b v2.5.0 https://github.com/pyenv/pyenv ~/.pyenv']

    def test_installer_without_versions_runs_as_before(self, modules, host):
        api = load(modules, {'tool': {'installers': {'linux': [{'cmd': ['echo hi']}]}}})

        api.install('tool')

        assert host.commands == ['echo hi']

    def test_explicit_installer_rejects_undeclared_versions(self, modules, host, caplog):
        api = load(modules, {'tool': {
            'versions': ['1.0'],
            'installers': {'linux': [{'cmd': ['get {{app:version}}']}]},
            'default_version': '1.0',
        }})

        assert api.install('tool@2.0', installer='linux') == modules.runners.SCRIPT_ERROR

        assert host.commands == []
        assert "'2.0' is not declared for 'tool'" in caplog.text

    NODEJS = {'nodejs': {
        'versions': {'latest': 'node', '22': None},
        'installers': {
            'linux': [{'cmd': ['nvm install {{app:version}}']}],
            'win': [{'cmd': ['choco install -y nodejs']}],
        },
    }}

    def test_installer_that_ignores_the_version_installs_only_the_default(self, modules, host, caplog):
        host.use(tokens=('win',))
        api = load(modules, self.NODEJS)

        assert api.install('nodejs@22') == modules.runners.SCRIPT_ERROR

        assert host.commands == []
        assert "installs only the default version 'latest'" in caplog.text

    def test_installer_that_ignores_the_version_runs_for_the_default(self, modules, host):
        host.use(tokens=('win',))
        api = load(modules, self.NODEJS)

        api.install('nodejs')

        assert host.commands == ['choco install -y nodejs']

    def test_installer_that_ignores_the_version_follows_a_non_latest_default(self, modules, host, caplog):
        api = load(modules, {'tool': {
            'versions': ['1.0'],
            'default_version': '1.0',
            'installers': {'linux': [{'cmd': ['install-tool']}]},
        }})

        assert api.install('tool@latest') == modules.runners.SCRIPT_ERROR
        assert host.commands == []
        api.install('tool')
        assert host.commands == ['install-tool']

    def test_versioned_installer_on_another_platform_still_installs_the_version(self, modules, host):
        api = load(modules, self.NODEJS)

        api.install('nodejs@22')

        assert host.commands == ['nvm install 22']

    def test_dependencies_install_their_default_version(self, modules, host):
        host.use('npm')
        api = load(modules, {
            'aplet-test-dep': {'versions': ['1.7.1', '1.8.0'], 'default_version': '1.8.0', 'installers': {
                'linux': [{'cmd': ['install dep {{app:version}}']}],
            }},
            'aplet-test-tool': {'dependencies': ['aplet-test-dep'], 'managers': {'npm': None}},
        })

        api.install('aplet-test-tool@3.2.4', needed=True)

        assert host.commands == ['install dep 1.8.0']
        assert host.installs == [('npm', 'aplet-test-tool', '3.2.4')]


class TestRecordedVersions:
    def test_manager_newest_records_latest_and_unknown_value(self, modules, host):
        host.use('apt')
        api = load(modules, {'htop': {'managers': {'apt': None}}})

        api.install('htop')

        record = modules.state.StateStore().record('htop')
        assert (record.method, record.version, record.version_value) == ('apt', 'latest', None)
        assert 'version_value' not in yaml.safe_load(modules.state_path.read_text())['apps']['htop']

    def test_requested_version_through_a_manager(self, modules, host):
        host.use('pipx')
        api = load(modules, {'httpie': {'managers': {'pipx': None}}})

        api.install('httpie@3.2.4')

        record = modules.state.StateStore().record('httpie')
        assert (record.version, record.version_value) == ('3.2.4', '3.2.4')

    def test_resolved_installer_version(self, modules, host, monkeypatch):
        monkeypatch.setattr(modules.versions, '_latest_release_tag', lambda forge, path: 'v0.40.3')
        api = load(modules, {'nodejs': {
            'versions': {'latest': {'resolve': {'github': 'nvm-sh/nvm'}}},
            'installers': {'linux': [{'cmd': ['curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/{{app:version}}/install.sh | bash']}]},
        }})

        api.install('nodejs')

        assert host.commands == ['curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh | bash']
        record = modules.state.StateStore().record('nodejs')
        assert (record.version, record.version_value) == ('latest', 'v0.40.3')

    def test_failed_resolution_runs_nothing_and_records_nothing(self, modules, host, monkeypatch, caplog):
        def offline(forge, path):
            raise modules.versions.ResolutionError('cannot reach api.github.com: offline')

        monkeypatch.setattr(modules.versions, '_latest_release_tag', offline)
        api = load(modules, {'nodejs': {
            'versions': {'latest': {'resolve': {'github': 'nvm-sh/nvm'}}},
            'installers': {'linux': [{'cmd': ['echo {{app:version}}']}]},
        }})

        assert api.install('nodejs') == modules.runners.SCRIPT_ERROR

        assert host.commands == []
        assert modules.state.StateStore().record('nodejs') is None
        assert "Cannot resolve 'nodejs' version 'latest' from github" in caplog.text

    def test_manager_install_never_resolves(self, modules, host, monkeypatch):
        monkeypatch.setattr(
            modules.versions, '_latest_release_tag', lambda forge, path: pytest.fail('a manager install must not resolve')
        )
        host.use('npm')
        api = load(modules, {'nodejs': {
            'versions': {'latest': {'resolve': {'github': 'nvm-sh/nvm'}}},
            'managers': {'npm': None},
        }})

        api.install('nodejs')

        assert host.installs == [('npm', 'nodejs', None)]

    def test_record_reads_back_from_old_state_files(self, modules):
        modules.state_path.parent.mkdir(parents=True, exist_ok=True)
        modules.state_path.write_text(yaml.safe_dump({'apps': {'htop': {'installed': True, 'method': 'apt'}}}))

        record = modules.state.StateStore().record('htop')

        assert (record.version, record.version_value) == (None, None)


class TestDetailView:
    def test_declared_versions_with_default(self, modules):
        app = parse(modules, 'nodejs', {'versions': ['lts', '22', '20'], 'default_version': 'lts'})

        assert app.versions_label() == 'lts (default), 22, 20'

    def test_implicit_latest_default_comes_first(self, modules):
        app = parse(modules, 'nodejs', {'versions': ['22', '20']})

        assert app.versions_label() == 'latest (default), 22, 20'


class TestGitnestVersions:
    def test_tag_and_asset_selector(self, modules):
        assert modules.managers.Gitnest.release_target(
            {'candidate': 'github/o/uv', 'asset': '*musl*.tar.gz'}, tag='v1.2.0'
        ) == 'github/o/uv/-/v1.2.0/*musl*.tar.gz'

    def test_version_name_mapped_to_a_tag(self, modules):
        app = parse(modules, 'tool', {
            'versions': ['1.2'],
            'managers': {'gitnest': {'candidate': 'github/o/tool', 'versions': {'1.2': 'release-1.2.0'}}},
        })

        assert modules.inventory.AppInventory().version_value_for(app, 'gitnest', '1.2') == 'release-1.2.0'

    def test_pinned_release_by_default(self, modules, host):
        host.use()
        api = load(modules, {'tool': {
            'versions': ['v1.2.0'],
            'default_version': 'v1.2.0',
            'managers': {'gitnest': {'candidate': 'github/o/tool'}},
        }})
        app = api.get_app('tool')

        assert api.version_value_for(app, 'gitnest', app.default_version) == 'v1.2.0'
