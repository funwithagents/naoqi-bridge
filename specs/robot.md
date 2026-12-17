---
code:
  - src/naoqi_bridge/robot.py
  - src/naoqi_bridge/real_robot.py
  - src/naoqi_bridge/sim_robot.py
  - src/naoqi_bridge/fake_robot.py
  - src/naoqi_bridge/qi_transport.py
tests:
  - tests/test_robot.py
  - tests/test_real_robot.py
  - tests/test_sim_robot.py
  - tests/test_fake_robot.py
  - tests/test_qi_transport.py
  - tests-e2e/test_live_robot.py
---

# Robot (connection seam)

**Status:** Implemented

## Purpose

The seam between naoqi-bridge and a Naoqi robot. It lets the layer above ([bridge.md](bridge.md)) run unchanged against a real Nao (over a `qi` session) or a first-party fake, chosen by a backend string.

The seam delivers two things:

1. **Testability.** A real robot needs hardware, a network and the `qi` wheel. The fast `tests/` tier ([testing.md](testing.md)) runs the whole stack — bridge, MCP server, WebSocket server — against `FakeNaoqiRobot`, with none of the three.
2. **A pinned slice.** The `NaoqiRobot` Protocol lists exactly the Naoqi capabilities the bridge consumes. pyright checks both implementations against it, so the fake can't drift from what the bridge calls.

## Core concepts / Decided

### A Protocol, not a union over the SDK object

A seam can be a type union over an SDK's robot class and a fake, checked by pyright. That doesn't work for Naoqi: it has no single robot class. `qi.Session` is an untyped RPC session handing out services by name (`session.service("ALMotion")`). Also, `qi` isn't on PyPI, so pyright and CI can't see it.

So the seam is a **first-party `NaoqiRobot` Protocol**, with one class per backend, each named after it:

| Backend | Class | What it is |
|---|---|---|
| `real` | `RealNaoqiRobot(ip, port=9559, *, connect_timeout_s=5.0)` | Translates each Protocol method into the Naoqi service call(s) |
| `sim` | `SimNaoqiRobot(*, connect_timeout_s=5.0, sit_through_crouch=False)`, a `RealNaoqiRobot` | The same calls, to naoqi-sim at `127.0.0.1:9559`; sits through Crouch on NAOqi 2.8 (below) |
| `fake` (default) | `FakeNaoqiRobot()` | Records every command, serves a fixed package list, simulates behavior runs and sensor events |

Each lives in its own module: `robot.py` holds what they share (the Protocol, the callback types, `TOUCH_KEYS` / `AUDIO_SAMPLE_RATE` / `AUDIO_CHANNEL_CODES`, the camera constants and `CameraRead` of [camera.md](camera.md), the depth camera's constants and `DepthCameraRead` of [depth_camera.md](depth_camera.md), `RobotConnectionError`) and `build_robot`; `real_robot.py` holds `RealNaoqiRobot`; `sim_robot.py` holds `SimNaoqiRobot`; `fake_robot.py` holds `FakeNaoqiRobot` and its package list. `qi_transport.py` holds the libqi transport settings every qi backend shares (`accept_metaobject_cache()`, below), so the `sim` backend's lease sets them without importing the `real` backend. `build_robot` imports them lazily, since they import `robot.py`. A sim is a Naoqi like any other, so `SimNaoqiRobot` is a `RealNaoqiRobot` and anything that asks for one (`isinstance`) accepts it; it knows nothing of starting or stopping the sim, which is the bridge's ([sim.md](sim.md)).

The Protocol is the contract; each implementation translates it to its backend. Units and names at this layer are Naoqi's. Intent-level semantics (catalog, reactions, tracking what's running) belong to [bridge.md](bridge.md).

### `build_robot(config: NaoqiBridgeConfig) -> NaoqiRobot`

