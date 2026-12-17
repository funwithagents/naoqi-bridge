---
code:
  - src/naoqi_bridge/__init__.py
  - src/naoqi_bridge/bridge.py
  - src/naoqi_bridge/errors.py
  - src/naoqi_bridge/state.py
tests:
  - tests/test_bridge.py
  - tests-e2e/test_live_verbs.py
  - tests-e2e/test_live_motion.py
  - tests-e2e/test_live_cancellation.py
  - tests-e2e/test_live_streams.py
---

# The bridge (`NaoqiBridge`)

**Status:** Implemented

## Purpose

`NaoqiBridge` is the object a caller holds to drive Nao: intent-level async verbs (say, stand up, dance, react, run an installed app) plus the robot's touch, posture, joint, audio and camera streams. It is built from a [config](config.md) and sits on top of the [robot.md](robot.md) seam, so it runs unchanged on a real robot, a simulated one ([sim.md](sim.md)) or the fake. Every client — the [MCP server](naoqi-mcp-server.md), the [WebSocket server](naoqi-websocket-server.md), or a Python caller — shares this one implementation. It replaces the earlier `NaoAPI` class.

## Core concepts / Decided

### Construction and lifecycle

- `NaoqiBridge(config: NaoqiBridgeConfig | Backend | None = None)` ([config.md](config.md)). With no argument it uses `NaoqiBridgeConfig()`, the offline fake. A bare backend string is shorthand for `NaoqiBridgeConfig(backend=...)`. `NaoqiBridge.from_dict` / `from_json` / `from_json_file` load the config, then build the bridge. Constructing the bridge does nothing else: no connection, no task.
- **Three states.** A bridge is **disconnected**, **connected** or **running**:

  | State | What holds | What works |
  |---|---|---|
  | disconnected | Nothing: no sim, no connection, no task | The config, the stream objects (silent) |
  | connected | The sim's lease, the connection, the viewer. Nothing is subscribed on the robot and nothing was sent that moves it or switches something on | The reads: `robot_info`, `capabilities`, the catalog getters, `is_exclusive`, `is_awake()`, `robot` |
  | running | Also the subscriptions, the feeds and their tasks | Everything: the verbs and the streams |

  `connect()` is the slow step and the one that can fail: a sim to start (15 to 60 s), a robot to reach, a config the robot can't serve. `start()` from connected is a handful of short robot calls. So a caller connects while it loads the rest of its application, reads what the robot is, and goes live at the moment it chooses.
- **`await connect()`** goes from disconnected to connected, in this order:
  1. On the `sim` backend it acquires the sim: it starts one or borrows the one running, as `sim.spawn` says ([sim.md](sim.md)).
  2. It builds the robot with `build_robot(config)` ([robot.md](robot.md)) and connects it off the event loop.
  3. It reads which robot it is ("The robot" below).
  4. It reads what the robot offers and checks the config against it ("Capabilities" below): an enabled stream the robot can't serve fails `connect()` with `NotSupportedError`.
  5. It loads the behavior catalog ("Behavior catalog" below) and warns about the exclusive names that match nothing.
  6. Last, with `viewer.enabled`, it opens the viewer on the robot it connected to, or logs why not ([viewer.md](viewer.md)).

  It subscribes nothing and sends the robot no command: every robot call it makes is a read. If any step fails, what came up is torn down (the viewer closed, the robot closed, the sim released), the bridge is disconnected again and the error propagates: `RobotConnectionError` for an unreachable robot or an unavailable sim, `NotSupportedError` for a stream the robot lacks, `ViewerError` for a viewer that can't launch. `connect()` on a bridge that is connected or running raises `BridgeError`.
- **`await start()`** goes to running. On a disconnected bridge it first does everything `connect()` does, and that connection is then **`start()`'s own** (below); on a connected one it starts from there. It then, in order:
  1. subscribes touch, reads the posture and subscribes to its changes; neither has a switch ([config.md](config.md), "Streams");
  2. follows basic awareness ([awareness.md](awareness.md)) and subscribes the perception modules the `perception` block enables and the robot has ([perception.md](perception.md));
  3. reads the robot's state, disables Autonomous Life and applies the config's `state` block ([state.md](state.md) "At `start()`", "Autonomous Life"; awareness only when the robot has it): the one step that moves the robot. The bridge drives the robot alone: Autonomous Life stays off for the session, and `stop()` gives it back;
  4. starts the streams the config enables: audio through the mic feed ([microphone.md](microphone.md)), each enabled camera through its feed ([camera.md](camera.md)), the depth camera last ([depth_camera.md](depth_camera.md));
  5. starts the joints task when joints are enabled.

  If a step fails, what `start()` itself brought up is undone and the error propagates. A connection made by an earlier `connect()` is kept: the bridge is connected again, and `start()` may be called again. A connection that was `start()`'s own is closed with the rest, as before. `start()` on a running bridge raises `BridgeError`.
