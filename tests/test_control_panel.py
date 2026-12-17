"""The control panel (specs/control_panel.md): the controller driven from caller threads
on the fake, as the app drives it; the session over app-setup's model; the launch from
a folder or a file; the config app; the page and its ticks."""

from __future__ import annotations

import asyncio
import json
import math
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

pytest.importorskip(
    "app_setup"
)  # the demo group (`uv sync --no-group demo` leaves it out)
gr = pytest.importorskip("gradio")

from app_setup.app import AppModel  # noqa: E402
from app_setup.autostart import starts_at_launch  # noqa: E402
from app_setup.config_file import ConfigFile  # noqa: E402
from app_setup.folder import ConfigFolder  # noqa: E402
from app_setup.secrets import SecretStore  # noqa: E402

from examples.control_panel.app import (  # noqa: E402
    APP,
    DEFAULT_CONFIG,
    DEFAULT_CONFIG_FILE,
    NO_SESSION,
    Launch,
    awareness_modes,
    build_page,
    faces_markdown,
    open_panel,
    people_markdown,
    person_id,
    refresh,
    refresh_camera,
    refresh_session,
    refresh_session_camera,
    session_buttons,
    session_markdown,
    state_table,
)
from examples.control_panel.controller import (  # noqa: E402
    FACE_MARKER_RGB,
    ControlPanelController,
    FaceView,
    ShownFace,
    depth_to_rgb,
    describe_awareness_change,
    describe_people_change,
    describe_posture_change,
    describe_touch,
    draw_faces,
    mirrored,
    state_markdown,
)
from examples.control_panel.session import RobotSession  # noqa: E402
from naoqi_bridge import (  # noqa: E402
    AwarenessReport,
    BridgeError,
    MotorsOffError,
    NaoqiBridge,
    NaoqiBridgeConfig,
    NotSupportedError,
    PeopleReport,
    PersonDeparture,
    PostureState,
    TouchEvent,
)
from naoqi_bridge.fake_robot import (  # noqa: E402
    PEPPER,
    FakeFace,
    FakeNaoqiRobot,
    fake_person,
)
from naoqi_bridge.perception import Person  # noqa: E402

EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "configs"

# What the panel's tests run a session on: the fake with the streams the panel shows
# and both perceptions on.
PANEL = NaoqiBridgeConfig.from_dict(
    {
        "streams": {
            "joints": {"enabled": True, "period_s": 0.05},
            "audio": {"enabled": True},
            "cameras": {"top": {"enabled": True, "fps": 10}},
        },
        "perception": {"faces": {"enabled": True}, "people": {"enabled": True}},
    }
)


def _fake(controller: ControlPanelController) -> FakeNaoqiRobot:
    robot = controller.bridge.robot
    assert isinstance(robot, FakeNaoqiRobot)
    return robot


def _commands(controller: ControlPanelController) -> list[str]:
    return [name for name, _ in _fake(controller).commands]


def _wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for the condition")
        time.sleep(0.01)


def _in_thread[T](call: Callable[[], T]) -> tuple[threading.Thread, list[T]]:
    """Run ``call`` on a caller thread of its own, as a Gradio handler runs."""
    result: list[T] = []
    thread = threading.Thread(target=lambda: result.append(call()))
    thread.start()
    return thread, result


def _from_naoqi(call: Callable[[], None]) -> None:
    """Raise a fake Naoqi event on a thread of its own, as Naoqi does."""
    thread = threading.Thread(target=call)
    thread.start()
    thread.join()


# region The controller's lifecycle


def test_start_runs_the_session_and_reads_the_catalog_and_stop_ends_it() -> None:
    controller = ControlPanelController(PANEL)
    with pytest.raises(BridgeError, match="not running"):
        controller.is_awake()
    controller.start()
    try:
        assert controller.running and controller.bridge.running
        assert "eagle-dance" in [d.id for d in controller.catalog.dances]
        assert "Happy" in [r.id for r in controller.catalog.reactions]
        assert controller.cameras == ["top"]
        assert controller.robot_line() == "a NAO (Nao 5.0.0)"
    finally:
        controller.stop()
    assert not controller.running and not controller.bridge.running
    with pytest.raises(BridgeError):
        controller.wake_up()


