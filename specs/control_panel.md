---
code:
  - examples/control_panel/__init__.py
  - examples/control_panel/__main__.py
  - examples/control_panel/controller.py
  - examples/control_panel/session.py
  - examples/control_panel/app.py
  - examples/config_app/__init__.py
  - examples/config_app/__main__.py
  - examples/configs/full.json
tests:
  - tests/test_control_panel.py
---

# Control panel (`examples/control_panel`)

**Status:** Implemented

## Purpose

A Gradio web app for driving a Nao or a Pepper by hand through [bridge.md](bridge.md)'s `NaoqiBridge`. Every verb has a button, and what the robot senses and does is on screen and kept fresh: its posture and motors, the cameras with the faces Naoqi found, the people present and the person awareness follows, touch, the microphone, the joints. It is a **manual test and demo tool**, not part of the shipped package. It lives in `examples/` and installs through the `demo` dependency group.

Its config is set up in the page itself. The panel is built on the panels of `app-setup` (a `demo` group dependency) over the bridge's [setup contract](setup.md). So the same page chooses the real robot, the simulator or the offline fake, installs the extra the config needs, builds naoqi-sim's images, checks the connection, then runs a session on it.

It is also the worked example of calling the async API from sync code: a background event loop that sync callables submit to. And it lets a person press [bridge.md](bridge.md)'s "Cancellation" contract: there is a Stop button next to every verb that takes time (speech, a posture move, a dance, a reaction, a body action, an app, a behaviour).

## Core concepts / Decided

### Layout and how it runs

```
examples/control_panel/
  __init__.py      # package marker
  __main__.py      # `python -m examples.control_panel`
  controller.py    # ControlPanelController: no gradio, owns the bridge session
  session.py       # RobotSession: no gradio, the controller built from the saved config at Start
  app.py           # APP, build_page(model, session) -> gr.Blocks, open_panel(argv), main(argv)
examples/config_app/
  __init__.py      # open_model(argv), main(argv): one config file in the Setup tab, no session
  __main__.py      # `python -m examples.config_app`
examples/configs/
  full.json        # the panel's default config: every field of the bridge config
```

