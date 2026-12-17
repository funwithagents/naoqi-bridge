---
code:
  - src/naoqi_bridge/config.py
  - src/naoqi_bridge/bridge.py
  - src/naoqi_bridge/naoqi_mcp_server.py
  - src/naoqi_bridge/naoqi_websocket_server.py
  - examples/configs/fake.json
  - examples/configs/real.json
  - examples/configs/sim-nao.json
  - examples/configs/sim-pepper.json
  - examples/configs/full.json
  - examples/server_configs/mcp-sim.json
  - examples/server_configs/websocket-sim.json
tests:
  - tests/test_config.py
  - tests/test_bridge.py
---

# Configuration

**Status:** Implemented

## Purpose

One declarative description of *which robot and what to stream*. A `NaoqiBridge` is built from it, and each server wraps it in its own config. Today the same facts are spread over `NaoqiBridge` keyword arguments, server arguments and CLI flags. A config file makes a setup reproducible: switching from the robot to the fake becomes a one-word change in one file.

It covers the **backend**, the **robot connection**, the **sim** a `sim` backend runs ([sim.md](sim.md)), the **streams**, **perception** ([perception.md](perception.md)), the robot's **state** ([state.md](state.md)), the **exclusive** behaviors ([bridge.md](bridge.md) "Exclusive behaviors") and the **viewer** ([viewer.md](viewer.md)). Other blocks are open questions below.

## Core concepts / Decided

### `NaoqiBridgeConfig` — top-level structure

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
    "awake": true,
    "posture": "Stand",
    "awareness": { "enabled": true, "engagement_mode": "SemiEngaged", "tracking_mode": "Head" }
  },
  "exclusive": {
    "kinds": ["app"],
    "behaviors": ["taichi-dance-free"]
  },
  "sim": {
    "spawn": "auto",
    "config": {
      "naoqi": { "version": "2.1" },
      "viewer": { "headless": true }
    }
  },
  "viewer": { "enabled": true, "config": { "ghost": true } }
}
```

`sim` applies only on `"backend": "sim"`; on `real` (as here) it is checked and ignored. `viewer` opens a window mirroring the robot on `real` and `sim` ([viewer.md](viewer.md)).

```python
@dataclass
class NaoqiBridgeConfig:
    backend: Backend = "fake"         # "real" | "fake" | "sim"
    robot: RobotSettings = field(default_factory=RobotSettings)
    streams: StreamSettings = field(default_factory=StreamSettings)
    perception: PerceptionSettings = field(default_factory=PerceptionSettings)
    state: StateSettings = field(default_factory=StateSettings)
    exclusive: ExclusiveSettings = field(default_factory=ExclusiveSettings)
    sim: SimSettings = field(default_factory=SimSettings)
    viewer: ViewerSettings = field(default_factory=ViewerSettings)

@dataclass
class RobotSettings:
    ip: str = ""
    port: int = 9559
    connect_timeout_s: float = 5.0   # the one connection attempt; a silent host would otherwise wait for the OS TCP timeout

@dataclass
class StreamSettings:
    joints: JointsStream = field(default_factory=JointsStream)  # enabled: bool = False, period_s: float = 0.2
    audio: AudioStream = field(default_factory=AudioStream)     # enabled: bool = False, channel: "front" | "rear" | "left" | "right" = "front"
    cameras: CameraStreams = field(default_factory=CameraStreams)  # top / bottom: CameraStream(enabled=False, resolution="qvga", fps=10) — camera.md
    depth_camera: DepthCameraStream = field(default_factory=DepthCameraStream)  # enabled=False, resolution: "qqvga" | "qvga" = "qqvga", fps=10 — depth_camera.md

@dataclass
class PerceptionSettings:
    faces: PerceptionModuleSettings = field(default_factory=PerceptionModuleSettings)   # enabled: bool = False — perception.md
    people: PerceptionModuleSettings = field(default_factory=PerceptionModuleSettings)  # enabled: bool = False

