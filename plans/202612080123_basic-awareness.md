# Basic awareness: start and stop it, engage a person, report what it follows

**Status:** Done

Implements [awareness.md](../specs/awareness.md): `bridge.awareness` (`AwarenessReport`: whether awareness runs, its modes, the person engaged and the person followed), fed by NAOqi's `ALBasicAwareness`; `start_awareness(*, engagement_mode, tracking_mode, person_id)` and `stop_awareness()`; the engagement ending when the person engaged leaves or awareness moves on; the top-level `awareness` config block; `stop()` stopping awareness the session started; the code in its own `awareness.py`. The WebSocket server's `StartAwareness` / `StopAwareness` (protocol 3). Perception, built alongside, has its own plan ([202612080122_perception-from-naoqi.md](202612080122_perception-from-naoqi.md)). It deliberately leaves out awareness's stimuli, following a change made outside the bridge, restoring the modes of awareness the session found running, re-engaging a person's new id and an MCP tool (awareness.md open questions).

## Scope

- `src/naoqi_bridge/awareness.py` — `AwarenessReport`, `Awareness` (the observable, `start` / `stop`, `refresh` after each verb, `people_left`, the `HumanTracked` callback and whether the person engaged has been followed)
- `src/naoqi_bridge/perception.py` — who left (`"left"`, `"reset"`) told to `Awareness.people_left`
- `src/naoqi_bridge/config.py` — `EngagementMode`, `TrackingMode` and their tuples, `AwarenessSettings`, `NaoqiBridgeConfig.awareness`
- `src/naoqi_bridge/robot.py` — `AwarenessRead`, the awareness keys; `start_awareness`, `stop_awareness`, `read_awareness`, `engage_person`, `subscribe_awareness`
- `src/naoqi_bridge/real_robot.py`, `src/naoqi_bridge/fake_robot.py` — the calls; the fake's `awareness` state, `awareness_event`, `engage_person` needing it running
- `src/naoqi_bridge/bridge.py`, `src/naoqi_bridge/__init__.py` — `Awareness` started before perception and stopped after it; the config's start; the two verbs under one lock (modes and person checked, back to automatic by a restart); `_awareness_owned`; the exports
- `src/naoqi_bridge/naoqi_websocket_server.py` — `StartAwareness`, `StopAwareness`, `PROTOCOL_VERSION = 3`
- `tests/test_awareness.py`, `tests/test_real_robot.py`, `tests/test_config.py`, `tests/test_naoqi_websocket_server.py`, `tests-e2e/test_live_perception.py`, `tests-e2e/test_live_verbs.py`
- `specs/awareness.md`, `specs/perception.md`, `specs/config.md`, `specs/bridge.md`, `specs/robot.md`, `specs/naoqi-websocket-server.md`, `specs/_index.md`, `specs/_overview.md`, `AGENTS.md`, `docs/reference/api.md`, `docs/reference/configuration.md`, `docs/servers/websocket-server.md`

## Steps

1. The seam: the modes, `AwarenessRead`, the calls on both robots.
2. `Awareness`: subscribed at `start()` and read once; `refresh(engaged)` reads awareness and publishes running and the modes with the person engaged (none when stopped).
3. `start_awareness`: modes checked, and with people perception on the person too (`ValueError`); a restart when going back to automatic from an engaged person; start; engage `person_id`, NAOqi's `False` logged and not raised (the sims answer it and engage all the same; a Nao answers `True`); refresh. `stop_awareness`: stop, refresh. One lock for both.
4. The engagement's end: a departure (`"left"`, `"reset"`) of the person engaged, or `HumanTracked` naming someone else once they were followed; `"stopped"` departures keep it.
5. The `awareness` block, started after perception's modules (a failure logged); the session owns awareness it found stopped, and `stop()` stops it before perception's teardown.
6. The WebSocket commands and the protocol version.
7. The fast tests, the live tests, the specs and the docs; the code moved from `perception.py` into `awareness.py` once the spec had its own file.

## Verification

- `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`: pass (367 tests).
- The live tier on the 2.1 and 2.8 sims (CI's `e2e-sim`): 29 passed, 9 skipped on each, the awareness tests included (the modes read back, awareness choosing a face, engaging the other of two faces).
- On a Nao (NAOqi 2.1.4.13), in a guided session with a person (awake, awareness running, a person leaving and coming back, then engaged in `FullyEngaged`): the head turned toward them; `engagePerson` answered `True`; a person moving came back under a new id within 3 s, which left the engaged id stale before the engagement's end was built.
