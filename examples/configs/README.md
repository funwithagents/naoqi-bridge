# Example configs

Ready-to-use server configs (see [specs/config.md](../../specs/config.md)). Each file has a `bridge` block (a `NaoqiBridgeConfig`) and a `server` block (that server's own settings).

| File | Server | Robot | Streams |
|---|---|---|---|
| `mcp-fake.json` | `naoqi-mcp-server` | fake | none |
| `mcp-real.json` | `naoqi-mcp-server` | real (edit `robot.ip`) | none |
| `websocket-fake.json` | `naoqi-websocket-server` | fake | joints, audio, top camera |
| `websocket-real.json` | `naoqi-websocket-server` | real (edit `robot.ip`) | joints, audio, top camera |
| `mcp-sim.json` | `naoqi-mcp-server` | sim, NAOqi 2.1 | none |
| `websocket-sim.json` | `naoqi-websocket-server` | sim, NAOqi 2.1 | joints, audio, top camera |

Touch has no switch and is always on, so every file streams it.

`panel.json` is different: a bare bridge config (no `bridge` / `server` blocks), the [control panel](../../docs/guides/control-panel.md)'s default. It runs the fake with joints, audio, the top camera and both perceptions on, and holds a `sim` block, so `"backend": "sim"` is the one change to the simulator.

```bash
uv run python -m examples.control_panel --config examples/configs/panel.json
```

```bash
uv run naoqi-mcp-server --config examples/configs/mcp-fake.json
uv run naoqi-websocket-server --config examples/configs/websocket-real.json
```

To go from the robot to the fake, change `"backend"` to `"fake"`; the `robot` block can stay.

The `sim` files run a simulated Naoqi robot ([specs/sim.md](../../specs/sim.md)): they need the `naoqi-bridge[sim]` extra, Docker and, once per machine, `uv run naoqi-sim fetch-and-build-images --naoqi 2.1`. `sim.config` is a naoqi-sim config as it is (here 2.1 with the sim window and its top camera rendered, naoqi-sim's defaults otherwise: speech on the loudspeaker). With `"spawn": "auto"` the server starts the sim and stops it when it ends, or uses the one `naoqi-sim run` already runs and leaves it running. Change `"version"` to `"2.8"` for a Nao v6's NAOqi (the 2.8 sim sits through Crouch, in 15 to 25 s) or to `"2.5"` for a Pepper, after building that version's images. Its touch input is naoqi-sim's own (its Python API and controls page); the bridge's live tier does not use it yet. More in [docs/guides/simulator.md](../../docs/guides/simulator.md).

The `real` files carry a disabled `viewer` block ([specs/viewer.md](../../specs/viewer.md)): set `"enabled": true` to open a window mirroring the robot, with the commanded pose as a ghost. It needs the `naoqi-bridge[viewer]` extra (or `[sim]`, which brings it) and a display; `uv run naoqi-viewer fetch-meshes` once per machine draws Aldebaran's meshes instead of the placeholder model.
