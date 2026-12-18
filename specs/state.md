---
code:
  - src/naoqi_bridge/state.py
  - src/naoqi_bridge/config.py
  - src/naoqi_bridge/bridge.py
  - src/naoqi_bridge/robot.py
  - src/naoqi_bridge/real_robot.py
  - src/naoqi_bridge/fake_robot.py
  - src/naoqi_bridge/setup.py
  - examples/configs/full.json
tests:
  - tests/test_state.py
  - tests/test_config.py
  - tests/test_awareness.py
  - tests/test_real_robot.py
  - tests/test_control_panel.py
  - tests-e2e/test_live_state.py
---

# The robot's state (`state` block, `bridge.read_state()`)

**Status:** Implemented

## Purpose

A robot running NAOqi has a state that outlives any single verb: whether Autonomous Life runs, whether the motors are on, its posture, breathing, basic awareness, the autonomous abilities (blinking, background movements), the eyes' colour, the speech language, the volume. Today the config can set only one of these at start (basic awareness, its own `awareness` block), and nothing puts any of them back after a behavior. A Choregraphe behavior often changes them: it turns breathing off, stops awareness, sets the eyes, rests the robot when it ends. The next verb then finds a robot in a state nobody chose.

This spec gives the state one home:

1. **The `state` block** of the config: what the bridge sets at `start()`. Every field left out (or `null`) means "leave it as found". It replaces the `awareness` block.
2. **Restoring after behaviors.** Before the first behavior starts, the bridge reads the state. When the last behavior ends (normally, failed or cancelled), the bridge sets back whatever differs. Its own verbs called meanwhile update what it will restore.
3. **Restoring at `stop()`.** The bridge puts back the state it found at `start()`. This generalises today's rule for awareness ("A session's awareness ends with it", [awareness.md](awareness.md)).
4. **`bridge.read_state()`** reads the state, for a caller that shows it or saves it.
5. **`bridge.apply_state(change)`** sets the block's fields at any moment of a session, for a caller (a WebSocket client, an agent) that chooses the robot's state itself.
6. **Autonomous Life is off while the bridge runs.** `start()` disables it and `stop()` gives it back. It is read, never configured: the bridge owns the robot for the session ("Autonomous Life").

## Core concepts / Decided

### What the state holds

| Field | Values | Read with | Set with | Versions |
|---|---|---|---|---|
| `autonomous_life` | `"disabled"`, `"solitary"`, `"interactive"`, `"safeguard"` | `ALAutonomousLife.getState` | `setState`, by the bridge alone ("Autonomous Life") | all |
| `awake` | bool | `ALMotion.robotIsWakeUp` | `wakeUp` / `rest` | all |
| `posture` | a posture the robot names (`Stand`, `Sit`, …) | `ALRobotPosture.getPosture` | `goToPosture` (needs the motors on) | all |
| `breathing` | per chain: `Head`, `LArm`, `RArm`, `Legs` | `ALMotion.getBreathEnabled(chain)` | `setBreathEnabled(chain, on)` | all |
| `awareness` | running, engagement mode, tracking mode | `ALBasicAwareness` (as today) | `startAwareness` / `stopAwareness` and the two modes | all |
| `abilities` | `blinking`, `background_movement`, `listening_movement`, `speaking_movement`: bool each | see "Autonomous abilities" | see there | see there |
| `leds` | `eyes`: a colour | not readable (below) | `ALLeds.fadeRGB("FaceLeds", colour, 0)` | all |
| `language` | a TTS language (`English`, `French`, …) | `ALTextToSpeech.getLanguage` | `setLanguage` | all |
| `volume` | 0–100 | `ALAudioDevice.getOutputVolume` | `setOutputVolume` | all |

Measured on naoqi-sim's 2.1 (a Nao), 2.5 (a Pepper) and 2.8 (a Nao), Dec 17, 2026: every call above exists on all three, apart from the abilities on 2.1.

