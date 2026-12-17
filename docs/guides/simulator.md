# The simulator: naoqi-sim

The `sim` backend runs [naoqi-sim](https://github.com/funwithagents/naoqi-sim): Aldebaran's own NAOqi, the software every one of their robots runs, in a local Docker container, with the robot's devices replaced by your machine's (the loudspeaker, the microphone, a camera rendered from a 3D scene or your webcam) and a window showing the robot. The simulated robot is a Nao or a Pepper, as the NAOqi version decides. The bridge reaches it over `qi` exactly as it reaches a robot, so everything on this side runs unchanged: the verbs, the catalog, the streams, both servers. What the backend adds is **starting and stopping the sim with the bridge**, from the config, and knowing the sim is the NAOqi version asked for. The design is in [specs/sim.md](../../specs/sim.md).

Three NAOqi versions are available, each with the robot that ran it: **2.1** (2.1.4.13, a Nao v5), **2.5** (2.5.10.7, a **Pepper** 1.8) and **2.8** (2.8.7.4, a Nao v6). The three run in the bridge's CI on every change.

## Install

The `[sim]` extra, Docker (Docker Desktop on macOS and Windows), and once per machine the images, built from Aldebaran's public downloads:

```
uv add "naoqi-bridge[sim] @ git+https://github.com/funwithagents/naoqi-bridge"   # or uv sync --dev in a checkout
uv run naoqi-sim fetch-and-build-images --naoqi 2.1 2.5 2.8   # or only the ones you want
uv run naoqi-sim fetch-meshes                  # optional: Aldebaran's meshes in the window, after a license prompt
```

The build fetches the Choregraphe suite of each version and the `animations` package, hash-checked, and keeps them in the user data folder (about 7 GB a version with its image, 11 GB for 2.8, plus 1.5 GB once for the engines). The bridge never builds images itself: a missing or outdated one fails `start()` with naoqi-sim's message, which names the command. The extra exists where `qi` does (macOS arm64, Linux x86_64, Windows x64).

## Start it with the bridge, or borrow it

```json
{
  "backend": "sim",
  "sim": {
    "spawn": "auto",
    "config": { "naoqi": { "version": "2.1" } }
  }
}
```

`sim.config` is a naoqi-sim config as it is: paste one in, copy it back out to `naoqi-sim run --config`, unchanged. `naoqi.version` picks `"2.1"`, `"2.5"` (a Pepper) or `"2.8"`; the rest sets the sim's devices and window ([naoqi-sim's config](https://github.com/funwithagents/naoqi-sim)):

| Block | Sets | For example |
|---|---|---|
| `viewer` | The sim's window, or none | `{"headless": true}` for a server or a test |
| `audio_output` | Where the robot's voice goes | `{"mode": "silent"}`; a recording to a WAV file |
| `audio_input` | What the robot hears | `{"source": "mic"}`, your microphone; `"fake"`, silence plus what a test plays into it |
| `video_input` | What the cameras see | the rendered scene (the default for the top camera); `{"top": {"source": "webcam", "device": 0}, "bottom": {"source": "render"}}`, the sim profiles' choice |
| `speech` | The speech engine | its voice and rate |

`spawn` says who owns the sim:

| `spawn` | A sim already runs on this machine | None runs |
|---|---|---|
| `auto` (default) | borrow it, leave it running on exit | start one, stop it on exit |
| `always` | `RobotConnectionError` | start one, stop it on exit |
| `never` | borrow it | `RobotConnectionError`, naming `naoqi-sim run` |

A borrowed sim must be the version `naoqi.version` asks for, or `connect()` fails naming both; the bridge never drives another version than the config says. The device settings of `sim.config` apply only to a sim the bridge starts: a borrowed one runs as whoever started it set it up. The bridge reaches a sim on port 9559 only: naoqi-sim can run several robots side by side on other ports (`naoqi.port`), which the bridge doesn't follow yet, so leave `naoqi.port` at its default and run one sim at a time.

Starting a sim takes the container's boot: about 5 s on 2.1, 6 s on 2.5 (and its tablet's browser), 15 s on 2.8, after Docker has the images. Stopping the bridge then takes the few seconds of `docker compose down`; the package store volumes stay, so a package installed into the sim survives.

**Run it by hand**, to be borrowed across several bridge sessions, or to watch it while a server runs:

