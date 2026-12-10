import logging

import yaml


INVENTORY_TEXT = '''### APLET INVENTORY ###
apps:
  # demo is installed through brew
  demo:
    candidate: demo
    managers:
      brew:
        candidate: demo
'''


class TestStateStore:
    def test_missing_file_yields_empty_state(self, modules, tmp_path):
        store = modules.state.StateStore(tmp_path / 'missing' / 'state.yml')

        assert store.load() == {}

    def test_first_write_creates_directory_and_round_trips(self, modules, tmp_path):
        path = tmp_path / 'nested' / 'dir' / 'state.yml'
        store = modules.state.StateStore(path)

        store.set_installed('docker', True)
        store.set_installed('htop', False)

        assert path.exists()
        assert yaml.safe_load(path.read_text()) == {
            'apps': {'docker': {'installed': True}, 'htop': {'installed': False}},
        }
        assert modules.state.StateStore(path).load() == {'docker': True, 'htop': False}

    def test_set_installed_keeps_other_fields(self, modules, tmp_path):
        path = tmp_path / 'state.yml'
        path.write_text(yaml.safe_dump({'apps': {'docker': {'installed': False, 'version': '27.0'}}}))

        modules.state.StateStore(path).set_installed('docker', True)

        assert yaml.safe_load(path.read_text()) == {'apps': {'docker': {'installed': True, 'version': '27.0'}}}

    def test_corrupt_file_warns_and_yields_empty_state(self, modules, tmp_path, caplog):
        path = tmp_path / 'state.yml'
        path.write_text('apps: [unclosed\n')

        with caplog.at_level(logging.WARNING):
            state = modules.state.StateStore(path).load()

        assert state == {}
        assert str(path) in caplog.text

    def test_unexpected_shape_warns_and_yields_empty_state(self, modules, tmp_path, caplog):
        path = tmp_path / 'state.yml'
        path.write_text('- docker\n')

        state = modules.state.StateStore(path).load()

        assert state == {}
        assert str(path) in caplog.text

    def test_write_replaces_atomically_and_leaves_no_temp_files(self, modules, monkeypatch, tmp_path):
        state_dir = tmp_path / 'state-dir'
        path = state_dir / 'state.yml'
        replaced = []
        real_replace = modules.state.os.replace
        monkeypatch.setattr(
            modules.state.os,
            'replace',
            lambda src, dst: (replaced.append((src, dst)), real_replace(src, dst)),
        )

        modules.state.StateStore(path).set_installed('docker', True)

        assert len(replaced) == 1
        temp_name, target = replaced[0]
        assert str(target) == str(path)
        assert str(temp_name) != str(path)
        assert [entry.name for entry in state_dir.iterdir()] == ['state.yml']

    def test_failed_write_keeps_previous_file_and_removes_temp(self, modules, monkeypatch, tmp_path):
        state_dir = tmp_path / 'state-dir'
        path = state_dir / 'state.yml'
        store = modules.state.StateStore(path)
        store.set_installed('docker', True)
        previous = path.read_text()

        def fail(src, dst):
            raise OSError('disk full')

        monkeypatch.setattr(modules.state.os, 'replace', fail)

        try:
            store.set_installed('htop', True)
        except OSError:
            pass
        else:
            raise AssertionError('Expected the write to fail')

        assert path.read_text() == previous
        assert [entry.name for entry in state_dir.iterdir()] == ['state.yml']

    def test_default_path_is_patched_in_tests(self, modules):
        assert modules.state.StateStore().path == modules.state_path

    def test_many_lookups_parse_the_file_once(self, modules, monkeypatch, tmp_path):
        path = tmp_path / 'state.yml'
        path.write_text(yaml.safe_dump({'apps': {'docker': {'installed': True}, 'htop': {'installed': False}}}))
        store = modules.state.StateStore(path)
        parses = []
        real_load = modules.state.yaml.safe_load
        monkeypatch.setattr(modules.state.yaml, 'safe_load', lambda text: (parses.append(1), real_load(text))[1])

        for _ in range(60):
            store.record('docker')
            store.records()

        assert len(parses) == 1
        assert store.record('docker').installed is True

    def test_corrupt_file_warns_once(self, modules, tmp_path, caplog):
        path = tmp_path / 'state.yml'
        path.write_text('apps: [unclosed\n')
        store = modules.state.StateStore(path)

        with caplog.at_level(logging.WARNING):
            for _ in range(10):
                assert store.record('docker') is None

        assert caplog.text.count('Ignoring unreadable state file') == 1

    def test_write_then_lookup_returns_written_values_without_parsing(self, modules, monkeypatch, tmp_path):
        path = tmp_path / 'state.yml'
        store = modules.state.StateStore(path)
        store.record_install('htop', source='builtin', method='apt', package='htop', manager={})
        monkeypatch.setattr(modules.state.yaml, 'safe_load', lambda text: (_ for _ in ()).throw(AssertionError('no re-parse')))

        record = store.record('htop')

        assert record.installed is True
        assert (record.source, record.method, record.package) == ('builtin', 'apt', 'htop')

    def test_change_by_another_store_is_seen(self, modules, tmp_path):
        path = tmp_path / 'state.yml'
        store = modules.state.StateStore(path)
        store.set_installed('docker', True)
        assert store.load() == {'docker': True}

        modules.state.StateStore(path).set_installed('docker', False)

        assert store.load() == {'docker': False}

    def test_reload_parses_again(self, modules, monkeypatch, tmp_path):
        path = tmp_path / 'state.yml'
        path.write_text(yaml.safe_dump({'apps': {'docker': {'installed': True}}}))
        store = modules.state.StateStore(path)
        store.load()
        parses = []
        real_load = modules.state.yaml.safe_load
        monkeypatch.setattr(modules.state.yaml, 'safe_load', lambda text: (parses.append(1), real_load(text))[1])

        store.reload()
        store.load()

        assert len(parses) == 1


