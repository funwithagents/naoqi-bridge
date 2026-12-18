"""The robot's state (specs/state.md): the config's ``state`` block applied at start,
the state put back after the bridge's behaviors and at stop, and the verbs, on the fake
robot acting as NAOqi."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from naoqi_bridge import (
    AbilitySettings,
    AwarenessRead,
    AwarenessSettings,
    BusyError,
    CommandFailedError,
    ExclusiveSettings,
    LedSettings,
    MotorsOffError,
    NaoqiBridge,
    NaoqiBridgeConfig,
    NotRunningError,
    NotSupportedError,
    StateChange,
    StateSettings,
)
from naoqi_bridge.fake_robot import PEPPER, FakeNaoqiRobot

DANCE = "eagle-dance"
OTHER_DANCE = "gangnam-style"


def fake(bridge: NaoqiBridge) -> FakeNaoqiRobot:
    robot = bridge.robot
    assert isinstance(robot, FakeNaoqiRobot)
    return robot


def names(robot: FakeNaoqiRobot, since: int = 0) -> list[str]:
    return [name for name, _ in robot.commands[since:]]


async def wait_until(condition: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


def state(**fields: Any) -> NaoqiBridgeConfig:
    return NaoqiBridgeConfig(state=StateSettings(**fields))


# --- At start() ---------------------------------------------------------------


def test_the_default_config_sets_nothing_on_the_robot():
    async def run() -> list[str]:
        async with NaoqiBridge("fake") as bridge:
            return names(fake(bridge))

    setters = {
        "set_autonomous_life",
        "wake_up",
        "rest",
        "go_to_posture",
        "set_breathing",
        "set_ability",
        "start_awareness",
        "stop_awareness",
        "set_awareness_modes",
        "fade_eyes",
        "set_language",
        "set_volume",
    }
    assert not setters & set(asyncio.run(run()))


def test_start_applies_every_field_in_the_order_of_a_change():
    config = state(
        awake=True,
        posture="Stand",
        breathing={"Body": True, "Arms": False},
        awareness=AwarenessSettings(
            enabled=True, engagement_mode="SemiEngaged", tracking_mode="BodyRotation"
        ),
        abilities=AbilitySettings(blinking=True, speaking_movement=True),
        leds=LedSettings(eyes="blue"),
        language="French",
        volume=70,
        restore_at_stop=False,
    )

    async def run() -> tuple[FakeNaoqiRobot, Any, list[str]]:
        async with NaoqiBridge(config) as bridge:
            robot = fake(bridge)
            read = await bridge.read_state()
            return robot, read, names(robot)

    robot, read, commands = asyncio.run(run())
    applied = [
        name
        for name in commands
        if name
        in {
            "set_autonomous_life",
            "wake_up",
            "go_to_posture",
            "set_breathing",
            "set_ability",
            "start_awareness",
            "fade_eyes",
            "set_language",
            "set_volume",
        }
    ]
    # Autonomous Life found disabled: left alone. Breathing per leaf, the arms off.
    assert applied == [
        "wake_up",
        "go_to_posture",
        "set_breathing",
        "set_breathing",
        "set_ability",
        "set_ability",
        "start_awareness",
        "fade_eyes",
        "set_language",
        "set_volume",
    ]
    assert robot.breathing == {"Head": True, "LArm": False, "RArm": False, "Legs": True}
    assert read.autonomous_life == "disabled"
    assert read.awake is True
    assert (read.posture, read.posture_family) == ("Stand", "Standing")
    assert read.awareness == AwarenessRead(True, "SemiEngaged", "BodyRotation")
    assert read.abilities == {
        "blinking": True,
        "background_movement": False,
        "listening_movement": False,
        "speaking_movement": True,
    }
    assert read.leds == {"eyes": "blue"}
    assert (read.language, read.volume) == ("French", 70)


def test_awake_comes_before_the_posture():
    async def run() -> list[str]:
        async with NaoqiBridge(state(awake=True, posture="Stand")) as bridge:
            return names(fake(bridge))

    commands = asyncio.run(run())
    assert commands.index("wake_up") < commands.index("go_to_posture")


def test_start_skips_and_logs_what_this_robot_cannot_take(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    # A Pepper with NAOqi 2.1's abilities: no Sit, no blinking; and a volume NAOqi
    # refuses. The rest is still applied.
    monkeypatch.setattr(FakeNaoqiRobot, "ROBOT", PEPPER)
    monkeypatch.setattr(
        FakeNaoqiRobot,
        "ABILITIES",
        frozenset({"background_movement", "listening_movement"}),
    )

    def refuse(self: FakeNaoqiRobot, volume: int) -> None:
        raise RuntimeError("ALAudioDevice refused")

    monkeypatch.setattr(FakeNaoqiRobot, "set_volume", refuse)
    config = state(
        awake=True,
        posture="Sit",
        abilities=AbilitySettings(blinking=True, background_movement=True),
        volume=30,
        language="French",
        restore_at_stop=False,
    )

    async def run() -> FakeNaoqiRobot:
        async with NaoqiBridge(config) as bridge:
            return fake(bridge)

    with caplog.at_level(logging.WARNING):
        robot = asyncio.run(run())
    assert robot.awake and robot.posture == "Crouch"  # woken, never moved to Sit
    assert robot.abilities == {"background_movement": True, "listening_movement": False}
    assert robot.language == "French"
    assert any("posture Sit skipped" in m for m in caplog.messages)
    assert any("blinking ability failed" in m for m in caplog.messages)
    assert any("setting volume failed" in m for m in caplog.messages)


def test_a_posture_with_the_motors_left_off_is_skipped(
    caplog: pytest.LogCaptureFixture,
):
    async def run() -> list[str]:
        async with NaoqiBridge(state(posture="Stand")) as bridge:
            return names(fake(bridge))

    with caplog.at_level(logging.INFO):
        commands = asyncio.run(run())
    assert "go_to_posture" not in commands
    assert any("the motors are off" in m for m in caplog.messages)


# --- Restoring after behaviors --------------------------------------------------


def disturb(robot: FakeNaoqiRobot) -> None:
    """What a Choregraphe behavior does to the robot's state, behind the bridge."""
    robot.breathing = dict.fromkeys(robot.breathing, True)
    robot.awareness = AwarenessRead(False, "FullyEngaged", "WholeBody")
    robot.abilities["blinking"] = False
    robot.language = "Japanese"
    robot.volume = 10
    robot.awake = False
    robot.posture = "Crouch"