def test_a_bring_up_that_fails_is_raised_and_leaves_nothing_running() -> None:
    unreachable = NaoqiBridgeConfig.from_dict(
        {
            "backend": "real",
            "robot": {"ip": "127.0.0.1", "port": 1, "connect_timeout_s": 1},
        }
    )
    controller = ControlPanelController(unreachable)
    with pytest.raises(Exception, match="127.0.0.1"):
        controller.start()
    assert not controller.running


def test_a_start_timeout_cancels_the_bring_up(monkeypatch: pytest.MonkeyPatch) -> None:
    cancelled = threading.Event()

    async def hangs(self: NaoqiBridge) -> None:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(NaoqiBridge, "start", hangs)
    controller = ControlPanelController(PANEL)
    with pytest.raises(TimeoutError):
        controller.start(timeout=0.2)
    assert cancelled.is_set() and not controller.running


# endregion

# region Instant verbs and the state


def test_instant_verbs_dispatch_and_their_errors_reach_the_caller() -> None:
    with ControlPanelController(PANEL) as controller:
        with pytest.raises(MotorsOffError):
            controller.stand_up()  # motors off, as a robot starts
        controller.wake_up()
        assert controller.is_awake()
        controller.set_eyes("red")
        controller.set_language("French")
        controller.set_breathing(True, "Body")
        with pytest.raises(ValueError, match="unknown dance"):
            controller.dance("macarena")
        commands = _commands(controller)
        assert {"wake_up", "fade_eyes", "set_language", "set_breathing"} <= set(
            commands
        )
        controller.rest()
        assert not controller.is_awake()


def test_the_state_controls_set_the_robot_and_the_table_reads_it_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        FakeNaoqiRobot,
        "ABILITIES",
        frozenset({"background_movement", "listening_movement"}),
    )
    with ControlPanelController(PANEL) as controller:
        controller.set_volume(35)
        controller.set_autonomous_life("solitary")
        controller.set_autonomous_ability("background_movement", True)
        controller.set_eyes("blue")
        with pytest.raises(NotSupportedError):
            controller.set_autonomous_ability("blinking", True)
        table = state_markdown(controller.read_state())
    assert "| **volume** | 35 |" in table
    assert "| **Autonomous Life** | solitary |" in table
    assert "| **motors** | on |" in table  # solitary woke it, as NAOqi does
    assert "background_movement on" in table and "blinking —" in table
    assert "| **eyes** | blue |" in table


def test_sit_is_refused_on_a_pepper_and_its_postures_say_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(FakeNaoqiRobot, "ROBOT", PEPPER)
    with ControlPanelController(PANEL) as controller:
        assert "Sit" not in controller.postures()
        assert controller.robot_line().startswith("a Pepper")
        controller.wake_up()
        with pytest.raises(NotSupportedError, match="no Sit posture"):
            controller.sit_down()


def test_snapshot_follows_the_motors_the_posture_and_touch() -> None:
    with ControlPanelController(PANEL) as controller:
        before = controller.snapshot()
        assert (before.backend, before.motors) == ("fake", "off")
        assert before.touch == {"front": False, "middle": False, "rear": False}
        assert before.mic_sample_rate == 16000
        controller.wake_up()
        assert controller.stand_up() is True
        _from_naoqi(lambda: _fake(controller).touch("FrontTactilTouched", 1.0))
        _wait_until(lambda: controller.snapshot().touch["front"])
        after = controller.snapshot()
        assert after.motors == "on"
        assert after.posture == "Stand (Standing)"
        assert (after.faces, after.people) == (0, 0)  # both perceptions on, nobody
        table = state_table(after)
        assert "front ●" in table and "middle ○" in table
        assert "Stand (Standing)" in table


def test_joints_are_the_newest_sample_in_degrees() -> None:
    with ControlPanelController(PANEL) as controller:
        _wait_until(lambda: bool(controller.joints()))
        joints = dict(controller.joints())
        sample = controller.bridge.joints.value
        assert sample is not None
        assert joints["HeadYaw"] == pytest.approx(
            math.degrees(sample.angles[sample.names.index("HeadYaw")])
        )


