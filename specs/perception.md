---
code:
  - src/naoqi_bridge/perception.py
  - src/naoqi_bridge/bridge.py
  - src/naoqi_bridge/config.py
  - src/naoqi_bridge/robot.py
  - src/naoqi_bridge/real_robot.py
  - src/naoqi_bridge/fake_robot.py
  - src/naoqi_bridge/testing/capabilities.py
tests:
  - tests/test_perception.py
  - tests/test_real_robot.py
  - tests/test_config.py
  - tests-e2e/test_live_perception.py
---

# Perception: the faces in view, the people present, the person followed (`perception.py`)

**Status:** Implemented

## Purpose

What the robot perceives of the people in front of it, as three observables ([observable.md](observable.md)) a caller reads at any time and subscribes to:

| Observable | Answers | Fed by (NAOqi) |
|---|---|---|
| `bridge.faces` | which faces the camera sees now | `ALFaceDetection` and its `FaceDetected` event |
| `bridge.people` | who is in front of the robot, and who arrived or left | `ALPeoplePerception`: its events and its `PeoplePerception/Person/<id>/…` keys |
| `bridge.awareness` | whether basic awareness runs, in which modes, whom the bridge asked for and whom it follows | `ALBasicAwareness`: `HumanTracked`, `HumanLost`, and its state, read |

The names follow NAOqi's own perception API, so a reader of NAOqi's documentation finds the same words, and NAOqi's split between them:

