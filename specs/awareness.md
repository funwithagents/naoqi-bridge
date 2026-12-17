---
code:
  - src/naoqi_bridge/awareness.py
  - src/naoqi_bridge/perception.py
  - src/naoqi_bridge/bridge.py
  - src/naoqi_bridge/config.py
  - src/naoqi_bridge/robot.py
  - src/naoqi_bridge/real_robot.py
  - src/naoqi_bridge/fake_robot.py
  - src/naoqi_bridge/state.py
  - src/naoqi_bridge/naoqi_websocket_server.py
tests:
  - tests/test_awareness.py
  - tests/test_real_robot.py
  - tests/test_config.py
  - tests/test_naoqi_websocket_server.py
  - tests-e2e/test_live_perception.py
  - tests-e2e/test_live_verbs.py
---

# Basic awareness: the robot turning toward people (`bridge.awareness`)

**Status:** Implemented

## Purpose

NAOqi's basic awareness (`ALBasicAwareness`) is a behaviour that runs on the robot: it turns the head, and in some modes the body, toward people and other stimuli, and follows the person it chooses. The bridge starts and stops it, starts it from the config if asked, can ask it to engage a given person, and reports what it does on `bridge.awareness` ([observable.md](observable.md)). It never chooses whom to look at itself.

Awareness acts on what NAOqi perceives: the people it follows are the people of NAOqi's people perception, by their `person_id` ([perception.md](perception.md) "The people"). It is a spec of its own because it moves the robot, where perception only senses.

## Core concepts / Decided

### The report and the verbs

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
  - Otherwise it stays until the next `start_awareness` or `stop_awareness`, or a change of the robot's state that restarts or stops awareness: `set_autonomous_life`, or a restore ([state.md](state.md)) that starts awareness again after a behavior stopped it. NAOqi then no longer engages the person, and the report says so; the restore doesn't engage them again. On a Nao this matters: a person moving in front of the robot is lost and comes back under a new id within seconds (measured: engaged as 151, gone 3 s later, back as 166, which `FullyEngaged` awareness then followed).
- **Running and the modes are read, not followed.** NAOqi signals no change of them, so the bridge reads them (`isAwarenessRunning`, `getEngagementMode`, `getTrackingMode`) at `start()` and after each of its verbs. A change made outside the bridge (Autonomous Life, another client) shows at the bridge's next read.
- **The report is always on in a session, with no switch**, like posture: listening to two events and three reads cost the robot nothing. Awareness itself runs only when asked: by `start_awareness`, or at `start()` by the config's `state.awareness` ("Config: `state.awareness`" below).
- **A session puts awareness back as it found it.** With `state.restore_at_stop` (on by default), `stop()` puts awareness back as `start()` found it, with the rest of the robot's state ([state.md](state.md) "Restoring at `stop()`"): awareness the session started is stopped, so the head doesn't go on following people after the bridge is gone; awareness that was running before the session (Autonomous Life, another client) runs on, in the modes it had. A behavior the bridge ran that stopped or changed awareness has it put back once it ends ([state.md](state.md) "Restoring after behaviors").
- **Published on a change** of any field but `ts`.

- They are instant verbs ([bridge.md](bridge.md) "Cancellation"): mode switches, no motors check. On a stopped bridge they raise `NotRunningError`.

### Config: `state.awareness`

```json
"state": { "awareness": { "enabled": true, "engagement_mode": "SemiEngaged", "tracking_mode": "Head" } }
```

```python
@dataclass(frozen=True)
class AwarenessSettings(JsonConfig):
    enabled: bool = False
    engagement_mode: EngagementMode = "Unengaged"
    tracking_mode: TrackingMode = "Head"
```

- **A field of the robot's state** ([state.md](state.md) "The `state` block"), `null` by default: awareness left as found. **`enabled: true`** starts it at `start()` in the two modes, as `start_awareness(engagement_mode=…, tracking_mode=…)` would; **`enabled: false`** stops it. Awareness moves the robot, which the default config never does.
- **Not under `perception`**: `perception`'s switches make the robot sense, awareness makes it act (the head, and with `BodyRotation`, `WholeBody` or `MoveContextually`, the body); and NAOqi's awareness subscribes to people perception itself, whatever `perception.people` says. The top-level `awareness` block of 1.0 is refused, naming `state.awareness`.
- An unknown mode is a `ConfigError` naming the key and the known modes. With the motors off, awareness starts all the same and the head does not move (no motors check, as for the verb).

### Lifecycle

- **`start()`**, after the posture, before perception's modules: subscribes awareness's two events (a failure is logged and leaves `bridge.awareness` inactive, as for posture) and reads its state; after perception's modules, the state step starts or stops awareness when `state.awareness` says ([state.md](state.md) "At `start()`"; a failure is logged and leaves awareness as it was). On a robot without `ALBasicAwareness` (`awareness` missing from `bridge.capabilities`, [bridge.md](bridge.md) "Capabilities"), `connect()` warns, `start()` neither follows nor sets it, and `start_awareness` raises `NotSupportedError`.
- **`stop()`**, before perception: puts awareness back as `start()` found it, with the rest of the state ("A session puts awareness back as it found it"); after perception's modules, unsubscribes its events; `bridge.awareness` publishes its inactive value.
- **The observable belongs to the bridge** and outlives its sessions, as `bridge.posture` does. NAOqi's callbacks arrive on NAOqi's threads and are marshalled onto the loop.
- **The code** is `awareness.py`'s `Awareness`, which owns the observable and awareness's NAOqi callbacks; `perception.py`'s `Perception` tells it who left (`people_left`), so the person engaged leaving ends the engagement; the verbs are on `NaoqiBridge`, under one lock; setting and putting back awareness with the rest of the state is `state.py`'s.

