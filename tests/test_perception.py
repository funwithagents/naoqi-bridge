"""Perception (specs/perception.md): the faces, the people and the person awareness
follows, on the fake robot acting as Naoqi; and the FaceDetected parser."""

# The subscribers append as they iterate, so a test sees what arrived so far: PERF401's
# comprehension would collect only once the iteration ends.
# ruff: noqa: PERF401

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Any

import pytest

from naoqi_bridge import (
    AwarenessReport,
    AwarenessSettings,
    CommandFailedError,
    FaceReport,
    NaoqiBridge,
    NaoqiBridgeConfig,
    NotRunningError,
    PeopleReport,
    PerceptionModuleSettings,
    PerceptionSettings,
    PersonDeparture,
)
from naoqi_bridge.fake_robot import FakeFace, FakeNaoqiRobot, fake_person
from naoqi_bridge.perception import parse_face_detected
from naoqi_bridge.robot import AwarenessRead

BOTH_ON = NaoqiBridgeConfig(
    perception=PerceptionSettings(
        faces=PerceptionModuleSettings(enabled=True),
        people=PerceptionModuleSettings(enabled=True),
    )
)


def fake(bridge: NaoqiBridge) -> FakeNaoqiRobot:
    robot = bridge.robot
    assert isinstance(robot, FakeNaoqiRobot)
    return robot


def from_naoqi(*calls: Callable[[], None]) -> None:
    """Run ``calls`` on a thread of their own, as Naoqi raises its events."""
    thread = threading.Thread(target=lambda: [call() for call in calls])
    thread.start()
    thread.join()


async def wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


async def settle() -> None:
    """Let what Naoqi's threads queued on the loop, and a population read, run."""
    for _ in range(5):
        await asyncio.sleep(0.01)


# region The FaceDetected parser


def test_face_detected_parses_into_faces_with_their_angles_size_distance_and_label():
    value = [
        [12, 500000],
        [
            [[0, 0.2, -0.1, 0.15, 0.18], [7, 0.0, "", [], [], [], [], [], []]],
            [[0, -0.3, 0.05, 0.1, 0.12], [3, 0.82, "Alice", [], [], [], [], [], []]],
            [2, ["Alice"]],  # Time_Filtered_Reco_Info: not a face
        ],
        [0.0] * 6,
        [0.05, 0.0, 0.45, 0.0, 0.1, 0.0],
        1,
    ]
    faces, naoqi_ts, camera, pose = parse_face_detected(value)
    assert [f.face_id for f in faces] == [3, 7]  # by id
    alice, stranger = faces
    assert (alice.alpha, alice.beta, alice.size_x, alice.size_y) == (
        -0.3,
        0.05,
        0.1,
        0.12,
    )
    assert (alice.identity, alice.score) == ("Alice", 0.82)
    assert stranger.identity is None
    # the distance from the angular height, a face 0.20 m tall: the bigger, the nearer
    assert alice.distance == pytest.approx(1.66, abs=0.01)
    assert stranger.distance == pytest.approx(1.11, abs=0.01)
    assert naoqi_ts == 12.5
    assert camera == "bottom"
    assert pose == (0.05, 0.0, 0.45, 0.0, 0.1, 0.0)


def test_naoqis_empty_value_is_no_faces_and_garbage_is_refused():
    assert parse_face_detected([]) == ((), 0.0, None, ())
    with pytest.raises(ValueError, match="not a FaceDetected value"):
        parse_face_detected([[1, 2], "not a list of faces", [], [], 0])


# endregion

# region bridge.faces


