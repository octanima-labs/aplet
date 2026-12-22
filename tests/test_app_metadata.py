"""App ``description`` and ``homepage``: validation, detail blocks, JSON, and bundled coverage."""

import json
from urllib.parse import urlsplit

import pytest
import yaml

from tests.test_listing import cli  # noqa: F401  (fixture)
from tests.test_manager_bootstrap import host  # noqa: F401  (fixture)


LAZYGIT = {
    'description': 'Simple terminal UI for git commands',
    'homepage': 'https://github.com/jesseduffield/lazygit',
    'managers': {'pacman': None},
}


def parse(modules, name, data):
    return modules.inventory.AppInventory().parse_app_item(name, data)


def load(modules, apps):
    modules.inventory_path.write_text('### APLET INVENTORY ###\n' + yaml.safe_dump({'apps': apps}, sort_keys=False))
    return modules.inventory.AppInventory().load(modules.inventory_path)


def details(modules, app):
    listing = modules.main.listing
    return listing.detail_block(listing.build_view(modules.inventory.AppInventory(), app))


class TestDescription:
    def test_one_line(self, modules):
        app = parse(modules, 'ripgrep', {'description': 'Fast recursive search that respects .gitignore'})

        assert app.description == 'Fast recursive search that respects .gitignore'

    def test_block_keeps_lines_without_trailing_newline(self, modules):
        app = parse(modules, 'tool', yaml.safe_load('description: |\n  First line.\n  Second line.\n'))

        assert app.description == 'First line.\nSecond line.'

    def test_absent_is_none(self, modules):
        assert parse(modules, 'tool', {}).description is None

    @pytest.mark.parametrize('value', ['   ', '\n', 3, ['text']])
    def test_invalid_value_names_the_app_and_field(self, modules, value):
        with pytest.raises((TypeError, ValueError)) as exc:
            parse(modules, 'tool', {'description': value})

        assert "'tool'" in str(exc.value)
        assert 'description' in str(exc.value)


class TestHomepage:
    @pytest.mark.parametrize('url', ['https://github.com/jesseduffield/lazygit', 'http://example.com'])
    def test_web_url(self, modules, url):
        assert parse(modules, 'tool', {'homepage': url}).homepage == url

    def test_absent_is_none(self, modules):
        assert parse(modules, 'tool', {}).homepage is None

    @pytest.mark.parametrize('value', [
        'github.com/owner/tool', 'ftp://example.com/tool', 'https://', 'https://exa mple.com', '', 3,
    ])
    def test_invalid_value_names_the_app_and_field(self, modules, value):
        with pytest.raises((TypeError, ValueError)) as exc:
            parse(modules, 'tool', {'homepage': value})

        assert "'tool'" in str(exc.value)
        assert 'homepage' in str(exc.value)


class TestLoading:
    @pytest.mark.parametrize('field, value', [('description', '  '), ('homepage', 'github.com/owner/tool')])
    def test_invalid_entry_is_skipped_and_the_rest_loads(self, modules, caplog, field, value):
        inventory = load(modules, {
            'tool': {field: value, 'managers': {'pacman': None}},
            'lazygit': LAZYGIT,
        })

        assert inventory.get_app('tool') is None
        assert inventory.get_app('lazygit').homepage == LAZYGIT['homepage']
        assert "Skipping app 'tool'" in caplog.text
        assert field in caplog.text


class TestDetailBlock:
    def test_both_fields_lead_the_block(self, modules):
        fields = {key: LAZYGIT[key] for key in ('description', 'homepage')}

        block = details(modules, parse(modules, 'no-such-tool', fields)).plain

        assert block.startswith(
            'no-such-tool\n'
            '  description         Simple terminal UI for git commands\n'
            '  homepage            https://github.com/jesseduffield/lazygit\n'
            '  installed           no\n'
        )

    def test_without_fields_the_block_starts_with_installed(self, modules):
        block = details(modules, parse(modules, 'tool', {})).plain

        assert block.startswith('tool\n  installed           no\n')
        assert 'description' not in block
        assert 'homepage' not in block

    def test_further_description_lines_align_under_the_value(self, modules):
        app = parse(modules, 'tool', {'description': 'First line.\n\nThird line.'})

        assert details(modules, app).plain.startswith(
            'tool\n'
            '  description         First line.\n'
            '\n'
            '                      Third line.\n'
            '  installed           no\n'
        )

    def test_homepage_is_a_link(self, modules):
        block = details(modules, parse(modules, 'lazygit', LAZYGIT))

        assert any(span.style.link == LAZYGIT['homepage'] for span in block.spans if hasattr(span.style, 'link'))


class TestCli:
    def test_show_block(self, cli):
        cli.catalog({'lazygit': LAZYGIT})

        out, _ = cli('inv', 'show', 'lazygit')

        assert out.startswith('lazygit\n  description         Simple terminal UI for git commands\n  homepage            https://')

    def test_list_json_values_and_nulls(self, cli):
        cli.catalog({'lazygit': LAZYGIT, 'tool': {'managers': {'pacman': None}}})

        apps = {app['name']: app for app in json.loads(cli('inv', 'list', '--all', '--json')[0])['result']['apps']}

        assert (apps['lazygit']['description'], apps['lazygit']['homepage']) == (LAZYGIT['description'], LAZYGIT['homepage'])
        assert (apps['tool']['description'], apps['tool']['homepage']) == (None, None)

    def test_show_json(self, cli):
        cli.catalog({'lazygit': LAZYGIT})

        app = json.loads(cli('inv', 'show', '--json', 'lazygit')[0])['result']['apps'][0]

        assert app['homepage'] == LAZYGIT['homepage']


class TestBundledInventory:
    def test_every_bundled_app_has_description_and_homepage(self, modules):
        inventory = modules.inventory.AppInventory().load(modules.utils.Config.BUILTIN_INVENTORY_PATH)

        missing = [app.name for app in inventory.apps if not app.description or not app.homepage]

        assert missing == []
        assert all(urlsplit(app.homepage).scheme == 'https' for app in inventory.apps)
