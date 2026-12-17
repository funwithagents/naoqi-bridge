"""Awareness (specs/awareness.md): the report, the verbs, the config block and when
an engagement ends, on the fake robot acting as Naoqi."""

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
    NaoqiBridge,
    NaoqiBridgeConfig,
    NotRunningError,
    PerceptionModuleSettings,
    PerceptionSettings,
    StateSettings,
)
from naoqi_bridge.fake_robot import FakeNaoqiRobot, fake_person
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


# region The report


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

# region Verbs, config and the session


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
        "set_awareness_modes",  # and the modes it found, which Naoqi keeps stopped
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
        state=StateSettings(
            awareness=AwarenessSettings(
                enabled=True,
                engagement_mode="SemiEngaged",
                tracking_mode="BodyRotation",
            )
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
    # its modes, and puts them back at stop, leaving it running.
    config = NaoqiBridgeConfig(
        state=StateSettings(awareness=AwarenessSettings(enabled=True))
    )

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
    assert awareness_calls(robot) == [
        "start_awareness",
        "start_awareness",
        "start_awareness",
    ]
    assert robot.awareness == AwarenessRead(True, "SemiEngaged", "Head")


def test_the_config_stops_awareness_found_running_and_stop_restarts_it():
    config = NaoqiBridgeConfig(
        state=StateSettings(awareness=AwarenessSettings(enabled=False))
    )

    async def run() -> tuple[AwarenessReport, FakeNaoqiRobot]:
        with pytest.MonkeyPatch.context() as patch:
            init = FakeNaoqiRobot.__init__

            def running_already(self: FakeNaoqiRobot, *args: Any, **kw: Any) -> None:
                init(self, *args, **kw)
                self.awareness = AwarenessRead(True, "SemiEngaged", "Head")

            patch.setattr(FakeNaoqiRobot, "__init__", running_already)
            async with NaoqiBridge(config) as bridge:
                during = bridge.awareness.value
                robot = fake(bridge)
        return during, robot

    during, robot = asyncio.run(run())
    assert not during.running
    assert awareness_calls(robot) == ["stop_awareness", "start_awareness"]
    assert robot.awareness == AwarenessRead(True, "SemiEngaged", "Head")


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


def test_the_awareness_verbs_need_a_running_bridge():
    async def run() -> None:
        bridge = NaoqiBridge("fake")
        for verb in (bridge.start_awareness, bridge.stop_awareness):
            with pytest.raises(NotRunningError):
                await verb()

    asyncio.run(run())


# endregion