async def ready(bridge: NaoqiBridge) -> FakeNaoqiRobot:
    """A session set up by hand: standing, awareness on, the eyes set."""
    robot = fake(bridge)
    await bridge.wake_up()
    await bridge.stand_up()
    await bridge.start_awareness(engagement_mode="SemiEngaged")
    await bridge.set_autonomous_ability("blinking", True)
    await bridge.change_eyes_color("green")
    return robot


def assert_ready(robot: FakeNaoqiRobot) -> None:
    assert robot.awake and robot.posture == "Stand"
    assert robot.breathing == dict.fromkeys(robot.breathing, False)
    assert robot.awareness == AwarenessRead(True, "SemiEngaged", "Head")
    assert robot.abilities["blinking"] is True
    assert (robot.language, robot.volume) == ("English", 50)


@pytest.mark.parametrize("ending", ["ends", "cancelled", "fails"])
def test_a_behavior_s_changes_are_put_back_once_it_ends(
    ending: str, monkeypatch: pytest.MonkeyPatch
):
    if ending == "fails":
        run_behavior = FakeNaoqiRobot.run_behavior

        def failing(self: FakeNaoqiRobot, name: str) -> None:
            run_behavior(self, name)
            raise RuntimeError(f"{name} fell over")

        monkeypatch.setattr(FakeNaoqiRobot, "run_behavior", failing)

    async def run() -> tuple[FakeNaoqiRobot, list[str]]:
        async with NaoqiBridge(state(restore_at_stop=False)) as bridge:
            robot = await ready(bridge)
            robot.behavior_duration_s = 5.0
            dance = asyncio.ensure_future(bridge.dance(DANCE))
            await wait_until(lambda: robot.running_behaviors == [DANCE])
            disturb(robot)
            since = len(robot.commands)
            if ending == "cancelled":
                dance.cancel()
            else:
                robot.stop_behavior(DANCE)  # as if it ended on its own
            await asyncio.gather(dance, return_exceptions=True)
            # Back once the verb returns: nothing else to wait for.
            assert_ready(robot)
            return robot, names(robot, since)

    _, restored = asyncio.run(run())
    assert "wake_up" in restored and "go_to_posture" in restored
    assert "fade_eyes" in restored  # the eyes the bridge set, re-applied


def test_a_cancel_during_the_restore_does_not_interrupt_it(
    monkeypatch: pytest.MonkeyPatch,
):
    restoring = threading.Event()
    set_volume = FakeNaoqiRobot.set_volume

    def slow(self: FakeNaoqiRobot, volume: int) -> None:
        restoring.set()
        time.sleep(0.3)
        set_volume(self, volume)

    monkeypatch.setattr(FakeNaoqiRobot, "set_volume", slow)

    async def run() -> tuple[bool, int]:
        async with NaoqiBridge(state(restore_at_stop=False)) as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.behavior_duration_s = 5.0
            dance = asyncio.ensure_future(bridge.dance(DANCE))
            await wait_until(lambda: robot.running_behaviors == [DANCE])
            robot.volume = 10
            robot.stop_behavior(DANCE)
            await wait_until(restoring.is_set)
            dance.cancel()
            try:
                await dance
            except asyncio.CancelledError:
                cancelled = True
            else:
                cancelled = False
            return cancelled, robot.volume

    assert asyncio.run(run()) == (True, 50)


