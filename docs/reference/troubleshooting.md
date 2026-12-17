# Troubleshooting

What to check when the bridge doesn't install, connect, move or stream, by symptom. Each error's contract is in [api.md](api.md#errors).

## It doesn't install

| Symptom | Do |
|---|---|
| pip can't find `qi`, or installs 3.1.5 | Use uv, which reads the bridge's package index for `qi`; or give pip `--extra-index-url https://funwithagents.github.io/libqi-python/simple/` |
| pip ignores the `sim` or `viewer` extra | They come from GitHub through uv's sources: use uv |
| `backend: "sim"` needs `naoqi-bridge[sim]` (a `ConfigError`, at load) | Install the extra, on a platform with a `qi` wheel |
| No `qi` on this platform | An Intel Mac, Linux arm64 and Windows arm64 have no wheel: the fake runs there, a robot and the simulator don't ([backends.md](backends.md#platforms)) |

## It doesn't connect to the robot

`connect()` (or the `start()` that connects) raises `RobotConnectionError` within `robot.connect_timeout_s` (5 s by default); the servers' CLIs exit 1 on it.

- **Is the address right?** Press the robot's chest button: it says its address. The robot and your machine must be on the same network.
- **Is Naoqi up?** A robot that has just been switched on takes a minute or two before it answers on port 9559.
- **A slow network.** Raise `robot.connect_timeout_s`; the bridge makes one attempt.
- **`"real"` with no `robot.ip`** is a `ConfigError` when the config loads: the bridge never guesses an address, nor falls back to the fake.

## The simulator doesn't start

`connect()` (or the `start()` that connects) raises `RobotConnectionError` with naoqi-sim's message, which says what to do.

| Message says | Do |
|---|---|
| Docker isn't running or isn't installed | Start Docker Desktop, or install Docker |
| Images missing or outdated | `uv run naoqi-sim fetch-and-build-images --naoqi <version>`; again after the bridge moved to a newer naoqi-sim |
| Port 9559 in use, not a naoqi-sim | Stop what listens there (a Choregraphe virtual robot, say); `uv run naoqi-sim cleanup` for a simulator that died |
| A sim already runs, `spawn: "always"` | Use `auto` to borrow it, or stop it |
| No sim to borrow, `spawn: "never"` | `uv run naoqi-sim run --naoqi <version>`, or `auto` |
| The running sim is NAOqi 2.8, the config asks for 2.1 (or any two versions) | Change `sim.config.naoqi.version`, or stop the sim |

The bridge reaches a simulator on port 9559 only: leave `sim.config.naoqi.port` at its default. More in [../guides/simulator.md](../guides/simulator.md).

## A verb raises

| Error | Means | Do |
|---|---|---|
| `MotorsOffError` | The verb moves the body and the motors are off | `await bridge.wake_up()` first. The robot can go to rest on its own (a fall, the chest button), so the check is made every time |
| `BusyError` | A behavior the config's `exclusive` block names is playing alone, or you started one while the robot was speaking or moving | Stop the item (`stop_app`, …) or wait for it to end ([api.md](api.md#exclusive-items)) |
| `ValueError: unknown dance …` | The catalog doesn't hold this id; the message lists the ones it holds | Read the catalog (`get_dance_behaviors()`). A simulator has no dances, apps or body actions |
| `NotSupportedError` | This robot can't do it: `sit_down` on a Pepper, a stream it doesn't offer (the depth camera on a Nao), face detection or awareness it lacks | Read `bridge.robot_info` and `bridge.capabilities` to offer only what the robot has ([api.md](api.md#capabilities)) |
| `CommandFailedError` | Naoqi refused, or the posture wasn't reached; Naoqi's error is chained | Read `__cause__`. A posture not reached is often a robot that was held or blocked |
| `NotRunningError` | The session isn't started, or has stopped; `NotConnectedError`, a subclass, when the bridge isn't even connected | Use the bridge inside `async with`, or after `start()` |
| `BridgeError` on a stream | The stream is disabled in the config | Enable it under `streams` ([configuration.md](configuration.md#streams-what-the-bridge-subscribes-to-on-the-robot)) |

## A stream is silent or slow

- **The camera gives 1 to 3 frames a second.** That is a Nao's Wi-Fi: use Ethernet for 10 fps, and `qvga` rather than `vga` ([backends.md](backends.md#what-the-robot-taught-us)).
- **`cameras["bottom"]` gives nothing on a simulator.** naoqi-sim feeds a camera only when its `video_input` gives it a source: the sim profiles render the bottom one (`"bottom": {"source": "render"}`); without a source it answers a placeholder.
- **`on_touch` never fires on a simulator.** Touch its head from naoqi-sim's controls page; the bridge's own tests don't cover touch on a simulator yet.
- **`faces.value.active` is `False`.** Face detection is switched off: that is "unknown", not "nobody" ([../guides/perception.md](../guides/perception.md)).
- **`posture` names something odd during a move.** While `moving` is true it is Naoqi's nearest guess: wait for `not moving`.
- **`sit_down` takes 15 to 25 s on a 2.8 simulator.** It goes through Crouch there ([backends.md](backends.md#naoqi-versions)).

## The viewer doesn't open

- **A warning, and no window**: on the fake there is nothing to mirror, and a simulator the bridge started with its own window already shows the robot.
- **`ViewerError`**: no display, no `mjpython` on macOS (it comes with `mujoco`), the `aldebaran` variant without the meshes (`uv run naoqi-viewer fetch-meshes`), or a launch that timed out ([../guides/viewer.md](../guides/viewer.md)).

## An MCP client shows no tools

- **Run the command by hand** first: `uv run naoqi-mcp-server --config <file>` must start without an error. A config that doesn't load exits 2 with the reason, an unreachable robot exits 1.
- **Give the client absolute paths**, for the project and for the config: it doesn't start the server from your directory.
- **The model answers in text instead of speaking.** Ask explicitly for actions, or use the prompt in [../servers/mcp-server.md](../servers/mcp-server.md).

Still stuck? Open an issue with what you ran, your config and the log: [CONTRIBUTING.md](../../CONTRIBUTING.md).