# endregion

# region Spanning verbs, stopped from another thread


def test_speech_stopped_mid_flight_silences_the_robot_and_the_session_stays_usable() -> (
    None
):
    with ControlPanelController(PANEL) as controller:
        robot = _fake(controller)
        robot.speech_duration_s = 5.0
        thread, result = _in_thread(lambda: controller.say("a long sentence"))
        _wait_until(lambda: robot.speaking)
        assert controller.busy == ["say"]
        assert controller.stop_saying() == 1
        thread.join(2)
        assert result == [False]
        assert not robot.speaking and controller.busy == []
        robot.speech_duration_s = 0.0
        assert controller.say("still here") is True


def test_a_posture_move_stopped_mid_flight_stops_the_robot() -> None:
    with ControlPanelController(PANEL) as controller:
        robot = _fake(controller)
        controller.wake_up()
        robot.posture_duration_s = 5.0
        thread, result = _in_thread(controller.stand_up)
        _wait_until(lambda: robot.moving_posture)
        assert controller.stop_posture() == 1
        thread.join(2)
        assert result == [False]
        assert not robot.moving_posture
        assert "stop_posture" in _commands(controller)


def test_a_dance_stopped_mid_flight_ends_the_behavior() -> None:
    with ControlPanelController(PANEL) as controller:
        robot = _fake(controller)
        controller.wake_up()
        robot.behavior_duration_s = 5.0
        thread, result = _in_thread(lambda: controller.dance("eagle-dance"))
        _wait_until(lambda: bool(robot.running_behaviors))
        assert controller.snapshot().running == ["dance eagle-dance"]
        assert controller.stop_dance() == 1
        thread.join(2)
        assert result == [False]
        assert robot.running_behaviors == [] and controller.snapshot().running == []


def test_stop_ends_the_verbs_in_flight_with_the_session() -> None:
    controller = ControlPanelController(PANEL)
    controller.start()
    robot = _fake(controller)
    robot.speech_duration_s = 5.0
    thread, result = _in_thread(lambda: controller.say("cut short"))
    _wait_until(lambda: robot.speaking)
    controller.stop()
    thread.join(2)
    assert result == [False] and not robot.speaking


# endregion

# region The faces and the people


def test_a_face_is_boxed_through_the_frames_field_of_view_and_drawn() -> None:
    with ControlPanelController(PANEL) as controller:
        _wait_until(lambda: controller.camera_fov("top") is not None)
        fov = controller.camera_fov("top")
        assert fov is not None
        hfov, vfov = fov
        robot = _fake(controller)
        face = FakeFace(
            7, alpha=hfov / 4, beta=-vfov / 4, size_x=hfov / 5, size_y=vfov / 4
        )
        _from_naoqi(lambda: robot.emit_faces([face], camera=0))
        _wait_until(lambda: bool(controller.face_view("top").faces))
        view = controller.face_view("top")
        assert view.camera == "top"
        (shown,) = view.faces
        assert shown.face_id == 7
        assert shown.box == pytest.approx((0.25, 0.25, 0.2, 0.25))
        # Found in the top camera: not drawn on the bottom one's picture.
        assert controller.face_view("bottom").faces == []
        assert faces_markdown(view).startswith("### Faces (1 in the top camera)")

        frame = controller.camera_frame_rgb("top")
        assert frame is not None
        marked = draw_faces(frame, view.faces)
        green = (marked == FACE_MARKER_RGB).all(axis=2)
        rows, cols = np.nonzero(green)
        h, w = frame.shape[:2]
        # The box's edges, round its centre at a quarter of the frame each way.
        assert cols.min() <= 0.15 * w + 2 and cols.max() >= 0.35 * w - 2
        assert rows.min() >= 0 and rows.max() <= 0.375 * h + 2
        assert not (frame == marked).all()  # a copy, the feed's frame untouched