def test_the_posture_is_compared_by_family_and_crouch_by_name():
    async def run() -> list[str]:
        async with NaoqiBridge(state(restore_at_stop=False)) as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            await bridge.sit_down()
            robot.behavior_duration_s = 5.0
            moves: list[str] = []
            for left_in in ("SitRelax", "Crouch"):
                dance = asyncio.ensure_future(bridge.dance(DANCE))
                await wait_until(lambda: robot.running_behaviors == [DANCE])
                robot.posture = left_in
                since = len(robot.commands)
                robot.stop_behavior(DANCE)
                await dance
                moves += [
                    args["posture"]
                    for name, args in robot.commands[since:]
                    if name == "go_to_posture"
                ]
            return moves

    # SitRelax is Sit's family: left alone. Crouch, "Standing" on NAOqi 2.1, is put back
    # to where the second dance started from, SitRelax.
    assert asyncio.run(run()) == ["SitRelax"]


def test_overlapping_behaviors_restore_once_after_the_last():
    async def run() -> tuple[int, int, list[str]]:
        async with NaoqiBridge(state(restore_at_stop=False)) as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.behavior_duration_s = 5.0
            first = asyncio.ensure_future(bridge.dance(DANCE))
            await wait_until(lambda: DANCE in robot.running_behaviors)
            robot.volume = 20  # the first dance's change
            second = asyncio.ensure_future(bridge.dance(OTHER_DANCE))
            await wait_until(lambda: OTHER_DANCE in robot.running_behaviors)
            robot.volume = 10
            since = len(robot.commands)
            robot.stop_behavior(DANCE)
            await first
            after_first = robot.volume
            robot.stop_behavior(OTHER_DANCE)
            await second
            return after_first, robot.volume, names(robot, since)

    after_first, after_both, commands = asyncio.run(run())
    assert after_first == 10  # the second still plays: nothing put back yet
    assert after_both == 50  # the state from before the first
    assert commands.count("set_volume") == 1


def test_the_bridge_s_own_verbs_during_a_behavior_are_kept():
    async def run() -> FakeNaoqiRobot:
        async with NaoqiBridge(state(restore_at_stop=False)) as bridge:
            robot = await ready(bridge)
            robot.behavior_duration_s = 5.0
            dance = asyncio.ensure_future(bridge.dance(DANCE))
            await wait_until(lambda: robot.running_behaviors == [DANCE])
            await bridge.set_volume(80)
            await bridge.stop_awareness()
            await bridge.set_tts_language("French")
            await bridge.set_breathing_enabled(True, "Arms")
            await bridge.change_eyes_color("red")
            disturb(robot)  # the behavior changes them all again
            robot.stop_behavior(DANCE)
            await dance
            return robot

    robot = asyncio.run(run())
    assert robot.volume == 80
    assert not robot.awareness.running
    assert robot.language == "French"
    assert robot.breathing == {"Head": False, "LArm": True, "RArm": True, "Legs": False}
    fades = [args["color"] for name, args in robot.commands if name == "fade_eyes"]
    assert fades == ["green", "red", "red"]  # set twice, then put back after the dance


def test_a_verb_in_flight_when_the_last_behavior_ends_is_kept(
    monkeypatch: pytest.MonkeyPatch,
):
    # The robot has taken the volume, but the call hasn't returned yet when the
    # behavior ends: the restore waits for the verb, whose change it then keeps.
    returned = threading.Event()
    set_volume = FakeNaoqiRobot.set_volume

    def slow(self: FakeNaoqiRobot, volume: int) -> None:
        set_volume(self, volume)
        returned.wait(2.0)

    monkeypatch.setattr(FakeNaoqiRobot, "set_volume", slow)

    async def run() -> FakeNaoqiRobot:
        async with NaoqiBridge(state(restore_at_stop=False)) as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.behavior_duration_s = 5.0
            dance = asyncio.ensure_future(bridge.dance(DANCE))
            await wait_until(lambda: robot.running_behaviors == [DANCE])
            volume = asyncio.ensure_future(bridge.set_volume(80))
            await wait_until(lambda: robot.volume == 80)
            robot.stop_behavior(DANCE)
            await asyncio.sleep(0.1)  # the restore begins while the verb runs
            returned.set()
            await asyncio.gather(dance, volume)
            return robot

    assert asyncio.run(run()).volume == 80


