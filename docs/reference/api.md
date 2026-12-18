# API reference: `NaoqiBridge`

The public surface of the bridge: what you import, construction and lifecycle, every verb, the behavior catalog, the streams and their values, the errors, and the cancellation contract. This page is the consumer's home for those contracts; the normative design, with its rationale, is in [specs/bridge.md](../../specs/bridge.md) and the specs it links.

On this page: [Imports](#imports) · [Construction](#construction) · [Lifecycle](#lifecycle) · [Capabilities](#capabilities) · [Verbs](#verbs) · [The behavior catalog](#the-behavior-catalog) · [Streams](#streams) · [Perception](#perception) · [Errors](#errors) · [Cancellation](#cancellation) · [The escape hatch](#the-escape-hatch).

## Imports

From `naoqi_bridge`:

| Name | What it is |
|---|---|
| `NaoqiBridge` | The bridge: a session with verbs and streams |
| `NaoqiBridgeConfig`, `RobotSettings`, `StreamSettings`, `JointsStream`, `AudioStream`, `CameraStreams`, `CameraStream`, `DepthCameraStream`, `PerceptionSettings`, `PerceptionModuleSettings`, `StateSettings`, `StateChange`, `AwarenessSettings`, `AbilitySettings`, `LedSettings`, `ExclusiveSettings`, `SimSettings`, `ViewerSettings` | The config and its blocks, for a config assembled in code ([configuration.md](configuration.md)) |
| `Backend`, `SimSpawn`, `CameraResolution`, `DepthCameraResolution`, `Camera`, `TouchPart`, `EngagementMode`, `TrackingMode`, `BreathChain`, `Ability`, `PerceptionSource`, `ExclusiveKind` | The literal types of the config's words and the streams' keys |
| `BehaviorInfos`, `LocalizedString` | A catalog entry and its names |
| `RobotInfo`, `RobotModel` | Which robot the bridge drives ([Lifecycle](#lifecycle)) |
| `RobotCapability` | What the robot offers ([Capabilities](#capabilities)) |
| `TouchEvent`, `PostureState`, `JointsState`, `MicChunk`, `CameraFrame`, `DepthFrame` | The stream values |
| `RobotState`, `AwarenessRead` | The robot's state, as `read_state()` returns it ([The robot's state](#the-robots-state)) |
| `FaceReport`, `Face`, `PeopleReport`, `Person`, `PersonDeparture`, `AwarenessReport` | The perception reports and what they hold ([Perception](#perception)) |
| `Event`, `Observable`, `CHANGE_HISTORY` | The types of `on_touch`, and of `posture`, `joints` and the perception reports; how many changes a perception observable keeps |
| `BridgeError`, `NotRunningError`, `NotConnectedError`, `NotPlayingError`, `MotorsOffError`, `BusyError`, `NotSupportedError`, `CommandFailedError`, `ViewerError`, `ConfigError`, `RobotConnectionError` | The errors a caller catches |

From `naoqi_bridge.fake_robot`: `FakeNaoqiRobot`, to narrow `bridge.robot` in a test. From `naoqi_bridge.testing`: the live-test harness ([../guides/testing.md](../guides/testing.md)).

## Construction

```python
NaoqiBridge(config: NaoqiBridgeConfig | Backend | None = None)   # None: the fake; "fake" | "sim": shorthand
NaoqiBridge.from_dict(data)
NaoqiBridge.from_json(text)
NaoqiBridge.from_json_file(path)
```

A bare backend string is shorthand for a config with everything else at its default (`NaoqiBridge("real")` alone is a `ConfigError`: no address). The `from_*` constructors validate the config as they load it and raise `ConfigError` there, before the bridge exists. Construction connects nothing and starts no task; `bridge.config` and `bridge.backend` are read-only.

## Lifecycle

```python
async with NaoqiBridge.from_json_file("robot.json") as bridge:   # start() … disconnect()
    ...

bridge = NaoqiBridge.from_json_file("robot.json")                 # a host with lifecycle hooks
await bridge.start()
...
await bridge.stop()

bridge = NaoqiBridge.from_json_file("robot.json")                 # connect early, go live later
await bridge.connect()       # the slow part: a sim, the robot, the checks
print(bridge.robot_info, bridge.capabilities)
await bridge.start()         # quick: the subscriptions
...
await bridge.stop()          # back to connected: the next start() is quick again
await bridge.disconnect()
```

A bridge is **disconnected**, **connected** or **running**:

| State | What it holds | What works |
|---|---|---|
| disconnected | nothing | the config, the stream objects (silent) |
| connected | the sim, the connection, the viewer; nothing subscribed, nothing sent that moves the robot | the reads: `robot_info`, `capabilities`, the catalog getters, `is_exclusive`, `is_awake()`, `robot` |
| running | also the subscriptions and the feeds | everything |

**`connect()`** does the slow part, which is also the part that can fail: on `sim`, the sim is started or borrowed; then the robot is connected (one attempt, bounded by `robot.connect_timeout_s`), which robot it is and what it offers are read, the config is checked against what it offers ([Capabilities](#capabilities)), the catalog is loaded, and last the viewer opens, when enabled. Every robot call it makes is a read. If a step fails, what came up is closed and the error propagates: `RobotConnectionError` for a robot that can't be reached or a sim that can't be started or borrowed, `NotSupportedError` for a stream the robot can't serve, `ViewerError` for a viewer that can't launch. `connect()` on a connected or running bridge raises `BridgeError`.

**`start()`** goes to running. On a disconnected bridge it connects first. Then it subscribes touch, reads the posture and subscribes its changes, follows basic awareness, subscribes the perception modules, reads the robot's state and applies the config's `state` block ([The robot's state](#the-robots-state)), opens the enabled streams, and starts the joints task. If a step fails, what it brought up is undone and the error propagates. `start()` on a running bridge raises `BridgeError`.

**`stop()`** undoes `start()`: it first stops the behaviors and the speech still running, as the stop verbs do (their verbs return as after a stop verb), then puts back the state found at `start()` (unless `state.restore_at_stop` is off), then the joints task (`joints` and `posture` publish `None`), perception, the camera and microphone feeds (every `frames()` and `audio_input()` iterator ends), the touch and posture subscriptions, the running-item tracking. It runs every step even when one fails, is a no-op on a bridge that isn't running, and `start()` may follow it. Where it leaves the bridge depends on who connected:

- after an explicit **`connect()`**, the bridge is connected again: the sim, the connection and the viewer stay, so the next `start()` is quick and doesn't restart a sim;
- after a **`start()` that connected by itself**, `stop()` disconnects too, so `start()` / `stop()` alone leave nothing behind.

**`disconnect()`** stops the bridge if it runs, then closes the viewer and the robot and, last, releases the sim (stopping it when the bridge started it: the seconds of a `docker compose down`). It's a no-op on a disconnected bridge.

- **`async with` is the recommended form**: it runs `start()` on the way in and `disconnect()` on every way out, a cancel included, so it always ends disconnected.
- **One lifecycle call at a time.** A `stop()` or `disconnect()` called while a `connect()` or `start()` runs waits for it to end, then does its work.
- **One event loop owns a session.** Touch handlers run on it, the observables publish on it, the verbs are awaited on it.
- **A cancelled `connect()` or `start()` leaks nothing**: a connection in flight is given up within 50 ms, what came up is undone, the cancel propagates. A cancelled `start()` after an explicit `connect()` leaves the bridge connected. **A cancelled `stop()` or `disconnect()` completes**: the teardown is owned once begun.
- **`bridge.connected`** says whether the robot is connected (connected or running), **`bridge.running`** whether the session is up. The verbs, `audio_input()` and a camera feed's `frames()` raise `NotRunningError` unless running; on a disconnected bridge it is a `NotConnectedError`, a subclass, as are the reads (`robot`, `robot_info`, `capabilities`, `is_awake()`). `posture`, `joints`, `mic` and `cameras` read at any time (`None` unless running).
- **`bridge.robot_info`** says which robot the bridge drives, read from the robot at `connect()`: `model` (`"nao"`, `"pepper"`, or `None` for one the bridge doesn't know), Naoqi's `body_type` (`"Nao"`, `"Juliette"` for a Pepper) and `body_version`, and the `postures` it can go to. The bridge runs the same code on both; use it to offer what the robot can do (a Pepper doesn't sit). A robot that can't say leaves every field unknown, and the bridge connects anyway.
- **Your tasks are yours.** A task draining `audio_input()` or following `frames()` finishes on its own when the session stops; one following `posture.changes()` or `joints.changes()` does not, because the observables belong to the bridge object and outlive its sessions: cancel and await it yourself.

## Capabilities

`bridge.capabilities` is what the Naoqi offers, read at `connect()` from its service list without subscribing anything ([specs/bridge.md](../../specs/bridge.md) "Capabilities"):

| Capability | Offered when | Needed by |
|---|---|---|
| `audio_in` | `ALAudioDevice` is there | `streams.audio` |
| `camera` | `ALVideoDevice` is there | `streams.cameras.top` / `bottom` |
| `depth_camera` | `ALVideoDevice.hasDepthCamera()` says so (a Pepper 1.8a) | `streams.depth_camera` |
| `faces` | `ALFaceDetection` is there | `perception.faces`, `set_face_detection(True)` |
| `people` | `ALPeoplePerception` is there | `perception.people`, `set_people_perception(True)` |
| `awareness` | `ALBasicAwareness` is there | `state.awareness`, `start_awareness` |

- **A stream the robot can't serve is refused at `connect()`** with `NotSupportedError`, naming the key to change: `this robot has no depth camera; disable streams.depth_camera`. Nothing is subscribed and no window opens.
- **Perception and awareness the robot lacks are skipped with a warning** naming the config key, and their verbs raise `NotSupportedError` when asked to switch them on. One config serves several robots.
- **A read that fails refuses nothing**: it is logged, and every capability is taken as offered.
- **It is not a guarantee.** A device that is there can still refuse a subscription (a resolution it doesn't take, a microphone another client holds): that fails `start()`. On a simulator, a device can be offered and never fed: the stream starts, then warns that nothing arrives ([backends.md](backends.md)).

## Verbs

Every verb is `async`, returns `None` when it succeeded, and raises to say why it didn't ([Errors](#errors)). Each blocking Naoqi call runs off the event loop.

| Area | Verb | Needs motors | Spans |
|---|---|---|---|
| Speech | `set_tts_language(language)`: `"English"`, `"French"`, whatever the robot has installed | no | instant |
| | `say(text)`: animated speech; returns once spoken | no | the utterance |
| | `stop_say()`: cut the speech in flight | no | instant |
| Motors | `wake_up()`: motors on; `rest()`: a safe posture, then motors off | no | instant (a few seconds on a robot) |
| | `is_awake() -> bool`: whether the motors are on, asked of the robot each time; works while only connected | no | instant |
| Postures | `stand_up()`, `sit_down()`: go to `Stand` / `Sit`; `CommandFailedError` when the robot didn't reach it | yes | the move |
| Expression | `change_eyes_color(color)`: `white`, `red`, `green`, `blue`, `yellow`, `magenta`, `cyan` | no | instant |
| | `set_breathing_enabled(enabled, chain_name)`: Naoqi's breathing on a chain, `"Body"` for all | to enable | instant |
| State | `read_state() -> RobotState`: Autonomous Life (disabled while the bridge runs), the motors, the posture, breathing, awareness, the abilities, the eyes, the language, the volume | no | instant |
| | `apply_state(change)`: a `StateChange`, the `state` block's fields, set where they differ ([The robot's state](#the-robots-state)) | for a posture or breathing on | instant |
| | `set_volume(volume)`: 0 to 100; `set_autonomous_ability(ability, enabled)`: `blinking`, `background_movement`, `listening_movement`, `speaking_movement` | no | instant |
| Perception | `set_face_detection(enabled)`, `set_people_perception(enabled)`: run Naoqi's face detection or people perception for `faces` / `people` ([Perception](#perception)); `NotSupportedError` to switch on one the robot lacks ([Capabilities](#capabilities)) | no | instant |
| | `start_awareness(*, engagement_mode="Unengaged", tracking_mode="Head", person_id=None)`: Naoqi's basic awareness, which turns the robot toward people; with `person_id`, toward that person. `stop_awareness()` | no | instant |
| Behaviors | `run_behavior(behavior_name)`: any installed behavior by its Naoqi name; returns when it ends. `stop_behavior(behavior_name)` | yes | the behavior |
| Catalog | `dance(dance_id)`, `expressive_reaction(reaction_type)`, `body_action(body_action_id)`, `run_app(app_id)`: a catalog entry's behavior; return when it ends. `stop_dance`, `stop_expressive_reaction`, `stop_body_action`, `stop_app` | yes | the behavior |

**Needs motors.** A verb that moves the body asks the robot whether the motors are on, every time (the robot can go to rest without the bridge: the fall manager, the chest button, another client), and raises `MotorsOffError` before sending anything when they are off. Call `wake_up()` first. The fake starts with the motors off, like a robot at rest.

**Spans.** A spanning verb lasts as long as its effect on the robot and is where cancellation does real work ([Cancellation](#cancellation)). An instant verb hands Naoqi one command and returns; `wake_up` and `rest` take a few seconds but are instant all the same: a half-applied rest would leave the motors in an unknown state, so the call completes and `wake_up` undoes it.

**Speech.** `say` returns once the sentence has been spoken, gestures included. Two `say` calls queue on Naoqi: the second waits for the first. `stop_say`, or cancelling either, silences both.

**Postures.** `stand_up` and `sit_down` ask Naoqi for the posture at speed 0.8 with three tries, and return when the robot is in it. A posture the robot doesn't have is refused before anything moves: `sit_down` on a Pepper raises `NotSupportedError("sit_down: a Pepper has no Sit posture; it has Crouch, Stand, StandInit, StandZero")`. On a 2.8 sim, `sit_down` goes through Crouch and takes 15 to 25 s ([backends.md](backends.md)). `rest` relaxes where Naoqi chooses: a crouch from Stand; from Sit, a Nao stays seated; a Pepper crouches, its head down. On a Pepper, `wake_up` also stands it up (into `StandInit`), and a reached Stand reads `StandInit` in `posture`.

### The robot's state

The robot keeps a state between verbs, and a Choregraphe behavior often changes it: it turns breathing off, stops awareness, sets the eyes, rests the robot when it ends. The bridge gives that state one home ([specs/state.md](../../specs/state.md)):

- **`read_state()`** returns a `RobotState`: `autonomous_life`, `awake`, `posture` and `posture_family`, `breathing` per chain (`Head`, `LArm`, `RArm`, `Legs`), `awareness` (an `AwarenessRead`: `running`, `engagement_mode`, `tracking_mode`), `abilities`, `leds` (`{"eyes": …}`), `language`, `volume`. A field NAOqi couldn't read is `None`; so is an ability the robot lacks (NAOqi 2.1 has no blinking or speaking). The eyes can't be read from NAOqi: `leds["eyes"]` is the colour the bridge set last, `None` when it set none.
- **The config sets it at `start()`**, field by field, and leaves alone what it doesn't name ([configuration.md](configuration.md#state-the-robots-state)).
- **`apply_state(change)`** sets it at any moment of a session. A `StateChange` holds the `state` block's fields, without its two restore switches, and loads as the block does (`StateChange.from_dict({"awake": True, "breathing": {"Body": True}})`, a `ConfigError` naming the key). The fields it names are set in the same order as at `start()`, only where they differ; the others are left alone. Before anything is sent it raises `NotSupportedError` for a posture or awareness the robot lacks, `BusyError` while an exclusive item plays for a field whose own verb is refused then, `MotorsOffError` for a posture or breathing on with the motors off (unless the change sets `awake`). A field that fails doesn't stop the rest: once they are set, `CommandFailedError` names it. A cancel waits for the change to end.
- **After the bridge's behaviors**, the bridge puts back what they changed: it reads the state before the first behavior it starts (`run_behavior`, a catalog verb), and sets back what differs once the last one ends, failed or was cancelled. The verb returns once that's done, and a cancel doesn't interrupt it. A bridge verb called meanwhile (`set_volume`, `stop_awareness`, `change_eyes_color`, `wake_up`, …) updates what is put back, and a verb that speaks or moves, sent by another task during the restore, waits for it. `state.restore_after_behaviors: false` turns this off.
- **At `stop()`**, the bridge puts back the state it found at `start()`; `state.restore_at_stop: false` leaves the robot as it is.
- **Autonomous Life is off while the bridge runs.** `start()` disables it (NAOqi then rests the robot) before it applies the `state` block, and `stop()` gives it back with the rest of the state found. The bridge drives the robot alone: no verb, field or server command sets Autonomous Life, and `read_state()` reports it ([configuration.md](configuration.md#state-the-robots-state)).
- **`set_autonomous_ability`** on an ability the robot lacks raises `NotSupportedError`.

## The behavior catalog

At `connect()` the bridge reads the robot's installed packages and classifies them into four catalogs. The getters are synchronous and return `[]` before the first `connect()`:

| Getter | Returns | What qualifies |
|---|---|---|
| `get_dance_behaviors()` | `list[BehaviorInfos]` | a behavior tagged `dance`, or whose description (or, for one a user may launch, its package's) names a dance |
| `get_expressive_reaction_types()` | `list[str]`: `Happy`, `Proud`, `Laugh`, `Sad`, `Surprised`, `Angry`, `Excited`, `Bored`, `Embarrassed`, `Disappointed`, `Hey`, `Victory`, `Exhausted`, `Hurt`, `Sorry`, `Curious`, `HeadTouched` | the `animations` package's standing emotions, by tag; `HeadTouched` from the `dialog_touch` package |
| `get_body_action_behaviors()` | `list[BehaviorInfos]`: `UpLArm`, `OpenBothHands`, `LookUp`, … | the `dialog_move_arms`, `dialog_move_hands` and `dialog_move_head` packages |
| `get_app_behaviors()` | `list[BehaviorInfos]` | a behavior a user may launch (its manifest's `userRequestable`, else the package's root behavior: a Pepper's `seeandlisten/main`), not a background (`solitary`) activity, of a package that isn't a system or dialog package, nor a dance |

```python
@dataclass
class BehaviorInfos:
    id: str                          # what the catalog verbs take
    behavior_name: str               # Naoqi's name, what run_behavior takes
    localized_name: LocalizedString  # en_US, fr_FR
    description: str
```

`dance(id)`, `body_action(id)` and `run_app(id)` run the entry's behavior; `expressive_reaction(type)` picks a **random** behavior of that type. An unknown id or type raises `ValueError` naming the known ones, so an agent corrects itself without another lookup.

**What's running.** While a catalog verb runs, its item shows in `current_dances`, `current_body_actions`, `current_apps` (tuples of ids) and `current_expressive_reactions` (type → the behavior playing); `current_behaviors` lists every behavior `run_behavior` is running, the catalog verbs' included. They are snapshots, cleared when the run ends, fails, or has been stopped.

**Stopping.** The stop verbs are meant to be called concurrently with the verb they stop, from another task. `stop_dance(id)` and its siblings raise `NotPlayingError` for an item that isn't playing; they return once the behavior has stopped, re-sending the stop if Naoqi hadn't started the behavior yet when the first one arrived.

### Exclusive items

The config's `exclusive` block names the behaviors that play alone, by kind of the catalog or by their Naoqi names, for a behavior that speaks by itself, such as an app ([configuration.md](configuration.md#exclusive-behaviors-that-play-alone)). Nothing is exclusive by default.

- **While one plays**, every verb that speaks or moves raises `BusyError` naming it, before anything is sent: `dance: app 'follow-me' is playing and runs alone; stop it or wait for it to end`. That includes `rest`: stopping the item is how to end it.
- **Still allowed**: every stop verb (`stop_app`, `stop_dance`, …, `stop_say`, `stop_behavior`, `stop_awareness`), `set_breathing_enabled(False, …)`, `set_tts_language`, `set_volume`, `set_autonomous_ability(…, False)`, `apply_state` of only such fields, `read_state`, `set_face_detection`, `set_people_perception`. Cancelling the task that started the item stops it too.
- **It starts alone**: while the bridge has a `say`, a posture move or a behavior in flight, the item's verb raises `BusyError` (`run_app: app 'follow-me' runs alone, and the robot is speaking; start it once nothing else runs`). It never waits for its turn.
- **`is_exclusive(kind, item_id)`** says whether a catalog item plays alone (`kind` one of `app`, `dance`, `reaction`, `body_action`), for showing the catalog. A reaction type plays alone when every behavior of it is named.
- **Checks in order**: `NotRunningError`, then bad input (`ValueError`, `NotSupportedError`), then `BusyError`, then `MotorsOffError`.

## Streams

The robot's data comes back out through these streams, each in the shape its data calls for: an **event** for occurrences where every one matters (touch), an **observable** for a state where only the latest matters (posture, joints, camera and depth frames, the perception reports), a **subscriber ring** for a continuous signal every consumer needs whole (audio). Each has any number of consumers; none is a callback into Naoqi's threads. Touch and posture are always on; joints, audio, the cameras and the depth camera are subscribed on the robot only when the config enables them, and their API raises `BridgeError` otherwise ([configuration.md](configuration.md#streams-what-the-bridge-subscribes-to-on-the-robot)).

| Stream | Property | Type |
|---|---|---|
| touch | `on_touch` | `Event[TouchEvent]` |
| posture | `posture` | `Observable[PostureState \| None]` |
| joints | `joints` | `Observable[JointsState \| None]` |
| audio | `audio_input(*, preroll_s=0.0)`, `mic` | an `AsyncIterator[bytes]` per call; the `MicFeed` behind them |
| cameras | `cameras["top"]`, `cameras["bottom"]` | `CameraFeed` |
| depth camera | `depth_camera` | `DepthCameraFeed` |
| perception | `faces`, `people`, `awareness` | `Observable[FaceReport]`, `Observable[PeopleReport]`, `Observable[AwarenessReport]` ([Perception](#perception)) |

**Event.** `on_touch.subscribe(handler)` / `unsubscribe(handler)`; handlers are plain functions called on the event loop, in subscription order, each isolated from the others' exceptions.

**Observable.** `.value` reads now; `await .wait_for(predicate)` returns the current value when the predicate holds for it, else the first published value that does; `async for v in .changes()` yields each value published from the moment the iterator is first driven (not the current one), latest-wins: a slow consumer skips to the newest. `changes(every=True)` yields every published value in order instead, up to the observable's `history`: the perception observables keep `CHANGE_HISTORY` (64), so a consumer that acts on each arrival misses none through a slow step of its own; the others keep 1.

**Audio.** Every `audio_input()` call is a subscriber of its own over the one microphone feed: any number at once, a recognizer, a wake-word detector, a recorder, each receiving every chunk in order at its own pace, as `bytes` of int16 little-endian mono PCM at `mic.sample_rate` (16000). The feed keeps the last 200 chunks (about 17 s on a robot): `preroll_s` starts a subscriber up to that far in the past, so a recognizer started by a wake word hears the sentence that woke it; a subscriber that falls further behind loses the chunks it missed, logged as a warning, without slowing the others. `mic.latest()` is the newest `MicChunk` for a level meter; the iterator ends when the session stops.

**Cameras.** Both feeds exist from construction, enabled or not. `latest()` is the newest `CameraFrame`, or `None` before the first one, outside a session or for a disabled camera; `async for frame in .frames()` follows each new frame, latest-wins, so a slow consumer skips frames rather than lagging, and ends with the session; `await .wait_for(predicate)` returns the first frame that matches. Frames are pulled at the configured `fps`, so a frame is at most one period old.

**Depth camera.** A Pepper 1.8a's 3D sensor, behind its eyes, as a feed of its own beside `cameras` ([specs/depth_camera.md](../../specs/depth_camera.md)): the same `latest()`, `frames()` and `wait_for`, with `DepthFrame`s. Its `depth` is a `(height, width)` `uint16` array of millimetres along the optical axis, 0 where the sensor has no reading (windows in daylight, dark or glossy surfaces: about a third of a living room). It has no `image`, so nothing that expects a picture takes it for one. With `camera_transform` and `fov`, a pixel becomes a point in the robot's frame. `connect()` raises `NotSupportedError` when the config enables it on a robot without one (a NAO, a Pepper 1.8), before anything is subscribed ([Capabilities](#capabilities)).

### The values

```python
@dataclass(frozen=True)
class TouchEvent:
    part: TouchPart        # "FrontTactilTouched" | "MiddleTactilTouched" | "RearTactilTouched"
    touched: bool

@dataclass(frozen=True)
class PostureState:
    posture: str           # Naoqi's: "Stand", "Sit", "Crouch", "StandInit", "LyingBack", …, "Unknown"
    family: str            # Naoqi's: "Standing", "Sitting", "Crouching" (2.8; "Standing" on 2.1), …
    moving: bool           # a bridge verb (stand_up, sit_down, rest) is moving the robot
    moving_to: str | None  # that move's target ("Stand", "Sit"), None for rest
    ts: float              # monotonic clock

@dataclass(frozen=True)
class JointsState:
    names: tuple[str, ...]    # Naoqi's "Body" joint names, 26 on a Nao
    angles: tuple[float, ...] # radians, same order
    ts: float

@dataclass(frozen=True)
class MicChunk:
    seq: int                  # 0, 1, 2, … per feed
    ts: float                 # arrival, monotonic clock
    data: bytes               # int16 LE PCM as Naoqi pushed it
    channels: int
    samples_per_channel: int

@dataclass(frozen=True)
class CameraFrame:
    frame_id: int
    ts: float                          # arrival, monotonic clock
    camera: Camera                     # "top" | "bottom"
    width: int
    height: int
    data: bytes                        # BGR, 3 bytes per pixel, row-major (the bridge converts Naoqi's YUV422)
    naoqi_ts: float                    # Naoqi's capture time, on the robot's clock
    camera_transform: tuple[float, ...]  # row-major 4x4, camera -> FRAME_ROBOT, at the pull
    fov: tuple[float, float]           # horizontal, vertical, radians
    image: np.ndarray                  # property: (height, width, 3) BGR, a read-only view of data

@dataclass(frozen=True)
class DepthFrame:
    frame_id: int
    ts: float                          # arrival, monotonic clock
    width: int
    height: int
    data: bytes                        # uint16 little-endian millimetres, 0 = no reading, row-major
    naoqi_ts: float                    # Naoqi's capture time, on the robot's clock
    camera_transform: tuple[float, ...]  # row-major 4x4, sensor -> FRAME_ROBOT, at the pull
    fov: tuple[float, float]           # horizontal, vertical, radians
    depth: np.ndarray                  # property: (height, width) uint16, a read-only view of data
```

**Posture is Naoqi's, movement is the bridge's.** `posture` and `family` are what Naoqi's posture manager reports, whatever moved the robot: a verb, a dance, a fall. `moving` is set while `stand_up`, `sit_down` or `rest` run and cleared with a fresh read when they return. While `moving`, `posture` is Naoqi's nearest-posture guess and can name anything; wait for `not moving` for a settled one. `None` outside a session, or when the posture couldn't be read at `start()`.

## Perception

What the robot perceives of the people in front of it, from Naoqi's own modules running on the robot ([specs/perception.md](../../specs/perception.md)); [../guides/perception.md](../guides/perception.md) is the guide, with a complete program. The names are Naoqi's: a **face** is in the camera image now, a **person** is someone present with an id that lasts while they are perceived, an **identity** is who a face or person is when known.

```python
bridge.faces.value        # FaceReport: faces (face_id, alpha, beta, size_x, size_y, distance, identity, score),
                          #   camera, camera_pose, naoqi_ts, ts, active, source
bridge.people.value       # PeopleReport: people (person_id, visible, distance, yaw, pitch,
                          #   position_robot, position_world, …, identity), arrived, left,
                          #   identified, ts, active, source
bridge.awareness.value    # AwarenessReport: running, engagement_mode, tracking_mode,
                          #   engaged_person_id, tracked_person_id, ts, active
```

- **Off by default.** `faces` and `people` report only while their switch is on (the `perception` block, or `set_face_detection` / `set_people_perception`); otherwise, and outside a session, `active` is `False`, which means "unknown", not "nobody". `awareness` is always on in a session.
- **Published on what matters.** `faces` wakes its subscribers when a face enters or leaves the image or is recognised, never on a face moving; `people` when someone arrives or leaves; `awareness` when the person followed changes. Fresh positions are in `.value` meanwhile.
- **Arrivals and departures.** `arrived` holds the ids that joined `people` on this report, `left` the `PersonDeparture(person_id, reason)` of those who left: `"left"` when Naoqi forgot them (on a Nao, 2 s after their face when the spot they stood on is in view and empty, 10 s when they may only be hidden), `"reset"` when Naoqi emptied its population, `"stopped"` when the bridge stopped reading. Both are non-empty only on the report that published them; read `people.changes(every=True)` to see each.
- **A face's distance is an estimate**: Naoqi gives angles and an angular size, and `Face.distance` assumes a face 0.20 m tall (`FACE_HEIGHT_M`), so a child reads farther.
- **A person is a track, not an identity**: Naoqi may give someone who walked out of view and back a new id. `identity` stays `None` for now with Naoqi as the source; a face Naoqi recognises carries its label in `Face.identity`.
- **`source`** is `"naoqi"`: a client's own perception will feed the same reports later.
- **Basic awareness** is Naoqi's, on the robot ([specs/awareness.md](../../specs/awareness.md)): `start_awareness()` lets it choose whom to follow from its stimuli (people, sound, movement, touch); `start_awareness(person_id=7)` has it engage person 7, held best with `engagement_mode="FullyEngaged"`: `tracked_person_id` turning to 7 confirms it, since Naoqi's own answer to the request is unreliable (a Nao answers `True`, the sims `False`); with people perception on, an id `people` doesn't hold is a `ValueError`; called while it runs, it changes the modes or the person in place, and back to automatic from an engaged person restarts it, since Naoqi can't disengage. `stop_awareness()` stops it; at `stop()` the bridge puts it back as it found it at `start()` (stopped, or running in its modes), unless `state.restore_at_stop` is off; the config's `state.awareness` starts or stops it at `start()` ([configuration.md](configuration.md#state-the-robots-state)). `engagement_mode` is `Unengaged` (any stimulus takes it away), `SemiEngaged` (it glances and comes back) or `FullyEngaged`; `tracking_mode` is `Head`, `BodyRotation`, `WholeBody` or `MoveContextually`. `bridge.awareness` says whether it runs and in which modes (read at `start()` and after each verb: a change made by Autonomous Life shows at the next one), whom you asked for (`engaged_person_id`, back to `None` once that person leaves `people` or awareness moves on to someone else: on a Nao a person moving around comes back under a new id) and whom it follows (`tracked_person_id`, live). No motors check: with the motors off it still reports, the head doesn't move.

```python
async with NaoqiBridge(config) as bridge:
    await bridge.set_people_perception(True)
    async for report in bridge.people.changes(every=True):
        for person_id in report.arrived:
            await bridge.say("Hello!")
```

## Errors

| Error | Raised for |
|---|---|
| `ConfigError(ValueError)` | A config that doesn't load: the message names the key path |
| `RobotConnectionError` | `connect()` (and a `start()` that connects): the robot can't be reached within `connect_timeout_s`, no `qi` on this platform, a sim that can't be started or borrowed (naoqi-sim's message, saying what to do, chained) |
| `BridgeError(RuntimeError)` | The base of the bridge's own errors; raised as such for a double `connect()` or `start()` and for a disabled stream's API |
| `NotRunningError(BridgeError)` | A verb, `audio_input()` or `frames()` on a bridge that isn't running |
| `NotConnectedError(NotRunningError)` | The same on a bridge that isn't even connected, and the reads there: `robot`, `robot_info`, `capabilities`, `is_awake()`. Caught by `except NotRunningError` |
| `MotorsOffError(BridgeError)` | A verb that moves the body while the motors are off: call `wake_up()` first |
| `BusyError(BridgeError)` | A verb that speaks or moves while an exclusive catalog item plays, or an exclusive item started while something else is in flight ([Exclusive items](#exclusive-items)). Nothing was sent |
| `NotPlayingError(BridgeError)` | A catalog stop verb for an item that isn't playing |
| `NotSupportedError(BridgeError)` | What the robot can't do by its make: `sit_down` on a Pepper, which has no Sit posture; `connect()` with a stream it can't serve; switching on perception or awareness it lacks ([Capabilities](#capabilities)); `set_autonomous_ability` for an ability its NAOqi lacks. Nothing was sent |
| `CommandFailedError(BridgeError)` | The robot failed the command: Naoqi's exception, chained as `__cause__`; or a posture not reached |
| `ViewerError(BridgeError)` | `connect()` couldn't launch the viewer: no display, no meshes, a timeout (naoqi-viewer's message chained) |
| `ValueError` | A catalog id or reaction type the catalog doesn't hold, or a reaction type with no behavior installed (the message lists the known ones); a volume or ability out of range |

So `except (BridgeError, ValueError)` catches every expected verb failure, and that is what both servers do to turn a failure into a readable reason for their client.

## Cancellation

Cancelling the task that awaits a verb is the one way to interrupt it, whether the cancel comes from `task.cancel()`, an `asyncio.timeout`, a `TaskGroup` unwinding or a server dropping a client. Every verb honors it, and a cancelled verb guarantees three things:

1. **The effect stops with the verb.** What it started on the robot has stopped before the `CancelledError` reaches you: the robot is silent, the move has stopped, the behavior has ended.
2. **The cancel returns in bounded time.** The stop is normally one short Naoqi call; the bridge re-sends it every 0.5 s if the behavior hadn't started yet when the first stop arrived, up to 4 s in all, then gives up with a warning. Measured on a Nao v5: a `say` stops in about 0.5 s, a dance in 1 to 3 s, a stand-up in about 3 s.
3. **The session stays usable.** Only that verb's effect is undone: the motors, the eyes, breathing and the streams stay as they were, and the next verb works at once. A cancelled behavior goes further: what it changed is put back, as when it ends on its own ([The robot's state](#the-robots-state)), and the cancel returns once that's done.

It is not a rewind: what was already spoken was heard, and a move or a dance stops where the cancel caught it. The instant verbs return at once on a cancel and their command still completes; what lasts beyond them is a mode its counterpart verb switches back. The stream iterators end when their task is cancelled.

```python
async with asyncio.timeout(10):
    await bridge.dance("eagle-dance")   # stopped after 10 s, then TimeoutError
```

## The escape hatch

`bridge.robot` is the robot the bridge drives, while connected (the bridge sends nothing to it until `start()`; what you send is yours): on `real` and `sim` a `RealNaoqiRobot` holding the `qi` session, on `fake` the `FakeNaoqiRobot` whose recorded commands a test asserts on ([../guides/testing.md](../guides/testing.md)). Its methods are the blocking slice of Naoqi the bridge consumes ([specs/robot.md](../../specs/robot.md)), in Naoqi's units and names; call them off the event loop.