@dataclass
class StateChange:         # state.md "The `state` block": every field None leaves it as found; what apply_state takes
    awake: bool | None = None
    posture: str | None = None
    breathing: Mapping[BreathChain, bool] | None = None   # Body, Arms, Head, LArm, RArm, Legs; applied in order
    awareness: AwarenessSettings | None = None
    abilities: AbilitySettings = field(default_factory=AbilitySettings)  # blinking, background_movement, listening_movement, speaking_movement: bool | None
    leds: LedSettings = field(default_factory=LedSettings)              # eyes: str | None
    language: str | None = None
    volume: int | None = None                              # 0–100

@dataclass
class StateSettings(StateChange):   # the block: the fields, and the restore switches
    restore_after_behaviors: bool = True
    restore_at_stop: bool = True

@dataclass
class AwarenessSettings:   # awareness.md "Config: `state.awareness`"
    enabled: bool = False
    engagement_mode: EngagementMode = "Unengaged"   # "Unengaged" | "SemiEngaged" | "FullyEngaged"
    tracking_mode: TrackingMode = "Head"            # "Head" | "BodyRotation" | "WholeBody" | "MoveContextually"

@dataclass
class ExclusiveSettings:   # bridge.md "Exclusive behaviors"
    kinds: tuple[ExclusiveKind, ...] = ()   # "app" | "dance" | "reaction" | "body_action"
    behaviors: tuple[str, ...] = ()         # Naoqi names: a behavior's ("package/path") or a package's

@dataclass
class SimSettings:
    spawn: SimSpawn = "auto"                 # "never" | "auto" | "always" (sim.md, "Own it or borrow it")
    config: NaoqiSimConfig | None = None     # naoqi-sim's own config; None: naoqi-sim's defaults on NAOqi 2.1

@dataclass
class ViewerSettings:
    enabled: bool = False                     # viewer.md, "Which robot it mirrors"
    config: NaoqiViewerConfig | None = None   # naoqi-viewer's own config, minus mode, headless and naoqi.url; None: its defaults
