"""Public Python API for Aplet.

Most users interact with Aplet through the ``aplet`` command. The names
exported here are the supported library entry points for loading and working
with inventory data from Python.
"""

from .inventory import App, AppInventory, InventoryLayer, check_inventory_text, is_inventory_file
from .runners import Action, Probe, Script


__all__ = [
    'Action',
    'App',
    'AppInventory',
    'InventoryLayer',
    'Probe',
    'Script',
    'check_inventory_text',
    'is_inventory_file',
    'load_inventory',
]


def load_inventory(path=None) -> AppInventory:
    """Load the Aplet catalog.

    Args:
        path: Optional path to an inventory YAML file to load as the only
            layer. When omitted, Aplet combines the registered inventory
            sources and the user inventory.

    Returns:
        A loaded :class:`aplet.inventory.AppInventory` instance.
    """
    return AppInventory().load(path)
