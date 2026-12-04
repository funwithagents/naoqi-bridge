"""Perception: the faces in view, the people present, the person awareness follows.

Specified by [specs/perception.md](../../specs/perception.md). ``Perception`` owns the
three observables the bridge exposes (``bridge.faces``, ``bridge.people``,
``bridge.awareness``) and turns what Naoqi's ``ALFaceDetection``,
``ALPeoplePerception`` and ``ALBasicAwareness`` publish into their reports: Naoqi's
callbacks arrive on Naoqi's threads and are applied on the bridge's loop.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from .observable import CHANGE_HISTORY, Observable

if TYPE_CHECKING:
    from .config import PerceptionSettings
    from .robot import (
        AwarenessKey,
        AwarenessRead,
        Camera,
        NaoqiRobot,
        PeopleKey,
        PersonRead,
    )

__all__ = [
    "FACE_HEIGHT_M",
    "AwarenessReport",
    "Face",
    "FaceReport",
    "PeopleReport",
    "Perception",
    "PerceptionSource",
    "Person",
    "PersonDeparture",
    "parse_face_detected",
]

logger = logging.getLogger(__name__)

# Where a report's data comes from: Naoqi's modules today; a client's own perception
# later (specs/perception.md "Sources").
type PerceptionSource = Literal["naoqi"]

_CAMERAS: dict[int, Camera] = {0: "top", 1: "bottom"}

# The real height of what a face's angular height spans (brow to chin and a little more),
# m: what turns `size_y` into a distance, as NAOqi's people perception does from a face.
FACE_HEIGHT_M = 0.20


def face_distance(size_y: float) -> float:
    """How far a face of angular height ``size_y`` (rad) is from the camera, m, for a
    face `FACE_HEIGHT_M` tall."""
    return FACE_HEIGHT_M / (2.0 * math.tan(max(size_y, 1e-4) / 2.0))


# region Reports


@dataclass(frozen=True)
class Face:
    """A face in the camera's image, as ALFaceDetection reports it."""

    face_id: int
    alpha: float  # horizontal angle of the face's centre in the camera's frame, rad, + left
    beta: float  # vertical angle, rad, + down
    size_x: float  # angular width, rad
    size_y: float  # angular height, rad
    # from the camera along its line of sight, m: estimated from `size_y` for a face
    # FACE_HEIGHT_M tall, so a child's face or a turned head reads farther or nearer
    distance: float
    identity: str | None = None  # the label the face was learnt under, when recognised
    score: float = 0.0  # the recognition score behind `identity`


@dataclass(frozen=True)
class FaceReport:
    """The faces in view now (specs/perception.md "The faces")."""

    faces: tuple[Face, ...]
    ts: float  # time.monotonic() when received; 0.0 before any
    naoqi_ts: float  # Naoqi's timestamp of the image, s on the robot's clock
    camera: Camera | None
    camera_pose: tuple[
        float, ...
    ]  # (x, y, z, wx, wy, wz) in FRAME_ROBOT; () before any
    active: bool  # face detection runs for the bridge; False is "unknown", not "nobody"
    source: PerceptionSource = "naoqi"


@dataclass(frozen=True)
class Person:
    """Someone present, as ALPeoplePerception reports them."""

    person_id: int
    visible: bool
    distance: float  # m, from the robot's camera
    yaw: float  # rad
    pitch: float  # rad
    position_robot: tuple[float, float, float]  # the head, FRAME_ROBOT, m
    position_world: tuple[float, float, float]  # the head, FRAME_WORLD, m
    present_since: float  # s
    not_seen_since: float  # s
    face_detected: bool
    real_height: float  # m
    identity: str | None = None  # who they are, when known


class PersonDeparture(NamedTuple):
    person_id: int
    reason: Literal["left", "reset", "stopped"]


@dataclass(frozen=True)
class PeopleReport:
    """Who is in front of the robot, and who arrived or left (specs/perception.md
    "The people")."""

    people: tuple[Person, ...]  # by person_id
    arrived: tuple[int, ...]  # ids that joined `people` on this report
    left: tuple[PersonDeparture, ...]  # people who left on this report
    identified: tuple[int, ...]  # people whose identity became known on this report
    ts: float  # time.monotonic() of the read; 0.0 before any
    active: bool  # people perception runs for the bridge; False is "unknown"
    source: PerceptionSource = "naoqi"


