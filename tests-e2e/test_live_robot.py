"""Live checks against the target (a sim by default, or the robot at NAOQI_E2E_IP).

Run explicitly: `uv run pytest tests-e2e`. Nothing here moves the robot's limbs; it
connects, reads which robot it is and the catalog, and blinks the eyes.
"""

import asyncio
import logging

import pytest
from support import naoqi

from naoqi_bridge import NaoqiBridge, NotSupportedError, RobotInfo
from naoqi_bridge.bridge import REACTION_TYPES, build_catalog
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


def test_connected_reads_the_robot_and_a_session_restarts_on_the_connection(
    live_target: LiveTarget,
):
    """connect() reads which robot it is and what it offers, subscribing nothing; a
    stop() after it keeps the connection for the next start() (specs/bridge.md
    "Construction and lifecycle")."""

    async def run() -> tuple[RobotInfo, frozenset[str], bool, bool]:
        bridge = NaoqiBridge(live_config())
        await bridge.connect()
        try:
            info, offered = bridge.robot_info, bridge.capabilities
            assert bridge.posture.value is None  # nothing streams while connected
            await bridge.start()
            await bridge.stop()
            kept = bridge.connected and not bridge.running
            await bridge.start()
            # The posture is subscribed again: it reads the robot's.
            await asyncio.wait_for(bridge.posture.wait_for(lambda p: p is not None), 5)
            restarted = bridge.running
        finally:
            await bridge.disconnect()
        return info, offered, kept, restarted

    info, offered, kept, restarted = asyncio.run(run())
    assert info.postures  # every Naoqi names its postures
    # A device the harness found fed is one the Naoqi offers.
    for capability in ("camera", "audio_in"):
        if capability in live_target.caps:
            assert capability in offered, offered
    assert kept and restarted


def test_every_reaction_type_has_animations_on_the_target():
    """The `animations` library tags its emotions alike on a NAO and a Pepper: every
    type but HeadTouched (a dialog package's) is installed. Reads the packages only."""

    async def run() -> dict[str, int]:
        async with NaoqiBridge(live_config()) as bridge:
            packages = await asyncio.to_thread(bridge.robot.list_packages)
        catalog = build_catalog(packages)
        return {t: len(catalog.reactions[t]) for t in REACTION_TYPES}

    counts = asyncio.run(run())
    missing = [t for t, n in counts.items() if n == 0 and t != "HeadTouched"]
    assert missing == [], counts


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


def test_objects_from_the_robot_are_read(caplog: pytest.LogCaptureFixture):
    """An object NAOqi returns (an ALMemory subscriber) is read and its signal delivers,
    on every target: the client accepts the metaobject cache a Pepper's NAOqi 2.5 sends
    objects with whatever the client declines (specs/robot.md "Objects from the
    robot"), and the bridge follows ALMemory through subscribers, never the fallback."""
    caplog.set_level(logging.WARNING, logger="naoqi_bridge.real_robot")

    async def run() -> list[object]:
        async with NaoqiBridge(live_config()) as bridge:
            memory = naoqi(bridge, "ALMemory")
            subscriber = memory.subscriber("NaoqiBridgeLive/Object")  # type: ignore[attr-defined]
            received: list[object] = []
            link = subscriber.signal.connect(received.append)
            try:
                memory.raiseEvent("NaoqiBridgeLive/Object", 42)  # type: ignore[attr-defined]
                for _ in range(40):
                    if received:
                        break
                    await asyncio.sleep(0.05)
            finally:
                subscriber.signal.disconnect(link)
            return received

    assert asyncio.run(run()) == [42]
    assert not [r for r in caplog.records if "subscriber objects" in r.getMessage()]