```

- Every block is optional. Missing blocks and fields take the defaults above. **A default is declared once**, on the dataclass field; the loaders read it from there (`dataclasses.fields`), so a default can't drift between direct construction and JSON.
- **The default config moves nothing.** Every field of `state` is `None` by default, "leave it as found" ([state.md](state.md)); the top-level `awareness` block of 1.0 is now `state.awareness`, and the old key is a `ConfigError` naming it.
- **The default backend is `fake`.** A real Nao has no usable default address, so `NaoqiBridgeConfig()` is valid and offline. A real robot always means an explicit config with `robot.ip`; a simulated one, `backend: "sim"`.

### The `exclusive` block

Which behaviors play alone: while one plays, a verb that speaks or moves raises `BusyError`, and the item itself starts only when nothing else is in flight ([bridge.md](bridge.md), "Exclusive behaviors"). For a behavior that speaks by itself, an app above all.

- `kinds` names whole kinds of the catalog: `app`, `dance`, `reaction`, `body_action`.
- `behaviors` names behaviors as Naoqi does, the names a robot's owner knows from installing them: a behavior's own (`dialog_move_arms/animations/UpLArm`; a package's root behavior goes by the package's name), or a package's (`dialog_move_arms`), which covers every behavior in it. On top of the kinds, for the one dance that talks. Not catalog ids by kind: which kind holds a behavior is the catalog's classification, which a user cannot be expected to know.
- **Both lists are empty by default**: nothing is exclusive, and the bridge behaves as it did before the block existed.
- An unknown kind, a list that isn't a list of strings, or an empty name is a `ConfigError` naming the key. A name is checked against what the robot has installed only at `connect()`, which logs the ones that match nothing.

### The `sim` block

The `sim` block has two keys, mirroring `SimSettings`: the bridge's `spawn` ([sim.md](sim.md)) and `config`, which is exactly a naoqi-sim config file, so one pastes in unchanged and copies back out unchanged:

- `spawn` is checked here (one of the three values). `config` goes to naoqi-sim's own `NaoqiSimConfig.from_dict`, imported lazily from `naoqi_sim.config` (which needs neither `qi` nor Docker); absent, it is `None`: naoqi-sim's defaults on NAOqi 2.1 (naoqi-sim needs a version named; the bridge names 2.1). The version picks the robot, as naoqi-sim runs each version's own: `2.1` a NAO V5 (or V4), `2.5` a Pepper, `2.8` a NAO V6. The bridge needs nothing else to drive a Pepper ([bridge.md](bridge.md) "The robot"). naoqi-sim's `ConfigError` carries its key path the same way ours does; the loader re-raises it as ours with `sim.config.` in front (`sim.config.viewer.scene`). Its rules are naoqi-sim's: unknown keys, types, ranges.
- **Without the `[sim]` extra** naoqi-sim can't check `config`. With `backend: "sim"` that's a `ConfigError` (key `backend`) naming `naoqi-bridge[sim]`; with another backend `sim.config` is accepted unchecked and `config` stays `None`, so a file that switches backends still loads on a platform without the extra.
- **On `real` and `fake`, `sim` is validated but not applied**, as `robot` on `fake`; on `sim`, `robot.ip` and `robot.port` are, and `robot.connect_timeout_s` applies (the qi connection to the sim).

### The `viewer` block

Specified in [viewer.md](viewer.md) ("Config: the `viewer` block"). In short: `enabled` is a switch; `config` is a naoqi-viewer `NaoqiViewerConfig` block, checked by naoqi-viewer's own loader (imported lazily from `naoqi_viewer.config`) with errors prefixed `viewer.config.`, except `mode`, `headless` and `naoqi.url`, which the bridge sets and which are a `ConfigError` here. Without naoqi-viewer installed, `viewer.enabled: true` on `real` or `sim` is a `ConfigError` on `viewer.enabled` naming `naoqi-bridge[viewer]`; on `fake` or disabled, `config` is accepted unchecked and stays `None`.

### Constructors and validation

- Every config class has the same three constructors: `from_dict(data)`, `from_json(text)` (parses, then calls `from_dict`), and `from_json_file(path)` (reads, then calls `from_json`; an invalid-JSON error names the path). All three share one validation path.
- Errors raise `ConfigError(ValueError)`, with a message that names the offending key path (e.g. `streams.joints.period_s`). A block's own checks raise `ConfigError(message, key=<field>)`, and each enclosing loader prefixes `key` with its own path; the message is never parsed to find the key.
- **A missing extra is a `MissingExtraError(ConfigError)`.** The two refusals that are about the machine rather than the file (`backend: "sim"` without naoqi-sim, `viewer.enabled` without naoqi-viewer, above) raise this subclass, with the same key and message and the extra in `extra` (`naoqi-bridge[sim]`, `naoqi-bridge[viewer]`). A caller that catches `ConfigError` sees no difference. The [setup contract](setup.md) tells them apart, since its `check_config` reports what is wrong in the config and leaves a missing extra to `check_setup`. Both are the last checks the loader makes, after every block has parsed.
- **Unknown keys are errors**, so a typo fails when the config loads.
- **Type and range checks:** `backend` ∈ `{"real", "fake", "sim"}`; `sim.spawn` ∈ `{"never", "auto", "always"}`; `robot.port` is a positive integer; `connect_timeout_s` and `period_s` are positive, finite numbers; `channel` is one of the four values; each of `exclusive.kinds` is one of `app` / `dance` / `reaction` / `body_action`, and `exclusive.behaviors` is a list of non-empty strings; a camera's `resolution` is one of `qqvga` / `qvga` / `vga` / `4vga` and its `fps` an integer from 1 to 30 ([camera.md](camera.md)); the depth camera's `resolution` is `qqvga` or `qvga` only, since the sensor serves 80×60 for more, and its `fps` is checked the same way ([depth_camera.md](depth_camera.md)).
- **`robot.connect_tries` is gone.** The connection makes one attempt since libqi 3.1.8 ([robot.md](robot.md)), so a config that still sets it fails as an unknown key.
- **`real` needs `robot.ip`.** An empty IP is a `ConfigError` when the config loads.
- **On `fake`, `robot` is validated but not applied.** A config written for the robot runs offline by changing `backend` alone.
- `config.py` imports neither `qi` nor `mcp` nor `websockets`; `naoqi_sim.config` only inside the `sim` loader and `naoqi_viewer.config` only inside the `viewer` loader.

### Streams: config switches, bridge APIs

The callbacks (`on_touch`, `on_joints`, `on_audio`) are **removed**. The config decides which of the streams that cost something the bridge subscribes to on the robot, **eagerly** at `start()`; touch and posture cost nothing and are always on. Each stream is then consumed through a bridge API that any number of consumers can use:

| Stream | Config | Bridge API | Model |
|---|---|---|---|
| touch | none: always on | `bridge.on_touch: Event[TouchEvent]`, with `TouchEvent(part, touched)` | `Event[T]` (`events.py`, specified in `events.md`): synchronous handlers, any number, emitted on the bridge's event loop |
| posture | none: always on | `bridge.posture: Observable[PostureState | None]`, with `PostureState(posture, family, moving, moving_to, ts)` | `Observable[T]`, fed by Naoqi's posture events and the bridge's own moves ([bridge.md](bridge.md), "Posture") |
| joints | `streams.joints.enabled`, `period_s` | `bridge.joints: Observable[JointsState | None]`, with `JointsState(names, angles, ts)` | `Observable[T]` (`observable.py`, specified in `observable.md`): `value`, `changes()` latest-wins, `wait_for` |
| audio | `streams.audio.enabled`, `channel` | `bridge.audio_input(preroll_s=0.0)` and `bridge.mic` | [microphone.md](microphone.md): one feed, a ring, any number of subscribers |
| cameras | `streams.cameras.top` / `.bottom`: `enabled`, `resolution`, `fps` | `bridge.cameras["top"]` / `["bottom"]`: `latest()`, `frames()`, `wait_for` | [camera.md](camera.md): one feed per camera, pulled at `fps`, the newest frame with the camera's pose on an `Observable` |
| depth camera | `streams.depth_camera`: `enabled`, `resolution`, `fps` | `bridge.depth_camera`: `latest()`, `frames()`, `wait_for` | [depth_camera.md](depth_camera.md): the colour feeds' pull, `DepthFrame`s in millimetres; a robot without one fails `connect()` with `NotSupportedError` |
| perception | `perception.faces.enabled`, `perception.people.enabled`; `bridge.awareness`: none, always on; awareness itself started or stopped by `state.awareness` ([awareness.md](awareness.md), [state.md](state.md)) | `bridge.faces`, `bridge.people`, `bridge.awareness`, and the verbs `set_face_detection` / `set_people_perception` | [perception.md](perception.md): Naoqi's perception modules, three `Observable`s keeping `CHANGE_HISTORY` |

- **Posture has no switch either**, for the same reason: two `ALMemory` subscribers on Naoqi's posture events and a read at `start()` ([bridge.md](bridge.md), "Posture").
- **Touch has no switch.** It is three `ALMemory` subscribers that fire only when a sensor changes: no task, no bandwidth, nothing to save by leaving it off. `start()` subscribes it on every backend, so `on_touch` emits without configuration, and a handler that never fires means the sensor wasn't pressed, not a forgotten flag. `streams.touch` is an unknown key, so a config from before this rule fails at load, naming it.
- **Using a disabled stream's API raises `BridgeError`** at the call: joints, audio, cameras, the depth camera.
- **Perception is a block of its own, `perception`**, not part of `streams`: its switches also have verbs (`set_face_detection`, `set_people_perception`), and each one starts processing on the robot rather than reading what Naoqi already produces. Its observables never raise: switched off, they report `active=False` ([perception.md](perception.md) "Config").
- Because nothing is a callback any more, a server's config can't contradict its code. The MCP server just leaves streams disabled.

### `NaoqiBridge` construction

- `NaoqiBridge(config: NaoqiBridgeConfig | Backend | None = None)`; with no argument it uses `NaoqiBridgeConfig()`. A bare backend string is shorthand for `NaoqiBridgeConfig(backend=...)`, so `NaoqiBridge("fake")` stays the one-liner. `NaoqiBridge("real")` alone is a `ConfigError` (no IP).
- `NaoqiBridge.from_dict(data)`, `from_json(text)` and `from_json_file(path)` build the config, then the bridge.
- The `ip=` / `port=` / `on_*=` keyword arguments are **removed**.
- `bridge.config` exposes the config, read-only.
- `build_robot(config)` replaces `build_robot(backend, ip=..., port=...)` ([robot.md](robot.md)), and `RealNaoqiRobot` takes `connect_timeout_s` from it.

### Server configs: `{"bridge": …, "server": …}`

Each server has its own config object, wrapping a `NaoqiBridgeConfig` under `bridge` next to its own settings object under `server`. Both use the same three constructors and the same `ConfigError` rules.

```json
// NaoqiWebsocketServerConfig
{
  "bridge": {
    "backend": "real",
    "robot": { "ip": "192.168.1.42" },
    "streams": { "joints": { "enabled": true }, "audio": { "enabled": true } }
  },
  "server": { "host": "", "port": 8002 }
}

