# Perception from NAOqi's modules: the faces, the people

**Status:** Done

Implements [perception.md](../specs/perception.md): `bridge.faces` and `bridge.people`, fed by NAOqi's `ALFaceDetection` and `ALPeoplePerception`; a face's estimated distance; the `perception` config block and the `set_face_detection` / `set_people_perception` verbs; the seam's perception slice and the fake's controls; the `face_props` live tests; naoqi-sim moved to the release that forgets people as a Nao does. Awareness, built alongside, has its own plan ([202612080123_basic-awareness.md](202612080123_basic-awareness.md)). It deliberately leaves out a client's own perception (identities set by a client, replacing NAOqi's modules, a head's orientation), learning faces, NAOqi's other per-person modules and the servers (perception.md open questions).

## Scope

- `src/naoqi_bridge/perception.py` — the reports (`Face`, `FaceReport`, `Person`, `PersonDeparture`, `PeopleReport`, `PerceptionSource`), `parse_face_detected`, `FACE_HEIGHT_M` and `face_distance`, `Perception` (the two observables, NAOqi's callbacks marshalled onto the loop, the coalesced population reads, arrivals and departures by comparing reads, who left told to `on_people_left`)
- `src/naoqi_bridge/robot.py` — `PersonRead`, the perception keys, callbacks and constants, the Protocol methods
- `src/naoqi_bridge/real_robot.py` — extractor subscriptions (cleared first, given back at `close()`), the `ALMemory` subscribers, `read_people` in one `getListData`
- `src/naoqi_bridge/fake_robot.py` — the slice, `FakeFace`, `fake_person`, `emit_faces`, `people`, `people_event`
- `src/naoqi_bridge/bridge.py`, `src/naoqi_bridge/config.py`, `src/naoqi_bridge/__init__.py` — `Perception` in the lifecycle, the properties and verbs; `PerceptionSettings`, `PerceptionModuleSettings`; the exports
- `src/naoqi_bridge/testing/capabilities.py`, `src/naoqi_bridge/testing/target.py` — `face_props` (probed, in the `sim` profile), `live_config(perception=…)`
- `pyproject.toml`, `uv.lock` — naoqi-sim at `b354c86` (its departures release) and naoqi-viewer with it at `727e136`, as [project.md](../specs/project.md) asks the two to move together
- `tests/test_perception.py`, `tests/test_real_robot.py`, `tests/test_config.py`, `tests/test_testing.py` and the command lists in `tests/test_bridge.py`, `tests/test_naoqi_mcp_server.py`, `tests/test_naoqi_websocket_server.py`
- `tests-e2e/test_live_perception.py` — a face prop seen at a distance between 0.6 and 1.6 m, its person arriving, then forgotten within `DEPARTURE_S = 6.0` s of its face
- `specs/perception.md`, `specs/bridge.md`, `specs/robot.md`, `specs/config.md`, `specs/testing_support.md`, `specs/ci.md`, `specs/_index.md`, `specs/_overview.md`, `AGENTS.md`, `README.md`, `docs/reference/api.md`, `docs/reference/configuration.md`, `docs/guides/testing.md`

## Steps

1. The seam: types, constants, Protocol methods; the real robot over `qi`; the fake.
2. `perception.py`: the parser with each face's distance, then `Perception`: the switches, the callbacks applied on the loop, faces `set` on a change of who is in view, people read on every population event (one read in flight, one more after it), arrivals and departures from the comparison of reads (`"reset"` after a `PopulationReset`, `"stopped"` when the switch goes off).
3. The bridge, the config block and the exports.
4. The harness's `face_props` and `live_config(perception=…)`.
5. The naoqi-sim and naoqi-viewer pins; naoqi-sim's config changes are additive, so the bridge's sim configs stand.
6. The fast tests, the live tests, the specs and the docs; the Nao's measurements in the spec.

## Verification

- `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`: pass.
- The live tier on naoqi-sim 2.1 and 2.8 (CI's `e2e-sim`, which builds the pinned naoqi-sim's images): 29 passed, 9 skipped on each; a face prop seen 0.3 s (2.1) and 0.5 s (2.8) after it was spawned; a despawned face's person forgotten 1.8 s (2.1) and 2.0 s (2.8) after its face.
- On a Nao (NAOqi 2.1.4.13), in guided sessions with a person, not the live tier (whose perception tests need face props): `FaceDetected` about every 375 ms with a face in view; a face's id is not its person's; a person out of view at the next detection and forgotten after 2 s when their place is in view, 10 s otherwise — recorded in perception.md.