def test_faces_are_inactive_until_detection_runs_then_follow_naoqi():
    async def run() -> list[FaceReport]:
        bridge = NaoqiBridge("fake")
        seen = [bridge.faces.value]
        async with bridge:
            seen.append(bridge.faces.value)  # off by default
            await bridge.set_face_detection(True)
            seen.append(bridge.faces.value)
            robot = fake(bridge)
            from_naoqi(lambda: robot.emit_faces([FakeFace(4, alpha=0.2)], camera=0))
            await wait_until(lambda: bool(bridge.faces.value.faces))
            seen.append(bridge.faces.value)
            await bridge.set_face_detection(False)
            seen.append(bridge.faces.value)
        seen.append(bridge.faces.value)
        return seen

    before, off, on, face, switched_off, after = asyncio.run(run())
    assert not before.active and not off.active
    assert on.active and on.faces == ()  # active and nobody: not "unknown"
    assert [f.face_id for f in face.faces] == [4]
    assert face.faces[0].alpha == 0.2 and face.camera == "top"
    assert not switched_off.active and switched_off.faces == ()
    assert not after.active


def test_faces_wake_subscribers_on_who_is_in_view_not_on_a_face_moving():
    async def run() -> tuple[list[tuple[int, ...]], float]:
        async with NaoqiBridge(BOTH_ON) as bridge:
            published: list[tuple[int, ...]] = []

            async def follow() -> None:
                async for report in bridge.faces.changes(every=True):
                    published.append(tuple(f.face_id for f in report.faces))

            follower = asyncio.create_task(follow())
            await asyncio.sleep(0.01)
            robot = fake(bridge)
            from_naoqi(
                lambda: robot.emit_faces([FakeFace(1)]),
                lambda: robot.emit_faces([FakeFace(1, alpha=0.1)]),  # moved
                lambda: robot.emit_faces([FakeFace(1, alpha=0.2)]),  # moved
                lambda: robot.emit_faces([FakeFace(1), FakeFace(2)]),  # someone else
                lambda: robot.emit_faces([FakeFace(2, label="Bob")]),  # 1 left
                lambda: robot.emit_faces([]),  # Naoqi's "the faces are gone"
            )
            await settle()
            follower.cancel()
            return published, bridge.faces.value.ts

    published, ts = asyncio.run(run())
    assert published == [(1,), (1, 2), (2,), ()]
    assert ts > 0


def test_a_face_recognised_is_a_change():
    async def run() -> list[str | None]:
        async with NaoqiBridge(BOTH_ON) as bridge:
            names: list[str | None] = []

            async def follow() -> None:
                async for report in bridge.faces.changes(every=True):
                    names.append(report.faces[0].identity if report.faces else None)

            follower = asyncio.create_task(follow())
            await asyncio.sleep(0.01)
            robot = fake(bridge)
            from_naoqi(
                lambda: robot.emit_faces([FakeFace(5)]),
                lambda: robot.emit_faces([FakeFace(5, label="Alice", score=0.7)]),
                lambda: robot.emit_faces([FakeFace(5, label="Alice", score=0.8)]),
            )
            await settle()
            follower.cancel()
            return names

    assert asyncio.run(run()) == [None, "Alice"]


# endregion

# region bridge.people


def test_people_arrive_and_leave_with_the_population_naoqi_reads():
    async def run() -> list[PeopleReport]:
        async with NaoqiBridge(BOTH_ON) as bridge:
            reports: list[PeopleReport] = []

            async def follow() -> None:
                async for report in bridge.people.changes(every=True):
                    reports.append(report)

            follower = asyncio.create_task(follow())
            await asyncio.sleep(0.01)
            robot = fake(bridge)
            robot.people = {3: fake_person(3, (1.0, 0.2, 0.5))}
            from_naoqi(lambda: robot.people_event("PeoplePerception/JustArrived", 3))
            await settle()
            robot.people = {3: fake_person(3, (1.1, 0.2, 0.5))}  # moved
            from_naoqi(lambda: robot.people_event("PeoplePerception/PopulationUpdated"))
            await settle()
            moved = bridge.people.value
            robot.people = {}
            from_naoqi(lambda: robot.people_event("PeoplePerception/JustLeft", 3))
            await settle()
            follower.cancel()
            reports.append(moved)
            return reports

    *published, moved = asyncio.run(run())
    arrival, departure = published
    assert arrival.arrived == (3,) and arrival.left == ()
    assert [p.person_id for p in arrival.people] == [3]
    assert arrival.people[0].position_robot == (1.0, 0.2, 0.5)
    assert arrival.source == "naoqi" and arrival.active
    # a move refreshes the value without waking anyone, and carries no event
    assert moved.people[0].position_robot == (1.1, 0.2, 0.5)
    assert moved.arrived == () and moved.left == ()
    assert departure.left == (PersonDeparture(3, "left"),)
    assert departure.people == ()


