"""Installer tests exercise the shell scripts only, and CI runs them with nothing but pytest installed."""

import pytest


@pytest.fixture(autouse=True)
def restore_aplet_bindings():
    """Skip the Aplet state restore: these tests never import Aplet, whose dependencies may be absent."""