// NaoqiMcpServerConfig
{
  "bridge": { "backend": "fake" },
  "server": { "transport": "stdio" }
}
```

- `NaoqiWebsocketServerConfig(bridge, server: WebsocketServerSettings(host="", port=8002))`. `host` is the bind address; empty (the default) means the host's LAN IP, found at start (`127.0.0.1` when there's no route out); `port` 0 means an OS-assigned port ([naoqi-websocket-server.md](naoqi-websocket-server.md)). Its bridge streams replace `--with-joints-data` / `--with-audio-data`; touch is always on, as on the bridge. The server subscribes to `on_touch`, follows `bridge.joints.changes()`, and drains one `audio_input()` per client.
- `NaoqiMcpServerConfig(bridge, server: McpServerSettings(transport="stdio" | "sse"))`.
- The `bridge` block is exactly a `NaoqiBridgeConfig`, so it can be copied between files. Each server config class lives in its server module; `NaoqiBridgeConfig` and `ConfigError` live in `config.py`.

### CLIs: `--config` only

- `naoqi-mcp-server --config path.json` and `naoqi-websocket-server --config path.json`. The `--fake-robot`, `--ip`, `--port`, `--websocket-port`, `--with-joints-data` and `--with-audio-data` flags are **removed**.
- Without `--config`, the server runs on its default config, which is the `fake` backend.
- A config error exits 2 with the `ConfigError` message. An unreachable robot, a sim that can't be started or borrowed ([sim.md](sim.md), "Errors"), or a viewer that can't launch (`ViewerError`, [viewer.md](viewer.md), "Errors"), exits 1.

### Example files

The bridge is the focus, so the examples are bridge configs, one per way of running it, and the servers get only what shows the wrapping.

`examples/configs/` holds a **profile** per setup, each a bare `NaoqiBridgeConfig` document, kept in sync with this spec:
- `fake.json`: the fake.
- `real.json`: a Nao or a Pepper on the network, `robot.ip` to edit, a disabled `viewer` block with the ghost, the head cameras and the people drawn ([viewer.md](viewer.md), "Example files"). The robot's model is read at connect, so one file serves both.
- `sim-nao.json` and `sim-pepper.json`: the sim on 2.1 and on 2.5 ([sim.md](sim.md), "Example files").
- `full.json`: every field of the config, on the fake, with a `sim` block and a disabled `viewer` block; the control panel's default ([control_panel.md](control_panel.md)). A test fails when a field of the config is missing from it, so it stays the place to look a field up.

Every profile but `full.json` streams the joints (0.2 s), the front microphone and the top camera (`qvga`, 10 fps; the bottom camera present and off), with faces and people perception on.

`examples/server_configs/` holds two server configs on the simulated Nao: `mcp-sim.json` (no stream) and `websocket-sim.json` (the streams above, and a `state` block waking the robot with breathing on, applied while a client is attached). Another robot is a profile pasted as the `bridge` block; the server pages ([docs/servers/](../docs/servers/mcp-server.md)) show the real robot's.

## Open questions

1. **More blocks.** Motion (posture speed and tries) and catalog rules (reaction tags, system packages, for other robots or Naoqi versions) are candidates for optional blocks. Deferred until needed; adding one doesn't break existing files.