def test_a_population_reset_is_a_departure_for_reset():
    async def run() -> PeopleReport:
        async with NaoqiBridge(BOTH_ON) as bridge:
            robot = fake(bridge)
            robot.people = {1: fake_person(1), 2: fake_person(2)}
            from_naoqi(lambda: robot.people_event("PeoplePerception/PopulationUpdated"))
            await wait_until(lambda: len(bridge.people.value.people) == 2)
            robot.people = {}
            from_naoqi(lambda: robot.people_event("PeoplePerception/PopulationReset"))
            await wait_until(lambda: not bridge.people.value.people)
            return bridge.people.value

    report = asyncio.run(run())
    assert report.left == (PersonDeparture(1, "reset"), PersonDeparture(2, "reset"))


def test_people_present_leave_as_stopped_when_perception_stops_or_the_bridge_does():
    async def run() -> tuple[PeopleReport, PeopleReport, list[str]]:
        bridge = NaoqiBridge(BOTH_ON)
        async with bridge:
            robot = fake(bridge)
            robot.people = {8: fake_person(8)}
            from_naoqi(lambda: robot.people_event("PeoplePerception/PopulationUpdated"))
            await wait_until(lambda: bool(bridge.people.value.people))
            await bridge.set_people_perception(False)
            switched_off = bridge.people.value
            await bridge.set_people_perception(True)
            await wait_until(lambda: bool(bridge.people.value.people))
        commands = [name for name, _ in robot.commands if "people" in name]
        return switched_off, bridge.people.value, commands

    switched_off, stopped, commands = asyncio.run(run())
    assert switched_off.left == (PersonDeparture(8, "stopped"),)
    assert not switched_off.active and switched_off.people == ()
    assert stopped.left == (PersonDeparture(8, "stopped"),)
    assert not stopped.active
    assert commands == [
        "subscribe_people",
        "unsubscribe_people",
        "subscribe_people",
        "unsubscribe_people",
    ]


def test_a_burst_of_population_events_is_read_a_few_times_ending_on_the_last():
    async def run() -> tuple[int, tuple[int, ...]]:
        async with NaoqiBridge(BOTH_ON) as bridge:
            robot = fake(bridge)
            reads = 0
            served = robot.read_people

            def counted() -> list[Any]:
                nonlocal reads
                reads += 1
                return served()

            robot.read_people = counted  # type: ignore[method-assign]
            robot.people = {1: fake_person(1), 2: fake_person(2)}
            from_naoqi(
                *[
                    lambda: robot.people_event("PeoplePerception/PopulationUpdated")
                    for _ in range(50)
                ]
            )
            await settle()
            return reads, tuple(p.person_id for p in bridge.people.value.people)

    reads, ids = asyncio.run(run())
    assert ids == (1, 2)
    assert 1 <= reads <= 3  # coalesced: one in flight, one more after it