@dataclass(frozen=True)
class AwarenessReport:
    """Basic awareness: whether it runs, its modes, whom the bridge asked it to engage
    and whom it follows (specs/perception.md "Basic awareness")."""

    running: bool  # as Naoqi answered at the session's start and after each verb
    engagement_mode: str | None  # Naoqi's name; None before a read
    tracking_mode: str | None
    engaged_person_id: int | None  # whom start_awareness asked for; None: automatic
    tracked_person_id: int | None  # whom awareness follows (HumanTracked); None: nobody
    ts: float  # time.monotonic() of the last change; 0.0 before any
    active: bool  # the bridge listens to awareness (inside a session)


NO_FACES = FaceReport((), 0.0, 0.0, None, (), active=False)
NO_PEOPLE = PeopleReport((), (), (), (), 0.0, active=False)
NO_AWARENESS = AwarenessReport(False, None, None, None, None, 0.0, active=False)

# endregion


def parse_face_detected(
    value: Any,
) -> tuple[tuple[Face, ...], float, Camera | None, tuple[float, ...]]:
    """``FaceDetected``'s value as (faces, Naoqi's timestamp, camera, camera pose in
    FRAME_ROBOT); Naoqi's empty value is no faces. Raises ``ValueError`` on a value that
    isn't Naoqi's format."""
    if not value:
        return (), 0.0, None, ()
    try:
        stamp, infos, _pose_torso, pose_robot, camera_id = value[:5]
        if not isinstance(infos, list | tuple) or len(pose_robot) != 6:
            raise TypeError("no list of faces, or no 6D camera pose")
        faces: list[Face] = []
        for info in infos:
            # A FaceInfo is [ShapeInfo, ExtraInfo]; the last item, the time-filtered
            # recognition summary, is [] or [code, ...] and has no ShapeInfo list.
            if not (
                isinstance(info, list | tuple)
                and info
                and isinstance(info[0], list | tuple)
            ):
                continue
            shape, extra = info[0], info[1]
            label = extra[2] if len(extra) > 2 else ""
            faces.append(
                Face(
                    face_id=int(extra[0]),
                    alpha=float(shape[1]),
                    beta=float(shape[2]),
                    size_x=float(shape[3]),
                    size_y=float(shape[4]),
                    distance=face_distance(float(shape[4])),
                    identity=label if isinstance(label, str) and label else None,
                    score=float(extra[1]) if len(extra) > 1 else 0.0,
                )
            )
        naoqi_ts = float(stamp[0]) + float(stamp[1]) / 1e6
        pose = tuple(float(x) for x in pose_robot)
        camera = _CAMERAS.get(int(camera_id))
    except (TypeError, ValueError, IndexError) as e:
        raise ValueError(f"not a FaceDetected value: {value!r}") from e
    return tuple(sorted(faces, key=lambda f: f.face_id)), naoqi_ts, camera, pose


def _person(read: PersonRead, identity: str | None) -> Person:
    return Person(
        person_id=read.person_id,
        visible=read.visible,
        distance=read.distance,
        yaw=read.yaw,
        pitch=read.pitch,
        position_robot=read.position_robot,
        position_world=read.position_world,
        present_since=read.present_since,
        not_seen_since=read.not_seen_since,
        face_detected=read.face_detected,
        real_height=read.real_height,
        identity=identity,
    )