def test_mirrored_boxes_swap_left_and_right_and_keep_their_size() -> None:
    face = ShownFace(3, (0.25, 0.4, 0.2, 0.1), 1.0, None)
    (shown,) = mirrored([face])
    assert shown.box == pytest.approx((0.75, 0.4, 0.2, 0.1))
    assert (shown.face_id, shown.distance) == (3, 1.0)
    assert mirrored(mirrored([face])) == [face]


def test_draw_faces_stamps_the_label_above_the_box_or_below_when_no_room() -> None:
    frame = np.zeros((160, 200, 3), np.uint8)
    middle = draw_faces(frame, [ShownFace(3, (0.5, 0.6, 0.2, 0.2), 1.0, None)])
    top = draw_faces(frame, [ShownFace(3, (0.5, 0.06, 0.2, 0.1), 1.0, None)])
    green = lambda f: np.nonzero((f == FACE_MARKER_RGB).all(axis=2))[0]  # noqa: E731
    assert green(middle).min() < 0.5 * 160  # above the box (its top at 0.5)
    assert green(top).max() > 0.11 * 160 + 2  # below the box (no room above)
    assert (frame == 0).all()


def test_depth_is_grey_near_light_far_dark_and_no_reading_black() -> None:
    depth = np.array([[300, 4000, 0, 2000]], np.uint16)
    rgb = depth_to_rgb(depth)
    assert rgb.shape == (1, 4, 3)
    near, far, none, middle = rgb[0, :, 0]
    assert none == 0 and near > middle > far > 0


def test_the_people_awareness_and_touch_make_the_events_newest_first() -> None:
    with ControlPanelController(PANEL) as controller:
        robot = _fake(controller)
        robot.people = {4: fake_person(4, (1.2, 0.1, 0.5))}
        _from_naoqi(lambda: robot.people_event("PeoplePerception/JustArrived", 4))
        _wait_until(lambda: bool(controller.people_view().people))
        controller.start_awareness("SemiEngaged", "Head", 4)
        _wait_until(lambda: controller.people_view().tracked_person_id == 4)
        _from_naoqi(lambda: robot.touch("RearTactilTouched", 1.0))
        _wait_until(lambda: any("head rear touched" in e for e in controller.events()))

        view = controller.people_view()
        assert (view.engaged_person_id, view.awareness_running) == (4, True)
        table = people_markdown(view)
        assert "| **#4** ● ◎ | yes | 1.30 m |" in table
        events = [line.split("  ", 1)[1] for line in controller.events()]
        assert events.index("head rear touched") < events.index("#4 arrived")
        assert "awareness on (SemiEngaged, Head)" in events
        assert "engaged #4" in events and "awareness follows #4" in events
        assert controller.snapshot().awareness == "following #4 (SemiEngaged, Head)"


# endregion

# region The texts


def _people(*ids: int, active: bool = True, **extra: Any) -> PeopleReport:
    people = tuple(
        Person(
            i,
            True,
            1.0,
            0.0,
            0.0,
            (1.0, 0.0, 0.5),
            (1.0, 0.0, 0.5),
            2.0,
            0.0,
            True,
            1.7,
        )
        for i in ids
    )
    fields: dict[str, Any] = {"arrived": (), "left": (), "identified": ()}
    fields.update(extra)
    return PeopleReport(people=people, ts=1.0, active=active, **fields)


def test_describe_people_change_names_arrivals_departures_and_identities() -> None:
    off = _people(active=False)
    assert describe_people_change(off, _people()) == ["people perception on"]
    arrived = _people(3, arrived=(3,))
    assert describe_people_change(_people(), arrived) == ["#3 arrived"]
    left = _people(left=(PersonDeparture(3, "left"),))
    assert describe_people_change(arrived, left) == ["#3 left (left)"]
    known = PeopleReport(
        people=(
            Person(
                5,
                True,
                1.0,
                0.0,
                0.0,
                (1.0, 0.0, 0.5),
                (1.0, 0.0, 0.5),
                2.0,
                0.0,
                True,
                1.7,
                "Ada",
            ),
        ),
        arrived=(),
        left=(),
        identified=(5,),
        ts=1.0,
        active=True,
    )
    assert describe_people_change(_people(5), known) == ["#5 identified as Ada"]


