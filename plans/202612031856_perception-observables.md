# Perception observables from Naoqi's modules

**Status:** Done

Implements [perception.md](../specs/perception.md): `bridge.faces`, `bridge.people` and `bridge.awareness`, fed by Naoqi's `ALFaceDetection`, `ALPeoplePerception` and `ALBasicAwareness`; the `perception` config block; `set_face_detection`, `set_people_perception`, `engage_person`; the seam's perception slice and the fake's controls; the `face_props` live tests. It deliberately leaves out a client's own perception (identities set by a client, replacing Naoqi's modules), learning faces, Naoqi's other per-person modules and the servers (perception.md open questions 3 to 8).

## Scope

- `src/naoqi_bridge/perception.py` — the reports (`Face`, `FaceReport`, `Person`, `PersonDeparture`, `PeopleReport`, `AwarenessReport`, `PerceptionSource`), `parse_face_detected`, `Perception` (the three observables, NAOqi's callbacks marshalled onto the loop, the coalesced population reads, arrivals and departures by comparing reads)
- `src/naoqi_bridge/robot.py` — `PersonRead`, the perception keys, callbacks and constants, the eight Protocol methods
- `src/naoqi_bridge/real_robot.py` — extractor subscriptions (cleared first, given back at `close()`), the `ALMemory` subscribers, `read_people` in one `getListData`, `engage_person`
- `src/naoqi_bridge/fake_robot.py` — the slice, `FakeFace`, `fake_person`, `emit_faces`, `people`, `people_event`, `awareness_event`
- `src/naoqi_bridge/bridge.py` — the `Perception` in the lifecycle, the three properties, the verbs, `set_basic_awareness_state(False)` clearing the person followed
- `src/naoqi_bridge/config.py`, `src/naoqi_bridge/__init__.py` — `PerceptionSettings`, `PerceptionModuleSettings`, the exports
- `src/naoqi_bridge/testing/capabilities.py`, `src/naoqi_bridge/testing/target.py` — `face_props` (probed, in the `sim` profile), `live_config(perception=…)`
- `tests/test_perception.py`, `tests/test_real_robot.py`, `tests/test_config.py`, `tests/test_testing.py` and the command lists in `tests/test_bridge.py`, `tests/test_naoqi_mcp_server.py`, `tests/test_naoqi_websocket_server.py`
- `tests-e2e/test_live_perception.py` — a face prop seen, arriving and leaving; awareness following it
- `specs/perception.md`, `specs/bridge.md`, `specs/robot.md`, `specs/config.md`, `specs/testing_support.md`, `specs/ci.md`, `specs/_index.md`, `specs/_overview.md`, `AGENTS.md`, `README.md`, `docs/reference/api.md`, `docs/reference/configuration.md`, `docs/guides/testing.md`

## Steps

1. The seam: types, constants, Protocol methods; the real robot over `qi`; the fake.
2. `perception.py`: the parser, then `Perception`: awareness at `start()`, the switches, the callbacks applied on the loop, faces `set` on a change of who is in view, people read on every population event (one read in flight, one more after it), arrivals and departures from the comparison of reads (`"reset"` after a `PopulationReset`, `"stopped"` when the switch goes off), awareness `set` on a change of the person followed.
3. The bridge, the config block and the exports.
4. The harness's `face_props` and `live_config(perception=…)`.
5. The fast tests, the live tests, the specs and the docs.

## Verification

- `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`: pass (353 tests).
- The live tier on naoqi-sim 2.1 and 2.8 (CI's `e2e-sim`, which builds the images of the pinned naoqi-sim): 28 passed, 9 skipped on each, both perception tests passed; a face prop seen 0.3 s (2.1) and 0.5 s (2.8) after it was spawned. Not yet run on a Nao.