def test_a_slow_subscriber_reading_every_report_misses_no_arrival():
    async def run() -> list[tuple[int, ...]]:
        async with NaoqiBridge(BOTH_ON) as bridge:
            arrivals: list[tuple[int, ...]] = []

            async def slow() -> None:
                async for report in bridge.people.changes(every=True):
                    arrivals.append(report.arrived)
                    await asyncio.sleep(0.05)  # a greeting that takes time

            follower = asyncio.create_task(slow())
            await asyncio.sleep(0.01)
            robot = fake(bridge)
            for person_id in (1, 2, 3):
                robot.people = {i: fake_person(i) for i in range(1, person_id + 1)}
                from_naoqi(
                    lambda: robot.people_event("PeoplePerception/PopulationUpdated")
                )
                await settle()
            await asyncio.sleep(0.3)
            follower.cancel()
            return arrivals

    assert asyncio.run(run()) == [(1,), (2,), (3,)]


# endregion

# region bridge.awareness


def test_awareness_reports_the_person_followed_and_nobody_after():
    async def run() -> list[int | None]:
        async with NaoqiBridge("fake") as bridge:
            followed: list[int | None] = []

            async def follow() -> None:
                async for report in bridge.awareness.changes(every=True):
                    followed.append(report.tracked_person_id)

            follower = asyncio.create_task(follow())
            await asyncio.sleep(0.01)
            robot = fake(bridge)
            from_naoqi(
                lambda: robot.awareness_event("ALBasicAwareness/HumanTracked", 42),
                lambda: robot.awareness_event("ALBasicAwareness/HumanTracked", 42),
                lambda: robot.awareness_event("ALBasicAwareness/HumanTracked", -1),
                lambda: robot.awareness_event("ALBasicAwareness/HumanTracked", 43),
                lambda: robot.awareness_event("ALBasicAwareness/HumanLost"),
            )
            await settle()
            follower.cancel()
            return followed

    assert asyncio.run(run()) == [42, None, 43, None]


def test_stopping_awareness_clears_the_person_followed():
    async def run() -> tuple[int | None, AwarenessReport]:
        async with NaoqiBridge("fake") as bridge:
            await bridge.start_awareness()
            robot = fake(bridge)
            from_naoqi(
                lambda: robot.awareness_event("ALBasicAwareness/HumanTracked", 7)
            )
            await wait_until(lambda: bridge.awareness.value.tracked_person_id == 7)
            followed = bridge.awareness.value.tracked_person_id
            await bridge.stop_awareness()
            return followed, bridge.awareness.value

    followed, stopped = asyncio.run(run())
    assert followed == 7
    assert not stopped.running and stopped.tracked_person_id is None


def test_awareness_is_inactive_outside_a_session():
    async def run() -> tuple[bool, bool, bool]:
        bridge = NaoqiBridge("fake")
        before = bridge.awareness.value.active
        async with bridge:
            during = bridge.awareness.value.active
        return before, during, bridge.awareness.value.active

    assert asyncio.run(run()) == (False, True, False)


# endregion

# region Verbs and config


def test_starting_awareness_reports_it_running_in_its_modes():
    async def run() -> tuple[AwarenessReport, AwarenessReport, AwarenessReport, list]:
        async with NaoqiBridge("fake") as bridge:
            at_start = bridge.awareness.value
            await bridge.start_awareness()
            started = bridge.awareness.value
            await bridge.start_awareness(
                engagement_mode="FullyEngaged", tracking_mode="BodyRotation"
            )
            changed = bridge.awareness.value
            robot = fake(bridge)
        calls = [c for c in robot.commands if "awareness" in c[0]]
        return at_start, started, changed, calls

    at_start, started, changed, calls = asyncio.run(run())
    # read at the session's start: Naoqi's own state, stopped at boot
    assert (at_start.active, at_start.running) == (True, False)
    assert (at_start.engagement_mode, at_start.tracking_mode) == ("Unengaged", "Head")
    assert started.running and started.engaged_person_id is None
    # changed in place while running: the modes, no restart
    assert (changed.engagement_mode, changed.tracking_mode) == (
        "FullyEngaged",
        "BodyRotation",
    )
    assert [name for name, _ in calls] == [
        "subscribe_awareness",
        "start_awareness",
        "start_awareness",
        "stop_awareness",  # the session started it: it doesn't outlive the session
        "unsubscribe_awareness",
    ]


