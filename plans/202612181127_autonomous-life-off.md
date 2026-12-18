# Autonomous Life off while the bridge runs

**Status:** Done

Implements the settled behavior in `specs/state.md` ("Autonomous Life"), with its consequences in `specs/bridge.md`, `specs/config.md` and `specs/control_panel.md`. `start()` disables Autonomous Life and `stop()` gives it back. The `state` block and the control panel lose the field, and `set_autonomous_life` goes away. The robot seam keeps `set_autonomous_life`, which the bridge alone now calls. Leaves out running activities inside Autonomous Life (open question 5 of `specs/state.md`).

## Scope

- `src/naoqi_bridge/config.py`: `autonomous_life` removed from `StateSettings` and its reader; `AutonomousLifeState` and `AUTONOMOUS_LIFE_STATES` removed.
- `src/naoqi_bridge/state.py`: `StateTarget.from_settings` without the field; `StateTarget` keeps `autonomous_life` for the targets the bridge builds itself (the state found, the state before a behavior, the start target).
- `src/naoqi_bridge/bridge.py`: `_start_state` targets Autonomous Life `disabled` ahead of the block; `set_autonomous_life` removed.
- `src/naoqi_bridge/__init__.py`: `AutonomousLifeState` no longer exported.
- `src/naoqi_bridge/setup.py`: the `state` block's description without the field.
- `examples/configs/full.json`: the field removed.
- `examples/control_panel/app.py`, `examples/control_panel/controller.py`: the Autonomous Life dropdown and its controller method removed; the state table still shows it.
- `tests/test_state.py`, `tests/test_config.py`, `tests/test_control_panel.py`, `tests/test_awareness.py`: the removed verb's tests replaced by tests of the new rule.
- `tests-e2e/test_live_state.py`: Autonomous Life set to `solitary` through the raw robot, disabled by `start()`, given back by `stop()`.
- `docs/reference/api.md`, `docs/reference/configuration.md`, `docs/features.md`, `docs/guides/control-panel.md`, `README.md`: the rule, and no Autonomous Life setting.
- Specs and indexes: `Updated`, then `Implemented`.

## Steps

1. **Config.** Drop the field, its reader and the two names; `autonomous_life` becomes an unknown key, a `ConfigError`.
2. **State.** `from_settings` stops copying the field.
3. **Start.** `_start_state` builds the block's target and sets `autonomous_life="disabled"` on it, so `apply_state` disables Autonomous Life first and only when it reads otherwise. The restore at stop and after behaviors are unchanged: the state they put back holds Autonomous Life as read.
4. **Verbs.** Remove `set_autonomous_life`.
5. **Setup, control panel.** The block's description; the panel's dropdown and controller method.
6. **Tests.** Disabled at start when found otherwise, before `awake: true`; untouched when found disabled (no `set_autonomous_life` recorded); given back at stop; left disabled with `restore_at_stop: false`; disabled again after a behavior turned it on; refused in the block; a failing `setState` logged while `start()` goes on.
7. **Docs, live test, statuses.**

## Verification

`uv run ruff check .`, `uv run ruff format .`, `uv run pyright`, `uv run pytest`; the live state test on the 2.1, 2.5 and 2.8 sims (`uv run pytest tests-e2e/test_live_state.py`). Then this plan `Done`, and the four specs `Implemented`, here and in the indexes.
