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

.. autofunction:: aplet.check_inventory_text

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

Doctor Checks
-------------

``aplet doctor`` runs the checks registered in :mod:`aplet.doctor`. Other
modules can add their own with :func:`aplet.doctor.register`.

.. automodule:: aplet.doctor
   :members: run, register, GROUPS

.. autoclass:: aplet.doctor.Finding
   :members: to_dict

.. autoclass:: aplet.doctor.DoctorContext
   :members: managers

.. autoclass:: aplet.doctor.Report
   :members: errors, warnings, failed, status, exit_code, to_dict

Run Events
----------

.. automodule:: aplet.session
   :members: Run, Sink, current, emit, read_only

Shared Runs
-----------

The CLI and the TUI run installs and uninstalls through the same pipeline.

.. automodule:: aplet.runs
   :members: execute

Terminal UI
-----------

.. automodule:: aplet.tui
   :members: run_tui