- a **face** is in the current camera image;
- a **person** is someone present, with an integer id that lasts while they are perceived, visible or not, and is not reused;
- an **identity** is who a face or person is, when known: an opaque key (a name a face was learnt under, a client recognizer's key);
- a **user**, in NAOqi's sense (`ALUserSession`: an identity that persists across visits, with a session and data), is not modelled.

Today every report comes from NAOqi's modules, running on the robot: the bridge subscribes to them and translates what they publish, which costs a few hundred bytes an update and no camera stream. A client's own perception (its detectors and recognizer, over the camera frames, [camera.md](camera.md)) is the next step: it will feed the same observables, which is why every report says where it came from (`source`, "Sources" below).

## Core concepts / Decided

### The faces: `bridge.faces`

```python
@dataclass(frozen=True)
class Face:
    face_id: int                  # ALFaceDetection's id for the face
    alpha: float                  # horizontal angle of the face's centre in the camera's frame, rad, + left
    beta: float                   # vertical angle, rad, + down (NAOqi's conventions)
    size_x: float                 # angular width, rad
    size_y: float                 # angular height, rad
    distance: float               # from the camera along its line of sight, m, estimated from size_y
    identity: str | None = None   # the label the face was learnt under, when recognised
    score: float = 0.0            # the recognition score behind `identity`, 0 to 1

@dataclass(frozen=True)
class FaceReport:
    faces: tuple[Face, ...]       # by face_id
    ts: float                     # time.monotonic() when the bridge received it; 0.0 before any
    naoqi_ts: float               # NAOqi's timestamp of the image, seconds on the robot's clock
    camera: Camera | None         # the camera the faces were found in; None before any
    camera_pose: tuple[float, ...]  # the camera's pose in FRAME_ROBOT, (x, y, z, wx, wy, wz); () before any
    active: bool                  # face detection runs for the bridge. False means "unknown", not "nobody"
    source: PerceptionSource = "naoqi"
```

- **From `FaceDetected`**, whose value is `[TimeStamp, [FaceInfo..., Time_Filtered_Reco_Info], CameraPose_InTorsoFrame, CameraPose_InRobotFrame, Camera_Id]`, each `FaceInfo` `[[0, alpha, beta, sizeX, sizeY], [faceID, scoreReco, faceLabel, …]]`. `identity` is `faceLabel` when it is a non-empty string, else `None`. The landmarks and the time-filtered recognition summary are not carried. An empty value (`[]`, NAOqi's "the faces are gone") is a report with no faces.
- **Angles, not pixels.** NAOqi reports a face as angles in the camera's frame, which hold whatever the resolution; with the camera's field of view a consumer maps them to the image ([camera.md](camera.md) "The frame") and with `camera_pose` to the robot's frame.
- **A distance, estimated.** NAOqi gives a face no distance. The bridge estimates it from the angular height, for a face `FACE_HEIGHT_M = 0.20` m tall: `distance = FACE_HEIGHT_M / (2 tan(size_y / 2))`, the estimate NAOqi's people perception makes from a face too (naoqi-sim's uses the same height). It is a guess about the face's real size: a child's face reads farther, a head turned away nearer or farther. On a Nao a face 0.21 rad tall gave 0.95 m where NAOqi's people perception put the person at 1.03 m (one measurement, NAOqi 2.1.4.13). With the angles and `camera_pose` it places the face in FRAME_ROBOT.
- **Published on a change of who is in view.** Every event `update`s the report; it is `set` when the set of `face_id`s changes, when a face's `identity` changes, and when `active` flips. So `faces.changes()` wakes on a face entering or leaving the image, a face recognised, detection starting or stopping, never on a face moving. NAOqi filters the faces itself; the bridge adds no debounce.

### The people: `bridge.people`

```python
@dataclass(frozen=True)
class Person:
    person_id: int                # ALPeoplePerception's id
    visible: bool                 # IsVisible: seen now
    distance: float               # Distance, m: from the robot's camera
    yaw: float                    # AnglesYawPitch, rad
    pitch: float
    position_robot: tuple[float, float, float]   # PositionInRobotFrame: the head, m
    position_world: tuple[float, float, float]   # PositionInWorldFrame
    present_since: float          # PresentSince, s
    not_seen_since: float         # NotSeenSince, s
    face_detected: bool           # IsFaceDetected (False when NAOqi has not said)
    real_height: float            # RealHeight, m
    identity: str | None = None   # who they are, when known

class PersonDeparture(NamedTuple):
    person_id: int
    reason: Literal["left", "reset", "stopped"]

@dataclass(frozen=True)
class PeopleReport:
    people: tuple[Person, ...]            # by person_id
    arrived: tuple[int, ...]              # ids that joined `people` on this report
    left: tuple[PersonDeparture, ...]     # people who left on this report
    identified: tuple[int, ...]           # people present whose identity became known on this report
    ts: float                             # time.monotonic() of the read; 0.0 before any
    active: bool                          # people perception runs for the bridge; False is "unknown"
    source: PerceptionSource = "naoqi"
```

- **From NAOqi's population.** `PeoplePerception/PopulationUpdated`, `JustArrived`, `JustLeft` and `PopulationReset` each prompt a read of the population: `PeoplePerception/PeopleList`, then each person's keys in one `ALMemory.getListData` (`robot.read_people()`). Reads are coalesced: one in flight at a time, and one more after it when events came meanwhile, so the report follows NAOqi's 5 Hz without queueing.
- **Arrivals and departures come from the population itself**, by comparing a read with the last: an id in this read and not the last is in `arrived`, an id in the last and not this one is in `left`. So `arrived` and `left` always agree with `people`, whatever order NAOqi's events arrive in. The reason is `"left"` for a person NAOqi forgot (below); `"reset"` when NAOqi emptied its population (`PopulationReset`: `resetPopulation()`, or its last subscriber left); `"stopped"` when the bridge stopped reading (the switch off, the session's end).
- **`identified`** lists the people present whose `identity` was set on this report, at most once per person; a person who arrives already identified is in `arrived` only. With NAOqi as the source `identity` stays `None` today: NAOqi recognises faces, not people, and does not say which person a face belongs to (open question 1).
- **Published on presence only.** The report is `set` on an arrival, a departure, an identification or an `active` flip, and `update`d on every other read (fresh positions and distances for a reader of `value`). `arrived`, `left` and `identified` are non-empty only on the report that published them. A client that acts on each arrival and departure reads `people.changes(every=True)`, which keeps up to `CHANGE_HISTORY` reports ([observable.md](observable.md)).
- **When NAOqi forgets a person.** Measured on a Nao (NAOqi 2.1.4.13, default timeouts, head still, awareness off): a person leaves `VisiblePeopleList` (`visible` false) about 0.3 s after their face is last seen, at the next detections. Then:
  - **the spot they stood on in the camera's view, and empty** (they stepped sideways, their last position still about 23° off the camera's axis): forgotten after `TimeBeforeVisiblePersonDisappears`, 2.0 s after their face was last seen;
  - **still there, face hidden** (hands over the face, standing in place): forgotten after `TimeBeforePersonDisappears`, 10.0 s. NAOqi does not drop someone who may only be hidden.
  - **their last position outside the camera's view** (the head turned away, or the person walked out of the field of view): unmeasured.
  With awareness running, the head turns to where the person was last seen, which keeps that spot in view: a person who stepped away was forgotten about 1 s after their face (one measurement).