def test_a_behavior_of_a_stopped_session_leaves_the_next_one_s_restore_alone():
    # stop() leaves a behavior in flight playing; its verb ending in the next
    # session doesn't touch that session's count of behaviors.
    async def run() -> FakeNaoqiRobot:
        bridge = NaoqiBridge(state(restore_at_stop=False))
        await bridge.connect()
        robot = fake(bridge)
        await bridge.start()
        await bridge.wake_up()
        robot.behavior_duration_s = 0.3
        old = asyncio.ensure_future(bridge.dance(DANCE))
        await wait_until(lambda: robot.running_behaviors == [DANCE])
        await bridge.stop()
        await bridge.start()
        await asyncio.gather(old, return_exceptions=True)
        robot.behavior_duration_s = 5.0
        dance = asyncio.ensure_future(bridge.dance(DANCE))
        await wait_until(lambda: robot.running_behaviors == [DANCE])
        robot.volume = 11  # the behavior changes it
        robot.stop_behavior(DANCE)
        await dance
        await bridge.disconnect()
        return robot

    assert asyncio.run(run()).volume == 50


def test_a_behavior_whose_read_outlives_the_session_restores_nothing(
    monkeypatch: pytest.MonkeyPatch,
):
    # The state read before a behavior is still in its thread when stop() runs:
    # nothing is applied to the robot once the session is down.
    block = threading.Event()
    release = threading.Event()
    read_state = FakeNaoqiRobot.read_state

    def slow(self: FakeNaoqiRobot) -> Any:
        read = read_state(self)  # the robot awake, before stop() rests it
        if block.is_set():
            block.clear()
            release.wait(2.0)
        return read

    monkeypatch.setattr(FakeNaoqiRobot, "read_state", slow)

    async def run() -> list[str]:
        bridge = NaoqiBridge(state(awake=True))
        await bridge.connect()
        robot = fake(bridge)
        await bridge.start()
        block.set()
        dance = asyncio.ensure_future(bridge.dance(DANCE))
        await wait_until(lambda: not block.is_set())  # the read is in its thread
        await bridge.stop()
        since = len(robot.commands)
        release.set()
        with pytest.raises(NotRunningError):
            await dance
        commands = names(robot, since)
        await bridge.disconnect()
        return commands

    assert asyncio.run(run()) == []


def test_a_breathing_chain_the_state_does_not_read_is_not_restored():
    async def run() -> list[str]:
        async with NaoqiBridge(state(restore_at_stop=False)) as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.behavior_duration_s = 5.0
            dance = asyncio.ensure_future(bridge.dance(DANCE))
            await wait_until(lambda: robot.running_behaviors == [DANCE])
            await bridge.set_breathing_enabled(True, "Leg")  # a Pepper's
            since = len(robot.commands)
            robot.stop_behavior(DANCE)
            await dance
            return [
                args["chain_name"]
                for name, args in robot.commands[since:]
                if name == "set_breathing"
            ]

    assert asyncio.run(run()) == []


def test_a_robot_without_awareness_has_autonomous_life_disabled_and_given_back(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        FakeNaoqiRobot,
        "CAPABILITIES",
        FakeNaoqiRobot.CAPABILITIES - {"awareness"},
    )

    async def run() -> tuple[FakeNaoqiRobot, str | None, bool]:
        bridge = NaoqiBridge("fake")
        await bridge.connect()
        robot = fake(bridge)
        robot.set_autonomous_life("interactive")
        await bridge.start()
        during = robot.autonomous_life
        await bridge.stop()
        await bridge.disconnect()
        return robot, during, bridge.connected

    robot, during, connected = asyncio.run(run())
    assert during == "disabled"
    assert robot.autonomous_life == "interactive"  # given back at stop
    assert names(robot)[-3:] == ["unsubscribe_touch", "unsubscribe_posture", "close"]
    assert not connected and not robot.connected


def test_a_verb_sent_during_a_restore_waits_for_it(monkeypatch: pytest.MonkeyPatch):
    restoring = threading.Event()
    set_volume = FakeNaoqiRobot.set_volume

    def slow(self: FakeNaoqiRobot, volume: int) -> None:
        restoring.set()
        time.sleep(0.3)
        set_volume(self, volume)

    monkeypatch.setattr(FakeNaoqiRobot, "set_volume", slow)

    async def run() -> list[str]:
        async with NaoqiBridge(state(restore_at_stop=False)) as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.behavior_duration_s = 5.0
            dance = asyncio.ensure_future(bridge.dance(DANCE))
            await wait_until(lambda: robot.running_behaviors == [DANCE])
            robot.volume = 10
            robot.stop_behavior(DANCE)
            await wait_until(restoring.is_set)
            await bridge.say("hello")  # sent by another caller, mid-restore
            await dance
            return names(robot)

    commands = asyncio.run(run())
    assert commands.index("set_volume") < commands.index("say")


def test_nothing_is_put_back_with_restore_after_behaviors_off():
    config = state(restore_after_behaviors=False, restore_at_stop=False)

    async def run() -> int:
        async with NaoqiBridge(config) as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.behavior_duration_s = 5.0
            dance = asyncio.ensure_future(bridge.dance(DANCE))
            await wait_until(lambda: robot.running_behaviors == [DANCE])
            robot.volume = 10
            robot.stop_behavior(DANCE)
            await dance
            return robot.volume

    assert asyncio.run(run()) == 10


