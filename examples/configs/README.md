# Config profiles

One bridge config per way of running the bridge: copy the one that matches what you have. Each is a bare `NaoqiBridgeConfig` document, every field of which is in [docs/reference/configuration.md](../../docs/reference/configuration.md). Use it from code, `NaoqiBridge(NaoqiBridgeConfig.from_json_file("sim-nao.json"))`, run it in the [control panel](../../docs/guides/control-panel.md), or edit a copy in the config app:

```bash
uv run python -m examples.control_panel --config examples/configs/sim-nao.json
uv run python -m examples.config_app path/to/your-copy.json
```

| Profile | For | What differs | What the machine needs |
|---|---|---|---|
| [fake.json](fake.json) | development and tests, with no robot and no simulator | `fake` | nothing |
| [real.json](real.json) | a Nao or a Pepper on the network: the bridge reads which one at connect | `real`, `robot.ip` to edit; a `viewer` block, off | libqi for this platform (in the base install); the robot reachable |
| [sim-nao.json](sim-nao.json) | a simulated Nao v5, NAOqi 2.1, in the sim's window, its top camera fed by your webcam; the window draws the head cameras and the people NAOqi perceives | `sim`, `naoqi.version` `"2.1"` | the `naoqi-bridge[sim]` extra, Docker, the 2.1 images built once |
| [sim-pepper.json](sim-pepper.json) | a simulated Pepper 1.8, NAOqi 2.5, as above | `sim`, `naoqi.version` `"2.5"` | as above, the 2.5 images |
| [full.json](full.json) | looking up a field: every field the config has, kept complete by the tests; the control panel's default | `fake`, with a `sim` block ready, so `"backend": "sim"` is the one change to the simulator | nothing |

Every profile but `full.json` streams the joints, the front microphone and the top camera (`qvga`, 10 fps; the bottom camera too in the sim profiles, rendered from the window's scene, and present but off elsewhere), and turns on both perceptions, faces and people; touch has no switch and is always on.

**The robot's state** (`state`): no profile sets any of it, so the bridge leaves the robot as it finds it, puts back what a behavior changed once it ends, and puts back the state it found when it stops. `full.json` names every field, each `null` (leave it); set `"awake": true`, `"posture": "Stand"` or `"awareness": {"enabled": true}` to have the robot ready at start ([docs/reference/configuration.md](../../docs/reference/configuration.md)).

**The sim profiles** start a naoqi-sim with the bridge and stop it with the bridge, or use the one `naoqi-sim run` already runs and leave it running (`"spawn": "auto"`). The top camera is your webcam (macOS asks once for the terminal's permission); set `"source": "render"` for a camera rendered from the window's 3D scene. Build a version's images once per machine: `uv run naoqi-sim fetch-and-build-images --naoqi 2.1` (or `2.5`). For a Nao v6's NAOqi, set `"version"` to `"2.8"` in `sim-nao.json`: the 2.8 sim sits through Crouch, in 15 to 25 s. `sim.config` is a naoqi-sim config as it is ([docs/guides/simulator.md](../../docs/guides/simulator.md)).

**The viewer** ([docs/guides/viewer.md](../../docs/guides/viewer.md)): in `real.json`, set `"enabled": true` to open a window mirroring the robot, with the commanded pose as a ghost, the head cameras and the people NAOqi perceives. It needs the `naoqi-bridge[viewer]` extra (or `[sim]`, which brings it) and a display; `uv run naoqi-viewer fetch-meshes` once per machine draws Aldebaran's meshes instead of the placeholder model.

The servers wrap a profile in a server config: [../server_configs/](../server_configs/).