def awareness_calls(robot: FakeNaoqiRobot) -> list[str]:
    """The starts and stops the bridge asked of Naoqi's awareness, in order."""
    return [
        name
        for name, _ in robot.commands
        if name in {"start_awareness", "stop_awareness"}
    ]


def test_the_config_starts_awareness_in_its_modes_and_stop_stops_it():
    config = NaoqiBridgeConfig(
        awareness=AwarenessSettings(
            enabled=True, engagement_mode="SemiEngaged", tracking_mode="BodyRotation"
        )
    )

    async def run() -> tuple[AwarenessReport, FakeNaoqiRobot]:
        async with NaoqiBridge(config) as bridge:
            started = bridge.awareness.value
            robot = fake(bridge)
        return started, robot

    started, robot = asyncio.run(run())
    assert started.running
    assert (started.engagement_mode, started.tracking_mode) == (
        "SemiEngaged",
        "BodyRotation",
    )
    assert awareness_calls(robot) == ["start_awareness", "stop_awareness"]
    assert not robot.awareness.running  # left stopped on the robot


def test_awareness_stopped_in_the_session_is_not_stopped_again():
    async def run() -> list[str]:
        async with NaoqiBridge("fake") as bridge:
            await bridge.start_awareness()
            await bridge.stop_awareness()
            robot = fake(bridge)
        return awareness_calls(robot)

    assert asyncio.run(run()) == ["start_awareness", "stop_awareness"]


def test_awareness_running_before_the_session_outlives_it():
    # Started by someone else (Autonomous Life, another client): the session may change
    # its modes, and leaves it running.
    config = NaoqiBridgeConfig(awareness=AwarenessSettings(enabled=True))

    async def run() -> tuple[AwarenessReport, FakeNaoqiRobot]:
        with pytest.MonkeyPatch.context() as patch:
            init = FakeNaoqiRobot.__init__

            def running_already(self: FakeNaoqiRobot, *args: Any, **kw: Any) -> None:
                init(self, *args, **kw)
                self.awareness = AwarenessRead(True, "SemiEngaged", "Head")

            patch.setattr(FakeNaoqiRobot, "__init__", running_already)
            async with NaoqiBridge(config) as bridge:
                await bridge.start_awareness(engagement_mode="FullyEngaged")
                during = bridge.awareness.value
                robot = fake(bridge)
        return during, robot

    during, robot = asyncio.run(run())
    assert during.running and during.engagement_mode == "FullyEngaged"
    assert awareness_calls(robot) == ["start_awareness", "start_awareness"]
    assert robot.awareness.running


def test_starting_awareness_on_a_person_engages_them_and_back_to_automatic_restarts():
    async def run() -> tuple[AwarenessReport, AwarenessReport, list[str]]:
        async with NaoqiBridge(BOTH_ON) as bridge:
            robot = fake(bridge)
            robot.people = {5: fake_person(5), 6: fake_person(6)}
            from_naoqi(lambda: robot.people_event("PeoplePerception/PopulationUpdated"))
            await wait_until(lambda: len(bridge.people.value.people) == 2)
            await bridge.start_awareness(person_id=5)
            await wait_until(lambda: bridge.awareness.value.tracked_person_id == 5)
            engaged = bridge.awareness.value
            robot.commands.clear()
            await bridge.start_awareness()  # Naoqi can't disengage: restart it
            automatic = bridge.awareness.value
            return engaged, automatic, [name for name, _ in robot.commands]

    engaged, automatic, calls = asyncio.run(run())
    assert engaged.running and engaged.engaged_person_id == 5
    assert engaged.tracked_person_id == 5  # the fake's awareness follows them
    assert automatic.running and automatic.engaged_person_id is None
    assert calls == ["stop_awareness", "start_awareness"]


