Python API
==========

Most users should use the ``aplet`` CLI. The Python API is intentionally small
and centered on loading and working with inventory data.

Public Package API
------------------

.. automodule:: aplet
   :members: load_inventory

Inventory Objects
-----------------

.. autoclass:: aplet.App

.. autoclass:: aplet.AppInventory

.. autoclass:: aplet.InventoryLayer

.. autofunction:: aplet.is_inventory_file

Runner Objects
--------------

.. autoclass:: aplet.Action

.. autoclass:: aplet.Script

.. autoclass:: aplet.Probe

Run Results
-----------

``AppInventory.install`` and ``AppInventory.uninstall`` return a
:class:`aplet.outcomes.RunResult`.

.. autoclass:: aplet.outcomes.RunResult
   :members: status, exit_code, get, to_dict

.. autoclass:: aplet.outcomes.AppResult
   :members: to_dict

.. autoclass:: aplet.outcomes.Outcome

Run Events
----------

.. automodule:: aplet.session
   :members: Run, Sink, current, emit, read_only