def _awareness(**fields: Any) -> AwarenessReport:
    base: dict[str, Any] = {
        "running": True,
        "engagement_mode": "Unengaged",
        "tracking_mode": "Head",
        "engaged_person_id": None,
        "tracked_person_id": None,
        "ts": 1.0,
        "active": True,
    }
    base.update(fields)
    return AwarenessReport(**base)


def test_describe_awareness_change_names_each_transition() -> None:
    off, on = _awareness(running=False), _awareness()
    assert describe_awareness_change(off, on) == ["awareness on (Unengaged, Head)"]
    assert describe_awareness_change(on, off) == ["awareness off"]
    following = _awareness(tracked_person_id=2)
    assert describe_awareness_change(on, following) == ["awareness follows #2"]
    assert describe_awareness_change(following, on) == ["awareness follows nobody"]
    engaged = _awareness(engaged_person_id=2, engagement_mode="FullyEngaged")
    assert describe_awareness_change(on, engaged) == [
        "awareness on (FullyEngaged, Head)",
        "engaged #2",
    ]
    assert describe_awareness_change(engaged, on)[-1] == "engagement ended"


def test_describe_posture_change_names_a_move_and_where_it_settles() -> None:
    crouch = PostureState("Crouch", "Crouching", False, None, 1.0)
    moving = PostureState("Unknown", "Unknown", True, "Stand", 2.0)
    stand = PostureState("Stand", "Standing", False, None, 3.0)
    assert describe_posture_change(None, crouch) == ["posture Crouch (Crouching)"]
    assert describe_posture_change(crouch, moving) == ["moving to Stand"]
    assert describe_posture_change(moving, moving) == []
    assert describe_posture_change(moving, stand) == ["posture Stand (Standing)"]
    assert describe_posture_change(stand, None) == []
    assert (
        describe_touch(TouchEvent("FrontTactilTouched", False)) == "head front released"
    )


# endregion

# region The session over app-setup's model

FAKE: dict[str, object] = {"naoqi": {"backend": "fake"}}


def _model(
    folder: Path,
    session: RobotSession | None = None,
    *,
    saved: dict[str, object] | None = FAKE,
) -> AppModel:
    """The panel's model over a folder of its own, its secrets kept off os.environ, the
    fake saved as its config (`saved=None` keeps the app's default)."""
    config_folder = ConfigFolder(folder, APP.default_config)
    model = AppModel(
        APP,
        config_folder,
        SecretStore(config_folder.env_path, {}),
        locked=session.locked if session is not None else None,
    )
    if saved is not None:
        model.save(saved)
    return model


def test_a_session_starts_from_the_saved_config_and_locks_it_until_stopped(
    tmp_path: Path,
) -> None:
    session = RobotSession()
    model = _model(tmp_path, session)
    model.save(
        {
            "naoqi": {
                "backend": "fake",
                "state": {"awareness": {"engagement_mode": "SemiEngaged"}},
            }
        }
    )

    assert session.start(model) == []
    try:
        controller = session.require()
        assert controller.running
        awareness = controller.bridge.config.state.awareness
        assert awareness is not None and awareness.engagement_mode == "SemiEngaged"
        assert session.start(model) == [] and session.require() is controller
        with pytest.raises(RuntimeError):
            model.save(FAKE)  # in use: refused
    finally:
        assert session.stop()
    assert not controller.running and not session.locked()
    model.save(FAKE)  # free again
    assert not session.stop()
    with pytest.raises(BridgeError, match="press Start"):
        session.require()


def test_a_config_with_blockers_starts_nothing_and_says_why(tmp_path: Path) -> None:
    session = RobotSession()
    model = _model(tmp_path, session)
    model.save({"naoqi": {"backend": "real"}})  # no robot.ip

    reasons = session.start(model)

    assert reasons and "/naoqi/robot/ip" in reasons[0]
    assert session.reasons == reasons
    assert session.controller is None and not session.locked()


