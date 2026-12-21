import subprocess

import pytest
import yaml

from tests.conftest import posix_only


def run_script(modules, actions, app_name='demo'):
    script = modules.runners.Script.from_data(
        'linux',
        actions,
        allowed_manager_actions=modules.managers.IMPLEMENTED,
    )
    return script.run(app_name=app_name, manager_map={})


def patch(path, content, block_id='demo-block'):
    return {'patch_file': {'path': str(path), 'id': block_id, 'content': content}}


@posix_only
class TestCmdListForm:
    def test_steps_run_in_order(self, modules, tmp_path):
        status = run_script(modules, [{'cmd': [f'mkdir -p {tmp_path}/a', f'touch {tmp_path}/a/f']}])

        assert status == modules.runners.SCRIPT_OK
        assert (tmp_path / 'a' / 'f').exists()

    def test_first_failure_stops_later_steps(self, modules, tmp_path):
        status = run_script(modules, [{'cmd': ['false', f'touch {tmp_path}/marker']}])

        assert status == modules.runners.SCRIPT_ERROR
        assert not (tmp_path / 'marker').exists()

    def test_state_is_not_shared_between_steps(self, modules, monkeypatch, tmp_path):
        work_dir = tmp_path / 'work'
        target_dir = tmp_path / 'target'
        work_dir.mkdir()
        target_dir.mkdir()
        monkeypatch.chdir(work_dir)

        status = run_script(modules, [{'cmd': [f'cd {target_dir}', 'touch marker']}])

        assert status == modules.runners.SCRIPT_OK
        assert (work_dir / 'marker').exists()
        assert not (target_dir / 'marker').exists()


@posix_only
class TestCmdScriptForm:
    def test_lines_share_state(self, modules, tmp_path):
        status = run_script(modules, [{'cmd': f'cd {tmp_path}\ntouch marker\n'}])

        assert status == modules.runners.SCRIPT_OK
        assert (tmp_path / 'marker').exists()

    def test_intermediate_failure_stops_script(self, modules, tmp_path):
        status = run_script(modules, [{'cmd': f'false\ntouch {tmp_path}/marker\n'}])

        assert status == modules.runners.SCRIPT_ERROR
        assert not (tmp_path / 'marker').exists()

    def test_comment_lines_are_ignored(self, modules, tmp_path):
        script = f'# create the marker\ntouch {tmp_path}/marker\n# done\n'

        status = run_script(modules, [{'cmd': script}])

        assert status == modules.runners.SCRIPT_OK
        assert (tmp_path / 'marker').exists()

    def test_probe_script_with_failing_line_fails(self, modules):
        probe = modules.runners.Probe.from_data('linux', [{'cmd': 'false\ntrue\n'}])

        assert probe.check() is False


class TestCmdScriptPreamble:
    @pytest.mark.parametrize(
        ('system', 'preamble'),
        [
            ('Linux', 'set -e'),
            ('Darwin', 'set -e'),
            ('Windows', "$ErrorActionPreference = 'Stop'; $PSNativeCommandUseErrorActionPreference = $true"),
        ],
    )
    def test_script_preamble_per_platform(self, modules, monkeypatch, fake_platform, system, preamble):
        calls = []
        traces = []
        fake_platform(system)
        monkeypatch.setattr(modules.runners.ut.Shell, 'run', lambda command: calls.append(command))
        monkeypatch.setattr(modules.runners.logger, 'trace', lambda message: traces.append(message))

        status = run_script(modules, [{'cmd': 'echo one\necho two\n'}])

        assert status == modules.runners.SCRIPT_OK
        assert calls == [f'{preamble}\necho one\necho two\n']
        assert traces == ['cmd: echo one\necho two\n']

    def test_list_form_has_no_preamble(self, modules, monkeypatch):
        calls = []
        monkeypatch.setattr(modules.runners.ut.Shell, 'run', lambda command: calls.append(command))

        run_script(modules, [{'cmd': ['echo one', 'echo two']}])

        assert calls == ['echo one', 'echo two']

    def test_to_dict_round_trips_authored_shapes(self, modules):
        actions = [
            {'cmd': 'echo one\necho two\n'},
            {'cmd': ['echo one']},
            {'patch_file': {'path': '~/.bashrc', 'id': 'demo', 'content': 'export A=1\n'}},
            {'apt': ['curl', 'git']},
        ]
        script = modules.runners.Script.from_data('linux', actions, allowed_manager_actions=modules.managers.IMPLEMENTED)

        assert script.to_data() == actions


