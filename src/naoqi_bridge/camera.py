"""Camera feeds: ``CameraFeed`` / ``CameraFrame``, one reader per robot camera
(specs/camera.md), and ``DepthCameraFeed`` / ``DepthFrame``, a Pepper's depth sensor
(specs/depth_camera.md).

``ALVideoDevice`` is pulled, not pushed: a feed holds its camera's one subscription
and a task that pulls it at the configured rate, publishing each new frame (a new
Naoqi timestamp) with the camera's pose, read in the same pull. A frame is a state
where only the latest matters, so a feed publishes through an ``Observable``: a
consumer slower than the camera sees fewer frames and never falls behind. The colour
and depth feeds share that machinery (``_PulledFeed``) and differ in what they
subscribe, read and publish.
"""

from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from .errors import BridgeError, NotRunningError
from .observable import Observable

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    import numpy as np
    import numpy.typing as npt

    from .config import CameraStream, DepthCameraStream
    from .robot import Camera, CameraRead, DepthCameraRead, NaoqiRobot

__all__ = [
    "CAMERA_DOWN_S",
    "CameraFeed",
    "CameraFrame",
    "DepthCameraFeed",
    "DepthFrame",
]

_logger = logging.getLogger(__name__)

# How long a camera may fail every read, or serve no new frame, before the feed warns
# (specs/camera.md "The feed"). Read at run time, so tests can shorten it.
CAMERA_DOWN_S = 5.0


@dataclass(frozen=True)
class CameraFrame:
    """One published frame (specs/camera.md "The frame")."""

    frame_id: int  # 1, 2, 3, … per feed — the key a result is matched on
    ts: float  # time.monotonic() when the bridge received the frame
    camera: Camera
    width: int
    height: int
    data: bytes = field(repr=False)  # BGR, 3 bytes per pixel, row-major
    naoqi_ts: float  # Naoqi's capture timestamp, seconds on the robot's clock
    # A row-major 4x4: camera -> FRAME_ROBOT, read with the frame.
    camera_transform: tuple[float, ...]
    fov: tuple[float, float]  # horizontal and vertical field of view, radians

    @property
    def image(self) -> npt.NDArray[np.uint8]:
        """``(height, width, 3)`` BGR, a read-only view of ``data`` (no copy)."""
        import numpy as np  # here: only a consumer of arrays pays for the import

        array = np.frombuffer(self.data, np.uint8).reshape(self.height, self.width, 3)
        array.flags.writeable = False
        return array


@dataclass(frozen=True)
class DepthFrame:
    """One published depth frame (specs/depth_camera.md "The frame"). No ``image``: a
    consumer of pictures never takes it for one."""

    frame_id: int  # 1, 2, 3, … on the depth feed, counting on across sessions
    ts: float  # time.monotonic() when the bridge received the frame
    width: int
    height: int
    # uint16 little-endian, millimetres along the optical axis, 0 = no reading.
    data: bytes = field(repr=False)
    naoqi_ts: float  # Naoqi's capture timestamp, seconds on the robot's clock
    # A row-major 4x4: sensor -> FRAME_ROBOT, read with the frame.
    camera_transform: tuple[float, ...]
    fov: tuple[float, float]  # horizontal and vertical field of view, radians

    @property
    def depth(self) -> npt.NDArray[np.uint16]:
        """``(height, width)`` millimetres, a read-only view of ``data`` (no copy)."""
        import numpy as np  # here: only a consumer of arrays pays for the import

        array = np.frombuffer(self.data, "<u2").reshape(self.height, self.width)
        array.flags.writeable = False
        return array


class _Read(Protocol):
    """What the pull needs of a seam read: the frame's capture time."""

    @property
    def naoqi_ts(self) -> float: ...


class _Settings(Protocol):
    @property
    def fps(self) -> int: ...


