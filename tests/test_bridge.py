"""NaoqiBridge (specs/bridge.md) on the ``fake`` backend: lifecycle, the catalog
classifier, verbs, running-item tracking and stop semantics, and the streams.

No robot needed. Async runs via ``asyncio.run``.
"""

import asyncio
import threading
import time
from collections.abc import Callable, Collection, Coroutine
from typing import Any

import pytest

from naoqi_bridge import (
    BridgeError,
    BusyError,
    CommandFailedError,
    MotorsOffError,
    NotConnectedError,
    NotPlayingError,
    NotRunningError,
    NotSupportedError,
    RobotInfo,
)
from naoqi_bridge.bridge import (
    REACTION_TYPES,
    JointsState,
    NaoqiBridge,
    PostureState,
    TouchEvent,
    build_catalog,
)
from naoqi_bridge.config import (
    AudioStream,
    AwarenessSettings,
    CameraStream,
    CameraStreams,
    ExclusiveSettings,
    JointsStream,
    NaoqiBridgeConfig,
    PerceptionModuleSettings,
    PerceptionSettings,
    StateSettings,
    StreamSettings,
)
from naoqi_bridge.fake_robot import (
    JOINT_NAMES,
    NAO_V5,
    PEPPER,
    POSTURE_ANGLES,
    FakeNaoqiRobot,
)
from naoqi_bridge.robot import (
    CAPABILITIES,
    RobotCapability,
    RobotConnectionError,
    RobotRead,
)

ALL_STREAMS = NaoqiBridgeConfig(
    streams=StreamSettings(
        joints=JointsStream(enabled=True, period_s=0.02),
        audio=AudioStream(enabled=True, channel="left"),
    )
)


def fake(bridge: NaoqiBridge) -> FakeNaoqiRobot:
    robot = bridge.robot
    assert isinstance(robot, FakeNaoqiRobot)
    return robot


async def wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


# --- Lifecycle ----------------------------------------------------------------


def test_async_with_connects_then_closes_the_robot():
    async def run() -> tuple[FakeNaoqiRobot, bool, bool]:
        async with NaoqiBridge("fake") as bridge:
            robot = fake(bridge)
            connected_inside = robot.connected
        return robot, connected_inside, bridge.running

    robot, connected_inside, running_after = asyncio.run(run())
    assert connected_inside
    assert not robot.connected
    assert not running_after


def test_robot_is_only_reachable_while_running():
    bridge = NaoqiBridge("fake")
    with pytest.raises(NotRunningError):
        _ = bridge.robot


def test_starting_twice_is_an_error_and_restart_after_stop_works():
    async def run() -> None:
        bridge = NaoqiBridge("fake")
        await bridge.start()
        with pytest.raises(BridgeError):
            await bridge.start()
        await bridge.stop()
        await bridge.stop()  # no-op
        await bridge.start()
        await bridge.say("again")
        await bridge.stop()

    asyncio.run(run())


def test_verbs_raise_not_running_when_the_bridge_is_stopped():
    bridge = NaoqiBridge("fake")
    with pytest.raises(NotRunningError, match="call start"):
        asyncio.run(bridge.say("hello"))
    # Checked before the catalog: a stopped bridge doesn't call an id unknown.
    with pytest.raises(NotRunningError):
        asyncio.run(bridge.dance("macarena"))


# --- Catalog ------------------------------------------------------------------


def test_catalog_classifies_the_package_list():
    catalog = build_catalog(FakeNaoqiRobot().list_packages())

    assert set(catalog.dances) == {
        "caravan-palace-se",
        "eagle-dance",
        "gangnam-style",
        "thriller-dance",
    }
    # System packages, dances and dialog packages are not apps.
    assert set(catalog.apps) == {
        "follow-me",
        "presentation",
        "soccer-demonstration",
        "walktotheball",
    }
    assert catalog.dances["eagle-dance"].localized_name.fr_FR == "La danse de l'aigle"

    happy = {b.behavior_name for b in catalog.reactions["Happy"]}
    assert happy == {
        "animations/Stand/Emotions/Positive/Happy_1",
        "animations/Stand/Emotions/Positive/Happy_2",
        "animations/Stand/Emotions/Positive/Excited_1",  # tagged happy too
    }  # the Sit/ emotion is left out
    # Every type is reachable, each by its tag.
    assert all(catalog.reactions[t] for t in REACTION_TYPES)
    surprised = [b.behavior_name for b in catalog.reactions["Surprised"]]
    assert surprised == ["animations/Stand/Emotions/Negative/Surprise_1"]
    assert [b.behavior_name for b in catalog.reactions["HeadTouched"]] == [
        "dialog_touch/animations/head_touched"
    ]

    up_left = catalog.body_actions["UpLArm"]
    assert up_left.description == "Raise left arm"
    assert up_left.behavior_name == "dialog_move_arms/animations/UpLArm"
    assert catalog.body_actions["StretchBothArms"].description == "Stretch both arms"


def test_catalog_skips_malformed_packages():
    catalog = build_catalog(
        [{"uuid": "broken"}, {"uuid": "half", "elems": {"names": {}}}]
    )
    assert catalog.dances == {} and catalog.apps == {} and catalog.body_actions == {}
    assert all(not behaviors for behaviors in catalog.reactions.values())


def test_catalog_tolerates_sub_behaviors_without_names_or_tags():
    bare = {
        "uuid": "dialog_move_arms",
        "elems": {
            "names": {"en_US": "Move arms"},
            "descriptions": {},
            "contents": {"behaviors": [{"path": "animations/UpRArm"}]},
        },
    }
    catalog = build_catalog([bare])
    assert catalog.body_actions["UpRArm"].description == "Raise right arm"


def _package(
    uuid: str, name: str, description: str, behaviors: list[dict[str, Any]]
) -> dict[str, Any]:
    """A package in packages2 shape, as a Pepper's NAOqi 2.5 lists it."""
    return {
        "uuid": uuid,
        "elems": {
            "names": {"en_US": name, "fr_FR": name},
            "descriptions": {"en_US": description},
            "contents": {"behaviors": behaviors},
        },
    }


def _entry(
    path: str, *, tags: list[str] | None = None, **fields: Any
) -> dict[str, Any]:
    return {
        "path": path,
        "langToName": fields.pop("names", None),
        "langToDesc": fields.pop("descriptions", None),
        "langToTags": {"en_US": tags} if tags is not None else None,
        **fields,
    }


# Shapes from a Pepper's package list (NAOqi 2.5.10.7), trimmed.
PEPPER_PACKAGES = [
    # Tagged a dance; its description says so with a capital.
    _package("akb48", "AKB48", 'Dance "AKB48 - Heavy Rotation"', [_entry(".")]),
    # #dance, on a sub-behavior with no name or description of its own.
    _package(
        "dance_date",
        "dance-date",
        "Dance dedicated to the Atelier.\r\n",
        [_entry("behavior_1", tags=["#dance"], userRequestable=True)],
    ),
    # Only the package says dance: its launcher is the dance, its parts are not.
    _package(
        "arcadia",
        "Arcadia Dance",
        "Arcadia dance is a dance based on an electronic music.",
        [
            _entry("body"),
            _entry("body_launcher", nature="interactive"),
            _entry(
                "full_launcher",
                names={"en_US": "Arcadia Dance"},
                userRequestable=True,
            ),
        ],
    ),
    # No tag: its description names it a dance.
    _package(
        "marumori", "Maru Maru Mori Mori!", "Pepper's 'Maru' dance.", [_entry(".")]
    ),
    # An app started from a sub-behavior, named by its package.
    _package(
        "seeandlisten",
        "See and Listen",
        "Come closer, hide your face and snap your fingers!",
        [_entry("main", userRequestable=True), _entry("parts/intro")],
    ),
    # "guidance" is no dance.
    _package("tour", "Tour", "Gives guidance around the shop.", [_entry(".")]),
    # A NAO's (2.1): no userRequestable, but a solitary activity, and Choregraphe's tool.
    _package(
        "stay-relaxed-0355b7",
        "Stay Relaxed",
        "Keep the robot's arms and legs unstiffened while seated.",
        [_entry(".", nature="solitary")],
    ),
    _package(
        "animationMode",
        "Animation mode",
        "Puts the robot in puppet-like mode.",
        [_entry(".", nature="interactive")],
    ),
    # Run in the background by Autonomous Life: its manifest says no user launches it.
    _package(
        "000_orientation",
        "Orientation",
        "With Orientation, your robot can learn his surroundings.",
        [_entry(".", userRequestable=False, nature=""), _entry("helper")],
    ),
    # The animation library: its waiting animations are tagged dance, and aren't.
    _package(
        "animations",
        "Animation Library",
        "",
        [_entry("Stand/Waiting/FunnyDancer_1", tags=["dance", "funny"])],
    ),
    _package(
        "dialog_move_hands",
        "dialog_move_hands",
        "",
        [_entry("animations/OpenLHand"), _entry("animations/UpBothArms")],
    ),
    _package(
        "dialog_move_head",
        "dialog_move_head",
        "",
        [_entry("animations/LookUp"), _entry("animations/NodTwice")],
    ),
    _package(
        "dialog_move_arms", "dialog_move_arms", "", [_entry("animations/UpBothArms")]
    ),
]


