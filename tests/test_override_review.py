"""Tests for user override tracking, ``aplet inv overrides``, the ``inv list`` note, and the ``inv rm`` guard."""

import importlib
import json
import sys

import pytest
import yaml


HEADER = '### APLET INVENTORY ###\n'


def write_inventory(path, apps):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(HEADER + yaml.safe_dump({'apps': apps}, sort_keys=False))
    return path


def register(modules, *sources):
    """Set the configured sources: ``(name, path)`` pairs or ``(name, path, options)`` triples."""
    modules.utils.Config.data['INVENTORY_SOURCES'] = [
        modules.utils.InventorySource(source[0], source[1], **(source[2] if len(source) > 2 else {}))
        for source in sources
    ]


def load(modules):
    inventory = modules.inventory.AppInventory().load()
    modules.main.INVENTORY = inventory
    return inventory


def stored(modules):
    return yaml.safe_load(modules.overrides_path.read_text())['apps']


def statuses(inventory):
    return {
        review.name: {definition.layer: definition.status for definition in review.hidden}
        for review in inventory.override_reviews()
    }


def record_install(modules, name, **provenance):
    modules.state.StateStore().record_install(name, **provenance)


@pytest.fixture
def base(modules):
    """Source ``base`` defining ``abc`` and ``docker``; the user inventory overrides ``abc``."""
    path = write_inventory(modules.home.joinpath('base.yml'), {
        'abc': {'managers': {'apt': {}}},
        'docker': {'managers': {'apt': {}}},
    })
    register(modules, ('base', path))
    write_inventory(modules.inventory_path, {'abc': {'installers': {'linux': [{'cmd': 'echo abc'}]}}})
    return path


@pytest.fixture
def pacman_host(modules, monkeypatch):
    monkeypatch.setattr(modules.utils.Platform, 'detect_package_managers', lambda announce=True: ['pacman'])


class TestFingerprint:
    def fingerprint(self, modules, text):
        return modules.inventory.entry_fingerprint(yaml.safe_load(text))

    def test_formatting_does_not_count(self, modules):
        original = "managers:\n  apt: {}\n  pacman:\n    candidate: abc\ntags: [cli]\n"
        reformatted = (
            "# a comment\n"
            "tags:\n"
            "    - 'cli'\n"
            "\n"
            "managers:\n"
            "    pacman: {candidate: \"abc\"}   # inline\n"
            "    apt: {}\n"
        )

        assert self.fingerprint(modules, original) == self.fingerprint(modules, reformatted)

    def test_content_counts(self, modules):
        original = "managers:\n  apt: {}\n"

        assert self.fingerprint(modules, original) != self.fingerprint(modules, "managers:\n  apt: {}\n  winget: {}\n")
        assert self.fingerprint(modules, original) != self.fingerprint(modules, "managers:\n  apt: {candidate: x}\n")

    def test_loaded_apps_carry_their_fingerprint(self, modules, base):
        inventory = load(modules)

        hidden = inventory.layers[0].apps['abc']
        assert hidden.fingerprint == modules.inventory.entry_fingerprint({'managers': {'apt': {}}})
        assert inventory.get_app('abc').fingerprint is not None