class Perception:
    """The bridge's perception: three observables, fed by Naoqi's modules while a
    session runs (specs/perception.md)."""

    def __init__(self) -> None:
        self.faces: Observable[FaceReport] = Observable(
            NO_FACES, history=CHANGE_HISTORY
        )
        self.people: Observable[PeopleReport] = Observable(
            NO_PEOPLE, history=CHANGE_HISTORY
        )
        self.awareness: Observable[AwarenessReport] = Observable(
            NO_AWARENESS, history=CHANGE_HISTORY
        )
        self._robot: NaoqiRobot | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._faces_on = False
        self._people_on = False
        self._awareness_on = False
        # The people of the last read, by id; a read in flight, one more wanted after
        # it, and a PopulationReset not yet read.
        self._present: dict[int, Person] = {}
        self._reader: asyncio.Task[None] | None = None
        self._read_again = False
        self._reset_pending = False
        # Awareness has followed the person engaged since the request: from then on,
        # following someone else ends the engagement.
        self._engaged_followed = False

    @property
    def faces_on(self) -> bool:
        return self._faces_on

    @property
    def people_on(self) -> bool:
        return self._people_on

    # region Lifecycle

    async def start(self, robot: NaoqiRobot, settings: PerceptionSettings) -> None:
        """Follow awareness, then subscribe the modules ``settings`` enables; a failure
        is logged and leaves that observable inactive."""
        self._robot = robot
        self._loop = asyncio.get_running_loop()
        try:
            await asyncio.to_thread(robot.subscribe_awareness, self._on_awareness)
        except Exception:
            logger.warning(
                "Awareness subscription failed; awareness stays inactive", exc_info=True
            )
        else:
            self._awareness_on = True
            self.awareness.set(replace(NO_AWARENESS, ts=time.monotonic(), active=True))
            await self.refresh_awareness(None)
        for enabled, switch, what in (
            (settings.faces.enabled, self.set_faces, "Face detection"),
            (settings.people.enabled, self.set_people, "People perception"),
        ):
            if not enabled:
                continue
            try:
                await switch(True)
            except Exception:
                logger.warning(
                    "%s subscription failed; it stays inactive", what, exc_info=True
                )

    async def stop(self) -> None:
        """Unsubscribe everything and publish the inactive values; a failing step is
        logged, the others still run."""
        robot = self._robot
        if robot is None:
            return
        for switch, what in ((self.set_faces, "faces"), (self.set_people, "people")):
            try:
                await switch(False)
            except Exception:
                logger.exception("Unsubscribing the %s failed", what)
        if self._awareness_on:
            self._awareness_on = False
            try:
                await asyncio.to_thread(robot.unsubscribe_awareness)
            except Exception:
                logger.exception("Unsubscribing awareness failed")
        self.awareness.set(replace(NO_AWARENESS, ts=time.monotonic()))
        self._robot = None
        self._loop = None

    def _connected(self) -> NaoqiRobot:
        if self._robot is None:
            raise RuntimeError("perception is not started")
        return self._robot

    # endregion

    # region Faces

    async def set_faces(self, enabled: bool) -> None:
        robot = self._connected()
        if enabled == self._faces_on:
            return
        if enabled:
            await asyncio.to_thread(robot.subscribe_faces, self._on_faces)
            self._faces_on = True
            self.faces.set(replace(NO_FACES, ts=time.monotonic(), active=True))
            return
        self._faces_on = False
        try:
            await asyncio.to_thread(robot.unsubscribe_faces)
        finally:
            self.faces.set(replace(NO_FACES, ts=time.monotonic()))

    def _on_faces(self, value: Any) -> None:
        """Naoqi's FaceDetected callback, on Naoqi's thread."""
        self._marshal(self._apply_faces, value)

    def _apply_faces(self, value: Any) -> None:
        if not self._faces_on:
            return
        try:
            faces, naoqi_ts, camera, pose = parse_face_detected(value)
        except ValueError:
            logger.debug("Ignored a FaceDetected value", exc_info=True)
            return
        current = self.faces.value
        report = FaceReport(
            faces, time.monotonic(), naoqi_ts, camera, pose, active=True
        )
        if [(f.face_id, f.identity) for f in faces] != [
            (f.face_id, f.identity) for f in current.faces
        ]:
            self.faces.set(report)
        else:
            self.faces.update(report)

    # endregion

    # region People

    async def set_people(self, enabled: bool) -> None:
        robot = self._connected()
        if enabled == self._people_on:
            return
        if enabled:
            await asyncio.to_thread(robot.subscribe_people, self._on_people)
            self._people_on = True
            self.people.set(replace(NO_PEOPLE, ts=time.monotonic(), active=True))
            self._schedule_read()  # whoever Naoqi already holds
            return
        self._people_on = False
        reader, self._reader = self._reader, None
        if reader is not None:
            reader.cancel()
        try:
            await asyncio.to_thread(robot.unsubscribe_people)
        finally:
            left = tuple(PersonDeparture(i, "stopped") for i in sorted(self._present))
            self._present = {}
            self._read_again = self._reset_pending = False
            self.people.set(replace(NO_PEOPLE, left=left, ts=time.monotonic()))

    def _on_people(self, key: PeopleKey, value: Any) -> None:
        """Naoqi's population callback, on Naoqi's thread."""
        self._marshal(self._people_event, key)

    def _people_event(self, key: PeopleKey) -> None:
        if not self._people_on:
            return
        if key == "PeoplePerception/PopulationReset":
            self._reset_pending = True
        self._schedule_read()

    def _schedule_read(self) -> None:
        """Read the population now, or once more after the read in flight."""
        if self._reader is not None and not self._reader.done():
            self._read_again = True
            return
        self._reader = asyncio.ensure_future(self._read_population())

    async def _read_population(self) -> None:
        robot = self._connected()
        while True:
            self._read_again = False
            reset, self._reset_pending = self._reset_pending, False
            try:
                reads = await asyncio.to_thread(robot.read_people)
            except Exception:
                logger.debug("Reading the population failed", exc_info=True)
                reads = None
            if not self._people_on:
                return
            if reads is not None:
                self._apply_people(reads, reset)
            if not self._read_again:
                return

    def _apply_people(self, reads: list[PersonRead], reset: bool) -> None:
        previous = self._present
        people = {
            r.person_id: _person(
                r, previous[r.person_id].identity if r.person_id in previous else None
            )
            for r in reads
        }
        arrived = tuple(sorted(set(people) - set(previous)))
        reason: Literal["left", "reset"] = "reset" if reset else "left"
        left = tuple(
            PersonDeparture(i, reason) for i in sorted(set(previous) - set(people))
        )
        self._present = people
        report = PeopleReport(
            tuple(people[i] for i in sorted(people)),
            arrived,
            left,
            (),
            time.monotonic(),
            active=True,
        )
        if arrived or left:
            self.people.set(report)
        else:
            self.people.update(report)
        engaged = self.awareness.value.engaged_person_id
        if engaged is not None and any(d.person_id == engaged for d in left):
            self._end_engagement()

    # endregion

    # region Awareness

    async def refresh_awareness(self, engaged: int | None) -> None:
        """Read awareness's state from Naoqi and publish it with ``engaged``, whom the
        bridge asked for; a read that fails is logged and keeps the last state. Stopped,
        it follows nobody, which Naoqi may not report."""
        robot = self._connected()
        try:
            read: AwarenessRead | None = await asyncio.to_thread(robot.read_awareness)
        except Exception:
            logger.warning("Reading basic awareness's state failed", exc_info=True)
            read = None
        if not self._awareness_on:
            return
        current = self.awareness.value
        running = read.running if read is not None else current.running
        engaged = engaged if running else None
        self._engaged_followed = (
            engaged is not None and current.tracked_person_id == engaged
        )
        report = AwarenessReport(
            running=running,
            engagement_mode=read.engagement_mode if read else current.engagement_mode,
            tracking_mode=read.tracking_mode if read else current.tracking_mode,
            engaged_person_id=engaged,
            tracked_person_id=current.tracked_person_id if running else None,
            ts=time.monotonic(),
            active=True,
        )
        if replace(report, ts=current.ts) != current:
            self.awareness.set(report)

    def _on_awareness(self, key: AwarenessKey, value: Any) -> None:
        """Naoqi's awareness callback, on Naoqi's thread."""
        self._marshal(self._apply_awareness, key, value)

    def _apply_awareness(self, key: AwarenessKey, value: Any) -> None:
        if not self._awareness_on:
            return
        tracked: int | None = None
        if key == "ALBasicAwareness/HumanTracked":
            try:
                tracked = int(value)
            except (TypeError, ValueError):
                return
            if tracked < 0:
                tracked = None
        current = self.awareness.value
        engaged = current.engaged_person_id
        if engaged is not None and tracked is not None:
            if tracked == engaged:
                self._engaged_followed = True
            elif self._engaged_followed:  # awareness moved on to someone else
                engaged = None
                self._engaged_followed = False
        if tracked != current.tracked_person_id or engaged != current.engaged_person_id:
            self.awareness.set(
                replace(
                    current,
                    tracked_person_id=tracked,
                    engaged_person_id=engaged,
                    ts=time.monotonic(),
                )
            )

    def _end_engagement(self) -> None:
        """The person engaged is gone: awareness no longer holds them."""
        self._engaged_followed = False
        current = self.awareness.value
        if self._awareness_on and current.engaged_person_id is not None:
            self.awareness.set(
                replace(current, engaged_person_id=None, ts=time.monotonic())
            )

    # endregion

    def _marshal(self, apply: Any, *args: Any) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(apply, *args)
        except RuntimeError:  # the loop is closed: the session is over
            pass
