# Features

Everything the bridge gives you, one feature per row, each with the page that owns its detail.

`qi` gives full, low-level access to Naoqi's services, and the bridge keeps it: `bridge.robot` is the connected robot. On top of it, the bridge adds what an interactive application otherwise builds itself.

## Driving the robot

| Feature | What you get |
|---|---|
| **One async API in human terms** | A small set of `async` verbs: speech (`say`, `set_tts_language`), motors and postures (`wake_up`, `rest`, `stand_up`, `sit_down`), the eyes, breathing, basic awareness, the volume, the autonomous abilities, any installed behavior by name. The same code on a robot, a simulator and the offline fake ([reference/api.md](reference/api.md#verbs)) |
| **A catalog of what's installed** | The robot's packages classified into dances, expressive reactions (`Happy`, `Surprised`, `Angry`, `Hey`, `HeadTouched`…), body actions and apps, each with an id, its names and a description. `dance(id)`, `expressive_reaction(type)`, `body_action(id)` and `run_app(id)` play them, and `current_*` says what is playing ([reference/api.md](reference/api.md#the-behavior-catalog)) |
| **Failures that say why** | A verb returns `None` or raises a typed error with a message an agent can act on: `MotorsOffError` (call `wake_up`), `BusyError` while a behavior that plays alone runs, `ValueError` naming the known ids, `CommandFailedError` with Naoqi's error chained. Never a `bool` ([reference/api.md](reference/api.md#errors)) |
| **Everything is cancellable** | Cancel the task awaiting `say`, a posture move, a dance or any behavior and the robot has stopped by the time the `CancelledError` reaches you, in bounded time, with the session ready for the next verb ([reference/api.md](reference/api.md#cancellation)) |
| **The robot's state, kept** | Autonomous Life is disabled while the bridge drives the robot, and given back at stop. The config's `state` block sets the motors, the posture, breathing, basic awareness, the autonomous abilities, the eyes, the language and the volume at start. What a behavior changes is put back once it ends or is cancelled, and the state found at start is put back at stop; `read_state()` reads it and `apply_state()` sets any of it during a session, also from the WebSocket and MCP servers ([reference/api.md](reference/api.md#the-robots-state)) |
| **Behaviors that play alone** | An app that speaks by itself collides with a `say` sent on top of it. Name it in the config's `exclusive` block and, while it plays, every verb that speaks or moves raises `BusyError` instead of reaching the robot ([reference/api.md](reference/api.md#exclusive-items)) |
| **A Nao and a Pepper** | `robot_info` says what the bridge drives: a Nao or a Pepper, its body version and the postures it has, read from the robot when it connects, with `capabilities`, what it offers: a stream it can't serve is refused before anything runs. A verb the robot can't do, such as sitting a Pepper, raises `NotSupportedError` naming why ([reference/backends.md](reference/backends.md#a-pepper)) |

## The robot's senses

| Feature | What you get |
|---|---|
| **Touch** | `on_touch` fires a `TouchEvent` for each of the head's tactile sensors, pressed or released, on your event loop. Always on |
| **Posture** | `posture` holds what Naoqi says the robot's posture is (`Stand`, `Sit`, `Crouch`, …) and whether a bridge verb is moving it and where to, so a program waits for a settled posture instead of guessing. Always on |
| **Joints** | `joints` holds the latest joint angles, sampled at the configured period: read it, wait for a condition, or follow its changes |
| **Microphone** | `audio_input()` yields the microphone as int16 mono PCM at 16 kHz, to as many listeners as you start, each receiving the whole stream, with a pre-roll into the recent past for a recognizer woken by a wake word |
| **Cameras** | `cameras["top"]` and `["bottom"]` hold the newest frame of each camera: BGR pixels (a numpy view), Naoqi's timestamp, the camera's pose in the robot frame and its field of view. Sample it or follow it, latest-wins |
| **Depth camera** | A Pepper 1.8a's depth sensor, `depth_camera`, as frames of millimetres with the sensor's pose |
| **Perception** | `faces`, `people` and `awareness` report the faces in view, the people present with each arrival and departure, and the person Naoqi's basic awareness follows, from the robot's own perception modules ([guides/perception.md](guides/perception.md)) |

The streams and their values are in [reference/api.md](reference/api.md#streams).

## Where it runs

| Feature | What you get |
|---|---|
| **One JSON configuration** | Backend, robot address, streams, perception, the robot's state, the behaviors that run alone, simulator and viewer in one file, checked when it loads with the offending key named. Changing `backend` moves it between the robot, the simulator and the fake ([reference/configuration.md](reference/configuration.md)) |
| **An offline fake** | `"backend": "fake"`, the default: no robot, no Docker, any platform. It records every command, serves a fixed catalog and keeps the real timing of speech, moves and behaviors |
| **A simulated robot** | `"backend": "sim"` runs Aldebaran's own NAOqi in a local Docker container, a Nao on 2.1 or 2.8 or a Pepper on 2.5, through [naoqi-sim](https://github.com/funwithagents/naoqi-sim), with your loudspeaker, your microphone and a rendered camera. The bridge starts it and stops it, or borrows the one you run ([guides/simulator.md](guides/simulator.md)) |
| **A window on the robot** | `"viewer": {"enabled": true}` opens a [naoqi-viewer](https://github.com/funwithagents/naoqi-viewer) window mirroring the robot the bridge drives, the commanded pose as a ghost if you ask ([guides/viewer.md](guides/viewer.md)) |
| **Connect early, go live later** | `connect()` starts the sim, reaches the robot and checks the config against what it offers, without subscribing or moving anything; `start()` then only subscribes, and `stop()` keeps the connection for the next session ([reference/api.md](reference/api.md#lifecycle)) |
| **Never pretends** | A robot that can't be reached, or a platform without `qi`, fails with an explicit error. The bridge never falls back to the fake on its own |

What each of them offers, feature by feature: [reference/backends.md](reference/backends.md).

## Other ways in

| Feature | What you get |
|---|---|
| **An MCP server** | `naoqi-mcp-server`: the verbs as tools for an LLM agent, behaviors that return once started so the agent can still stop them, failures as readable answers ([servers/mcp-server.md](servers/mcp-server.md)) |
| **A WebSocket server** | `naoqi-websocket-server`: a JSON protocol for a game engine, a web app or another language. Commands in, results and touch, joints, audio, JPEG camera frames and depth frames out ([servers/websocket-server.md](servers/websocket-server.md)) |

## Testing

| Feature | What you get |
|---|---|
| **Unit tests with no robot** | The fake records every command and lets a test play the robot's part: a touch, a posture event, a person arriving ([guides/testing.md](guides/testing.md)) |
| **Live tests on a simulator or a robot** | A shipped pytest harness, `naoqi_bridge.testing`: it starts the simulator, probes what the target can do, and each test skips where the target lacks what it needs instead of failing |

## What it doesn't do

- **Speech recognition.** The bridge gives you the microphone; the recognizer is yours.
- **A Pepper's wheels and tablet.** No verb for `moveTo` nor for the tablet; `bridge.robot` reaches the `qi` session for them.
- **Installing packages on the robot.** The catalog reads what is installed.
- **Several clients, authentication.** The WebSocket server takes one client at a time, and neither server authenticates: run them on a network you trust.