class _PulledFeed[F, R: _Read, S: _Settings](ABC):
    """One pulled camera (specs/camera.md "The feed"): its subscription, the task that
    pulls it, and the newest frame on an ``Observable``. A subclass says how to
    subscribe, read and unsubscribe on the robot, and how to build its frame ``F`` from
    a read ``R``; ``label`` names the camera in logs and errors, ``config_key`` the
    switch that enables it."""

    def __init__(self, *, label: str, config_key: str, enabled: bool) -> None:
        self._label = label
        self._config_key = config_key
        self._enabled = enabled
        self._frames: Observable[F | None] = Observable(None)
        self._published = 0
        self._robot: NaoqiRobot | None = None
        self._task: asyncio.Task[None] | None = None

    # --- what a subclass says ---

    @abstractmethod
    def _subscribe(self, robot: NaoqiRobot, settings: S) -> None: ...

    @abstractmethod
    def _read(self, robot: NaoqiRobot) -> R | None: ...

    @abstractmethod
    def _unsubscribe(self, robot: NaoqiRobot) -> None: ...

    @abstractmethod
    def _frame(self, read: R, frame_id: int, ts: float) -> F: ...

    # --- state ---

    @property
    def enabled(self) -> bool:
        """Whether the bridge config enables this camera."""
        return self._enabled

    @property
    def running(self) -> bool:
        return self._robot is not None

    @property
    def published_count(self) -> int:
        """Frames published, ever, on this feed — the last ``frame_id``."""
        return self._published

    def latest(self) -> F | None:
        """The newest frame; ``None`` before the session's first and outside one."""
        return self._frames.value

    # --- lifecycle (the bridge's) ---

    async def start(self, robot: NaoqiRobot, settings: S) -> None:
        """Subscribe the camera on ``robot`` and start pulling it. A no-op while
        running."""
        if self._robot is not None:
            return
        await asyncio.to_thread(self._subscribe, robot, settings)
        self._robot = robot
        self._task = asyncio.create_task(
            self._pull(robot, settings.fps), name=f"camera-{self._label}"
        )

    async def stop(self) -> None:
        """Stop pulling, end every ``frames()``, reset ``latest()`` to ``None`` and
        unsubscribe the camera. A no-op on a feed that is not running."""
        robot, self._robot = self._robot, None
        if robot is None:
            return
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._frames.set(None)
        try:
            await asyncio.to_thread(self._unsubscribe, robot)
        except Exception:
            _logger.exception("%s camera: unsubscribing failed", self._label)

    # --- consumers ---

    def frames(self) -> AsyncIterator[F]:
        """Each frame published from the first ``async for`` on, latest-wins; ends
        when the session stops. ``BridgeError`` when the camera is disabled,
        ``NotRunningError`` outside a session, both raised here."""
        self._check()
        return self._follow()

    async def wait_for(self, predicate: Callable[[F], bool]) -> F:
        """The newest frame if it satisfies ``predicate``, else the first published
        one that does. ``NotRunningError`` if the session stops first."""
        self._check()
        latest = self._frames.value
        if latest is not None and predicate(latest):
            return latest
        async for frame in self._follow():
            if predicate(frame):
                return frame
        raise NotRunningError(f"the {self._label} camera feed stopped")

    def _check(self) -> None:
        if not self._enabled:
            raise BridgeError(
                f"the {self._label} camera is disabled ({self._config_key}.enabled)"
            )
        if self._robot is None:
            raise NotRunningError("the bridge is not running; call start() first")

    async def _follow(self) -> AsyncIterator[F]:
        if self._robot is None:  # stopped before the first ``async for``
            return
        async for frame in self._frames.changes():
            if frame is None:  # the session stopped
                return
            yield frame

    # --- the pull ---

    async def _pull(self, robot: NaoqiRobot, fps: int) -> None:
        """Pull the camera every ``1 / fps`` s, on the loop's clock from the start, and
        publish each frame with a new Naoqi timestamp."""
        loop = asyncio.get_running_loop()
        period = 1.0 / fps
        started = loop.time()
        tick = 0
        last_naoqi_ts: float | None = None
        failing_since: float | None = None
        warned_failing = False
        fresh_at = started  # when the last new frame came (or the pull started)
        warned_stale = False
        while True:
            try:
                read = await asyncio.to_thread(self._read, robot)
            except Exception:
                now = loop.time()
                _logger.debug("%s camera: read failed", self._label, exc_info=True)
                if failing_since is None:
                    failing_since = now
                elif not warned_failing and now - failing_since >= CAMERA_DOWN_S:
                    warned_failing = True
                    _logger.warning(
                        "%s camera: every read has failed for %.0f s; keeping the "
                        "last frame and retrying",
                        self._label,
                        now - failing_since,
                    )
            else:
                now = loop.time()
                if warned_failing:
                    _logger.info("%s camera: reads work again", self._label)
                failing_since, warned_failing = None, False
                if read is not None and read.naoqi_ts != last_naoqi_ts:
                    last_naoqi_ts = read.naoqi_ts
                    fresh_at, warned_stale = now, False
                    self._published += 1
                    self._frames.set(
                        self._frame(read, self._published, time.monotonic())
                    )
                elif not warned_stale and now - fresh_at >= CAMERA_DOWN_S:
                    warned_stale = True
                    _logger.warning(
                        "%s camera: no new frame for %.0f s; Naoqi serves the camera "
                        "but nothing feeds it",
                        self._label,
                        now - fresh_at,
                    )
            # The next tick on the grid: a slow read shortens the wait, never drifts
            # it. A read that overran its period is followed at once and the grid
            # restarts there: over a slow link (a Pepper's Wi-Fi, 0.1 s a QVGA read)
            # the feed keeps the rate the link allows instead of halving it, and the
            # reads still start at least a period apart.
            tick += 1
            now = loop.time()
            if now >= started + tick * period:
                started, tick = now, 0
            else:
                await asyncio.sleep(started + tick * period - now)