class TestPatchFileMapping:
    def test_multiline_content_written_verbatim(self, modules, tmp_path):
        target = tmp_path / 'docker.sources'
        content = 'Types: deb\nURIs: https://example.com\n\n# trailing comment\n'

        status = run_script(modules, [patch(target, content, block_id='docker')])

        assert status == modules.runners.SCRIPT_OK
        assert target.read_text() == (
            '### APLET - demo:docker ###\n'
            'Types: deb\n'
            'URIs: https://example.com\n'
            '\n'
            '# trailing comment\n'
            '### END - demo:docker ###\n'
        )

    @posix_only
    def test_placeholders_are_expanded(self, modules, tmp_path):
        target = tmp_path / 'sources'

        run_script(modules, [patch(target, 'Architectures: {{cmd:printf amd64}}\n')])

        assert 'Architectures: amd64\n' in target.read_text()

    def test_reapplying_replaces_block_in_place(self, modules, tmp_path):
        target = tmp_path / '.bashrc'
        target.write_text('before\n')

        run_script(modules, [patch(target, 'export A=1\n')])
        run_script(modules, [patch(target, 'export A=2\n')])

        contents = target.read_text()
        assert contents.count('### APLET - demo:demo-block ###') == 1
        assert 'export A=2\n' in contents
        assert 'export A=1\n' not in contents
        assert contents.startswith('before\n')

    @pytest.mark.parametrize(
        ('payload', 'error_type', 'message'),
        [
            (
                ['~/.bashrc', 'demo-block', 'export A=1'],
                TypeError,
                "'patch_file' expects a mapping with 'path', 'id' and 'content'",
            ),
            (
                {'path': '~/.bashrc', 'content': 'export A=1'},
                ValueError,
                "'patch_file' is missing required key(s): id",
            ),
            (
                {'path': '~/.bashrc', 'id': 'demo', 'content': '  \n'},
                ValueError,
                "'patch_file' key 'content' must be a non-empty string",
            ),
            (
                {'path': '~/.bashrc', 'id': 'demo', 'content': 'export A=1', 'mode': '0644'},
                ValueError,
                "'patch_file' has unknown key(s): mode",
            ),
        ],
    )
    def test_invalid_definitions_skipped_at_load(self, modules, tmp_path, caplog, payload, error_type, message):
        inventory_path = tmp_path / 'invalid.yml'
        inventory_path.write_text(
            yaml.safe_dump({'apps': {
                'demo': {'installers': {'linux': [{'patch_file': payload}]}},
                'other': {},
            }})
        )

        inventory = modules.inventory.AppInventory().load(inventory_path)

        assert inventory.get_app('demo') is None
        assert inventory.get_app('other') is not None
        location = f"{modules.utils.Config._display_path(inventory_path)}:2"
        assert (
            f"Skipping app 'demo' in inventory 'invalid' ({location}): Inventory entry 'demo' installer 'linux': {message}"
            in caplog.text
        )

    @pytest.mark.parametrize(
        ('payload', 'error_type', 'message'),
        [
            (
                ['~/.bashrc', 'demo-block', 'export A=1'],
                TypeError,
                "'patch_file' expects a mapping with 'path', 'id' and 'content'",
            ),
            (
                {'path': '~/.bashrc', 'content': 'export A=1'},
                ValueError,
                "'patch_file' is missing required key(s): id",
            ),
            (
                {'path': '~/.bashrc', 'id': 'demo', 'content': '  \n'},
                ValueError,
                "'patch_file' key 'content' must be a non-empty string",
            ),
            (
                {'path': '~/.bashrc', 'id': 'demo', 'content': 'export A=1', 'mode': '0644'},
                ValueError,
                "'patch_file' has unknown key(s): mode",
            ),
        ],
    )
    def test_invalid_definitions_rejected_in_strict_load(self, modules, tmp_path, payload, error_type, message):
        inventory_path = tmp_path / 'invalid.yml'
        inventory_path.write_text(
            yaml.safe_dump({'apps': {'demo': {'installers': {'linux': [{'patch_file': payload}]}}}})
        )

        with pytest.raises(error_type) as exc_info:
            modules.inventory.AppInventory().load(inventory_path, strict=True)

        assert str(exc_info.value) == f"[-] Inventory entry 'demo' installer 'linux': {message}"

    @pytest.mark.parametrize(
        ('payload', 'error_type', 'message'),
        [
            (
                ['~/.bashrc', 'demo-block', 'export A=1'],
                TypeError,
                "'patch_file' expects a mapping with 'path', 'id' and 'content'",
            ),
            (
                {'path': '~/.bashrc', 'content': 'export A=1'},
                ValueError,
                "'patch_file' is missing required key(s): id",
            ),
            (
                {'path': '~/.bashrc', 'id': 'demo', 'content': '  \n'},
                ValueError,
                "'patch_file' key 'content' must be a non-empty string",
            ),
            (
                {'path': '~/.bashrc', 'id': 'demo', 'content': 'export A=1', 'mode': '0644'},
                ValueError,
                "'patch_file' has unknown key(s): mode",
            ),
        ],
    )
    def test_add_rejects_invalid_patch_file(self, modules, monkeypatch, tmp_path, caplog, payload, error_type, message):
        source = tmp_path / 'myrepo.yml'
        source.write_text(yaml.safe_dump({'myrepo': {'installers': {'linux': [{'patch_file': payload}]}}}))
        before = modules.inventory_path.read_text()
        monkeypatch.setattr('sys.argv', ['aplet', 'inv', 'add', '--source', str(source)])

        modules.main.main()

        assert message in caplog.text
        assert modules.inventory_path.read_text() == before


