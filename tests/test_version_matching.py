"""Matching a detected version with the expected one: packaging revisions and :func:`aplet.versions.versions_match`."""

import pytest


class TestStripRevision:
    @pytest.mark.parametrize(('manager', 'version', 'expected'), [
        ('apt', '2.47.1-1ubuntu2', '2.47.1'),
        ('apt', '1.2.3+dfsg-1', '1.2.3+dfsg'),
        ('apt', '2.47.1', '2.47.1'),
        ('dnf', '2.47.1-1.fc41', '2.47.1'),
        ('yum', '2.47.1-1.el9', '2.47.1'),
        ('zypper', '2.47.1-150600.3.6.1', '2.47.1'),
        ('pacman', '2.47.1-2', '2.47.1'),
        ('yay', '1.3.0.r12.gabcdef-1', '1.3.0.r12.gabcdef'),
        ('apk', '2.47.1-r0', '2.47.1'),
        ('apk', '1.3.0-rc1', '1.3.0-rc1'),
        ('brew', '2.47.1_1', '2.47.1'),
        ('brew', '2.47.1', '2.47.1'),
        ('pipx', '3.2.4-1', '3.2.4-1'),
        ('gitnest', 'v20.18.1', 'v20.18.1'),
    ])
    def test_revision(self, modules, manager, version, expected):
        assert modules.managers.MANAGERS[manager].strip_revision(version) == expected


class TestVersionsMatch:
    @pytest.mark.parametrize(('expected', 'detected', 'manager'), [
        ('3.2.3', '3.2.3', None),
        ('20', 'v20.18.1', None),
        ('v20.18.1', '20.18.1', None),
        ('2.47.1', '1:2.47.1-1ubuntu2', 'apt'),
        ('1:2.47.1-1ubuntu2', '2.47.1', 'apt'),
        ('2.47.1', '2.47.1-1.fc41', 'dnf'),
        ('2.47.1', '1:2.47.1-2', 'pacman'),
        ('2.47.1', '2.47.1-r0', 'apk'),
        ('2.47.1', '2.47.1_1', 'brew'),
        ('lts', 'LTS-iron', None),
        ('3.2', '3.2.0', None),
    ])
    def test_match(self, modules, expected, detected, manager):
        assert modules.versions.versions_match(expected, detected, manager=manager) is True

    @pytest.mark.parametrize(('expected', 'detected', 'manager'), [
        ('3.2.3', '3.2.4', None),
        ('v20.18.1', 'v22.11.0', 'gitnest'),
        ('20', 'v22.11.0', 'gitnest'),
        ('1.2.4-1', '1.5.0', 'apt'),
        ('2.47.1', '1:2.48.0-1', 'apt'),
    ])
    def test_different(self, modules, expected, detected, manager):
        assert modules.versions.versions_match(expected, detected, manager=manager) is False

    @pytest.mark.parametrize(('expected', 'detected'), [
        ('1.3.0-rc1', '1.3.0'),
        ('lts', '20.18.1'),
        ('3.2.3', 'unknown'),
        (None, '3.2.3'),
        ('3.2.3', None),
        ('', '3.2.3'),
    ])
    def test_cannot_tell(self, modules, expected, detected):
        assert modules.versions.versions_match(expected, detected) is None

    def test_manager_class(self, modules):
        assert modules.versions.versions_match('2.47.1', '1:2.47.1-1ubuntu2', manager=modules.managers.Apt) is True
