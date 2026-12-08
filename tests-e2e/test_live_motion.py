"""Live: the verbs that move the robot, on the target.

Every test needs `room_to_move`: always on a sim; on a robot, NAOQI_E2E_ALLOW_MOTION=1
once the floor around it is clear and someone stays next to it. Every test wakes the
robot and leaves it at rest. Dances, body actions and apps run where the robot's
catalog holds one.
"""

import asyncio
import time

import pytest
from support import (
    app_behavior,
    behavior_running,
    dance_behavior,
    first_body_action,
    first_dance,
    lasting_app,
    wait_until,
)

from naoqi_bridge import MotorsOffError
from naoqi_bridge.testing import LiveTarget, live_config, live_session

pytestmark = pytest.mark.requires("room_to_move")


def test_wake_up_and_rest_switch_the_motors_and_the_motors_check_follows():
    async def run() -> tuple[bool, bool]:
        async with live_session(live_config(), motion=True) as bridge:
            awake = bridge.robot.is_awake()
            await bridge.rest()
            resting = not bridge.robot.is_awake()
            with pytest.raises(MotorsOffError):
                await bridge.stand_up()
            await bridge.wake_up()  # live_session rests the robot again at the end
            return awake, resting

    assert asyncio.run(run()) == (True, True)


def test_stand_up_and_breathing():
    async def run() -> None:
        async with live_session(live_config(), motion=True) as bridge:
            await bridge.stand_up()  # CommandFailedError if the posture isn't reached
            await bridge.set_breathing_enabled(True, "Body")
            await asyncio.sleep(2.0)
            await bridge.set_breathing_enabled(False, "Body")

    asyncio.run(run())


@pytest.mark.requires("sit")
def test_sit_down_and_stand_up_again():
    async def run() -> None:
        async with live_session(live_config(), motion=True) as bridge:
            await bridge.stand_up()
            await bridge.sit_down()  # CommandFailedError if the posture isn't reached
            await bridge.stand_up()

    asyncio.run(run())


type Seen = tuple[set[tuple[bool, str | None]], tuple[str, str, bool, str | None]]

# The postures Naoqi names a robot in once Stand is reached: a Pepper's Stand and
# StandInit are so alike that ALRobotPosture reads StandInit (measured on the 2.5 sim).
STANDING = {"nao": ("Stand",), "pepper": ("Stand", "StandInit")}


def test_the_posture_follows_the_posture_verbs(live_target: LiveTarget):
    sits = "sit" in live_target.caps

    async def run() -> list[Seen]:
        async with live_session(live_config(), motion=True) as bridge:
            seen: list[Seen] = []
            verbs = [bridge.stand_up, bridge.sit_down, bridge.rest]
            for verb in verbs if sits else [bridge.stand_up, bridge.rest]:
                moves: set[tuple[bool, str | None]] = set()

                async def follow(into: set[tuple[bool, str | None]] = moves) -> None:
                    async for state in bridge.posture.changes():
                        if state is not None:
                            into.add((state.moving, state.moving_to))

                follower = asyncio.create_task(follow())
                await asyncio.sleep(0)  # subscribed before the move starts
                await verb()
                follower.cancel()
                s = bridge.posture.value
                assert s is not None
                seen.append((moves, (s.posture, s.family, s.moving, s.moving_to)))
            await bridge.wake_up()  # live_session rests the robot again at the end
            return seen

    seen = asyncio.run(run())
    stand, rest = seen[0], seen[-1]
    # Families are Naoqi's and vary by version (Crouch is "Standing" on 2.1,
    # "Crouching" on 2.8): postures, `moving` and the targets are the bridge's promise.
    assert (True, "Stand") in stand[0] and stand[1][2] is False
    assert stand[1][0] in STANDING[live_target.robot or "nao"]
    if sits:
        sit = seen[1]
        assert (True, "Sit") in sit[0] and sit[1][0::2] == ("Sit", False)
    # A rest has no target: a Nao rests seated from Sit, a sim crouches.
    assert (True, None) in rest[0] and rest[1][2:] == (False, None)
    assert rest[1][0] in ("Sit", "Crouch")


@pytest.mark.requires("body_actions")
def test_a_body_action_and_a_reaction_run_to_their_end():
    async def run() -> tuple[tuple[str, ...], dict[str, str]]:
        async with live_session(live_config(), motion=True) as bridge:
            action_id = first_body_action(bridge)
            await bridge.stand_up()
            await bridge.body_action(action_id)
            await bridge.expressive_reaction("Happy")
            return bridge.current_body_actions, dict(
                bridge.current_expressive_reactions
            )

    assert asyncio.run(run()) == ((), {})


@pytest.mark.requires("dances")
def test_stop_dance_ends_a_dance_and_its_verb_returns():
    async def run() -> tuple[float, bool, tuple[str, ...]]:
        async with live_session(live_config(), motion=True) as bridge:
            dance_id = first_dance(bridge)
            await bridge.stand_up()
            behavior = dance_behavior(bridge, dance_id)
            dancing = asyncio.create_task(bridge.dance(dance_id))
            await wait_until(lambda: behavior_running(bridge, behavior))
            await asyncio.sleep(2.0)
            started = time.monotonic()
            await bridge.stop_dance(dance_id)
            async with asyncio.timeout(5.0):
                await dancing  # ends normally: stopped, not cancelled
            elapsed = time.monotonic() - started
            return elapsed, behavior_running(bridge, behavior), bridge.current_dances

    elapsed, still_running, tracked = asyncio.run(run())
    assert elapsed < 2.0
    assert not still_running
    assert tracked == ()


@pytest.mark.requires("apps")
def test_stop_app_ends_an_app_and_its_verb_returns():
    async def run() -> tuple[float, float, bool, tuple[str, ...]]:
        async with live_session(live_config(), motion=True) as bridge:
            app = await lasting_app(bridge)
            app_id = app.id
            behavior = app_behavior(bridge, app_id)
            running = asyncio.create_task(bridge.run_app(app_id))
            await wait_until(lambda: behavior_running(bridge, behavior))
            await asyncio.sleep(1.0)
            started = time.monotonic()
            await bridge.stop_app(app_id)
            async with asyncio.timeout(5.0 + app.naoqi_stop_s):
                await running  # ends normally: stopped, not cancelled
            elapsed = time.monotonic() - started
            return (
                elapsed,
                app.naoqi_stop_s,
                behavior_running(bridge, behavior),
                bridge.current_apps,
            )

    elapsed, naoqi_stop_s, still_running, tracked = asyncio.run(run())
    # The bridge adds under a second to what NAOqi takes to stop the app itself.
    assert elapsed < max(2.0, naoqi_stop_s + 1.0)
    assert not still_running
    assert tracked == ()