def test_a_bring_up_that_fails_is_a_reason_and_leaves_nothing_running(
    tmp_path: Path,
) -> None:
    session = RobotSession()
    model = _model(tmp_path, session)
    model.save(
        {
            "naoqi": {
                "backend": "real",
                "robot": {"ip": "127.0.0.1", "port": 1, "connect_timeout_s": 1},
            }
        }
    )

    (reason,) = session.start(model)

    assert reason.startswith("The session could not start")
    assert session.controller is None and session.status == "stopped"


def test_the_default_config_is_the_full_profile_valid_and_started_at_launch(
    tmp_path: Path,
) -> None:
    model = _model(
        tmp_path, saved=None
    )  # an empty folder: app-setup writes the default

    assert DEFAULT_CONFIG_FILE == EXAMPLES / "full.json"
    panel = json.loads(DEFAULT_CONFIG_FILE.read_text("utf-8"))
    assert APP.bare and APP.default_config == DEFAULT_CONFIG == panel
    assert json.loads((tmp_path / "config.json").read_text("utf-8")) == panel
    assert model.saved_config() == {"naoqi": panel}
    assert model.blockers(model.saved_config()) == []  # the fake needs nothing
    assert starts_at_launch(model, None) and not starts_at_launch(model, False)


def test_a_saved_config_is_the_bridge_document_in_the_folder(tmp_path: Path) -> None:
    _model(tmp_path, saved={"naoqi": {"backend": "fake", "streams": {}}})

    stored = json.loads((tmp_path / "config.json").read_text("utf-8"))
    assert stored == {"backend": "fake", "streams": {}}


# endregion

# region The launch and the config app


def _panel_from_file(path: Path, *args: str) -> Launch:
    return open_panel(["--config", str(path), *args])


def test_the_panel_runs_a_config_file_as_it_is_and_starts_at_launch(
    tmp_path: Path,
) -> None:
    config = tmp_path / "robot.json"
    document = {"backend": "fake", "perception": {"faces": {"enabled": True}}}
    config.write_text(json.dumps(document), encoding="utf-8")

    launch = _panel_from_file(config)
    try:
        assert launch.started_at_launch
        controller = launch.session.require()
        assert controller.bridge.config.perception.faces.enabled
        assert not launch.model.editable
        assert launch.model.saved_config() == {"naoqi": document}
    finally:
        launch.session.stop()
    with pytest.raises(RuntimeError):
        launch.model.save(FAKE)  # never written
    assert json.loads(config.read_text("utf-8")) == document
    assert not (tmp_path / "config.json").exists()


def test_a_config_file_run_with_no_start_starts_nothing(tmp_path: Path) -> None:
    config = tmp_path / "robot.json"
    config.write_text(json.dumps({"backend": "fake"}), encoding="utf-8")

    launch = _panel_from_file(config, "--no-start")

    assert not launch.started_at_launch and launch.session.controller is None


def test_a_missing_config_file_stops_the_launch_with_the_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        open_panel(["--config", str(tmp_path / "nowhere.json")])
    assert "nowhere.json" in capsys.readouterr().err


@pytest.mark.parametrize("profile", sorted(p.name for p in EXAMPLES.glob("*.json")))
def test_every_profile_is_one_the_panel_can_run(profile: str) -> None:
    source = ConfigFile(EXAMPLES / profile)
    model = AppModel(APP, source, SecretStore(source.env_path, {}))
    assert model.check_config(model.saved_config()) == []


def test_the_config_app_saves_a_bare_document_to_its_file(tmp_path: Path) -> None:
    from app_setup.ui import config_page

    from examples.config_app import open_model

    config = tmp_path / "robot.json"
    config.write_text(json.dumps({"backend": "fake"}), encoding="utf-8")

    _, model = open_model([str(config)])
    config_page(model)  # the page builds over it

    assert model.editable and model.saved_config() == {"naoqi": {"backend": "fake"}}
    model.save({"naoqi": {"backend": "sim", "sim": {"spawn": "never"}}})
    saved = json.loads(config.read_text("utf-8"))
    assert saved == {"backend": "sim", "sim": {"spawn": "never"}}


def test_the_config_app_refuses_a_missing_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from examples.config_app import open_model

    with pytest.raises(SystemExit):
        open_model([str(tmp_path / "nowhere.json")])
    assert "nowhere.json" in capsys.readouterr().err


