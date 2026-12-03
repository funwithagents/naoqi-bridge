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
# A face 1 m ahead of the robot, 0.25 m to its left, near the height of its top camera
# (FRAME_ROBOT, m): in the camera's view whether the robot crouches or stands.
FACE = (1.0, 0.25, 0.45)
# NAOqi forgets a person it no longer sees after TimeBeforePersonDisappears (10 s by
# default), plus the time it takes to stop seeing them.
DEPARTURE_S = 20.0


@pytest.mark.requires("face_props")
def test_a_face_in_front_of_the_robot_is_seen_arrives_and_leaves(
    live_target: LiveTarget,
):
    sim = live_target.sim
    assert sim is not None  # face_props: the session's own sim

    async def run() -> tuple[FaceReport, PeopleReport, FaceReport, PeopleReport, float]:
        async with live_session(live_config(perception=PERCEPTION)) as bridge:
            started = time.monotonic()
            state = sim.props.spawn("face", FACE, frame="robot")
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
            async with asyncio.timeout(DEPARTURE_S):
                departure = await bridge.people.wait_for(lambda r: bool(r.left))
            return seen, arrival, gone, departure, seen_after

    seen, arrival, gone, departure, seen_after = asyncio.run(run())
    MEASUREMENTS.append(("a face prop seen after", f"{seen_after:.1f} s"))

    [face] = seen.faces
    assert seen.active and seen.source == "naoqi" and seen.camera == "top"
    assert face.alpha > 0  # to the robot's left: NAOqi's positive alpha
    assert 0.05 < face.size_y < 0.6  # a head's angular height at about 1 m
    assert len(seen.camera_pose) == 6

    [person_id] = arrival.arrived
    [person] = [p for p in arrival.people if p.person_id == person_id]
    assert math.dist(person.position_robot, FACE) < 0.3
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
            state = sim.props.spawn("face", FACE, frame="robot")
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
    the other once the bridge asks for them. Close enough that the head turned to one
    still sees the other (a 2.1 NAOqi refused to engage a person out of view), far
    enough apart to stay two people."""
    sim = live_target.sim
    assert sim is not None
    left, right = (1.0, 0.2, 0.45), (1.0, -0.2, 0.45)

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
                async with asyncio.timeout(10.0):
                    await bridge.people.wait_for(
                        lambda r: any(
                            p.person_id == other and p.visible for p in r.people
                        )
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