def test_a_peppers_dances_apps_and_body_actions_are_found():
    catalog = build_catalog(PEPPER_PACKAGES)

    assert set(catalog.dances) == {
        "akb48",
        "dance_date/behavior_1",
        "arcadia/full_launcher",
        "marumori",
    }
    date = catalog.dances["dance_date/behavior_1"]
    assert date.localized_name.en_US == "dance-date"  # its package's name
    assert date.description == "Dance dedicated to the Atelier."

    assert set(catalog.apps) == {"seeandlisten/main", "tour"}
    assert catalog.apps["seeandlisten/main"].localized_name.en_US == "See and Listen"

    actions = {key: action.description for key, action in catalog.body_actions.items()}
    assert actions == {
        "OpenLHand": "Open left hand",
        "UpBothArms": "Raise both arms",
        "LookUp": "Look up",
        "NodTwice": "Nod twice",  # a leaf not in the table, spelled out
    }
    # Held by two packages: dialog_move_arms's, whichever comes first.
    assert catalog.body_actions["UpBothArms"].behavior_name == (
        "dialog_move_arms/animations/UpBothArms"
    )


def test_getters_serve_the_robot_catalog_once_started():
    async def run() -> tuple[int, int, list[str]]:
        bridge = NaoqiBridge("fake")
        before = len(bridge.get_dance_behaviors())
        async with bridge:
            return (
                before,
                len(bridge.get_dance_behaviors()),
                bridge.get_expressive_reaction_types(),
            )

    before, after, reaction_types = asyncio.run(run())
    assert (before, after) == (0, 4)
    assert reaction_types == list(REACTION_TYPES)
    assert reaction_types[:4] == ["Happy", "Proud", "Laugh", "Sad"]
    assert reaction_types[-1] == "HeadTouched"


# --- Verbs --------------------------------------------------------------------


def test_verbs_drive_the_robot():
    async def run() -> list[tuple[str, dict[str, Any]]]:
        async with NaoqiBridge("fake") as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.commands.clear()
            await bridge.set_tts_language("French")
            await bridge.say("Bonjour")
            await bridge.stand_up()
            await bridge.change_eyes_color("cyan")
            await bridge.set_breathing_enabled(True, "Body")
            return list(robot.commands)

    assert asyncio.run(run()) == [
        ("set_language", {"language": "French"}),
        ("say", {"text": "Bonjour"}),
        ("go_to_posture", {"posture": "Stand", "speed": 0.8, "max_tries": 3}),
        ("fade_eyes", {"color": "cyan"}),
        ("set_breathing", {"chain_name": "Body", "enabled": True}),
    ]


def test_a_posture_not_reached_raises_command_failed():
    async def run() -> None:
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            fake(bridge).posture_succeeds = False
            await bridge.sit_down()

    with pytest.raises(CommandFailedError, match="sit_down failed: .*Sit posture"):
        asyncio.run(run())


# --- The robot ------------------------------------------------------------------


def test_the_robot_is_read_at_start_and_forgotten_at_stop():
    async def run() -> tuple[RobotInfo, NaoqiBridge]:
        async with NaoqiBridge("fake") as bridge:
            info = bridge.robot_info
        return info, bridge

    info, bridge = asyncio.run(run())
    assert info == RobotInfo("nao", "Nao", "5.0.0", NAO_V5.postures)
    with pytest.raises(NotRunningError):
        _ = bridge.robot_info


