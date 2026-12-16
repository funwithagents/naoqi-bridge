# Exclusive behaviors

**Status:** Done

Implements `specs/bridge.md` ("Exclusive behaviors") and `specs/config.md` ("The `exclusive` block"): the behaviors a config names, by kind of the catalog or by Naoqi name, play alone, every verb that speaks or moves raising `BusyError` while one plays, and the item itself refused while something else is in flight. Leaves out what the bridge doesn't see: behaviors another client started, and basic awareness already running.

## Scope

- `src/naoqi_bridge/errors.py` — `BusyError(BridgeError)`
- `src/naoqi_bridge/config.py` — `ExclusiveSettings`, `EXCLUSIVE_KINDS`, `ExclusiveKind`, the `exclusive` block on `NaoqiBridgeConfig`, the list readers
- `src/naoqi_bridge/bridge.py` — the speech in flight counted; `_require_free` (no exclusive item playing) and `_require_alone` (nothing in flight for an exclusive start) on the verbs; the unknown ids logged at `start()`
- `src/naoqi_bridge/__init__.py` — `BusyError`, `ExclusiveSettings`, `ExclusiveKind`, `EXCLUSIVE_KINDS` re-exported
- `tests/test_config.py`, `tests/test_bridge.py` — the block's parsing, the busy rule
- `docs/reference/api.md`, `docs/reference/configuration.md`, `README.md` — the error, the block

## Steps

1. `BusyError` in `errors.py`, re-exported.
2. `ExclusiveSettings` (`kinds`, `behaviors`: Naoqi names of behaviors or packages, tuples, empty by default) with its `parse`; `kinds` checked against `EXCLUSIVE_KINDS`; the block on `NaoqiBridgeConfig`.
3. In the bridge: `ExclusiveSettings.covers(kind, behavior_name)` (the kind, the behavior's name or its package's); `is_exclusive(kind, id)`, public, from the catalog; `_exclusive_playing()` naming the item or behavior playing; `_in_flight()` naming the speech, the posture move or the behavior in flight; `_require_free(verb)` and `_require_alone(verb, kind, id, behavior_name)` raising `BusyError`.
4. The checks on each verb, in the spec's order: `say` (and its speech counted while it spans), `wake_up`, `rest`, the postures (again after the motors check, before the move starts), `change_eyes_color`, `start_awareness`, `set_breathing_enabled(True)`, `run_behavior` (whose behavior may itself be named), and `_play` (both checks before the motors check and again right before tracking).
5. At `start()`, once the packages are read, a warning naming the `behaviors` that match no behavior and no package installed.
6. Tests, docs.

## Verification

- `tests/test_config.py`: the block's defaults, a full block, an unknown kind, a list that isn't a list of strings, an empty name, an unknown key; a package covering its behaviors.
- `tests/test_bridge.py`: with nothing exclusive, speech and a dance run together as before; an exclusive app refuses `say`, a posture, the eyes, another behavior, `rest`, and allows the stop verbs and the perception switches; an exclusive app is refused while a `say`, a posture move or a dance is in flight; a behavior named makes only that dance exclusive; a package named covers its behaviors, through a catalog verb and `run_behavior`; `is_exclusive` for each kind, a reaction type only when every behavior of it is named; two exclusive starts in the same instant, only one plays; once the app ends or is stopped, verbs work again; a name not installed is logged at `start()`.
- `uv run ruff check .`, `uv run ruff format .`, `uv run pyright`, `uv run pytest`.
