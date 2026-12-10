class TestApp:
    def test_add_manager_stores_only_defined_values(self, modules):
        app = modules.inventory.App('demo')

        assert app.installed is None
        assert app.probes == {}
        assert app.post_install == {}
        assert app.uninstallers == {}
        assert app.dependencies == []

        app.add_manager('brew', candidate='--cask demo')

        assert app.managers['brew'] == {'candidate': '--cask demo'}

    def test_add_manager_warns_without_force(self, modules, caplog):
        app = modules.inventory.App('demo')
        app.add_manager('brew', candidate='demo')

        app.add_manager('brew', candidate='other-demo')

        assert app.managers['brew']['candidate'] == 'demo'
        assert "Manager 'brew' already defined" in caplog.text

    def test_remove_manager_ignores_missing_entries(self, modules):
        app = modules.inventory.App('demo')

        app.remove_manager('missing')

        assert app.managers == {}

    def test_add_installer_stores_named_installer(self, modules):
        app = modules.inventory.App('demo', preference=['linux'])
        installer = modules.runners.Script.from_data(
            'linux',
            [{'cmd': ['echo demo']}],
            allowed_manager_actions=modules.managers.IMPLEMENTED,
        )

        app.add_installer(installer)

        assert app.preference == ['linux']
        assert app.installers['linux'] is installer

    def test_add_uninstaller_stores_named_uninstaller(self, modules):
        app = modules.inventory.App('demo', preference=['linux'])
        uninstaller = modules.runners.Script.from_data(
            'linux',
            [{'cmd': ['echo remove demo']}],
            allowed_manager_actions=modules.managers.IMPLEMENTED,
        )

        app.add_uninstaller(uninstaller)

        assert app.preference == ['linux']
        assert app.uninstallers['linux'] is uninstaller

    def test_add_post_install_stores_named_installer(self, modules):
        app = modules.inventory.App('demo', preference=['linux'])
        installer = modules.runners.Script.from_data(
            'linux',
            [{'cmd': ['echo post install demo']}],
            allowed_manager_actions=modules.managers.IMPLEMENTED,
        )

        app.add_post_install(installer)

        assert app.preference == ['linux']
        assert app.post_install['linux'] is installer

    def test_add_probe_stores_manager_refs_and_custom_probes(self, modules):
        app = modules.inventory.App('demo')
        probe = modules.runners.Probe.from_data(
            'linux',
            [{'cmd': ['demo --version']}],
        )

        app.add_probe('brew')
        app.add_probe('linux', probe)

        assert app.probes['brew'] is None
        assert app.probes['linux'] is probe

    def test_installed_accepts_only_bool_or_none(self, modules):
        assert modules.inventory.App('unknown').installed is None
        assert modules.inventory.App('installed', installed=True).installed is True
        assert modules.inventory.App('missing', installed=False).installed is False

        try:
            modules.inventory.App('bad', installed='true')
        except TypeError as exc:
            assert str(exc) == "[-] App 'installed' must be true, false, or null"
        else:
            raise AssertionError('Expected invalid installed value to fail')

    def test_dependencies_accept_list_and_dedupe(self, modules):
        app = modules.inventory.App('demo', dependencies=['git', 'curl', 'git'])

        assert app.dependencies == ['git', 'curl']

    def test_dependencies_reject_invalid_values_and_self_dependency(self, modules):
        try:
            modules.inventory.App('demo', dependencies='git')
        except TypeError as exc:
            assert str(exc) == "[-] App 'dependencies' must be a list of strings"
        else:
            raise AssertionError('Expected invalid dependencies value to fail')

        try:
            modules.inventory.App('demo', dependencies=['demo'])
        except ValueError as exc:
            assert str(exc) == "[-] App 'demo' cannot depend on itself"
        else:
            raise AssertionError('Expected self dependency to fail')

    def test_add_dependency_validates_against_inventory(self, modules):
        api = modules.inventory.AppInventory()
        app = modules.inventory.App('demo')
        dependency = modules.inventory.App('git')
        api.add_app(dependency)
        api.add_app(app)

        app.add_dependency('git')
        app.add_dependency('git')

        assert app.dependencies == ['git']

        try:
            app.add_dependency('missing')
        except ValueError as exc:
            assert str(exc) == "[-] App 'demo' dependency 'missing' is not declared"
        else:
            raise AssertionError('Expected unknown dependency to fail')

    def test_add_dependency_requires_inventory_owner(self, modules):
        app = modules.inventory.App('demo')

        try:
            app.add_dependency('git')
        except RuntimeError as exc:
            assert str(exc) == "[-] Cannot validate dependency 'git' without an inventory"
        else:
            raise AssertionError('Expected missing inventory owner to fail')

    def test_rm_dependency_removes_and_ignores_missing_values(self, modules):
        app = modules.inventory.App('demo', dependencies=['git', 'curl'])

        app.rm_dependency('git')
        app.rm_dependency('missing')

        assert app.dependencies == ['curl']
