class TestRunners:
    def test_action_from_dict_normalizes_manager_action_string(self, modules):
        action = modules.runners.Action.from_dict(
            {'brew': 'openssl readline sqlite3'},
            allowed_manager_actions=modules.managers.IMPLEMENTED,
        )

        assert action.type == 'brew'
        assert action.payload == ['openssl', 'readline', 'sqlite3']

    def test_custom_installer_run_dispatches_all_supported_action_types(self, modules, monkeypatch):
        calls = []
        traces = []
        monkeypatch.setattr(modules.runners.logger, 'trace', lambda message: traces.append(message))
        monkeypatch.setattr(
            modules.runners.ut.Shell,
            'run',
            lambda command: calls.append(('cmd', command)),
        )
        monkeypatch.setattr(
            modules.runners.ut.Files,
            'patch_file',
            lambda path, block_id, patch, app_name='PATCH': calls.append(
                ('patch_file', path, block_id, tuple(patch), app_name)
            ),
        )

        class FakeManager:
            @staticmethod
            def install(*targets):
                calls.append(('install', targets))

            @staticmethod
            def uninstall(*targets):
                calls.append(('uninstall', targets))

        installer = modules.runners.Script.from_data(
            'linux',
            [
                {'cmd': ['echo demo', 'echo done']},
                {'patch_file': {'path': '~/.bashrc', 'id': 'demo-block', 'content': 'export DEMO=1\n'}},
                {'apt': ['curl', 'git']},
            ],
            allowed_manager_actions=modules.managers.IMPLEMENTED,
        )

        status = installer.run(app_name='demo', manager_map={'apt': FakeManager})

        assert status == modules.runners.SCRIPT_OK
        assert calls == [
            ('cmd', 'echo demo'),
            ('cmd', 'echo done'),
            ('patch_file', '~/.bashrc', 'demo-block', ('export DEMO=1',), 'demo'),
            ('install', ('curl', 'git')),
        ]
        assert traces == [
            'cmd: echo demo',
            'cmd: echo done',
            'patch_file: ~/.bashrc demo-block',
        ]

    def test_custom_installer_run_uninstall_operation_dispatches_manager_uninstall(self, modules):
        calls = []

        class FakeManager:
            @staticmethod
            def install(*targets):
                calls.append(('install', targets))

            @staticmethod
            def uninstall(*targets):
                calls.append(('uninstall', targets))

        installer = modules.runners.Script.from_data(
            'linux',
            [{'apt': ['curl', 'git']}],
            allowed_manager_actions=modules.managers.IMPLEMENTED,
        )

        status = installer.run(app_name='demo', manager_map={'apt': FakeManager}, operation='uninstall')

        assert status == modules.runners.SCRIPT_OK
        assert calls == [('uninstall', ('curl', 'git'))]

    def test_custom_installer_run_returns_interrupted_on_keyboard_interrupt(self, modules, monkeypatch, caplog):
        monkeypatch.setattr(
            modules.runners.ut.Shell,
            'run',
            lambda command: (_ for _ in ()).throw(KeyboardInterrupt()),
        )
        installer = modules.runners.Script.from_data('linux', [{'cmd': ['sleep 10']}])

        status = installer.run(app_name='demo', manager_map={})

        assert status == modules.runners.SCRIPT_INTERRUPTED
        assert "Installer 'linux' interrupted by user" in caplog.text

    def test_custom_installer_run_logs_exception_and_returns_error(self, modules, monkeypatch, caplog):
        monkeypatch.setattr(
            modules.runners.ut.Shell,
            'run',
            lambda command: (_ for _ in ()).throw(RuntimeError('boom')),
        )
        installer = modules.runners.Script.from_data('linux', [{'cmd': ['false']}])

        status = installer.run(app_name='demo', manager_map={})

        assert status == modules.runners.SCRIPT_ERROR
        assert 'RuntimeError: boom' in caplog.text

    def test_failing_step_is_reported_in_one_line_with_traceback_only_at_debug(self, modules, caplog):
        caplog.set_level('DEBUG')
        installer = modules.runners.Script.from_data('linux', [{'cmd': ['true']}, {'cmd': ['false']}])

        status = installer.run(app_name='demo', manager_map={})

        assert status == modules.runners.SCRIPT_ERROR
        errors = [record for record in caplog.records if record.levelname == 'ERROR']
        assert [record.getMessage() for record in errors] == [
            "Installer 'linux' for 'demo' failed at step 2/2 (cmd): $ false exited with status 1"
        ]
        assert status.reason == "installer 'linux' failed at step 2/2 (cmd): $ false exited with status 1"
        assert all(record.exc_info is None for record in errors)
        tracebacks = [record for record in caplog.records if record.exc_info]
        assert [record.levelname for record in tracebacks] == ['DEBUG']

    def test_custom_probe_check_runs_all_cmd_actions(self, modules, monkeypatch):
        calls = []
        monkeypatch.setattr(
            modules.runners.ut.Shell,
            'run',
            lambda command: calls.append(command),
        )

        probe = modules.runners.Probe.from_data(
            'linux',
            [{'cmd': ['demo --version', 'which demo']}],
        )

        assert probe.check() is True
        assert calls == ['demo --version', 'which demo']

    def test_custom_probe_rejects_non_cmd_actions(self, modules):
        try:
            modules.runners.Probe.from_data(
                'linux',
                [{'patch_file': {'path': '~/.bashrc', 'id': 'demo-block', 'content': 'export DEMO=1'}}],
            )
        except ValueError as exc:
            assert str(exc) == "[-] Unknown action 'patch_file'. Allowed: cmd"
        else:
            raise AssertionError('Expected invalid probe action to fail')


