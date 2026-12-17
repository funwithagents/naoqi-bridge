# The control panel

A web page that drives a Nao or a Pepper by hand through `NaoqiBridge`. Every verb has a button. The page shows the robot's posture, its motors, the cameras with the faces Naoqi finds, the people present, the person awareness follows, touch, the microphone level and the joints, all kept fresh. Its **Setup** tab chooses the backend, edits the config, installs the extra the config needs, builds the simulator's images and tests the connection.

It is a manual test and demo tool in the repository's `examples/`, not part of the installed package. It needs a checkout of the repository. The design is [specs/control_panel.md](../../specs/control_panel.md), and the Setup tab is drawn from [specs/setup.md](../../specs/setup.md).

## Run it

From the repository root, after `uv sync` (the `demo` group, with Gradio and app-setup, is synced by default):

```bash
uv run python -m examples.control_panel
```

Open <http://127.0.0.1:7860>. The first launch writes the default config, [examples/configs/full.json](../../examples/configs/full.json) (every field of the config), into the panel's folder (`~/.config/naoqi-bridge-control-panel`) and starts a session on the **offline fake**, so every button answers with nothing installed.

| Option | What it does |
|---|---|
| `--folder DIR` | Use another folder for the saved config, its `.env` and the launch choice |
| `--config FILE` | Run a config file as it is, read-only; the session starts at launch unless `--no-start` |
| `--start` / `--no-start` | Start the session at launch, or not, for this launch only (otherwise the Setup tab's checkbox decides) |
| `--host`, `--port` | Where the web server listens (default `127.0.0.1:7860`) |

The panel runs from its folder: the Setup tab edits the folder's `config.json` and saves it there, and the next launch starts from it. `--config` runs a file instead, as it is: the Setup tab shows it and never writes it.

The panel's config is a bare bridge config, the object [configuration.md](../reference/configuration.md) describes, with no `server` block around it. [examples/configs/](../../examples/configs/) has one per setup, to run as they are:

```bash
uv run python -m examples.control_panel --config examples/configs/sim-nao.json      # a simulated Nao, NAOqi 2.1
uv run python -m examples.control_panel --config examples/configs/sim-pepper.json   # a simulated Pepper, NAOqi 2.5
```

For your robot, copy `real.json`, set `robot.ip`, and pass the copy.

To edit a config file without running a session:

```bash
uv run python -m examples.config_app path/to/config.json
```

## Move to the simulator or a robot

In the **Setup** tab, change `backend`:

- **`sim`**: the `sim` block of the default config runs NAOqi 2.1 with naoqi-sim's window and its top camera. The tab checks that the `sim` extra is installed, that Docker runs and that the version's images are built. **Prepare** builds them (gigabytes, tens of minutes the first time), the same as `uv run naoqi-sim fetch-and-build-images --naoqi 2.1`. [guides/simulator.md](simulator.md) has the rest.
- **`real`**: set `robot.ip` to the robot's address. The tab checks that this platform has libqi.

**Save**, then **Test** connects once and says which robot it found. **Start** on the Robot tab runs the session. While a session runs, the saved config is locked: Stop it to change the config.

## The Robot tab

The sections come in the order you use them, each in a frame of its own:

1. **What the robot senses**: the chosen camera, shown as a mirror, with each face boxed and labelled with its id (and the depth camera's picture on a Pepper that streams it), the mic level under it; the faces in view, the people present (`●` the one awareness follows, `◎` the one it was asked to engage) and whom awareness follows; the state table (the robot, motors, posture, awareness, touch, what is running).
2. **Motors and posture**: Wake up, Rest, Stand, Sit (greyed on a Pepper, which has no Sit), Stop move.
3. **Awareness and perception**: start awareness in a mode, optionally toward a person by id; face detection and people perception on or off.
4. **Speak and play**: Say and Stop; a Dance, a Reaction, a Body action, an App from the robot's catalog, each with Play and Stop; any behaviour by its Naoqi name. Items configured as exclusive are marked ([api.md](../reference/api.md#exclusive-items)).
5. **Robot state and settings**, folded: the speech language, the eyes' colour, breathing on or off per chain; Autonomous Life's state, the autonomous abilities on or off, the volume; **Read the state** shows the whole state as the robot answers it (Autonomous Life, motors, posture, breathing, awareness, abilities, the eyes, language, volume).
6. **Logs**, folded: each verb's outcome; the events (arrivals, departures, touches, posture changes, awareness changes); the joints in degrees.

Every button that starts something lasting has a Stop beside it. Stop cancels the verb, and the bridge stops the effect on the robot before the verb returns ([api.md](../reference/api.md#cancellation)).

Every button is also a named endpoint, so a script can drive the same session:

```python
from gradio_client import Client

Client("http://127.0.0.1:7860").predict("eagle-dance", api_name="/dance")
```

## What it shows honestly

The panel shows what the bridge reports. On the fake, the camera frames are synthetic, the microphone is silent, and nobody is ever in view. On a sim, the catalog is the sim's installed packages. A refusal (motors off, a busy exclusive behaviour, a posture the robot lacks) shows as a message with the bridge's reason.