```
uv run naoqi-sim run --naoqi 2.1 --viewer --mic --controls     # a Nao v5 in its window, hearing your microphone, its controls page open; Ctrl-C stops it
uv run naoqi-sim run --naoqi 2.5 --viewer --mic --controls     # a Pepper
uv run naoqi-sim run --config my-nao.json                      # a naoqi-sim config file of your own
uv run naoqi-sim status                                        # the containers and the robot's state
uv run naoqi-sim logs --follow
uv run naoqi-sim cleanup                                       # after a run that died without stopping
```

[examples/configs/](../../examples/configs/) has the block ready: `sim-nao.json` (2.1) and `sim-pepper.json` (2.5). The servers take the same `sim` block: `examples/server_configs/mcp-sim.json` and `websocket-sim.json` run the 2.1 sim with its window, the top camera fed by your webcam, the head cameras and the people NAOqi perceives drawn in the window (naoqi-sim's defaults are headless, with no camera source), `spawn: "auto"`. For the rendered scene instead of the webcam, set `"source": "render"`. macOS asks once for the terminal's permission to use the camera.

## What a sim offers

A sim is a desktop NAOqi with naoqi-sim's replacements for the devices it lacks, driving a simulated Nao or Pepper. From the bridge's side ([../reference/backends.md](../reference/backends.md) has the full matrix):

- **Speech, language, postures, motors, breathing, eyes, basic awareness**: as on a robot, the voice through naoqi-sim's engine.
- **Joints and posture**: NAOqi's own model of the body, reported as on a robot. The posture families differ by version: Crouch is `Standing` on 2.1 and `Crouching` on 2.8.
- **Audio**: the configured source, every chunk; `audio_input.source: "fake"` lets a test play a WAV file into the robot's ears through naoqi-sim's API ([testing.md](testing.md)).
- **Cameras**: the top camera, rendered from the scene the window shows, or your webcam.
- **Perception**: naoqi-sim's own engine behind NAOqi's face detection and people perception, on what the top camera sees: your webcam, or a face a test places in the scene ([perception.md](perception.md)).
- **Touch**: naoqi-sim simulates the touch sensors, pressed from its controls page (`naoqi-sim run --controls`) or its Python API. The bridge's live tier doesn't press them yet, so `on_touch` on a sim is not covered by the bridge's tests.
- **The catalog**: the `animations` package only, so the expressive reactions (`Happy`, `Proud`, `Surprised`, `Angry`… every type but `HeadTouched`) and nothing else: no dances, no apps, no body actions. Aldebaran's packages are a robot owner's own. A package you install into the sim stays in its packages volume; the bridge's tests don't cover a sim with packages installed.
- **A Pepper, on 2.5**: the same bridge, which reads that it drives a Pepper (`bridge.robot_info.model == "pepper"`). A Pepper has no Sit: `sit_down()` raises `NotSupportedError` and moves nothing. `wake_up()` also stands it up, into `StandInit` (16 s on the sim), and after `stand_up()` its posture reads `StandInit`: a Pepper's Stand and StandInit are nearly the same shape. At rest its head hangs down, so its camera sees the floor: wake it before you look for faces. The joints include its three wheels; the top camera is at 1.17 m when it stands. Its tablet runs, but the bridge has no verb for it, nor for the wheels.
- **Sit on 2.8**: the 2.8 desktop suite has no inertial sensor, and its posture manager won't go from Stand to Sit; the bridge sits a 2.8 sim through Crouch, which works and takes 15 to 25 s. A 2.8 robot has the sensor and is expected to sit directly.

## When it doesn't start

`connect()` (or the `start()` that connects) raises `RobotConnectionError` with naoqi-sim's message, which says what to do; the servers' CLIs exit 1 on it.

| Message says | Do |
|---|---|
| Docker isn't running or isn't installed | start Docker Desktop, or install Docker |
| images missing or outdated | `uv run naoqi-sim fetch-and-build-images --naoqi <version>` (again, after naoqi-sim moved) |
| port 9559 in use, not a naoqi-sim | stop what listens there (a Choregraphe virtual robot, say); `uv run naoqi-sim cleanup` for a dead sim |
| a sim already runs, `spawn: "always"` | use `auto` to borrow it, or stop it |
| no sim to borrow, `spawn: "never"` | `uv run naoqi-sim run --naoqi <version>`, or `auto` |
| the running sim is NAOqi 2.8, the config asks for 2.1 (or any two versions) | change `naoqi.version`, or stop the sim |
| `backend: "sim"` needs `naoqi-bridge[sim]` (a `ConfigError`, at load) | install the extra, on a platform with `qi` |