class TestInstallState:
    def _inventory(self, modules, monkeypatch):
        modules.inventory_path.write_text(INVENTORY_TEXT)
        api = modules.inventory.AppInventory().load(modules.inventory_path)
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda: ['brew'])
        monkeypatch.setattr(modules.managers.Brew, 'is_installed_target', staticmethod(lambda target_mgr, candidate: False))
        return api

    def test_install_records_state_and_leaves_inventory_unchanged(self, modules, monkeypatch):
        api = self._inventory(modules, monkeypatch)
        before = modules.inventory_path.read_bytes()
        monkeypatch.setattr(api, '_install_via_named_manager', lambda app, manager_name, force=False, version=None, venv=None: None)

        api.install('demo')

        assert modules.inventory_path.read_bytes() == before
        assert modules.state.StateStore().load() == {'demo': True}

    def test_uninstall_records_state_and_leaves_inventory_unchanged(self, modules, monkeypatch):
        modules.state.StateStore().set_installed('demo', True)
        api = self._inventory(modules, monkeypatch)
        before = modules.inventory_path.read_bytes()
        monkeypatch.setattr(api, '_uninstall_via_named_manager', lambda app, manager_name, remove_repo=False, venv=None: None)

        api.uninstall('demo')

        assert modules.inventory_path.read_bytes() == before
        assert modules.state.StateStore().load() == {'demo': False}

    def test_recorded_state_takes_precedence_over_probes(self, modules, monkeypatch):
        modules.state.StateStore().set_installed('demo', True)
        api = self._inventory(modules, monkeypatch)
        monkeypatch.setattr(api, '_probe_app_via_probes', lambda app: (_ for _ in ()).throw(AssertionError('probes must not run')))

        assert api.is_app_installed(api.get_app('demo')) is True

    def test_state_is_shared_across_inventories(self, modules, monkeypatch, tmp_path):
        api = self._inventory(modules, monkeypatch)
        monkeypatch.setattr(api, '_install_via_named_manager', lambda app, manager_name, force=False, version=None, venv=None: None)
        api.install('demo')

        other_inventory = tmp_path / 'other-inventory.yml'
        other_inventory.write_text('apps:\n  demo:\n    candidate: something-else\n  unrelated: {}\n')
        other = modules.inventory.AppInventory().load(other_inventory)

        assert other.get_app('demo').installed is True
        assert other.get_app('unrelated').installed is None
