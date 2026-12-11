"""Live checks against the target (a sim by default, or the robot at NAOQI_E2E_IP).

Run explicitly: `uv run pytest tests-e2e`. Nothing here moves the robot's limbs; it
connects, reads which robot it is and the catalog, and blinks the eyes.
"""

import asyncio

import pytest

from naoqi_bridge import NaoqiBridge, NotSupportedError, RobotInfo
from naoqi_bridge.testing import LiveTarget, live_config


def test_connects_and_reads_a_catalog():
    config = live_config()

    async def run() -> list[str]:
        async with NaoqiBridge(config) as bridge:
            # A verb the robot fails raises CommandFailedError, failing the test.
            await bridge.change_eyes_color("blue")
            await bridge.change_eyes_color("white")
            return bridge.get_expressive_reaction_types()

    # Every Naoqi the bridge targets holds the `animations` package's reactions; what
    # else its catalog holds (dances, body actions, apps) is a capability.
    assert "Happy" in asyncio.run(run())


def test_the_robot_says_which_it_is_and_a_posture_it_lacks_is_refused(
    live_target: LiveTarget,
):
    async def run() -> tuple[RobotInfo, str | None]:
        async with NaoqiBridge(live_config()) as bridge:
            info = bridge.robot_info
            refused = None
            if "Sit" not in info.postures:
                # Refused by name before the motors are asked: nothing moves.
                with pytest.raises(NotSupportedError) as raised:
                    await bridge.sit_down()
                refused = str(raised.value)
            return info, refused

    info, refused = asyncio.run(run())
    assert info.model is not None and info.model == live_target.robot
    assert {"Crouch", "Stand"} <= set(info.postures)
    if info.model == "nao":
        assert "Sit" in info.postures and refused is None
    else:  # a Pepper
        assert refused is not None and "a Pepper has no Sit posture" in refused
