# JSON Output

Commands that accept `--json` print exactly one JSON document on standard output and nothing else, so scripts and agents can read the result without parsing terminal text. Prompts, warnings, and errors go to standard error. Today `install`, `uninstall`, `inventory list`, `inventory search`, `inventory show`, and `info` accept it.

## Envelope

Every document has the same envelope:

```json
{
  "schema_version": 2,
  "command": "install",
  "status": "failed",
  "log": "/home/me/.local/state/aplet/log/sessions/2026-12-09T10-22-31_install.log",
  "result": {}
}
```

| Field | Meaning |
|---|---|
| `schema_version` | Version of the JSON format, shared by every command. |
| `command` | Command that produced the document. |
| `status` | `completed`, `failed`, or `cancelled`; it matches the exit status (0, 1, 130). |
| `log` | The run's [session log](cli.md#session-logs), or `null` for commands without one. |
| `result` | The command's own data, described below. |

New fields can appear without notice and keep the same `schema_version`. Renaming or removing a field, or changing its meaning, increases `schema_version` for every command.

## Install and uninstall

A run with `--json` never asks: it needs `--yes`. Without it, nothing changes, `status` is `failed`, and `result.reason` says that `--yes` is required.

```bash
aplet install --yes --json nodejs httpie
```

```json
{
  "schema_version": 2,
  "command": "install",
  "status": "failed",
  "log": "/home/me/.local/state/aplet/log/sessions/2026-12-09T10-22-31_install.log",
  "result": {
    "apps": [
      {"name": "nodejs", "outcome": "success", "reason": null, "role": "requested", "method": "pacman",
       "version": {"name": "latest", "value": null}, "commands": ["node", "npm", "npx"]},
      {"name": "pipx", "outcome": "failed", "reason": "installer 'macos_linux' failed at step 1/1 (cmd): $ pip install --user pipx exited with status 1: error: externally-managed-environment",
       "role": "bootstrap", "method": "macos_linux", "version": {"name": "latest", "value": null}},
      {"name": "httpie", "outcome": "not run", "reason": "the 'pipx' manager could not be installed",
       "role": "requested", "method": "pipx", "version": {"name": "latest", "value": null}}
    ]
  }
}
```

`result.apps` has one entry per app the run considered: first the targets decided while planning, then the planned apps in plan order.

| Field | Meaning |
|---|---|
| `name` | App name, or the target as typed when no inventory defines it. |
| `outcome` | `success`, `incomplete`, `failed`, `skipped`, or `not run` (see [Results and exit status](cli.md#results-and-exit-status)). |
| `reason` | One-line explanation without the app name, such as `already installed via 'pacman'` or `needs 'pipx', which failed`; `null` for `success`. |
| `role` | `requested`, `dependency`, `bootstrap` (provider of a missing package manager), or `dependent` (uninstalled before the provider of its package manager). |
| `method` | Manager or custom installer chosen, or `null`. |
| `version` | `{"name": ..., "value": ...}` of the version installed or planned, or `null`. |
| `commands` | For `success` and `incomplete`: the executables the app provides (see [`commands`](inventory.md#app-fields)). |

`result.reason` appears when the whole run failed before any app ran.

## Inventory

`aplet inv list --json` and `aplet inv search --json` put the selected apps in `result.apps`, with `log` set to `null`. See [Listing Apps](cli.md#listing-apps). Hidden apps are left out, and `aplet inv list --hidden --json` holds only them. Each app has `hidden`: the pattern that hides it, or `null`. With `-V`, `--installed-versions`, each app also has `installed_versions`, a list of `{"source", "package", "version", "active"}` objects; see [Installed versions](cli.md#installed-versions).

`aplet inv show --json NAME ...` puts the named apps in `result.apps`, each with its install `record` (or `null`) and its `installed_versions`, the named orphaned apps in `result.orphans`, and the unknown names with their suggestions in `result.missing`. `status` is `failed` when a name is unknown.

```json
{
  "schema_version": 2,
  "command": "inventory show",
  "status": "failed",
  "log": null,
  "result": {
    "apps": [
      {"name": "nodejs", "installed": true, "managed": true, "method": "gitnest", "…": "…",
       "record": {"source": "builtin", "method": "gitnest", "package": null, "venv": null,
                  "version": "20", "version_value": "v20.18.1"}}
    ],
    "orphans": [],
    "missing": [{"name": "vi", "suggestions": ["neovim", "vim"]}]
  }
}
```

See [Showing Apps](cli.md#showing-apps).

## Info

`aplet info --json` puts the report sections `system`, `platform`, `package_managers`, and `aplet` in `result`, with `log` set to `null`. `result.aplet.installation` is `standalone` or `python`, `result.aplet.executable` is the standalone executable's location or `null`, and `result.system.python.bundled` tells whether the standalone executable's own Python runs Aplet. See [Info](cli.md#info).

## Doctor

`aplet doctor --json` sets `log` to `null` and `status` to `failed` when the run exits with status 1 (an error, or a warning with `--strict`), and `completed` otherwise. `result` holds:

- `findings`: one entry per finding, in the order of the text report (groups `config`, `inventories`, `state`, `managers`; errors first within a group), with `group`, `severity` (`error` or `warning`), `subject`, `message`, `hint`, and `locations`: the places in files the finding refers to, as `file:line` (home directory shown as `~`), empty when it has none. Findings about app entries carry the line where each entry starts; an app defined twice in one file has one location per definition.
- `skipped`: the groups that did not run, each with `group` and `reason`. With an invalid config file, these are `inventories` and `state`.
- `managers`: the available package managers in preference order, with `name`, `version` (`null` when unknown), and `default`. Empty with `--inventory`.
- `summary`: the `errors` and `warnings` counts.

```json
{
  "schema_version": 2,
  "command": "doctor",
  "status": "failed",
  "log": null,
  "result": {
    "findings": [
      {
        "group": "inventories",
        "severity": "error",
        "subject": "alice",
        "message": "file not found: '~/shared/alice.yml'",
        "hint": "Restore the file, or unregister the source with 'aplet inv source rm alice'",
        "locations": []
      },
      {
        "group": "inventories",
        "severity": "error",
        "subject": "docker",
        "message": "invalid entry in 'bob': defined twice in the same file",
        "hint": "Fix the entry in '~/shared/bob.yml', or leave it out with an 'exclude' pattern for 'bob' in 'aplet conf'",
        "locations": ["~/shared/bob.yml:12", "~/shared/bob.yml:88"]
      }
    ],
    "skipped": [],
    "managers": [{"name": "pacman", "version": "7.1.0", "default": true}],
    "summary": {"errors": 2, "warnings": 0}
  }
}
```

See [Doctor](cli.md#doctor).
