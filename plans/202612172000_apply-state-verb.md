# The `apply_state` verb, and the state on the servers

**Status:** In progress

Implements the settled behavior in `specs/state.md` ("`apply_state`", "Verbs"), `specs/naoqi-websocket-server.md` (`ReadState`, `ApplyState`) and `specs/naoqi-mcp-server.md` (`read_state`, `apply_state`): a public verb applying a `state` block's fields at any moment of a session, and the two servers reading and changing the robot's state through it. It leaves out the control panel, which keeps its single-field controls.

## Scope

- `src/naoqi_bridge/config.py`: `StateChange`, the fields of the `state` block with their validation and loaders; `StateSettings` a `StateChange` with the two restore switches.
- `src/naoqi_bridge/state.py`: `StateTarget.from_settings` taking a `StateChange`; `apply_state` reporting the fields that failed as well as those set.
- `src/naoqi_bridge/bridge.py`: `NaoqiBridge.apply_state(change)`: its checks, the change applied, the failures raised, the restore target updated.
- `src/naoqi_bridge/__init__.py`: `StateChange` exported.
- `src/naoqi_bridge/naoqi_websocket_server.py`: `ReadState` and `ApplyState`, camelCase both ways, `commandData` checked as the config is.
- `src/naoqi_bridge/naoqi_mcp_server.py`: the `read_state` and `apply_state` tools.
- `tests/test_state.py`, `tests/test_config.py`, `tests/test_naoqi_websocket_server.py`, `tests/test_naoqi_mcp_server.py`: functional tests for the above.
- `tests-e2e/test_live_state.py`: `apply_state` on each sim.
- `docs/reference/api.md`, `docs/servers/websocket-server.md`, `docs/servers/mcp-server.md`, `README.md`, `docs/features.md`: the verb, the commands, the tools.
- `specs/state.md`, `specs/bridge.md`, `specs/config.md`, the two server specs: `Updated`, then `Implemented`; the indexes.

## Steps

1. **`StateChange`.** Move the nine fields, `__post_init__` and their readers to `StateChange(JsonConfig)`; `StateSettings(StateChange)` adds `restore_after_behaviors` and `restore_at_stop` and parses the base's readers plus the two switches.
2. **`apply_state` reports failures.** The module function returns an `Applied(changed, failed)`: the fields set, and each field that failed with its exception. The bridge's private `_apply_state` returns it too.
3. **The verb.** `apply_state(change)`: `NotRunningError`; `NotSupportedError` for a posture the robot doesn't name or awareness it lacks; `BusyError` when an exclusive item plays and the change sets a field whose verb is refused then; inside `_changing()`, `MotorsOffError` when it sets a posture or turns breathing on with the motors off and no `awake: true`, `BusyError` again; then `_apply_state` (owned past a cancel), the restore target updated from a state read for the fields named; `CommandFailedError` naming the failed fields, the first chained. An empty change returns at once.
4. **WebSocket.** `ReadState` returns `read_state()` in camelCase. `ApplyState` translates camelCase keys block by block (an unknown key an error naming its camelCase path), builds `StateChange.from_dict`, a `ConfigError` turned into a `commandData.<camelCase key>` error, then calls the verb.
5. **MCP.** `read_state()` returns the state as JSON; `apply_state(state: dict)` builds the change and reports a status string; its docstring lists the fields and values.
6. **Docs, live test, statuses.**

## Verification

Fast tier, on the fake: the change applied in order and only where it differs; each refusal with nothing sent (the fake's `commands`); a failing field reported while the others are set; the change kept by a restore after a behavior and undone at `stop()`; the WebSocket commands' payloads and errors; the MCP tools' results. Live tier: `apply_state` on each sim. Then `uv run ruff check .`, `uv run ruff format .`, `uv run pyright`, `uv run pytest`.
