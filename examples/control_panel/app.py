"""The Gradio layer of the control panel (specs/control_panel.md "The UI").

`build_page(model, session)` is the page: the Robot tab, wiring components to
`ControlPanelController` calls and adding nothing the controller cannot do, then
app-setup's Setup panel over the bridge's setup contract. `main(argv)` is the
`python -m examples.control_panel` entry: the app's folder (or a config file run as it
is) in, a web server out, the session started at launch unless the launch choice says
otherwise.

    uv run python -m examples.control_panel [--folder DIR | --config FILE] [--env PATH]
        [--host ADDRESS] [--port N] [--start | --no-start]
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import gradio as gr
import numpy as np
import numpy.typing as npt
from app_setup.app import App, AppModel, Section
from app_setup.autostart import add_start_arguments, starts_at_launch
from app_setup.config_file import ConfigFileError
from app_setup.launch import add_config_arguments, open_source
from app_setup.ui import setup_panel, unsaved_notice

import naoqi_bridge.setup
from examples.control_panel.controller import (
    TOUCH_NAMES,
    Catalog,
    CatalogItem,
    ControlPanelController,
    FaceView,
    PanelState,
    PeopleView,
    draw_faces,
    mirrored,
    state_markdown,
)
from examples.control_panel.session import SECTION, RobotSession
from naoqi_bridge import BridgeError, NaoqiBridgeConfig
from naoqi_bridge.config import (
    ABILITIES,
    AUTONOMOUS_LIFE_STATES,
    ENGAGEMENT_MODES,
    TRACKING_MODES,
)
from naoqi_bridge.robot import CAMERAS

log = logging.getLogger(__name__)

# The app's default config, which app-setup writes into an empty folder: full.json, the
# fake with every field, the streams the panel shows, perception on, a sim block one word away
# (`backend: "sim"`). The app is bare: its folder's config.json, a --config file and this
# default are the bridge's config document itself, with no section around it.
DEFAULT_CONFIG_FILE = Path(__file__).parents[1] / "configs" / "full.json"
DEFAULT_CONFIG = json.loads(DEFAULT_CONFIG_FILE.read_text(encoding="utf-8"))

APP = App(
    name="naoqi-bridge-control-panel",
    title="Naoqi control panel",
    host="naoqi-bridge",
    sections=(Section(SECTION, naoqi_bridge.setup, title="Naoqi robot"),),
    default_config=DEFAULT_CONFIG,
    autostart=True,
    bare=True,
)

# Each section in a frame of its own, so the page reads as a few blocks, not a list.
PAGE_CSS = """
.section {
    border: 1px solid var(--border-color-primary);
    border-radius: var(--radius-lg);
    padding: var(--spacing-xl);
}
"""

# The picture is shown as a mirror, as the person in front of the robot sees
# themselves: raising their right hand raises the hand on the right of the picture.
# The face boxes are mirrored with it, their labels drawn after, so they read.
MIRROR_PICTURE = True

REFRESH_S = 0.5
# The picture has its own, faster timer so the face boxes follow a moving face.
CAMERA_REFRESH_S = 0.2
LOG_LINES = 50
LANGUAGES = ("English", "French")
EYE_COLORS = ("white", "red", "green", "blue", "yellow", "magenta", "cyan")
BREATHING_CHAINS = ("Body", "Legs", "Arms", "LArm", "RArm", "Head")
NO_SESSION = "— (no session)"


def awareness_modes(config: NaoqiBridgeConfig) -> tuple[str, str]:
    """The awareness modes the controls start on: the config's ``state.awareness``, or,
    when it leaves awareness alone, FullyEngaged (awareness stays on whom it engages,
    what a person driving the panel by hand wants) and the head."""
    awareness = config.state.awareness
    if awareness is None:
        return "FullyEngaged", TRACKING_MODES[0]
    return awareness.engagement_mode, awareness.tracking_mode


# The log is a plain list of lines, newest first, trimmed to LOG_LINES.
Log = list[str]


def log_line(log: Log, message: str) -> None:
    log.insert(0, f"{time.strftime('%H:%M:%S')}  {message}")
    del log[LOG_LINES:]


# --- the texts ------------------------------------------------------------------------


def _count(n: int) -> str:
    return "off" if n < 0 else str(n)


def state_table(state: PanelState) -> str:
    """The snapshot as a two-column Markdown table, one field a row: the robot, then
    what it senses and plays. Narrow, so it fits beside the camera."""
    touch = "  ".join(
        f"{name} {'●' if state.touch.get(name) else '○'}"
        for name in TOUCH_NAMES.values()
    )
    rows = [
        ("backend", state.backend),
        ("robot", state.robot),
        ("motors", state.motors),
        ("posture", state.posture),
        ("awareness", state.awareness),
        ("touch", touch),
        ("faces / people", f"{_count(state.faces)} / {_count(state.people)}"),
        ("running", ", ".join(state.running) or "—"),
        ("busy", ", ".join(state.busy) or "—"),
        ("mic", f"{state.mic_sample_rate} Hz" if state.mic_sample_rate else "—"),
    ]
    lines = ["| | |", "|---|---|"]
    lines += [f"| **{name}** | {value} |" for name, value in rows]
    return "\n".join(lines)


def faces_markdown(view: FaceView) -> str:
    """The Faces heading, with how many and the camera in it, over a table of them."""
    if not view.active:
        return "### Faces\n\n— (face detection is off)"
    where = f" in the {view.camera} camera" if view.camera else ""
    heading = f"### Faces ({len(view.faces)}{where})"
    if not view.faces:
        return f"{heading}\n\nnobody in view"
    lines = [heading, "", "| face | distance | identity |", "|---|---|---|"]
    lines += [
        f"| **#{f.face_id}** | {f.distance:.2f} m | {f.identity or '—'} |"
        for f in view.faces
    ]
    return "\n".join(lines)


def people_markdown(view: PeopleView) -> str:
    """The people present: one row per person, ``●`` on the one awareness follows, ``◎``
    on the engaged one."""
    if not view.active:
        return "— (people perception is off)"
    if not view.people:
        return "nobody present"
    lines = [
        "| person | visible | distance | position (m) | present for | identity |",
        "|---|---|---|---|---|---|",
    ]
    for p in view.people:
        mark = " ●" if p.person_id == view.tracked_person_id else ""
        mark += " ◎" if p.person_id == view.engaged_person_id else ""
        x, y, z = p.position_robot
        lines.append(
            f"| **#{p.person_id}**{mark} | {'yes' if p.visible else '**no**'}"
            f" | {p.distance:.2f} m | ({x:+.2f}, {y:+.2f}, {z:+.2f})"
            f" | {p.present_since:.0f} s | {p.identity or '—'} |"
        )
    return "\n".join(lines)


def awareness_heading(view: PeopleView) -> str:
    """The Awareness heading, with whom it follows in it."""
    if not view.awareness_running:
        return "### Awareness: off"
    modes = f"({view.engagement_mode}, {view.tracking_mode})"
    if view.tracked_person_id is None:
        return f"### Awareness: following nobody {modes}"
    return f"### Awareness: following #{view.tracked_person_id} {modes}"


def joints_markdown(rows: Sequence[tuple[str, float]]) -> str:
    if not rows:
        return "— (no joints sample)"
    lines = ["| joint | angle |", "|---|---|"]
    lines += [f"| {name} | {degrees:+.1f}° |" for name, degrees in rows]
    return "\n".join(lines)


def catalog_choices(items: Sequence[CatalogItem]) -> list[tuple[str, str]]:
    """A dropdown's (label, id) pairs, an exclusive item marked."""
    return [(f"{i.label} · exclusive" if i.exclusive else i.label, i.id) for i in items]


