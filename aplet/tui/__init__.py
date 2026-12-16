"""Aplet's terminal user interface (TUI), opened by ``aplet`` without a command.

The TUI shows the combined catalog as a tree of categories or a flat list,
with fuzzy search, filters, and the details of each app, and runs installs,
uninstalls, and version switches through the same pipeline as the CLI
(:func:`aplet.runs.execute`). Importing this package imports Textual; the CLI
imports it only when the TUI opens.
"""

from ..inventory import AppInventory


def run_tui(inventory: AppInventory, *, verbose: int = 0, quiet: bool = False) -> int:
    """Open the TUI on ``inventory`` and return the exit status once the user quits.

    Args:
        inventory: The loaded catalog.
        verbose: ``-v`` count: run output also shows read-only checks.
        quiet: ``-q``: run output shows only progress and the summary.

    Returns:
        ``0`` after a normal exit.
    """
    from .app import AppletApp

    app = AppletApp(inventory, verbose=verbose, quiet=quiet)
    app.run()
    return app.return_code or 0


__all__ = ['run_tui']
