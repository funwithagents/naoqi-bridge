# Configuration reference: `NaoqiBridgeConfig`

Every field of the bridge's config, its default and what it does; then the two server configs that wrap it, and the CLIs. This is the consumer's home for the config; the design and the validation rules are in [specs/config.md](../../specs/config.md). The ready-made files in [examples/configs/](../../examples/configs/) are bridge configs, one per setup.

`NaoqiBridgeConfig` is one declarative object, built from a dict, a JSON string or a JSON file: `NaoqiBridge.from_dict(...)`, `.from_json(...)` and `.from_json_file(...)` take the same input and build the bridge; `NaoqiBridgeConfig.from_dict(...)` and friends build the config alone. `NaoqiBridge("fake")` is the shorthand for a config with everything at its default. **Every block is optional**: `NaoqiBridgeConfig()` is valid, and is the offline fake with no streams.

```json
{
  "backend": "real",
  "robot": { "ip": "192.168.1.42", "port": 9559, "connect_timeout_s": 5.0 },
  "streams": {
    "joints": { "enabled": false, "period_s": 0.2 },
    "audio": { "enabled": false, "channel": "front" },
    "cameras": {
      "top": { "enabled": false, "resolution": "qvga", "fps": 10 },
      "bottom": { "enabled": false, "resolution": "qvga", "fps": 10 }
    },
    "depth_camera": { "enabled": false, "resolution": "qqvga", "fps": 10 }
  },
  "perception": {
    "faces": { "enabled": false },
    "people": { "enabled": false }
  },
  "state": {
    "awake": null,
    "posture": null,
    "breathing": null,
    "awareness": null,
    "abilities": { "blinking": null, "background_movement": null, "listening_movement": null, "speaking_movement": null },
    "leds": { "eyes": null },
    "language": null,
    "volume": null,
    "restore_after_behaviors": true,
    "restore_at_stop": true
  },
  "exclusive": {
    "kinds": [],
    "behaviors": []
  },
  "sim": {
    "spawn": "auto",
    "config": { "naoqi": { "version": "2.1" } }
  },
  "viewer": { "enabled": false, "config": { "ghost": true } }
}
```

That is every field, at its default except `backend` and `robot.ip`. A malformed config fails when it loads with a `ConfigError` naming the key path (`streams.joints.period_s must be a positive, finite number`). A config refused only because this machine lacks an extra (`backend: "sim"` without `naoqi-bridge[sim]`, an enabled viewer without `naoqi-bridge[viewer]`) raises `MissingExtraError`, a `ConfigError` whose `extra` names what to install. Unknown keys are errors, so a typo never passes silently.

## `backend`

`"fake"` (default), `"real"` or `"sim"`; see [backends.md](backends.md). Changing this one string moves a config between the fake, a robot and the simulator: every other block is checked on every backend and applied only where it means something, so one file serves the three. `"real"` needs `robot.ip`; `"sim"` needs the `[sim]` extra installed, or the config fails to load naming it.

## `robot`: how to reach the robot

| Field | Default | What it does |
|---|---|---|
| `ip` | `""` | The robot's address. Required on `real`; the robot says it when you press its chest button |
| `port` | `9559` | Naoqi's port |
| `connect_timeout_s` | `5.0` | How long the one connection attempt may take. A wrong address or a robot that is off fails within this time with `RobotConnectionError`, instead of waiting for the OS's TCP timeout |