- **Breathing is kept per leaf chain.** NAOqi accepts `Body`, `Arms`, `Head`, `LArm`, `RArm` and `Legs` (and `Leg` on a Pepper), and the groups are views over the leaves: `Body` on turns all four on, `Arms` on turns `LArm` and `RArm` on, and `getBreathEnabled("Body")` answers `True` only when all of them are on. The state holds the four leaves, so a restore is exact whatever group a behavior used. A Pepper's `Legs` answers like the others.
- **The posture is compared by family**, as NAOqi names it (`Standing`, `Sitting`, `Crouching`…), not by name, which flickers between neighbours (`Sit` and `SitRelax`) and differs between a Pepper's `Stand` and `StandInit` ([bridge.md](bridge.md) "Posture"). **Except Crouch**, compared by name: NAOqi 2.1 calls its family `Standing`, so a robot left crouched would otherwise pass for standing. The posture set is the name read (or the config's), and a name the robot doesn't list (a posture read mid-move) is skipped.

### Autonomous Life

Autonomous Life is NAOqi's own driver of the robot. In `solitary` and `interactive` it wakes the robot, runs basic awareness in its own modes, turns abilities on and off, and launches activities: the behaviors of nature `solitary` and `interactive`, which the catalog leaves out ([bridge.md](bridge.md) "Behavior catalog"). It does this on its own schedule, through the same services the bridge calls. Running beside it, the bridge would fight it: a restore puts back what Autonomous Life just set, an activity it launches plays over a dance, and exclusivity can't see it. So the bridge drives the robot alone.

- **Disabled at `start()`.** Applying the state at start begins with `setState("disabled")` when Autonomous Life reads anything else, first in "The order of a change". NAOqi then rests the robot and stops basic awareness (measured below), and the block's other fields apply after it: a config that wants the robot up says `"awake": true` and a posture.
- **Given back at `stop()`.** With `restore_at_stop`, the state found at `start()` is put back, Autonomous Life first: a robot found in `solitary` is handed back to it, which wakes it, and the other fields are then set where they still differ. With `restore_at_stop: false` it stays disabled.
- **Disabled again after behaviors.** The state read before a behavior holds Autonomous Life disabled, so a behavior that turns it on has it disabled by the restore, with the rest of what it changed.
- **Read, not configured.** `read_state()` reports it. The `state` block, `apply_state` and the servers have no `autonomous_life` field, and there is no verb to set it: a session that hands the robot to Autonomous Life is not one the bridge can drive. `autonomous_life` in the block is an unknown key, a `ConfigError`.
- **A failure is a warning**, as for every field at start: a robot that refuses to disable it is logged and still driven.
- **Activities inside Autonomous Life** (an app launched with `switchFocus`, the bridge following the focused activity) are not the bridge's: open question 5.

Measured on naoqi-sim's 2.1, 2.5 and 2.8, Dec 18, 2026, from `solitary` (robot awake, awareness running): `setState("disabled")` rests the robot into `Crouch`, stops basic awareness (keeping its modes), and turns `blinking` and `background_movement` off (`listening_movement` and `speaking_movement` are left). With Autonomous Life disabled, `wakeUp`, `startAwareness` and every ability the robot has still turn on: nothing the bridge offers needs Autonomous Life running. `setState("safeguard")` is accepted on 2.5 and 2.8, and stops awareness.

### The LEDs

`leds` holds the eyes only for now (`FaceLeds`, the one LED group a Nao and a Pepper share in colour). It's an object so other parts can join it later (open question 1).

- **A colour** is a name: `white`, `red`, `green`, `blue`, `yellow`, `magenta`, `cyan`, the names `change_eyes_color` takes today, set the way it sets them (`ALLeds.fadeRGB("FaceLeds", colour, 0)`). An unknown name is NAOqi's to refuse.
- **The verb is `change_eyes_color(color)`**, unchanged. No new LED verb.
- **The LEDs can't be read.** `ALLeds.getIntensity` on a group answers "not implemented in this version" on all three sims, and the per-LED ALMemory keys are missing on a desktop NAOqi. So the eyes' state is the last colour the bridge set (from the config or `change_eyes_color`), or `None` when it set none. A restore re-applies a known colour, and leaves the eyes alone otherwise.

### Autonomous abilities

NAOqi 2.5 and 2.8 run the robot's small autonomous moves as **abilities** of `ALAutonomousLife`: `getAutonomousAbilityEnabled(name)` / `setAutonomousAbilityEnabled(name, on)`, with the names `AutonomousBlinking`, `BackgroundMovement`, `ListeningMovement`, `SpeakingMovement` (and `BasicAwareness`, which the `awareness` field covers through `ALBasicAwareness`, so it's not one of the bridge's abilities). NAOqi 2.1 has no abilities: it has `ALAutonomousMoves`, with two switches.