class TestPackageManagerActions:
    def test_string_and_list_forms_install_same_targets(self, modules):
        calls = []

        class FakeManager:
            @staticmethod
            def install(*targets):
                calls.append(targets)

        for payload in ('base-devel openssl', ['base-devel', 'openssl']):
            script = modules.runners.Script.from_data(
                'linux',
                [{'pacman': payload}],
                allowed_manager_actions=modules.managers.IMPLEMENTED,
            )
            script.run(app_name='demo', manager_map={'pacman': FakeManager})

        assert calls == [('base-devel', 'openssl'), ('base-devel', 'openssl')]


WINDOWS_ONLY_KEYS = {'win', 'choco', 'scoop', 'winget'}
"""Script keys (platform tokens or manager names) whose scripts run only on Windows."""


def posix_cmd_steps(inventory):
    """Yield ``(where, step)`` for every ``cmd`` step of ``inventory`` that runs on a POSIX host."""
    for app in inventory.apps:
        groups = [
            ('installer', app.installers),
            ('uninstaller', app.uninstallers),
            ('post_install', app.post_install),
            ('probe', {key: probe for key, probe in app.probes.items() if probe is not None}),
            *((f'{manager} post_install', scripts) for manager, scripts in app.manager_post_install.items()),
        ]
        for kind, scripts in groups:
            for key, script in scripts.items():
                if set(key.lower().replace('windows', 'win').split('_')) <= WINDOWS_ONLY_KEYS:
                    continue
                for index, action in enumerate(script.actions, 1):
                    if action.type != 'cmd':
                        continue
                    steps = [action.payload] if isinstance(action.payload, str) else action.payload
                    for number, step in enumerate(steps, 1):
                        yield f"{app.name} {kind} '{key}' action {index} step {number}", step


class TestBundledInventories:
    @posix_only
    def test_bundled_posix_cmd_steps_parse_with_sh(self, modules):
        path = modules.repo_root.joinpath('aplet', 'resources', 'inventory.yml')
        inventory = modules.inventory.AppInventory().load(path, strict=True)
        steps = list(posix_cmd_steps(inventory))
        assert steps, 'the bundled inventory declares no POSIX cmd steps'

        failures = {}
        for where, step in steps:
            result = subprocess.run(
                ['/bin/sh', '-n'],
                input=modules.runners.Action.script_command(step),
                capture_output=True, text=True, check=False,
            )
            if result.returncode != 0:
                failures[where] = result.stderr.strip()

        assert not failures, 'not valid POSIX sh:\n' + '\n'.join(f'  {where}: {why}' for where, why in failures.items())

    def test_bundled_inventory_loads_with_patch_file_mappings(self, modules):
        path = modules.repo_root.joinpath('aplet', 'resources', 'inventory.yml')

        inventory = modules.inventory.AppInventory().load(path, strict=True)

        patch_actions = [
            action
            for app in inventory.apps
            for scripts in (app.installers, app.uninstallers, app.post_install)
            for script in scripts.values()
            for action in script.actions
            if action.type == 'patch_file'
        ]
        assert all(isinstance(action.payload, dict) for action in patch_actions)

    def test_bundled_nodejs_installs_node_versions_through_nvm(self, modules, monkeypatch, fake_platform):
        path = modules.repo_root.joinpath('aplet', 'resources', 'inventory.yml')
        inventory = modules.inventory.AppInventory().load(path, strict=True)
        nodejs = inventory.get_app('nodejs')
        commands = []
        fake_platform('Linux')
        monkeypatch.setattr(modules.runners.ut.Shell, 'run', lambda command, **kwargs: commands.append(command))

        nodejs.installers['glibc_macos'].run(
            app_name='nodejs', manager_map={}, version=modules.runners.VersionContext('lts', 'lts/*')
        )

        assert nodejs.default_version == 'lts'
        assert nodejs.declared_version_names() == ['latest', 'lts', '24', '22', '20']
        assert commands[0].rstrip().endswith("nvm install 'lts/*'")
        assert '{{' not in commands[0]
        assert inventory.method_version_skip_reason(nodejs, 'win', '22') is not None
        assert inventory.method_version_skip_reason(nodejs, 'win', 'latest') is not None
        assert inventory.method_version_skip_reason(nodejs, 'win', 'lts') is None
        assert nodejs.installers['win'].to_data()[1] == {'choco': ['nodejs-lts']}
        assert inventory.get_app('openspec').managers['npm'] == {'candidate': '@fission-ai/openspec'}