# --- the ticks --------------------------------------------------------------------


def refresh(
    controller: ControlPanelController, log: Log
) -> tuple[str, float, str, str]:
    """One state tick: the state table, the mic level, the log, the joints."""
    state = controller.snapshot()
    return (
        state_table(state),
        round(state.mic_level, 3),
        "\n".join(log),
        joints_markdown(controller.joints()),
    )


def refresh_camera(
    controller: ControlPanelController, camera: str | None, log: Log
) -> tuple[npt.NDArray[np.uint8] | None, str, str, str, str]:
    """One picture tick: the chosen camera's frame with the faces drawn on it, the faces,
    the people, the awareness heading, the events."""
    people = controller.people_view()
    texts = (
        people_markdown(people),
        awareness_heading(people),
        "\n".join(controller.events()),
    )
    if camera == "depth":
        try:
            depth = controller.depth_frame_rgb()
            if depth is not None and MIRROR_PICTURE:
                depth = np.fliplr(depth)
            return (
                depth,
                faces_markdown(controller.face_view()),
                *texts,
            )
        except BridgeError as exc:
            log_line(log, f"depth camera: error: {exc}")
            return None, faces_markdown(controller.face_view()), *texts
    view = controller.face_view(camera)
    frame: npt.NDArray[np.uint8] | None = None
    if camera is not None:
        try:
            frame = controller.camera_frame_rgb(camera)
        except BridgeError as exc:
            log_line(log, f"camera: error: {exc}")
    if frame is not None:
        faces = view.faces
        if MIRROR_PICTURE:
            frame, faces = np.fliplr(frame), mirrored(faces)
        frame = draw_faces(frame, faces)
    return frame, faces_markdown(view), *texts


