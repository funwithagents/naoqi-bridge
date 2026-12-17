"""The robot's state: what the bridge sets, reads and puts back (specs/state.md).

``RobotState`` is what ``bridge.read_state()`` returns. ``StateTarget`` is a state to
reach, each field ``None`` to leave it: the config's ``state`` block at ``start()``
(with Autonomous Life disabled, which only the bridge sets), the state read before the
first behavior, the state found at ``start()``.
``apply_state`` reaches one in "The order of a change", setting only what differs; it
blocks, and the bridge runs it in a thread.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .config import BREATH_LEAVES, StateChange
from .robot import AwarenessRead, NaoqiRobot, StateRead

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = [
    "POSTURE_MAX_TRIES",
    "POSTURE_SPEED",
    "Applied",
    "RobotState",
    "StateTarget",
    "apply_state",
    "breath_leaves",
]

logger = logging.getLogger(__name__)

POSTURE_SPEED = 0.8
POSTURE_MAX_TRIES = 3

# The breathing groups NAOqi takes, as views over the four leaves the state holds.
_BREATH_GROUPS: dict[str, tuple[str, ...]] = {
    "Body": BREATH_LEAVES,
    "Arms": ("LArm", "RArm"),
}


def breath_leaves(chain: str) -> tuple[str, ...]:
    """The leaves a breathing chain covers: ``Body`` all four, ``Arms`` both arms, a
    leaf itself."""
    return _BREATH_GROUPS.get(chain, (chain,))


@dataclass(frozen=True)
class RobotState:
    """The robot's state (specs/state.md "Verbs"): as NAOqi answers it, each field
    ``None`` when its read failed, an ability ``None`` when the robot lacks it; the
    eyes the last colour the bridge set, ``None`` when it set none."""

    autonomous_life: str | None
    awake: bool | None
    posture: str | None
    posture_family: str | None
    breathing: Mapping[str, bool | None]  # Head, LArm, RArm, Legs
    awareness: AwarenessRead | None  # running, engagement_mode, tracking_mode
    abilities: Mapping[str, bool | None]
    leds: Mapping[str, str | None]  # eyes
    language: str | None
    volume: int | None

    @classmethod
    def from_read(cls, read: StateRead, eyes: str | None) -> RobotState:
        return cls(
            autonomous_life=read.autonomous_life,
            awake=read.awake,
            posture=read.posture,
            posture_family=read.posture_family,
            breathing=dict(read.breathing),
            awareness=read.awareness,
            abilities=dict(read.abilities),
            leds={"eyes": eyes},
            language=read.language,
            volume=read.volume,
        )


@dataclass
class StateTarget:
    """A state to reach; ``None`` (or a key left out) leaves a field as found."""

    # Set by the bridge alone: disabled at start, put back at stop (specs/state.md
    # "Autonomous Life"); never by a ``StateChange``.
    autonomous_life: str | None = None
    awake: bool | None = None
    posture: str | None = None
    # Compared by family when known (specs/state.md "What the state holds").
    posture_family: str | None = None
    breathing: dict[str, bool] = field(default_factory=dict)  # per leaf
    # Running and its modes; stopped (running False), the modes don't count.
    awareness: AwarenessRead | None = None
    abilities: dict[str, bool] = field(default_factory=dict)
    eyes: str | None = None
    language: str | None = None
    volume: int | None = None

    @classmethod
    def from_settings(cls, settings: StateChange) -> StateTarget:
        """The config's ``state`` block, or a change ``apply_state`` takes: breathing's
        chains turned into leaves, in the order given."""
        breathing: dict[str, bool] = {}
        for chain, on in (settings.breathing or {}).items():
            for leaf in breath_leaves(chain):
                breathing[leaf] = on
        awareness = settings.awareness
        return cls(
            awake=settings.awake,
            posture=settings.posture,
            breathing=breathing,
            awareness=(
                AwarenessRead(
                    awareness.enabled,
                    awareness.engagement_mode,
                    awareness.tracking_mode,
                )
                if awareness is not None
                else None
            ),
            abilities=dict(settings.abilities.items()),
            eyes=settings.leds.eyes,
            language=settings.language,
            volume=settings.volume,
        )

    @classmethod
    def from_read(cls, read: StateRead, eyes: str | None) -> StateTarget:
        """The state read, to put back: a field that couldn't be read is left."""
        return cls(
            autonomous_life=read.autonomous_life,
            awake=read.awake,
            posture=read.posture,
            posture_family=read.posture_family,
            breathing={k: v for k, v in read.breathing.items() if v is not None},
            awareness=read.awareness,
            abilities={k: v for k, v in read.abilities.items() if v is not None},
            eyes=eyes,
            language=read.language,
            volume=read.volume,
        )

    def is_empty(self) -> bool:
        return self == StateTarget()

    def set_breathing(self, chain: str, on: bool) -> None:
        """Note breathing set on ``chain``; a chain the state doesn't read (a Pepper's
        ``Leg``) is left out: there is nothing to compare it with."""
        if chain not in _BREATH_GROUPS and chain not in BREATH_LEAVES:
            return
        for leaf in breath_leaves(chain):
            self.breathing[leaf] = on


