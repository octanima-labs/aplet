"""Results of install and uninstall runs: one outcome per app, one status per run."""

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path


class Outcome(StrEnum):
    """How an app ended in a run.

    - ``success``: installed (or removed), post-install scripts included.
    - ``incomplete``: installed and recorded, but a post-install script failed.
    - ``failed``: the app could not be installed or removed.
    - ``skipped``: Aplet chose not to act on it, for a stated reason.
    - ``not run``: planned, but it did not start.
    """

    SUCCESS = 'success'
    INCOMPLETE = 'incomplete'
    FAILED = 'failed'
    SKIPPED = 'skipped'
    NOT_RUN = 'not run'


REQUESTED = 'requested'
DEPENDENCY = 'dependency'
BOOTSTRAP = 'bootstrap'
DEPENDENT = 'dependent'

COMPLETED = 'completed'
FAILED = 'failed'
CANCELLED = 'cancelled'

EXIT_CODES = {COMPLETED: 0, FAILED: 1, CANCELLED: 130}


@dataclass
class AppResult:
    """The result of one app in a run.

    Attributes:
        name: App name, or the target as typed when it names no app.
        outcome: How the app ended.
        reason: One-line explanation; ``None`` for ``success``.
        role: ``requested``, ``dependency``, ``bootstrap``, or ``dependent``.
        method: Manager or custom installer used or chosen, when any.
        version_name: Version name installed or planned, when known.
        version_value: Value the method received, when known.
        commands: Executables the app provides, for ``success`` and
            ``incomplete`` installs.
    """

    name: str
    outcome: Outcome
    reason: str | None = None
    role: str = REQUESTED
    method: str | None = None
    version_name: str | None = None
    version_value: str | None = None
    commands: list[str] | None = None

    def to_dict(self) -> dict:
        """Return the JSON form of the result (see the JSON output reference)."""
        version = None
        if self.version_name is not None:
            version = {'name': self.version_name, 'value': self.version_value}
        data = {
            'name': self.name,
            'outcome': str(self.outcome),
            'reason': self.reason,
            'role': self.role,
            'method': self.method,
            'version': version,
        }
        if self.outcome in (Outcome.SUCCESS, Outcome.INCOMPLETE):
            data['commands'] = list(self.commands or [self.name])
        return data


@dataclass
class RunResult:
    """The result of an install or uninstall run.

    Attributes:
        command: ``install`` or ``uninstall``.
        apps: Results in the order the run considered the apps.
        cancelled: The user declined the plan or interrupted the run.
        failure: Run-level reason that made the run fail before any app ran,
            such as a confirmation that needs ``--yes``.
        log_path: Session log of the run, when one was written.
    """

    command: str
    apps: list[AppResult] = field(default_factory=list)
    cancelled: bool = False
    failure: str | None = None
    log_path: Path | None = None

    @property
    def status(self) -> str:
        """``cancelled`` when declined or interrupted, ``completed`` when every app
        succeeded or was skipped, ``failed`` otherwise."""
        if self.cancelled:
            return CANCELLED
        if self.failure is not None:
            return FAILED
        if all(app.outcome in (Outcome.SUCCESS, Outcome.SKIPPED) for app in self.apps):
            return COMPLETED
        return FAILED

    @property
    def exit_code(self) -> int:
        """Exit status for the command: 0 completed, 1 failed, 130 cancelled."""
        return EXIT_CODES[self.status]

    def get(self, name: str) -> AppResult | None:
        """Return the result for app ``name``, or ``None``."""
        return next((app for app in self.apps if app.name == name), None)

    def to_dict(self) -> dict:
        """Return the ``result`` part of the JSON envelope."""
        data: dict = {'apps': [app.to_dict() for app in self.apps]}
        if self.failure is not None:
            data['reason'] = self.failure
        return data