def test_a_pepper_is_told_from_its_body_type(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(FakeNaoqiRobot, "ROBOT", PEPPER)

    async def run() -> RobotInfo:
        async with NaoqiBridge("fake") as bridge:
            return bridge.robot_info

    assert asyncio.run(run()).model == "pepper"


def test_a_pepper_refuses_to_sit_without_moving_and_still_stands(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(FakeNaoqiRobot, "ROBOT", PEPPER)

    async def run() -> list[str]:
        async with NaoqiBridge("fake") as bridge:
            # Refused before the motors are asked: waking it wouldn't help.
            with pytest.raises(
                NotSupportedError,
                match="sit_down: a Pepper has no Sit posture; "
                "it has Crouch, Stand, StandInit, StandZero",
            ):
                await bridge.sit_down()
            await bridge.wake_up()
            await bridge.stand_up()
            return [method for method, _ in fake(bridge).commands]

    commands = asyncio.run(run())
    assert "is_awake" not in commands[: commands.index("wake_up")]
    assert commands.count("go_to_posture") == 1  # the stand, never the sit


def test_a_robot_that_names_no_postures_is_asked_anyway(
    monkeypatch: pytest.MonkeyPatch,
):
    # A robot whose identity couldn't be read: Naoqi's own answer decides.
    monkeypatch.setattr(FakeNaoqiRobot, "ROBOT", RobotRead(None, None, ()))

    async def run() -> RobotInfo:
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            with pytest.raises(CommandFailedError, match="did not reach the Sit"):
                await bridge.sit_down()  # the fake, like Naoqi, answers False
            return bridge.robot_info

    assert asyncio.run(run()) == RobotInfo(None, None, None, ())


def test_a_robot_that_cannot_say_which_it_is_still_starts(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    def broken(self: FakeNaoqiRobot) -> RobotRead:
        raise RuntimeError("ALMemory unreachable")

    monkeypatch.setattr(FakeNaoqiRobot, "read_robot", broken)

    async def run() -> RobotInfo:
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            await bridge.sit_down()  # unknown postures: asked, and the fake sits
            return bridge.robot_info

    assert asyncio.run(run()).model is None
    assert any("which robot" in m for m in caplog.messages)


def test_a_robot_error_is_raised_with_its_reason_and_chained(
    monkeypatch: pytest.MonkeyPatch,
):
    naoqi_error = RuntimeError("ALAnimatedSpeech is gone")

    def broken_say(text: str) -> None:
        raise naoqi_error

    async def run() -> None:
        async with NaoqiBridge("fake") as bridge:
            monkeypatch.setattr(fake(bridge), "say", broken_say)
            await bridge.say("hello")

    with pytest.raises(CommandFailedError) as raised:
        asyncio.run(run())
    assert str(raised.value) == "say failed: ALAnimatedSpeech is gone"
    assert raised.value.__cause__ is naoqi_error


def test_verbs_that_move_the_body_need_the_motors_on():
    async def run() -> tuple[list[str], list[tuple[str, dict[str, Any]]]]:
        messages: list[str] = []
        async with NaoqiBridge("fake") as bridge:
            robot = fake(bridge)
            robot.commands.clear()
            for verb in (
                bridge.stand_up(),
                bridge.sit_down(),
                bridge.set_breathing_enabled(True, "Body"),
                bridge.run_behavior("animations/Stand/Emotions/Positive/Happy_1"),
                bridge.dance("eagle-dance"),
                bridge.expressive_reaction("Happy"),
                bridge.body_action("UpLArm"),
                bridge.run_app("follow-me"),
            ):
                with pytest.raises(MotorsOffError) as raised:
                    await verb
                messages.append(str(raised.value))
            # Nothing was sent, and nothing is left tracked as playing.
            assert robot.commands == []
            assert bridge.current_dances == () and bridge.current_behaviors == ()
            # Verbs that don't move the body work with the motors off.
            await bridge.say("I am resting")
            await bridge.change_eyes_color("blue")
            await bridge.set_breathing_enabled(False, "Body")
            return messages, list(robot.commands)

    messages, commands = asyncio.run(run())
    assert [m.split(":")[0] for m in messages] == [
        "stand_up",
        "sit_down",
        "set_breathing_enabled",
        "run_behavior",
        "dance",
        "expressive_reaction",
        "body_action",
        "run_app",
    ]
    assert messages[0] == "stand_up: the motors are off; call wake_up() first"
    assert [name for name, _ in commands] == ["say", "fade_eyes", "set_breathing"]


def test_is_awake_reads_the_motors_from_the_robot_each_time():
    async def run() -> list[bool]:
        async with NaoqiBridge("fake") as bridge:
            seen = [await bridge.is_awake()]
            await bridge.wake_up()
            seen.append(await bridge.is_awake())
            fake(bridge).awake = False  # the robot went to rest on its own
            seen.append(await bridge.is_awake())
        with pytest.raises(NotRunningError):
            await bridge.is_awake()
        return seen

    assert asyncio.run(run()) == [False, True, False]


def test_the_motors_are_asked_each_time_not_remembered():
    async def run() -> None:
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            await bridge.stand_up()
            await bridge.rest()
            with pytest.raises(MotorsOffError):
                await bridge.stand_up()
            await bridge.wake_up()
            fake(bridge).awake = False  # e.g. the fall manager cut the motors
            with pytest.raises(MotorsOffError):
                await bridge.dance("eagle-dance")
            # An unknown id is still reported as such, motors on or off.
            with pytest.raises(ValueError, match="unknown dance"):
                await bridge.dance("macarena")

    asyncio.run(run())


def test_unknown_catalog_ids_raise_value_error_naming_the_known_ones():
    async def run() -> list[str]:
        messages: list[str] = []
        async with NaoqiBridge("fake") as bridge:
            for verb in (
                bridge.dance("macarena"),
                bridge.run_app("nope"),
                bridge.body_action("Wave"),
                bridge.expressive_reaction("Grumpy"),
                bridge.stop_dance("macarena"),
            ):
                with pytest.raises(ValueError) as raised:
                    await verb
                messages.append(str(raised.value))
        return messages

    dance, app, body_action, reaction, stop = asyncio.run(run())
    assert dance.startswith("unknown dance 'macarena' (known: caravan-palace-se, ")
    assert "follow-me" in app
    assert "UpLArm" in body_action
    assert reaction == (
        f"unknown reaction type 'Grumpy' (known: {', '.join(REACTION_TYPES)})"
    )
    assert stop == dance


def test_a_reaction_type_without_behaviors_raises_value_error(
    monkeypatch: pytest.MonkeyPatch,
):
    packages = FakeNaoqiRobot().list_packages()
    for package in packages:  # a robot whose animations package has no Proud emotion
        behaviors = package["elems"]["contents"]["behaviors"]
        behaviors[:] = [
            b for b in behaviors if "proud" not in b["langToTags"].get("en_US", [])
        ]
    monkeypatch.setattr(FakeNaoqiRobot, "list_packages", lambda self: packages)

    async def run() -> None:
        async with NaoqiBridge("fake") as bridge:
            assert "Proud" in bridge.get_expressive_reaction_types()
            await bridge.expressive_reaction("Proud")

    with pytest.raises(ValueError, match="no behaviors installed .* 'Proud'"):
        asyncio.run(run())


def test_a_dance_runs_the_behavior_and_untracks_it_when_done():
    async def run() -> tuple[list[str], list[tuple[str, dict[str, Any]]]]:
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            await bridge.dance("gangnam-style")
            return list(bridge.current_dances), fake(bridge).commands

    current, commands = asyncio.run(run())
    assert current == []
    assert ("run_behavior", {"name": "gangnam-style"}) in commands


def test_stop_dance_ends_a_running_dance_but_not_an_idle_one():
    async def run() -> list[str]:
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            fake(bridge).behavior_duration_s = 5.0
            with pytest.raises(NotPlayingError, match="dance 'eagle-dance' is not"):
                await bridge.stop_dance("eagle-dance")
            dancing = asyncio.create_task(bridge.dance("eagle-dance"))
            await wait_until(lambda: "eagle-dance" in fake(bridge).running_behaviors)
            await bridge.stop_dance("eagle-dance")
            async with asyncio.timeout(1.0):
                await dancing  # ends normally, stopped well before its 5 s
            return fake(bridge).running_behaviors

    assert asyncio.run(run()) == []


def test_stop_dance_landing_before_naoqi_starts_the_dance_still_stops_it(
    monkeypatch: pytest.MonkeyPatch,
):
    run_behavior = FakeNaoqiRobot.run_behavior

    def late_run(self: FakeNaoqiRobot, name: str) -> None:
        time.sleep(0.2)  # Naoqi hasn't started it yet: a first stop finds nothing
        run_behavior(self, name)

    async def run() -> tuple[float, list[str]]:
        monkeypatch.setattr(FakeNaoqiRobot, "run_behavior", late_run)
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            fake(bridge).behavior_duration_s = 5.0
            dancing = asyncio.create_task(bridge.dance("eagle-dance"))
            await wait_until(lambda: "eagle-dance" in bridge.current_dances)
            started = time.monotonic()
            await bridge.stop_dance("eagle-dance")
            async with asyncio.timeout(1.0):
                await dancing  # stopped, not played for its 5 s
            return time.monotonic() - started, command_names(fake(bridge))

    elapsed, commands = asyncio.run(run())
    assert elapsed < 1.0  # stop_dance returned once the dance had stopped
    assert commands.count("stop_behavior") == 2  # the first stop was re-sent


def test_stop_expressive_reaction_stops_the_behavior_that_is_playing():
    async def run() -> tuple[str, list[tuple[str, dict[str, Any]]], set[str]]:
        async with NaoqiBridge("fake") as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.behavior_duration_s = 5.0
            reacting = asyncio.create_task(bridge.expressive_reaction("Happy"))
            await wait_until(lambda: "Happy" in bridge.current_expressive_reactions)
            playing = bridge.current_expressive_reactions["Happy"]
            await wait_until(lambda: playing in robot.running_behaviors)
            await bridge.stop_expressive_reaction("Happy")
            async with asyncio.timeout(1.0):
                await reacting
            catalog = build_catalog(robot.list_packages())
            happy = {b.behavior_name for b in catalog.reactions["Happy"]}
            return playing, robot.commands, happy

    playing, commands, happy = asyncio.run(run())
    assert playing in happy
    assert ("stop_behavior", {"name": playing}) in commands


@pytest.mark.fake_behavior_durations
def test_on_a_fresh_fake_behaviors_run_until_stopped():
    async def run() -> tuple[float, list[str], float]:
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            duration = fake(bridge).behavior_duration_s
            started = time.monotonic()
            dancing = asyncio.create_task(bridge.dance("eagle-dance"))
            await asyncio.sleep(0.2)
            running = list(bridge.current_dances)
            await bridge.stop_dance("eagle-dance")
            await asyncio.wait_for(dancing, 1.0)
            return duration, running, time.monotonic() - started

    duration, running, elapsed = asyncio.run(run())
    assert duration == 5.0
    assert running == ["eagle-dance"]  # still dancing after 0.2 s
    assert elapsed < 1.0  # ended by the stop, not by the 5 s


def test_stop_stops_what_still_runs_and_clears_tracking():
    # As the stop verbs do: the behavior and the speech end on the robot, and
    # their verbs return.
    async def run() -> tuple[bool, tuple[str, ...], list[str], list[str]]:
        bridge = NaoqiBridge("fake")
        await bridge.connect()
        robot = fake(bridge)
        await bridge.start()
        await bridge.wake_up()
        robot.behavior_duration_s = 5.0
        robot.speech_duration_s = 5.0
        app = asyncio.create_task(bridge.run_app("follow-me"))
        await wait_until(lambda: bridge.current_apps == ("follow-me",))
        speech = asyncio.create_task(bridge.say("a long sentence"))
        await wait_until(lambda: "say" in command_names(robot))
        await bridge.stop()
        async with asyncio.timeout(1.0):
            await asyncio.gather(app, speech)
        commands = command_names(robot)
        await bridge.disconnect()
        return bridge.running, bridge.current_apps, robot.running_behaviors, commands

    running, apps, on_robot, commands = asyncio.run(run())
    assert (running, apps, on_robot) == (False, (), [])
    assert {"stop_behavior", "stop_speech"} <= set(commands)


# --- Cancellation -------------------------------------------------------------

Verb = Callable[[NaoqiBridge], Coroutine[Any, Any, None]]
Tracking = Callable[[NaoqiBridge], Collection[str]]

SPANNING_BEHAVIOR_VERBS: list[tuple[Verb, Tracking]] = [
    (lambda b: b.dance("eagle-dance"), lambda b: b.current_dances),
    (lambda b: b.body_action("UpLArm"), lambda b: b.current_body_actions),
    (lambda b: b.run_app("follow-me"), lambda b: b.current_apps),
    (lambda b: b.run_behavior("eagle-dance"), lambda b: b.current_behaviors),
    (
        lambda b: b.expressive_reaction("Happy"),
        lambda b: b.current_expressive_reactions,
    ),
]


def command_names(robot: FakeNaoqiRobot) -> list[str]:
    return [name for name, _ in robot.commands]


async def start_dancing(bridge: NaoqiBridge) -> asyncio.Task[None]:
    """Wake the robot and start a 5 s ``eagle-dance``, returned once it's playing."""
    await bridge.wake_up()
    fake(bridge).behavior_duration_s = 5.0
    dancing = asyncio.create_task(bridge.dance("eagle-dance"))
    await wait_until(lambda: "eagle-dance" in fake(bridge).running_behaviors)
    return dancing


async def cancel_and_wait(task: asyncio.Task[None]) -> float:
    """Cancel ``task``, check it ends cancelled, and return how long that took."""
    started = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    return time.monotonic() - started


@pytest.mark.parametrize(
    ("verb", "tracking"),
    SPANNING_BEHAVIOR_VERBS,
    ids=["dance", "body_action", "run_app", "run_behavior", "expressive_reaction"],
)
def test_a_cancelled_behavior_verb_stops_its_behavior(verb: Verb, tracking: Tracking):
    async def run() -> tuple[str, float, list[str], Any, Any]:
        async with NaoqiBridge("fake") as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.behavior_duration_s = 5.0
            task = asyncio.create_task(verb(bridge))
            await wait_until(
                lambda: bool(robot.running_behaviors) and bool(tracking(bridge))
            )
            playing = robot.running_behaviors[0]
            elapsed = await cancel_and_wait(task)
            return (
                playing,
                elapsed,
                robot.running_behaviors,
                robot.commands,
                tracking(bridge),
            )

    playing, elapsed, running, commands, tracked = asyncio.run(run())
    assert elapsed < 1.0  # stopped, not waited out for 5 s
    assert running == []
    assert ("stop_behavior", {"name": playing}) in commands
    assert not tracked


def test_a_timeout_around_a_dance_stops_it():
    async def run() -> list[str]:
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            fake(bridge).behavior_duration_s = 5.0
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.1):
                    await bridge.dance("eagle-dance")
            return fake(bridge).running_behaviors

    assert asyncio.run(run()) == []


def test_a_cancelled_dance_stays_tracked_until_it_has_stopped(
    monkeypatch: pytest.MonkeyPatch,
):
    stop_behavior = FakeNaoqiRobot.stop_behavior

    def slow_stop(self: FakeNaoqiRobot, name: str) -> None:
        time.sleep(0.2)
        stop_behavior(self, name)

    async def run() -> tuple[tuple[str, ...], tuple[str, ...]]:
        monkeypatch.setattr(FakeNaoqiRobot, "stop_behavior", slow_stop)
        async with NaoqiBridge("fake") as bridge:
            dancing = await start_dancing(bridge)
            dancing.cancel()
            await asyncio.sleep(0.05)
            while_stopping = bridge.current_dances
            with pytest.raises(asyncio.CancelledError):
                await dancing
            return while_stopping, bridge.current_dances

    assert asyncio.run(run()) == (("eagle-dance",), ())


def test_a_cancelled_say_stops_the_speech():
    async def run() -> tuple[float, bool, list[str]]:
        async with NaoqiBridge("fake") as bridge:
            robot = fake(bridge)
            robot.speech_duration_s = 5.0
            saying = asyncio.create_task(bridge.say("A very long story"))
            await wait_until(lambda: robot.speaking)
            elapsed = await cancel_and_wait(saying)
            return elapsed, robot.speaking, command_names(robot)

    elapsed, speaking, commands = asyncio.run(run())
    assert elapsed < 1.0
    assert not speaking
    assert commands[-2:] == ["say", "stop_speech"]


def test_a_cancelled_posture_move_stops_and_raises_only_the_cancel():
    async def run() -> tuple[float, bool, list[str]]:
        async with NaoqiBridge("fake") as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.posture_duration_s = 5.0
            robot.posture_succeeds = False  # a stopped move hasn't reached Stand
            standing = asyncio.create_task(bridge.stand_up())
            await wait_until(lambda: robot.moving_posture)
            elapsed = await cancel_and_wait(standing)  # not CommandFailedError
            return elapsed, robot.moving_posture, command_names(robot)

    elapsed, moving, commands = asyncio.run(run())
    assert elapsed < 1.0
    assert not moving
    assert commands[-2:] == ["go_to_posture", "stop_posture"]


def test_a_stop_that_finds_nothing_yet_is_sent_again(monkeypatch: pytest.MonkeyPatch):
    stop_behavior = FakeNaoqiRobot.stop_behavior
    stops: list[str] = []

    def stop_missing_the_first_time(self: FakeNaoqiRobot, name: str) -> None:
        stops.append(name)
        if len(stops) == 1:
            self.commands.append(("stop_behavior", {"name": name}))  # too early
        else:
            stop_behavior(self, name)

    async def run() -> list[str]:
        monkeypatch.setattr("naoqi_bridge.bridge.STOP_RETRY_S", 0.05)
        monkeypatch.setattr(
            FakeNaoqiRobot, "stop_behavior", stop_missing_the_first_time
        )
        async with NaoqiBridge("fake") as bridge:
            await cancel_and_wait(await start_dancing(bridge))
            return fake(bridge).running_behaviors

    assert asyncio.run(run()) == []
    assert stops == ["eagle-dance", "eagle-dance"]


def test_a_stop_the_robot_never_confirms_gives_up_in_bounded_time(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    def ignored_stop(self: FakeNaoqiRobot, name: str) -> None:
        self.commands.append(("stop_behavior", {"name": name}))

    async def run() -> tuple[float, int, tuple[str, ...]]:
        monkeypatch.setattr("naoqi_bridge.bridge.STOP_RETRY_S", 0.02)
        monkeypatch.setattr(FakeNaoqiRobot, "stop_behavior", ignored_stop)
        async with NaoqiBridge("fake") as bridge:
            elapsed = await cancel_and_wait(await start_dancing(bridge))
            stops = command_names(fake(bridge)).count("stop_behavior")
            return elapsed, stops, bridge.current_dances

    elapsed, stops, tracked = asyncio.run(run())
    assert elapsed < 0.5  # 8 attempts of 20 ms, not the dance's 5 s
    assert stops == 8
    assert tracked == ()
    assert (
        "run_behavior: the robot did not confirm the stop after 8 attempts"
        in caplog.messages
    )


def test_a_failing_stop_is_logged_and_the_caller_still_gets_the_cancel(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    def broken_stop(self: FakeNaoqiRobot, name: str) -> None:
        raise RuntimeError("ALBehaviorManager is gone")

    async def run() -> tuple[str, ...]:
        monkeypatch.setattr(FakeNaoqiRobot, "stop_behavior", broken_stop)
        async with NaoqiBridge("fake") as bridge:
            await cancel_and_wait(await start_dancing(bridge))
            return bridge.current_dances

    assert asyncio.run(run()) == ()
    assert "run_behavior: stopping it failed" in caplog.messages


def test_a_second_cancel_does_not_cut_the_stop_short(monkeypatch: pytest.MonkeyPatch):
    stop_behavior = FakeNaoqiRobot.stop_behavior

    def slow_stop(self: FakeNaoqiRobot, name: str) -> None:
        time.sleep(0.1)
        stop_behavior(self, name)

    async def run() -> list[str]:
        monkeypatch.setattr(FakeNaoqiRobot, "stop_behavior", slow_stop)
        async with NaoqiBridge("fake") as bridge:
            dancing = await start_dancing(bridge)
            dancing.cancel()
            await asyncio.sleep(0.02)
            dancing.cancel()
            with pytest.raises(asyncio.CancelledError):
                await dancing
            return fake(bridge).running_behaviors

    assert asyncio.run(run()) == []


def test_a_cancel_during_the_motors_check_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
):
    asked = threading.Event()
    answer = threading.Event()

    def slow_is_awake(self: FakeNaoqiRobot) -> bool:
        asked.set()
        answer.wait(1.0)
        return True

    async def run() -> list[str]:
        monkeypatch.setattr(FakeNaoqiRobot, "is_awake", slow_is_awake)
        async with NaoqiBridge("fake") as bridge:
            dancing = asyncio.create_task(bridge.dance("eagle-dance"))
            await wait_until(asked.is_set)
            await cancel_and_wait(dancing)
            answer.set()
            await asyncio.sleep(0.05)
            return command_names(fake(bridge))

    commands = asyncio.run(run())
    assert "run_behavior" not in commands
    assert "stop_behavior" not in commands


def test_the_session_is_usable_right_after_a_cancel():
    async def run() -> tuple[list[str], bool]:
        async with NaoqiBridge("fake") as bridge:
            await cancel_and_wait(await start_dancing(bridge))
            fake(bridge).behavior_duration_s = 0.0
            await bridge.dance("gangnam-style")
            return command_names(fake(bridge)), fake(bridge).awake

    commands, awake = asyncio.run(run())
    assert commands.count("run_behavior") == 2
    assert "rest" not in commands
    assert awake


def test_a_cancelled_instant_verb_returns_at_once_and_its_command_completes(
    monkeypatch: pytest.MonkeyPatch,
):
    fade_eyes = FakeNaoqiRobot.fade_eyes

    def slow_fade(self: FakeNaoqiRobot, color: str) -> None:
        time.sleep(0.3)
        fade_eyes(self, color)

    async def run() -> tuple[float, list[str]]:
        monkeypatch.setattr(FakeNaoqiRobot, "fade_eyes", slow_fade)
        async with NaoqiBridge("fake") as bridge:
            fading = asyncio.create_task(bridge.change_eyes_color("red"))
            await asyncio.sleep(0.05)
            elapsed = await cancel_and_wait(fading)
            await asyncio.sleep(0.4)
            return elapsed, command_names(fake(bridge))

    elapsed, commands = asyncio.run(run())
    assert elapsed < 0.2
    assert commands.count("fade_eyes") == 1


def test_a_start_cancelled_while_connecting_closes_the_robot(
    monkeypatch: pytest.MonkeyPatch,
):
    connect = FakeNaoqiRobot.connect
    robots: list[FakeNaoqiRobot] = []

    def slow_connect(
        self: FakeNaoqiRobot, cancel: threading.Event | None = None
    ) -> None:
        robots.append(self)
        time.sleep(0.2)  # deaf to the cancel: connects anyway
        connect(self)

    async def run() -> tuple[bool, float]:
        monkeypatch.setattr(FakeNaoqiRobot, "connect", slow_connect)
        bridge = NaoqiBridge("fake")
        starting = asyncio.create_task(bridge.start())
        await asyncio.sleep(0.05)
        elapsed = await cancel_and_wait(starting)
        return bridge.running, elapsed

    running, elapsed = asyncio.run(run())
    assert not running
    assert elapsed >= 0.1  # waited for the connection in flight
    # a cancelled connect(): the connection's reads ran through, nothing was
    # subscribed, then the robot was closed
    assert command_names(robots[0]) == ["connect", "close"]
    assert not robots[0].connected


def test_a_start_cancelled_while_connecting_gives_up_the_connection(
    monkeypatch: pytest.MonkeyPatch,
):
    robots: list[FakeNaoqiRobot] = []

    def pending_connect(
        self: FakeNaoqiRobot, cancel: threading.Event | None = None
    ) -> None:
        # A silent host: no answer for 5 s, unless the connection is cancelled.
        robots.append(self)
        assert cancel is not None
        cancel.wait(5.0)
        raise RobotConnectionError("connection cancelled")

    async def run() -> tuple[bool, float]:
        monkeypatch.setattr(FakeNaoqiRobot, "connect", pending_connect)
        bridge = NaoqiBridge("fake")
        starting = asyncio.create_task(bridge.start())
        await asyncio.sleep(0.05)
        elapsed = await cancel_and_wait(starting)
        return bridge.running, elapsed

    running, elapsed = asyncio.run(run())
    assert not running
    assert elapsed < 0.5  # not the 5 s the connection would have taken
    assert command_names(robots[0]) == []  # never connected, so nothing to close


def test_a_cancelled_stop_still_runs_every_teardown_step(
    monkeypatch: pytest.MonkeyPatch,
):
    unsubscribe_touch = FakeNaoqiRobot.unsubscribe_touch

    def slow_unsubscribe(self: FakeNaoqiRobot) -> None:
        time.sleep(0.2)
        unsubscribe_touch(self)

    async def run() -> tuple[bool, list[str]]:
        monkeypatch.setattr(FakeNaoqiRobot, "unsubscribe_touch", slow_unsubscribe)
        bridge = NaoqiBridge("fake")  # touch is always on
        await bridge.start()
        robot = fake(bridge)
        stopping = asyncio.create_task(bridge.stop())
        await asyncio.sleep(0.05)
        await cancel_and_wait(stopping)
        return bridge.running, command_names(robot)

    running, commands = asyncio.run(run())
    assert not running
    assert commands[-3:] == ["unsubscribe_touch", "unsubscribe_posture", "close"]


# --- The connected state (specs/bridge.md "Construction and lifecycle") --------------


def test_connect_reads_the_robot_and_subscribes_nothing():
    async def run() -> None:
        bridge = NaoqiBridge(
            NaoqiBridgeConfig(
                streams=StreamSettings(
                    audio=AudioStream(enabled=True), joints=JointsStream(enabled=True)
                )
            )
        )
        await bridge.connect()
        try:
            assert bridge.connected and not bridge.running
            robot = fake(bridge)
            # every robot call was a read: only the connection is recorded
            assert command_names(robot) == ["connect"]
            assert bridge.robot_info.model == "nao"
            assert "camera" in bridge.capabilities
            assert bridge.get_dance_behaviors()
            assert await bridge.is_awake() is False
            # nothing streams: a connected bridge reads as a stopped one
            assert bridge.posture.value is None
            assert bridge.joints.value is None
            assert bridge.mic.latest() is None
            with pytest.raises(NotRunningError, match="call start") as caught:
                bridge.audio_input()
            assert not isinstance(caught.value, NotConnectedError)
            with pytest.raises(NotRunningError, match="call start"):
                await bridge.say("hello")
            assert command_names(robot) == ["connect"]
        finally:
            await bridge.disconnect()
        assert not bridge.connected

    asyncio.run(run())


def test_a_disconnected_bridge_raises_not_connected_a_not_running_error():
    bridge = NaoqiBridge("fake")
    for read in (
        lambda: bridge.robot,
        lambda: bridge.robot_info,
        lambda: bridge.capabilities,
    ):
        with pytest.raises(NotConnectedError, match="call connect"):
            read()
    with pytest.raises(NotConnectedError):
        asyncio.run(bridge.is_awake())
    # a verb keeps the message it always had, and is still a NotRunningError
    with pytest.raises(NotRunningError, match="not running; call start") as caught:
        asyncio.run(bridge.say("hello"))
    assert isinstance(caught.value, NotConnectedError)


def test_stop_after_connect_keeps_the_connection_for_the_next_session():
    async def run() -> tuple[FakeNaoqiRobot, list[str], bool]:
        bridge = NaoqiBridge("fake")
        await bridge.connect()
        robot = fake(bridge)
        await bridge.start()
        assert bridge.running
        await bridge.stop()
        assert bridge.connected and not bridge.running
        assert fake(bridge) is robot and robot.connected
        await bridge.start()  # a second session on the same connection
        await bridge.wake_up()
        await bridge.stop()
        commands = command_names(robot)
        await bridge.disconnect()
        return robot, commands, bridge.connected

    robot, commands, connected = asyncio.run(run())
    session = [
        "subscribe_touch",
        "subscribe_posture",
        "subscribe_awareness",
        "unsubscribe_awareness",
        "unsubscribe_touch",
        "unsubscribe_posture",
    ]
    # The second session found the robot at rest: stop() rests it again.
    assert commands == [
        "connect",
        *session,
        *session[:3],
        "wake_up",
        "rest",
        *session[3:],
    ]
    assert not robot.connected and not connected


def test_start_and_stop_alone_still_leave_nothing_behind():
    async def run() -> tuple[FakeNaoqiRobot, bool]:
        bridge = NaoqiBridge("fake")
        await bridge.start()
        robot = fake(bridge)
        await bridge.stop()
        return robot, bridge.connected

    robot, connected = asyncio.run(run())
    assert not connected
    assert not robot.connected
    assert command_names(robot)[-1] == "close"


def test_async_with_ends_disconnected_even_after_an_explicit_connect():
    async def run() -> tuple[FakeNaoqiRobot, bool]:
        bridge = NaoqiBridge("fake")
        await bridge.connect()
        robot = fake(bridge)
        async with bridge:
            assert bridge.running
        return robot, bridge.connected

    robot, connected = asyncio.run(run())
    assert not connected and not robot.connected


def test_connect_twice_or_while_running_is_refused():
    async def run() -> None:
        bridge = NaoqiBridge("fake")
        await bridge.connect()
        with pytest.raises(BridgeError, match="already connected"):
            await bridge.connect()
        await bridge.start()
        with pytest.raises(BridgeError, match="already running"):
            await bridge.connect()
        with pytest.raises(BridgeError, match="already running"):
            await bridge.start()
        await bridge.disconnect()

    asyncio.run(run())


def test_disconnect_from_running_stops_then_closes():
    async def run() -> tuple[FakeNaoqiRobot, bool, bool]:
        bridge = NaoqiBridge("fake")
        await bridge.connect()
        await bridge.start()
        robot = fake(bridge)
        await bridge.disconnect()
        await bridge.disconnect()  # a no-op once disconnected
        await bridge.stop()  # and so is stop()
        return robot, bridge.running, bridge.connected

    robot, running, connected = asyncio.run(run())
    assert not running and not connected
    assert command_names(robot)[-3:] == [
        "unsubscribe_touch",
        "unsubscribe_posture",
        "close",
    ]


def _failing_camera(monkeypatch: pytest.MonkeyPatch) -> NaoqiBridgeConfig:
    def refuse(self: FakeNaoqiRobot, *args: Any) -> None:
        raise RuntimeError("ALVideoDevice refused the subscription")

    monkeypatch.setattr(FakeNaoqiRobot, "subscribe_camera", refuse)
    return NaoqiBridgeConfig(
        streams=StreamSettings(cameras=CameraStreams(top=CameraStream(enabled=True)))
    )


def test_a_failed_start_after_connect_leaves_the_bridge_connected(
    monkeypatch: pytest.MonkeyPatch,
):
    async def run() -> tuple[FakeNaoqiRobot, bool, bool]:
        bridge = NaoqiBridge(_failing_camera(monkeypatch))
        await bridge.connect()
        robot = fake(bridge)
        with pytest.raises(RuntimeError, match="refused the subscription"):
            await bridge.start()
        connected, running = bridge.connected, bridge.running
        await bridge.disconnect()
        return robot, connected, running

    robot, connected, running = asyncio.run(run())
    assert connected and not running
    names = command_names(robot)
    # what start() subscribed was undone before the error came back
    assert names.count("subscribe_touch") == names.count("unsubscribe_touch") == 1
    assert names[-1] == "close"


def test_a_failed_start_that_connected_closes_the_robot(
    monkeypatch: pytest.MonkeyPatch,
):
    robots: list[FakeNaoqiRobot] = []
    real_init = FakeNaoqiRobot.__init__

    def recording_init(self: FakeNaoqiRobot) -> None:
        real_init(self)
        robots.append(self)

    monkeypatch.setattr(FakeNaoqiRobot, "__init__", recording_init)
    bridge = NaoqiBridge(_failing_camera(monkeypatch))
    with pytest.raises(RuntimeError, match="refused the subscription"):
        asyncio.run(bridge.start())
    assert not bridge.connected
    (robot,) = robots
    assert not robot.connected
    assert command_names(robot)[-1] == "close"


def test_a_start_cancelled_after_connect_leaves_the_bridge_connected(
    monkeypatch: pytest.MonkeyPatch,
):
    subscribe_touch = FakeNaoqiRobot.subscribe_touch

    def slow_subscribe(self: FakeNaoqiRobot, callback: Any) -> None:
        time.sleep(0.2)
        subscribe_touch(self, callback)

    async def run() -> tuple[FakeNaoqiRobot, bool, bool, float]:
        monkeypatch.setattr(FakeNaoqiRobot, "subscribe_touch", slow_subscribe)
        bridge = NaoqiBridge("fake")
        await bridge.connect()
        robot = fake(bridge)
        starting = asyncio.create_task(bridge.start())
        await asyncio.sleep(0.05)
        elapsed = await cancel_and_wait(starting)
        connected, running = bridge.connected, bridge.running
        await bridge.disconnect()
        return robot, connected, running, elapsed

    robot, connected, running, elapsed = asyncio.run(run())
    assert connected and not running
    assert elapsed >= 0.1  # the subscription in flight finished first
    names = command_names(robot)
    assert names.count("subscribe_touch") == names.count("unsubscribe_touch") == 1


def test_a_cancelled_disconnect_still_closes_the_robot(
    monkeypatch: pytest.MonkeyPatch,
):
    close = FakeNaoqiRobot.close

    def slow_close(self: FakeNaoqiRobot) -> None:
        time.sleep(0.2)
        close(self)

    async def run() -> tuple[FakeNaoqiRobot, bool]:
        monkeypatch.setattr(FakeNaoqiRobot, "close", slow_close)
        bridge = NaoqiBridge("fake")
        await bridge.connect()
        robot = fake(bridge)
        disconnecting = asyncio.create_task(bridge.disconnect())
        await asyncio.sleep(0.05)
        assert not bridge.connected  # not connected from the moment it begins
        await cancel_and_wait(disconnecting)
        return robot, bridge.connected

    robot, connected = asyncio.run(run())
    assert not connected and not robot.connected


def test_a_stop_during_a_start_waits_for_it_then_stops(
    monkeypatch: pytest.MonkeyPatch,
):
    subscribe_touch = FakeNaoqiRobot.subscribe_touch

    def slow_subscribe(self: FakeNaoqiRobot, callback: Any) -> None:
        time.sleep(0.1)
        subscribe_touch(self, callback)

    async def run() -> tuple[bool, bool]:
        monkeypatch.setattr(FakeNaoqiRobot, "subscribe_touch", slow_subscribe)
        bridge = NaoqiBridge("fake")
        starting = asyncio.create_task(bridge.start())
        await asyncio.sleep(0.05)
        await bridge.stop()  # one lifecycle call at a time
        await starting
        return bridge.running, bridge.connected

    assert asyncio.run(run()) == (False, False)


# --- Capabilities (specs/bridge.md "Capabilities") -----------------------------------


@pytest.mark.parametrize(
    ("missing", "streams", "key"),
    [
        ("audio_in", StreamSettings(audio=AudioStream(enabled=True)), "streams.audio"),
        (
            "camera",
            StreamSettings(cameras=CameraStreams(bottom=CameraStream(enabled=True))),
            "streams.cameras.bottom",
        ),
    ],
)
def test_a_stream_the_robot_cannot_serve_is_refused_at_connect(
    monkeypatch: pytest.MonkeyPatch,
    missing: RobotCapability,
    streams: StreamSettings,
    key: str,
):
    monkeypatch.setattr(
        FakeNaoqiRobot, "CAPABILITIES", FakeNaoqiRobot.CAPABILITIES - {missing}
    )
    robots: list[FakeNaoqiRobot] = []
    real_init = FakeNaoqiRobot.__init__

    def recording_init(self: FakeNaoqiRobot) -> None:
        real_init(self)
        robots.append(self)

    monkeypatch.setattr(FakeNaoqiRobot, "__init__", recording_init)
    bridge = NaoqiBridge(NaoqiBridgeConfig(streams=streams))
    with pytest.raises(NotSupportedError, match=f"disable {key}"):
        asyncio.run(bridge.connect())
    assert not bridge.connected
    (robot,) = robots
    assert command_names(robot) == ["connect", "close"]


def test_perception_and_awareness_the_robot_lacks_are_skipped_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setattr(
        FakeNaoqiRobot,
        "CAPABILITIES",
        FakeNaoqiRobot.CAPABILITIES - {"faces", "people", "awareness"},
    )
    config = NaoqiBridgeConfig(
        perception=PerceptionSettings(
            faces=PerceptionModuleSettings(enabled=True),
            people=PerceptionModuleSettings(enabled=True),
        ),
        state=StateSettings(awareness=AwarenessSettings(enabled=True)),
    )

    async def run() -> list[str]:
        async with NaoqiBridge(config) as bridge:
            assert not bridge.faces.value.active
            assert not bridge.people.value.active
            for verb in (
                lambda: bridge.set_face_detection(True),
                lambda: bridge.set_people_perception(True),
                lambda: bridge.start_awareness(),
            ):
                with pytest.raises(NotSupportedError, match="this robot has no"):
                    await verb()
            await bridge.set_face_detection(False)  # switching off is accepted
            return command_names(fake(bridge))

    with caplog.at_level("WARNING"):
        commands = asyncio.run(run())
    assert commands == ["connect", "subscribe_touch", "subscribe_posture"]
    for key in ("perception.faces", "perception.people", "state.awareness is ignored"):
        assert key in caplog.text


def test_a_capabilities_read_that_fails_refuses_nothing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    def unreadable(self: FakeNaoqiRobot) -> frozenset[RobotCapability]:
        raise RuntimeError("the service directory didn't answer")

    monkeypatch.setattr(FakeNaoqiRobot, "read_capabilities", unreadable)

    async def run() -> frozenset[RobotCapability]:
        async with NaoqiBridge(ALL_STREAMS) as bridge:
            return bridge.capabilities

    with caplog.at_level("WARNING"):
        offered = asyncio.run(run())
    assert offered == CAPABILITIES
    assert "nothing is refused" in caplog.text


# --- Config -------------------------------------------------------------------


def test_construction_from_a_config_a_backend_string_or_nothing():
    assert NaoqiBridge().backend == "fake"
    assert NaoqiBridge("fake").config == NaoqiBridgeConfig()
    from_dict = NaoqiBridge.from_dict({"streams": {"joints": {"enabled": True}}})
    assert from_dict.config.streams.joints.enabled
    assert NaoqiBridge.from_json('{"backend": "fake"}').backend == "fake"


# --- Streams ------------------------------------------------------------------


def test_disabled_streams_are_not_subscribed_and_their_apis_refuse():
    async def run() -> list[str]:
        async with NaoqiBridge("fake") as bridge:
            with pytest.raises(BridgeError, match="joints"):
                _ = bridge.joints
            with pytest.raises(BridgeError, match="audio"):
                bridge.audio_input()
            return [name for name, _ in fake(bridge).commands]

    # Touch and posture have no switch: subscribed with no stream enabled.
    assert asyncio.run(run()) == [
        "connect",
        "subscribe_touch",
        "subscribe_posture",
        "subscribe_awareness",
    ]


def test_a_failing_touch_subscription_is_logged_and_the_bridge_still_starts(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    def refuse(self: FakeNaoqiRobot, callback: Any) -> None:
        raise RuntimeError("no tactile keys on this Naoqi")

    async def run() -> tuple[bool, list[TouchEvent], list[str]]:
        monkeypatch.setattr(FakeNaoqiRobot, "subscribe_touch", refuse)
        received: list[TouchEvent] = []
        async with NaoqiBridge("fake") as bridge:
            bridge.on_touch.subscribe(received.append)
            fake(bridge).touch("FrontTactilTouched", 1.0)  # nothing is listening
            await asyncio.sleep(0.01)
            running = bridge.running
            commands = command_names(fake(bridge))
        return running, received, commands

    running, received, commands = asyncio.run(run())
    assert running and received == []
    assert commands == ["connect", "subscribe_posture", "subscribe_awareness"]
    assert "Touch subscription failed; on_touch will not emit" in caplog.messages


def test_enabled_streams_are_subscribed_at_start_and_released_at_stop():
    async def run() -> list[tuple[str, dict[str, Any]]]:
        async with NaoqiBridge(ALL_STREAMS) as bridge:
            robot = fake(bridge)
        return robot.commands

    commands = asyncio.run(run())
    assert ("subscribe_touch", {}) in commands
    assert ("subscribe_audio", {"channel": "left"}) in commands
    assert commands[-4:] == [
        ("unsubscribe_audio", {}),
        ("unsubscribe_touch", {}),
        ("unsubscribe_posture", {}),
        ("close", {}),
    ]


def test_touch_events_are_emitted_on_the_event_loop():
    async def run() -> list[tuple[TouchEvent, bool]]:
        received: list[tuple[TouchEvent, bool]] = []
        async with NaoqiBridge(ALL_STREAMS) as bridge:
            loop = asyncio.get_running_loop()

            def on_touch(event: TouchEvent) -> None:
                received.append((event, asyncio.get_running_loop() is loop))

            bridge.on_touch.subscribe(on_touch)
            fake(bridge).touch("FrontTactilTouched", 1.0)
            fake(bridge).touch("FrontTactilTouched", 0.0)
            await wait_until(lambda: len(received) == 2)
        return received

    assert asyncio.run(run()) == [
        (TouchEvent("FrontTactilTouched", True), True),
        (TouchEvent("FrontTactilTouched", False), True),
    ]


# --- Posture (specs/bridge.md "Posture") ---------------------------------------


def settled(state: PostureState | None) -> tuple[str, str, bool, str | None] | None:
    if state is None:
        return None
    return (state.posture, state.family, state.moving, state.moving_to)


async def follow_posture(bridge: NaoqiBridge, into: list[PostureState | None]) -> None:
    async for state in bridge.posture.changes():
        into.append(state)  # noqa: PERF401  (cancelled: keep what came before)


def test_the_posture_is_read_at_start_and_reset_at_stop():
    async def run() -> list[Any]:
        bridge = NaoqiBridge("fake")
        seen = [settled(bridge.posture.value)]
        await bridge.start()
        seen.append(settled(bridge.posture.value))
        await bridge.stop()
        seen.append(settled(bridge.posture.value))
        return seen

    # a fake starts at rest, crouched
    assert asyncio.run(run()) == [None, ("Crouch", "Standing", False, None), None]


def test_each_posture_verb_shows_its_target_while_it_moves_and_returns_settled():
    async def run() -> list[tuple[Any, Any]]:
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            fake(bridge).posture_duration_s = 0.1
            seen: list[tuple[Any, Any]] = []
            for verb, target in [(bridge.stand_up, "Stand"), (bridge.sit_down, "Sit")]:
                moving = asyncio.create_task(verb())
                during = await asyncio.wait_for(
                    bridge.posture.wait_for(lambda s: s is not None and s.moving),
                    1.0,
                )
                await moving
                seen.append((settled(during), settled(bridge.posture.value)))
            return seen

    assert asyncio.run(run()) == [
        (("Crouch", "Standing", True, "Stand"), ("Stand", "Standing", False, None)),
        (("Stand", "Standing", True, "Sit"), ("Sit", "Sitting", False, None)),
    ]


def test_rest_is_a_move_with_no_target_ending_where_naoqi_settles():
    async def run() -> tuple[Any, Any]:
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            await bridge.stand_up()
            resting = asyncio.create_task(bridge.rest())
            await asyncio.sleep(0)  # the verb runs up to handing the move to Naoqi
            during = settled(bridge.posture.value)
            await resting
            return during, settled(bridge.posture.value)

    # Where a rest ends is Naoqi's to say: the fake crouches from Stand.
    assert asyncio.run(run()) == (
        ("Stand", "Standing", True, None),
        ("Crouch", "Standing", False, None),
    )


def test_a_cancelled_move_clears_its_target_once_the_robot_stopped():
    async def run() -> tuple[Any, Any]:
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            robot = fake(bridge)
            robot.posture_duration_s = 5.0
            standing = asyncio.create_task(bridge.stand_up())
            await wait_until(lambda: robot.moving_posture)
            during = settled(bridge.posture.value)
            await cancel_and_wait(standing)
            after = await asyncio.wait_for(
                bridge.posture.wait_for(lambda s: s is not None and not s.moving),
                1.0,
            )
            return during, settled(after)

    # Stopped part way: the fake never got there, and says it's still crouched.
    assert asyncio.run(run()) == (
        ("Crouch", "Standing", True, "Stand"),
        ("Crouch", "Standing", False, None),
    )


def test_naoqis_posture_events_reach_the_observable_on_the_loop_once_per_change():
    async def run() -> list[Any]:
        async with NaoqiBridge("fake") as bridge:
            published: list[PostureState | None] = []
            follower = asyncio.create_task(follow_posture(bridge, published))
            await asyncio.sleep(0.01)
            robot = fake(bridge)
            # A fall, as Naoqi reports it from its own thread.
            reporter = threading.Thread(
                target=lambda: (
                    robot.posture_event("PostureFamilyChanged", "LyingBack"),
                    robot.posture_event("PostureChanged", "LyingBack"),
                    robot.posture_event("PostureChanged", "LyingBack"),  # no change
                )
            )
            reporter.start()
            reporter.join()
            await wait_until(
                lambda: (
                    settled(bridge.posture.value)
                    == ("LyingBack", "LyingBack", False, None)
                )
            )
            await asyncio.sleep(0.05)
            follower.cancel()
            return [settled(s) for s in published]

    # latest wins: the follower may see the family change, then the posture's
    seen = asyncio.run(run())
    assert seen[-1] == ("LyingBack", "LyingBack", False, None)
    assert seen.count(("LyingBack", "LyingBack", False, None)) == 1


def test_only_the_newest_move_clears_the_target():
    async def run() -> tuple[Any, Any]:
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            robot = fake(bridge)
            robot.posture_duration_s = 0.3
            standing = asyncio.create_task(bridge.stand_up())
            await wait_until(lambda: robot.moving_posture)
            await asyncio.sleep(0.1)
            sitting = asyncio.create_task(bridge.sit_down())
            await standing  # the first move's end
            after_first = settled(bridge.posture.value)
            await sitting
            return after_first, settled(bridge.posture.value)

    after_first, after_both = asyncio.run(run())
    assert after_first is not None and after_first[2:] == (True, "Sit")  # on its way
    assert after_both == ("Sit", "Sitting", False, None)


def test_a_posture_that_cannot_be_read_at_start_stays_none(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    def refuse(self: FakeNaoqiRobot) -> tuple[str, str]:
        raise RuntimeError("no ALRobotPosture on this Naoqi")

    async def run() -> tuple[bool, Any]:
        monkeypatch.setattr(FakeNaoqiRobot, "get_posture", refuse)
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            await bridge.stand_up()  # the verbs work all the same
            return bridge.running, bridge.posture.value

    assert asyncio.run(run()) == (True, None)
    assert "Posture read or subscription failed; posture stays None" in caplog.messages


def test_joints_are_published_while_running_and_reset_at_stop():
    async def run() -> tuple[
        JointsState | None, JointsState | None, JointsState | None
    ]:
        bridge = NaoqiBridge(ALL_STREAMS)
        before = bridge.joints.value
        await bridge.start()
        sample = await asyncio.wait_for(
            bridge.joints.wait_for(lambda s: s is not None), 1.0
        )
        await bridge.stop()
        return before, sample, bridge.joints.value

    before, sample, after = asyncio.run(run())
    assert before is None and after is None
    assert sample is not None
    # a fake starts at rest, crouched
    assert (sample.names, sample.angles) == (JOINT_NAMES, POSTURE_ANGLES["Crouch"])


def test_joints_follow_the_posture_verbs():
    crouch, stand, sit = (POSTURE_ANGLES[p] for p in ("Crouch", "Stand", "Sit"))

    async def run() -> None:
        async with NaoqiBridge(ALL_STREAMS) as bridge:
            steps = [
                (bridge.wake_up, crouch),  # waking keeps the rest posture
                (bridge.stand_up, stand),
                (bridge.sit_down, sit),
                (bridge.rest, crouch),
            ]
            for verb, expected in steps:
                await verb()
                await asyncio.wait_for(
                    bridge.joints.wait_for(
                        lambda s, e=expected: s is not None and s.angles == e
                    ),
                    1.0,
                )

    asyncio.run(run())  # a pose that never shows up times out


def test_audio_input_streams_the_robot_microphone_to_several_subscribers():
    async def run() -> tuple[int, int, bool, bool]:
        async with NaoqiBridge(ALL_STREAMS) as bridge:
            fake(bridge).audio_chunk_s = 0.01

            async def count(n: int) -> int:
                got = 0
                async for chunk in bridge.audio_input():
                    # silence, int16 mono (the first chunks may predate the 10 ms pace)
                    assert chunk and chunk == bytes(len(chunk))
                    got += 1
                    if got == n:
                        break
                return got

            first, second = await asyncio.wait_for(
                asyncio.gather(count(5), count(5)), 2.0
            )
            live = bridge.mic.latest() is not None
        with pytest.raises(NotRunningError, match="not running"):
            bridge.audio_input()
        return first, second, live, bridge.mic.latest() is None

    assert asyncio.run(run()) == (5, 5, True, True)


# --- Exclusive behaviors (specs/bridge.md "Exclusive behaviors") --------------

APPS_ALONE = NaoqiBridgeConfig(exclusive=ExclusiveSettings(kinds=("app",)))


async def playing(
    bridge: NaoqiBridge, start: Coroutine[Any, Any, None]
) -> asyncio.Task[None]:
    """Start a long catalog verb and return its task once the robot plays it."""
    robot = fake(bridge)
    robot.behavior_duration_s = 5.0
    before = len(robot.running_behaviors)
    task = asyncio.create_task(start)
    await wait_until(lambda: len(robot.running_behaviors) > before)
    return task


def test_with_nothing_exclusive_speech_and_a_dance_run_together():
    async def run() -> list[str]:
        async with NaoqiBridge("fake") as bridge:
            await bridge.wake_up()
            dancing = await playing(bridge, bridge.dance("eagle-dance"))
            await bridge.say("I dance and talk")
            await bridge.stop_dance("eagle-dance")
            await dancing
            return command_names(fake(bridge))

    assert "say" in asyncio.run(run())


def test_an_exclusive_app_refuses_every_verb_that_speaks_or_moves():
    async def run() -> tuple[list[str], list[str]]:
        async with NaoqiBridge(APPS_ALONE) as bridge:
            await bridge.wake_up()
            app = await playing(bridge, bridge.run_app("follow-me"))
            sent = len(fake(bridge).commands)
            refused: list[str] = []
            attempts: dict[str, Callable[[], Coroutine[Any, Any, None]]] = {
                "say": lambda: bridge.say("hello"),
                "stand_up": bridge.stand_up,
                "rest": bridge.rest,
                "wake_up": bridge.wake_up,
                "change_eyes_color": lambda: bridge.change_eyes_color("red"),
                "start_awareness": bridge.start_awareness,
                "set_breathing_enabled": lambda: bridge.set_breathing_enabled(
                    True, "Body"
                ),
                "dance": lambda: bridge.dance("eagle-dance"),
                "expressive_reaction": lambda: bridge.expressive_reaction("Happy"),
                "run_behavior": lambda: bridge.run_behavior("animations/UpLArm"),
            }
            for verb, attempt in attempts.items():
                with pytest.raises(BusyError, match="app 'follow-me' is playing"):
                    await attempt()
                refused.append(verb)
            unsent = command_names(fake(bridge))[sent:]
            await bridge.stop_app("follow-me")
            await app
            return refused, unsent

    refused, unsent = asyncio.run(run())
    assert len(refused) == 10
    assert unsent == []  # nothing reached the robot


def test_the_stop_verbs_and_the_settings_still_work_while_an_exclusive_app_plays():
    async def run() -> list[str]:
        async with NaoqiBridge(APPS_ALONE) as bridge:
            await bridge.wake_up()
            app = await playing(bridge, bridge.run_app("follow-me"))
            await bridge.set_tts_language("French")
            await bridge.set_people_perception(True)
            await bridge.set_breathing_enabled(False, "Body")
            await bridge.stop_awareness()
            await bridge.stop_say()
            await bridge.stop_app("follow-me")
            await app
            return list(bridge.current_apps)

    assert asyncio.run(run()) == []


def test_once_the_exclusive_app_has_stopped_the_robot_does_everything_again():
    async def run() -> list[str]:
        async with NaoqiBridge(APPS_ALONE) as bridge:
            await bridge.wake_up()
            app = await playing(bridge, bridge.run_app("follow-me"))
            app.cancel()  # cancelling the verb that started it stops it
            with pytest.raises(asyncio.CancelledError):
                await app
            await bridge.say("I'm back")
            await bridge.change_eyes_color("blue")
            return command_names(fake(bridge))[-2:]

    assert asyncio.run(run()) == ["say", "fade_eyes"]


def test_an_exclusive_app_is_refused_while_the_robot_speaks():
    async def run() -> list[str]:
        async with NaoqiBridge(APPS_ALONE) as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.speech_duration_s = 5.0
            speaking = asyncio.create_task(bridge.say("let me tell you"))
            await wait_until(lambda: "say" in command_names(robot))
            with pytest.raises(
                BusyError, match="runs alone, and the robot is speaking"
            ):
                await bridge.run_app("follow-me")
            await bridge.stop_say()
            await speaking
            return robot.running_behaviors

    assert asyncio.run(run()) == []


def test_an_exclusive_app_is_refused_while_the_robot_changes_posture():
    async def run() -> None:
        async with NaoqiBridge(APPS_ALONE) as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.posture_duration_s = 5.0
            standing = asyncio.create_task(bridge.stand_up())
            await wait_until(lambda: "go_to_posture" in command_names(robot))
            with pytest.raises(BusyError, match="the robot is changing posture"):
                await bridge.run_app("follow-me")
            standing.cancel()
            with pytest.raises(asyncio.CancelledError):
                await standing

    asyncio.run(run())


def test_an_exclusive_app_is_refused_while_a_dance_plays():
    async def run() -> None:
        async with NaoqiBridge(APPS_ALONE) as bridge:
            await bridge.wake_up()
            dancing = await playing(bridge, bridge.dance("eagle-dance"))
            with pytest.raises(BusyError, match="dance 'eagle-dance' is playing"):
                await bridge.run_app("follow-me")
            await bridge.stop_dance("eagle-dance")
            await dancing

    asyncio.run(run())


def test_a_behavior_named_makes_only_that_dance_exclusive():
    config = NaoqiBridgeConfig(exclusive=ExclusiveSettings(behaviors=("eagle-dance",)))

    async def run() -> None:
        async with NaoqiBridge(config) as bridge:
            await bridge.wake_up()
            other = await playing(bridge, bridge.dance("gangnam-style"))
            await bridge.say("this one lets me talk")
            await bridge.stop_dance("gangnam-style")
            await other
            alone = await playing(bridge, bridge.dance("eagle-dance"))
            with pytest.raises(BusyError, match="dance 'eagle-dance' is playing"):
                await bridge.say("not over this one")
            await bridge.stop_dance("eagle-dance")
            await alone

    asyncio.run(run())


def test_a_package_named_covers_its_behaviors_whatever_verb_runs_them():
    config = NaoqiBridgeConfig(
        exclusive=ExclusiveSettings(behaviors=("dialog_move_arms",))
    )

    async def run() -> None:
        async with NaoqiBridge(config) as bridge:
            await bridge.wake_up()
            raised = await playing(bridge, bridge.body_action("UpLArm"))
            with pytest.raises(BusyError, match="body action 'UpLArm' is playing"):
                await bridge.say("hello")
            await bridge.stop_body_action("UpLArm")
            await raised
            # Outside the catalog, by its Naoqi name: alone all the same.
            raw = await playing(
                bridge, bridge.run_behavior("dialog_move_arms/animations/UpRArm")
            )
            with pytest.raises(
                BusyError,
                match="behavior 'dialog_move_arms/animations/UpRArm' is playing",
            ):
                await bridge.change_eyes_color("red")
            await bridge.stop_behavior("dialog_move_arms/animations/UpRArm")
            await raw
            # And it starts alone: refused over speech.
            fake(bridge).speech_duration_s = 5.0
            speaking = asyncio.create_task(bridge.say("let me finish"))
            await wait_until(lambda: "say" in command_names(fake(bridge))[-1:])
            with pytest.raises(
                BusyError, match="runs alone, and the robot is speaking"
            ):
                await bridge.run_behavior("dialog_move_arms/animations/UpLArm")
            await bridge.stop_say()
            await speaking

    asyncio.run(run())


def test_is_exclusive_says_which_catalog_items_play_alone():
    config = NaoqiBridgeConfig(
        exclusive=ExclusiveSettings(
            kinds=("app",),
            behaviors=(
                "eagle-dance",
                "dialog_move_arms",
                "animations/Stand/Emotions/Positive/Proud_1",
                "animations/Stand/Emotions/Positive/Happy_1",
            ),
        )
    )

    async def run() -> dict[str, bool]:
        async with NaoqiBridge(config) as bridge:
            return {
                "app": bridge.is_exclusive("app", "follow-me"),
                "named dance": bridge.is_exclusive("dance", "eagle-dance"),
                "other dance": bridge.is_exclusive("dance", "gangnam-style"),
                "by package": bridge.is_exclusive("body_action", "UpLArm"),
                # Proud has one animation, named; Happy has three, one named.
                "every reaction named": bridge.is_exclusive("reaction", "Proud"),
                "some reactions named": bridge.is_exclusive("reaction", "Happy"),
                "unknown": bridge.is_exclusive("dance", "macarena"),
            }

    assert asyncio.run(run()) == {
        "app": True,
        "named dance": True,
        "other dance": False,
        "by package": True,
        "every reaction named": True,
        "some reactions named": False,
        "unknown": False,
    }


def test_two_exclusive_apps_started_at_once_only_one_plays():
    async def run() -> tuple[int, list[str]]:
        async with NaoqiBridge(APPS_ALONE) as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.behavior_duration_s = 5.0
            first = asyncio.create_task(bridge.run_app("follow-me"))
            second = asyncio.create_task(bridge.run_app("presentation"))
            await wait_until(lambda: bool(robot.running_behaviors))
            await asyncio.sleep(0.05)
            refused = [
                t
                for t in (first, second)
                if t.done() and isinstance(t.exception(), BusyError)
            ]
            playing_now = list(bridge.current_apps)
            for app in playing_now:
                await bridge.stop_app(app)
            await asyncio.gather(first, second, return_exceptions=True)
            return len(refused), playing_now

    refused, playing_now = asyncio.run(run())
    assert refused == 1
    assert len(playing_now) == 1


def test_an_exclusive_name_not_installed_is_logged_at_start(
    caplog: pytest.LogCaptureFixture,
):
    config = NaoqiBridgeConfig(
        exclusive=ExclusiveSettings(
            behaviors=(
                "follow-me",
                "dialog_move_arms",
                "dialog_move_arms/Up",
                "karaoke",
            )
        )
    )

    async def run() -> None:
        async with NaoqiBridge(config):
            pass

    with caplog.at_level("WARNING", logger="naoqi_bridge.bridge"):
        asyncio.run(run())
    assert (
        "exclusive.behaviors: not installed on this robot, ignored: "
        "dialog_move_arms/Up, karaoke"
    ) in caplog.text