The one way in, used by `NaoqiBridge.connect()`, driven by the [config](config.md):
- `backend: "fake"` → `FakeNaoqiRobot()`; the `robot` block is ignored.
- `backend: "real"` → `RealNaoqiRobot(robot.ip, robot.port, connect_timeout_s=robot.connect_timeout_s)`.
- `backend: "sim"` → `SimNaoqiRobot(connect_timeout_s=robot.connect_timeout_s, sit_through_crouch=<the sim is NAOqi 2.8>)`, at naoqi-sim's fixed address. The version is `sim.config.naoqi.version`, which a borrowed sim must match. Starting or borrowing the sim is the bridge's, before it connects ([sim.md](sim.md)).

The config has already rejected unknown backends and a `real` backend without an IP. Building does not connect.

### The consumed slice

Every method is **blocking** (the bridge calls them via `asyncio.to_thread`) and **raises** on failure; the bridge re-raises failures as its `CommandFailedError` ([bridge.md](bridge.md) "Errors").

| Method | `RealNaoqiRobot` → Naoqi |
|---|---|
| `connect(cancel=None)` / `close()` | open / close `tcp://<ip>:<port>` |
| `read_robot() -> RobotRead` | `ALMemory.getListData(["RobotConfig/Body/Type", "RobotConfig/Body/Version"])` and `ALRobotPosture.getPostureList()` ("The robot", below) |
| `set_language(language)` | `ALTextToSpeech.setLanguage` |
| `say(text)` | `ALAnimatedSpeech.say` (returns when spoken) |
| `stop_speech()` | `ALAnimatedSpeech._stopAll(False)` then `ALTextToSpeech.stopAll` (makes a `say` in flight return, at once: with the TTS stop alone, 2.8's `say` waits for its current gesture, up to 2.5 s; `_stopAll` is a hidden method of both 2.1 and 2.8); on a Nao (2.1.4.13) the arms stop with the voice. The `say` it ends returns normally, although `_stopAll` makes Naoqi's call raise ("Future canceled") |
| `wake_up()` / `rest()` | `ALMotion.wakeUp` / `rest` |
| `is_awake() -> bool` | `ALMotion.robotIsWakeUp` (motors stiff; asked each time, since the robot can go to rest on its own: fall manager, chest button, another client) |
| `go_to_posture(posture, speed, max_tries) -> bool` | `ALRobotPosture.setMaxTryNumber` + `goToPosture` (returns when the move ends); `SimNaoqiRobot` with `sit_through_crouch`: Sit through Crouch, judged by `getPosture()` (below) |
| `stop_posture()` | `ALRobotPosture.stopMove` (the bridge's stop for a cancelled `stand_up` / `sit_down`) |
| `get_posture() -> (posture, family)` | `ALRobotPosture.getPosture()`, `getPostureFamily()` |
| `subscribe_posture(cb)` / `unsubscribe_posture()` | `ALMemory` subscribers on `PostureChanged` and `PostureFamilyChanged`; `cb(key, value)`, `value` the posture or family name |
| `set_breathing(chain_name, enabled)` | `ALMotion.setBreathEnabled` |
| `fade_eyes(color)` | `ALLeds.fadeRGB("FaceLeds", color, 0)` |
| `read_state() -> StateRead` | The robot's state in one call ([state.md](state.md) "The seam"): `ALAutonomousLife.getState`, `ALMotion.robotIsWakeUp`, the posture and its family, `ALMotion.getBreathEnabled` per leaf, `read_awareness`, the abilities, `ALTextToSpeech.getLanguage`, `ALAudioDevice.getOutputVolume`; a read that fails leaves its field `None` |
| `set_autonomous_life(state)` | `ALAutonomousLife.setState` |
| `set_ability(ability, enabled)` | `ALAutonomousLife.setAutonomousAbilityEnabled` when the robot has it (NAOqi 2.5, 2.8), else `ALAutonomousMoves`: `setBackgroundStrategy("backToNeutral"\|"none")`, `setExpressiveListeningEnabled`; `NotSupportedError` for blinking and speaking there |
| `set_volume(volume)` | `ALAudioDevice.setOutputVolume` |
| `set_awareness_modes(engagement_mode, tracking_mode)` / `start_awareness(engagement_mode, tracking_mode)` / `stop_awareness()` | `ALBasicAwareness.setEngagementMode`, `setTrackingMode` (kept while stopped) / the two, then `startAwareness` / `stopAwareness` |
| `read_awareness() -> AwarenessRead` | `ALBasicAwareness.isAwarenessRunning`, `getEngagementMode`, `getTrackingMode` |
| `list_packages() -> list[dict]` | `PackageManager.packages2()` (raw Naoqi package dicts) |
| `run_behavior(name)` | `ALBehaviorManager.runBehavior` (returns when the behavior **ends**) |
| `stop_behavior(name)` | `ALBehaviorManager.stopBehavior` |
| `get_joints() -> (names, angles)` | `ALMotion.getBodyNames("Body")`, `getAngles("Body", False)` (radians) |
| `subscribe_touch(cb)` / `unsubscribe_touch()` | `ALMemory` subscribers on `FrontTactilTouched`, `MiddleTactilTouched`, `RearTactilTouched`; `cb(key, value)` |
| `subscribe_audio(cb, channel)` / `unsubscribe_audio()` | registers an audio sink service, `ALAudioDevice.setClientPreferences(…, 16000, code, 0)` with `code` for the `channel` microphone (`left` 1, `right` 2, `front` 3, `rear` 4), + `subscribe`; `cb(channels, samples_per_channel, pcm16le_bytes)`. Its only caller is the mic feed ([microphone.md](microphone.md)). |
| `subscribe_camera(camera, resolution, fps)` | first `ALVideoDevice.unsubscribe` of the seven handles the camera's subscriber name may have left (`NaoqiBridgeCameraTop_0` … `_6`; an unknown handle answers `False`), then `subscribeCamera(name, index, resolution_code, 9, fps)` (`top` 0, `bottom` 1; `qqvga` 0, `qvga` 1, `vga` 2, `4vga` 3; 9 is YUV422, the camera's own colorspace: [camera.md](camera.md) "Colorspace"); the handle is kept per camera. Its only caller is that camera's feed ([camera.md](camera.md)). |
| `read_camera(camera) -> CameraRead \| None` | `ALVideoDevice.getImageRemote(handle)`, then `ALMotion.getTransform("CameraTop" / "CameraBottom", 2, True)` (FRAME_ROBOT), then `releaseImage(handle)`; `None` when Naoqi returned no image, else `CameraRead(width, height, bgr_bytes, ts_s + ts_us / 1e6, (left − right, top − bottom), transform)` from the image's 12 fields, the YUV422 buffer converted to BGR (`yuv422_to_bgr`) |
| `unsubscribe_camera(camera)` | `ALVideoDevice.unsubscribe(handle)`, forgetting it |
| `read_capabilities() -> frozenset[RobotCapability]` | What this Naoqi offers, read once at `connect()` ([bridge.md](bridge.md) "Capabilities"): `session.services()` for the names (`ALAudioDevice` is `audio_in`, `ALVideoDevice` `camera`, `ALFaceDetection` `faces`, `ALPeoplePerception` `people`, `ALBasicAwareness` `awareness`), then, when `ALVideoDevice` is there, `hasDepthCamera()` for `depth_camera` (a call that fails: absent, logged). It subscribes nothing. `RobotCapability`, the `Literal` of the six names, lives in `robot.py`. The fake answers its class's `CAPABILITIES` |
| `subscribe_depth_camera(resolution, fps)` / `read_depth_camera() -> DepthCameraRead \| None` / `unsubscribe_depth_camera()` | The colour camera's three, on index 2 (`CameraDepth`) as `NaoqiBridgeCameraDepth`, in colorspace 17 (millimetres, `uint16`); a read whose image is in another colorspace or of the wrong size is a `ValueError`, since Naoqi substitutes silently |
| `subscribe_faces(cb)` / `unsubscribe_faces()` | `ALFaceDetection.unsubscribe("NaoqiBridgeFaces")` (its error ignored: a name left by a bridge that died), `subscribe("NaoqiBridgeFaces", 200, 0.0)`, and an `ALMemory` subscriber on `FaceDetected`; `cb(value)` with Naoqi's value as is ([perception.md](perception.md) "The seam") |
| `subscribe_people(cb)` / `unsubscribe_people()` | The same on `ALPeoplePerception` as `NaoqiBridgePeople`, and subscribers on `PeoplePerception/PopulationUpdated`, `JustArrived`, `JustLeft`, `PopulationReset`; `cb(key, value)` |
| `read_people() -> list[PersonRead]` | `ALMemory.getData("PeoplePerception/PeopleList")` (missing: nobody), then every person's keys in one `getListData`; a person whose keys are gone is skipped |
| `subscribe_awareness(cb)` / `unsubscribe_awareness()` | `ALMemory` subscribers on `ALBasicAwareness/HumanTracked` and `HumanLost`; `cb(key, value)` |
| `engage_person(person_id) -> bool` | `ALBasicAwareness.engagePerson` |

Sensor callbacks are invoked **on Naoqi's threads**; marshalling onto an event loop is the bridge's job.

### The robot

One seam serves every robot that runs Naoqi: a NAO (V4, V5, V6) and a Pepper take the same calls, and what differs between them is data the robot reports, never a branch on its model. Measured on naoqi-sim's Pepper (NAOqi 2.5.10.7, Dec 8, 2026), every method of the slice works unchanged on a Pepper; what differs is:

| | NAO | Pepper |
|---|---|---|
| `RobotConfig/Body/Type`, `Version` | `Nao`, `5.0.0` (a V5; `6.0.0` a V6) | `Juliette` (Aldebaran's name for a Pepper's body), `1.1.0` on naoqi-sim's (a Pepper 1.8) |
| `getPostureList()` | `Crouch`, `LyingBack`, `LyingBelly`, `Sit`, `SitRelax`, `Stand`, `StandInit`, `StandZero` | `Crouch`, `Stand`, `StandInit`, `StandZero`: **no Sit**. `goToPosture("Sit")` answers `False` at once |
| `getBodyNames("Body")` | 26 joints | 20: 17 joints and the base's three wheels (`WheelFL`, `WheelFR`, `WheelB`) |
| `wakeUp()` | stiffens the motors in place | also stands the robot up, into `StandInit` (16 s on the 2.5 sim) |
| A move to `Stand` | reads `Stand` | reads `StandInit`: a Pepper's two are nearly the same shape, and `ALRobotPosture` names the nearest |
| `rest()` | crouches from Stand, stays seated from Sit | `Crouch`, the head down (the top camera looks at the floor) |
| Head tactile keys | `FrontTactilTouched`, `MiddleTactilTouched`, `RearTactilTouched` | the same three |
| The top camera's height | about 0.4 m | 0.94 m at rest, 1.17 m awake |
| `ALVideoDevice.hasDepthCamera()` | `False` on a robot; `True` on naoqi-sim's 2.1, which feeds it nothing | `True` on a Pepper 1.8a (an Xtion at index 2) and on naoqi-sim's 2.5, which feeds it nothing; a Pepper 1.8 has a stereo pair instead ([depth_camera.md](depth_camera.md)) |

- **`read_robot()` returns a `RobotRead(body_type, body_version, postures)`**, Naoqi's own values: the bridge names the model ([bridge.md](bridge.md) "The robot"). A key NAOqi doesn't hold comes back `None` in its slot (a desktop `naoqi-bin` publishes neither) and reads as `None`, as does an empty value; a `getListData` that raises leaves both `None`, logged as a warning. The posture list is read in the same call; one that raises fails the read, which the bridge handles.
- **The robot's keys are read the way naoqi-viewer reads them** (it labels its window and picks its model from the same `RobotConfig/Body/*` keys), so the bridge and the window agree on what they're looking at.

### `RealNaoqiRobot`

- **`qi` is imported lazily in `connect()`** (via `importlib`), so importing `naoqi_bridge` never needs it. `qi` is a dependency on the platforms with a wheel and absent elsewhere ([project.md](project.md)). If it's missing, `connect()` raises `RobotConnectionError`: the message names the platforms that ship `qi` (macOS arm64, Linux x86_64, Windows x64, CPython 3.12 or later), says to run `uv sync` there, and says the platform otherwise runs the `fake` backend only. **There is no silent fallback to fake** — that was the old behavior, and it let an agent believe a real robot was moving. Ask for the fake explicitly.
- `connect()` with an empty IP or a non-positive port raises `RobotConnectionError` before trying.
- **`connect()` makes one attempt, bounded by `connect_timeout_s`** (default 5 s, from the config). The libqi 3.1.6 wheels failed some connects at once with `disconnected`, so `connect()` used to retry (`connect_tries`, 10 by default); libqi 3.1.8, the floor ([project.md](project.md)), fixed it. Measured against a simulated Nao's NAOqi 2.1 with plain `session.connect` calls: 12 failures in 200 with 3.1.6, none in 200 with 3.1.8. The attempt connects asynchronously (`session.connect(url, _async=True)` → a `qi.Future`) and waits on the future in slices of `CONNECT_POLL_S` (50 ms) until the deadline:
  - **Finished without error:** connected.
  - **Finished with an error** (refused port, unreachable network): the session is closed and `RobotConnectionError` names the URL and qi's error, chained to it.
  - **Still running at the deadline** (a silent host, which a blocking connect would wait out for the OS TCP timeout, ~76 s): the future is cancelled, the session closed, and `RobotConnectionError` says there was no answer within `connect_timeout_s`.

  A wrong IP therefore fails within `connect_timeout_s`. Waiting for a robot that is still booting is the caller's: call `start()` again.
- **`connect(cancel)` gives up when `cancel` is set.** `cancel` is an optional `threading.Event`, checked before the attempt and at every slice of the wait. Once set, the future is cancelled, the session closed, and `RobotConnectionError("connection to … cancelled")` raised; one already set makes no attempt. One TCP attempt can take seconds (a refused port takes about 2 s on Windows, where Linux and macOS refuse at once; a silent host takes the whole timeout), so this is what lets a cancelled `start()` return promptly ([bridge.md](bridge.md), Lifecycle). `FakeNaoqiRobot.connect(cancel)` raises the same error when `cancel` is already set, and connects at once otherwise.
- Services are acquired lazily on first use and cached for the session; `close()` drops them, along with the touch links, the audio sink registration and the camera subscriptions still held. Any call that needs the session while not connected — the audio subscription included — raises `RobotConnectionError`.
- Naoqi requires the audio sink to expose a method named exactly `processRemote`. That lives on a small private sink object, so `RealNaoqiRobot`'s own surface stays the Protocol.
- **The session listens before it registers a service.** The robot calls a registered service (the audio sink, the event service below) back at an address the session advertises; a session that only connected advertises `127.0.0.1`, which a real robot can't reach: on a Pepper (NAOqi 2.5.10.7) `ALAudioDevice.subscribe` failed with `ALProxy::ALProxy … Can't find service`. So the first registration of a session calls `session.listen("tcp://0.0.0.0:0")` (every interface, a free port); naoqi-sim's NAOqi manages without, as it routes calls back over the client's own connection, and listening changes nothing there.

#### Objects from the robot

Touch, posture, perception and awareness follow ALMemory keys through `ALMemory.subscriber(key)` objects, connecting to their `signal`. A real Pepper on NAOqi 2.5.10.7 (its `ALMemory` reports 2.5.8) sends a returned object in the **metaobject-cache** format even when the client declined it as the connection opened (qi 3.1.8 declares `MetaObjectCache = false`). The client then misreads the bytes and raises `RuntimeError: Invalid signature`. This hits every call that returns an object, not getting a service or plain values; naoqi-sim's 2.5 doesn't have the bug. Captured on the wire: a proxy removing the cache framing from the reply made `subscriber()` work, and so did accepting the capability.

- **The client accepts the cache.** `accept_metaobject_cache()` (`qi_transport.py`) adds `MetaObjectCache` to `QI_TRANSPORT_CAPABILITIES` (names separated by `:`). It keeps a value already set and leaves the capability alone when that value already names it (`-MetaObjectCache` stays disabled). libqi reads the variable once per process, at its first connection, so it is set before any: in `acquire_sim`, before naoqi-sim's own connections ([sim.md](sim.md)), and at the start of `RealNaoqiRobot.connect()`. The capability is negotiated per connection, so it is dynamic per robot. A NAOqi that doesn't offer the cache doesn't use it, one that offers it uses it on both sides, and one that uses it regardless (this Pepper) is read correctly. No robot model or version decides it.
- **The event route, a fallback.** If `subscriber()` still raises (`qi` connected earlier in the process, so the variable came too late), the session follows ALMemory through events from then on, with a `WARNING` naming the variable. It registers one `_MemoryEvents` service, named `NaoqiBridgeEvents_<8 hex>` (unique per session, so two bridges on one robot don't take each other's), and calls `ALMemory.subscribeToEvent(key, name, "onEvent")` once per key. `onEvent(key, value, message)` hands the value to every callback watching the key. Unsubscribing a key's last callback calls `unsubscribeToEvent`, and `close()` gives back every key still subscribed, since ALMemory keeps a module's subscriptions past its session. Callers see no difference: the same `(key, value)` callbacks either way.

### `SimNaoqiRobot`

`RealNaoqiRobot` at `127.0.0.1:9559`, naoqi-sim's fixed address, with one difference in behavior:

- **`sit_through_crouch`** (off by default; on only for a 2.8 sim, [sim.md](sim.md)): `go_to_posture("Sit", …)` first goes to Crouch unless the robot is already there, then to Sit, and returns whether `getPosture()` then says `Sit`, whatever `goToPosture` returned. The 2.8 desktop suite's robot has no inertial sensor, so its posture manager won't sit from Stand and misreports Sit from Crouch. It is still one robot call: `stop_posture()` during the Crouch leg ends the whole move (the Sit leg doesn't start). Other postures are asked for directly.

### `FakeNaoqiRobot`

What the fake does is set by what the tests exercise:

- **The state** ([state.md](state.md)): the fake holds every field `read_state` returns, as the sims answer at boot (Autonomous Life `disabled`, at rest, breathing off on the four leaves, awareness stopped, the abilities off, `English`, volume 50); its setters change them, and `set_autonomous_life` wakes the robot for `solitary` and `interactive` and rests it for `disabled`, as measured. `ABILITIES` (a class attribute, all four) is what it has: a test sets fewer for a NAOqi 2.1, and `set_ability` on another raises `NotSupportedError`. A test changes a field directly, as a behavior would on the robot.
- **Which robot:** `read_robot()` returns the class attribute `ROBOT`, `NAO_V5` (`Nao`, `5.0.0`, a NAO's eight postures); `PEPPER` (`Juliette`, `1.1.0`, its four) is there for a test to set on the class before the bridge connects, since the bridge reads it at `connect()`. It is a read and isn't recorded. `go_to_posture` answers `False` at once for a posture `ROBOT` doesn't name, as Naoqi does. The fake's joints, camera pose and field of view stay a NAO's whatever `ROBOT` says (open question 2).
- **Recording:** each Protocol call appends `(method_name, {args})` to `commands`; `connected` mirrors `connect()`/`close()`.
- **Package list:** `list_packages()` returns a fixed `packages2`-shaped list. The bridge classifies it with the same code it uses for a real robot. It yields 4 dances, 4 apps, 6 arm actions, and reactions for every type of `REACTION_TYPES` (`Happy`, `Proud`, `Laugh`, `Sad`, `HeadTouched`, and one `Stand/Emotions` animation for each other type, tagged as the library tags it), plus a `Sit/` emotion that the classifier must ignore. Every package has an `en_US`/`fr_FR` name and an `en_US` description, and comes in one of two shapes: root packages (one behavior at `path == "."`, which takes the package's name and description, as dances and apps do) and sub-behavior packages (several behaviors at their own paths, as `animations`, `dialog_touch` and `dialog_move_arms` are).
- **Behavior runs:** a behavior takes time, as on a robot. `run_behavior` blocks for `behavior_duration_s`, which defaults to `DEFAULT_BEHAVIOR_DURATION_S = 5.0` s, or until `stop_behavior(name)` (or `close()`) ends it; as on the robot, a stopped behavior has left `running_behaviors` when that call returns. So on the fake, dances, body actions, apps and reactions can be seen running (`running_behaviors`, the bridge's `current_*` tracking) and stopped, and a long-running verb holds its caller, as it would on the robot. The fast tier makes them instant; [testing.md](testing.md) "Instant fake behaviors" explains how.
- **Speech and postures take time too**, so a cancelled `say` / `stand_up` can be seen stopping ([bridge.md](bridge.md) "Cancellation"). `say` blocks for `speech_duration_s` (default `DEFAULT_SPEECH_DURATION_S = 1.0` s), or until `stop_speech()` (or `close()`) ends it. `go_to_posture` blocks for `posture_duration_s` (default `DEFAULT_POSTURE_DURATION_S = 2.0` s), or until `stop_posture()` (or `close()`) ends it, and then returns `posture_succeeds`. `speaking` and `moving_posture` read whether one is in flight. As on the robot, a stop that arrives before the call has begun finds nothing to stop, and the call then runs its full duration. The fast tier makes both instant, like behaviors.
- **Motors:** `is_awake()` returns `awake`, which starts `False` (a robot at rest) and which `wake_up()` / `rest()` set and clear. Like `list_packages()` and `get_joints()`, it's a read and isn't recorded in `commands`.
- **Posture:** `go_to_posture` returns `posture_succeeds` (default `True`), after its duration or once stopped. `get_posture()` returns `(posture, POSTURE_FAMILIES[posture])` (`Crouch` and `Stand` are `Standing`, `Sit` is `Sitting`, as NAOqi 2.1 reports them; 2.8 calls Crouch's family `Crouching`); it's a read and isn't recorded. While posture is subscribed, a change of `posture` (a completed move, `rest()`) calls back `PostureChanged` with the new name, then `PostureFamilyChanged` when the family changed too, as Naoqi does, at once rather than a second later. The test helper `posture_event(key, value)` calls the subscribed callback with anything, the way Naoqi's thread would (a fall, a push), without changing `posture`.
- **Joints:** `get_joints()` returns Naoqi's 26 `Body` joints (`JOINT_NAMES`, in `getBodyNames("Body")` order) at the angles of the posture the fake is in, `posture`. `POSTURE_ANGLES` holds those angles for `Crouch`, `Stand` and `Sit`, the postures the bridge's verbs reach. They were measured on a simulated Nao: each posture reached with `ALRobotPosture`, then read with `getAngles("Body", False)`. As on a Nao, `posture` starts at `REST_POSTURE` (`Crouch`), and `rest()` goes back to it. `wake_up()` keeps it. A `go_to_posture` that completes and succeeds moves to it, while a failed, stopped or unknown posture (one with no angles) leaves it unchanged. The fake jumps from one pose to the next without moving in between.
- **Sensor events:** test helpers `touch(key, value)`, `posture_event(key, value)` and `emit_audio(channels, samples_per_channel, buffer)` call the subscribed callback the way Naoqi's threads would. With nothing subscribed they do nothing.
- **Perception:** the subscriptions are recorded; `emit_faces(faces, camera=0)` raises `FaceDetected` in Naoqi's format from `FakeFace`s (none: Naoqi's empty value); `people` is the population `read_people()` serves (`fake_person(id, position_robot)` builds one); `people_event(key, value)` and `awareness_event(key, value)` raise those events; `awareness` is basic awareness's state (an `AwarenessRead`, stopped at boot, `Unengaged`, `Head`), which `set_awareness_modes`, `start_awareness` / `stop_awareness` change and `read_awareness` returns; `engage_person` succeeds for an id in `people` while awareness runs ([perception.md](perception.md)).
- **Paced audio:** Naoqi pushes buffers on its own, so the fake does too. While audio is subscribed, a thread pushes a silent mono chunk of `audio_chunk_s × 16000` samples every `audio_chunk_s` seconds (default 0.085). The push stops on `unsubscribe_audio()` / `close()`. Setting `audio_chunk_s` to `None` pauses it, so a test pushes only what it `emit_audio`s.
- **Paced frames:** Naoqi serves the newest frame on every pull, so the fake does too ([camera.md](camera.md) "`fake` backend support"). After `subscribe_camera`, `read_camera` returns a `CameraRead` at the subscribed resolution: a new one (a new `naoqi_ts`, the frame index on the green channel) once `camera_period_s` (default `1 / fps`) has elapsed, the same one again before that; `None` freezes the frame. `fov` is a Nao v5's, `transform` the camera's fixed camera-to-robot matrix from `FAKE_CAMERA_TRANSFORMS`, measured on a simulated Nao at `Crouch`. Reads aren't recorded; `subscribe_camera` / `unsubscribe_camera` are.
- **Capabilities:** `read_capabilities()` answers the class attribute `CAPABILITIES`: every capability but `depth_camera`, as on a NAO V5. A test sets it on the class, independently of `ROBOT` (a Pepper 1.8 has no depth camera either), to add the depth camera or to take a module away. It is a read and isn't recorded.
- **Depth camera:** without `depth_camera` among `CAPABILITIES`, `subscribe_depth_camera` is refused, as `ALVideoDevice` refuses a camera it doesn't have. With it, depth frames are paced like the colour ones: a deterministic millimetre ramp, at a Pepper 1.8a's field of view and pose ([depth_camera.md](depth_camera.md) "`fake` backend support"). Reads aren't recorded; `subscribe_depth_camera` / `unsubscribe_depth_camera` are.

### Errors

`RobotConnectionError(RuntimeError)`: the robot couldn't be reached, or the real backend lacks `qi`. Other failures are Naoqi's own exceptions, raised unwrapped; the bridge chains them to its `CommandFailedError` per verb.

## Open questions

1. **Newer Naoqi / robots.** The slice is verified on a Nao v5 (NAOqi 2.1.4.13), a Pepper 1.8a (NAOqi 2.5.10.7, which needed the listening session and the ALMemory event route above), and on simulated robots on NAOqi 2.1, 2.5 (a Pepper) and 2.8, in CI. A Nao v6 may still need service calls adjusted inside `RealNaoqiRobot`; the Protocol shouldn't change. A Pepper's wheels (`ALMotion.moveTo`) and its tablet have no verb.
2. **A fake Pepper.** The fake reports a NAO's joints and camera pose; setting `PEPPER` changes what it says it is and the postures it takes, not its body. A full Pepper fake (its 20 joints, its camera at 1.17 m, a `fake` config block choosing the robot) waits for a client that needs one offline.
