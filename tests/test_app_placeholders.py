"""``{{app:name}}`` and ``{{app:version}}`` placeholders, and the shared expander.

No real command runs: ``Shell.run`` and ``Files.patch_file`` are captured.
"""

from pathlib import Path

import pytest
import yaml


def script(modules, actions, name='linux'):
    return modules.runners.Script.from_data(name, actions, allowed_manager_actions=modules.managers.IMPLEMENTED)


@pytest.fixture
def calls(modules, monkeypatch):
    captured = []
    monkeypatch.setattr(modules.runners.ut.platform, 'system', lambda: 'Linux')
    monkeypatch.setattr(modules.runners.ut.Shell, 'run', lambda command, **kwargs: captured.append(('cmd', command)))
    monkeypatch.setattr(
        modules.runners.ut.Files,
        'patch_file',
        lambda path, block_id, patch, app_name='PATCH': captured.append(('patch_file', tuple(patch))),
    )
    return captured


class TestExpansion:
    def test_installer_version_and_name(self, modules, calls):
        installer = script(modules, [{'cmd': ['echo {{app:name}} {{app:version}}']}])

        status = installer.run(app_name='tool', manager_map={}, version=modules.runners.VersionContext('2', 'v2.0.1'))

        assert status == modules.runners.SCRIPT_OK
        assert calls == [('cmd', 'echo tool v2.0.1')]

    def test_values_with_shell_characters_are_quoted_in_cmd_only(self, modules, calls):
        installer = script(modules, [
            {'cmd': ['nvm install {{app:version}}']},
            {'patch_file': {'path': '~/.rc', 'id': 'n', 'content': 'NODE={{app:version}}\n'}},
        ])

        installer.run(app_name='nodejs', manager_map={}, version=modules.runners.VersionContext('lts', 'lts/*'))

        assert calls == [('cmd', "nvm install 'lts/*'"), ('patch_file', ('NODE=lts/*',))]

    def test_name_in_a_patch(self, modules, calls):
        installer = script(modules, [{'patch_file': {'path': '~/.rc', 'id': 'd', 'content': '# managed for {{app:name}}\n'}}])

        installer.run(app_name='docker', manager_map={})

        assert calls == [('patch_file', ('# managed for docker',))]

    def test_version_in_a_manager_post_install(self, modules, calls):
        post_install = script(modules, [{'cmd': ['echo {{app:version}}']}])
        context = modules.runners.InstallContext(method='winget', version_name='20', version_value='20.18.0')

        post_install.run(app_name='nodejs', manager_map={}, label='winget post-install', context=context)

        assert calls == [('cmd', 'echo 20.18.0')]

    def test_no_version_value_fails_before_any_step(self, modules, calls, caplog):
        post_install = script(modules, [{'cmd': ['echo first']}, {'cmd': ['echo {{app:version}}']}])
        context = modules.runners.InstallContext(method='apt', version_name='latest')

        status = post_install.run(app_name='htop', manager_map={}, label='apt post-install', context=context)

        assert status == modules.runners.SCRIPT_ERROR
        assert calls == []
        for fragment in ('{{app:version}}', "'htop'", "'latest'", "'apt'"):
            assert fragment in caplog.text

    def test_version_in_an_uninstaller_fails(self, modules, calls, caplog):
        uninstaller = script(modules, [{'cmd': ['rm -rf ~/.tool/{{app:version}}']}])

        assert uninstaller.run(app_name='tool', manager_map={}, operation='uninstall') == modules.runners.SCRIPT_ERROR

        assert calls == []
        assert 'available only in installers and post-install scripts' in caplog.text

    def test_probes_expand_the_name_and_reject_the_version(self, modules, calls, caplog):
        named = modules.runners.Probe.from_data('linux', [{'cmd': ['command -v {{app:name}}']}])
        versioned = modules.runners.Probe.from_data('linux', [{'cmd': ['tool --version | grep {{app:version}}']}])

        assert named.check('tool') is True
        assert versioned.check('tool') is False

        assert calls == [('cmd', 'command -v tool')]
        assert 'available only in installers and post-install scripts' in caplog.text

    def test_other_namespaces_are_left_untouched(self, modules, calls):
        installer = script(modules, [{'cmd': ['echo {{foo:bar}} {{app:name}}']}])

        installer.run(app_name='tool', manager_map={})

        assert calls == [('cmd', 'echo {{foo:bar}} tool')]

    def test_patch_commands_keep_expanding_at_patch_time(self, modules, monkeypatch):
        monkeypatch.setattr(modules.placeholders.ut.Shell, 'run', lambda command, **kwargs: type('R', (), {'stdout': 'amd64\n'})())

        line = modules.placeholders.expand_commands('Architectures: {{cmd:dpkg --print-architecture}}')

        assert line == 'Architectures: amd64'

    def test_patch_command_with_braces_inside(self, modules, monkeypatch):
        commands = []
        monkeypatch.setattr(
            modules.placeholders.ut.Shell, 'run',
            lambda command, **kwargs: commands.append(command) or type('R', (), {'stdout': 'noble\n'})(),
        )

        line = modules.placeholders.expand_commands('Suites: {{cmd:printf %s "${UBUNTU_CODENAME:-x}"}}')

        assert line == 'Suites: noble'
        assert commands == ['printf %s "${UBUNTU_CODENAME:-x}"']


class TestLoadTime:
    def test_unknown_app_key_is_invalid(self, modules):
        with pytest.raises(ValueError) as exc:
            modules.inventory.AppInventory().parse_app_item(
                'tool', {'installers': {'linux': [{'cmd': ['echo {{app:arch}}']}]}}
            )

        assert "'tool'" in str(exc.value)
        assert '{{app:arch}}' in str(exc.value)

    def test_installer_version_needs_a_default_value(self, modules):
        with pytest.raises(ValueError) as exc:
            modules.inventory.AppInventory().parse_app_item(
                'tool', {'versions': ['1.0'], 'installers': {'linux': [{'cmd': ['get {{app:version}}']}]}}
            )

        assert "'tool'" in str(exc.value)
        assert "'default_version'" in str(exc.value)

    def test_installer_version_with_a_declared_default(self, modules):
        app = modules.inventory.AppInventory().parse_app_item(
            'tool', {'versions': ['1.0'], 'default_version': '1.0', 'installers': {'linux': [{'cmd': ['get {{app:version}}']}]}}
        )

        assert app.installers['linux'].uses_placeholder('app', 'version')

    def test_inv_add_rejects_an_unknown_app_key(self, modules, monkeypatch, tmp_path, caplog):
        source = tmp_path / 'tool.yml'
        source.write_text(yaml.safe_dump({'tool': {'installers': {'linux': [{'cmd': ['echo {{app:arch}}']}]}}}))
        before = modules.inventory_path.read_text()
        monkeypatch.setattr('sys.argv', ['aplet', 'inv', 'add', '--source', str(source)])

        modules.main.main()

        assert '{{app:arch}}' in caplog.text
        assert modules.inventory_path.read_text() == before

    def test_inv_add_rejects_malformed_versions(self, modules, monkeypatch, tmp_path, caplog):
        source = tmp_path / 'tool.yml'
        source.write_text(yaml.safe_dump({'tool': {'versions': 20}}))
        before = modules.inventory_path.read_text()
        monkeypatch.setattr('sys.argv', ['aplet', 'inv', 'add', '--source', str(source)])

        modules.main.main()

        assert "'tool' field 'versions'" in caplog.text
        assert modules.inventory_path.read_text() == before