- **Layers, the lower ones without gradio.** `controller.py` imports the bridge, NumPy and the standard library only, so `tests/` exercise it on the `fake` backend without Gradio. `session.py` adds app-setup's model and still no Gradio. `app.py` is the Gradio wiring: it maps components to controller calls and adds nothing the controller cannot do.
- **Run as a module** from the repo root, so the example package imports the same way from the command line and from `tests/` (pytest's `pythonpath` gets `.`). It runs from its folder or from a config file, and a third command edits a config file without a session:

  ```
  uv run python -m examples.control_panel [--folder DIR] [--env PATH] [--host ADDRESS] [--port N] [--start | --no-start]
  uv run python -m examples.control_panel --config FILE [--env PATH] [--host ADDRESS] [--port N] [--no-start]
  uv run python -m examples.config_app FILE [--env PATH] [--host ADDRESS] [--port N]
  ```

  `--folder` and `--config` are app-setup's `add_config_arguments` (one or the other), opened by its `open_source`. `--host` / `--port` place the web server (default `127.0.0.1:7860`).
- **The app is bare: its config is the bridge's document.** `App(..., bare=True)`: the folder's `config.json`, a `--config` file, the config app's file and the default config each hold the bridge's config document itself, the object `NaoqiBridgeConfig.from_dict` reads, with no section around it. Every profile of `examples/configs/` is one, and runs as it is with `--config` ([config.md](config.md), "Example files"). A server config (`{"bridge": …, "server": …}`, `examples/server_configs/`) is not one: its `bridge` block is.
- **From its folder** (the default). The folder (app-setup's default, `~/.config/naoqi-bridge-control-panel`) holds the saved config (`config.json`), the `.env` and the launch choice (`launch.json`). An empty folder starts from the **default config**, [examples/configs/full.json](../examples/configs/full.json), every field of the bridge config, which app-setup writes there at first launch:
  - `backend: "fake"`, so a first launch runs on any machine with nothing to install, and every control answers.
  - Every stream the panel shows: joints every 0.2 s, audio, the top camera at QVGA 10 fps. The bottom camera is present but off, and so is the depth camera (a NAO has none).
  - Face detection and people perception on. The `state` block names every field, each `null`: the session sets nothing on the robot (awareness, which moves it, included), puts back what a behavior changed, and puts back the state it found at Stop ([state.md](state.md)).
  - A `sim` block for NAOqi 2.1 with naoqi-sim's window (the head cameras and the people drawn in it) and the top camera fed by the webcam, a disabled `viewer` block, nothing exclusive, and an empty `robot.ip`. Changing `backend` to `sim` runs the simulator. Changing it to `real` asks for the address, and `check_config` says so (`robot.ip is required for the real backend`).
- **From a config file** (`--config FILE`). The file runs as it is: it is read, never written. The Setup tab shows it read-only (Check, Install, Prepare and Test still work, with no Save), and the file's directory is where its `.env` is. The session starts at launch unless `--no-start`, since naming a file to run is asking for it to run. A missing or unreadable file stops the launch with the reason (`parser.error`). The folder is not touched.
- **A config app** (`examples/config_app/`). `python -m examples.config_app FILE` serves app-setup's `config_page` over the file: the panel's `APP`, `add_config_app_arguments`, `open_config_app`, and the Setup tab with Save writing the bare document back to the file, with no session. The file must exist (copy a profile of [examples/configs/](../examples/configs/)); a missing one is refused with the reason. `--port` defaults to Gradio's (the first free port from 7860), so it can run next to the panel.
- **The session starts at launch** (`App(autostart=True)`). From its folder, the folder's launch choice (the Setup tab's "Start the session when the app launches") decides, and `--start` / `--no-start` override it for one launch. From a file, it starts unless `--no-start`. `open_panel(argv)` does everything short of the web server: the options parsed, the source opened, the model built, the session started. Tests drive it with the fake. A saved config with blockers (its problems, a required item missing) starts nothing: the blockers are logged and shown on the Robot tab, which starts once they are fixed. Ctrl+C stops the server, then the session (which releases a sim the bridge started).
- **No Secrets tab.** The bridge's config names no key (no `x-secret-env` field), so the tab would always be empty. The `.env` is still loaded (`--env`), for a later block that names one.
- **Dependencies: the `demo` group.** `demo = ["gradio>=6,<7", "app-setup[ui]"]`, with app-setup pinned to a commit of `https://github.com/funwithagents/app-setup` in `[tool.uv.sources]`, as naoqi-sim is ([project.md](project.md)). The `sim` and `viewer` extras the panel can run are already in the `dev` group. `demo` is its own group so it can be left out (`uv sync --no-group demo`). It is in `[tool.uv] default-groups` next to `dev`, so a normal sync and every CI job have it: `ruff` and `pyright` cover `examples/` (pyright's `include`), and the fast tier runs the panel's tests and the setup contract's conformance check.

### The controller: one bridge session on a background loop

`ControlPanelController(config)` owns exactly one `NaoqiBridge` and exposes it to synchronous callers (Gradio runs its handlers in worker threads).

- **Lifecycle.** `start(timeout=None)` spawns a daemon thread running its own asyncio loop, which awaits `NaoqiBridge.start()` there. It then caches the catalog, starts the meters and the event followers (below), and waits. `start` returns once `bridge.start()` has returned, or re-raises what bring-up raised (the thread is gone by then). A timeout, or `stop()` during bring-up, cancels the bring-up task, and the bridge unwinds what it started ([bridge.md](bridge.md) "Cancellation"). `stop()` cancels every verb in flight and ends the loop's wait. The loop then awaits `bridge.stop()` (in a `finally`, so it runs whether the wait ended or the session failed), and `stop()` joins the thread. `with controller:` is `start()` / `stop()`. Every verb raises `BridgeError` when the controller is not running.
- **The catalog**, read once at start from the bridge's lists ([bridge.md](bridge.md) "Behavior catalog"): `catalog.dances`, `catalog.reactions`, `catalog.body_actions`, `catalog.apps`, each a list of `CatalogItem(id, label, exclusive)`. The label is the item's English name (the id for a reaction type), and `exclusive` is `bridge.is_exclusive(kind, id)` ([bridge.md](bridge.md) "Exclusive behaviors").
- **Instant verbs are plain blocking calls.** Each submits the coroutine to the loop and waits for its result:
  - `is_awake()`
  - `wake_up()`, `rest()`
  - `set_language(language)`, `set_eyes(color)`, `set_breathing(enabled, chain)`
  - `start_awareness(engagement_mode, tracking_mode, person_id=None)`, `stop_awareness()`
  - `set_face_detection(enabled)`, `set_people_perception(enabled)`
  - `read_state()`, `set_volume(volume)`, `set_autonomous_life(state)`, `set_autonomous_ability(ability, enabled)` ([state.md](state.md) "Verbs")

  Bridge errors (`MotorsOffError`, `BusyError`, `NotSupportedError`, `CommandFailedError`, …) and `ValueError`s reach the caller unchanged.
- **Spanning verbs block for their whole effect and can be stopped from another thread.** Each takes one **slot**:

  | Slot | Verb(s) | Stop |
  |---|---|---|
  | `say` | `say(text)` | `stop_saying()` |
  | `posture` | `stand_up()`, `sit_down()` | `stop_posture()` |
  | `dance` | `dance(id)` | `stop_dance()` |
  | `reaction` | `expressive_reaction(type)` | `stop_reaction()` |
  | `body_action` | `body_action(id)` | `stop_body_action()` |
  | `app` | `run_app(id)` | `stop_app()` |
  | `behavior` | `run_behavior(name)` | `stop_behavior()` |

  A verb returns `True` when it completed and `False` when it was stopped. A stop cancels every task in flight in that slot, on the loop thread. It then waits until those verbs have returned and reports how many it stopped. The bridge stops the effect *before* re-raising its `CancelledError`, so that wait is the guarantee that the robot is silent, the move stopped or the behaviour no longer running ([bridge.md](bridge.md) "How a spanning verb stops"). `busy` lists the slots that hold a verb.
- **`snapshot()`** reads everything the state table shows in one call and returns a `PanelState`:
  - `backend`, and `robot`, the robot's line from `bridge.robot_info` ("a NAO (Nao V5)", "a Pepper (Juliette 1.8a)", "an unknown robot").
  - `motors`: `"on"` / `"off"` from `is_awake()`, or the error's text when the read failed.
  - `posture`: `bridge.posture`'s `posture` (`family`), with `→ Stand` while a bridge move is under way, `—` when unknown.
  - `awareness`: `off`, or `on (<engagement>, <tracking>)` with whom it follows.
  - `faces` / `people`: how many are in `bridge.faces` / `bridge.people`, `-1` while that perception is inactive.
  - `touch`: each head sensor, touched or not, as `on_touch` last said.
  - `running`: what the bridge says is playing, from `current_dances`, `current_expressive_reactions`, `current_body_actions`, `current_apps` and `current_behaviors`.
  - `busy`, `mic_level`, and `mic_sample_rate` (`None` with the audio stream off).

  Every field is a property of the bridge except `motors`, which is an `is_awake()` round trip.
- **The cameras.** `cameras` lists what can be shown: each enabled colour camera (`top`, `bottom`), then `depth` when `streams.depth_camera` is enabled. `camera_frame_rgb(camera)` returns that feed's newest frame flipped from BGR to RGB into a **copy** (the feed's image is shared and read-only), or `None` before the first. `depth_frame_rgb()` turns the newest depth frame into a grey image, near light and far dark, scaled over 0.3–4 m. A zero ("no reading") is black.
- **The faces on the picture.** `face_view(camera)` reads one `bridge.faces` report and returns a `FaceView`: `active`, `camera` (the camera the faces were found in), and the faces as `ShownFace(face_id, box, distance, identity)`. `box` is the face's normalised centre and size in the picture, projected from Naoqi's angles through the shown frame's field of view: `x = 0.5 − alpha / hfov`, `y = 0.5 + beta / vfov`, `w = size_x / hfov`, `h = size_y / vfov`. Faces found in another camera than the one shown are not drawn on it. `draw_faces(frame, faces)` returns a copy of an RGB frame with a green rectangle on each face's box and its `#<face_id>` label above it (below when there is no room), drawn with plain NumPy and a built-in 3×5 bitmap font of digits and `#`, scaled with the frame's height. There is no vision code. The picture is not mirrored: left on screen is the robot's left of the image.
- **`people_view()`** returns a `PeopleView` from one read of `bridge.people` and `bridge.awareness`: `active`, the `Person`s ([perception.md](perception.md)), `tracked_person_id` (whom awareness follows), `engaged_person_id` (whom `start_awareness` asked for) and `awareness_running`.
- **`joints()`** returns `bridge.joints`' newest sample as `(name, degrees)` pairs, empty with the stream off or before the first sample.
- **The events.** Tasks on the loop follow `bridge.people.changes(every=True)`, `bridge.awareness.changes(every=True)` and `bridge.posture.changes(every=True)`, plus `bridge.on_touch`, so an arrival or a touch is never missed between two refreshes. The panel keeps the last `EVENTS = 50` as timestamped lines (`HH:MM:SS.mmm`, when the panel received them), and **`events()`** returns them newest first. The lines come from pure functions:
  - `describe_people_change(previous, report)`: `#4 arrived`, `#3 left (left)` / `(reset)` / `(stopped)`, `#4 identified as <name>`, `people perception on` / `off`.
  - `describe_awareness_change(previous, report)`: `awareness on (SemiEngaged, Head)` / `off`, `awareness follows #4` / `follows nobody`, `engaged #4` / `engagement ended`.
  - `describe_posture_change(previous, state)`: `posture Stand (Standing)` when it settles on a new one, `moving to Stand` when a bridge move starts.
  - `describe_touch(event)`: `head front touched` / `released` (`middle`, `rear`).
- **The mic meter.** With the audio stream on, a task iterates `bridge.audio_input()` (mono int16) and keeps `mic_level`, the RMS of the latest chunk on a 0–1 scale. It is held with a short exponential decay so that a refresh every 0.5 s still shows a burst, and paced at half a chunk's duration so it never spins on a backend that always has a chunk ready (the fake). A failing tap is logged and leaves the level at 0; it never brings the panel down. On the fake the level reads 0, since its capture is silence.

### The session: `RobotSession`

`RobotSession` (`session.py`) is the one session the page runs, built when Start asks for it. It mirrors app-setup's lifecycle:

- **`start(model, timeout=None) -> list[str]`** reads the saved config (`model.saved_config()`). With blockers (`model.blockers(saved)`: the config's problems and its **required** items missing) it returns them and builds nothing. Otherwise it builds a `ControlPanelController` from the section (`NaoqiBridgeConfig.from_dict(model.used_config(saved)["naoqi"])`) and starts it, returning `[]`, or the one reason it could not (a bring-up that raised, a timeout). Already running, it returns `[]` and keeps the session.
- **`stop() -> bool`** stops the controller (its verbs, the session, a sim it started) and forgets it. It returns `False` when nothing ran.
- **`status`**: `starting` from a Start until the session runs or did not start, `running`, `stopping` from a Stop until it is stopped, otherwise `stopped`. The Start and Stop buttons follow it.
- **`locked()`** is true from Start until the stop has finished. It is what the model's `locked` is given, so the Setup panel refuses Save and Reset while a session runs on the saved config.
- **`require()`** is the running controller, or else a `BridgeError` ("no session is running: press Start"), which every Robot-tab handler turns into a toast.

### The UI

`APP` declares the app to app-setup: `App(name="naoqi-bridge-control-panel", title="Naoqi control panel", host="naoqi-bridge", sections=(Section("naoqi", naoqi_bridge.setup, title="Naoqi robot"),), default_config=DEFAULT_CONFIG, autostart=True, bare=True)`, where `DEFAULT_CONFIG` is the document in `examples/configs/full.json`. The host is the bridge itself, so "Install missing extras" installs its own extras (`sim`, `viewer`) from its lock. `build_page(model, session)` returns a `gr.Blocks` with two tabs: **Robot** first, then app-setup's **Setup** panel (`setup_panel(model)`). It opens on **Robot** when the session started at launch (`build_page(..., started_at_launch=True)`), with its blockers shown there if it could not start; otherwise it opens on **Setup**.

The Robot tab reads top to bottom:

- **The session line.** **Start** and **Stop**, and a line saying `starting…`, the backend and robot running, `stopping…`, `no session`, or the blockers as a list. Under it is app-setup's `unsaved_notice` ("The Setup tab has unsaved changes: Start uses the saved config."), and the effective config, read-only, in a collapsed accordion. **Start is enabled only while the session is stopped, and Stop only while it runs.** A press greys both at once, its outcome sets them, and the 0.5 s timer refreshes them with the line, so a session started at launch or from another browser tab shows correctly.
- **Then the sections, in the order of use**, each framed in a panel of its own (`gr.Column(variant="panel", elem_classes="section")`, with `PAGE_CSS` drawing the frame) so the page reads as a few blocks: first what the robot senses and its state, to watch; then the motors and awareness, which set the robot up; then what to make it do; the settings and the logs last, folded.
  1. **What the robot senses**, three columns:
     - The picture: a radio of `cameras`, the chosen camera's frame with the faces drawn on it (blank when there is none), shown as a mirror (`MIRROR_PICTURE`: the person in front of the robot sees themselves as in a mirror; the face boxes are mirrored with it, `mirrored`, and their labels drawn after, so they read; the depth picture too), and the mic level as a read-only slider under it. Refreshed by its own `gr.Timer` every 0.2 s, with the next column.
     - Three subsections whose headings carry their live summary:
       - **Faces**, a table from `face_view()`: `#id`, distance, identity, the camera they were found in. It shows `— (face detection is off)` while inactive and `nobody in view` when empty.
       - **People**, a table from `people_view()`: `#id` (`●` on the one awareness follows, `◎` on the engaged one), visible, distance, position in FRAME_ROBOT, present for, identity. It shows `— (people perception is off)` while inactive and `nobody present` when empty.
       - **Awareness**, the heading itself: `Awareness: following #4 (SemiEngaged, Head)`, `following nobody`, or `off`.
     - **State**, a two-column table, one field a row, refreshed every 0.5 s from one `snapshot()`: backend, robot, motors, posture, awareness, the three touch sensors (`●` touched, `○` not), faces and people, what is running, what is busy, the mic's sample rate.
  2. **Motors and posture**: Wake up, Rest, Stand, Sit, Stop move, in one row. Sit is greyed on a robot whose postures have no `Sit` (a Pepper), from `robot_info` at each Start.
  3. **Awareness and perception**: engagement mode and tracking mode dropdowns, a person id (a textbox, empty by default: automatic; a whole number otherwise, else a `ValueError` toast), Start awareness and Stop awareness, then two checkboxes, Face detection and People perception, applied on user input.
  4. **Speak and play**: the text with Say and Stop; the catalog as a two-by-two grid (Dance and Reaction, then Body action and App), each a dropdown of the cached catalog (exclusive items marked `· exclusive`) with Play and Stop; a behaviour's Naoqi name with Run and Stop.
  5. **Robot state and settings**, folded: the speech language (`English`, `French`) with Set, the eyes' colour (the seven colours `change_eyes_color` takes) with Apply, a breathing chain (`Body`, `Legs`, `Arms`, `LArm`, `RArm`, `Head`) with On and Off; an Autonomous Life dropdown (`disabled`, `solitary`, `interactive`, `safeguard`) with Set, an ability dropdown (`blinking`, `background_movement`, `listening_movement`, `speaking_movement`) with On and Off, a volume slider (0 to 100) with Set; and Read the state, which shows `read_state()` as a table (`state_markdown`): a field NAOqi couldn't read, or an ability the robot lacks, as `—`. Read on demand, not on the timer: it is about fifteen NAOqi calls.
  6. **Logs**, folded, three tabs: **Log**, the last 50 outcomes (each verb's completion, stop or error, timestamped); **Events**, `events()` newest first; and **Joints**, `joints()` as a two-column table in degrees.

  The controls take their initial values from the saved config when the page is built, and again from the session's config at each Start: the perception checkboxes, the awareness modes (`state.awareness`'s, or `FullyEngaged` and `Head` when it is `null`), the catalog, Sit's availability.
- **Every handler is a named endpoint** (`api_name` is the verb, plus `refresh`, `refresh_camera`), so the panel doubles as a small HTTP API: `gradio_client.Client(url).predict("eagle-dance", api_name="/dance")` drives the same controller from a script.
- **Errors never crash a handler.** A `BridgeError` or `ValueError` from a verb becomes a `gr.Error` toast with the exception's message and a log line. A stopped spanning verb logs "stopped", a completed one "done", a stop "stopped N".

### What the panel shows honestly

The panel shows what the bridge reports, so a backend's limits show as they are:
- The fake's camera frames are synthetic and its mic is silent. Its faces and people appear only when a test raises them.
- A 2.1 sim's breathing and eyes do nothing visible in the sim's window, and its catalog is the sim's installed packages.
- A Pepper's Sit is greyed. Its depth camera shows only when `streams.depth_camera` is on, and `start()` refuses it on a robot without one, which the session line says.

### Tests

`tests/test_control_panel.py` drives `ControlPanelController` on the `fake` backend the way the app does, from a caller thread, and asserts through `bridge.robot` (the `FakeNaoqiRobot`'s recorded commands and state). It covers:
- **Bring-up and teardown.** The catalog is cached, a bring-up that fails is re-raised, and a stop during bring-up unwinds.
- **Instant verbs** dispatch, and their errors reach the caller (`MotorsOffError` on Stand with the motors off; `NotSupportedError` on Sit with the fake set to a Pepper).
- **`snapshot()`** follows the motors, the posture and touch.
- **The state controls** set the volume, Autonomous Life and an ability, an ability the robot lacks refused, and `state_markdown` reads them back.
- **The spanning verbs stopped mid-flight from another thread**, one per slot kind: speech, a posture move, a dance. The robot stops, the verb returns `False`, and the session is still usable.
- **The faces and people.** `face_view` projects a face to the expected box, `draw_faces` marks its pixels and stamps its label, and a face found in the other camera is not drawn.
- **The events** follow an arrival, an awareness engagement, a touch and a departure at a stop. The `describe_*` functions name each transition.
- **`RobotSession` over a model in a temporary folder.**
  - Start builds the session from the saved section.
  - `locked()` holds from Start to the end of Stop, and the model refuses a save meanwhile.
  - A config with blockers starts nothing and says why.
  - A bring-up that fails is a reason and leaves nothing running.
  - Stop with nothing running is `False`.
- **The default config** is the committed file, written into an empty folder as the bare document, with no blockers.
- **From a config file** (`open_panel(["--config", FILE])`). The session runs on it at launch, the model is read-only and refuses a save, the file and the folder are left untouched, `--no-start` starts nothing, and a missing file stops the launch with its name.
- **The config app** saves a bare document back to its file and refuses a missing file.
- **The page** puts Robot first and opens on Setup, or on Robot when the session started at launch. Start and Stop follow the status. A smoke test builds the page over a started session and reads one tick of each timer, and the ticks with no session show the empty views.

## Open questions

None load-bearing. Deferred extensions, each a small addition:

1. **A face to engage, by click.** Clicking a person's row (or a face on the picture) could fill the awareness person id.
2. **Record and play back.** A "record N seconds" mic widget next to the level meter.
3. **A Pepper's tablet.** A URL field showing a page on the tablet, once the bridge has a tablet verb ([_overview.md](_overview.md) scope: the tablet is out of scope today).
