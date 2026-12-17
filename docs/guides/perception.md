# Perception: faces, people and awareness

What the robot perceives of the people in front of it, and how to act on it: greet whoever arrives, follow someone with the head. The bridge runs no vision of its own here: it reads Naoqi's perception modules, which run on the robot (or in the simulator). The contracts are in [../reference/api.md](../reference/api.md#perception); the design, with what was measured on a Nao, in [specs/perception.md](../../specs/perception.md) and [specs/awareness.md](../../specs/awareness.md).

## Three observables

| | Says | Switched on by |
|---|---|---|
| `bridge.faces` | The **faces** in the camera image now: where each is, its angular size, an estimated distance, its name when Naoqi recognises it | `perception.faces.enabled`, or `set_face_detection(True)` |
| `bridge.people` | The **people** present: each with an id that lasts while they are perceived, their position in the robot's frame, and on each report who `arrived` and who `left` | `perception.people.enabled`, or `set_people_perception(True)` |
| `bridge.awareness` | Whether **basic awareness** runs, in which modes, and whom it follows | nothing: always on in a session |

The names are Naoqi's. A face is in the image; a person is someone Naoqi tracks, in view or not for a few seconds; basic awareness is the behaviour that turns the robot toward people and other stimuli.

```json
{
  "backend": "real",
  "robot": { "ip": "192.168.1.42" },
  "perception": { "faces": { "enabled": true }, "people": { "enabled": true } },
  "state": {
    "awareness": { "enabled": true, "engagement_mode": "FullyEngaged", "tracking_mode": "Head" }
  }
}
```

Faces and people are off by default because they cost the robot: Naoqi processes the camera only while someone subscribes. Basic awareness, which moves the robot, is part of the robot's state: `state.awareness` starts it at `start()`, and the bridge puts it back as it found it at `stop()`. Every field is in [../reference/configuration.md](../reference/configuration.md#perception-the-robots-own-perception).

## Greet whoever arrives

This program greets each person who arrives and says goodbye when they leave. It runs on the offline fake as it is, where the program itself plays Naoqi's part; on a robot or a simulator, drop the lines that do and change the backend.

```python
import asyncio

from naoqi_bridge import NaoqiBridge
from naoqi_bridge.fake_robot import FakeNaoqiRobot, fake_person

CONFIG = {"backend": "fake", "perception": {"people": {"enabled": True}}}


async def greet(bridge: NaoqiBridge) -> None:
    """Greet each person who arrives, say goodbye to each who leaves."""
    async for report in bridge.people.changes(every=True):  # every report, none skipped
        for person_id in report.arrived:
            person = next(p for p in report.people if p.person_id == person_id)
            print(f"person {person_id} arrived, {person.distance:.1f} m away")
            await bridge.say("Hello!")
        for departure in report.left:
            print(f"person {departure.person_id} is gone ({departure.reason})")
            await bridge.say("Goodbye!")


async def main() -> None:
    async with NaoqiBridge.from_dict(CONFIG) as bridge:
        greeter = asyncio.create_task(greet(bridge))
        await asyncio.sleep(0.1)  # let the greeter start following the reports

        # On a robot, someone walks in. On the fake, the program plays Naoqi's part:
        robot = bridge.robot
        assert isinstance(robot, FakeNaoqiRobot)
        robot.people = {3: fake_person(3, position_robot=(1.0, 0.2, 0.5))}
        robot.people_event("PeoplePerception/JustArrived", 3)
        await asyncio.sleep(1.5)
        robot.people = {}
        robot.people_event("PeoplePerception/JustLeft", 3)
        await asyncio.sleep(1.5)

        greeter.cancel()  # the task is yours: the observable outlives the session


asyncio.run(main())
```

It prints:

```
person 3 arrived, 1.1 m away
person 3 is gone (left)
```

Two things make this loop right:

- **`changes(every=True)`** yields every report in order. `arrived` and `left` are non-empty only on the report that published them, and `say` takes a second: with the default latest-wins `changes()`, a second person arriving during the greeting would be skipped.
- **A report is published when someone arrives or leaves**, not when they move. Fresh positions are in `bridge.people.value` at any time.

## Follow someone

`start_awareness()` lets Naoqi choose whom to look at from its stimuli: people, sound, movement, touch. To have the robot stay on one person, name them:

```python
await bridge.wake_up()  # with the motors off awareness runs, and the head doesn't move
await bridge.set_people_perception(True)
report = await bridge.people.wait_for(lambda report: bool(report.people))
person = report.people[0]
await bridge.start_awareness(engagement_mode="FullyEngaged", person_id=person.person_id)
await bridge.awareness.wait_for(lambda a: a.tracked_person_id == person.person_id)
```

`tracked_person_id` turning to the person is the confirmation: Naoqi's own answer to the request is unreliable. `engagement_mode` says how long it stays on someone (`Unengaged`: any stimulus takes it away; `SemiEngaged`: it glances and comes back; `FullyEngaged`), `tracking_mode` how it follows them (`Head`, `BodyRotation`, `WholeBody`, `MoveContextually`). `stop_awareness()` stops it, and the end of the session puts it back as the session found it ([The robot's state](../reference/api.md#the-robots-state)).

## What the values promise, and what they don't

- **`active: False` means "unknown", not "nobody".** `faces` and `people` are inactive while their switch is off and outside a session. Check it before concluding the room is empty.
- **A person's id is a track, not an identity.** Someone who walks out of view and back may come back under a new id, and on a Nao a person moving around often does. So `engaged_person_id` goes back to `None` when that person leaves `people`.
- **Departures take time.** Naoqi forgets a person some seconds after losing them: on a Nao, 2 s when the spot they stood on is in view and empty, 10 s when they may only be hidden.
- **A face's distance is an estimate** from its angular size, assuming a face 0.20 m tall: a child reads farther.
- **A Pepper at rest looks at the floor.** Wake it before you look for faces.

## On each backend

| | Faces and people |
|---|---|
| A robot | Naoqi's own modules, from the robot's camera |
| The simulator | naoqi-sim's perception engine, from what the simulated camera sees: your webcam, or faces placed in its scene ([simulator.md](simulator.md)) |
| The fake | What a test says: `robot.people` with `robot.people_event(...)`, `robot.emit_faces(...)`, as above ([testing.md](testing.md)) |

The WebSocket server's `StartAwareness` and `StopAwareness` commands are these verbs; neither server streams the reports yet.
