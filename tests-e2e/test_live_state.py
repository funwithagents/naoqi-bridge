"""Live: the robot's state (specs/state.md), read, set at start and by
``apply_state``, put back after a behavior and at stop; Autonomous Life disabled for
the session and given back at stop.

Run explicitly: `uv run pytest tests-e2e/test_live_state.py` (a sim; set
NAOQI_E2E_SIM_VERSION for 2.5 or 2.8), or
`NAOQI_E2E_TARGET=real NAOQI_E2E_IP=192.168.1.42 uv run pytest tests-e2e/test_live_state.py`.
"""

import asyncio
import dataclasses
import time
from collections.abc import Callable

import pytest

from naoqi_bridge import (
    AwarenessSettings,
    NaoqiBridge,
    NaoqiBridgeConfig,
    RobotState,
    StateChange,
    StateSettings,
)
from naoqi_bridge.testing import live_config, live_session


def with_state(state: StateSettings) -> NaoqiBridgeConfig:
    return dataclasses.replace(live_config(), state=state)


async def wait_until(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.05)


def test_read_state_answers_every_field():
    async def run() -> RobotState:
        async with live_session(live_config()) as bridge:
            return await bridge.read_state()

    state = asyncio.run(run())
    assert state.autonomous_life == "disabled"  # the bridge drives the robot
    assert isinstance(state.awake, bool)
    assert state.posture and state.posture_family
    assert set(state.breathing) == {"Head", "LArm", "RArm", "Legs"}
    assert all(isinstance(on, bool) for on in state.breathing.values())
    assert state.awareness is not None
    # Each NAOqi answers background and listening movements; blinking and speaking
    # only from 2.5 on.
    assert isinstance(state.abilities["background_movement"], bool)
    assert isinstance(state.abilities["listening_movement"], bool)
    assert state.language and isinstance(state.volume, int)


def test_the_config_s_state_is_set_at_start_and_put_back_at_stop():
    async def run() -> tuple[RobotState, RobotState, RobotState]:
        async with NaoqiBridge(live_config()) as bridge:
            before = await bridge.read_state()
        assert before.awareness is not None
        config = with_state(
            StateSettings(
                volume=30 if before.volume != 30 else 40,
                awareness=AwarenessSettings(enabled=not before.awareness.running),
            )
        )
        async with NaoqiBridge(config) as bridge:
            during = await bridge.read_state()
        async with NaoqiBridge(live_config()) as bridge:
            after = await bridge.read_state()
        return before, during, after

    before, during, after = asyncio.run(run())
    assert before.awareness is not None and during.awareness is not None
    assert during.volume != before.volume
    assert during.awareness.running != before.awareness.running
    assert after.volume == before.volume
    assert after.awareness == before.awareness


def test_autonomous_life_is_disabled_for_the_session_and_given_back_at_stop():
    async def run() -> tuple[str | None, str | None, str | None, bool | None]:
        bridge = NaoqiBridge(with_state(StateSettings()))
        await bridge.connect()
        robot = bridge.robot
        found = await asyncio.to_thread(lambda: robot.read_state().autonomous_life)
        try:
            await asyncio.to_thread(robot.set_autonomous_life, "solitary")
            await bridge.start()
            during = (await bridge.read_state()).autonomous_life
            await bridge.stop()
            after = await asyncio.to_thread(robot.read_state)
            return found, during, after.autonomous_life, after.awake
        finally:
            if found is not None:  # the robot as this test found it
                await asyncio.to_thread(robot.set_autonomous_life, found)
            await bridge.disconnect()

    _, during, after, awake = asyncio.run(run())
    assert during == "disabled"
    assert (after, awake) == ("solitary", True)  # handed back: it woke the robot


def test_apply_state_sets_what_it_names_and_stop_puts_it_back():
    async def run() -> tuple[RobotState, RobotState, RobotState]:
        async with NaoqiBridge(live_config()) as bridge:
            before = await bridge.read_state()
            assert before.awareness is not None
            await bridge.apply_state(
                StateChange(
                    volume=30 if before.volume != 30 else 40,
                    awareness=AwarenessSettings(enabled=not before.awareness.running),
                )
            )
            during = await bridge.read_state()
        async with NaoqiBridge(live_config()) as bridge:
            after = await bridge.read_state()
        return before, during, after

    before, during, after = asyncio.run(run())
    assert before.awareness is not None and during.awareness is not None
    assert during.volume != before.volume
    assert during.awareness.running != before.awareness.running
    assert (during.awake, during.posture) == (before.awake, before.posture)  # left
    assert after.volume == before.volume
    assert after.awareness == before.awareness


@pytest.mark.requires("room_to_move", "dances")
def test_what_changed_during_a_dance_is_put_back_once_it_is_stopped():
    async def run() -> tuple[RobotState, RobotState]:
        async with live_session(live_config(), motion=True) as bridge:
            await bridge.start_awareness(engagement_mode="SemiEngaged")
            before = await bridge.read_state()
            dance_id = bridge.get_dance_behaviors()[0].id
            dancing = asyncio.create_task(bridge.dance(dance_id))
            await wait_until(lambda: bool(bridge.current_dances))
            await asyncio.sleep(1.0)
            # What a behavior would do behind the bridge.
            robot = bridge.robot
            await asyncio.to_thread(robot.set_volume, 10 if before.volume != 10 else 20)
            await asyncio.to_thread(robot.stop_awareness)
            await bridge.stop_dance(dance_id)
            async with asyncio.timeout(60.0):
                await dancing  # returns once the state is back
            after = await bridge.read_state()
            await bridge.stop_awareness()
            return before, after

    before, after = asyncio.run(run())
    assert after.volume == before.volume
    assert after.awareness == before.awareness
    assert after.awake is True
