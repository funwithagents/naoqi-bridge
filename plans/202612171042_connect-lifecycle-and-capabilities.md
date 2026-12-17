# Connect before start: a connected state and the robot's capabilities

**Status:** Done

Implements the settled behavior in [specs/bridge.md](../specs/bridge.md) ("Construction and lifecycle", "Capabilities", "Cancellation" → "Lifecycle"), with the seam read in [specs/robot.md](../specs/robot.md) and the consequences in [depth_camera.md](../specs/depth_camera.md), [viewer.md](../specs/viewer.md), [sim.md](../specs/sim.md), [setup.md](../specs/setup.md), [testing_support.md](../specs/testing_support.md), [perception.md](../specs/perception.md) and [awareness.md](../specs/awareness.md). It delivers `connect()` / `disconnect()` around `start()` / `stop()`, `bridge.connected`, `bridge.capabilities` and the config checked against them at `connect()`. It leaves out any change to the two servers and the control panel, which keep calling `start()` alone (bridge.md, open question 6), and capabilities refined on a simulator (open question 5).

`start()` / `stop()` and `async with` used alone behave as before. The visible changes for existing code are: `NotSupportedError` for the depth camera now comes before any subscription, an audio or camera stream on a Naoqi without the service is refused instead of failing in its subscription, and `FakeNaoqiRobot.DEPTH_CAMERA` and `NaoqiRobot.has_depth_camera()` are replaced.

## Scope

- `src/naoqi_bridge/errors.py` — `NotConnectedError(NotRunningError)`
- `src/naoqi_bridge/robot.py` — `RobotCapability`, `CAPABILITIES`; `read_capabilities()` on the Protocol, `has_depth_camera()` removed
- `src/naoqi_bridge/real_robot.py` — `read_capabilities()` from the service list and `hasDepthCamera()`; `has_depth_camera()` removed
- `src/naoqi_bridge/fake_robot.py` — the class attribute `CAPABILITIES` (all but `depth_camera`) replacing `DEPTH_CAMERA`; `subscribe_depth_camera` refused without it
- `src/naoqi_bridge/bridge.py` — the three states, `connect()` / `disconnect()`, the ownership rule in `start()` / `stop()`, `connected`, `capabilities`, the config check, the reads on a connected bridge, `NotSupportedError` from the perception and awareness verbs
- `src/naoqi_bridge/__init__.py` — export `NotConnectedError`, `RobotCapability`
- `src/naoqi_bridge/setup.py` — the probe through `connect()` / `disconnect()`; `_quiet` reduced to the viewer
- `src/naoqi_bridge/testing/capabilities.py`, `testing/target.py` — the probe's bridge connected and never started; `audio_in`, `camera`, `depth_camera` off a sim read from `bridge.capabilities`
- `tests/test_bridge.py`, `test_robot.py`, `test_real_robot.py`, `test_fake_robot.py`, `test_depth_camera.py`, `test_viewer.py`, `test_sim.py`, `test_perception.py`, `test_awareness.py`, `test_setup.py`, `test_testing.py`, `test_naoqi_websocket_server.py`, `tests/qi_stub.py` — below
- `tests-e2e/test_live_robot.py` — a live `connect()` on the target
- `docs/reference/api.md`, `docs/reference/backends.md`, `docs/features.md`, `docs/guides/testing.md`, `README.md`, `AGENTS.md` (the `bridge.py` and `robot.py` rows of the project map) — the lifecycle, `capabilities`, the fake's `CAPABILITIES`
- the nine specs above and both `_index.md` — statuses back to `Implemented`, this plan to `Done`

## Steps

1. **The seam.** In `robot.py` add `type RobotCapability = Literal["audio_in", "camera", "depth_camera", "faces", "people", "awareness"]` and `CAPABILITIES: frozenset[RobotCapability]`, and put `read_capabilities() -> frozenset[RobotCapability]` on the Protocol in place of `has_depth_camera()`.
   - `RealNaoqiRobot`: one `session.services()` read mapped through a service-name table; `hasDepthCamera()` only when `ALVideoDevice` is listed, its failure logged and taken as absent. `SimNaoqiRobot` inherits it.
   - `FakeNaoqiRobot`: `CAPABILITIES = CAPABILITIES - {"depth_camera"}` as a class attribute, not recorded in `commands`; `subscribe_depth_camera` raises without `depth_camera` in it. Remove `DEPTH_CAMERA`.
   - `tests/qi_stub.py`: a service list the stub session answers.
2. **The error.** `NotConnectedError(NotRunningError)` in `errors.py`, exported from the front door with `RobotCapability`.
3. **The states in `bridge.py`.** Keep `_robot` as "connected"; add `_started: bool` for "running" and `_owns_connection: bool` for "this `start()` connected". `connected` is `_robot is not None`, `running` is `_started`.
   - Split today's `_bring_up` in two. `_connect_up(robot, cancel_connect, sim)`: connect, `_read_robot`, `_read_capabilities` and `_check_config`, the catalog and the exclusive warnings, the viewer; on failure it closes the viewer and the robot. `_start_up(robot)`: touch, posture, awareness's events, perception, the configured awareness, the mic, the cameras, the depth feed, then the joints task; on failure it runs `_stop_down`.
   - Split `_teardown` the same way. `_stop_down(robot)`: the joints task, `_end_posture`, owned awareness, perception, awareness, the depth feed, the cameras, the mic, the touch and posture subscriptions, the running-item tracking. `_disconnect_down(robot)`: the viewer, `robot.close`, `robot_info` and `capabilities` forgotten, the sim released.
   - `connect()`: `BridgeError` when `_robot` is set; acquire the sim; run `_connect_up` shielded with the cancel event, as `start()` does today.
   - `start()`: `BridgeError` when `_started`; when disconnected, `connect()` then `_owns_connection = True`; run `_start_up` shielded; on failure or cancel wait for it to settle, then `disconnect()` if `_owns_connection`.
   - `stop()`: a no-op unless `_started`; clear `_started` first, run `_stop_down` owned, then `_disconnect_down` owned when `_owns_connection`.
   - `disconnect()`: a no-op when disconnected; clear `_started` and `_robot` first, then `_stop_down` (if it was running) and `_disconnect_down`, owned as one unit; clear `_owns_connection`.
   - `__aexit__` calls `disconnect()`.
