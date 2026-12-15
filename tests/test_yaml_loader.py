"""Tests for ``aplet.utils.Yaml``: the C parser with its pure-Python fallback, repeated keys, and lines."""

import pytest
import yaml


TEXT = '''### APLET INVENTORY ###
base: &base
  tags: [a]
apps:
  docker:
    managers:
      apt: {}
      apt: {candidate: docker.io}
  vim:
    <<: *base
    tags: [b]
  docker:
    tags: [c]
  git: {}
'''

PARSERS = ['c', 'python']


@pytest.fixture(params=PARSERS)
def parser(request, modules, monkeypatch):
    """Force the C parser or the pure-Python one; returns the parser name."""
    if request.param == 'c' and not hasattr(yaml, 'CSafeLoader'):
        pytest.skip('PyYAML was built without libyaml')
    monkeypatch.setattr(modules.utils, 'HAS_LIBYAML', request.param == 'c')
    return request.param


class TestDocument:
    def test_data_matches_safe_load(self, modules, parser):
        assert modules.utils.Yaml.document(TEXT).data == yaml.safe_load(TEXT)

    def test_repeated_app_and_nested_key_with_lines(self, modules, parser):
        ut = modules.utils
        document = ut.Yaml.document(TEXT)

        assert document.duplicates == (
            ut.Duplicate(('apps',), 'docker', (5, 12)),
            ut.Duplicate(('apps', 'docker', 'managers'), 'apt', (7, 8)),
        )
        assert document.app_lines == {'docker': [5, 12], 'vim': [9], 'git': [14]}

    def test_duplicates_under_an_entry(self, modules, parser):
        ut = modules.utils
        document = ut.Yaml.document(TEXT)

        assert document.duplicates_under(('apps', 'docker')) == [ut.Duplicate(('apps', 'docker', 'managers'), 'apt', (7, 8))]
        assert document.duplicates_under(('apps', 'vim')) == []
        assert len(document.duplicates_under(('apps',))) == 2

    def test_merge_keys_are_not_duplicates(self, modules, parser):
        text = 'a: &a {x: 1}\nb: &b {y: 2}\nc:\n  <<: *a\n  <<: *b\n  x: 3\n'

        document = modules.utils.Yaml.document(text)

        assert document.duplicates == ()
        assert document.data['c'] == yaml.safe_load(text)['c']

    def test_scalar_keys_compare_by_value(self, modules, parser):
        document = modules.utils.Yaml.document('1: a\n"1": b\n0x1: c\n')

        assert [(d.key, d.lines) for d in document.duplicates] == [(1, (1, 3))]

    def test_repeated_key_in_a_sequence_item(self, modules, parser):
        ut = modules.utils
        document = ut.Yaml.document('apps:\n  tool:\n    installers:\n      linux:\n        - cmd: a\n          cmd: b\n')

        assert document.duplicates == (ut.Duplicate(('apps', 'tool', 'installers', 'linux', 0), 'cmd', (5, 6)),)

    def test_empty_and_non_mapping_documents(self, modules, parser):
        ut = modules.utils

        assert ut.Yaml.document('') == ut.YamlDocument(None)
        assert ut.Yaml.document('[1, 2]').app_lines == {}
        assert ut.Yaml.document('apps: [a]\n').app_lines == {}

    def test_both_parsers_agree(self, modules, monkeypatch):
        if not hasattr(yaml, 'CSafeLoader'):
            pytest.skip('PyYAML was built without libyaml')
        ut = modules.utils
        monkeypatch.setattr(ut, 'HAS_LIBYAML', True)
        fast = ut.Yaml.document(TEXT)
        monkeypatch.setattr(ut, 'HAS_LIBYAML', False)

        assert ut.Yaml.document(TEXT) == fast


class TestLoad:
    def test_last_key_wins(self, modules, parser):
        assert modules.utils.Yaml.loads('a: 1\na: 2\n') == {'a': 2}

    def test_load_reads_utf8(self, modules, parser, tmp_path):
        path = tmp_path.joinpath('data.yml')
        path.write_text('name: café\n', encoding='utf-8')

        assert modules.utils.Yaml.load(path) == {'name': 'café'}

    def test_uses_the_c_parser_when_available(self, modules, monkeypatch):
        if not hasattr(yaml, 'CSafeLoader'):
            pytest.skip('PyYAML was built without libyaml')
        ut = modules.utils
        monkeypatch.setattr(ut, 'HAS_LIBYAML', True)
        used = []
        real = yaml.load
        monkeypatch.setattr(yaml, 'load', lambda text, Loader: (used.append(Loader), real(text, Loader=Loader))[1])

        ut.Yaml.loads('a: 1\n')

        assert used == [yaml.CSafeLoader]


class TestSyntaxErrors:
    @pytest.mark.parametrize('text', ['a: [1\nb: 2\n', 'a: b: c\n', 'a:\n\t- 1\n', 'x: !!python/object:os.system 1\n'])
    def test_errors_read_the_same_with_both_parsers(self, modules, monkeypatch, text):
        ut = modules.utils
        messages = {}
        for name in PARSERS:
            if name == 'c' and not hasattr(yaml, 'CSafeLoader'):
                continue
            monkeypatch.setattr(ut, 'HAS_LIBYAML', name == 'c')
            for read in (ut.Yaml.loads, ut.Yaml.document):
                with pytest.raises(yaml.YAMLError) as caught:
                    read(text)
                messages.setdefault(read.__name__, set()).add(str(caught.value))
        with pytest.raises(yaml.YAMLError) as expected:
            yaml.load(text, Loader=yaml.SafeLoader)

        assert all(found == {str(expected.value)} for found in messages.values())


class TestBundledFiles:
    @pytest.mark.parametrize('name', ['inventory.yml', 'icons.yml'])
    def test_parse_to_the_same_data_as_safe_load(self, modules, parser, name):
        ut = modules.utils
        path = ut.RESOURCE_DIR.joinpath(name)
        expected = yaml.load(path.read_text(encoding='utf-8'), Loader=yaml.SafeLoader)

        document = ut.Yaml.document(path.read_text(encoding='utf-8'))

        assert ut.Yaml.load(path) == expected
        assert document.data == expected
        assert document.duplicates == ()