| Ability | 2.5 / 2.8 | 2.1 |
|---|---|---|
| `blinking` | `AutonomousBlinking` | not available |
| `background_movement` | `BackgroundMovement` | `ALAutonomousMoves.setBackgroundStrategy("backToNeutral")`, `"none"` for off |
| `listening_movement` | `ListeningMovement` | `ALAutonomousMoves.setExpressiveListeningEnabled` |
| `speaking_movement` | `SpeakingMovement` | not available |

The robot seam picks the call by which services the robot has, never by its model or version. An ability the robot lacks reads as `None` in the state. Setting one raises `NotSupportedError` from the verb, and is logged and skipped from the config (one config serves several robots).

### The `state` block

```json
"state": {
  "awake": true,
  "posture": "Stand",
  "breathing": { "Body": false, "Arms": true },
  "awareness": { "enabled": true, "engagement_mode": "SemiEngaged", "tracking_mode": "Head" },
  "abilities": { "blinking": true, "background_movement": false },
  "leds": { "eyes": "white" },
  "language": "English",
  "volume": 60,
  "restore_after_behaviors": true,
  "restore_at_stop": true
}
```

```python
@dataclass(frozen=True)
class StateChange(JsonConfig):    # the fields: what apply_state takes too
    awake: bool | None = None
    posture: str | None = None
    breathing: Mapping[BreathChain, bool] | None = None     # chains: Body, Arms, Head, LArm, RArm, Legs
    awareness: AwarenessSettings | None = None              # enabled, engagement_mode, tracking_mode (as today)
    abilities: AbilitySettings = field(default_factory=AbilitySettings)  # each bool | None
    leds: LedSettings = field(default_factory=LedSettings)  # eyes: str | None
    language: str | None = None
    volume: int | None = None                                # 0–100

@dataclass(frozen=True)
class StateSettings(StateChange):  # the block: the fields, and the two restore switches
    restore_after_behaviors: bool = True
    restore_at_stop: bool = True
```

- **`null`, or the field left out, means "leave it as found".** So the default config, `NaoqiBridgeConfig()`, still sets nothing on the robot and moves nothing at start.
- **`awareness`** keeps today's block, moved here: `enabled: true` starts awareness in the two modes; `enabled: false` now stops it at start and sets its two modes, which `ALBasicAwareness` keeps while stopped (before, the block could only start it); `null` leaves it. The top-level `awareness` block is gone (a `ConfigError` naming `state.awareness`). The bridge is 1.0 and has no client yet, so this break stays in 1.x.
- **`breathing`** maps chains to switches, applied in the order given. So `{"Body": false, "Arms": true}` turns everything off, then the arms on.
- **`posture` needs the motors on.** `"posture"` with `"awake": false` is a `ConfigError`. With `awake` left out, the posture is applied only when the robot is awake, otherwise logged and skipped. A posture the robot doesn't name (a Pepper's `Sit`) is logged and skipped too, since one config serves several robots.
- **`StateChange` is the fields alone**, with their validation and their loaders (`from_dict`, `from_json`): what `apply_state` takes ("Verbs"). The block is a `StateChange` and its two restore switches.
- **Validation:** an unknown key (`autonomous_life` among them: "Autonomous Life"), an unknown chain, ability, LED part or mode, a volume outside 0–100, or `posture` with `awake: false` is a `ConfigError` naming the key. A colour name and the language are NAOqi's to check, at start.

### At `start()`

After the robot is connected and read, its posture and touch subscribed, and awareness followed (where the `awareness` block used to start it), `start()`:

1. **reads the state**: the state found, which `restore_at_stop` puts back;
2. **disables Autonomous Life** when it reads anything else, then **applies the block's fields**, in the order of "The order of a change" below ("Autonomous Life").

A field that fails to apply is logged as a warning and skipped, as awareness is today: a robot that refuses one switch is still a robot to drive. The state found is read before anything is applied. With Autonomous Life found disabled and an empty block, `start()` sends nothing.

### The order of a change

Applying the config, restoring after behaviors and restoring at stop all set fields in this order, because some calls change other fields:

1. `autonomous_life`, set by the bridge alone: disabled at start, put back at stop ("Autonomous Life"). Measured on the 2.1, 2.5 and 2.8 sims: `setState("solitary")` wakes the robot and `setState("disabled")` rests it.
2. `awake`. `wakeUp` also stands a Pepper up into `StandInit` (18 s on the 2.5 sim), and stood the 2.1 sim's Nao up from `Crouch` to `Stand` (4 s).
3. `posture`, once the motors are on.
4. `breathing`, then `abilities`, then `awareness`.
5. `leds`, `language`, `volume`.