- **`await stop()`** undoes `start()`. It first stops what still runs, as the stop verbs do: each behavior in flight gets `stop_behavior` (re-sent until NAOqi's run returns, as for a cancelled verb, "How a spanning verb stops") and a `say` in flight `stop_speech`; their verbs then return as after a stop verb. It doesn't cancel the verbs' tasks, which may be the caller's own. It then waits for a restore after behaviors in flight, then, with `state.restore_at_stop`, puts back the state found at `start()` ([state.md](state.md) "Restoring at `stop()`"). It cancels the joints task and publishes `None` on `joints` and on `posture`. It then stops perception (`faces` and `people` publish their inactive values, everyone present leaving as `"stopped"`; `awareness` publishes nobody, [perception.md](perception.md), [awareness.md](awareness.md)), the depth camera's feed and the camera feeds (ending every `frames()` subscriber, [camera.md](camera.md), [depth_camera.md](depth_camera.md)) and the mic feed (which ends every `audio_input()` subscriber), unsubscribes touch and posture, and clears the running-item tracking. It runs every step even if one fails. It's a no-op when the bridge isn't running, and `start()` may follow it. Where it leaves the bridge depends on who connected:
  - **after an explicit `connect()`** the bridge is connected again: the sim, the connection and the viewer stay, so the next `start()` is quick and doesn't restart a sim. `disconnect()` ends it.
  - **after a `start()` that connected by itself** `stop()` also disconnects, so the pair `start()` / `stop()` leaves nothing behind, as it always did.
- **`await disconnect()`** goes to disconnected from either state: it stops the bridge if it runs, then closes the viewer (first, so the window never shows a robot gone), closes the robot, forgets `robot_info` and `capabilities` and, last, releases the sim (stopping it when the bridge started it). It runs every step even if one fails, and is a no-op on a disconnected bridge. `connect()` or `start()` may follow it.
- **A call undoes what it took.** That is the one rule behind the two cases of `stop()`: a connection belongs to the call that made it, `connect()` or `start()`. It is the rule the bridge already applies to a sim (stopped if the bridge started it, left running if borrowed, [sim.md](sim.md)). So code written for `start()` / `stop()` alone behaves as before, and holds no sim after `stop()`.
- **One lifecycle call at a time.** `connect()`, `start()`, `stop()` and `disconnect()` run one after another: a `stop()` or `disconnect()` called while a `connect()` or `start()` runs waits for it to end, then does its work, so a session never comes up under a teardown. A cancel is how to interrupt a `connect()` or `start()` ("Cancellation").
- **`async with NaoqiBridge(...) as bridge:`** runs `start()` on the way in and `disconnect()` on every way out: it always ends disconnected, whoever connected.
- `connected: bool`, true while connected or running; `running: bool`. `config` and `backend` (read-only).
- `robot_info: RobotInfo`, which robot this is ("The robot" below), and `capabilities`, what it offers ("Capabilities" below); only while connected.
- **Escape hatch:** `bridge.robot` is the `NaoqiRobot` — the `FakeNaoqiRobot` on `fake`, which tests use to assert on recorded commands. It raises `NotConnectedError` on a disconnected bridge. On a connected bridge that isn't running it is the caller's to use with care: the bridge sends nothing there, the robot object would.
- **The connection can drop while connected.** Nothing watches it. A robot that went away between `connect()` and `start()` shows at `start()`: a failed step, or a session whose streams stay silent, as a robot that goes away during a session shows today.

### Action verb contract

Every action is `async`, returns `None` when it succeeded, and **raises** to say why it didn't, so a caller (an agent through a server, above all) can act on the reason. Blocking robot calls run in `asyncio.to_thread`. There's no special fake-mode branch: on `fake`, the `FakeNaoqiRobot` answers.

- A verb on a bridge that isn't running raises `NotRunningError`, before anything else is checked: `NotConnectedError`, a `NotRunningError`, when the bridge isn't even connected. `is_awake()` is a read and needs only the connection.
- **A verb that moves the body needs the motors on.** Before sending its command it asks the robot (`is_awake()`, [robot.md](robot.md)) and raises `MotorsOffError("<verb>: the motors are off; call wake_up() first")` when they're off. The robot is asked every time rather than the bridge tracking `wake_up()` / `rest()`, since the robot can go to rest without the bridge (fall manager, chest button, another client). The check guides the caller; it isn't a guarantee: if the motors go off between the check and the command, Naoqi's own failure arrives as `CommandFailedError`. It runs after the catalog lookup, so an unknown id is still a `ValueError`. The verbs that check: `stand_up`, `sit_down`, `set_breathing_enabled(True, …)`, `run_behavior`, and the catalog verbs `dance`, `expressive_reaction`, `body_action`, `run_app`. The others (`say`, the eyes, the TTS language, basic awareness, `set_breathing_enabled(False, …)`, `wake_up` / `rest` and every stop verb) don't.
- **A posture the robot doesn't have is refused by name.** `stand_up` and `sit_down` first check their posture against the ones the robot named at `connect()` ("The robot" below) and raise `NotSupportedError("sit_down: a Pepper has no Sit posture; it has Crouch, Stand, StandInit, StandZero")` when it isn't one, before the motors check: waking the robot wouldn't help. A robot that named no postures is asked anyway, and Naoqi's answer decides.
- A robot call that raises is re-raised as `CommandFailedError("<verb> failed: <reason>")`, chained to the Naoqi exception (`__cause__`). So is a posture the robot didn't reach (`go_to_posture` returning `False`).
- Cancelling the task that awaits a verb interrupts it, and the robot stops what the verb started ("Cancellation" below). The verb never turns the `CancelledError` into another error.

| Verb | Robot call |
|---|---|
| `set_tts_language(language)` | `set_language` |
| `say(text)` / `stop_say()` | `say` / `stop_speech` |
| `wake_up()` / `rest()` | `wake_up` / `rest` |
| `stand_up()` / `sit_down()` | `go_to_posture("Stand"\|"Sit", 0.8, 3)`; `NotSupportedError` for a posture the robot doesn't have (a Pepper's Sit), `CommandFailedError` when it returns `False`. Cancelled: `stop_posture` |
| `change_eyes_color(color)` | `fade_eyes` |
| `start_awareness(*, engagement_mode="Unengaged", tracking_mode="Head", person_id=None)` / `stop_awareness()` | `start_awareness`, then `engage_person` with `person_id` (its `False` is logged, not raised: [awareness.md](awareness.md) "NAOqi's answer is no verdict"; a person `bridge.people` doesn't hold while it runs is a `ValueError`); back to automatic from an engaged person, `stop_awareness` first; `stop_awareness`. Each then reads `read_awareness` into `bridge.awareness`. `ValueError` for an unknown mode ([awareness.md](awareness.md)); `NotSupportedError` from `start_awareness` on a robot without basic awareness ("Capabilities" below) |
| `set_face_detection(enabled)` / `set_people_perception(enabled)` | `subscribe_faces` / `unsubscribe_faces`, `subscribe_people` / `unsubscribe_people` ([perception.md](perception.md) "Verbs"). Switching on a module the robot lacks is a `NotSupportedError` ("Capabilities" below) |
| `set_breathing_enabled(enabled, chain_name)` | `set_breathing` |
| `apply_state(change: StateChange)` | `read_state`, then the calls of the fields that differ, in the order of a change ([state.md](state.md) "`apply_state`"): `NotSupportedError` for a posture or awareness the robot lacks, `BusyError` and `MotorsOffError` by the fields it sets, `CommandFailedError` naming the fields that failed once the rest is set |
| `read_state() -> RobotState` / `set_volume(volume)` / `set_autonomous_ability(ability, enabled)` | `read_state` / `set_volume` / `set_ability` ([state.md](state.md) "Verbs"): `ValueError` for a value out of range, `NotSupportedError` for an ability the robot lacks. No verb sets Autonomous Life ([state.md](state.md) "Autonomous Life") |
| `is_awake() -> bool` | `is_awake`: whether the motors are on, the read the motors check makes. No motors needed; a read, not an action, so it never raises `BusyError`, and it works on a bridge that is connected but not running. The robot is asked each time, since it can go to rest without the bridge |
| `run_behavior(name)` / `stop_behavior(name)` | `run_behavior` (awaits the behavior's end, then the restore of the state when it was the last: [state.md](state.md) "Restoring after behaviors") / `stop_behavior` |

### Behavior catalog

`connect()` reads `robot.list_packages()` and classifies it with `build_catalog(packages) -> BehaviorCatalog`. That's a pure function, the same for both backends. It first flattens packages into `NaoqiBehavior(package_uuid, behavior_path, behavior_name, localized_name: LocalizedString(en_US, fr_FR), description, tags, package_name, package_description, user_requestable)`, where the root behavior (`path == "."`) takes the package's names, description and uuid as its name. `user_requestable` is the manifest's `userRequestable` (`None` when the package list doesn't carry it); a behavior is **launchable** when it is `True`, or, when it's `None`, for the root behavior. On a Pepper an app often starts from a sub-behavior (`seeandlisten/main`), and background behaviors that Autonomous Life runs (`000_orientation`) say `False`. Each catalog entry is a `BehaviorInfos(id, behavior_name, localized_name, description)`:

| Catalog | Getter | Selection rule | Id |
|---|---|---|---|
| Dances | `get_dance_behaviors()` | not a system package, and tagged `dance` (any case, a leading `#` ignored: `#dance`), or the word "dance" ("dances", "dancing"…, any case, a whole word: not "guidance") in its own description, or launchable and the word in its package's name or description (a Pepper's `arcadia/full_launcher`, not its non-launchable parts). Named by its package when it has no name of its own | behavior name |
| Expressive reactions | `get_expressive_reaction_types()` → `REACTION_TYPES`: `Happy`, `Proud`, `Laugh`, `Sad`, `Surprised`, `Angry`, `Excited`, `Bored`, `Embarrassed`, `Disappointed`, `Hey`, `Victory`, `Exhausted`, `Hurt`, `Sorry`, `Curious`, `HeadTouched` | `animations` package, path starting `Stand/Emotions`, tagged with the type in lower case (`happy`, `surprised`, `hey`…); `HeadTouched` = `dialog_touch` package, path `animations/head_touched` | reaction type |
| Body actions | `get_body_action_behaviors()` | the `dialog_move_arms`, `dialog_move_hands` and `dialog_move_head` packages, a leaf two hold taken from the first of them (`UpBothArms` is in both arms and hands); the name/description comes from a table by path leaf (`UpLArm` → "Raise left arm", `OpenBothHands` → "Open both hands", `LookUp` → "Look up", `Wave01` → "Wave"), else the leaf's camel case spelled out (`NodTwice` → "Nod twice"); `fr_FR` empty | path leaf |
| Apps | `get_app_behaviors()` | a launchable behavior, not of nature `solitary` (a background activity Autonomous Life runs: a NAO's `stay-relaxed`), of a package that's not a system package (`animationMode`, Choregraphe's puppet mode, which ends at once without it; `animations`, `boot-config`, `daps`, `default_launchpad_plugins`, `fall-recovery`), not `dialog*`, and not a dance. Named by its package when it has no name of its own; descriptions are stripped | behavior name |

Measured on a NAO 2.1 sim holding a robot owner's real packages (61): no manifest carries `userRequestable`, so apps fall back to root behaviors as before; 11 dances (the old rule listed `mister-funk`, tagged `dance`, and `taichi-dance-free` as apps), 4 apps (`follow-me`, `presentation`, `soccer-demonstration`, `walktotheball`; `animationMode` and the solitary `stay-relaxed` are no longer listed), 20 body actions, every reaction type.

Measured on a Pepper 1.8a (NAOqi 2.5.10.7, 95 packages; its `RobotConfig/Body/Version` reads `1.7.1`, not the model on its label, so `body_version` is the body's own revision, not a marketing name): 27 dances (each carries a `dance` / `#dance` tag or says "Dance" in its description; a case-sensitive `"dance" in description`, the old rule, found 3 and listed the rest as apps), 10 apps, 20 body actions, and the reactions Happy 9, Proud 5, Laugh 5, Sad 3, HeadTouched 1.

**The reaction types.** The `animations` library's standing emotions carry the same tags on a NAO (2.1 and 2.8: 73 animations) and a Pepper (2.5, sim and robot: 71, without `Annoyed` and `Hello`), read from the packages naoqi-sim installs and from the robot. So every type but `HeadTouched` (a dialog package's) is on every target. Many tags are synonyms covering the same animations (`fear` / `scared` / `frightened` / `surprised`, `angry` / `vexed` / `furious`…). The types are one per distinct emotion with at least two animations, named by the tag that selects it: Surprised 5 (the Fear and Surprise animations), Angry 4, Excited 4, Bored 4, Embarrassed 4, Disappointed 3, Hey 3 on a Pepper and 4 on a NAO (asking for attention), Victory 2, Exhausted 2, Hurt 2, Sorry 2, Curious 2. Left out: the groups another type already covers (shy, confident, the sad synonyms) and the tags of one animation. The `categories` field each behavior carries is empty there, so it doesn't classify. The `daps` package is not a catalog: its 31 behaviors are the pieces (init, success, failure) of the `Daps` service's handshakes, high-fives, fist bumps, low-fives and hugs, which wait for a person's hand (`Daps.dap(type, warning_timeout, fail_timeout)`); a verb for them is open question 4.

The classifier doesn't mutate the parsed behaviors, and tolerates packages or behaviors missing a field (a behavior without `langToName` / `langToDesc` / `langToTags` gets empty values; a package without `elems`, `contents`, `names` or `descriptions` is skipped). Getters return an empty list before the first `connect()`, and keep the last catalog read after a `disconnect()`.

### Catalog verbs and what's running

- `dance(id)`, `body_action(id)` and `run_app(id)` run the entry's behavior and await its end. `expressive_reaction(type)` runs a **random** behavior of that type. An unknown id or type raises `ValueError` naming the known ones (`unknown dance 'macarena' (known: caravan-palace-se, eagle-dance, …)`), so the caller can correct itself without another lookup. A reaction type with no behaviors installed raises `ValueError` too.
- While running, the item is tracked: `current_dances`, `current_body_actions`, `current_apps` and `current_behaviors` are read-only sequences of ids, `current_expressive_reactions` a read-only mapping from type to the behavior actually playing. They are snapshots: a caller can't alter the tracking through them. Tracking is cleared when the run ends or fails. On a cancel it is cleared only once the behavior has stopped, so `current_*` doesn't drop an item the robot is still playing (barring the give-up case in "How a spanning verb stops").
- `stop_dance(id)`, `stop_body_action(id)` and `stop_app(id)` raise `ValueError` for an unknown id and `NotPlayingError` for one that isn't playing; otherwise they stop its behavior. `stop_expressive_reaction(type)` stops **the behavior `expressive_reaction` picked for that type**.
- **A catalog stop verb confirms the stop.** An item is tracked as playing from the moment the bridge hands its behavior to Naoqi, so a stop can land before Naoqi has started it; that first stop finds nothing, and the behavior then plays to its end. So the stop verb sends `stop_behavior`, and if the behavior's run hasn't returned `STOP_RETRY_S` later it sends it again, up to `STOP_ATTEMPTS` stops in all, as a cancelled verb does ("How a spanning verb stops"). It returns once the behavior has stopped, or after the last stop with a warning. A first `stop_behavior` that fails raises `CommandFailedError`; a later one that fails is logged as a warning and ends the wait. Found on Windows, where the thread running the behavior starts later than on Linux or macOS.
- The stop verbs are meant to be called concurrently with the long-running verb they stop.

### Exclusive behaviors

A behavior may speak by itself, and often listens: an installed app above all. Anything a caller sends on top of it (speech, a posture, another behavior) collides with it on the one body and the one loudspeaker. So the config can name **exclusive** behaviors ([config.md](config.md), "The `exclusive` block"): while one plays, the robot does nothing else, and the caller can only wait for it to end or stop it.

- **Which behaviors are exclusive** is config only, in two ways ([config.md](config.md), "The `exclusive` block"). Nothing is exclusive by default, so the bridge behaves as before until a config asks.
  - **Whole kinds of the catalog** (`exclusive.kinds`: `app`, `dance`, `reaction`, `body_action`): every item the catalog classifies as such, when a catalog verb plays it.
  - **Behaviors by the names Naoqi gives them** (`exclusive.behaviors`), the names a robot's owner knows from installing them: a behavior's own name (`package/path`, or the package's name for its root behavior), or a package's name, which covers every behavior in it. Matched on the behavior actually running, whichever verb started it: a catalog verb, or `run_behavior(name)`. Not by catalog id, since which kind the catalog puts a behavior in is the classifier's decision (a behavior tagged `dance` is a dance, not an app), which a user cannot be expected to predict.
- **`is_exclusive(kind, item_id) -> bool`** says whether a catalog item plays alone, for a caller that shows or explains the catalog: its kind is exclusive, or its behavior is named. A reaction type plays one of several behaviors, picked at random: it plays alone when every one of them is named. `False` for an id the catalog doesn't hold.
- **While an exclusive item plays, every verb that speaks or moves raises `BusyError`**, naming the item, before anything reaches the robot: `say`, `wake_up`, `rest`, `stand_up`, `sit_down`, `change_eyes_color`, `start_awareness`, `set_breathing_enabled(True, …)`, `set_autonomous_ability(…, True)`, `apply_state` with a field among these ([state.md](state.md) "`apply_state`"), `run_behavior` and the four catalog verbs. `rest` is refused too: stopping the item is the way to end it.
- **Allowed while one plays:** every stop verb (`stop_say`, `stop_behavior`, `stop_dance`, `stop_expressive_reaction`, `stop_body_action`, `stop_app`, `stop_awareness`), `set_breathing_enabled(False, …)`, and the verbs that change nothing on the body: `set_tts_language`, `set_volume`, `set_autonomous_ability(…, False)`, `apply_state` with only such fields, `read_state`, `set_face_detection`, `set_people_perception`. Cancelling the verb that started the item stops it, as for any spanning verb.
- **An exclusive item starts alone.** Its verb (`run_behavior` included, for a behavior `exclusive.behaviors` names) raises `BusyError` when the bridge has something in flight: a `say`, a posture move (`stand_up`, `sit_down`, `rest`), or any behavior (`run_behavior`, a catalog verb). The caller decides what to do: stop what runs, or start the item once it has ended. It does not wait: a queued start would play at a moment the caller no longer chose.
- **Order of the checks:** `NotRunningError`, then bad input (`ValueError` for an unknown id, `NotSupportedError` for a posture or a module the robot lacks), then `BusyError`, then `MotorsOffError`, since waking the robot would not help.
- **No race between two calls.** The check is made on the event loop, again right before the item is tracked as playing, with no `await` between the two: two verbs sent in the same instant cannot both pass.
- **The messages say what to do**: `dance: app 'follow-me' is playing and runs alone; stop it or wait for it to end`, and for an exclusive start: `run_app: app 'follow-me' runs alone, and the robot is speaking; start it once nothing else runs`. A catalog item is named by its kind and id, any other behavior by its Naoqi name (`behavior 'dialog_move_arms/animations/UpLArm'`).
- **What the bridge doesn't see** is not covered: a behavior another client or Choregraphe started (Autonomous Life, which would start its own, is disabled for the session), and basic awareness already running, which keeps turning the head during an exclusive item (a mode, not a call: `stop_awareness` first, when that matters).
- **A name that matches nothing installed** (no behavior, no package of that name) can only be found at `connect()`, once the packages are read: it is logged as a warning naming it, and ignored. Not an error: one config serves several robots.

### Cancellation

Cancelling the task that awaits a verb is the one way to interrupt it, whether the cancel comes from `task.cancel()`, an `asyncio.timeout`, a `TaskGroup` unwinding, or a server dropping a client's request. Every verb honors it. **A cancelled verb guarantees three things:**

1. **The effect stops with the verb.** What the verb started on the robot has stopped *before* the `CancelledError` reaches the caller: the robot is silent, the posture move has stopped, the behavior has ended. The verb stops only what it started.
2. **The cancel returns in bounded time.** The `CancelledError` propagates once the stop is confirmed, which is normally one short Naoqi call. The bound is `STOP_ATTEMPTS × STOP_RETRY_S` (8 × 0.5 s, 4 s); see "How a spanning verb stops" below.
3. **The robot and the session stay usable.** The cancel undoes only that verb's own effect. The motor state, the eyes, breathing and basic awareness stay as they were, the streams keep running, and the next verb works at once: a cancelled `dance` can be followed by another `dance` straight away. A behavior that changed them anyway has them put back, cancelled or not, before its verb returns or re-raises ([state.md](state.md) "Restoring after behaviors"); the bound of guarantee 2 grows by that restore's time.

It does **not** mean rewind. What already happened stays done: the words already spoken were heard, and a posture move or a dance stops where the cancel caught it. The robot doesn't go back to where it started.

#### Two classes of verbs

**Spanning verbs** last as long as their effect on the robot, and they are where the guarantees above do real work:

| Verb | Robot call it spans | Stop sent on cancel |
|---|---|---|
| `say(text)` | `say` (returns when spoken) | `stop_speech` |
| `stand_up()` / `sit_down()` | `go_to_posture` | `stop_posture` |
| `run_behavior(name)` | `run_behavior` (returns when the behavior ends) | `stop_behavior(name)` |
| `dance`, `expressive_reaction`, `body_action`, `run_app` | `run_behavior` of the entry's behavior | `stop_behavior` of that behavior (for a reaction, the one `expressive_reaction` picked) |

**Instant verbs** hand Naoqi one command and return: `set_tts_language`, `change_eyes_color`, `start_awareness` / `stop_awareness`, `read_state`, `apply_state`, `set_volume`, `set_autonomous_ability`, `set_face_detection`, `set_people_perception`, `set_breathing_enabled`, `wake_up` / `rest`, `stop_say` and `stop_behavior`. A cancel returns at once. The command already handed to Naoqi still runs to its end in its thread: it can't be interrupted, and none of these has a stop. If the effect lasts beyond the call, it is a *mode*, and the verb's counterpart switches it back, not a cancel. `wake_up` and `rest` take a few seconds on a robot (`rest` crouches first) but are instant verbs all the same: a half-applied `rest` would leave the motors in an unknown state, so the call completes, and `wake_up` undoes it.

Each verb belongs to exactly one class, so no verb leaves an effect running that neither a cancel nor a counterpart verb can stop.

The streams have their own cancellation contracts: an `audio_input()` subscriber ([microphone.md](microphone.md)), a camera feed's `frames()` ([camera.md](camera.md)) and an `Observable.changes()` iteration ([observable.md](observable.md)) each end when their task is cancelled.

#### How a spanning verb stops

- **Cancelled before the command is sent**, for example during the motors check: nothing reached the robot, so there's nothing to stop, and the `CancelledError` propagates at once.
- **Cancelled while the robot call runs:** the call is already running in its thread (`asyncio.to_thread`) and can't be interrupted, so the bridge sends the verb's stop call off the event loop, then waits for the spanned call to return. The behavior has ended and the speech is silent once that call returns. Only then is the item's tracking cleared and the `CancelledError` re-raised.
- **Stop re-sent:** a cancel (or a catalog stop verb, above) can land before Naoqi has started the command, so the first stop finds nothing to stop and the command then runs anyway. So if the spanned call hasn't returned `STOP_RETRY_S` (0.5 s) after a stop, the stop is sent again, up to `STOP_ATTEMPTS` (8) stops in all, so the bridge waits up to 4 s for the robot to confirm. NAOqi itself can take more than 2 s to end a stopped command: measured on a simulated Nao (NAOqi's own `ALRobotPosture`), `goToPosture` returns about 2.4 s after `stopMove` on 2.1 and 2.8; the bound leaves room for it. (Speech stops at once, through `ALAnimatedSpeech`'s own stop: [robot.md](robot.md).) If the call still hasn't returned, the bridge logs a warning naming the verb, stops waiting (the thread is left to finish on its own), clears the tracking and re-raises.
- **The stop is owned:** a second cancel arriving while the bridge stops the verb doesn't cut the stop short. It is absorbed until the stop is done, then the `CancelledError` propagates.
- **What the stop sees is not the caller's business:** a stop call that raises is logged as a warning and ends the wait. Whatever the spanned call returns or raises after the stop (a posture reported not reached, a Naoqi "behavior stopped" error) is dropped. The caller always gets the `CancelledError` and never a `CommandFailedError`.

#### Lifecycle

- **A cancel during `connect()` is handled like a failure.** A connection in flight gives up: `connect()` passes the robot's `connect()` a `threading.Event` and sets it on the cancel, so the attempt ends within one 50 ms poll ([robot.md](robot.md)). Any other step in flight finishes in its thread, since it can't be interrupted. Then everything that came up is torn down, the robot is closed if it connected, and the `CancelledError` propagates. Nothing is leaked; the cancel takes as long as the step in flight, which is short once the connection is up. Acquiring a sim is cancel-safe on its own ([sim.md](sim.md), "`sim.py`: the lease"): a sim being started is stopped before the cancel propagates, which takes the seconds a `compose up` in flight needs to finish.
- **A cancel during `start()` is handled like its failure.** The step in flight finishes in its thread, what `start()` brought up is undone, and the bridge is left where a failed `start()` leaves it: connected when an earlier `connect()` made the connection, disconnected when it was `start()`'s own (a cancel while that connection is being made is a cancelled `connect()`, above).
- **`stop()` and `disconnect()` are owned once begun.** A cancel arriving while one runs is absorbed until every teardown step has run, then propagates. The bridge reads as not running from the moment `stop()` begins, and as not connected from the moment `disconnect()` begins.

### Streams

The config's `streams` block decides what `start()` subscribes to on the robot ([config.md](config.md)); touch and posture have no switch and are always subscribed. Each stream is consumed through its own API, open to any number of consumers. The objects below belong to the bridge and outlive its sessions. **Nothing streams on a bridge that is connected but not running**: it reads as a stopped one does (`None`, the inactive reports, `NotRunningError` from `audio_input()` and `frames()`), so a connection costs the robot nothing to hold.

| Stream | API | Contract |
|---|---|---|
| touch | `bridge.on_touch: Event[TouchEvent]` ([events.md](events.md)) | `TouchEvent(part: TouchPart, touched: bool)`; `TouchPart` is the `Literal` of `FrontTactilTouched` / `MiddleTactilTouched` / `RearTactilTouched`, so a handler can match on it under pyright. Naoqi fires on its own thread, and the bridge re-emits on its event loop (`call_soon_threadsafe`), so handlers run on the loop. Always on: there is no switch, since subscribing costs nothing. A subscription that fails at `start()` is logged as a warning and `on_touch` stays silent: touch is never essential, so a Naoqi without the tactile keys still starts. |
| posture | `bridge.posture: Observable[PostureState \| None]` ([observable.md](observable.md)) | `PostureState(posture, family, moving, moving_to, ts)`, from Naoqi's posture manager and the bridge's own moves ("Posture" below). `None` outside a session. Always on, like touch. |
| joints | `bridge.joints: Observable[JointsState \| None]` ([observable.md](observable.md)) | `JointsState(names, angles, ts)`, angles in radians, `ts` on the monotonic clock, `set` every `streams.joints.period_s` by a bridge task. `None` outside a session. A failing read is logged and the loop continues. Disabled: reading `joints` raises `BridgeError`. |
| audio | `bridge.audio_input(preroll_s=0.0)`, `bridge.mic` ([microphone.md](microphone.md)) | Each call is a subscriber yielding int16 LE mono `bytes` at `mic.sample_rate` (16000). `mic.latest()` and `published_count` are for samplers. Disabled: `audio_input()` raises `BridgeError` at the call; bridge not running: `NotRunningError`. |
| perception | `bridge.faces`, `bridge.people`, `bridge.awareness`: `Observable[FaceReport]`, `Observable[PeopleReport]`, `Observable[AwarenessReport]` ([perception.md](perception.md), [awareness.md](awareness.md)) | The faces in view, the people present with their arrivals and departures, the person basic awareness follows, from Naoqi's perception modules. Switched by the `perception` block and `set_face_detection` / `set_people_perception`; awareness is always on. Each report has `active`, false outside a session and while its switch is off. |
| cameras | `bridge.cameras["top"]`, `bridge.cameras["bottom"]`: `CameraFeed` ([camera.md](camera.md)) | `latest()` is the newest `CameraFrame` (BGR `data`, a numpy `image` view, `camera_transform` camera → FRAME_ROBOT, `fov`) or `None`; `frames()` is a latest-wins iterator ending with the session; `published_count` for samplers. Both feeds exist from construction. Disabled: `frames()` / `wait_for` raise `BridgeError` at the call, `latest()` is `None`; bridge not running: `NotRunningError`. |
| depth camera | `bridge.depth_camera`: `DepthCameraFeed` ([depth_camera.md](depth_camera.md)) | `latest()` is the newest `DepthFrame` (`uint16` millimetres in `data`, 0 where the sensor has no reading, a numpy `depth` view, `camera_transform`, `fov`; no `image`) or `None`; `frames()`, `wait_for` as a camera feed's. Exists from construction; `BridgeError` when `streams.depth_camera` is disabled |

### The robot

The bridge drives any robot running Naoqi, and says which one it drives: `bridge.robot_info` is read once at `connect()`, right after the connection, from the robot itself (`read_robot()`, [robot.md](robot.md) "The robot").

```python
type RobotModel = Literal["nao", "pepper"]

@dataclass(frozen=True)
class RobotInfo:
    model: RobotModel | None    # from body_type: "Nao" is a NAO, "Juliette" a Pepper; None for anything else
    body_type: str | None       # Naoqi's RobotConfig/Body/Type, as it says it
    body_version: str | None    # RobotConfig/Body/Version: "5.0.0" (a NAO V5), "1.1.0" (a Pepper 1.8's body)
    postures: tuple[str, ...]   # what ALRobotPosture can go to: a Pepper's has no Sit
```

- **Data, not a branch.** The bridge runs the same code on every robot. What it knows of the robot is what the robot reports, and the one place it acts on it is the posture check ("Action verb contract"). The model is for the caller: a client choosing what to offer (no sit on a Pepper), a WebSocket client choosing what to draw ([naoqi-websocket-server.md](naoqi-websocket-server.md)).
- **Never essential.** A read that fails is logged as a warning and leaves every field unknown (`None`, no postures); the bridge connects, and the posture verbs ask Naoqi as before. On `fake`, the fake answers: a NAO V5 unless a test makes it a Pepper ([robot.md](robot.md) "`FakeNaoqiRobot`").
- `robot_info` raises `NotConnectedError` on a disconnected bridge, like `robot`; `disconnect()` forgets it.
- **On a Pepper** (measured on naoqi-sim's 2.5, [robot.md](robot.md) "The robot"): `sit_down()` raises `NotSupportedError`; `wake_up()` stands it up into `StandInit` and takes 16 s on the sim; `stand_up()` succeeds and `posture` then reads `StandInit`, a Pepper's Stand and StandInit being nearly the same shape; `rest()` ends in `Crouch`; the joints stream carries its 20 `Body` names, wheels included; touch has the same three head keys.

### Capabilities

Which robot it is says little about what a config can ask of it: a NAO has no depth camera, a virtual robot may run without an audio device or a perception module. So `connect()` also reads **what the Naoqi offers**, and checks the config against it before anything is switched on.

```python
type RobotCapability = Literal["audio_in", "camera", "depth_camera", "faces", "people", "awareness"]

bridge.capabilities: frozenset[RobotCapability]   # only while connected
```

| Capability | Naoqi offers it when | What needs it |
|---|---|---|
| `audio_in` | the `ALAudioDevice` service is there | `streams.audio` |
| `camera` | the `ALVideoDevice` service is there | `streams.cameras.top` / `bottom` |
| `depth_camera` | `ALVideoDevice.hasDepthCamera()` says so | `streams.depth_camera` |
| `faces` | the `ALFaceDetection` service is there | `perception.faces`, `set_face_detection(True)` |
| `people` | the `ALPeoplePerception` service is there | `perception.people`, `set_people_perception(True)` |
| `awareness` | the `ALBasicAwareness` service is there | `state.awareness`, `start_awareness` |

- **Read, never tried.** One read of the seam, `robot.read_capabilities()` ([robot.md](robot.md) "The consumed slice"): Naoqi's service list and one question to `ALVideoDevice`. Nothing is subscribed to find out, so a camera or a microphone is never switched on by `connect()`.
- **The names are the test harness's** where the two overlap (`audio_in`, `camera`, `depth_camera`, [testing_support.md](testing_support.md) "Capabilities"), and the harness reads them from here. They say what the Naoqi offers. Whether a simulator feeds a device it offers is the target's business and stays the harness's to probe.
- **A stream the robot can't serve is refused at `connect()`.** `streams.audio`, an enabled camera or `streams.depth_camera` without its capability raises `NotSupportedError`, naming what is missing and the key to change: `this robot has no depth camera; disable streams.depth_camera`. The bridge never pretends: a config that asks for a stream the robot lacks is a mistake to report, not a stream to leave silently empty. Refused before the catalog and the viewer, so a refused config opens no window.
- **Perception and awareness the robot lacks are skipped with a warning** at `connect()`, naming the config key, and `start()` doesn't ask for them: `bridge.faces` / `bridge.people` stay inactive, awareness isn't started. Not an error, as before: one config serves several robots. Their verbs say it when called: `set_face_detection(True)`, `set_people_perception(True)` and `start_awareness` raise `NotSupportedError` on a robot without the module, with the bad input, before `BusyError`. Switching off is always accepted.
- **Touch and posture are not capabilities.** They have no switch, the robot's postures are already in `robot_info`, and a failed subscription is a warning at `start()` ("Streams", "Posture").
- **Never essential.** A read that fails is logged as a warning and takes every capability as present: nothing is refused, and each subscription decides at `start()`, as before this check existed. A question that fails inside a read that works (`hasDepthCamera()`) leaves that one capability absent.
- **Not a guarantee.** A service that is there can still refuse: a resolution a camera doesn't take, an audio device another client holds. Those fail `start()`, which undoes its own steps ("Construction and lifecycle"). Subscribing during `connect()` to find out would switch the devices on, which the connected state exists to avoid.
- `capabilities` raises `NotConnectedError` on a disconnected bridge; `disconnect()` forgets it.

### Posture

`bridge.posture` says what posture the robot is in, at any time, and whether the bridge is moving it to another one.

```python
@dataclass(frozen=True)
class PostureState:
    posture: str            # Naoqi's posture name: "Stand", "Sit", "Crouch", "StandInit", "LyingBack", …, "Unknown"
    family: str             # Naoqi's posture family: "Standing", "Sitting", "LyingBack", "Left", …, "Unknown" (version-dependent: Crouch is "Standing" on 2.1, "Crouching" on 2.8)
    moving: bool            # a bridge verb is moving the robot: stand_up, sit_down, rest
    moving_to: str | None   # that move's target, when the verb has one ("Stand", "Sit"), else None
    ts: float               # when it was published, on the monotonic clock
```

- **Naoqi is the source, not the bridge.** The robot changes posture without the bridge: resting crouches it when it stands (and leaves it seated when it sits), a dance or an app ends anywhere, a fall or a push moves it, a cancelled move stops part way. So `posture` and `family` are what Naoqi's `ALRobotPosture` reports, never what the bridge last asked for, as the motors check asks the robot rather than tracking `wake_up()` ("Action verb contract").
- **How it's fed.** `start()` reads the posture (`robot.get_posture()`), publishes it, then subscribes to Naoqi's `PostureChanged` and `PostureFamilyChanged` events, which fire on Naoqi's threads and are marshalled onto the loop like touch. Naoqi raises them about once a second, and smooths them: polled directly, the posture flickers between neighbours (`Sit` / `SitOnChair`) even at rest.
- **`moving` and `moving_to` are the bridge's.** `stand_up()`, `sit_down()` and `rest()` set `moving` when they hand the move to Naoqi (after the motors check, for the first two), and clear it when the robot call returns: the move ended, failed, or was stopped by a cancel. `stand_up()` and `sit_down()` also set `moving_to` to their target (`"Stand"`, `"Sit"`). `rest()` leaves it `None`, because where it ends is Naoqi's: on a Nao (2.1.4.13), a rest from Stand crouches, and a rest from Sit relaxes in place and stays `Sit` (5.3 s), while a 2.1 sim crouches from both. Naoqi doesn't report a move's target, and its posture mid-move is a nearest-posture guess that can name anything: measured on a simulated Nao, a stand-up from Sit passed through `SitOnChair`, `Unknown`, `LyingBack`, `StandInit` and `Crouch`, with the family going `Left` and `Right`. So **while `moving` is set, `posture` and `family` mean "in transit"**, and a consumer that wants a settled posture waits for `not moving`. A move that isn't the bridge's (a dance, an app, a fall) has `moving` false: its intermediate postures show as Naoqi reports them.
- **A bridge move ends with a fresh read.** Naoqi's last event lags the end of a move by up to a second, so when a bridge move's robot call returns, the bridge reads the posture again and publishes it with `moving` and `moving_to` cleared. When `stand_up()`, `sit_down()` or `rest()` returns normally, `bridge.posture.value` already holds that read. After a cancel, the read happens in the background, so the cancel isn't delayed by it.
- **Published on change.** A new state is `set` when `posture`, `family`, `moving` or `moving_to` changes; a report that changes none of them publishes nothing.
- **Concurrent moves.** A second posture verb while one is in flight sets `moving_to` to its own target; only the end of the newest move clears `moving` and `moving_to`.
- **Failures.** A posture read or subscription that fails at `start()` is logged as a warning, and `posture` stays `None` for the session: like touch, it is never essential. A read that fails after a move is logged at `DEBUG`, and the state keeps what the events say.

### Errors

Defined in `errors.py`, so the bridge's modules share them; `bridge.py` doesn't re-export them, the front door does.

| Error | Raised for |
|---|---|
| `BridgeError(RuntimeError)` | The base of the bridge's own errors. Raised as such for lifecycle and stream misuse: a double `connect()` or `start()`, a disabled stream's API. |
| `NotRunningError(BridgeError)` | A verb, `audio_input()` or a camera feed's `frames()` on a bridge that isn't running. |
| `NotConnectedError(NotRunningError)` | A verb or `audio_input()` on a bridge that isn't even connected, with the verb's message unchanged ("the bridge is not running; call start() first"), and what the reads raise there: `robot`, `robot_info`, `capabilities`, `is_awake()`. A `NotRunningError`, so code that catches that one is unchanged. A camera feed's `frames()` knows nothing of the connection and raises `NotRunningError` in both cases. |
| `NotPlayingError(BridgeError)` | A catalog stop verb for an item that isn't playing. |
| `MotorsOffError(BridgeError)` | A verb that moves the body while the motors are off (see "Action verb contract"). |
| `BusyError(BridgeError)` | A verb that speaks or moves while an exclusive item plays, or an exclusive item started while something else is in flight (see "Exclusive behaviors"). Nothing was sent. |
| `NotSupportedError(BridgeError)` | A verb the robot can't do by its make: `sit_down()` on a robot without a Sit posture (a Pepper); `connect()` with a stream enabled that the robot can't serve (`streams.depth_camera` on a NAO); `set_face_detection(True)`, `set_people_perception(True)` or `start_awareness` on a robot without the module ("Capabilities"). |
| `CommandFailedError(BridgeError)` | The robot failed a verb: a Naoqi exception (chained), or a posture not reached. |
| `ViewerError(BridgeError)` | `connect()` couldn't launch the viewer: naoqi-viewer's `LaunchError`, chained ([viewer.md](viewer.md), "Errors"). |
| `ValueError` | Bad input: a catalog id or reaction type the catalog doesn't hold, or a reaction type with no behaviors installed. |

So `except (BridgeError, ValueError)` catches every expected verb failure, and that's what both servers do. `ConfigError` comes from [config.md](config.md). `RobotConnectionError` from [robot.md](robot.md) propagates out of `connect()` (and so out of a `start()` that connects); raised by a verb's robot call, it's wrapped in `CommandFailedError` like any robot failure.

### Front door and logging

`from naoqi_bridge import NaoqiBridge` re-exports what a caller needs:
- `NaoqiBridge`;
- the config classes (`NaoqiBridgeConfig`, `RobotSettings`, `StreamSettings`, `JointsStream`, `AudioStream`, `CameraStreams`, `CameraStream`, `CameraResolution`, `DepthCameraStream`, `DepthCameraResolution`, `PerceptionSettings`, `PerceptionModuleSettings`, `AwarenessSettings`, `StateSettings`, `AbilitySettings`, `LedSettings`, `ExclusiveSettings`, `ExclusiveKind`, `SimSettings`, `ViewerSettings`, `Backend`, `SimSpawn`, `BreathChain`, `Ability`);
- the robot's state (`RobotState`, `AwarenessRead`, `StateChange`);
- the stream values (`TouchEvent`, `TouchPart`, `PostureState`, `JointsState`, `MicChunk`, `CameraFrame`, `Camera`, `DepthFrame`), the perception reports (`FaceReport`, `Face`, `PeopleReport`, `Person`, `PersonDeparture`, `AwarenessReport`, `PerceptionSource`) and awareness's modes (`EngagementMode`, `TrackingMode`) and the `Event` / `Observable` types with `CHANGE_HISTORY`;
- `BehaviorInfos`, `LocalizedString`, `RobotInfo`, `RobotModel`, `RobotCapability`;
- the errors (`BridgeError`, `NotRunningError`, `NotConnectedError`, `NotPlayingError`, `MotorsOffError`, `BusyError`, `NotSupportedError`, `CommandFailedError`, `ViewerError`, `ConfigError`, `RobotConnectionError`). Library modules only use `logging.getLogger(__name__)`; `logging.basicConfig` belongs to the CLIs.

## Open questions

1. **Concurrent `say` calls.** Naoqi queues them: on a Nao (2.1.4.13), a second `say` sent while the first plays waits for it and speaks after, and one stop (`stop_say`, or cancelling either) silences both. Whether the newest `say` should interrupt the one in flight instead is deferred.
2. **The posture over the servers.** Neither server sends `bridge.posture` yet: a WebSocket `Posture` message and an MCP tool reading it are the natural next steps, deferred until a client asks.
3. **Back to the previous posture after a cancel.** A cancelled `stand_up` / `sit_down` stops where it is ("Cancellation": no rewind). Whether a stop mid-move leaves a Nao steady is unchecked on a robot; if not, the cancel could return the robot to the posture it started from, which `posture` now knows.
4. **Daps.** A Pepper's `Daps` service offers a handshake, a high-five, a fist bump, a low-five or a hug with either hand, completing when a person meets the hand (`Daps/Success`, `Daps/Fail`, `Daps/Warning` events). A `dap(kind, hand)` verb spanning it, like the catalog verbs, is the natural next step; deferred until a consumer wants it. Not on a NAO.
5. **Capabilities on a simulator.** `capabilities` says what the Naoqi offers, and a naoqi-sim offers devices it may not feed: an audio or camera source set to `none`, a depth camera it never serves. Those connect and start, then warn that nothing arrives, as before. Refusing them at `connect()` from naoqi-sim's own source keys (which the harness reads) would report the mistake earlier, but a config that runs on a robot would then be refused on a sim. Deferred until someone is caught by a silent stream on a sim.
6. **The MCP server and the control panel on the connected state.** The WebSocket server connects at launch and runs the bridge only while a client is attached ([naoqi-websocket-server.md](naoqi-websocket-server.md) "Lifecycle"). The MCP server and the control panel still call `start()` alone, which is unchanged; a control panel whose Stop keeps the sim is the natural use, its own spec change.
