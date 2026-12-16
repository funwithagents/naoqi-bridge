# naoqi-bridge

naoqi-bridge lets a program, or an LLM agent, drive a Nao or a Pepper in human terms: *say this, stand up, dance, react, run that app*, and get the robot's touch, posture, joints, microphone, cameras and perception back. It is a Python library over [Naoqi](https://www.aldebaran.com/en), Aldebaran's robot OS, with three ways in:

- **A Python API**: `NaoqiBridge`, one async object with intent-level verbs and streams.
- **An MCP server**: the same verbs as tools for an LLM agent (Claude Desktop, or any MCP client).
- **A JSON WebSocket server**: for a game engine, a web app or another language.

The same code runs on a **real robot**, on a **simulated one** the bridge starts itself (Aldebaran's own NAOqi in Docker, through [naoqi-sim](https://github.com/funwithagents/naoqi-sim)), and on an **offline fake** that needs nothing, so you can write and test an application with no hardware.

> [!IMPORTANT]
> **Unofficial.** naoqi-bridge is an independent project. It is not affiliated with or endorsed by Aldebaran or Maxtronics; NAO, Pepper, NAOqi and Choregraphe are their trademarks. It ships none of their robot software: the simulator downloads Aldebaran's publicly available NAOqi to your machine.

## Quick start

You need [uv](https://docs.astral.sh/uv/), which installs Python (3.12 or later) itself. This runs on the offline fake: no robot, no Docker.

```bash
# 1. A project of your own, with the bridge in it
uv init my-robot-app && cd my-robot-app
uv add "naoqi-bridge @ git+https://github.com/funwithagents/naoqi-bridge"
```

Save this as `hello.py`:

```python
import asyncio

from naoqi_bridge import NaoqiBridge


async def main() -> None:
    async with NaoqiBridge("fake") as bridge:  # "fake": the offline stand-in
        await bridge.wake_up()  # motors on: the verbs that move the body need it
        await bridge.say("Hello, I am Nao.")  # returns once spoken
        dances = bridge.get_dance_behaviors()  # what this robot has installed
        print([dance.id for dance in dances])
        await bridge.dance(dances[0].id)  # returns when the dance ends; cancel the task to stop it
        await bridge.rest()


asyncio.run(main())
```

```bash
# 2. Run it
uv run python hello.py
```

It prints the fake's dances, `['caravan-palace-se', 'eagle-dance', 'gangnam-style', 'thriller-dance']`, and takes a few seconds: nothing is heard and nothing moves, but the fake keeps the timing of speech and dances, so the program runs as it would on a robot.

**Now on a robot.** Change one line; the rest of the program is the same:

```python
async with NaoqiBridge.from_dict({"backend": "real", "robot": {"ip": "192.168.1.42"}}) as bridge:
    await bridge.say("Hello")  # the same program, on the robot
```

Press the robot's chest button to hear its address. The robot really moves: give it room.

**Or on a simulated robot**, with Docker running. Add the `sim` extra, build the simulator's images once (about 20 minutes), and name the backend:

```bash
uv add "naoqi-bridge[sim] @ git+https://github.com/funwithagents/naoqi-bridge"
uv run naoqi-sim fetch-and-build-images --naoqi 2.1
```

```python
SIM = {
    "backend": "sim",
    "sim": {"config": {"naoqi": {"version": "2.1"}, "viewer": {"headless": False}}},
}

async with NaoqiBridge.from_dict(SIM) as bridge:
    await bridge.say("Hello")  # the same program, on a simulated Nao
```

The bridge starts a Nao v5 in a window, speaking on your loudspeaker, and stops it on the way out. `"2.8"` is a Nao v6, `"2.5"` a Pepper ([docs/guides/simulator.md](docs/guides/simulator.md)).

[docs/getting-started.md](docs/getting-started.md) continues from here: the streams, the lifecycle, a config file, failures and cancellation.

## Drive it from an LLM agent

`naoqi-mcp-server` exposes the verbs as [MCP](https://modelcontextprotocol.io) tools: `say`, `wake_up`, `stand_up`, `get_dance_list` then `dance`, `expressive_reaction`, `run_app`, `get_running`, each `stop_*`. In the project above:

```bash
uv run naoqi-mcp-server                          # the fake: every tool answers, nothing moves
uv run naoqi-mcp-server --config my-robot.json   # a robot or a simulator
```

with `my-robot.json` holding the same config as the program, under `bridge`:

```json
{ "bridge": { "backend": "real", "robot": { "ip": "192.168.1.42" } } }
```

An MCP client launches it as a stdio server. For Claude Desktop, in `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "naoqi": {
      "command": "uv",
      "args": ["run", "--project", "/path/to/my-robot-app", "naoqi-mcp-server", "--config", "/path/to/my-robot.json"]
    }
  }
}
```

Then ask it to make the robot wave, speak or dance. [docs/servers/mcp-server.md](docs/servers/mcp-server.md) has the tools, a prompt that works and what an agent gets on each backend.

## Drive it from another application

`naoqi-websocket-server` speaks JSON over a WebSocket: a client sends `{"id": "Command", "data": {"commandUuid": "1", "commandId": "Say", "commandData": {"text": "Hello"}}}` and receives a `CommandEnded` with the result or the reason it failed, while `Touch`, `Joints`, `Audio` and `Frame` messages stream the robot's data. One client at a time.

```bash
uv run naoqi-websocket-server --config my-robot.json   # listens on port 8002
```

[docs/servers/websocket-server.md](docs/servers/websocket-server.md) has the protocol. Ready-made config files for both servers, on the fake, a simulator and a robot, are in [examples/configs/](examples/configs/).

## What you get

| | |
|---|---|
| **Verbs in human terms** | Speech, motors and postures, the eyes, breathing, basic awareness, any installed behavior: a small set of `async` methods, the same on a Nao and a Pepper |
| **A catalog of what the robot has** | Its installed packages sorted into dances, expressive reactions (`Happy`, `Surprised`, `Angry`…), body actions and apps, each playable by id |
| **Failures that say why** | A verb returns `None` or raises a typed error with a message an agent can act on: the motors are off, this dance is unknown and here are the known ones |
| **Everything is cancellable** | Cancel the task awaiting a sentence, a move or a dance and the robot has stopped by the time you hear about it |
| **The robot's senses, as streams** | Touch, posture, joint angles, the microphone as 16 kHz PCM, camera frames with the camera's pose, a Pepper's depth sensor |
| **Perception** | The faces in view, the people present with each arrival and departure, the person the robot's awareness follows, from Naoqi's own modules |
| **One JSON config** | Backend, robot address, streams, simulator and viewer in one file; changing `backend` moves it between the robot, the simulator and the fake |
| **Made to be tested** | The fake records every command for unit tests; a shipped pytest harness runs live tests on a simulator or a robot and skips what the target can't do |

[docs/features.md](docs/features.md) is the full list.

## Install

```bash
uv add "naoqi-bridge @ git+https://github.com/funwithagents/naoqi-bridge"             # a robot, and the offline fake
uv add "naoqi-bridge[sim] @ git+https://github.com/funwithagents/naoqi-bridge"        # plus the simulator
uv add "naoqi-bridge[sim,test] @ git+https://github.com/funwithagents/naoqi-bridge"   # plus the live-test harness
```

The package is not on PyPI: it installs from GitHub.

| Extra | Adds | You need it for |
|---|---|---|
| *(none)* | `qi` (where a wheel exists), `mcp`, `websockets`, `numpy`, `Pillow` | A real robot, the offline fake, both servers |
| `sim` | [naoqi-sim](https://github.com/funwithagents/naoqi-sim), with its viewer | A simulated robot in Docker: a Nao on NAOqi 2.1 or 2.8, a Pepper on 2.5 ([docs/guides/simulator.md](docs/guides/simulator.md)) |
| `viewer` | [naoqi-viewer](https://github.com/funwithagents/naoqi-viewer) | A window mirroring the robot the bridge drives ([docs/guides/viewer.md](docs/guides/viewer.md)) |
| `test` | `pytest` | The shipped harness for your live tests ([docs/guides/testing.md](docs/guides/testing.md)) |

- **Platforms.** `qi`, Naoqi's client library, is a compiled wheel for macOS on Apple silicon, Linux x86_64 and Windows x64: there, everything runs. On an Intel Mac, Linux arm64 or Windows arm64 the package installs and the fake runs; a robot or a simulator fails with an explicit error, never a silent fallback to the fake.
- **uv, rather than pip.** uv finds `qi` on the [funwithagents/libqi-python](https://github.com/funwithagents/libqi-python) fork's package index (PyPI's `qi` is Aldebaran's older 3.1.5) and naoqi-sim and naoqi-viewer on GitHub, with nothing to declare on your side. pip needs `--extra-index-url https://funwithagents.github.io/libqi-python/simple/` and can't install the `sim` and `viewer` extras.
- **The simulator** also needs Docker, and 7 to 11 GB of disk per NAOqi version.

## Compatibility

| naoqi-bridge | naoqi-sim | naoqi-viewer | Python | `qi` |
|---|---|---|---|---|
| 1.0 | 1.0 | 1.0 | 3.12 or later | 3.1.8 or later, from [funwithagents/libqi-python](https://github.com/funwithagents/libqi-python) |

| Robot | NAOqi | On the robot | On the simulator |
|---|---|---|---|
| Nao v5 | 2.1.4.13 | Verified: every live test | In CI, on every change |
| Pepper 1.8a | 2.5.10.7 | Verified: the live tests, motion included. Its wheels and tablet have no verb | In CI, on every change (a Pepper 1.8) |
| Nao v6 | 2.8.7.4 | **Untested**: the author has none. A report of what works is welcome | In CI, on every change |

What each target offers, feature by feature, and what was measured on the robots: [docs/reference/backends.md](docs/reference/backends.md).

**What 1.0 means.** The names exported by `naoqi_bridge`, the config's JSON, the MCP tools and the WebSocket protocol change incompatibly only with a new major version; the WebSocket protocol carries its own version number besides. `bridge.robot`, the escape hatch to the robot layer, and the modules' internals can change in any release. naoqi-sim and naoqi-viewer come pinned to the commits the bridge is tested with.

## Documentation

| | |
|---|---|
| [docs/getting-started.md](docs/getting-started.md) | Your first application, on the fake, then on a simulator or a robot; the lifecycle; the streams; an agent's tools |
| [docs/features.md](docs/features.md) | Everything the bridge gives you |
| [docs/guides/simulator.md](docs/guides/simulator.md) | The simulated robot: install, start or borrow it, what it offers |
| [docs/guides/perception.md](docs/guides/perception.md) | Faces, people and basic awareness: greeting who arrives, following someone |
| [docs/guides/viewer.md](docs/guides/viewer.md) | A window on the robot the bridge drives |
| [docs/guides/testing.md](docs/guides/testing.md) | Unit tests on the fake, live tests with the shipped harness |
| [docs/servers/mcp-server.md](docs/servers/mcp-server.md) | The MCP server, its tools, plugging it into a client |
| [docs/servers/websocket-server.md](docs/servers/websocket-server.md) | The WebSocket server and its protocol |
| [docs/reference/api.md](docs/reference/api.md) | Every verb, value and error; the catalog; the streams; cancellation |
| [docs/reference/configuration.md](docs/reference/configuration.md) | Every config field and its default; the server configs; the CLIs |
| [docs/reference/backends.md](docs/reference/backends.md) | The fake, the simulator and the robots: what each offers, how far each is validated |
| [docs/reference/troubleshooting.md](docs/reference/troubleshooting.md) | The errors you may meet, and what to do |

[docs/index.md](docs/index.md) lists them by task. The design behind each page is in [specs/](specs/_index.md); feedback, pull requests and working on the bridge itself are in [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Apache-2.0: see [LICENSE](LICENSE) and [NOTICE](NOTICE). The simulator's software keeps its own licenses, which [naoqi-sim](https://github.com/funwithagents/naoqi-sim#license) lists.