# endregion

# region The page


def _tabs(page: Any) -> tuple[list[Any], list[Any]]:
    blocks = list(page.blocks.values())
    labels = [getattr(b, "label", None) for b in blocks if isinstance(b, gr.Tab)]
    selected = [getattr(b, "selected", None) for b in blocks if isinstance(b, gr.Tabs)]
    return labels, selected


def test_the_page_puts_robot_first_opens_on_setup_and_ticks_without_a_session(
    tmp_path: Path,
) -> None:
    session = RobotSession()
    page = build_page(_model(tmp_path, session), session)

    labels, selected = _tabs(page)
    assert [t for t in labels if t in ("Robot", "Setup", "Secrets")] == [
        "Robot",
        "Setup",
    ]
    assert "setup" in selected and "robot" not in selected
    assert refresh_session(session, [])[0] == NO_SESSION
    assert refresh_session_camera(session, "top", [])[0] is None
    assert "press Start" in session_markdown(session)


def test_the_page_opens_on_robot_when_the_session_started_at_launch(
    tmp_path: Path,
) -> None:
    session = RobotSession()
    page = build_page(_model(tmp_path, session), session, started_at_launch=True)

    _, selected = _tabs(page)
    assert "robot" in selected and "setup" not in selected


def test_the_page_builds_over_a_session_and_its_ticks_read_the_state(
    tmp_path: Path,
) -> None:
    session = RobotSession()
    with ControlPanelController(PANEL) as controller:
        session.controller = controller
        build_page(_model(tmp_path, session, saved=None), session)
        table, mic_level, log_text, _joints = refresh(controller, [])
        assert "fake" in table and "a NAO" in table
        assert mic_level == 0.0 and log_text == ""
        _wait_until(lambda: controller.camera_frame_rgb("top") is not None)
        frame, faces_text, people_text, awareness_text, _ = refresh_camera(
            controller, "top", []
        )
        assert frame is not None and frame.ndim == 3
        # Shown as a mirror: the fake's blue ramp rises left to right, so here it falls.
        assert frame[0, 0, 2] > frame[0, -1, 2]
        assert faces_text.startswith("### Faces")
        assert people_text == "nobody present"
        assert awareness_text == "### Awareness: off"
        _wait_until(lambda: "HeadYaw" in refresh(controller, [])[3])
        assert "running on the `fake` backend, a NAO" in session_markdown(session)


def _interactive(update: dict[str, object]) -> object:
    return update["interactive"]


def test_start_and_stop_are_greyed_by_the_sessions_status(tmp_path: Path) -> None:
    session = RobotSession()
    model = _model(tmp_path, session)
    assert [_interactive(b) for b in session_buttons(session)] == [True, False]
    session.start(model)
    try:
        assert [_interactive(b) for b in session_buttons(session)] == [False, True]
    finally:
        session.stop()
    assert [_interactive(b) for b in session_buttons(session)] == [True, False]
    model.save({"naoqi": {"backend": "real"}})
    session.start(model)  # starts nothing: Start stays enabled
    assert [_interactive(b) for b in session_buttons(session)] == [True, False]
    assert "not started" in session_markdown(session)


def test_the_faces_table_says_when_detection_is_off() -> None:
    assert faces_markdown(FaceView(False, None, [])).endswith("(face detection is off)")
    assert faces_markdown(FaceView(True, "top", [])).endswith("nobody in view")


# endregion


def test_the_person_id_field_is_empty_for_automatic_and_a_whole_number_otherwise() -> (
    None
):
    assert person_id("") is None and person_id("  ") is None and person_id(None) is None
    assert person_id(" 4 ") == 4
    with pytest.raises(ValueError, match="person id must be a whole number"):
        person_id("four")


def test_the_awareness_controls_start_fully_engaged_unless_the_config_says() -> None:
    assert awareness_modes(NaoqiBridgeConfig()) == ("FullyEngaged", "Head")
    config = NaoqiBridgeConfig.from_dict(
        {"state": {"awareness": {"engagement_mode": "SemiEngaged"}}}
    )
    assert awareness_modes(config) == ("SemiEngaged", "Head")