- **What NAOqi's population is.** One person per face NAOqi tracks, within `MaximumDetectionRange` (3.5 m by default). A person NAOqi loses and finds again may come back under a new id (measured on a Nao v5: a person walking from 0.8 to 1.3 m got three ids; on NAOqi 2.1.4.13 with awareness turning the head, a person moving side to side in view was gone and back under a new id within 3 s). A person is a track, not an identity.

### Basic awareness: `bridge.awareness`

NAOqi's `ALBasicAwareness` turns the robot toward people and other stimuli (sound, movement, touch), on the robot. The bridge starts and stops it, can ask it to engage a given person, and reports what it does; it does not choose whom to look at itself.

```python
type EngagementMode = Literal["Unengaged", "SemiEngaged", "FullyEngaged"]
type TrackingMode = Literal["Head", "BodyRotation", "WholeBody", "MoveContextually"]

@dataclass(frozen=True)
class AwarenessReport:
    running: bool                    # awareness runs, as NAOqi answered
    engagement_mode: str | None      # NAOqi's; None before a read
    tracking_mode: str | None
    engaged_person_id: int | None    # whom start_awareness asked for, until they are gone; None: awareness chooses
    tracked_person_id: int | None    # whom awareness follows (HumanTracked); None: nobody
    ts: float                        # time.monotonic() of the last change; 0.0 before any
    active: bool                     # the bridge listens to awareness (inside a session)
```

```python
await bridge.start_awareness(engagement_mode="Unengaged", tracking_mode="Head", person_id=None)
await bridge.stop_awareness()
```