class TestTracking:
    def test_store_lives_next_to_the_state_file(self, modules, base):
        load(modules)

        assert modules.overrides_path.exists()
        assert modules.overrides_path.parent == modules.state_path.parent

    def test_first_sight_is_recorded_as_unchanged(self, modules, base):
        inventory = load(modules)

        assert statuses(inventory) == {'abc': {'base': 'unchanged'}}
        assert stored(modules) == {'abc': {'base': inventory.layers[0].apps['abc'].fingerprint}}

    def test_upstream_edit_is_a_change(self, modules, base):
        load(modules)
        write_inventory(base, {'abc': {'managers': {'apt': {}, 'snap': {}}}, 'docker': {'managers': {'apt': {}}}})

        inventory = load(modules)

        assert statuses(inventory) == {'abc': {'base': 'changed'}}
        assert inventory.override_reviews()[0].changed

    def test_reformatting_upstream_is_not_a_change(self, modules, base):
        load(modules)
        base.write_text(HEADER + 'apps:\n  docker:\n    managers: {apt: {}}\n  # moved\n  abc:\n    managers:\n      apt: {}\n')

        assert statuses(load(modules)) == {'abc': {'base': 'unchanged'}}

    def test_stale_pairs_are_dropped(self, modules, base):
        load(modules)
        write_inventory(modules.inventory_path, {'mytool': {}})

        inventory = load(modules)

        assert inventory.override_reviews() == []
        assert stored(modules) == {}

    def test_no_write_when_nothing_changed(self, modules, base):
        load(modules)
        saves = []
        store = modules.state.OverrideStore()
        original = store.save
        store.save = lambda fingerprints: saves.append(fingerprints) or original(fingerprints)

        modules.inventory.AppInventory(overrides=store).load()

        assert saves == []

    def test_source_clashes_are_not_tracked(self, modules):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'docker': {}})
        register(modules, ('base', base), ('alice', alice))

        inventory = load(modules)

        assert inventory.override_reviews() == []
        assert not modules.overrides_path.exists()

    def test_excluded_definitions_are_not_tracked(self, modules, base):
        register(modules, ('base', base, {'exclude': ('abc',)}))

        assert load(modules).override_reviews() == []

    def test_load_of_a_single_file_does_not_track(self, modules, base):
        inventory = modules.inventory.AppInventory().load(modules.inventory_path)

        assert inventory.override_reviews() == []
        assert not modules.overrides_path.exists()

    def test_read_only_store_records_nothing(self, modules, base):
        store = modules.state.OverrideStore(read_only=True)

        inventory = modules.inventory.AppInventory(overrides=store).load()

        assert statuses(inventory) == {'abc': {'base': 'unchanged'}}
        assert not modules.overrides_path.exists()

    def test_write_errors_are_ignored(self, modules, base, monkeypatch):
        def fail(self, fingerprints):
            raise OSError('read-only file system')

        monkeypatch.setattr(modules.state.OverrideStore, 'save', fail)

        assert statuses(load(modules)) == {'abc': {'base': 'unchanged'}}

    def test_unreadable_store_is_treated_as_empty(self, modules, base, caplog):
        modules.overrides_path.parent.mkdir(parents=True, exist_ok=True)
        modules.overrides_path.write_text('apps: [unclosed\n')

        inventory = load(modules)

        assert statuses(inventory) == {'abc': {'base': 'unchanged'}}
        assert 'Ignoring unreadable override file' in caplog.text


class TestOverridesCommand:
    def run(self, modules, *args):
        return modules.main.main(['inv', 'overrides', *args])

    def test_no_overrides(self, modules, capsys):
        load(modules)

        assert self.run(modules) == 0

        assert 'Your user inventory overrides no app' in capsys.readouterr().out

    def test_lists_status_and_methods_here(self, modules, base, pacman_host, capsys):
        load(modules)
        write_inventory(base, {'abc': {'managers': {'apt': {}, 'pacman': {}}}, 'docker': {'managers': {'apt': {}}}})
        load(modules)

        assert self.run(modules) == 0

        out = capsys.readouterr().out
        assert 'abc  overrides base (changed: pacman available here)' in out
        assert 'docker' not in out
        assert '--reviewed' in out

    def test_changed_definition_without_methods_here(self, modules, base, pacman_host, capsys):
        load(modules)
        write_inventory(base, {'abc': {'managers': {'apt': {}, 'snap': {}}}})
        load(modules)

        self.run(modules)

        assert 'changed: no method available here' in capsys.readouterr().out

    def test_user_only_installer(self, modules, base, capsys):
        record_install(modules, 'abc', source='user', method='linux')
        load(modules)

        self.run(modules)

        assert "installed with 'linux', which only your definition provides" in capsys.readouterr().out

    def test_installer_the_upstream_also_provides(self, modules, base, capsys):
        write_inventory(base, {'abc': {'installers': {'linux': [{'cmd': 'echo upstream'}]}}})
        record_install(modules, 'abc', source='user', method='linux')
        load(modules)

        self.run(modules)

        assert 'which only your definition provides' not in capsys.readouterr().out

    def test_reviewed_by_name(self, modules, base, capsys):
        load(modules)
        write_inventory(base, {'abc': {'managers': {'snap': {}}}, 'docker': {'managers': {'apt': {}}}})
        load(modules)

        assert self.run(modules, '--reviewed', 'abc') == 0

        assert statuses(modules.main.INVENTORY) == {'abc': {'base': 'unchanged'}}
        assert statuses(load(modules)) == {'abc': {'base': 'unchanged'}}
        assert 'abc  overrides base (unchanged)' in capsys.readouterr().out

    def test_reviewed_without_names_marks_every_changed_override(self, modules, base):
        write_inventory(modules.inventory_path, {'abc': {}, 'docker': {}})
        load(modules)
        write_inventory(base, {'abc': {'managers': {'snap': {}}}, 'docker': {'managers': {'snap': {}}}})
        load(modules)

        assert self.run(modules, '--reviewed') == 0

        assert statuses(load(modules)) == {'abc': {'base': 'unchanged'}, 'docker': {'base': 'unchanged'}}

    def test_reviewed_with_an_unknown_name(self, modules, base, caplog):
        load(modules)
        write_inventory(base, {'abc': {'managers': {'snap': {}}}})
        load(modules)

        assert self.run(modules, '--reviewed', 'htop', 'abc') == 1

        assert "'htop' is not an app your user inventory overrides" in caplog.text
        assert statuses(load(modules)) == {'abc': {'base': 'unchanged'}}


