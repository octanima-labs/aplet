"""The versions an installed app can switch to, as the TUI's version picker lists them.

Values and directions are computed without running version resolvers, so the
picker opens instantly and offline: a version whose value comes from a
resolver is marked ``resolved_later`` and its direction is left to the plan.
"""

from dataclasses import dataclass

from .. import versions as vs


#: A version name no inventory declares, to ask whether a manager accepts any version.
_UNDECLARED = '0.0.0-any'


@dataclass(frozen=True)
class VersionChoice:
    """One version the picker offers.

    Attributes:
        name: Version name (``latest`` or a declared name).
        method: Method Aplet would install it with.
        value: Value that method receives, when known without resolving;
            ``None`` when it receives none or it is resolved later.
        resolved_later: The value comes from a resolver at install time.
        direction: :data:`aplet.versions.EQUAL`, ``UPGRADE``, ``DOWNGRADE``,
            or ``UNKNOWN`` compared with the installed version; ``None`` when
            the value is resolved later.
        installed: The recorded installed version has this name.
        default: The app's default version.
        pinned: The version ``VERSIONS`` pins.
    """

    name: str
    method: str
    value: str | None
    resolved_later: bool
    direction: str | None
    installed: bool
    default: bool
    pinned: bool


def install_methods(inventory, app) -> list[str]:
    """Return the methods usable on this host to install ``app``, in preference order."""
    _choice, methods, _unavailable, _bootstrap = inventory.method_overview(app, False)
    return list(methods)


def accepts_any_version(inventory, app, methods: list[str] | None = None) -> bool:
    """Return whether a usable method of ``app`` installs any version it is given (a typed version)."""
    if methods is None:
        methods = install_methods(inventory, app)
    return any(
        method in app.managers and inventory.method_version_skip_reason(app, method, _UNDECLARED) is None
        for method in methods
    )


def version_choices(inventory, app, *, pin: str | None = None) -> list[VersionChoice]:
    """Return ``latest`` and the declared versions that a usable method can install, with their direction.

    Args:
        inventory: The loaded inventory.
        app: The installed app.
        pin: The version ``VERSIONS`` pins for the app, if any.
    """
    methods = install_methods(inventory, app)
    record = inventory.state.record(app.name)
    recorded_name = record.version if record is not None else None
    recorded_value = record.version_value if record is not None else None
    choices: list[VersionChoice] = []
    for name in app.declared_version_names():
        method = next((m for m in methods if inventory.method_version_skip_reason(app, m, name) is None), None)
        if method is None:
            continue
        resolved_later = False
        if method in app.managers:
            value = inventory.version_value_for(app, method, name)
        else:
            spec = app.versions.get(name)
            value = spec.value if spec is not None else None
            resolved_later = spec is not None and spec.resolver is not None
        direction = None if resolved_later else vs.compare_versions(
            recorded_value, value, recorded_name=recorded_name, requested_name=name,
        )
        choices.append(VersionChoice(
            name=name,
            method=method,
            value=value,
            resolved_later=resolved_later,
            direction=direction,
            installed=recorded_name == name,
            default=name == app.default_version,
            pinned=name == pin,
        ))
    return choices


def can_switch(inventory, app, *, pin: str | None = None) -> bool:
    """Return whether an installed ``app`` can move to another version through its usable methods.

    That is the case when a usable method accepts any version, or when a
    usable method installs a version other than the installed one (the
    recorded version, else the app's default version).
    """
    methods = install_methods(inventory, app)
    if accepts_any_version(inventory, app, methods):
        return True
    record = inventory.state.record(app.name)
    current = (record.version if record is not None else None) or app.default_version
    return any(choice.name != current for choice in version_choices(inventory, app, pin=pin))