- **`start_awareness`** sets the two modes and starts awareness (`setEngagementMode`, `setTrackingMode`, `startAwareness`); called while it runs, it changes them in place. With `person_id` (a `Person.person_id`) it then asks awareness to engage that person (`engagePerson`), which the report records as `engaged_person_id`. Without `person_id` awareness chooses whom to follow from its stimuli.
- **NAOqi's answer is no verdict.** `engagePerson` returns a boolean. A Nao answers `True` for a person present with awareness running, and follows them within 0.2 s (measured on a Nao, NAOqi 2.1.4.13); the 2.1 and 2.8 sims answer `False` in the same case with nothing in NAOqi's log, and engage the person all the same. Its one explained `False` is awareness not running (`BasicAwareness is not started`), which `start_awareness` rules out by starting it first. So the bridge does not raise on it: it logs it and records the request, and `tracked_person_id` confirms. What the bridge refuses itself, before anything reaches the robot, is a person `bridge.people` does not hold while people perception runs (`ValueError` naming those present); with it off, the id is NAOqi's to know.
- **Back to automatic.** NAOqi has no call to disengage a person, so `start_awareness()` without `person_id` while one is engaged stops awareness and starts it again, which lets it choose afresh. The restart is brief, and the head may move.
- **The modes.** The engagement mode is how long awareness stays on someone: `Unengaged`, any new stimulus can take it away; `SemiEngaged`, it glances at new stimuli and comes back; `FullyEngaged`, it ignores them until it loses the person: with `person_id`, the closest to holding one person. The tracking mode is how it follows them: the `Head`, the head and a `BodyRotation`, the `WholeBody` without rotating, or `MoveContextually` (small steps toward or away). An unknown mode is a `ValueError` naming the known ones, before anything reaches the robot.
- **`stop_awareness`** stops it (`stopAwareness`); the report then follows nobody, since NAOqi may not say so.
- **No motors check**: these are mode switches. With the motors off, awareness still reports whom it would follow; the head does not move.
- **Whom it follows** comes from `ALBasicAwareness/HumanTracked` (the person's id, `-1` for nobody) and `HumanLost` (nobody), followed live; the id is a `Person.person_id`, so a client finds the person on `bridge.people` when people perception runs. `tracked_person_id` is what awareness actually does; `engaged_person_id` is the bridge's request, and it ends with the person:
  - **The person engaged leaving ends it.** When they leave `bridge.people` as `"left"` or `"reset"`, NAOqi has forgotten them and awareness no longer holds them: `engaged_person_id` turns `None`. Leaving as `"stopped"` (the bridge no longer reading people) keeps it.
  - **Awareness moving on ends it.** Once awareness has followed the person engaged, following someone else (a `HumanTracked` with another id) ends it too, which tells it when people perception is off. A `HumanTracked` before awareness first followed them is a leftover of the earlier choice and keeps it; losing everyone (`HumanLost`, `-1`) keeps it too, as awareness may find them again.
  - Otherwise it stays until the next `start_awareness` or `stop_awareness`. On a Nao this matters: a person moving in front of the robot is lost and comes back under a new id within seconds (measured: engaged as 151, gone 3 s later, back as 166, which `FullyEngaged` awareness then followed).
- **Running and the modes are read, not followed.** NAOqi signals no change of them, so the bridge reads them (`isAwarenessRunning`, `getEngagementMode`, `getTrackingMode`) at `start()` and after each of its verbs. A change made outside the bridge (Autonomous Life, another client) shows at the bridge's next read.
- **The report is always on in a session, with no switch**, like posture: listening to two events and three reads cost the robot nothing. Awareness itself runs only when asked: by `start_awareness`, or at `start()` by the `awareness` block (below).
- **A session's awareness ends with it.** When awareness was not running and this session started it (with `start_awareness` or the `awareness` block), `stop()` stops it, so the head doesn't go on following people after the bridge is gone. Awareness that was running before the session (Autonomous Life, another client) is left running, in whatever modes the session left it; `stop_awareness` during the session hands that back to nobody, so `stop()` doesn't stop it again.
- **Published on a change** of any field but `ts`.

### Verbs

| Verb | What it does |
|---|---|
| `set_face_detection(enabled)` | Subscribes the bridge to `ALFaceDetection` (or unsubscribes it) and follows `FaceDetected`; `bridge.faces` turns active, or publishes its inactive value |
| `set_people_perception(enabled)` | The same for `ALPeoplePerception` and `bridge.people`; turned off, everyone present leaves as `"stopped"` |
| `start_awareness(engagement_mode=, tracking_mode=, person_id=)` / `stop_awareness()` | Basic awareness ("Basic awareness" above) |

- They are instant verbs ([bridge.md](bridge.md) "Cancellation"): mode switches, no motors check. On a stopped bridge they raise `NotRunningError`.
- **What subscribing costs.** NAOqi's extractors process frames only while they have subscribers. The bridge subscribes as `NaoqiBridgeFaces` and `NaoqiBridgePeople` at `PERCEPTION_PERIOD_MS = 200` ms, awareness's own rate; it first unsubscribes those names, which a bridge that died may have left behind. When awareness runs it subscribes to people perception too, so NAOqi's population may change without the bridge subscribed: `bridge.people` reports only while the bridge's own switch is on, so `active` keeps its meaning.
- **The switches last the session**: each session starts from the config (below).

### Sources

```python
type PerceptionSource = Literal["naoqi"]
```

Every report carries `source`. Today it is always `"naoqi"`. A client's own perception will add `"client"`: a client that runs its own detectors and recognizer (over `bridge.cameras`, or a faster stream from the robot) will either set people's identities on NAOqi's population, or replace NAOqi's modules and publish its own people, which basic awareness then follows. The reports keep their shape either way, so a consumer written against NAOqi's perception keeps working; only `source` changes. That design is its own spec.

### Config: the `perception` block

```json
"perception": {
  "faces":  { "enabled": false },
  "people": { "enabled": false }
}
```

```python
@dataclass
class PerceptionModuleSettings(JsonConfig):
    enabled: bool = False

@dataclass
class PerceptionSettings(JsonConfig):
    faces: PerceptionModuleSettings = field(default_factory=PerceptionModuleSettings)
    people: PerceptionModuleSettings = field(default_factory=PerceptionModuleSettings)
```

- Off by default: subscribing makes the robot process its camera, which the default config never asks for.
- A block of its own, beside `streams`, because its switches also have verbs and because each one starts processing on the robot, where a stream only reads what NAOqi already produces.
- Awareness, which moves the robot, has a block of its own (below).

### Config: the `awareness` block

```json
"awareness": { "enabled": false, "engagement_mode": "Unengaged", "tracking_mode": "Head" }
```

```python
@dataclass(frozen=True)
class AwarenessSettings(JsonConfig):
    enabled: bool = False
    engagement_mode: EngagementMode = "Unengaged"
    tracking_mode: TrackingMode = "Head"
```

- **`enabled`** starts basic awareness at `start()` in the two modes, as `start_awareness(engagement_mode=…, tracking_mode=…)` would; the modes apply only then. Off by default: awareness moves the robot, which the default config never does.
- **A block of its own, beside `perception`**, not inside it: `perception`'s switches make the robot sense, awareness makes it act (the head, and with `BodyRotation`, `WholeBody` or `MoveContextually`, the body); and NAOqi's awareness subscribes to people perception itself, whatever `perception.people` says.
- An unknown mode is a `ConfigError` naming the key and the known modes. With the motors off, awareness starts all the same and the head does not move (no motors check, as for the verb).

### Lifecycle

- **`start()`**, after the posture and before the mic and camera feeds: subscribes awareness's two events (a failure is logged and leaves `bridge.awareness` inactive, as for posture), then each perception module the config enables (a failure is logged and leaves that observable inactive), then starts awareness when the `awareness` block enables it (a failure is logged and leaves awareness as it was).
- **`stop()`**, before the feeds: stops awareness when this session started it ("A session's awareness ends with it"), then unsubscribes everything; `bridge.faces` and `bridge.people` publish their inactive values (the people present leaving as `"stopped"`), `bridge.awareness` publishes its inactive value.
- **The observables belong to the bridge** and outlive its sessions, as `bridge.posture` does.
- **NAOqi's callbacks** arrive on NAOqi's threads and are marshalled onto the loop; a callback after the switch went off is dropped.

### The seam ([robot.md](robot.md))

```python
@dataclass(frozen=True)
class PersonRead:                 # one person's keys, in NAOqi's terms
    person_id: int
    visible: bool
    distance: float
    yaw: float
    pitch: float
    position_robot: tuple[float, float, float]
    position_world: tuple[float, float, float]
    present_since: float
    not_seen_since: float
    face_detected: bool
    real_height: float

class NaoqiRobot(Protocol):
    def subscribe_faces(self, callback: FacesCallback) -> None: ...       # extractor + FaceDetected
    def unsubscribe_faces(self) -> None: ...
    def subscribe_people(self, callback: PeopleCallback) -> None: ...     # extractor + its 4 events
    def unsubscribe_people(self) -> None: ...
    def read_people(self) -> list[PersonRead]: ...
    def subscribe_awareness(self, callback: AwarenessCallback) -> None: ...  # HumanTracked, HumanLost
    def unsubscribe_awareness(self) -> None: ...
    def start_awareness(self, engagement_mode: str, tracking_mode: str) -> None: ...
    def stop_awareness(self) -> None: ...
    def read_awareness(self) -> AwarenessRead: ...    # (running, engagement_mode, tracking_mode)
    def engage_person(self, person_id: int) -> bool: ...
```

- `RealNaoqiRobot`: an extractor subscription is `unsubscribe(name)` (its error ignored), then `subscribe(name, PERCEPTION_PERIOD_MS, 0.0)`; the events are `ALMemory` subscribers, as for posture. `read_people` reads `PeoplePerception/PeopleList` (a missing key is an empty population), then the person keys of every id in one `getListData`; a person whose keys are already gone (they left between the two calls) is skipped.
- The callbacks receive NAOqi's values as they are (`FaceDetected`'s nested lists, an id); `perception.py` parses them, so the fake and the real robot share the parser.
- `FakeNaoqiRobot` records the subscriptions and lets a test act as NAOqi: `emit_faces(faces, camera)` raises `FaceDetected` with NAOqi's format, `people` holds the population `read_people` returns, `people_event(key, value)` raises a population event, `awareness_event(key, value)` an awareness one; `awareness` is awareness's state (stopped at boot, `Unengaged`, `Head`), which `start_awareness` and `stop_awareness` change; `engage_person` succeeds for an id in `people` while awareness runs.

