---
code:
  - src/naoqi_bridge/config.py
  - src/naoqi_bridge/bridge.py
  - src/naoqi_bridge/robot.py
  - src/naoqi_bridge/real_robot.py
  - src/naoqi_bridge/fake_robot.py
  - src/naoqi_bridge/awareness.py
tests:
  - tests/test_config.py
  - tests/test_bridge.py
  - tests/test_awareness.py
---

# The robot's state (`state` block, `bridge.read_state()`)

**Status:** Draft

## Purpose

A robot running NAOqi has a state that outlives any single verb: whether Autonomous Life runs, whether the motors are on, its posture, breathing, basic awareness, the autonomous abilities (blinking, background movements), the LEDs (the eyes, the ears, a Pepper's shoulders), the speech language, the volume. Today the config can set only one of these at start (basic awareness, its own `awareness` block), and nothing puts any of them back after a behavior. A Choregraphe behavior often changes them: it turns breathing off, stops awareness, sets the eyes, rests the robot when it ends. The next verb then finds a robot in a state nobody chose.

This spec gives the state one home:

1. **The `state` block** of the config: what the bridge sets at `start()`. Every field left out (or `null`) means "leave it as found". It replaces the `awareness` block.
2. **Restoring after behaviors.** Before the first behavior starts, the bridge reads the state. When the last behavior ends (normally, failed or cancelled), the bridge sets back whatever differs. Its own verbs called meanwhile update what it will restore.
3. **Restoring at `stop()`.** The bridge puts back the state it found at `start()`. This generalises today's rule for awareness ("A session's awareness ends with it", [awareness.md](awareness.md)).
4. **`bridge.read_state()`** reads the state, for a caller that shows it or saves it.

## Core concepts / Decided

### What the state holds

| Field | Values | Read with | Set with | Versions |
|---|---|---|---|---|
| `autonomous_life` | `"disabled"`, `"solitary"`, `"interactive"`, `"safeguard"` | `ALAutonomousLife.getState` | `setState` | all |
| `awake` | bool | `ALMotion.robotIsWakeUp` | `wakeUp` / `rest` | all |
| `posture` | a posture the robot names (`Stand`, `Sit`, …) | `ALRobotPosture.getPosture` | `goToPosture` (needs the motors on) | all |
| `breathing` | per chain: `Head`, `LArm`, `RArm`, `Legs` | `ALMotion.getBreathEnabled(chain)` | `setBreathEnabled(chain, on)` | all |
| `awareness` | running, engagement mode, tracking mode | `ALBasicAwareness` (as today) | `startAwareness` / `stopAwareness` and the two modes | all |
| `abilities` | `blinking`, `background_movement`, `listening_movement`, `speaking_movement`: bool each | see "Autonomous abilities" | see there | see there |
| `leds` | per part: a colour, or an intensity for the blue-only parts | not readable (below) | `ALLeds.fadeRGB` / `fade` on the part's group | see "The LEDs" |
| `language` | a TTS language (`English`, `French`, …) | `ALTextToSpeech.getLanguage` | `setLanguage` | all |
| `volume` | 0–100 | `ALAudioDevice.getOutputVolume` | `setOutputVolume` | all |

Measured on naoqi-sim's 2.1 (a Nao), 2.5 (a Pepper) and 2.8 (a Nao), Dec 17, 2026: every call above exists on all three, apart from the abilities on 2.1.

- **Breathing is kept per leaf chain.** NAOqi accepts `Body`, `Arms`, `Head`, `LArm`, `RArm` and `Legs` (and `Leg` on a Pepper), and the groups are views over the leaves: `Body` on turns all four on, `Arms` on turns `LArm` and `RArm` on, and `getBreathEnabled("Body")` answers `True` only when all of them are on. The state holds the four leaves, so a restore is exact whatever group a behavior used. A Pepper's `Legs` answers like the others.
- **The posture is compared by family**, as NAOqi names it (`Standing`, `Sitting`, `Crouching`…), not by name, which flickers between neighbours (`Sit` and `SitRelax`) and differs between a Pepper's `Stand` and `StandInit` ([bridge.md](bridge.md) "Posture").

### The LEDs

Each robot has its own LED groups. Listed on the 2.1 and 2.5 sims (`ALLeds.listGroups`, `listGroup`):

| Part | Group | Nao | Pepper | Takes |
|---|---|---|---|---|
| `eyes` | `FaceLeds` | yes | yes | a colour (red, green and blue LEDs) |
| `ears` | `EarLeds` | yes | yes | an intensity, 0.0–1.0 (blue LEDs only) |
| `chest` | `ChestLeds` | the chest button | the shoulders | a colour |
| `feet` | `FeetLeds` | yes | no | a colour |
| `head` | `BrainLeds` | yes | no | an intensity (blue LEDs only) |

- **A colour** is a name (`white`, `red`, `green`, `blue`, `yellow`, `magenta`, `cyan`) or `#RRGGBB`, set with `ALLeds.fadeRGB(group, colour, 0)`. **An intensity** is set with `ALLeds.fade(group, intensity, 0)`. A colour for an intensity part, or the reverse, is refused (`ConfigError`, `ValueError`): a blue-only part shows nothing of a colour but its blue.
- **A part the robot lacks** (the feet on a Pepper): the verb raises `NotSupportedError`, the config logs and skips it. The seam knows the parts from `listGroups`, read once per session.
- **The LEDs can't be read.** `ALLeds.getIntensity` on a group answers "not implemented in this version" on all three sims, and the per-LED ALMemory keys are missing on a desktop NAOqi. So a part's state is the last value the bridge set (from the config or a verb), or `None` when it set none. A restore re-applies a known value, and leaves the part alone otherwise.
- `change_eyes_color(color)` stays, as `set_leds("eyes", color)`.

### LED animations

A part can also play an animation: a pulse, a blink, colours in turn, the eyes rotating. That's not state, so it's not in the config: it's a **spanning verb** ([bridge.md](bridge.md) "Cancellation"), with a stop.

```python
await bridge.play_leds(part, animation, *, colors=("white",), period_s=1.0, duration_s=None)
await bridge.stop_leds(part)
```

| Animation | What it does | Parts |
|---|---|---|
| `pulse` | fades between off and the colour (or full intensity), once a period | every part |
| `blink` | the colour on, then off, once a period | every part |
| `cycle` | each colour of `colors` in turn, one a period, with a fade | the colour parts |
| `rotate` | one LED of eight lit in turn, around each eye | `eyes` |

- **The bridge runs it, not NAOqi.** NAOqi has animations of its own (`ALLeds.rasta`, `rotateEyes`, `randomEyes`, `fadeListRGB`), on all three versions, but none can be stopped: libqi reports "Remote end does not support cancelable calls", and a `reset` or a `fadeRGB` on the same group doesn't end it (measured on the 2.1, 2.5 and 2.8 sims: each call ran its full 5 s). A verb on them couldn't keep the cancel guarantee. So an animation is a task of the bridge's sending short fades (`fadeRGB` / `fade` on the part's group, or on groups of its LEDs for `rotate`, made with `ALLeds.createGroup`), and it stops between two of them: within one step, a tenth of a period at most.
- **It lasts `duration_s`**, or until stopped (`None`). `play_leds` returns when it ends: on its own, by `stop_leds(part)`, or cancelled. Then the part goes back to its value in the state (the last one the bridge set), or stays as the animation left it when the bridge set none.
- **One animation per part.** A second on the same part replaces the first: the first's `play_leds` returns. `set_leds` on a part that animates stops the animation first. `stop_leds` on a part that doesn't animate raises `NotPlayingError`.
- **Under exclusivity** it's refused with `BusyError`, as `set_leds` is; `stop_leds` is allowed. No motors check: LEDs aren't motors.
- **A behavior that plays its own LEDs** while an animation runs: both send fades to the same LEDs, and the last fade wins, step by step. The restore after the behavior then sets the part back.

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
  "autonomous_life": "disabled",
  "awake": true,
  "posture": "Stand",
  "breathing": { "Body": false, "Arms": true },
  "awareness": { "enabled": true, "engagement_mode": "SemiEngaged", "tracking_mode": "Head" },
  "abilities": { "blinking": true, "background_movement": false },
  "leds": { "eyes": "white", "chest": "#00ff00", "ears": 1.0 },
  "language": "English",
  "volume": 60,
  "restore_after_behaviors": true,
  "restore_at_stop": true
}
```

```python
@dataclass(frozen=True)
class StateSettings(JsonConfig):
    autonomous_life: AutonomousLifeState | None = None
    awake: bool | None = None
    posture: str | None = None
    breathing: Mapping[BreathChain, bool] | None = None     # chains: Body, Arms, Head, LArm, RArm, Legs
    awareness: AwarenessSettings | None = None              # enabled, engagement_mode, tracking_mode (as today)
    abilities: AbilitySettings = field(default_factory=AbilitySettings)  # each bool | None
    leds: LedSettings = field(default_factory=LedSettings)  # eyes, ears, chest, feet, head: each str | float | None
    language: str | None = None
    volume: int | None = None                                # 0–100
    restore_after_behaviors: bool = True
    restore_at_stop: bool = True