def test_a_person_not_present_is_refused_before_anything_reaches_the_robot():
    async def run() -> tuple[str, list[str]]:
        async with NaoqiBridge(BOTH_ON) as bridge:
            robot = fake(bridge)
            robot.people = {5: fake_person(5)}
            from_naoqi(lambda: robot.people_event("PeoplePerception/PopulationUpdated"))
            await wait_until(lambda: bool(bridge.people.value.people))
            robot.commands.clear()
            with pytest.raises(ValueError) as absent:
                await bridge.start_awareness(person_id=99)
            return str(absent.value), [name for name, _ in robot.commands]

    absent, calls = asyncio.run(run())
    assert absent == "person 99 is not present; present: 5"
    assert calls == []


def test_naoqi_answering_false_is_no_refusal_the_person_followed_tells():
    # Naoqi's engagePerson answers False while running with no reason, and engages the
    # person all the same: the bridge records the request and lets HumanTracked confirm.
    async def run() -> tuple[AwarenessReport, AwarenessReport]:
        async with NaoqiBridge(
            "fake"
        ) as bridge:  # people off: nothing to check against
            robot = fake(bridge)
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(FakeNaoqiRobot, "engage_person", lambda self, i: False)
                await bridge.start_awareness(person_id=4)
            requested = bridge.awareness.value
            from_naoqi(
                lambda: robot.awareness_event("ALBasicAwareness/HumanTracked", 4)
            )
            await wait_until(lambda: bridge.awareness.value.tracked_person_id == 4)
            return requested, bridge.awareness.value

    requested, followed = asyncio.run(run())
    assert requested.running and requested.engaged_person_id == 4
    assert followed.tracked_person_id == 4


def test_the_person_engaged_leaving_ends_the_engagement():
    # On a Nao a person moving in front of the robot is lost and comes back under a new
    # id: the report must not keep a person NAOqi forgot as the one engaged.
    async def run() -> tuple[AwarenessReport, AwarenessReport]:
        async with NaoqiBridge(BOTH_ON) as bridge:
            robot = fake(bridge)
            robot.people = {5: fake_person(5)}
            from_naoqi(lambda: robot.people_event("PeoplePerception/PopulationUpdated"))
            await wait_until(lambda: bool(bridge.people.value.people))
            await bridge.start_awareness(engagement_mode="FullyEngaged", person_id=5)
            await wait_until(lambda: bridge.awareness.value.tracked_person_id == 5)
            engaged = bridge.awareness.value
            robot.people = {}
            from_naoqi(lambda: robot.people_event("PeoplePerception/JustLeft", 5))
            await wait_until(lambda: bridge.awareness.value.engaged_person_id is None)
            return engaged, bridge.awareness.value

    engaged, after = asyncio.run(run())
    assert engaged.engaged_person_id == 5
    assert after.running and after.engagement_mode == "FullyEngaged"


def test_awareness_moving_on_to_someone_else_ends_the_engagement():
    # People perception off: the bridge learns it from whom awareness follows. An event
    # for the person followed before the request does not end it; following the person
    # engaged, then someone else, does.
    async def run() -> list[tuple[int | None, int | None]]:
        async with NaoqiBridge("fake") as bridge:
            robot = fake(bridge)
            await bridge.start_awareness()
            from_naoqi(
                lambda: robot.awareness_event("ALBasicAwareness/HumanTracked", 3)
            )
            await wait_until(lambda: bridge.awareness.value.tracked_person_id == 3)
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(FakeNaoqiRobot, "engage_person", lambda self, i: False)
                await bridge.start_awareness(person_id=4)
            seen = []
            for tracked in (3, 4, 9):
                from_naoqi(
                    lambda t=tracked: robot.awareness_event(
                        "ALBasicAwareness/HumanTracked", t
                    )
                )
                await wait_until(
                    lambda t=tracked: bridge.awareness.value.tracked_person_id == t
                )
                report = bridge.awareness.value
                seen.append((report.engaged_person_id, report.tracked_person_id))
            return seen

    assert asyncio.run(run()) == [(4, 3), (4, 4), (None, 9)]