class CameraFeed(_PulledFeed[CameraFrame, "CameraRead", "CameraStream"]):
    """One colour camera's reader (specs/camera.md "The feed").

    The bridge calls ``start()`` / ``stop()``; consumers read ``latest()`` from any
    thread or follow ``frames()``. ``frame_id`` counts on across sessions.
    """

    def __init__(self, camera: Camera, *, enabled: bool = False) -> None:
        super().__init__(
            label=camera, config_key=f"streams.cameras.{camera}", enabled=enabled
        )
        self._camera: Camera = camera

    @property
    def camera(self) -> Camera:
        return self._camera

    def _subscribe(self, robot: NaoqiRobot, settings: CameraStream) -> None:
        robot.subscribe_camera(self._camera, settings.resolution, settings.fps)

    def _read(self, robot: NaoqiRobot) -> CameraRead | None:
        return robot.read_camera(self._camera)

    def _unsubscribe(self, robot: NaoqiRobot) -> None:
        robot.unsubscribe_camera(self._camera)

    def _frame(self, read: CameraRead, frame_id: int, ts: float) -> CameraFrame:
        return CameraFrame(
            frame_id=frame_id,
            ts=ts,
            camera=self._camera,
            width=read.width,
            height=read.height,
            data=read.data,
            naoqi_ts=read.naoqi_ts,
            camera_transform=read.transform,
            fov=read.fov,
        )


class DepthCameraFeed(_PulledFeed[DepthFrame, "DepthCameraRead", "DepthCameraStream"]):
    """The depth camera's reader (specs/depth_camera.md "The feed"): the colour feed's
    contract, with ``DepthFrame``s."""

    def __init__(self, *, enabled: bool = False) -> None:
        super().__init__(
            label="depth", config_key="streams.depth_camera", enabled=enabled
        )

    def _subscribe(self, robot: NaoqiRobot, settings: DepthCameraStream) -> None:
        robot.subscribe_depth_camera(settings.resolution, settings.fps)

    def _read(self, robot: NaoqiRobot) -> DepthCameraRead | None:
        return robot.read_depth_camera()

    def _unsubscribe(self, robot: NaoqiRobot) -> None:
        robot.unsubscribe_depth_camera()

    def _frame(self, read: DepthCameraRead, frame_id: int, ts: float) -> DepthFrame:
        return DepthFrame(
            frame_id=frame_id,
            ts=ts,
            width=read.width,
            height=read.height,
            data=read.data,
            naoqi_ts=read.naoqi_ts,
            camera_transform=read.transform,
            fov=read.fov,
        )