# --- Restoring at stop() -----------------------------------------------------------


def test_stop_puts_back_the_state_found_at_start():
    config = state(
        awake=True,
        posture="Stand",
        awareness=AwarenessSettings(enabled=True),
        volume=70,
        leds=LedSettings(eyes="blue"),
    )

    async def run() -> FakeNaoqiRobot:
        async with NaoqiBridge(config) as bridge:
            robot = fake(bridge)
            await bridge.set_tts_language("French")
        return robot

    robot = asyncio.run(run())
    assert not robot.awake and robot.posture == "Crouch"
    assert not robot.awareness.running
    assert (robot.language, robot.volume) == ("English", 50)
    # The eyes weren't the bridge's to read at start: left as they are.
    assert names(robot).count("fade_eyes") == 1


def test_awareness_found_stopped_gets_its_modes_back_at_stop():
    # ALBasicAwareness keeps its modes while stopped, and reports them.
    config = state(awareness=AwarenessSettings(enabled=True))

    async def run() -> tuple[AwarenessRead, AwarenessRead]:
        bridge = NaoqiBridge(config)
        await bridge.connect()
        robot = fake(bridge)
        robot.awareness = AwarenessRead(False, "FullyEngaged", "WholeBody")
        await bridge.start()
        during = robot.awareness
        await bridge.stop()
        await bridge.disconnect()
        return during, robot.awareness

    during, after = asyncio.run(run())
    assert during == AwarenessRead(True, "Unengaged", "Head")
    assert after == AwarenessRead(False, "FullyEngaged", "WholeBody")


def test_stop_leaves_the_robot_with_restore_at_stop_off():
    config = state(awake=True, volume=70, restore_at_stop=False)

    async def run() -> FakeNaoqiRobot:
        async with NaoqiBridge(config) as bridge:
            return fake(bridge)

    robot = asyncio.run(run())
    assert robot.awake and robot.volume == 70


# --- Autonomous Life ---------------------------------------------------------------


async def started_under_life(
    config: NaoqiBridgeConfig, life: str = "solitary"
) -> tuple[NaoqiBridge, FakeNaoqiRobot, int]:
    """A bridge started on a robot Autonomous Life drives (awake, as NAOqi leaves it);
    the index of the first command ``start()`` sent."""
    bridge = NaoqiBridge(config)
    await bridge.connect()
    robot = fake(bridge)
    robot.set_autonomous_life(life)
    since = len(robot.commands)
    await bridge.start()
    return bridge, robot, since


def test_start_disables_autonomous_life_before_the_block():
    config = state(awake=True, posture="Stand", volume=70)

    async def run() -> tuple[list[str], Any, FakeNaoqiRobot]:
        bridge, robot, since = await started_under_life(config)
        read = await bridge.read_state()
        sent = setters(robot, since)
        await bridge.stop()
        await bridge.disconnect()
        return sent, read, robot

    sent, read, robot = asyncio.run(run())
    # Disabling it rests the robot; the block then wakes it and stands it up.
    assert sent == ["set_autonomous_life", "wake_up", "go_to_posture", "set_volume"]
    assert (read.autonomous_life, read.awake, read.posture) == (
        "disabled",
        True,
        "Stand",
    )
    # Given back at stop: Autonomous Life wakes it again, the rest as found.
    assert (robot.autonomous_life, robot.awake, robot.volume) == ("solitary", True, 50)


def test_autonomous_life_found_disabled_is_left_alone():
    async def run() -> list[dict[str, Any]]:
        bridge = NaoqiBridge(state(awake=True))
        async with bridge:
            robot = fake(bridge)
        return [args for name, args in robot.commands if name == "set_autonomous_life"]

    assert asyncio.run(run()) == []


def test_autonomous_life_stays_disabled_with_restore_at_stop_off():
    async def run() -> FakeNaoqiRobot:
        bridge, robot, _ = await started_under_life(
            state(restore_at_stop=False), life="interactive"
        )
        await bridge.stop()
        await bridge.disconnect()
        return robot

    robot = asyncio.run(run())
    assert (robot.autonomous_life, robot.awake) == ("disabled", False)


def test_a_behavior_that_turns_autonomous_life_on_has_it_disabled_again():
    async def run() -> tuple[FakeNaoqiRobot, list[dict[str, Any]]]:
        async with NaoqiBridge(state(restore_at_stop=False)) as bridge:
            robot = await ready(bridge)
            robot.behavior_duration_s = 5.0
            dance = asyncio.ensure_future(bridge.dance(DANCE))
            await wait_until(lambda: robot.running_behaviors == [DANCE])
            robot.autonomous_life = "solitary"  # behind the bridge, as a behavior would
            since = len(robot.commands)
            robot.stop_behavior(DANCE)
            await dance
            return robot, [
                args
                for name, args in robot.commands[since:]
                if name == "set_autonomous_life"
            ]

    robot, sent = asyncio.run(run())
    assert sent == [{"state": "disabled"}]
    assert_ready(robot)  # and the rest put back after it, the robot woken again