### Testing

**Fast tier** (`tests/test_perception.py` on the fake, `tests/test_real_robot.py` on the stub `qi`):

- `FaceDetected` values parse into faces with their angles, size, label and score; the empty value is no faces; the recognition summary is not taken for a face.
- `bridge.faces`: inactive outside a session and with the switch off; active once switched on; `set` on a face entering, leaving or recognised, `update` on a face moving; inactive again when switched off and at `stop()`.
- `bridge.people`: an arrival on the read that shows a new person, its departure as `"left"` on the read without them, `"reset"` after `PopulationReset`, `"stopped"` when switched off and at `stop()`; positions updated without a wake-up; `every=True` reading each arrival and departure in order; a burst of events coalesced into reads, the last read the population's.
- `bridge.awareness`: the followed person from `HumanTracked`, `None` on `-1` and `HumanLost`, `None` when the bridge stops awareness; NAOqi's state read at `start()`; `start_awareness` reporting it running in its modes, and changing them in place; with `person_id`, the person engaged and followed, and back to automatic restarting awareness; NAOqi answering `False` recorded as a request all the same, `HumanTracked` confirming it; a person `bridge.people` does not hold, and an unknown mode, refused before anything reaches the robot; inactive outside a session.
- The verbs: `NotRunningError` on a stopped bridge; the config's switches applied at `start()`, the verbs' changes not carried into the next session.
- The real robot: the extractor subscribed after clearing its name, the events subscribed and unsubscribed, the population read in one `getListData` and parsed, a person gone between the calls skipped.