def test_turning_people_perception_off_keeps_the_engagement():
    # "stopped" is the bridge no longer reading, not the person gone.
    async def run() -> AwarenessReport:
        async with NaoqiBridge(BOTH_ON) as bridge:
            robot = fake(bridge)
            robot.people = {5: fake_person(5)}
            from_naoqi(lambda: robot.people_event("PeoplePerception/PopulationUpdated"))
            await wait_until(lambda: bool(bridge.people.value.people))
            await bridge.start_awareness(person_id=5)
            await bridge.set_people_perception(False)
            return bridge.awareness.value

    assert asyncio.run(run()).engaged_person_id == 5


def test_an_unknown_mode_is_refused_before_anything_reaches_the_robot():
    async def run() -> list[str]:
        async with NaoqiBridge("fake") as bridge:
            robot = fake(bridge)
            robot.commands.clear()
            with pytest.raises(ValueError, match="FullyEngaged"):
                await bridge.start_awareness(engagement_mode="Engaged")  # type: ignore[arg-type]
            with pytest.raises(ValueError, match="MoveContextually"):
                await bridge.start_awareness(tracking_mode="Body")  # type: ignore[arg-type]
            return [name for name, _ in robot.commands]

    assert asyncio.run(run()) == []


def test_the_perception_verbs_need_a_running_bridge():
    async def run() -> None:
        bridge = NaoqiBridge("fake")
        for verb in (
            lambda: bridge.set_face_detection(True),
            lambda: bridge.set_people_perception(True),
            lambda: bridge.start_awareness(),
            lambda: bridge.stop_awareness(),
        ):
            with pytest.raises(NotRunningError):
                await verb()

    asyncio.run(run())


def test_the_config_switches_apply_each_session_and_a_verbs_change_does_not_carry():
    async def run() -> list[tuple[bool, bool]]:
        bridge = NaoqiBridge(
            NaoqiBridgeConfig(
                perception=PerceptionSettings(
                    faces=PerceptionModuleSettings(enabled=True)
                )
            )
        )
        states: list[tuple[bool, bool]] = []
        async with bridge:
            states.append((bridge.faces.value.active, bridge.people.value.active))
            await bridge.set_face_detection(False)
            await bridge.set_people_perception(True)
            states.append((bridge.faces.value.active, bridge.people.value.active))
        async with bridge:
            states.append((bridge.faces.value.active, bridge.people.value.active))
        return states

    assert asyncio.run(run()) == [(True, False), (False, True), (True, False)]


def test_a_failing_subscription_is_logged_and_the_bridge_still_starts(
    caplog: pytest.LogCaptureFixture,
):
    def refuse(self: FakeNaoqiRobot, callback: Any) -> None:
        raise RuntimeError("ALFaceDetection not found")

    async def run() -> tuple[bool, bool]:
        async with NaoqiBridge(BOTH_ON) as bridge:
            return bridge.faces.value.active, bridge.people.value.active

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(FakeNaoqiRobot, "subscribe_faces", refuse)
        faces_active, people_active = asyncio.run(run())
    assert (faces_active, people_active) == (False, True)
    assert any(
        "Face detection subscription failed" in r.getMessage() for r in caplog.records
    )


def test_a_switch_naoqi_refuses_raises_command_failed():
    def refuse(self: FakeNaoqiRobot, callback: Any) -> None:
        raise RuntimeError("ALPeoplePerception not found")

    async def run() -> bool:
        async with NaoqiBridge("fake") as bridge:
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(FakeNaoqiRobot, "subscribe_people", refuse)
                with pytest.raises(CommandFailedError, match="set_people_perception"):
                    await bridge.set_people_perception(True)
            return bridge.people.value.active

    assert asyncio.run(run()) is False


# endregion