def refresh_session(session: RobotSession, log: Log) -> tuple[str, float, str, str]:
    """One state tick over the session: `refresh`, or the empty state with none."""
    controller = session.controller
    if controller is None or not controller.running:
        return NO_SESSION, 0.0, "\n".join(log), NO_SESSION
    return refresh(controller, log)


def refresh_session_camera(
    session: RobotSession, camera: str | None, log: Log
) -> tuple[npt.NDArray[np.uint8] | None, str, str, str, str]:
    """One picture tick over the session: `refresh_camera`, or nothing with none."""
    controller = session.controller
    if controller is None or not controller.running:
        return None, f"### Faces\n\n{NO_SESSION}", NO_SESSION, "### Awareness", ""
    return refresh_camera(controller, camera, log)


def session_buttons(session: RobotSession) -> tuple[dict[str, Any], dict[str, Any]]:
    """Start and Stop, greyed by the session's status: Start only while it is stopped,
    Stop only while it runs."""
    status = session.status
    return (
        gr.update(interactive=status == "stopped"),
        gr.update(interactive=status == "running"),
    )


def session_markdown(session: RobotSession) -> str:
    """The session line: starting or stopping, what runs, or why the last Start started
    nothing."""
    if session.status == "starting":
        return "**Session:** starting…"
    if session.status == "stopping":
        return "**Session:** stopping…"
    controller = session.controller
    if controller is not None and controller.running:
        return (
            f"**Session:** running on the `{controller.bridge.backend}` backend, "
            f"{controller.robot_line()}"
        )
    if session.reasons:
        return "**Session:** not started:\n\n" + "\n".join(
            f"- {reason}" for reason in session.reasons
        )
    return "**Session:** none — press Start"


# --- the Robot tab ----------------------------------------------------------------


def _shown_config(model: AppModel, session: RobotSession) -> NaoqiBridgeConfig:
    """The config the controls start from: the session's, else the saved one, else the
    defaults (a saved config the bridge refuses)."""
    controller = session.controller
    if controller is not None:
        return controller.bridge.config
    try:
        section = model.used_config(model.saved_config()).get(SECTION, {})
        return NaoqiBridgeConfig.from_dict(section)
    except (ValueError, KeyError):
        return NaoqiBridgeConfig()


def _cameras(config: NaoqiBridgeConfig) -> list[str]:
    shown: list[str] = [
        c for c in CAMERAS if getattr(config.streams.cameras, c).enabled
    ]
    if config.streams.depth_camera.enabled:
        shown.append("depth")
    return shown