```

- **`null`, or the field left out, means "leave it as found".** So the default config, `NaoqiBridgeConfig()`, still sets nothing on the robot and moves nothing at start.
- **`awareness`** keeps today's block, moved here: `enabled: true` starts awareness in the two modes; `enabled: false` now stops it at start (before, the block could only start it); `null` leaves it. The top-level `awareness` block is gone (a `ConfigError` naming `state.awareness`). The bridge is 1.0 and has no client yet, so this break stays in 1.x.
- **`breathing`** maps chains to switches, applied in the order given. So `{"Body": false, "Arms": true}` turns everything off, then the arms on.
- **`posture` needs the motors on.** `"posture"` with `"awake": false` is a `ConfigError`. With `awake` left out, the posture is applied only when the robot is awake, otherwise logged and skipped. A posture the robot doesn't name (a Pepper's `Sit`) is logged and skipped too, since one config serves several robots.
- **Validation:** an unknown key, an unknown chain, ability, LED part, Autonomous Life state or mode, a volume outside 0–100, a colour for an intensity part or the reverse, an intensity outside 0.0–1.0, or `posture` with `awake: false` is a `ConfigError` naming the key. A colour name and the language are NAOqi's to check, at start.

### At `start()`

After the robot is connected and read, its posture and touch subscribed, and awareness followed (where the `awareness` block used to start it), `start()`:

1. **reads the state**: the state found, which `restore_at_stop` puts back;
2. **applies the block's fields**, in the order of "The order of a change" below.

A field that fails to apply is logged as a warning and skipped, as awareness is today: a robot that refuses one switch is still a robot to drive. The state found is read before anything is applied.

### The order of a change

Applying the config, restoring after behaviors and restoring at stop all set fields in this order, because some calls change other fields:

1. `autonomous_life`. Measured on the 2.1 and 2.5 sims: `setState("solitary")` wakes the robot and `setState("disabled")` rests it.
2. `awake`. `wakeUp` also stands a Pepper up into `StandInit` (18 s on the 2.5 sim), and stood the 2.1 sim's Nao up from `Crouch` to `Stand` (4 s).
3. `posture`, once the motors are on.
4. `breathing`, then `abilities`, then `awareness`.
5. `leds`, `language`, `volume`.

### Restoring after behaviors

- **The behaviors that count:** those the bridge starts, with `run_behavior` or a catalog verb (`dance`, `expressive_reaction`, `body_action`, `run_app`). Not `say` or the posture verbs: their effects are what the caller asked for.
- **Read when the first starts.** When a behavior is about to start and none is in flight, the bridge reads the state before handing the behavior to NAOqi: the state to restore. Behaviors started while others play don't read it again, so with overlapping behaviors the state is the one from before the first.
- **The bridge's own verbs update it.** A verb that sets a field while behaviors play (`stop_awareness`, `set_breathing_enabled`, `set_leds` and `change_eyes_color`, `set_tts_language`, `set_volume`, `set_autonomous_ability`, `set_autonomous_life`, `wake_up` / `rest`, `stand_up` / `sit_down`) writes its value into the state to restore. So a caller who stops awareness during a dance finds it stopped after the dance, not restarted.
- **Restored when the last ends**, whether it ended on its own, failed or was cancelled: the bridge reads the state again and sets back only the fields that differ, in "The order of a change". A behavior that changed nothing costs one read and moves nothing.
- **The verb waits for the restore.** The verb whose behavior was the last returns (or raises, or re-raises the `CancelledError`) once the restore is done, so a caller who awaits a dance and then sends the next verb finds the robot settled. A cancel arriving during the restore doesn't interrupt it: like `rest`, a half-applied restore would leave the state unknown.
- **Verbs during a restore wait for it.** A verb that speaks or moves, sent by another caller while a restore runs, waits for it to end, then runs. A restore is bounded: each field's call is one NAOqi call, and the slowest, waking a Pepper, takes under 20 s.
- **What a restore can't see.** A behavior started outside the bridge (Choregraphe, Autonomous Life, another client) triggers no restore, as it isn't covered by exclusivity either ([bridge.md](bridge.md) "Exclusive behaviors").
- **Off with `restore_after_behaviors: false`**: no read, no restore, as before this spec.

This changes the third guarantee of a cancelled verb ([bridge.md](bridge.md) "Cancellation"): the motor state, breathing, awareness and the rest were promised to "stay as they were". With the restore on, they are put back to what they were before the behavior, which is that promise made true even when the behavior changed them. The bound on a cancel grows by the restore's time.

### Restoring at `stop()`

With `restore_at_stop` (on by default), `stop()` reads the state and sets back what differs from the state found at `start()`, before it unsubscribes anything, in "The order of a change". A field the session never changed and that still reads the same is not touched. A robot found at rest is rested again; awareness found stopped is stopped. This replaces "A session's awareness ends with it" ([awareness.md](awareness.md)) with the same rule for every field. A failure is logged and `stop()` goes on tearing down, as it does today.

With `restore_at_stop: false`, `stop()` leaves the robot as it is.

### Verbs

```python
await bridge.read_state() -> RobotState
await bridge.set_volume(volume: int)                          # 0–100
await bridge.set_leds(part: LedPart, value: str | float)      # a colour, or an intensity for ears and head
await bridge.set_autonomous_life(state: AutonomousLifeState)
await bridge.set_autonomous_ability(ability: Ability, enabled: bool)
```

```python
@dataclass(frozen=True)
class RobotState:
    autonomous_life: str
    awake: bool
    posture: str | None
    posture_family: str | None
    breathing: Mapping[str, bool]          # Head, LArm, RArm, Legs
    awareness: AwarenessRead               # running, engagement_mode, tracking_mode
    abilities: Mapping[str, bool | None]   # None: the robot lacks it
    leds: Mapping[str, str | float | None] # per part the robot has: the last value the bridge set
    language: str
    volume: int