4. **The gates.** `robot`, `robot_info`, `capabilities` and `is_awake()` raise `NotConnectedError` when `_robot` is `None`. Replace the verbs' `_ = self.robot` gate with one `_require_running()` raising `NotConnectedError` when disconnected and `NotRunningError` when connected but not started; `audio_input()` and the feeds' checks go through it. `is_awake()` calls the robot directly, not through `_act`.
5. **The capabilities.** `_read_capabilities` returns the robot's answer, or every capability with a warning when the read raises. `_check_config` raises `NotSupportedError` for `streams.audio`, an enabled camera or `streams.depth_camera` without its capability, and warns for `perception.faces`, `perception.people` and `awareness.enabled`. `_start_up` skips what was warned about. `set_face_detection(True)`, `set_people_perception(True)` and `start_awareness` raise `NotSupportedError` after the bad-input checks and before `BusyError`. `_start_depth_camera`'s own question to the robot goes away.
6. **The setup probe.** `_connect` in `setup.py` uses `connect()`, reads `robot_info` and `is_awake()`, then `disconnect()`. `_quiet` only disables the viewer.
7. **The harness.** `target.py`'s probe connects its bridge without starting it. `probe_capabilities` takes the bridge's `capabilities` for `audio_in`, `camera` and `depth_camera` off a sim, and keeps naoqi-sim's source keys on one; its `Catalog` protocol gains `capabilities`.
8. **Tests** (fast tier, on the fake unless said):
   - `connect()` leaves `commands` holding no subscription and no command, with `robot_info`, `capabilities`, the catalog and `is_awake()` readable, `posture.value` `None`, `audio_input()` and a verb raising `NotRunningError`.
   - Disconnected: the reads and a verb raise `NotConnectedError`, caught by `except NotRunningError`.
   - `connect()` → `start()` → `stop()` leaves the bridge connected with the same robot object and nothing subscribed; a second `start()` runs; `disconnect()` closes the robot.
   - `start()` → `stop()` alone closes the robot and releases a stubbed sim; with an explicit `connect()`, the sim is released only at `disconnect()` and acquired once across two sessions.
   - `async with` after an explicit `connect()` ends disconnected.
   - A double `connect()`, and `connect()` on a running bridge, raise `BridgeError`.
   - A `start()` step that fails after an explicit `connect()` leaves the bridge connected and nothing subscribed; the same failure in a `start()` that connected closes the robot. The same two cases for a cancel.
   - A cancelled `connect()` closes the robot and releases the sim; a cancel during `disconnect()` is absorbed until it is done.
   - Capabilities: each stream enabled without its capability fails `connect()` with a message naming the config key, the robot closed; perception and awareness without theirs warn, are not subscribed at `start()`, and their verbs raise `NotSupportedError`; a `read_capabilities` that raises warns and refuses nothing.
   - The viewer (stub `NaoqiViewer`): launched at `connect()`, kept across `stop()` / `start()`, closed before the robot at `disconnect()`; not launched when a stream is refused.
   - `test_real_robot.py`: `read_capabilities` from a stub service list, with and without `ALVideoDevice`, and a `hasDepthCamera` that raises.
   - `test_setup.py`: the probe subscribes nothing and reports a refused stream; `test_testing.py`: the probes with a bridge's capabilities, on a robot and on a sim.
   - `test_depth_camera.py`, `test_naoqi_websocket_server.py`, `test_fake_robot.py`: `CAPABILITIES` in place of `DEPTH_CAMERA`.
9. **Live tier.** In `tests-e2e/test_live_robot.py`: `connect()` on the target reads the robot and a non-empty `capabilities`, `start()` then `stop()` returns to connected, and a second `start()` publishes a posture.
10. **Docs and the map.** The lifecycle and `capabilities` in `docs/reference/api.md` (owner of the fact), a pointer from `docs/features.md` and the README's API at a glance, the fake's `CAPABILITIES` in `docs/reference/backends.md` and `docs/guides/testing.md`, the `bridge.py` and `robot.py` rows in `AGENTS.md`.
11. **Statuses.** The nine specs back to `Implemented` in their files and in `specs/_index.md`; this plan `Done` here and in `plans/_index.md`.

## Verification

- `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`: all pass, with the tests of step 8 added.
- `tests/test_docs_examples.py` and `tests/test_project_map.py` pass with the new exported names and the edited pages.
- The live tier on a sim: `uv run pytest tests-e2e` with the images built, the new test of step 9 included.
- By hand, on a sim the bridge starts: `connect()`, two `start()` / `stop()` cycles, `disconnect()`; the sim's containers start once and stop once.

Mark this plan `Done` (here and in [_index.md](_index.md)) only once all pass.