def _dropdown(items: Sequence[CatalogItem]) -> dict[str, Any]:
    choices = catalog_choices(items)
    return gr.update(choices=choices, value=choices[0][1] if choices else None)


def _control_values(
    config: NaoqiBridgeConfig, controller: ControlPanelController | None
) -> list[Any]:
    """The controls' values for a config (the order of `_robot_tab`'s `controls`): the
    config as JSON, the catalog, Sit, the perception switches, the awareness modes, the
    cameras."""
    catalog = controller.catalog if controller is not None else Catalog()
    postures = controller.postures() if controller is not None else ()
    cameras = _cameras(config)
    return [
        dataclasses.asdict(config),
        _dropdown(catalog.dances),
        _dropdown(catalog.reactions),
        _dropdown(catalog.body_actions),
        _dropdown(catalog.apps),
        gr.update(interactive=not postures or "Sit" in postures),
        config.perception.faces.enabled,
        config.perception.people.enabled,
        *awareness_modes(config),
        gr.update(choices=cameras, value=cameras[0] if cameras else None),
    ]


def person_id(value: str | None) -> int | None:
    """The person id field: empty is automatic; anything else a whole number."""
    text = (value or "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        raise ValueError(f"person id must be a whole number, got {text!r}") from None


def _robot_tab(model: AppModel, session: RobotSession) -> gr.Markdown:
    """Start / Stop and the session line, then the panel over the running session."""
    log_lines: Log = []
    config = _shown_config(model, session)
    controller_now = session.controller
    catalog = controller_now.catalog if controller_now is not None else Catalog()
    cameras = _cameras(config)

    def guarded(verb: str, call: Callable[..., Any]) -> Callable[..., None]:
        """A controller call from a handler, on the running session: outcomes to the
        log, errors (no session included) to a toast."""

        def run(*args: Any) -> None:
            try:
                result = call(session.require(), *args)
            except (BridgeError, ValueError) as exc:
                log_line(log_lines, f"{verb}: error: {exc}")
                raise gr.Error(str(exc), title=verb, print_exception=False) from exc
            if result is True:
                log_line(log_lines, f"{verb}: done")
            elif result is False:
                log_line(log_lines, f"{verb}: stopped")
            elif isinstance(result, int):
                log_line(log_lines, f"{verb}: stopped {result}")
            else:
                log_line(log_lines, f"{verb}: ok")

        return run

    with gr.Row(equal_height=True):
        start = gr.Button(
            "Start", variant="primary", scale=0, interactive=session.status == "stopped"
        )
        stop = gr.Button(
            "Stop", variant="stop", scale=0, interactive=session.status == "running"
        )
        session_md = gr.Markdown(session_markdown(session))
    # Start runs the saved config: say so while the Setup tab holds unsaved edits.
    notice = gr.Markdown()
    with gr.Accordion("Config (read-only)", open=False):
        config_json = gr.JSON(value=dataclasses.asdict(config))

    # The sections in the order of use, each in a panel of its own: first what the robot
    # senses and its state, to watch; then the motors and awareness, which set the robot
    # up; then what to make it do; the settings and the logs last, folded.
    with gr.Column(variant="panel", elem_classes="section"):
        gr.Markdown("## What the robot senses")
        with gr.Row():
            with gr.Column():
                camera_choice = gr.Radio(
                    cameras, value=cameras[0] if cameras else None, label="Camera"
                )
                picture = gr.Image(show_label=False, interactive=False, height=240)
                mic_level = gr.Slider(
                    0, 1, value=0, step=0.001, label="Mic level", interactive=False
                )
            with gr.Column():
                faces_md = gr.Markdown("### Faces")
                gr.Markdown("### People")
                people_md = gr.Markdown()
                awareness_md = gr.Markdown("### Awareness")
            with gr.Column():
                gr.Markdown("### State")
                state_md = gr.Markdown()

    with gr.Column(variant="panel", elem_classes="section"):
        gr.Markdown("## Motors and posture")
        with gr.Row():
            wake_up = gr.Button("Wake up")
            rest = gr.Button("Rest")
            stand = gr.Button("Stand")
            sit = gr.Button("Sit")
            stop_move = gr.Button("Stop move", variant="stop")

    with gr.Column(variant="panel", elem_classes="section"):
        gr.Markdown("## Awareness and perception")
        engagement_mode, tracking_mode = awareness_modes(config)
        with gr.Row(equal_height=True):
            engagement = gr.Dropdown(
                list(ENGAGEMENT_MODES), value=engagement_mode, label="Engagement"
            )
            tracking = gr.Dropdown(
                list(TRACKING_MODES), value=tracking_mode, label="Tracking"
            )
            # A textbox: gr.Number shows 0 for no value, which reads as person 0.
            person = gr.Textbox(
                label="Person id (empty: automatic)", value="", placeholder="automatic"
            )
            start_awareness = gr.Button("Start awareness")
            stop_awareness = gr.Button("Stop awareness", variant="stop")
        with gr.Row():
            face_detection = gr.Checkbox(
                config.perception.faces.enabled, label="Face detection"
            )
            people_perception = gr.Checkbox(
                config.perception.people.enabled, label="People perception"
            )

    with gr.Column(variant="panel", elem_classes="section"):
        gr.Markdown("## Speak and play")
        with gr.Row(equal_height=True):
            text = gr.Textbox(label="Text", value="Hello, I am a Naoqi robot.", scale=4)
            say = gr.Button("Say", scale=1)
            stop_say = gr.Button("Stop", variant="stop", scale=1)
        pickers: dict[str, tuple[gr.Dropdown, gr.Button, gr.Button]] = {}
        for pair in (
            (
                ("dance", "Dance", catalog.dances),
                ("reaction", "Reaction", catalog.reactions),
            ),
            (
                ("body_action", "Body action", catalog.body_actions),
                ("app", "App", catalog.apps),
            ),
        ):
            with gr.Row():
                for kind, title, items in pair:
                    with gr.Column():
                        choices = catalog_choices(items)
                        dropdown = gr.Dropdown(
                            choices,
                            value=choices[0][1] if choices else None,
                            label=title,
                        )
                        with gr.Row():
                            play = gr.Button("Play")
                            halt = gr.Button("Stop", variant="stop")
                        pickers[kind] = (dropdown, play, halt)
        with gr.Row(equal_height=True):
            behavior = gr.Textbox(label="Behavior (Naoqi name)", scale=4)
            run_behavior = gr.Button("Run", scale=1)
            stop_behavior = gr.Button("Stop", variant="stop", scale=1)

    # The robot's state, and the settings that make it: changed now and then, so folded.
    with gr.Accordion("Robot state and settings", open=False):
        with gr.Row(equal_height=True):
            language = gr.Dropdown(list(LANGUAGES), value="English", label="Language")
            set_language = gr.Button("Set", scale=0)
            eyes = gr.Dropdown(list(EYE_COLORS), value="white", label="Eyes")
            set_eyes = gr.Button("Apply", scale=0)
            chain = gr.Dropdown(list(BREATHING_CHAINS), value="Body", label="Breathing")
            breathe_on = gr.Button("On", scale=0)
            breathe_off = gr.Button("Off", scale=0)
        with gr.Row(equal_height=True):
            life = gr.Dropdown(
                list(AUTONOMOUS_LIFE_STATES),
                value=AUTONOMOUS_LIFE_STATES[0],
                label="Autonomous Life",
            )
            set_life = gr.Button("Set", scale=0)
            ability = gr.Dropdown(list(ABILITIES), value=ABILITIES[0], label="Ability")
            ability_on = gr.Button("On", scale=0)
            ability_off = gr.Button("Off", scale=0)
            volume = gr.Slider(0, 100, value=50, step=1, label="Volume")
            set_volume = gr.Button("Set", scale=0)
        read_state = gr.Button("Read the state")
        robot_state_md = gr.Markdown()

    with gr.Accordion("Logs", open=False), gr.Tabs():
        with gr.Tab("Log"):
            log_box = gr.Textbox(show_label=False, lines=12, interactive=False)
        with gr.Tab("Events"):
            events_box = gr.Textbox(show_label=False, lines=12, interactive=False)
        with gr.Tab("Joints"):
            joints_md = gr.Markdown()

    controls = [
        config_json,
        pickers["dance"][0],
        pickers["reaction"][0],
        pickers["body_action"][0],
        pickers["app"][0],
        sit,
        face_detection,
        people_perception,
        engagement,
        tracking,
        camera_choice,
    ]

    def on_start() -> list[Any]:
        reasons = session.start(model)
        controller = session.controller
        line = [session_markdown(session), *session_buttons(session)]
        if reasons or controller is None:
            log_line(log_lines, "start: not started")
            return [*line, *[gr.update() for _ in controls]]
        log_line(log_lines, "start: running")
        return [*line, *_control_values(controller.bridge.config, controller)]

    def on_stop() -> list[Any]:
        if session.stop():
            log_line(log_lines, "stop: done")
        return [session_markdown(session), *session_buttons(session)]

    def pressed(starting: bool) -> list[Any]:
        """Both buttons greyed at once, before the Start or Stop runs."""
        verb = "starting" if starting else "stopping"
        return [
            f"**Session:** {verb}…",
            gr.update(interactive=False),
            gr.update(interactive=False),
        ]

    line = [session_md, start, stop]
    start.click(lambda: pressed(True), outputs=line, queue=False).then(
        on_start, outputs=[*line, *controls], api_name="start"
    )
    stop.click(lambda: pressed(False), outputs=line, queue=False).then(
        on_stop, outputs=line, api_name="stop"
    )

    timer = gr.Timer(REFRESH_S)
    timer.tick(
        lambda: (
            session_markdown(session),
            *session_buttons(session),
            *refresh_session(session, log_lines),
        ),
        outputs=[*line, state_md, mic_level, log_box, joints_md],
        show_progress="hidden",
        api_name="refresh",
    )
    camera_timer = gr.Timer(CAMERA_REFRESH_S)
    camera_timer.tick(
        lambda camera: refresh_session_camera(session, camera, log_lines),
        inputs=[camera_choice],
        outputs=[picture, faces_md, people_md, awareness_md, events_box],
        show_progress="hidden",
        api_name="refresh_camera",
    )

    def bind(
        event: Callable[..., Any],
        verb: str,
        call: Callable[..., Any],
        inputs: Any = None,
    ) -> None:
        event(guarded(verb, call), inputs=inputs, api_name=verb)

    C = ControlPanelController
    bind(wake_up.click, "wake_up", C.wake_up)
    bind(rest.click, "rest", C.rest)
    bind(stand.click, "stand_up", C.stand_up)
    bind(sit.click, "sit_down", C.sit_down)
    bind(stop_move.click, "stop_posture", C.stop_posture)
    bind(say.click, "say", C.say, text)
    bind(stop_say.click, "stop_saying", C.stop_saying)
    bind(set_language.click, "set_language", C.set_language, language)
    bind(set_eyes.click, "set_eyes", C.set_eyes, eyes)
    bind(set_life.click, "set_autonomous_life", C.set_autonomous_life, life)
    bind(
        ability_on.click,
        "ability_on",
        lambda c, a: c.set_autonomous_ability(a, True),
        ability,
    )
    bind(
        ability_off.click,
        "ability_off",
        lambda c, a: c.set_autonomous_ability(a, False),
        ability,
    )
    bind(set_volume.click, "set_volume", lambda c, v: c.set_volume(int(v)), volume)

    def on_read_state() -> str:
        controller = session.controller
        if controller is None:
            return NO_SESSION
        try:
            return state_markdown(controller.read_state())
        except BridgeError as exc:
            return f"error: {exc}"

    read_state.click(on_read_state, outputs=robot_state_md, api_name="read_state")
    bind(
        breathe_on.click, "breathing_on", lambda c, ch: c.set_breathing(True, ch), chain
    )
    bind(
        breathe_off.click,
        "breathing_off",
        lambda c, ch: c.set_breathing(False, ch),
        chain,
    )
    for kind, play_call, stop_call in (
        ("dance", C.dance, C.stop_dance),
        ("reaction", C.expressive_reaction, C.stop_reaction),
        ("body_action", C.body_action, C.stop_body_action),
        ("app", C.run_app, C.stop_app),
    ):
        dropdown, play, halt = pickers[kind]
        bind(play.click, play_call.__name__, play_call, dropdown)
        bind(halt.click, stop_call.__name__, stop_call)
    bind(run_behavior.click, "run_behavior", C.run_behavior, behavior)
    bind(stop_behavior.click, "stop_behavior", C.stop_behavior)
    bind(
        start_awareness.click,
        "start_awareness",
        lambda c, e, t, p: c.start_awareness(e, t, person_id(p)),
        [engagement, tracking, person],
    )
    bind(stop_awareness.click, "stop_awareness", C.stop_awareness)
    bind(
        face_detection.input, "set_face_detection", C.set_face_detection, face_detection
    )
    bind(
        people_perception.input,
        "set_people_perception",
        C.set_people_perception,
        people_perception,
    )
    return notice


def build_page(
    model: AppModel, session: RobotSession, *, started_at_launch: bool = False
) -> gr.Blocks:
    """The panel's page: its Robot tab, then app-setup's Setup panel. It opens on Robot
    when the session started at launch, else on Setup."""
    with gr.Blocks(title=model.title) as page:
        gr.Markdown(f"# {model.title}")
        with gr.Tabs(selected="robot" if started_at_launch else "setup"):
            with gr.Tab("Robot", id="robot"):
                notice = _robot_tab(model, session)
            with gr.Tab("Setup", id="setup"):
                setup = setup_panel(model)
        for changed in (setup.draft.change, setup.saved.change):
            changed(
                lambda draft: unsaved_notice(model, draft),
                inputs=[setup.draft],
                outputs=[notice],
                show_progress="hidden",
            )
    return page


@dataclasses.dataclass
class Launch:
    """What one launch opened: the options, the model over the folder or the file, the
    session (running when it started at launch) and whether it was asked to start."""

    options: argparse.Namespace
    model: AppModel
    session: RobotSession
    started_at_launch: bool


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m examples.control_panel",
        description="A Gradio control panel over NaoqiBridge: the robot set up in the "
        "page, every verb a button, what the robot senses on screen.",
    )
    add_config_arguments(parser, APP)
    parser.add_argument("--host", default="127.0.0.1", help="web server address")
    parser.add_argument("--port", type=int, default=7860, help="web server port")
    add_start_arguments(parser)
    return parser


def open_panel(argv: Sequence[str] | None = None) -> Launch:
    """The launch the command line asks for, short of the web server: the folder or the
    file opened (its .env loaded), the session started when it starts at launch. A
    missing or unreadable --config file stops here, with the reason (`SystemExit`)."""
    parser = _parser()
    options = parser.parse_args(argv)
    try:
        source = open_source(options, APP)
    except ConfigFileError as exc:
        parser.error(str(exc))
    session = RobotSession()
    # Building the model makes the source ready and loads its .env; the session locks
    # the config while it runs.
    model = AppModel(APP, source, locked=session.locked)
    log.info("config: %s", model.source.config_path)
    at_launch = starts_at_launch(model, options.start)
    if at_launch:
        for reason in session.start(model):
            log.warning("the session did not start at launch: %s", reason)
    return Launch(options, model, session, at_launch)


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    launch = open_panel(argv)
    try:
        build_page(
            launch.model, launch.session, started_at_launch=launch.started_at_launch
        ).launch(
            server_name=launch.options.host,
            server_port=launch.options.port,
            css=PAGE_CSS,
        )
    finally:
        launch.session.stop()