def test_a_robot_that_refuses_to_disable_autonomous_life_is_still_started(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    def refusing(self: FakeNaoqiRobot, state: str) -> None:
        raise RuntimeError("ALAutonomousLife refused")

    async def run() -> tuple[bool, Any]:
        bridge = NaoqiBridge(state(volume=70, restore_at_stop=False))
        await bridge.connect()
        robot = fake(bridge)
        robot.autonomous_life = "solitary"
        monkeypatch.setattr(FakeNaoqiRobot, "set_autonomous_life", refusing)
        await bridge.start()
        running, read = bridge.running, await bridge.read_state()
        await bridge.disconnect()
        return running, read

    with caplog.at_level(logging.WARNING, logger="naoqi_bridge"):
        running, read = asyncio.run(run())
    assert running
    assert (read.autonomous_life, read.volume) == ("solitary", 70)  # the rest applied
    assert "setting autonomous_life failed" in caplog.text


# --- The verbs ---------------------------------------------------------------------


def test_read_state_reads_the_robot_and_the_eyes_the_bridge_set():
    async def run() -> tuple[Any, Any]:
        async with NaoqiBridge("fake") as bridge:
            before = await bridge.read_state()
            await bridge.change_eyes_color("cyan")
            return before, await bridge.read_state()

    before, after = asyncio.run(run())
    assert before.autonomous_life == "disabled"
    assert before.awake is False
    assert (before.posture, before.posture_family) == ("Crouch", "Standing")
    assert before.breathing == dict.fromkeys(("Head", "LArm", "RArm", "Legs"), False)
    assert before.awareness == AwarenessRead(False, "Unengaged", "Head")
    assert before.leds == {"eyes": None}
    assert (before.language, before.volume) == ("English", 50)
    assert after.leds == {"eyes": "cyan"}


def test_an_ability_the_robot_lacks_reads_none_and_is_refused(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        FakeNaoqiRobot,
        "ABILITIES",
        frozenset({"background_movement", "listening_movement"}),
    )

    async def run() -> Any:
        async with NaoqiBridge("fake") as bridge:
            with pytest.raises(NotSupportedError, match="no blinking ability"):
                await bridge.set_autonomous_ability("blinking", True)
            await bridge.set_autonomous_ability("background_movement", True)
            return await bridge.read_state()

    read = asyncio.run(run())
    assert read.abilities == {
        "blinking": None,
        "background_movement": True,
        "listening_movement": False,
        "speaking_movement": None,
    }


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (lambda b: b.set_volume(101), "volume must be an integer from 0 to 100"),
        (lambda b: b.set_volume(True), "volume must be an integer"),
        (lambda b: b.set_autonomous_ability("dancing", True), "unknown ability"),
    ],
)
def test_a_bad_value_is_refused_before_it_reaches_the_robot(
    call: Callable[[NaoqiBridge], Any], message: str
):
    async def run() -> list[str]:
        async with NaoqiBridge("fake") as bridge:
            robot = fake(bridge)
            since = len(robot.commands)
            with pytest.raises(ValueError, match=message):
                await call(bridge)
            return names(robot, since)

    assert asyncio.run(run()) == []


def test_the_verbs_need_a_running_bridge():
    async def run() -> None:
        bridge = NaoqiBridge("fake")
        for call in (
            bridge.read_state(),
            bridge.set_volume(50),
            bridge.set_autonomous_ability("blinking", False),
            # Before the value is checked (specs/bridge.md "Errors").
            bridge.set_volume(999),
            bridge.set_autonomous_ability("nonsense", True),  # pyright: ignore[reportArgumentType]
        ):
            with pytest.raises(NotRunningError):
                await call

    asyncio.run(run())


def test_under_exclusivity_only_what_leaves_the_body_alone_is_allowed():
    config = NaoqiBridgeConfig(
        exclusive=ExclusiveSettings(kinds=("dance",)),
        state=StateSettings(restore_at_stop=False),
    )

    async def run() -> FakeNaoqiRobot:
        async with NaoqiBridge(config) as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.behavior_duration_s = 5.0
            dance = asyncio.ensure_future(bridge.dance(DANCE))
            await wait_until(lambda: robot.running_behaviors == [DANCE])
            await bridge.set_volume(30)
            await bridge.set_autonomous_ability("blinking", False)
            await bridge.read_state()
            for refused in (
                bridge.set_autonomous_ability("blinking", True),
                bridge.change_eyes_color("red"),
            ):
                with pytest.raises(BusyError):
                    await refused
            await bridge.stop_dance(DANCE)
            await dance
            return robot

    robot = asyncio.run(run())
    assert robot.volume == 30  # set during the dance: kept by the restore