### The seam ([robot.md](robot.md))

```python
type EngagementMode = Literal["Unengaged", "SemiEngaged", "FullyEngaged"]   # config.py, re-exported by robot.py
type TrackingMode = Literal["Head", "BodyRotation", "WholeBody", "MoveContextually"]

@dataclass(frozen=True)
class AwarenessRead:
    running: bool
    engagement_mode: str
    tracking_mode: str

class NaoqiRobot(Protocol):
    def subscribe_awareness(self, callback: AwarenessCallback) -> None: ...  # HumanTracked, HumanLost
    def unsubscribe_awareness(self) -> None: ...
    def start_awareness(self, engagement_mode: str, tracking_mode: str) -> None: ...
    def stop_awareness(self) -> None: ...
    def set_awareness_modes(self, engagement_mode: str, tracking_mode: str) -> None: ...  # kept while stopped
    def read_awareness(self) -> AwarenessRead: ...
    def engage_person(self, person_id: int) -> bool: ...
```

- `RealNaoqiRobot`: `start_awareness` is `setEngagementMode`, `setTrackingMode`, `startAwareness`; `read_awareness` is `isAwarenessRunning`, `getEngagementMode`, `getTrackingMode`; the events are `ALMemory` subscribers, as for posture.
- `FakeNaoqiRobot`: `awareness` is awareness's state (stopped at boot, `Unengaged`, `Head`), which `set_awareness_modes`, `start_awareness` and `stop_awareness` change; `awareness_event(key, value)` raises an awareness event as NAOqi would; `engage_person` succeeds for an id in `people` while awareness runs, and raises `HumanTracked` for them.

### Testing

**Fast tier** (`tests/test_awareness.py` on the fake, `tests/test_real_robot.py` on the stub `qi`, `tests/test_config.py`):

- the followed person from `HumanTracked`, `None` on `-1` and `HumanLost`, `None` when the bridge stops awareness; NAOqi's state read at `start()`; inactive outside a session;
- `start_awareness` reporting it running in its modes, and changing them in place; with `person_id`, the person engaged and followed, and back to automatic restarting awareness; NAOqi answering `False` recorded as a request all the same, `HumanTracked` confirming it; a person `bridge.people` does not hold, and an unknown mode, refused before anything reaches the robot;
- the engagement ending with the person leaving, and with awareness moving on to someone else (an earlier choice's event not ending it), not with the people switch turning off;
- `state.awareness` parsed, `null` by default, an unknown mode refused, not accepted under `perception` nor at the top; starting awareness in its modes, or stopping it; `stop()` stopping awareness the session started (by the config or the verb), not twice after `stop_awareness`, and putting back awareness that ran before the session in its modes;
- the real robot: the three calls and the reads on the stub.

**Live tier:** `tests-e2e/test_live_perception.py`, gated on `face_props` and `room_to_move` ([testing_support.md](testing_support.md)): with awareness started, a face prop in front of the robot becomes the person `bridge.awareness` follows, chosen by awareness itself; with two faces, one to each side, awareness first follows one of its choosing, then the other once `start_awareness(engagement_mode="FullyEngaged", person_id=…)` asks for them. `tests-e2e/test_live_verbs.py` starts awareness in `SemiEngaged` / `Head` and stops it, and checks `running` and the modes as NAOqi answers them.

## Relationship to the other specs

- **[perception.md](perception.md):** the people awareness follows (`Person.person_id`), the population whose departures end an engagement; NAOqi's awareness subscribes to people perception itself.
- **[bridge.md](bridge.md):** `bridge.awareness`, the verbs, their place in `start()` / `stop()`.
- **[config.md](config.md), [state.md](state.md):** `state.awareness`, and awareness put back after behaviors and at `stop()`.
- **[naoqi-websocket-server.md](naoqi-websocket-server.md):** the `StartAwareness` and `StopAwareness` commands.
- **[robot.md](robot.md):** the seam's awareness calls; the fake's controls.
- **[observable.md](observable.md):** the report keeps `CHANGE_HISTORY`.

## Open questions

1. **`engagePerson`'s `False` on a Nao.** A Nao answers `True` for a person present with awareness running ("NAOqi's answer is no verdict"); whether a `False` there, for a person NAOqi still holds, means a refusal is unmeasured. The bridge relies on `HumanTracked` meanwhile.
2. **Awareness's stimuli.** `StimulusDetected` (a sound, a movement, a touch, a person) as an event beside `bridge.awareness`; and following a change of its state made outside the bridge, which NAOqi does not signal (a periodic read would).
3. **Restoring the modes** of awareness the session found running and changed: `stop()` leaves it running in the session's modes today.
4. **The MCP server** has no awareness tool ([naoqi-mcp-server.md](naoqi-mcp-server.md)).