class TestListNote:
    NOTE = "[!] 1 override has upstream changes: abc (run 'aplet inv overrides')"

    def changed(self, modules, base):
        load(modules)
        write_inventory(base, {'abc': {'managers': {'snap': {}}}, 'docker': {'managers': {'apt': {}}}})
        load(modules)

    def test_piped_goes_to_stderr(self, modules, base, capsys):
        self.changed(modules, base)

        modules.main.main(['inv', 'list', '--all'])

        captured = capsys.readouterr()
        assert self.NOTE in captured.err
        assert 'upstream changes' not in captured.out

    def test_in_a_terminal(self, modules, base, capsys, monkeypatch):
        self.changed(modules, base)
        monkeypatch.setattr(sys.stdout, 'isatty', lambda: True, raising=False)

        modules.main.main(['inv', 'list'])

        assert self.NOTE in capsys.readouterr().out

    def test_not_with_json(self, modules, base, capsys):
        self.changed(modules, base)

        modules.main.main(['inv', 'list', '--json'])

        captured = capsys.readouterr()
        json.loads(captured.out)
        assert 'upstream changes' not in captured.out + captured.err

    def test_nothing_to_report(self, modules, base, capsys):
        load(modules)

        modules.main.main(['inv', 'list', '--all'])

        assert 'upstream changes' not in capsys.readouterr().err

    def test_not_on_other_commands(self, modules, base, capsys):
        self.changed(modules, base)

        modules.main.main(['inv', 'search', '-n', 'abc'])

        captured = capsys.readouterr()
        assert 'upstream changes' not in captured.out + captured.err


class TestRmGuard:
    def run(self, modules, *args):
        return modules.main.main(['inv', 'rm', *args])

    def test_refused_without_force(self, modules, base, caplog):
        record_install(modules, 'abc', source='user', method='linux')
        load(modules)
        before = modules.inventory_path.read_text()

        assert self.run(modules, 'abc') == 1

        assert modules.inventory_path.read_text() == before
        assert 'aplet uninstall abc' in caplog.text
        assert 'aplet inv rm abc' in caplog.text
        assert 'aplet install abc' in caplog.text

    def test_forced_removal_warns(self, modules, base, caplog):
        record_install(modules, 'abc', source='user', method='linux')
        load(modules)

        assert self.run(modules, 'abc', '--force') == 0

        assert 'abc' not in yaml.safe_load(modules.inventory_path.read_text())['apps']
        warnings = [record.getMessage() for record in caplog.records if record.levelname == 'WARNING']
        assert any('aplet uninstall abc' in message for message in warnings)

    def test_no_guard_for_package_manager_installs(self, modules, base, caplog):
        write_inventory(modules.inventory_path, {'docker': {'managers': {'apt': {}}}})
        record_install(modules, 'docker', source='user', method='apt', package='docker', manager={})
        load(modules)

        assert self.run(modules, 'docker', '--force') == 0

        assert 'docker' not in (yaml.safe_load(modules.inventory_path.read_text())['apps'] or {})
        assert 'aplet uninstall docker' not in caplog.text

    def test_no_guard_for_an_install_from_another_layer(self, modules, base, caplog, monkeypatch):
        record_install(modules, 'abc', source='base', method='linux')
        load(modules)
        monkeypatch.setattr('builtins.input', lambda prompt='': 'y')

        assert self.run(modules, 'abc') == 0

        assert 'abc' not in (yaml.safe_load(modules.inventory_path.read_text())['apps'] or {})
        assert 'aplet uninstall abc' not in caplog.text


class TestDoctor:
    @pytest.fixture
    def doctor(self, modules):
        return importlib.import_module('aplet.doctor')

    def configure(self, modules, base):
        modules.utils.Config.FILE.write_text(
            f'INVENTORY_SOURCES:\n  - name: builtin\n    enabled: false\n  - name: base\n    path: {base}\n'
        )

    def test_changed_override_is_a_warning(self, doctor, modules, base):
        self.configure(modules, base)
        load(modules)
        write_inventory(base, {'abc': {'managers': {'snap': {}}}})

        findings = [finding for finding in doctor.run().findings if finding.subject == 'abc']

        assert [(finding.group, finding.severity) for finding in findings] == [('inventories', 'warning')]
        assert "'base'" in findings[0].message
        assert 'aplet inv overrides' in findings[0].hint

    def test_doctor_records_nothing(self, doctor, modules, base):
        self.configure(modules, base)

        report = doctor.run()

        assert not modules.overrides_path.exists()
        assert not [finding for finding in report.findings if finding.subject == 'abc']
