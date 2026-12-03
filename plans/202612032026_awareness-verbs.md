# Awareness: start and stop it, engage a person, report its state

**Status:** In progress

Implements [perception.md](../specs/perception.md) ("Basic awareness"): `start_awareness(*, engagement_mode, tracking_mode, person_id)` and `stop_awareness()` replace `set_basic_awareness_state` and `engage_person`, and `AwarenessReport` reports whether awareness runs, its modes, whom the bridge asked for and whom it follows. The WebSocket server's `SetBasicAwarenessState` becomes `StartAwareness` / `StopAwareness` (protocol 3). It deliberately leaves out awareness's stimuli (`StimulusDetected`) and following a change made outside the bridge (perception.md open question 7), and an MCP tool.

## Scope

- `src/naoqi_bridge/robot.py` — `EngagementMode`, `TrackingMode` and their tuples, `AwarenessRead`; `start_awareness`, `stop_awareness`, `read_awareness` replace `set_basic_awareness`
- `src/naoqi_bridge/real_robot.py`, `src/naoqi_bridge/fake_robot.py` — the three calls; the fake's `awareness` state, `engage_person` needing it running
- `src/naoqi_bridge/perception.py` — `AwarenessReport`'s fields, `refresh_awareness` (a read published with the person engaged), the read at `start()`
- `src/naoqi_bridge/bridge.py`, `src/naoqi_bridge/__init__.py` — the two verbs under one lock, the modes checked, back to automatic by a restart; the exports
- `src/naoqi_bridge/naoqi_websocket_server.py` — `StartAwareness`, `StopAwareness`, `PROTOCOL_VERSION = 3`
- `tests/test_perception.py`, `tests/test_real_robot.py`, `tests/test_naoqi_websocket_server.py`, `tests-e2e/test_live_perception.py`, `tests-e2e/test_live_verbs.py`
- `specs/perception.md`, `specs/bridge.md`, `specs/robot.md`, `specs/naoqi-websocket-server.md`, `docs/reference/api.md`, `docs/servers/websocket-server.md`

## Steps

1. The seam: the modes, `AwarenessRead`, the three calls on both robots.
2. `refresh_awareness(engaged)`: read awareness, publish running and the modes with the person engaged (none when stopped), keep the person followed while it runs; read once at `start()`.
3. `start_awareness`: modes checked, and with people perception on the person too (`ValueError`); a restart when going back to automatic from an engaged person; start; engage `person_id`, NAOqi's `False` logged and not raised (it engages all the same, measured on both sims with NAOqi's log showing no reason); refresh. `stop_awareness`: stop, refresh. One lock for both.
4. The WebSocket commands and the protocol version.
5. Fast tests on the fake and the stub; live tests: the modes read back, awareness choosing a face, and engaging the other of two faces.

## Verification

- `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`: pass (357 tests).
- The live tier on the 2.1 and 2.8 sims (CI's `e2e-sim`), the awareness tests included. Pending.
- Then this plan `Done` and perception.md `Implemented`.