### Restoring after behaviors

- **The behaviors that count:** those the bridge starts, with `run_behavior` or a catalog verb (`dance`, `expressive_reaction`, `body_action`, `run_app`). Not `say` or the posture verbs: their effects are what the caller asked for.
- **Read when the first starts.** When a behavior is about to start and none is in flight, the bridge reads the state before handing the behavior to NAOqi: the state to restore. Behaviors started while others play don't read it again, so with overlapping behaviors the state is the one from before the first.
- **The bridge's own verbs update it.** A verb that sets a field while behaviors play (`start_awareness` / `stop_awareness`, `set_breathing_enabled`, `change_eyes_color`, `set_tts_language`, `set_volume`, `set_autonomous_ability`, `wake_up` / `rest`, `stand_up` / `sit_down`, `apply_state`) writes its value into the state to restore. So a caller who stops awareness during a dance finds it stopped after the dance, not restarted. A restore that begins while such a verb is in flight waits for it to end, so the change it writes is in the state put back. Breathing set on a chain the state doesn't read (a Pepper's `Leg`) is sent but not written: there is nothing to compare it with.
- **Restored when the last ends**, whether it ended on its own, failed or was cancelled: the bridge reads the state again and sets back only the fields that differ, in "The order of a change". A behavior that changed nothing costs one read and moves nothing.
- **The verb waits for the restore.** The verb whose behavior was the last returns (or raises, or re-raises the `CancelledError`) once the restore is done, so a caller who awaits a dance and then sends the next verb finds the robot settled. A cancel arriving during the restore doesn't interrupt it: like `rest`, a half-applied restore would leave the state unknown.
- **Verbs during a restore wait for it.** A verb that speaks or moves, sent by another caller while a restore runs, waits for it to end, then runs. A restore is bounded: each field's call is one NAOqi call, and the slowest, waking a Pepper, takes under 20 s.
- **A restore belongs to its session.** `stop()` stops the behaviors in flight ([bridge.md](bridge.md) "Construction and lifecycle"), but their verbs end after it. Such a verb, ending after `stop()` or in a later session, triggers no restore and doesn't count among the later session's behaviors; a state read still in flight when `stop()` runs is dropped. `stop()` puts back its own state.
- **What a restore can't see.** A behavior started outside the bridge (Choregraphe, another client) triggers no restore, as it isn't covered by exclusivity either ([bridge.md](bridge.md) "Exclusive behaviors").
- **Off with `restore_after_behaviors: false`**: no read, no restore, as before this spec.

This changes the third guarantee of a cancelled verb ([bridge.md](bridge.md) "Cancellation"): the motor state, breathing, awareness and the rest were promised to "stay as they were". With the restore on, they are put back to what they were before the behavior, which is that promise made true even when the behavior changed them. The bound on a cancel grows by the restore's time.

### Restoring at `stop()`

With `restore_at_stop` (on by default), `stop()` reads the state and sets back what differs from the state found at `start()`, before it unsubscribes anything, in "The order of a change": Autonomous Life first, so a robot found under it is handed back to it ("Autonomous Life"). A field the session never changed and that still reads the same is not touched. A robot found at rest is rested again; awareness found stopped is stopped, and given back the two modes it had, which `ALBasicAwareness` keeps while stopped and reports. This replaces "A session's awareness ends with it" ([awareness.md](awareness.md)) with the same rule for every field. A failure is logged and `stop()` goes on tearing down, as it does today.

With `restore_at_stop: false`, `stop()` leaves the robot as it is, Autonomous Life disabled.

### Verbs

```python
await bridge.read_state() -> RobotState
await bridge.apply_state(change: StateChange) -> None
await bridge.set_volume(volume: int)                          # 0–100
await bridge.set_autonomous_ability(ability: Ability, enabled: bool)
```

```python
@dataclass(frozen=True)
class RobotState:
    autonomous_life: str | None
    awake: bool | None
    posture: str | None
    posture_family: str | None
    breathing: Mapping[str, bool | None]   # Head, LArm, RArm, Legs
    awareness: AwarenessRead | None        # running, engagement_mode, tracking_mode
    abilities: Mapping[str, bool | None]   # None: the robot lacks it
    leds: Mapping[str, str | None]         # eyes: the last colour the bridge set
    language: str | None
    volume: int | None
```

- **`read_state()`** is a read: no motors needed, never `BusyError`. About fifteen NAOqi calls, made in one thread. A field NAOqi couldn't read is `None` (the seam's rule below), so is an ability the robot lacks.
- **`set_volume`** and **`set_autonomous_ability(…, False)`** change nothing on the body: allowed while an exclusive item plays. `change_eyes_color` stays refused while one plays. **`set_autonomous_ability(…, True)`** can move the robot: refused with `BusyError` while one plays, as `start_awareness` is.
- They are instant verbs ([bridge.md](bridge.md) "Cancellation"). A value outside its range or an unknown ability is a `ValueError` before anything reaches the robot; an ability the robot lacks is `NotSupportedError`.
- **No verb sets Autonomous Life** ("Autonomous Life"); `read_state()` reports it.
- The existing verbs keep their contracts; those listed under "The bridge's own verbs update it" also update the state to restore.