# --- apply_state ----------------------------------------------------------------

SETTERS = {
    "set_autonomous_life",
    "wake_up",
    "rest",
    "go_to_posture",
    "set_breathing",
    "set_ability",
    "start_awareness",
    "stop_awareness",
    "set_awareness_modes",
    "fade_eyes",
    "set_language",
    "set_volume",
}


def setters(robot: FakeNaoqiRobot, since: int = 0) -> list[str]:
    return [name for name in names(robot, since) if name in SETTERS]


def test_apply_state_sets_what_differs_in_the_order_of_a_change():
    change = StateChange(
        volume=30,
        language="French",
        leds=LedSettings(eyes="red"),
        breathing={"Arms": True},
        posture="Stand",
        awake=True,
    )

    async def run() -> tuple[FakeNaoqiRobot, list[str], list[str], Any]:
        async with NaoqiBridge(state(restore_at_stop=False)) as bridge:
            robot = fake(bridge)
            since = len(robot.commands)
            await bridge.apply_state(change)
            first = setters(robot, since)
            since = len(robot.commands)
            await bridge.apply_state(change)  # the robot is there already
            return robot, first, setters(robot, since), await bridge.read_state()

    robot, first, again, read = asyncio.run(run())
    assert first == [
        "wake_up",
        "go_to_posture",
        "set_breathing",
        "set_breathing",
        "fade_eyes",
        "set_language",
        "set_volume",
    ]
    assert again == ["fade_eyes"]  # the eyes can't be read: set whenever named
    assert robot.breathing == {"Head": False, "LArm": True, "RArm": True, "Legs": False}
    assert (read.posture, read.language, read.volume) == ("Stand", "French", 30)
    assert read.leds == {"eyes": "red"}


def test_an_empty_apply_state_sends_nothing():
    async def run() -> list[str]:
        async with NaoqiBridge("fake") as bridge:
            robot = fake(bridge)
            since = len(robot.commands)
            await bridge.apply_state(StateChange())
            return names(robot, since)

    assert asyncio.run(run()) == []


