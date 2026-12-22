import pytest
import yaml


def load(modules, apps):
    modules.inventory_path.write_text('### APLET INVENTORY ###\n' + yaml.safe_dump({'apps': apps}, sort_keys=False))
    return modules.inventory.AppInventory().load(modules.inventory_path)


class TestCommandsField:
    def test_list_of_commands(self, modules):
        app = modules.inventory.AppInventory().parse_app_item(
            'nodejs', {'commands': ['node', 'npm', 'npx'], 'managers': {'pacman': None}}
        )

        assert app.commands == ['node', 'npm', 'npx']
        assert app.effective_commands('pacman') == ['node', 'npm', 'npx']

    def test_single_command_as_a_string(self, modules):
        app = modules.inventory.AppInventory().parse_app_item('sublime-text', {'commands': 'subl'})

        assert app.effective_commands() == ['subl']

    @pytest.mark.parametrize('value', [['bin/tool'], ['bin\\tool'], [''], [3], {'a': 'b'}])
    def test_invalid_value_names_the_app(self, modules, value):
        with pytest.raises((TypeError, ValueError)) as exc:
            modules.inventory.AppInventory().parse_app_item('tool', {'commands': value})

        assert "'tool'" in str(exc.value)
        assert 'commands' in str(exc.value)

    def test_invalid_entry_is_skipped_and_the_rest_loads(self, modules, caplog):
        inventory = load(modules, {
            'tool': {'commands': ['bin/tool'], 'managers': {'pacman': None}},
            'tmux': {'managers': {'pacman': None}},
        })

        assert inventory.get_app('tool') is None
        assert inventory.get_app('tmux') is not None
        assert "Skipping app 'tool'" in caplog.text


class TestFallbacks:
    def test_gitnest_links_name_the_commands(self, modules):
        app = modules.inventory.AppInventory().parse_app_item(
            'fzf', {'managers': {'gitnest': {'candidate': 'github/junegunn/fzf', 'links': ['fzf', 'fzf-tmux:bin/fzf-tmux']}}}
        )

        assert app.effective_commands('gitnest') == ['fzf', 'fzf-tmux']
        assert app.effective_commands('pacman') == ['fzf']

    def test_app_name_without_declaration(self, modules):
        app = modules.inventory.AppInventory().parse_app_item('tmux', {'managers': {'pacman': None}})

        assert app.effective_commands('pacman') == ['tmux']


def details(modules, app, api=None):
    """Return the plain detail block of ``app`` as ``aplet inv list --details`` shows it."""
    listing = modules.main.listing
    api = api or modules.inventory.AppInventory()
    return listing.detail_block(listing.build_view(api, app)).plain


class TestListing:
    def test_detailed_listing_shows_differing_commands(self, modules):
        inventory = load(modules, {
            'nodejs': {'commands': ['node', 'npm', 'npx'], 'managers': {'pacman': None}},
            'tmux': {'commands': 'tmux', 'managers': {'pacman': None}},
        })

        assert '  commands            node, npm, npx\n' in details(modules, inventory.get_app('nodejs'), inventory)
        assert 'commands' not in details(modules, inventory.get_app('tmux'), inventory)


class TestBundledInventory:
    def test_bundled_nodejs_declares_node(self, modules):
        inventory = modules.inventory.AppInventory().load(modules.utils.Config.BUILTIN_INVENTORY_PATH)

        assert 'node' in inventory.get_app('nodejs').commands
        assert inventory.get_app('sublime-text').commands == ['subl']