@dataclass
class Applied:
    """What ``apply_state`` did: the fields set, and each field it couldn't set (a
    call that failed, a posture skipped) with why."""

    changed: set[str] = field(default_factory=set)
    failed: dict[str, Exception] = field(default_factory=dict)


def _posture_differs(current: StateRead, target: StateTarget) -> bool:
    """By family, which names flicker within (Sit and SitRelax, a Pepper's Stand and
    StandInit); by name when either is Crouch, whose family NAOqi 2.1 calls Standing."""
    if current.posture == target.posture:
        return False
    by_family = (
        target.posture_family is not None
        and current.posture_family is not None
        and "Crouch" not in (current.posture, target.posture)
    )
    if by_family:
        return current.posture_family != target.posture_family
    return True


def apply_state(
    robot: NaoqiRobot,
    target: StateTarget,
    postures: tuple[str, ...],
    *,
    what: str,
) -> Applied:
    """Reach ``target`` in "The order of a change", setting only the fields that differ
    from the robot's (the eyes, which can't be read, whenever known). ``postures`` are
    the ones the robot names (empty: unknown). A field that fails is logged and skipped.
    Blocking; returns the fields set and those that failed."""
    applied = Applied()
    changed = applied.changed

    def step(name: str, call: Callable[[], object]) -> None:
        try:
            call()
        except Exception as e:
            logger.warning("%s: setting %s failed", what, name, exc_info=True)
            applied.failed.setdefault(name, e)
            return
        changed.add(name)

    current = robot.read_state()
    life = target.autonomous_life
    if life is not None and current.autonomous_life != life:
        # setState wakes (solitary, interactive) or rests (disabled) the robot.
        step("autonomous_life", lambda: robot.set_autonomous_life(life))
        current = robot.read_state()
    awake = target.awake
    if awake is not None and current.awake != awake:
        step("awake", robot.wake_up if awake else robot.rest)
        current = robot.read_state()
    posture = target.posture
    if posture is not None and _posture_differs(current, target):
        if not current.awake:
            if awake is not False:
                logger.info("%s: posture %s skipped: the motors are off", what, posture)
                applied.failed["posture"] = RuntimeError("the motors are off")
        elif postures and posture not in postures:
            logger.warning(
                "%s: posture %s skipped: this robot has %s",
                what,
                posture,
                ", ".join(postures),
            )
            applied.failed["posture"] = RuntimeError(
                f"this robot has no {posture} posture"
            )
        else:

            def go() -> None:
                if not robot.go_to_posture(posture, POSTURE_SPEED, POSTURE_MAX_TRIES):
                    raise RuntimeError(f"the robot did not reach {posture}")

            step("posture", go)
    for leaf, on in target.breathing.items():
        if current.breathing.get(leaf) != on:
            step(
                f"breathing on {leaf}",
                lambda leaf=leaf, on=on: robot.set_breathing(leaf, on),
            )
    for ability, on in target.abilities.items():
        if current.abilities.get(ability) != on:
            step(
                f"the {ability} ability",
                lambda ability=ability, on=on: robot.set_ability(ability, on),
            )
    awareness = target.awareness
    if awareness is not None:
        found = current.awareness
        if awareness.running:
            if found is None or found != awareness:
                step(
                    "awareness",
                    lambda: robot.start_awareness(
                        awareness.engagement_mode, awareness.tracking_mode
                    ),
                )
        else:
            if found is None or found.running:
                step("awareness", robot.stop_awareness)
            modes = (awareness.engagement_mode, awareness.tracking_mode)
            if found is None or (found.engagement_mode, found.tracking_mode) != modes:
                # Stopped, it keeps its modes; they are part of the state put back.
                step("awareness", lambda: robot.set_awareness_modes(*modes))
    eyes = target.eyes
    if eyes is not None:
        step("eyes", lambda: robot.fade_eyes(eyes))
    language = target.language
    if language is not None and current.language != language:
        step("language", lambda: robot.set_language(language))
    volume = target.volume
    if volume is not None and current.volume != volume:
        step("volume", lambda: robot.set_volume(volume))
    return applied