```

- **`read_state()`** is a read: no motors needed, never `BusyError`. About ten NAOqi calls, made in one thread.
- **`set_volume`** and **`set_autonomous_ability(…, False)`** change nothing on the body: allowed while an exclusive item plays. **`set_leds`** is refused while one plays, as `change_eyes_color` is today. **`set_autonomous_ability(…, True)`** and **`set_autonomous_life`** can move the robot: refused with `BusyError` while one plays, as `start_awareness` is. `set_autonomous_life` needs no motors check: it wakes or rests the robot itself.
- They are instant verbs ([bridge.md](bridge.md) "Cancellation"). A value outside its range, an unknown ability, state or LED part, a colour for an intensity part or the reverse is a `ValueError` before anything reaches the robot; an ability or an LED part the robot lacks is `NotSupportedError`.
- The existing verbs keep their contracts; those listed under "The bridge's own verbs update it" also update the state to restore.

### The seam ([robot.md](robot.md))

```python
class NaoqiRobot(Protocol):
    def read_state(self) -> StateRead: ...                        # every readable field, in one call
    def set_autonomous_life(self, state: str) -> None: ...
    def set_ability(self, ability: str, enabled: bool) -> None: ...   # NotSupportedError-shaped failure for one it lacks
    def set_volume(self, volume: int) -> None: ...
    def led_groups(self) -> frozenset[str]: ...                   # ALLeds.listGroups
    def set_leds(self, group: str, value: str | float) -> None: ...  # fadeRGB for a colour, fade for an intensity