class TestInstallPlaceholder:
    DESTINATION = '/home/u/My Apps/github/o/tool/v1.0'

    def script(self, modules, actions):
        return modules.runners.Script.from_data('linux', actions, allowed_manager_actions=modules.managers.IMPLEMENTED)

    def context(self, modules, destination=DESTINATION, method='gitnest'):
        from pathlib import Path

        return modules.runners.InstallContext(method=method, destination=Path(destination) if destination else None)

    def capture(self, modules, monkeypatch):
        calls = []
        monkeypatch.setattr(modules.runners.ut.Shell, 'run', lambda command: calls.append(('cmd', command)))
        monkeypatch.setattr(
            modules.runners.ut.Files,
            'patch_file',
            lambda path, block_id, patch, app_name='PATCH': calls.append(('patch_file', tuple(patch))),
        )
        return calls

    def test_cmd_steps_get_the_quoted_destination(self, modules, monkeypatch):
        monkeypatch.setattr(modules.runners.ut.platform, 'system', lambda: 'Linux')
        calls = self.capture(modules, monkeypatch)
        script = self.script(modules, [
            {'cmd': ['make -C {{install:destination}}', 'ls {{install:destination}}/bin']},
            {'patch_file': {'path': '~/.bashrc', 'id': 'tool', 'content': 'export PATH="{{install:destination}}/bin:$PATH"\n'}},
        ])

        status = script.run(app_name='tool', manager_map={}, label='post-install', context=self.context(modules))

        assert status == modules.runners.SCRIPT_OK
        assert calls == [
            ('cmd', f"make -C '{self.DESTINATION}'"),
            ('cmd', f"ls '{self.DESTINATION}'/bin"),
            ('patch_file', (f'export PATH="{self.DESTINATION}/bin:$PATH"',)),
        ]

    def test_string_script_is_quoted_too(self, modules, monkeypatch):
        monkeypatch.setattr(modules.runners.ut.platform, 'system', lambda: 'Linux')
        calls = self.capture(modules, monkeypatch)
        script = self.script(modules, [{'cmd': 'cd {{install:destination}}\nmake'}])

        script.run(app_name='tool', manager_map={}, label='post-install', context=self.context(modules))

        assert calls[0][1].endswith(f"cd '{self.DESTINATION}'\nmake")

    def test_powershell_quoting_on_windows(self, modules, monkeypatch):
        monkeypatch.setattr(modules.runners.ut.platform, 'system', lambda: 'Windows')
        calls = self.capture(modules, monkeypatch)
        script = self.script(modules, [{'cmd': ['dir {{install:destination}}']}])

        script.run(app_name='tool', manager_map={}, label='post-install', context=self.context(modules, "C:\\Apps\\it's"))

        assert calls == [('cmd', "dir 'C:\\Apps\\it''s'")]

    def test_method_without_destination_fails_before_any_step(self, modules, monkeypatch, caplog):
        calls = self.capture(modules, monkeypatch)
        script = self.script(modules, [{'cmd': ['echo first']}, {'cmd': ['make -C {{install:destination}}']}])

        status = script.run(
            app_name='tool', manager_map={}, label='post-install', context=self.context(modules, None, method='pacman')
        )

        assert status == modules.runners.SCRIPT_ERROR
        assert calls == []
        assert '{{install:destination}}' in caplog.text
        assert "'tool'" in caplog.text
        assert "'pacman'" in caplog.text

    def test_installers_reject_the_placeholder(self, modules, monkeypatch, caplog):
        calls = self.capture(modules, monkeypatch)
        script = self.script(modules, [{'cmd': ['make -C {{install:destination}}']}])

        assert script.run(app_name='tool', manager_map={}) == modules.runners.SCRIPT_ERROR

        assert calls == []
        assert 'available only in manager post-install scripts' in caplog.text

    def test_uninstallers_reject_the_placeholder(self, modules, monkeypatch, caplog):
        calls = self.capture(modules, monkeypatch)
        script = self.script(modules, [{'cmd': ['rm -rf {{install:destination}}']}])

        assert script.run(app_name='tool', manager_map={}, operation='uninstall') == modules.runners.SCRIPT_ERROR

        assert calls == []
        assert 'available only in manager post-install scripts' in caplog.text

    def test_unknown_key_is_an_error(self, modules, monkeypatch, caplog):
        self.capture(modules, monkeypatch)
        script = self.script(modules, [{'cmd': ['echo {{install:version}}']}])

        status = script.run(app_name='tool', manager_map={}, label='post-install', context=self.context(modules))

        assert status == modules.runners.SCRIPT_ERROR
        assert "Unknown placeholder '{{install:version}}'" in caplog.text

    def test_probes_reject_the_placeholder(self, modules, monkeypatch, caplog):
        calls = self.capture(modules, monkeypatch)
        probe = modules.runners.Probe.from_data('linux', [{'cmd': ['test -d {{install:destination}}']}])

        assert probe.check() is False

        assert calls == []
        assert 'available only in manager post-install scripts' in caplog.text

    def test_actions_without_placeholders_are_untouched(self, modules):
        action = modules.runners.Action('cmd', ['echo {{cmd:date}}'])
        context = modules.placeholders.ScriptContext(app_name='tool', kind='installer')

        assert action.expanded(context) is action
