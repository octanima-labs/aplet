"""Tests for app patterns: parsing, and tag and category filters on inventory layers."""

import pytest
import yaml


HEADER = '### APLET INVENTORY ###\n'


def write_inventory(path, apps):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(HEADER + yaml.safe_dump({'apps': apps}, sort_keys=False))
    return path


def register(modules, *sources):
    """Set the configured sources: ``(name, path, options)`` triples."""
    modules.utils.Config.data['INVENTORY_SOURCES'] = [
        modules.utils.InventorySource(name, path, **options) for name, path, options in sources
    ]


def load(modules):
    inventory = modules.inventory.AppInventory().load()
    modules.main.INVENTORY = inventory
    return inventory


def user_config(modules, text):
    path = modules.utils.Config.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


class TestParsePattern:
    @pytest.fixture
    def patterns(self, modules):
        import aplet.patterns

        return aplet.patterns

    def test_name_tag_and_category(self, patterns):
        assert patterns.parse_pattern('vscode*') == patterns.AppPattern('vscode*', 'name', glob='vscode*')
        assert patterns.parse_pattern('tag:lang-*') == patterns.AppPattern('tag:lang-*', 'tag', glob='lang-*')
        assert patterns.parse_pattern('category:development > editors') == patterns.AppPattern(
            'category:development > editors', 'category', path=('development', 'editors'),
        )

    @pytest.mark.parametrize(
        ('text', 'message'),
        [
            ('tgas:games', "'tgas:' in pattern 'tgas:games' is not a valid pattern prefix"),
            ('tag:', "needs a value after 'tag:'"),
            ('category:  ', "needs a value after 'category:'"),
            ('category:games >', 'has an empty segment'),
            ('category:Games', "invalid segment 'Games'"),
        ],
    )
    def test_invalid_patterns(self, patterns, text, message):
        with pytest.raises(ValueError, match=message):
            patterns.parse_pattern(text)

    def test_matching(self, patterns):
        tag = patterns.parse_pattern('tag:lang-*')
        category = patterns.parse_pattern('category:development > editors')

        assert tag.matches('x', ['cli', 'lang-python'], [])
        assert not tag.matches('x', ['cli'], [])
        assert category.matches('x', [], ['development', 'editors', 'terminal'])
        assert not category.matches('x', [], ['development'])
        # Invalid entries have no known tags or category.
        assert not tag.matches('x', None, None)
        assert not category.matches('x', None, None)


class TestPatternValidation:
    @pytest.mark.parametrize(
        ('text', 'message'),
        [
            ('INVENTORY_SOURCES:\n  - name: builtin\n    path: builtin\n    exclude: ["tgas:games"]\n',
             "'exclude' of inventory source 'builtin': 'tgas:' in pattern"),
            ('USER_INVENTORY:\n  exclude: ["category:a >"]\n', "'USER_INVENTORY.exclude': Category path"),
            ('HIDDEN_APPS: ["category:games >"]\n', "'HIDDEN_APPS': Category path"),
            ('HIDDEN_APPS: docker\n', "'HIDDEN_APPS' must be a list"),
        ],
    )
    def test_invalid_patterns_make_the_config_invalid(self, modules, text, message):
        user_config(modules, text)

        with pytest.raises(modules.utils.ConfigError) as exc:
            modules.utils.Config.load()

        assert message in exc.value.reason

    def test_hidden_apps_default_to_none(self, modules):
        modules.utils.Config.load()

        assert modules.utils.Config.hidden_apps() == ()


class TestTagAndCategoryFilters:
    def test_exclude_by_tag(self, modules):
        base = write_inventory(modules.home.joinpath('base.yml'), {
            'steam': {'tags': ['games']}, 'htop': {'tags': ['cli']},
        })
        register(modules, ('base', base, {'exclude': ('tag:games',)}))

        inventory = load(modules)

        assert [app.name for app in inventory.apps] == ['htop']
        assert list(inventory.layers[0].excluded) == ['steam']

    def test_include_by_category_prefix(self, modules):
        family = write_inventory(modules.home.joinpath('family.yml'), {
            'neovim': {'category': ['development', 'editors', 'terminal']},
            'gimp': {'category': ['graphics']},
        })
        register(modules, ('family', family, {'include': ('category:development > editors',)}))

        assert [app.name for app in load(modules).apps] == ['neovim']

    def test_tag_glob_in_the_user_inventory(self, modules):
        write_inventory(modules.inventory_path, {'mytool': {'tags': ['wip-2026']}, 'other': {}})
        register(modules)
        modules.utils.Config.data['USER_INVENTORY'] = {'exclude': ['tag:wip-*']}

        inventory = load(modules)

        assert [app.name for app in inventory.apps] == ['other']

    def test_tag_patterns_do_not_match_invalid_entries(self, modules, caplog):
        base = write_inventory(modules.home.joinpath('base.yml'), {
            'broken': {'tags': ['games'], 'managers': 'apt'}, 'steam': {'tags': ['games']},
        })
        register(modules, ('base', base, {'exclude': ('tag:games',)}))

        load(modules)

        # The invalid entry has no known tags, so the tag pattern does not silence it.
        assert "Skipping app 'broken'" in caplog.text

    def test_unmatched_patterns_per_kind(self, modules):
        base = write_inventory(modules.home.joinpath('base.yml'), {
            'broken': {'tags': ['games'], 'managers': 'apt'}, 'htop': {'tags': ['cli'], 'category': ['system']},
        })
        register(modules, ('base', base, {
            'exclude': ('broken', 'tag:games', 'tag:cli', 'category:system', 'category:games'),
        }))

        layer = load(modules).layers[0]

        # Name patterns count invalid entries; tag and category patterns only valid ones.
        assert layer.unmatched == ['tag:games', 'category:games']
