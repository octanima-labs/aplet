"""The ``BindingSnapshot`` test helper: tests get the module and class bindings of a fresh import."""

import sys
import types

from tests.conftest import BindingSnapshot, package_namespaces


def make_package(monkeypatch, name='snapshot_pkg'):
    """Register a small package with one submodule, ``inner``, that defines ``Outer.Nested``."""
    package = types.ModuleType(name)
    package.__path__ = []
    inner = types.ModuleType(f'{name}.inner')
    exec(
        'CACHE = None\n'
        'SETTINGS = {"mode": "a"}\n'
        'class Outer:\n'
        '    status = None\n'
        '    class Nested:\n'
        '        records = None\n',
        inner.__dict__,
    )
    for cls in (inner.Outer, inner.Outer.Nested):
        cls.__module__ = inner.__name__
    package.inner = inner
    monkeypatch.setitem(sys.modules, name, package)
    monkeypatch.setitem(sys.modules, inner.__name__, inner)
    return package, inner


class TestBindingSnapshot:
    def test_restore_rebinds_changed_names_and_deletes_added_ones(self, monkeypatch):
        _, inner = make_package(monkeypatch)
        snapshot = BindingSnapshot([inner, inner.Outer, inner.Outer.Nested])
        original_settings = inner.SETTINGS

        inner.CACHE = 'warm'
        inner.SETTINGS = {'mode': 'b'}
        inner.ADDED = 1
        inner.Outer.status = 'ready'
        inner.Outer.added = 2
        inner.Outer.Nested.records = {'x': 1}

        snapshot.restore()

        assert inner.CACHE is None
        assert inner.SETTINGS is original_settings
        assert not hasattr(inner, 'ADDED')
        assert inner.Outer.status is None
        assert 'added' not in vars(inner.Outer)
        assert inner.Outer.Nested.records is None

    def test_restore_puts_back_container_contents_in_place(self, monkeypatch):
        _, inner = make_package(monkeypatch)
        inner.Outer.entries = {}
        inner.Outer.order = ['a']
        inner.Outer.seen = set()
        snapshot = BindingSnapshot([inner, inner.Outer])
        settings, entries, order, seen = inner.SETTINGS, inner.Outer.entries, inner.Outer.order, inner.Outer.seen

        inner.SETTINGS['mode'] = 'b'
        entries[('pacman', None)] = 'list'
        order.append('b')
        seen.add('x')

        snapshot.restore()

        assert inner.SETTINGS is settings and settings == {'mode': 'a'}
        assert inner.Outer.entries is entries and entries == {}
        assert inner.Outer.order is order and order == ['a']
        assert inner.Outer.seen is seen and seen == set()

    def test_restore_leaves_dunder_names_alone(self, monkeypatch):
        _, inner = make_package(monkeypatch)
        snapshot = BindingSnapshot([inner])

        inner.__doc__ = 'changed'

        snapshot.restore()

        assert inner.__doc__ == 'changed'

    def test_package_namespaces_include_nested_classes_and_skip_foreign_ones(self, monkeypatch):
        package, inner = make_package(monkeypatch)
        inner.Foreign = types.SimpleNamespace  # defined elsewhere, only referenced here
        monkeypatch.setattr('pkgutil.walk_packages', lambda path, prefix: [types.SimpleNamespace(name=inner.__name__)])

        namespaces = package_namespaces(package.__name__)

        assert namespaces[:2] == [package, inner]
        assert set(namespaces[2:]) == {inner.Outer, inner.Outer.Nested}

    def test_package_namespaces_skip_main_modules(self, monkeypatch):
        package, inner = make_package(monkeypatch)
        listed = [types.SimpleNamespace(name=f'{package.__name__}.__main__'), types.SimpleNamespace(name=inner.__name__)]
        monkeypatch.setattr('pkgutil.walk_packages', lambda path, prefix: listed)

        assert package_namespaces(package.__name__)[:2] == [package, inner]