**Live tier** (`tests-e2e/test_live_perception.py`), gated on `face_props` ([testing_support.md](testing_support.md)): a sim the session started, whose world takes props and whose NAOqi detects faces (naoqi-sim's `ALFaceDetection` and `ALPeoplePerception` on its perception engine). A face prop spawned in front of the top camera:

- appears on `bridge.faces` within a few seconds, at angles near the ones its position gives, and leaves the faces once despawned;
- arrives on `bridge.people` once, at a `position_robot` within 0.3 m of where it was spawned, and leaves as `"left"` once despawned (after NAOqi's timeouts);
- with awareness started and `room_to_move`, becomes the person `bridge.awareness` follows, chosen by awareness itself;
- with two faces, one to each side, awareness first follows one of its choosing, then the other once `start_awareness(engagement_mode="FullyEngaged", person_id=…)` asks for them.

`tests-e2e/test_live_verbs.py` also starts awareness in `SemiEngaged` / `Head` and stops it, and checks `running` and the modes as NAOqi answers them.

## Relationship to the other specs

- **[observable.md](observable.md):** the three observables keep `CHANGE_HISTORY`; their producers are NAOqi's callbacks, marshalled onto the loop.
- **[bridge.md](bridge.md):** `bridge.faces`, `bridge.people`, `bridge.awareness`; the verbs; their place in `start()` / `stop()`.
- **[naoqi-websocket-server.md](naoqi-websocket-server.md):** the `StartAwareness` and `StopAwareness` commands.
- **[config.md](config.md):** the `perception` block.
- **[robot.md](robot.md):** the seam's perception slice; the fake's controls.
- **[camera.md](camera.md):** a face's angles map to the camera's image through its field of view; a client's own perception reads the camera feeds.
- **[testing_support.md](testing_support.md):** the `face_props` capability.

## Open questions

1. **A face's person.** `FaceDetected`'s `faceID` is not the person's id: on a Nao, one person in front of the robot got face ids 4 to 9 (a new one each time the face came back in view) while their person id went 120, 151, 166 (measured on NAOqi 2.1.4.13, no learnt face). So NAOqi's recognised labels would reach a person by matching the face to them by its angles and the camera's pose. Whether a learnt face's id behaves the same is to measure, with recognition on.
2. **NAOqi's cadence on a Nao.** Measured on a Nao (NAOqi 2.1.4.13, the bridge's 200 ms subscription): `FaceDetected` comes about every 375 ms with a face in view (76 events in 25 s, a few pairs 3 ms apart), and its empty value once per disappearance (6 empty events for 6 disappearances), nothing while nobody is in view. No debounce is needed. Left open: the cadence with several faces, and at another period.
3. **A client's own perception** (sources above): setting identities on NAOqi's people (`identify(person_id, identity)`), and replacing NAOqi's modules with a client's results so basic awareness follows them (pausing the module, publishing its contract); with the faster camera stream from the robot for Wi-Fi. The bridge would publish a client's faces and people on its observables directly, and write into NAOqi only what basic awareness reads (the people's keys and events, not `FaceDetected`): so a client's faces can carry more than NAOqi's do, such as the head's orientation (roll, pitch, yaw) a detector fits, added to `Face` as optional fields with that design.
4. **Learning faces.** `learnFace`, `forgetPerson` and the learnt names as verbs, once a client wants NAOqi's recognition rather than its own. naoqi-sim's recognition is a stub.
5. **More about a person.** NAOqi's other modules add per-person keys (age, gender, smile and expression; gaze and whether the person looks at the robot; engagement zones), each at the cost of another subscription. Added under NAOqi's names when a client needs one.
6. **`engagePerson`'s `False` on a Nao.** A Nao answers `True` for a person present with awareness running ("NAOqi's answer is no verdict"); whether a `False` there, for a person NAOqi still holds, means a refusal is unmeasured. The bridge relies on `HumanTracked` meanwhile.
7. **Awareness's stimuli.** `StimulusDetected` (a sound, a movement, a touch, a person) as an event beside `bridge.awareness`; and following a change of its state made outside the bridge, which NAOqi does not signal (a periodic read would).
8. **The servers.** Neither the WebSocket nor the MCP server carries the perception reports yet; the WebSocket server has the awareness commands, the MCP server no awareness tool.