@pytest.mark.parametrize(
    ("change", "error", "message"),
    [
        (StateChange(posture="Sit"), NotSupportedError, "a Pepper has no Sit posture"),
        (StateChange(posture="Stand"), MotorsOffError, "the motors are off"),
        (StateChange(breathing={"Body": True}), MotorsOffError, "the motors are off"),
    ],
)
def test_apply_state_refuses_what_this_robot_cannot_take_before_sending_anything(
    change: StateChange,
    error: type[Exception],
    message: str,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(FakeNaoqiRobot, "ROBOT", PEPPER)

    async def run() -> list[str]:
        async with NaoqiBridge("fake") as bridge:
            robot = fake(bridge)
            since = len(robot.commands)
            with pytest.raises(error, match=message):
                await bridge.apply_state(change)
            return setters(robot, since)

    assert asyncio.run(run()) == []


def test_apply_state_wakes_the_robot_before_its_posture():
    async def run() -> FakeNaoqiRobot:
        async with NaoqiBridge(state(restore_at_stop=False)) as bridge:
            await bridge.apply_state(
                StateChange(awake=True, posture="Stand", breathing={"Body": True})
            )
            return fake(bridge)

    robot = asyncio.run(run())
    assert robot.awake and robot.posture == "Stand"
    assert robot.breathing == dict.fromkeys(robot.breathing, True)


def test_apply_state_of_awareness_needs_a_robot_with_awareness(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        FakeNaoqiRobot, "CAPABILITIES", FakeNaoqiRobot.CAPABILITIES - {"awareness"}
    )

    async def run() -> list[str]:
        async with NaoqiBridge("fake") as bridge:
            robot = fake(bridge)
            since = len(robot.commands)
            with pytest.raises(NotSupportedError, match="no basic awareness"):
                await bridge.apply_state(
                    StateChange(volume=20, awareness=AwarenessSettings(enabled=False))
                )
            return names(robot, since)

    assert asyncio.run(run()) == []


def test_a_field_that_fails_is_reported_once_the_others_are_set(
    monkeypatch: pytest.MonkeyPatch,
):
    # NAOqi 2.1's abilities: no blinking. The language and the volume still hold.
    monkeypatch.setattr(
        FakeNaoqiRobot,
        "ABILITIES",
        frozenset({"background_movement", "listening_movement"}),
    )
    change = StateChange(
        abilities=AbilitySettings(blinking=True, background_movement=True),
        language="French",
        volume=30,
    )

    async def run() -> FakeNaoqiRobot:
        async with NaoqiBridge(state(restore_at_stop=False)) as bridge:
            with pytest.raises(
                CommandFailedError, match="could not set the blinking ability"
            ) as caught:
                await bridge.apply_state(change)
            assert isinstance(caught.value.__cause__, NotSupportedError)
            return fake(bridge)

    robot = asyncio.run(run())
    assert robot.abilities == {"background_movement": True, "listening_movement": False}
    assert (robot.language, robot.volume) == ("French", 30)


def test_apply_state_under_exclusivity_takes_only_what_leaves_the_body_alone():
    config = NaoqiBridgeConfig(
        exclusive=ExclusiveSettings(kinds=("dance",)),
        state=StateSettings(restore_at_stop=False),
    )

    async def run() -> tuple[FakeNaoqiRobot, list[str]]:
        async with NaoqiBridge(config) as bridge:
            robot = fake(bridge)
            await bridge.wake_up()
            robot.behavior_duration_s = 5.0
            dance = asyncio.ensure_future(bridge.dance(DANCE))
            await wait_until(lambda: robot.running_behaviors == [DANCE])
            await bridge.apply_state(
                StateChange(
                    volume=30,
                    language="French",
                    breathing={"Body": False},
                    abilities=AbilitySettings(blinking=False),
                    awareness=AwarenessSettings(enabled=False),
                )
            )
            since = len(robot.commands)
            for refused in (
                StateChange(volume=40, leds=LedSettings(eyes="red")),
                StateChange(volume=40, breathing={"Arms": True}),
                StateChange(volume=40, awake=True),
                StateChange(volume=40, abilities=AbilitySettings(blinking=True)),
                StateChange(volume=40, awareness=AwarenessSettings(enabled=True)),
            ):
                with pytest.raises(BusyError, match="apply_state: dance"):
                    await bridge.apply_state(refused)
            refused_sent = setters(robot, since)
            await bridge.stop_dance(DANCE)
            await dance
            return robot, refused_sent

    robot, refused_sent = asyncio.run(run())
    assert refused_sent == []
    assert (robot.volume, robot.language) == (30, "French")  # kept by the restore


def test_apply_state_during_a_behavior_is_kept_and_undone_at_stop():
    async def run() -> tuple[FakeNaoqiRobot, Any]:
        bridge = NaoqiBridge("fake")
        await bridge.start()
        robot = fake(bridge)
        await ready(bridge)
        robot.behavior_duration_s = 5.0
        dance = asyncio.ensure_future(bridge.dance(DANCE))
        await wait_until(lambda: robot.running_behaviors == [DANCE])
        await bridge.apply_state(
            StateChange(
                volume=80,
                breathing={"Arms": True},
                leds=LedSettings(eyes="red"),
                awareness=AwarenessSettings(enabled=False),
            )
        )
        disturb(robot)  # the behavior changes them all again
        robot.stop_behavior(DANCE)
        await dance
        after_dance = await bridge.read_state()
        await bridge.stop()
        return robot, after_dance

    robot, after_dance = asyncio.run(run())
    assert after_dance.volume == 80
    assert after_dance.breathing == {
        "Head": False,
        "LArm": True,
        "RArm": True,
        "Legs": False,
    }
    assert after_dance.awareness is not None and not after_dance.awareness.running
    assert after_dance.leds == {"eyes": "red"}
    # stop() puts back the state found at start(): at rest, breathing off, volume 50.
    assert not robot.awake
    assert robot.breathing == dict.fromkeys(robot.breathing, False)
    assert robot.volume == 50


def test_apply_state_needs_a_running_bridge_and_a_state_change():
    async def run() -> None:
        with pytest.raises(NotRunningError):
            await NaoqiBridge("fake").apply_state(StateChange(volume=20))
        async with NaoqiBridge("fake") as bridge:
            with pytest.raises(TypeError, match="takes a StateChange"):
                await bridge.apply_state({"volume": 20})  # pyright: ignore[reportArgumentType]

    asyncio.run(run())


def test_a_state_change_loads_as_the_state_block_does():
    change = StateChange.from_dict(
        {"awake": True, "breathing": {"Body": False}, "abilities": {"blinking": True}}
    )
    assert change == StateChange(
        awake=True,
        breathing={"Body": False},
        abilities=AbilitySettings(blinking=True),
    )
    with pytest.raises(ValueError, match="unknown key 'restore_at_stop'"):
        StateChange.from_dict(
            {"restore_at_stop": False}
        )  # the config's, not a change's
    with pytest.raises(ValueError, match="posture needs the motors on"):
        StateChange.from_dict({"posture": "Stand", "awake": False})
    # The bridge disables Autonomous Life for the session: not a change's to set.
    with pytest.raises(ValueError, match="unknown key 'autonomous_life'"):
        StateChange.from_dict({"autonomous_life": "solitary"})