```

- `RealNaoqiRobot.read_state` makes the reads of "What the state holds", and the abilities through `ALAutonomousLife` when it has `getAutonomousAbilityEnabled`, else through `ALAutonomousMoves`. A read that fails leaves its field `None`, logged at `DEBUG`.
- `FakeNaoqiRobot` holds every field (Autonomous Life `disabled`, at rest, breathing off, the four abilities off, English, volume 50 at boot, as the sims answer), which its setters change and `read_state` returns. A test changes a field directly, as a behavior would on the robot, then checks the restore.

### Testing

**Fast tier** (`tests/test_state.py` on the fake, `tests/test_real_robot.py` on the stub `qi`, `tests/test_config.py`):

- the block parsed, every field optional, the defaults setting nothing; each validation error naming its key; the top-level `awareness` block refused, naming `state.awareness`;
- `start()` applying the fields in order, skipping (and logging) a posture the robot lacks, an ability it lacks, a failing call;
- a behavior that changes breathing, awareness, the motors, the posture, Autonomous Life, the LEDs the bridge set, the volume and the language, restored once it ends, once it's cancelled, once it fails; two overlapping behaviors restoring once, after the last; a bridge verb during a behavior kept by the restore; the verb returning only after the restore; a verb sent during a restore waiting for it; nothing restored with `restore_after_behaviors: false`;
- `stop()` restoring the state found at start, or not with `restore_at_stop: false`;
- the new verbs, their errors, their place under exclusivity; an animation stopped within a step by `stop_leds`, by a cancel, by another animation or `set_leds` on its part, the part then back to its value; an LED part a Pepper lacks refused, skipped from the config;
- the real robot: the abilities through `ALAutonomousLife` or `ALAutonomousMoves` by what the stub offers.

**Live tier** (on each sim): a behavior started, a field changed through the raw robot meanwhile (as the behavior would), the behavior stopped, and the field read back as it was; the config's state applied at start and put back at stop.

## Relationship to the other specs

- **[config.md](config.md):** the `state` block replaces `awareness`.
- **[awareness.md](awareness.md):** the `awareness` field of the block; "A session's awareness ends with it" becomes `restore_at_stop`.
- **[bridge.md](bridge.md):** the step in `start()` / `stop()`, the new verbs (`play_leds` a spanning verb), the restore around behaviors, the third guarantee of "Cancellation".
- **[robot.md](robot.md):** the seam's new calls (`fade_eyes` folds into `set_leds`); the fake's state, its LED groups a Nao's, a Pepper's with `PEPPER`.
- **[control_panel.md](control_panel.md):** the panel shows `read_state()` and offers the new verbs.

## Open questions

1. **Finer LEDs.** One value per part for now: the left and right eye (`LeftFaceLeds`, `RightFaceLeds`) or ear separately, a foot alone, wait for a need. So does an ear as a gauge (`ALLeds.earLedsSetAngle`, which lights the ear's LEDs up to an angle), and animations of the caller's own (a list of colours and times).
2. **The servers.** WebSocket commands and MCP tools for the new verbs, and `read_state()` on the WebSocket protocol, follow once the design is settled here.
3. **The voice's speed and pitch** (`ALTextToSpeech.setParameter`): left out until needed.
4. **Reading the LEDs on a robot.** A real robot may publish its LED values in ALMemory, which would make `leds` readable there; the sims don't.
