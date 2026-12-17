"""Awareness: whether Naoqi's basic awareness runs, its modes, the person it follows.

Specified by [specs/awareness.md](../../specs/awareness.md). ``Awareness`` owns the
``bridge.awareness`` observable: it follows ``ALBasicAwareness`` while a session runs,
reads its state back after each verb, and ends an engagement when the person engaged
leaves or awareness moves on to someone else. Naoqi's callbacks arrive on Naoqi's
threads and are applied on the bridge's loop.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from .observable import CHANGE_HISTORY, Observable

if TYPE_CHECKING:
    from collections.abc import Iterable

    from .robot import AwarenessKey, AwarenessRead, NaoqiRobot

__all__ = ["NO_AWARENESS", "Awareness", "AwarenessReport"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AwarenessReport:
    """Basic awareness: whether it runs, its modes, whom the bridge asked it to engage
    and whom it follows (specs/awareness.md)."""

    running: bool  # as Naoqi answered at the session's start and after each verb
    engagement_mode: str | None  # Naoqi's name; None before a read
    tracking_mode: str | None
    engaged_person_id: int | None  # whom start_awareness asked for; None: automatic
    tracked_person_id: int | None  # whom awareness follows (HumanTracked); None: nobody
    ts: float  # time.monotonic() of the last change; 0.0 before any
    active: bool  # the bridge listens to awareness (inside a session)


NO_AWARENESS = AwarenessReport(False, None, None, None, None, 0.0, active=False)


class Awareness:
    """The bridge's view of basic awareness: one observable, fed by
    ``ALBasicAwareness`` while a session runs (specs/awareness.md)."""

    def __init__(self) -> None:
        self.report: Observable[AwarenessReport] = Observable(
            NO_AWARENESS, history=CHANGE_HISTORY
        )
        self._robot: NaoqiRobot | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._on = False
        # Awareness has followed the person engaged since the request: from then on,
        # following someone else ends the engagement.
        self._engaged_followed = False

    # region Lifecycle

    async def start(self, robot: NaoqiRobot) -> None:
        """Follow awareness and read its state; a failed subscription is logged and
        leaves the report inactive."""
        self._robot = robot
        self._loop = asyncio.get_running_loop()
        try:
            await asyncio.to_thread(robot.subscribe_awareness, self._on_awareness)
        except Exception:
            logger.warning(
                "Awareness subscription failed; awareness stays inactive", exc_info=True
            )
            return
        self._on = True
        self.report.set(replace(NO_AWARENESS, ts=time.monotonic(), active=True))
        await self.refresh(None)

    async def stop(self) -> None:
        """Stop following awareness and publish the inactive value; awareness itself
        keeps running or not, as the session left it."""
        robot = self._robot
        if robot is None:
            return
        if self._on:
            self._on = False
            try:
                await asyncio.to_thread(robot.unsubscribe_awareness)
            except Exception:
                logger.exception("Unsubscribing awareness failed")
        self._engaged_followed = False
        self.report.set(replace(NO_AWARENESS, ts=time.monotonic()))
        self._robot = None
        self._loop = None

    # endregion

    async def refresh(self, engaged: int | None) -> None:
        """Read awareness's state from Naoqi and publish it with ``engaged``, whom the
        bridge asked for; a read that fails is logged and keeps the last state. Stopped,
        it follows nobody, which Naoqi may not report. A no-op when awareness isn't
        followed (a robot without it, a session stopped)."""
        robot = self._robot
        if robot is None:
            return
        try:
            read: AwarenessRead | None = await asyncio.to_thread(robot.read_awareness)
        except Exception:
            logger.warning("Reading basic awareness's state failed", exc_info=True)
            read = None
        if not self._on:
            return
        current = self.report.value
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
            self.report.set(report)

    def people_left(self, person_ids: Iterable[int]) -> None:
        """People left (not people perception stopping): the person engaged among them
        ends the engagement, as awareness no longer holds them. On the loop."""
        engaged = self.report.value.engaged_person_id
        if engaged is not None and engaged in set(person_ids):
            self._end_engagement()

    def _on_awareness(self, key: AwarenessKey, value: Any) -> None:
        """Naoqi's awareness callback, on Naoqi's thread."""
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._apply_awareness, key, value)
        except RuntimeError:  # the loop is closed: the session is over
            pass

    def _apply_awareness(self, key: AwarenessKey, value: Any) -> None:
        if not self._on:
            return
        tracked: int | None = None
        if key == "ALBasicAwareness/HumanTracked":
            try:
                tracked = int(value)
            except (TypeError, ValueError):
                return
            if tracked < 0:
                tracked = None
        current = self.report.value
        engaged = current.engaged_person_id
        if engaged is not None and tracked is not None:
            if tracked == engaged:
                self._engaged_followed = True
            elif self._engaged_followed:  # awareness moved on to someone else
                engaged = None
                self._engaged_followed = False
        if tracked != current.tracked_person_id or engaged != current.engaged_person_id:
            self.report.set(
                replace(
                    current,
                    tracked_person_id=tracked,
                    engaged_person_id=engaged,
                    ts=time.monotonic(),
                )
            )

    def _end_engagement(self) -> None:
        self._engaged_followed = False
        current = self.report.value
        if self._on and current.engaged_person_id is not None:
            self.report.set(
                replace(current, engaged_person_id=None, ts=time.monotonic())
            )
