"""Live: perception (specs/perception.md) on a sim whose world takes face props and whose
NAOqi detects them (`face_props`): a face spawned in front of the robot is seen, arrives
as a person where it stands and leaves once taken away; with awareness started, it is
the person awareness follows."""

from __future__ import annotations

import asyncio
import math
import time

import pytest
from support import MEASUREMENTS

from naoqi_bridge import (
    AwarenessReport,
    FaceReport,
    PeopleReport,
    PerceptionModuleSettings,
    PerceptionSettings,
)
from naoqi_bridge.testing import LiveTarget, live_config, live_session

ON = PerceptionModuleSettings(enabled=True)
PERCEPTION = PerceptionSettings(faces=ON, people=ON)
# A face's height in front of the awake robot (FRAME_ROBOT, m), in its top camera's view
# at about 1 m: a NAO's camera is about 0.4 m up whether it crouches or stands; an awake
# Pepper's is 1.17 m up and looks 19 degrees up (measured on the 2.5 sim). A Pepper at
# rest looks at the floor, so every test here wakes the robot.
FACE_HEIGHTS = {"nao": 0.45, "pepper": 1.4}


def face_at(target: LiveTarget, x: float, y: float) -> tuple[float, float, float]:
    return (x, y, FACE_HEIGHTS[target.robot or "nao"])


# A person whose place the camera sees empty is forgotten after
# TimeBeforeVisiblePersonDisappears (2 s by default), as on a Nao; a despawned face's
# place is in view. The rest is slack for a slow runner.
DEPARTURE_S = 6.0


@pytest.mark.requires("face_props", "room_to_move")
def test_a_face_in_front_of_the_robot_is_seen_arrives_and_leaves(
    live_target: LiveTarget,
):
    sim = live_target.sim
    assert sim is not None  # face_props: the session's own sim
    face = face_at(live_target, 1.0, 0.25)  # 1 m ahead, to its left

    async def run() -> tuple[
        FaceReport, PeopleReport, FaceReport, PeopleReport, float, float
    ]:
        config = live_config(perception=PERCEPTION)
        async with live_session(config, motion=True) as bridge:
            started = time.monotonic()
            state = sim.props.spawn("face", face, frame="robot")
            try:
                async with asyncio.timeout(10.0):
                    seen = await bridge.faces.wait_for(lambda r: bool(r.faces))
                seen_after = time.monotonic() - started
                async with asyncio.timeout(10.0):
                    arrival = await bridge.people.wait_for(lambda r: bool(r.arrived))
            finally:
                sim.props.despawn(state.name)
            async with asyncio.timeout(10.0):
                gone = await bridge.faces.wait_for(lambda r: r.active and not r.faces)
            gone_at = time.monotonic()
            async with asyncio.timeout(DEPARTURE_S):
                departure = await bridge.people.wait_for(lambda r: bool(r.left))
            left_after = time.monotonic() - gone_at
            return seen, arrival, gone, departure, seen_after, left_after

    seen, arrival, gone, departure, seen_after, left_after = asyncio.run(run())
    MEASUREMENTS.append(("a face prop seen after", f"{seen_after:.1f} s"))
    MEASUREMENTS.append(("its person forgotten after its face", f"{left_after:.1f} s"))

    [detected] = seen.faces
    assert seen.active and seen.source == "naoqi" and seen.camera == "top"
    assert detected.alpha > 0  # to the robot's left: NAOqi's positive alpha
    assert 0.05 < detected.size_y < 0.6  # a head's angular height at about 1 m
    assert 0.6 < detected.distance < 1.6  # the prop is about 1 m from the camera
    assert len(seen.camera_pose) == 6

    [person_id] = arrival.arrived
    [person] = [p for p in arrival.people if p.person_id == person_id]
    assert math.dist(person.position_robot, face) < 0.3
    assert 0.6 < person.distance < 1.6

    assert gone.faces == ()
    assert [d.person_id for d in departure.left] == [person_id]
    assert departure.left[0].reason == "left"


@pytest.mark.requires("face_props", "room_to_move")
def test_awareness_follows_the_person_in_front_of_it(live_target: LiveTarget):
    sim = live_target.sim
    assert sim is not None

    async def run() -> tuple[AwarenessReport, PeopleReport, AwarenessReport]:
        config = live_config(perception=PERCEPTION)
        async with live_session(config, motion=True) as bridge:
            await bridge.start_awareness()
            state = sim.props.spawn(
                "face", face_at(live_target, 1.0, 0.25), frame="robot"
            )
            try:
                async with asyncio.timeout(15.0):
                    followed = await bridge.awareness.wait_for(
                        lambda r: r.tracked_person_id is not None
                    )
                people = bridge.people.value
            finally:
                sim.props.despawn(state.name)
                await bridge.stop_awareness()
            return followed, people, bridge.awareness.value

    followed, people, after = asyncio.run(run())
    assert followed.active and followed.running
    assert followed.engaged_person_id is None  # it chose for itself
    assert followed.tracked_person_id in {p.person_id for p in people.people}
    assert not after.running and after.tracked_person_id is None


@pytest.mark.requires("face_props", "room_to_move")
def test_awareness_engages_the_person_it_is_asked_for(live_target: LiveTarget):
    """Two faces, one to each side: awareness follows one of its own choosing, then
    the other once the bridge asks for them."""
    sim = live_target.sim
    assert sim is not None
    left, right = face_at(live_target, 1.0, 0.2), face_at(live_target, 1.0, -0.2)

    async def run() -> tuple[int, int, AwarenessReport]:
        config = live_config(perception=PERCEPTION)
        async with live_session(config, motion=True) as bridge:
            names = [
                sim.props.spawn("face", where, frame="robot").name
                for where in (left, right)
            ]
            try:
                async with asyncio.timeout(15.0):
                    await bridge.people.wait_for(lambda r: len(r.people) == 2)
                await bridge.start_awareness()
                async with asyncio.timeout(15.0):
                    chosen = await bridge.awareness.wait_for(
                        lambda r: r.tracked_person_id is not None
                    )
                first = chosen.tracked_person_id
                assert first is not None
                other = next(
                    p.person_id
                    for p in bridge.people.value.people
                    if p.person_id != first
                )
                await bridge.start_awareness(
                    engagement_mode="FullyEngaged", person_id=other
                )
                async with asyncio.timeout(15.0):
                    switched = await bridge.awareness.wait_for(
                        lambda r: r.tracked_person_id == other
                    )
            finally:
                for name in names:
                    sim.props.despawn(name)
                await bridge.stop_awareness()
            return first, other, switched

    first, other, switched = asyncio.run(run())
    assert first != other
    assert switched.engaged_person_id == other
    assert switched.engagement_mode == "FullyEngaged"