On `fake`, the block is checked and ignored. On `sim`, `ip` and `port` are ignored (the bridge reaches the sim at `127.0.0.1:9559`, naoqi-sim's default address) and `connect_timeout_s` applies to the connection to it.

## `streams`: what the bridge subscribes to on the robot

The streams that cost the robot something are off by default and subscribed at `start()` only when enabled here; using a disabled stream's API raises `BridgeError`. Touch and posture have no switch: they are a few event subscriptions that cost nothing, so they are always on ([api.md](api.md#streams)).

| Field | Default | What it does |
|---|---|---|
| `joints.enabled` | `false` | Sample the joint angles into `bridge.joints` |
| `joints.period_s` | `0.2` | The sampling period, a positive number of seconds |
| `audio.enabled` | `false` | Subscribe to the microphone, for `bridge.audio_input()` |
| `audio.channel` | `"front"` | Which microphone: `front`, `rear`, `left` or `right`; mono at 16 kHz either way |
| `cameras.top`, `cameras.bottom` | both off | One block per camera: `enabled`, `resolution` (`qqvga` 160×120, `qvga` 320×240, `vga` 640×480, `4vga` 1280×960), `fps` (1 to 30) |
| `depth_camera` | off | A Pepper 1.8a's depth sensor, for `bridge.depth_camera`: `enabled`, `resolution` (`qqvga`, the default, or `qvga`: the sensor serves no more), `fps` (1 to 30). On a robot without one, `connect()` raises `NotSupportedError` |

A camera's `fps` is the rate the bridge pulls frames at, and a ceiling: over Wi-Fi a Nao v5 delivers QVGA at a few frames a second, over Ethernet at the asked 10 ([backends.md](backends.md)). On a Pepper's network, a QQVGA depth stream beside a QVGA top camera keeps both near 10 frames a second; a QVGA depth stream halves them.

## `perception`: the robot's own perception

Naoqi's perception modules process the camera on the robot only while someone subscribes to them, so the bridge subscribes only when asked: here at `start()`, or at any time with `set_face_detection(enabled)` / `set_people_perception(enabled)` ([api.md](api.md#perception)). Each session starts from these values. The observables never raise: switched off, their report says `active: false`.

| Field | Default | What it does |
|---|---|---|
| `faces.enabled` | `false` | Run Naoqi's face detection for `bridge.faces` |
| `people.enabled` | `false` | Run Naoqi's people perception for `bridge.people` |

The person basic awareness follows (`bridge.awareness`) has no switch: it only listens to awareness's events. Starting awareness itself is `state.awareness`'s job, below.

## `state`: the robot's state

The state the robot keeps between verbs: the motors, the posture, breathing, basic awareness, the autonomous abilities, the eyes, the language, the volume. Every field is `null` by default, which means "leave it as found": the default config sets nothing else on the robot. A field given here is set at `start()`, after touch, the posture, awareness and perception are followed and before the microphone and the cameras open ([specs/state.md](../../specs/state.md)).

| Field | Default | What it does |
|---|---|---|
| `awake` | `null` | `true` turns the motors on (`wake_up`), `false` rests the robot |
| `posture` | `null` | A posture to go to (`Stand`, `Sit`, …), once the motors are on. With `awake: false` it's a `ConfigError`; with `awake` left out and the motors off, it's skipped. A posture the robot doesn't have (a Pepper's `Sit`) is logged and skipped |
| `breathing` | `null` | Chains to switches, applied in order: `{"Body": false, "Arms": true}` turns every chain off, then the arms on. Chains: `Body`, `Arms`, `Head`, `LArm`, `RArm`, `Legs` |
| `awareness` | `null` | Basic awareness: `{"enabled": true, "engagement_mode": "SemiEngaged", "tracking_mode": "Head"}` starts it in those modes, `{"enabled": false}` stops it. Modes as for `start_awareness` ([api.md](api.md#perception)): `Unengaged` (the default), `SemiEngaged`, `FullyEngaged`; `Head` (the default), `BodyRotation`, `WholeBody`, `MoveContextually` |
| `abilities` | each `null` | `blinking`, `background_movement`, `listening_movement`, `speaking_movement`: `true` or `false`. NAOqi 2.1 has no blinking or speaking ability: those are logged and skipped there |
| `leds.eyes` | `null` | The eyes' colour, a name `change_eyes_color` takes: `white`, `red`, `green`, `blue`, `yellow`, `magenta`, `cyan` |
| `language` | `null` | The text-to-speech language, one the robot has installed: `"English"`, `"French"`, … |
| `volume` | `null` | The output volume, 0 to 100 |
| `restore_after_behaviors` | `true` | Read the state before the first behavior the bridge starts (`run_behavior`, a catalog verb) and put back what changed once the last one ends, failed or was cancelled. The verb returns once it's done |
| `restore_at_stop` | `true` | At `stop()`, put back the state found at `start()`: a robot found at rest is rested again, awareness found stopped is stopped |

**Autonomous Life is not a field: the bridge disables it at `start()`** and gives it back at `stop()` (with `restore_at_stop`). The bridge drives the robot alone, and Autonomous Life would fight it for the same motors, awareness and abilities. NAOqi rests the robot when Autonomous Life is disabled, so a config that wants the robot up on a robot found under Autonomous Life says `"awake": true` and a posture. Basic awareness and the abilities still work with it disabled. `autonomous_life` in the block is a `ConfigError` ([specs/state.md](../../specs/state.md) "Autonomous Life").

The fields are set in this order, because some calls change others: Autonomous Life disabled, `awake`, `posture`, `breathing`, `abilities`, `awareness`, `leds`, `language`, `volume`. Only what differs from the robot's own state is set. A field the robot refuses is logged as a warning and skipped: the session starts anyway.

The eyes can't be read back from NAOqi, so the bridge knows the colour it set last (here or with `change_eyes_color`), and puts back only that.

## `exclusive`: behaviors that play alone

A behavior can speak by itself, and often listens: an installed app above all. Named here, a behavior plays alone. While it plays, every verb that speaks or moves (`say`, `wake_up`, `rest`, the postures, the eyes, `start_awareness`, enabling breathing, `run_behavior`, the catalog verbs) raises `BusyError` before anything reaches the robot; the stop verbs and the settings that change nothing on the body still work. It itself starts only when the bridge has nothing in flight: no `say`, no posture move, no behavior. Otherwise its verb raises `BusyError`, and the caller decides when to start it again ([api.md](api.md#exclusive-items)).

| Field | Default | What it does |
|---|---|---|
| `kinds` | `[]` | Whole kinds of the catalog that play alone: `app`, `dance`, `reaction`, `body_action` |
| `behaviors` | `[]` | Behaviors by the names Naoqi gives them, as you installed them: a behavior's own (`dialog_move_arms/animations/UpLArm`; a package's root behavior goes by the package's name) or a package's (`dialog_move_arms`), which covers every behavior in it. Matched whichever verb runs it, `run_behavior` included |

```json
"exclusive": {
  "kinds": ["app"],
  "behaviors": ["taichi-dance-free", "my-company-demo"]
}
```

Nothing is exclusive by default. A name that matches no behavior and no package installed is logged at `connect()` and ignored, so one config serves several robots. What the bridge didn't start (another client; Autonomous Life is disabled for the session) is not covered, and neither is basic awareness already running: it keeps turning the head.

## `sim`: the simulator

Applies on `backend: "sim"` only; checked and ignored elsewhere ([../guides/simulator.md](../guides/simulator.md)).

| Field | Default | What it does |
|---|---|---|
| `spawn` | `"auto"` | `auto`: borrow the sim already running on this machine, else start one and stop it with the bridge. `never`: borrow only; none running is an error. `always`: start one; one already running is an error |
| `config` | naoqi-sim's defaults, on NAOqi 2.1 | A [naoqi-sim](https://github.com/funwithagents/naoqi-sim) config, as its own config file holds it: `naoqi.version` (`"2.1"` a Nao v5, `"2.5"` a Pepper, `"2.8"` a Nao v6), `viewer` (the sim's window, `headless`), `audio_output` (the loudspeaker, `silent`, a recording), `audio_input` (your microphone, or a `fake` source tests play into), `video_input` (the cameras' sources), `speech`. Its keys and rules are naoqi-sim's; an error there is a `ConfigError` under `sim.config.`. Leave `naoqi.port` at its default: the bridge reaches a sim on port 9559 only |

A borrowed sim must be the version `config.naoqi.version` asks for, or `connect()` fails naming both. The device settings of `config` apply to a sim the bridge starts; a borrowed one runs as whoever started it set it up.

## `viewer`: a window on the robot

A [naoqi-viewer](https://github.com/funwithagents/naoqi-viewer) window mirroring the robot the bridge drives, opened at `connect()` and closed at `disconnect()` ([../guides/viewer.md](../guides/viewer.md)). Needs the `[viewer]` extra (the `[sim]` extra brings it) and a display.

| Field | Default | What it does |
|---|---|---|
| `enabled` | `false` | Open the window with the session. On `fake` there is nothing to mirror, and a sim the bridge started with its own window is already on screen: both cases are skipped with a warning |
| `config` | naoqi-viewer's defaults | A naoqi-viewer config: `ghost` (the commanded pose drawn next to the measured one), `world.scene`, `world.variant` (`placeholder`, or `aldebaran` after `naoqi-viewer fetch-meshes`; `auto` picks the meshes when installed), `naoqi.rate_hz`, `launch_timeout_s`. `mode`, `headless` and `naoqi.url` are set by the bridge and refused here |

## Server configs

A server config is `{"bridge": …, "server": …}`: each server wraps the bridge's config under `bridge`, next to its own settings under `server`. Both blocks are optional and follow the same loading and `ConfigError` rules; the `bridge` block is exactly a `NaoqiBridgeConfig`, so it copies between files.

**[MCP server](../servers/mcp-server.md)**, `NaoqiMcpServerConfig`:

| Field | Default | What it does |
|---|---|---|
| `server.transport` | `"stdio"` | `stdio` for a client that launches the server as a subprocess (the usual case), `sse` to serve over HTTP at FastMCP's default address |

MCP is request and response, so its bridge normally enables no stream.

**[WebSocket server](../servers/websocket-server.md)**, `NaoqiWebsocketServerConfig`:

| Field | Default | What it does |
|---|---|---|
| `server.host` | `""` | The address to bind. Empty means the machine's LAN IP, found at start (`127.0.0.1` when there is no route out); `"0.0.0.0"` every interface; `"127.0.0.1"` local clients only |
| `server.port` | `8002` | The port; `0` lets the OS pick one |

The server streams to its client every stream the `bridge` block enables, touch always: enable in `bridge.streams` what the client should receive.

## The CLIs

```
uv run naoqi-mcp-server --config path/to/mcp.json
uv run naoqi-websocket-server --config path/to/websocket.json
```

`--config` is the only option; without it each server runs on its default config, the fake (over stdio, or on port 8002). A config that fails to load exits 2 with the `ConfigError` message; a robot that can't be reached, a sim that can't be started or borrowed, or a viewer that can't launch exits 1. The modules run as scripts too: `python -m naoqi_bridge.naoqi_mcp_server`, `python -m naoqi_bridge.naoqi_websocket_server`.

## The example files

[examples/configs/](../../examples/configs/) holds a bridge config per setup, kept in sync with the spec: `fake.json`, `real.json` (`robot.ip` to edit, a disabled `viewer` block), `sim-nao.json` (NAOqi 2.1) and `sim-pepper.json` (2.5), each streaming the joints, audio and the top camera with both perceptions on; and `full.json`, every field of the config, the control panel's default. The sim profiles run the sim's window, the top camera fed by your webcam, the head cameras and the people NAOqi perceives drawn in the window, speech on the loudspeaker, `spawn: "auto"`; the bottom camera is streamed too, rendered from the window's scene; change `"version"` to `"2.8"` for a Nao v6, the top camera's `"source"` to `"render"` for the 3D scene instead of the webcam. `real.json`'s viewer, once enabled, draws the ghost, the head cameras and the people.

[examples/server_configs/](../../examples/server_configs/) holds two server configs on the simulated Nao, `mcp-sim.json` and `websocket-sim.json` (joints, audio, top camera; a `state` block waking the robot with breathing on, applied while a client is attached). For another robot, paste a profile as the `bridge` block.