### `apply_state`

`apply_state(change)` is the `state` block applied at any moment of a running session: the same fields, the same validation (`StateChange.from_dict`, a `ConfigError` naming the key), the same order ("The order of a change"), and each field set only when it differs from what the robot reads (the eyes, which can't be read, whenever named). A field the change leaves `None` is left as it is. A `StateSettings` is a `StateChange`: its two restore switches are the config's, and the verb ignores them.

- **Checked before anything is sent**, in the bridge's order ([bridge.md](bridge.md) "Exclusive behaviors"):
  1. `NotRunningError` while stopped;
  2. `NotSupportedError` for a posture the robot doesn't name (a Pepper's `Sit`), or for awareness on a robot without basic awareness. One config serves several robots, so the block skips these; a caller of the verb asked for this robot;
  3. `BusyError` while an exclusive item plays, when the change sets a field whose own verb is refused then: the motors, the posture, the eyes, breathing turned on, awareness started, an ability turned on. A change of the volume, the language, breathing turned off, awareness stopped or abilities turned off is allowed, as their verbs are;
  4. `MotorsOffError` when the change sets a posture or turns breathing on, the motors are off, and the change doesn't set `awake: true` itself (which comes first in the order).
- **A field that fails doesn't stop the others.** The verb applies the whole change, then raises `CommandFailedError` naming the fields not set, the first failure chained. An ability the robot lacks fails so (NAOqi 2.1 has no blinking): one change can then serve several robots, and the caller reads which field didn't hold.
- **An instant verb, owned past a cancel**, as a restore is: a half-applied change would leave the state unknown, so a cancel waits for its end. It waits for a restore in flight, and a restore that begins while it runs waits for it, as for any verb that changes the state.
- **The restore keeps it.** During behaviors, the fields it set are written into the state to restore ("The bridge's own verbs update it"), as read once the change is done, so a field that failed keeps its earlier value there. At `stop()` the state found at `start()` is put back, as for every verb: a change belongs to its session.
- **An empty change** sends nothing.

### The seam ([robot.md](robot.md))

```python
class NaoqiRobot(Protocol):
    def read_state(self) -> StateRead: ...                        # every readable field, in one call
    def set_autonomous_life(self, state: str) -> None: ...      # the bridge's alone: start() and stop()
    def set_ability(self, ability: str, enabled: bool) -> None: ...   # NotSupportedError-shaped failure for one it lacks
    def set_volume(self, volume: int) -> None: ...
```

`fade_eyes(color)` stays as it is.

- `RealNaoqiRobot.read_state` makes the reads of "What the state holds", and the abilities through `ALAutonomousLife` when it has `getAutonomousAbilityEnabled`, else through `ALAutonomousMoves`. A read that fails leaves its field `None`, logged at `DEBUG`.
- `FakeNaoqiRobot` holds every field (Autonomous Life `disabled`, at rest, breathing off, the four abilities off, English, volume 50 at boot, as the sims answer), which its setters change and `read_state` returns. A test changes a field directly, as a behavior would on the robot, then checks the restore.

### Testing

**Fast tier** (`tests/test_state.py` on the fake, `tests/test_real_robot.py` on the stub `qi`, `tests/test_config.py`):

