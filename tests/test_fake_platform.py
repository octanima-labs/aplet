"""The ``fake_platform`` test fixture: every platform signal Aplet reads follows the pinned platform."""

import ast
import importlib
import os
import platform
from pathlib import Path

import pytest

from tests.conftest import PLATFORM_MODULES, REGULAR_USER_EUID


PLATFORM_ATTRIBUTES = {'name', 'geteuid', 'killpg'}


def modules_reading_platform_attributes(package: Path) -> set[str]:
    """Return the dotted names (relative to ``aplet``) of modules that read ``os.name``, ``os.geteuid``, or ``os.killpg``."""
    found = set()
    for path in package.rglob('*.py'):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and node.attr in PLATFORM_ATTRIBUTES
                and isinstance(node.value, ast.Name)
                and node.value.id == 'os'
            ):
                found.add('.'.join(path.relative_to(package).with_suffix('').parts))
                break
    return found


def test_every_module_reading_platform_attributes_is_pinned(modules):
    package = modules.repo_root.joinpath('aplet')

    assert modules_reading_platform_attributes(package) <= set(PLATFORM_MODULES)


@pytest.mark.parametrize('system, name', [('Linux', 'posix'), ('Darwin', 'posix'), ('Windows', 'nt')])
def test_pin_sets_system_and_os_name(modules, fake_platform, system, name):
    fake_platform(system)

    assert platform.system() == system
    for module_name in PLATFORM_MODULES:
        assert importlib.import_module(f'aplet.{module_name}').os.name == name
    assert os.name in {'posix', 'nt'}  # the global module is left alone


def test_posix_pin_has_a_regular_user_by_default(modules, fake_platform):
    fake_platform('Linux')

    assert modules.managers.os.geteuid() == REGULAR_USER_EUID
    assert hasattr(modules.utils.os, 'killpg')


def test_posix_pin_takes_an_effective_user(modules, fake_platform):
    fake_platform('Linux', euid=0)

    assert modules.managers.os.geteuid() == 0


def test_windows_pin_has_no_user_id_or_process_groups(modules, fake_platform):
    fake_platform('Windows')

    assert not hasattr(modules.managers.os, 'geteuid')
    assert not hasattr(modules.utils.os, 'killpg')


def test_windows_pin_refuses_an_effective_user(modules, fake_platform):
    with pytest.raises(ValueError):
        fake_platform('Windows', euid=0)