- the block parsed, every field optional, the defaults setting nothing; each validation error naming its key; the top-level `awareness` block refused, naming `state.awareness`;
- `start()` applying the fields in order, skipping (and logging) a posture the robot lacks, an ability it lacks, a failing call;
- Autonomous Life: disabled at `start()` when found otherwise (and not touched when found disabled), before the block's fields, so `awake: true` wakes the robot it rested; given back at `stop()`, or left disabled with `restore_at_stop: false`; disabled again after a behavior that turned it on; `autonomous_life` refused in the block and in `apply_state`; a failing `setState` logged while `start()` goes on;
- a behavior that changes breathing, awareness, the motors, the posture, Autonomous Life (disabled again), the LEDs the bridge set, the volume and the language, restored once it ends, once it's cancelled, once it fails; two overlapping behaviors restoring once, after the last; a bridge verb during a behavior kept by the restore; the verb returning only after the restore; a verb sent during a restore waiting for it; nothing restored with `restore_after_behaviors: false`;
- `stop()` restoring the state found at start, or not with `restore_at_stop: false`;
- the new verbs, their errors, their place under exclusivity;
- `apply_state`: the fields set in order and only where they differ; each refusal, with nothing sent; a field that fails reported while the others are set; its change kept by the restore after behaviors and undone at `stop()`; the eyes' colour set by `change_eyes_color` during a behavior kept by the restore;
- the real robot: the abilities through `ALAutonomousLife` or `ALAutonomousMoves` by what the stub offers.

**Live tier** (on each sim): a behavior started, a field changed through the raw robot meanwhile (as the behavior would), the behavior stopped, and the field read back as it was; the config's state applied at start and put back at stop; Autonomous Life set to `solitary` through the raw robot before `start()`, read `disabled` once started, and `solitary` again after `stop()`.

## Relationship to the other specs

- **[config.md](config.md):** the `state` block replaces `awareness`.
- **[awareness.md](awareness.md):** the `awareness` field of the block; "A session's awareness ends with it" becomes `restore_at_stop`.
- **[bridge.md](bridge.md):** the step in `start()` / `stop()`, the new verbs, the restore around behaviors, the third guarantee of "Cancellation".
- **[robot.md](robot.md):** the seam's new calls; the fake's state.
- **[control_panel.md](control_panel.md):** the panel shows `read_state()` and offers the new verbs.

## Open questions

1. **More LEDs.** The eyes only for now. Measured on the sims, other parts would join `leds` as: `ears` (`EarLeds`, blue only: an intensity 0.0–1.0), `chest` (`ChestLeds`: a Nao's chest button, a Pepper's shoulders), and on a Nao only `feet` (`FeetLeds`) and `head` (`BrainLeds`, blue only), with a `set_leds(part, value)` verb, a part the robot lacks refused. Then `#RRGGBB` colours (the `fadeRGB` overload taking an integer), the left and right eye separately, and **animations**: NAOqi's own (`rasta`, `rotateEyes`, `randomEyes`, `fadeListRGB`) can't be stopped (on the 2.1, 2.5 and 2.8 sims, a cancel, a `reset` or a `fadeRGB` left each running its full 5 s), so a stoppable `play_leds` would have to be a bridge task sending short fades.
2. **The servers.** The WebSocket server and the MCP server reach the state through `read_state` and `apply_state` ([naoqi-websocket-server.md](naoqi-websocket-server.md), [naoqi-mcp-server.md](naoqi-mcp-server.md)); the single-field verbs (`set_volume`, …) are not exposed on their own.
3. **The voice's speed and pitch** (`ALTextToSpeech.setParameter`): left out until needed.
4. **Reading the LEDs on a robot.** A real robot may publish its LED values in ALMemory, which would make `leds` readable there; the sims don't.
5. **Activities inside Autonomous Life.** A mode where the robot keeps living on its own and the bridge launches apps through `ALAutonomousLife.switchFocus`, following the focused activity (`focusedActivity`, `ActivityStarted` / `ActivityFinished`), instead of disabling it. The bridge's direct verbs (`say`, the postures, awareness) would then need an activity with focus to run in, which means installing a package on the robot, out of scope ([_overview.md](_overview.md)). Deferred until a client wants the robot autonomous between commands.
6. **Autonomous Life on a real robot.** Measured on the sims only: whether disabling it on the Pepper 1.8a or the Nao v5 also stops what the sims don't run (dialog, the tablet's activities), and how long handing a Pepper back to `solitary` takes.
