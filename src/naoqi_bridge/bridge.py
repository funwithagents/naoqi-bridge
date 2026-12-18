"""The bridge: the object a caller holds to drive Nao.

Specified by [specs/bridge.md](../../specs/bridge.md). ``NaoqiBridge`` owns the
``start()`` / ``stop()`` lifecycle (``async with`` over it) and exposes intent-level
async verbs that raise why they failed (``errors.py``), the behavior catalog, and the robot's streams — touch
as an ``Event``, posture and joints as
``Observable`` values, the microphone as ``audio_input()``
subscribers over the mic feed, each camera as a ``CameraFeed`` in ``cameras``, a
Pepper's depth sensor as ``depth_camera`` — over
the robot seam in [robot.py](robot.py), a real
Nao or the fake, as the ``NaoqiBridgeConfig`` says.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import re
import threading
import time
from collections.abc import AsyncIterator, Callable, Coroutine, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, Self

from .awareness import Awareness, AwarenessReport
from .camera import CameraFeed, DepthCameraFeed
from .config import (
    ABILITIES,
    Ability,
    Backend,
    ExclusiveKind,
    NaoqiBridgeConfig,
    StateChange,
)
from .errors import (
    BridgeError,
    BusyError,
    CommandFailedError,
    MotorsOffError,
    NotConnectedError,
    NotPlayingError,
    NotRunningError,
    NotSupportedError,
)
from .events import Event
from .microphone import MicFeed
from .observable import Observable
from .perception import FaceReport, PeopleReport, Perception
from .robot import (
    CAMERAS,
    CAPABILITIES,
    ENGAGEMENT_MODES,
    POSTURE_KEYS,
    TOUCH_KEYS,
    TRACKING_MODES,
    AwarenessRead,
    Camera,
    EngagementMode,
    NaoqiRobot,
    PostureKey,
    RobotCapability,
    RobotRead,
    TouchPart,
    TrackingMode,
    build_robot,
)
from .sim import SimLease, acquire_sim
from .state import (
    POSTURE_MAX_TRIES,
    POSTURE_SPEED,
    Applied,
    RobotState,
    StateTarget,
    apply_state,
    breath_leaves,
)
from .viewer import close_viewer, open_viewer, viewer_target

if TYPE_CHECKING:
    from naoqi_viewer import NaoqiViewer

__all__ = [
    "REACTION_TYPES",
    "BehaviorCatalog",
    "BehaviorInfos",
    "JointsState",
    "LocalizedString",
    "NaoqiBehavior",
    "NaoqiBridge",
    "PostureState",
    "RobotInfo",
    "RobotModel",
    "TouchEvent",
    "TouchPart",
    "build_catalog",
]

logger = logging.getLogger(__name__)

# A cancelled spanning verb, or a catalog stop verb, re-sends its stop when the robot
# call hasn't returned STOP_RETRY_S after it (the stop may have beaten the command to
# Naoqi), up to STOP_ATTEMPTS stops in all (specs/bridge.md "How a spanning verb
# stops").
STOP_RETRY_S = 0.5
# NAOqi itself takes about 2.4 s to end a stopped posture move (measured on a
# simulated Nao), so the bridge waits up to 4 s.
STOP_ATTEMPTS = 8

# Each type but HeadTouched is the `animations` package's standing emotions tagged with
# its name in lower case; the library and its tags are the same on a NAO (2.1, 2.8)
# and a Pepper (2.5), so every type is on every robot (specs/bridge.md).
REACTION_TYPES = (
    "Happy",
    "Proud",
    "Laugh",
    "Sad",
    "Surprised",
    "Angry",
    "Excited",
    "Bored",
    "Embarrassed",
    "Disappointed",
    "Hey",
    "Victory",
    "Exhausted",
    "Hurt",
    "Sorry",
    "Curious",
    "HeadTouched",
)
# Aldebaran's packages that are neither apps nor dances; animationMode is Choregraphe's
# puppet mode, which ends at once without it (a Pepper's manifest says no user
# launches it; a NAO's 2.1 manifests don't say).
_SYSTEM_PACKAGES = frozenset(
    {
        "animationMode",
        "animations",
        "boot-config",
        "daps",
        "default_launchpad_plugins",
        "fall-recovery",
    }
)
# The dialog packages whose animations are body actions, in the order an id two of
# them hold is taken from (dialog_move_hands raises both arms too).
_BODY_ACTION_PACKAGES = ("dialog_move_arms", "dialog_move_hands", "dialog_move_head")
# A body action's description, by its path leaf; a leaf not here is spelled out from
# its camel case ("TurnHead" -> "Turn head").
_BODY_ACTION_DESCRIPTIONS: Mapping[str, str] = MappingProxyType(
    {
        "UpLArm": "Raise left arm",
        "UpRArm": "Raise right arm",
        "UpBothArms": "Raise both arms",
        "StretchLArm": "Stretch left arm",
        "StretchRArm": "Stretch right arm",
        "StretchBothArms": "Stretch both arms",
        "OpenLHand": "Open left hand",
        "OpenRHand": "Open right hand",
        "OpenBothHands": "Open both hands",
        "CloseLHand": "Close left hand",
        "CloseRHand": "Close right hand",
        "CloseBothHands": "Close both hands",
        "HandsBack": "Put hands behind the back",
        "HandsOnEyes": "Cover eyes with hands",
        "Wave01": "Wave",
        "LookUp": "Look up",
        "LookDown": "Look down",
        "LookLeft": "Look left",
        "LookRight": "Look right",
        "TurnHead360": "Turn head all around",
    }
)
# "dance", "dances", "dancing"... as a word, any case: not "guidance" or "abundance".
_DANCE_WORD = re.compile(r"\bdanc(?:e|es|ed|er|ers|ing)\b", re.IGNORECASE)


type RobotModel = Literal["nao", "pepper"]
# Aldebaran's body types, as RobotConfig/Body/Type names them: "Juliette" is a Pepper.
ROBOT_MODELS: Mapping[str, RobotModel] = MappingProxyType(
    {"Nao": "nao", "Juliette": "pepper"}
)
_MODEL_NAMES: Mapping[RobotModel, str] = MappingProxyType(
    {"nao": "a NAO", "pepper": "a Pepper"}
)


@dataclass(frozen=True)
class RobotInfo:
    """Which robot the bridge drives, read at ``start()`` (specs/bridge.md "The
    robot"): its model when Naoqi names one the bridge knows, Naoqi's own body type
    and version, and the postures it can go to. Unread fields are ``None`` / empty."""

    model: RobotModel | None
    body_type: str | None
    body_version: str | None
    postures: tuple[str, ...]

    @classmethod
    def from_read(cls, read: RobotRead) -> RobotInfo:
        model = ROBOT_MODELS.get(read.body_type or "")
        return cls(model, read.body_type, read.body_version, read.postures)


UNKNOWN_ROBOT = RobotInfo(None, None, None, ())


@dataclass(frozen=True)
class TouchEvent:
    """A tactile head sensor changed: ``part`` is its Naoqi key."""

    part: TouchPart
    touched: bool


@dataclass(frozen=True)
class PostureState:
    """The robot's posture as Naoqi reports it, whether a bridge verb is moving it,
    and that move's target when it has one (specs/bridge.md "Posture"). While
    ``moving``, ``posture`` and ``family`` are Naoqi's guess mid-move: in transit."""

    posture: str
    family: str
    moving: bool
    moving_to: str | None
    ts: float


@dataclass(frozen=True)
class JointsState:
    """One joints sample: angles in radians, ``ts`` on the monotonic clock."""

    names: tuple[str, ...]
    angles: tuple[float, ...]
    ts: float


@dataclass
class LocalizedString:
    en_US: str
    fr_FR: str


@dataclass
class NaoqiBehavior:
    package_uuid: str
    behavior_path: str
    behavior_name: str
    localized_name: LocalizedString
    description: str
    tags: list[str]
    # Its package's name and description, and whether its manifest says a user may
    # launch it (``userRequestable``; None when the package list doesn't say).
    package_name: LocalizedString = field(
        default_factory=lambda: LocalizedString(en_US="", fr_FR="")
    )
    package_description: str = ""
    user_requestable: bool | None = None
    # The manifest's nature: "interactive", or "solitary" for a background activity
    # Autonomous Life runs (a NAO's stay-relaxed); "" when it doesn't say.
    nature: str = ""

    @property
    def launchable(self) -> bool:
        """One a user may launch, as its manifest says: a Pepper's apps start from a
        sub-behavior like ``main``, and its background ones (``000_orientation``, run by
        Autonomous Life) say no. A package list that doesn't say: the package's own."""
        if self.user_requestable is None:
            return self.behavior_path == "."
        return self.user_requestable


@dataclass
class BehaviorInfos:
    id: str
    behavior_name: str
    localized_name: LocalizedString
    description: str


@dataclass
class BehaviorCatalog:
    dances: dict[str, BehaviorInfos] = field(default_factory=dict)
    reactions: dict[str, list[BehaviorInfos]] = field(default_factory=dict)
    body_actions: dict[str, BehaviorInfos] = field(default_factory=dict)
    apps: dict[str, BehaviorInfos] = field(default_factory=dict)


# region Catalog


def _parse_behaviors(packages: list[dict[str, Any]]) -> list[NaoqiBehavior]:
    behaviors: list[NaoqiBehavior] = []
    for package in packages:
        elems = package.get("elems", {})
        if not {"contents", "names", "descriptions"} <= elems.keys():
            continue
        if "behaviors" not in elems["contents"]:
            continue
        package_en = elems["names"].get("en_US", "") or ""
        package_name = LocalizedString(
            en_US=package_en, fr_FR=elems["names"].get("fr_FR", package_en) or ""
        )
        package_description = elems["descriptions"].get("en_US", "") or ""
        for entry in elems["contents"]["behaviors"]:
            if entry["path"] == ".":
                behavior_name = package["uuid"]
                name_en = package_name.en_US
                name_fr = package_name.fr_FR
                description = package_description
            else:
                behavior_name = package["uuid"] + "/" + entry["path"]
                names = entry.get("langToName") or {}
                name_en = names.get("en_US", "") or ""
                name_fr = names.get("fr_FR", name_en) or ""
                description = (entry.get("langToDesc") or {}).get("en_US", "") or ""
            behaviors.append(
                NaoqiBehavior(
                    package_uuid=package["uuid"],
                    behavior_path=entry["path"],
                    behavior_name=behavior_name,
                    localized_name=LocalizedString(en_US=name_en, fr_FR=name_fr),
                    description=description,
                    tags=list((entry.get("langToTags") or {}).get("en_US") or []),
                    package_name=package_name,
                    package_description=package_description,
                    user_requestable=(
                        bool(entry["userRequestable"])
                        if entry.get("userRequestable") is not None
                        else None
                    ),
                    nature=str(entry.get("nature") or ""),
                )
            )
    return behaviors


def _infos(behavior: NaoqiBehavior) -> BehaviorInfos:
    return BehaviorInfos(
        id=behavior.behavior_name,
        behavior_name=behavior.behavior_name,
        localized_name=behavior.localized_name,
        description=behavior.description,
    )


def _launchable_infos(behavior: NaoqiBehavior) -> BehaviorInfos:
    """An app's or a dance's entry: a sub-behavior without a name or description of
    its own (a Pepper's ``main``) is known by its package's."""
    name = behavior.localized_name
    if not name.en_US:
        name = behavior.package_name
    return BehaviorInfos(
        id=behavior.behavior_name,
        behavior_name=behavior.behavior_name,
        localized_name=LocalizedString(
            en_US=name.en_US or behavior.package_uuid,
            fr_FR=name.fr_FR or name.en_US or behavior.package_uuid,
        ),
        description=(behavior.description or behavior.package_description).strip(),
    )


def _is_dance(behavior: NaoqiBehavior) -> bool:
    """Tagged a dance (``dance``, ``#dance``), or saying so in its own description, or a
    launchable behavior whose package's name or description says so. Not the
    animation library's: its waiting animations are tagged dance too."""
    if behavior.package_uuid in _SYSTEM_PACKAGES:
        return False
    if any(tag.strip().lstrip("#").lower() == "dance" for tag in behavior.tags):
        return True
    if _DANCE_WORD.search(behavior.description):
        return True
    return behavior.launchable and bool(
        _DANCE_WORD.search(behavior.package_name.en_US)
        or _DANCE_WORD.search(behavior.package_description)
    )


def _body_action(behavior: NaoqiBehavior) -> BehaviorInfos:
    leaf = behavior.behavior_path.split("/")[-1]
    description = _BODY_ACTION_DESCRIPTIONS.get(leaf)
    if description is None:
        words = re.findall(r"[A-Z][a-z]+|[A-Z]+(?![a-z])|[a-z]+|\d+", leaf)
        description = " ".join(words).capitalize() if words else leaf
    return BehaviorInfos(
        id=leaf,
        behavior_name=behavior.behavior_name,
        localized_name=LocalizedString(en_US=description, fr_FR=""),
        description=description,
    )


def _is_app(behavior: NaoqiBehavior) -> bool:
    return (
        behavior.launchable
        and behavior.nature != "solitary"
        and behavior.package_uuid not in _SYSTEM_PACKAGES
        and "dialog" not in behavior.package_uuid
        and not _is_dance(behavior)
    )


def build_catalog(packages: list[dict[str, Any]]) -> BehaviorCatalog:
    """Classify a ``packages2``-shaped package list into the bridge's catalogs."""
    behaviors = _parse_behaviors(packages)
    catalog = BehaviorCatalog()
    catalog.reactions = {reaction_type: [] for reaction_type in REACTION_TYPES}
    for behavior in behaviors:
        if _is_dance(behavior):
            catalog.dances[behavior.behavior_name] = _launchable_infos(behavior)
        if behavior.package_uuid == "animations" and behavior.behavior_path.startswith(
            "Stand/Emotions"
        ):
            for reaction_type in REACTION_TYPES:
                if reaction_type.lower() in behavior.tags:
                    catalog.reactions[reaction_type].append(_infos(behavior))
        if (
            behavior.package_uuid == "dialog_touch"
            and behavior.behavior_path == "animations/head_touched"
        ):
            catalog.reactions["HeadTouched"].append(_infos(behavior))
        if behavior.package_uuid in _BODY_ACTION_PACKAGES:
            action = _body_action(behavior)
            held = catalog.body_actions.get(action.id)
            if held is None or _BODY_ACTION_PACKAGES.index(
                behavior.package_uuid
            ) < _BODY_ACTION_PACKAGES.index(held.behavior_name.split("/")[0]):
                catalog.body_actions[action.id] = action
        if _is_app(behavior):
            catalog.apps[behavior.behavior_name] = _launchable_infos(behavior)
    return catalog


# endregion


# The catalog's kinds, as the bridge tracks them, and as the `exclusive` block and a
# message name them (specs/bridge.md "Exclusive behaviors").
_EXCLUSIVE_KIND: dict[str, ExclusiveKind] = {
    "app": "app",
    "dance": "dance",
    "reaction type": "reaction",
    "body action": "body_action",
}
_KIND_WORD = {
    "app": "app",
    "dance": "dance",
    "reaction type": "reaction",
    "body action": "body action",
}


async def _owned[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run ``coro`` to its end even if the caller is cancelled meanwhile; a cancel
    absorbed on the way is re-raised once it's done."""
    task = asyncio.ensure_future(coro)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


def _drop_outcome(future: asyncio.Future[Any]) -> None:
    """Retrieve a future's result nobody waits for any more, so asyncio doesn't log
    it as never retrieved."""
    if not future.cancelled():
        future.exception()


class NaoqiBridge:
    """Drive a Nao robot (``real``), a simulated one (``sim``, specs/sim.md) or the
    offline stand-in (``fake``).

    Built from a ``NaoqiBridgeConfig`` (or a bare backend string). Use
    ``async with NaoqiBridge("fake") as bridge:`` or the ``start()`` / ``stop()`` pair.
    Action verbs return ``None`` on success and raise why they failed: a
    ``BridgeError`` subclass, or ``ValueError`` for an id the catalog doesn't hold.
    """

    def __init__(self, config: NaoqiBridgeConfig | Backend | None = None) -> None:
        if config is None:
            config = NaoqiBridgeConfig()
        elif isinstance(config, str):
            config = NaoqiBridgeConfig(backend=config)
        self._config = config

        # Connected while set; running while _started (specs/bridge.md "Construction
        # and lifecycle"). _owns_connection: start() made the connection, so stop()
        # drops it.
        self._robot: NaoqiRobot | None = None
        self._started = False
        self._owns_connection = False
        # One lifecycle call at a time: a stop() during a start() waits for it.
        self._lifecycle = asyncio.Lock()
        self._robot_info = UNKNOWN_ROBOT
        self._capabilities: frozenset[RobotCapability] = frozenset()
        # The sim the bridge started or borrows, on the sim backend.
        self._sim: SimLease | None = None
        # The viewer window mirroring the robot, when the config opens one.
        self._viewer: NaoqiViewer | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._joints_task: asyncio.Task[None] | None = None
        self._catalog = BehaviorCatalog()

        self.on_touch: Event[TouchEvent] = Event()
        self._posture: Observable[PostureState | None] = Observable(None)
        # (posture, family) as Naoqi last reported them; None outside a session or
        # when the posture couldn't be read at start().
        self._posture_names: tuple[str, str] | None = None
        # The bridge's own posture move: its target and its robot call in flight.
        self._moving_to: str | None = None
        self._move_run: asyncio.Future[Any] | None = None
        self._posture_read: asyncio.Task[None] | None = None
        self._joints: Observable[JointsState | None] = Observable(None)
        self._awareness = Awareness()
        self._perception = Perception(on_people_left=self._awareness.people_left)
        # One awareness verb at a time: each reads the state the previous one left.
        self._awareness_lock = asyncio.Lock()
        # The robot's state (specs/state.md): the eyes' colour the bridge last set (the
        # LEDs can't be read); the state found at start(), put back at stop(); the state
        # to put back once the bridge's behaviors end, read before the first, and that
        # read while in flight; the behaviors counted; no restore running when set.
        self._eyes: str | None = None
        self._found: StateTarget | None = None
        self._target: StateTarget | None = None
        self._target_read: asyncio.Future[None] | None = None
        self._behaviors_in_flight = 0
        self._restored = asyncio.Event()
        self._restored.set()
        # The session a late piece of work belongs to: bumped at each start().
        self._session = 0
        # The verbs changing the state in flight, which a restore waits for.
        self._changes = 0
        self._changes_idle = asyncio.Event()
        self._changes_idle.set()
        self._mic = MicFeed()
        cameras = config.streams.cameras
        self._cameras: dict[Camera, CameraFeed] = {
            camera: CameraFeed(camera, enabled=getattr(cameras, camera).enabled)
            for camera in CAMERAS
        }
        self._depth_camera = DepthCameraFeed(
            enabled=config.streams.depth_camera.enabled
        )

        # What's playing: (kind, id) -> the behavior running for it.
        self._running: dict[tuple[str, str], str] = {}
        self._running_behaviors: list[str] = []
        # behavior -> its robot call in flight, for the stop verbs to confirm the stop.
        self._behavior_runs: dict[str, asyncio.Future[Any]] = {}
        # The bridge's own say calls in flight: an exclusive item doesn't start over them.
        self._speaking = 0

    @classmethod
    def from_dict(cls, data: Any) -> Self:
        return cls(NaoqiBridgeConfig.from_dict(data))

    @classmethod
    def from_json(cls, text: str) -> Self:
        return cls(NaoqiBridgeConfig.from_json(text))

    @classmethod
    def from_json_file(cls, path: str | Path) -> Self:
        return cls(NaoqiBridgeConfig.from_json_file(path))

    # region Lifecycle

    @property
    def config(self) -> NaoqiBridgeConfig:
        return self._config

    @property
    def backend(self) -> Backend:
        return self._config.backend

    @property
    def connected(self) -> bool:
        """Connected or running: the robot is connected (specs/bridge.md "Construction
        and lifecycle")."""
        return self._robot is not None

    @property
    def running(self) -> bool:
        return self._started

    @property
    def robot(self) -> NaoqiRobot:
        """The underlying robot (``FakeNaoqiRobot`` on ``fake``); only while connected."""
        if self._robot is None:
            raise NotConnectedError(
                "the bridge is not connected; call connect() or start() first"
            )
        return self._robot

    @property
    def robot_info(self) -> RobotInfo:
        """Which robot this is (a NAO, a Pepper), read at ``connect()``; only while
        connected. A robot that couldn't be read has every field unknown."""
        _ = self.robot  # NotConnectedError while disconnected
        return self._robot_info

    @property
    def capabilities(self) -> frozenset[RobotCapability]:
        """What the robot offers, read at ``connect()`` (specs/bridge.md
        "Capabilities"); only while connected."""
        _ = self.robot  # NotConnectedError while disconnected
        return self._capabilities

    def _running_robot(self) -> NaoqiRobot:
        """The robot, for a verb or a stream: ``NotConnectedError`` while disconnected,
        ``NotRunningError`` while connected but not started."""
        message = "the bridge is not running; call start() first"
        if self._robot is None:
            raise NotConnectedError(message)
        if not self._started:
            raise NotRunningError(message)
        return self._robot

    async def connect(self) -> None:
        """Acquire the sim, connect the robot, read what it is and offers, check the
        config against it, load the catalog and open the viewer; subscribe nothing and
        move nothing. ``disconnect()`` ends it (specs/bridge.md "Construction and
        lifecycle")."""
        async with self._lifecycle:
            await self._connect()

    async def _connect(self) -> None:
        if self._robot is not None:
            state = "running" if self._started else "connected"
            raise BridgeError(f"the bridge is already {state}")
        # The sim first: acquiring it is cancel-safe on its own (specs/sim.md).
        sim = await acquire_sim(self._config.sim) if self.backend == "sim" else None
        robot = build_robot(self._config)
        cancel_connect = threading.Event()
        up = asyncio.ensure_future(self._connect_up(robot, cancel_connect, sim))
        try:
            await asyncio.shield(up)
        except asyncio.CancelledError:
            # A connection in flight gives up; any other step can't be interrupted in
            # its thread: let it finish, then undo what came up (specs/bridge.md
            # "Cancellation", Lifecycle).
            cancel_connect.set()
            with contextlib.suppress(asyncio.CancelledError):
                await _owned(self._abort_connect(robot, up, sim))
            raise
        except BaseException:
            await _owned(self._release_sim(sim))  # the connection undid itself
            raise
        self._robot = robot
        self._sim = sim

    async def _connect_up(
        self,
        robot: NaoqiRobot,
        cancel_connect: threading.Event,
        sim: SimLease | None,
    ) -> None:
        """Connect ``robot`` (giving up once ``cancel_connect`` is set), read which
        robot it is and what it offers, check the config against it, load the catalog
        and, last, open the viewer; a failure after the connection closes it."""
        await asyncio.to_thread(robot.connect, cancel_connect)
        self._loop = asyncio.get_running_loop()
        try:
            self._robot_info = await self._read_robot(robot)
            self._capabilities = await self._read_capabilities(robot)
            self._check_config()
            packages = await asyncio.to_thread(robot.list_packages)
            self._catalog = build_catalog(packages)
            self._warn_unknown_exclusive_names(packages)
            url = viewer_target(self._config, sim)
            if url is not None:
                self._viewer = await open_viewer(self._config.viewer, url)
        except BaseException:
            await self._close_connection(robot)
            raise

    async def _abort_connect(
        self,
        robot: NaoqiRobot,
        up: asyncio.Future[None],
        sim: SimLease | None,
    ) -> None:
        """Wait for a cancelled ``connect()``'s steps to settle, close what they
        opened (a failed connection already closed itself), and release the sim."""
        await asyncio.wait({up})
        if up.cancelled() or up.exception() is None:
            await self._close_connection(robot)
        await self._release_sim(sim)

    async def start(self) -> None:
        """Go to running: connect first when disconnected (``stop()`` then disconnects
        too), then subscribe what the config enables and the robot offers
        (specs/bridge.md "Construction and lifecycle")."""
        async with self._lifecycle:
            if self._started:
                raise BridgeError("the bridge is already running")
            owns = self._robot is None
            if owns:
                await self._connect()
            robot = self.robot
            up = asyncio.ensure_future(self._start_up(robot))
            try:
                await asyncio.shield(up)
            except asyncio.CancelledError:
                with contextlib.suppress(asyncio.CancelledError):
                    await _owned(self._abort_start(robot, up, owns))
                raise
            except BaseException:
                if owns:  # the steps undid themselves; the connection was start()'s
                    await _owned(self._drop_connection(robot))
                raise
            self._started = True
            self._owns_connection = owns
            streams = self._config.streams
            if streams.joints.enabled:
                self._joints_task = asyncio.create_task(
                    self._joints_loop(robot, streams.joints.period_s)
                )

    async def _start_up(self, robot: NaoqiRobot) -> None:
        """Subscribe touch and posture, follow awareness, subscribe perception, apply
        the config's state, start the enabled streams, skipping what the robot doesn't
        offer; a failure undoes what came up."""
        streams = self._config.streams
        offered = self._capabilities
        try:
            try:
                await asyncio.to_thread(robot.subscribe_touch, self._forward_touch)
            except Exception:
                logger.warning(
                    "Touch subscription failed; on_touch will not emit", exc_info=True
                )
            await self._start_posture(robot)
            if "awareness" in offered:
                await self._awareness.start(robot)
            perception = self._config.perception
            await self._perception.start(
                robot,
                replace(
                    perception,
                    faces=replace(
                        perception.faces,
                        enabled=perception.faces.enabled and "faces" in offered,
                    ),
                    people=replace(
                        perception.people,
                        enabled=perception.people.enabled and "people" in offered,
                    ),
                ),
            )
            await self._start_state(robot)
            if streams.audio.enabled:
                await self._mic.start(robot, streams.audio.channel)
            for camera, feed in self._cameras.items():
                settings = getattr(streams.cameras, camera)
                if settings.enabled:
                    await feed.start(robot, settings)
            if streams.depth_camera.enabled:
                await self._depth_camera.start(robot, streams.depth_camera)
        except BaseException:
            await self._stop_down(robot)
            raise

    async def _abort_start(
        self, robot: NaoqiRobot, up: asyncio.Future[None], owns: bool
    ) -> None:
        """Wait for a cancelled ``start()``'s steps to settle, undo them (failed ones
        already undid themselves), and drop the connection when it was ``start()``'s."""
        await asyncio.wait({up})
        if up.cancelled() or up.exception() is None:
            await self._stop_down(robot)
        if owns:
            await self._drop_connection(robot)

    @staticmethod
    async def _read_robot(robot: NaoqiRobot) -> RobotInfo:
        """Which robot this is; unknown, with a warning, when Naoqi can't say."""
        try:
            info = RobotInfo.from_read(await asyncio.to_thread(robot.read_robot))
        except Exception:
            logger.warning("Reading which robot this is failed", exc_info=True)
            return UNKNOWN_ROBOT
        logger.info(
            "The robot: %s (body %s %s)",
            info.model or "unknown model",
            info.body_type,
            info.body_version,
        )
        return info

    @staticmethod
    async def _read_capabilities(robot: NaoqiRobot) -> frozenset[RobotCapability]:
        """What the robot offers; every capability, with a warning, when the read
        fails, so nothing is refused (specs/bridge.md "Capabilities")."""
        try:
            offered = await asyncio.to_thread(robot.read_capabilities)
        except Exception:
            logger.warning(
                "Reading what the robot offers failed; nothing is refused",
                exc_info=True,
            )
            return CAPABILITIES
        logger.info(
            "The robot offers: %s", ", ".join(sorted(offered)) or "none of them"
        )
        return offered

    def _check_config(self) -> None:
        """Refuse an enabled stream the robot can't serve; warn about perception and
        awareness it lacks, which ``start()`` then skips (specs/bridge.md
        "Capabilities")."""
        offered = self._capabilities
        streams = self._config.streams
        if streams.audio.enabled and "audio_in" not in offered:
            raise NotSupportedError(
                "this robot has no audio input (ALAudioDevice); disable streams.audio"
            )
        for camera in CAMERAS:
            if getattr(streams.cameras, camera).enabled and "camera" not in offered:
                raise NotSupportedError(
                    "this robot serves no camera images (ALVideoDevice); "
                    f"disable streams.cameras.{camera}"
                )
        if streams.depth_camera.enabled and "depth_camera" not in offered:
            raise NotSupportedError(
                "this robot has no depth camera; disable streams.depth_camera"
            )
        perception = self._config.perception
        skipped = [
            (key, what)
            for key, on, capability, what in (
                (
                    "perception.faces",
                    perception.faces.enabled,
                    "faces",
                    "face detection (ALFaceDetection)",
                ),
                (
                    "perception.people",
                    perception.people.enabled,
                    "people",
                    "people perception (ALPeoplePerception)",
                ),
                (
                    "state.awareness",
                    self._config.state.awareness is not None
                    and self._config.state.awareness.enabled,
                    "awareness",
                    "basic awareness (ALBasicAwareness)",
                ),
            )
            if on and capability not in offered
        ]
        for key, what in skipped:
            logger.warning("%s is ignored: this robot has no %s", key, what)

    async def stop(self) -> None:
        """Undo ``start()``: back to connected after an explicit ``connect()``,
        disconnected when ``start()`` made the connection. A no-op when not running."""
        async with self._lifecycle:
            if not self._started:
                return
            self._started = False  # not running from the moment stop() begins
            robot = self.robot
            if self._owns_connection:
                self._robot = None
            await _owned(self._stop_and_drop(robot, self._owns_connection))

    async def disconnect(self) -> None:
        """Stop when running, close the viewer and the robot, release the sim. A no-op
        when disconnected."""
        async with self._lifecycle:
            robot = self._robot
            if robot is None:
                return
            was_running = self._started
            self._started = False
            self._robot = None  # not connected from the moment disconnect() begins
            await _owned(self._stop_and_drop(robot, True, stop=was_running))

    async def _stop_and_drop(
        self, robot: NaoqiRobot, drop: bool, *, stop: bool = True
    ) -> None:
        if stop:
            await self._stop_down(robot)
        if drop:
            await self._drop_connection(robot)

    async def _stop_down(self, robot: NaoqiRobot) -> None:
        """Undo ``start()``'s steps, putting back the state found first: every one
        runs, even when one fails."""
        await self._stop_in_flight(robot)
        await self._restored.wait()  # a restore after behaviors ends first
        found, self._found = self._found, None
        self._target = None
        if found is not None and self._config.state.restore_at_stop:
            # Before anything is unsubscribed: the observables follow it.
            await self._guarded(
                "restore at stop", self._apply_state(robot, found, "restore at stop")
            )
        self._end_posture()
        if self._joints_task is not None:
            self._joints_task.cancel()
            await asyncio.gather(self._joints_task, return_exceptions=True)
            self._joints_task = None
            self._joints.set(None)
        await self._guarded("stop perception", self._perception.stop())
        await self._guarded("stop awareness", self._awareness.stop())
        await self._guarded("stop the depth camera", self._depth_camera.stop())
        for camera, feed in self._cameras.items():
            await self._guarded(f"stop the {camera} camera", feed.stop())
        await self._guarded("stop the microphone", self._mic.stop())
        for step in (robot.unsubscribe_touch, robot.unsubscribe_posture):
            await self._guarded(step.__name__, asyncio.to_thread(step))
        self._running.clear()
        self._running_behaviors.clear()

    async def _stop_in_flight(self, robot: NaoqiRobot) -> None:
        """Stop the behaviors and the speech still running, as their stop verbs do:
        their verbs then return as after a stop verb (specs/bridge.md "Construction
        and lifecycle")."""
        for name, run in list(self._behavior_runs.items()):
            if not run.done():
                await self._guarded(
                    f"stop {name}",
                    self._stop_span(
                        f"stop {name}", robot, run, lambda r, n=name: r.stop_behavior(n)
                    ),
                )
        if self._speaking:
            await self._guarded("stop speech", asyncio.to_thread(robot.stop_speech))

    @staticmethod
    async def _guarded(what: str, step: Coroutine[Any, Any, object]) -> None:
        """Run a teardown step; a failure is logged and the teardown goes on."""
        try:
            await step
        except Exception:
            logger.exception("Teardown step %s failed", what)

    async def _drop_connection(self, robot: NaoqiRobot) -> None:
        """Close the connection and release the sim; the bridge is disconnected."""
        self._robot = None
        self._owns_connection = False
        await self._close_connection(robot)
        sim, self._sim = self._sim, None
        await self._release_sim(sim)

    async def _close_connection(self, robot: NaoqiRobot) -> None:
        """Close the viewer (first: the window never shows a robot gone), then the
        robot, and forget what was read of it."""
        await self._close_viewer()
        try:
            await asyncio.to_thread(robot.close)
        except Exception:
            logger.exception("Teardown step close failed")
        self._robot_info = UNKNOWN_ROBOT
        self._capabilities = frozenset()

    @staticmethod
    async def _release_sim(sim: SimLease | None) -> None:
        """Stop a sim the bridge started; leave a borrowed one running."""
        if sim is None:
            return
        try:
            await sim.release()
        except Exception:
            logger.exception("Stopping the naoqi-sim failed")

    async def _close_viewer(self) -> None:
        viewer, self._viewer = self._viewer, None
        if viewer is not None:
            await close_viewer(viewer)

    # region State (specs/state.md)

    async def _start_state(self, robot: NaoqiRobot) -> None:
        """Read the state found, which ``restore_at_stop`` puts back, then disable
        Autonomous Life and apply the config's ``state`` block, in the order of a
        change: the bridge drives the robot alone (specs/state.md "Autonomous Life").
        A field that fails is logged and skipped."""
        self._session += 1
        self._eyes = None
        self._target = None
        self._behaviors_in_flight = 0
        try:
            read = await asyncio.to_thread(robot.read_state)
        except Exception:
            logger.warning("Reading the robot's state failed", exc_info=True)
            self._found = None
        else:
            self._found = StateTarget.from_read(read, eyes=None)
        target = StateTarget.from_settings(self._config.state)
        target.autonomous_life = "disabled"  # set only when it reads otherwise
        await self._apply_state(robot, target, "state")

    async def _apply_state(
        self, robot: NaoqiRobot, target: StateTarget, what: str, *, verb: bool = False
    ) -> Applied:
        """Reach ``target`` (in a thread, to its end past a cancel), then bring the eyes,
        the awareness and posture observables up to date. Awareness the robot lacks is
        left out (warned about at ``connect()``). A state that can't be read is logged,
        or raised as ``CommandFailedError`` for a ``verb``."""
        postures = self._robot_info.postures
        if target.awareness is not None and "awareness" not in self._capabilities:
            target = replace(target, awareness=None)

        async def apply() -> Applied:
            try:
                applied = await asyncio.to_thread(
                    apply_state, robot, target, postures, what=what
                )
            except Exception as e:
                if verb:
                    raise CommandFailedError(
                        f"{what} failed: reading the robot's state failed: "
                        f"{e or type(e).__name__}"
                    ) from e
                logger.warning(
                    "%s: reading the robot's state failed", what, exc_info=True
                )
                return Applied()
            changed = applied.changed
            if "eyes" in changed:
                self._eyes = target.eyes
            if changed & {"autonomous_life", "awake", "posture"}:
                await self._reread_posture(robot)
            if changed & {"autonomous_life", "awareness"}:
                await self._awareness.refresh(None)
            return applied

        return await _owned(apply())

    async def _reread_posture(self, robot: NaoqiRobot) -> None:
        if self._posture_names is None:
            return
        try:
            names = await asyncio.to_thread(robot.get_posture)
        except Exception:
            logger.debug("Reading the posture failed", exc_info=True)
            return
        if self._posture_names is not None:
            self._posture_names = names
            self._publish_posture()

    async def _settled(self) -> None:
        """Wait for a restore after behaviors to end: a verb that changes the robot
        doesn't run over one."""
        await self._restored.wait()

    @contextlib.asynccontextmanager
    async def _changing(self) -> AsyncIterator[None]:
        """A verb that changes the state: it waits for a restore in flight, and a
        restore that begins while it runs waits for its end, so the change it notes is
        in the state put back (specs/state.md "The bridge's own verbs update it")."""
        await self._settled()
        self._changes += 1
        self._changes_idle.clear()
        try:
            yield
        finally:
            self._changes -= 1
            if self._changes == 0:
                self._changes_idle.set()

    def _note(self, **fields: object) -> None:
        """A bridge verb set these fields while behaviors play: the restore keeps them
        (specs/state.md "The bridge's own verbs update it")."""
        target = self._target
        if target is not None:
            for name, value in fields.items():
                setattr(target, name, value)

    async def _before_behavior(self) -> None:
        """Before a behavior starts: read the state to put back, unless a behavior in
        flight already did. Several starting at once share one read."""
        if self._target is not None:
            return
        read = self._target_read
        if read is None:
            robot = self.robot
            read = self._target_read = asyncio.ensure_future(self._read_target(robot))
        await asyncio.shield(read)

    async def _read_target(self, robot: NaoqiRobot) -> None:
        session = self._session
        try:
            state = await asyncio.to_thread(robot.read_state)
        except Exception:
            logger.warning(
                "Reading the robot's state before a behavior failed; it won't be "
                "restored",
                exc_info=True,
            )
        else:
            if self._started and self._session == session:  # not a stopped session's
                self._target = StateTarget.from_read(state, eyes=self._eyes)
        finally:
            self._target_read = None

    async def _after_behaviors(self) -> None:
        """The last behavior ended: put back the state read before the first. Owned
        past a cancel, and the verbs that change the robot wait for it."""
        robot = self._robot
        if robot is None or not self._started:  # stop() puts back its own state
            self._target = None
            return
        session = self._session
        self._restored.clear()

        async def restore() -> None:
            try:
                read = self._target_read
                if read is not None:
                    await asyncio.wait({read})
                await self._changes_idle.wait()  # the verbs in flight note first
                target, self._target = self._target, None
                if target is not None and self._started and self._session == session:
                    await self._apply_state(robot, target, "restore after behaviors")
            finally:
                self._restored.set()

        await _owned(restore())

    async def apply_state(self, change: StateChange) -> None:
        """Set the robot's state: the fields of a ``state`` block, at any moment of the
        session (specs/state.md "`apply_state`"). A field left ``None`` is left as it
        is; the others are set in the order of a change, where they differ.

        ``NotSupportedError`` for a posture or awareness the robot lacks, ``BusyError``
        while an exclusive item plays for a field its verb can't set then,
        ``MotorsOffError`` for a posture or breathing on with the motors off; nothing
        is sent then. A field that fails doesn't stop the others: once they are set,
        ``CommandFailedError`` names it. A cancel waits for the change to end."""
        verb = "apply_state"
        robot = self._running_robot()  # NotRunningError while stopped, before the value
        if not isinstance(change, StateChange):
            raise TypeError(f"{verb} takes a StateChange, got {type(change).__name__}")
        if change.is_empty():
            return
        if change.posture is not None:
            self._require_posture(verb, change.posture)
        if change.awareness is not None:
            self._require_capability(
                verb, "awareness", "basic awareness (ALBasicAwareness)"
            )
        target = StateTarget.from_settings(change)
        moves = (
            change.awake is not None
            or change.posture is not None
            or target.eyes is not None
            or any(target.breathing.values())
            or (change.awareness is not None and change.awareness.enabled)
            or any(target.abilities.values())
        )
        if moves:
            self._require_free(verb)
        async with self._changing():
            needs_motors = change.posture is not None or any(target.breathing.values())
            if needs_motors and change.awake is not True:
                await self._require_awake(verb)
            if moves:
                self._require_free(verb)  # again, after the awaits
            applied = await self._apply_state(robot, target, verb, verb=True)
            await self._note_change(robot, change, target, applied)
        if applied.failed:
            first = next(iter(applied.failed.values()))
            raise CommandFailedError(
                f"{verb}: could not set {', '.join(applied.failed)}: "
                f"{first or type(first).__name__}"
            ) from first

    async def _note_change(
        self,
        robot: NaoqiRobot,
        change: StateChange,
        requested: StateTarget,
        applied: Applied,
    ) -> None:
        """``apply_state`` during behaviors: the restore keeps the fields it set, as
        read once it's done, so a field that failed keeps its earlier value."""
        if self._target is None:
            return
        try:
            read = await asyncio.to_thread(robot.read_state)
        except Exception:
            logger.debug("Reading the state after apply_state failed", exc_info=True)
            now = requested  # the values asked for, short of a read
        else:
            now = StateTarget.from_read(read, eyes=self._eyes)
        target = self._target
        if target is None:  # the behaviors ended meanwhile
            return
        fields: dict[str, object] = {}
        if change.awake is not None:
            fields["awake"] = now.awake
        if change.posture is not None:
            fields.update(posture=now.posture, posture_family=now.posture_family)
        if change.awareness is not None:
            fields["awareness"] = now.awareness
        if change.language is not None:
            fields["language"] = now.language
        if change.volume is not None:
            fields["volume"] = now.volume
        if "eyes" in applied.changed:
            fields["eyes"] = requested.eyes
        self._note(**{k: v for k, v in fields.items() if v is not None})
        for chain in change.breathing or {}:
            for leaf in breath_leaves(chain):
                if (on := now.breathing.get(leaf)) is not None:
                    target.breathing[leaf] = on
        for ability in dict(change.abilities.items()):
            if (on := now.abilities.get(ability)) is not None:
                target.abilities[ability] = on

    async def read_state(self) -> RobotState:
        """The robot's state, as NAOqi answers it, and the eyes' colour the bridge last
        set (specs/state.md). A read: no motors needed, never ``BusyError``."""
        read = await self._act("read_state", lambda r: r.read_state())
        return RobotState.from_read(read, self._eyes)

    async def set_volume(self, volume: int) -> None:
        """Set the robot's output volume, 0 to 100."""
        self._running_robot()  # NotRunningError while stopped, before the value
        if (
            isinstance(volume, bool)
            or not isinstance(volume, int)
            or not (0 <= volume <= 100)
        ):
            raise ValueError(f"volume must be an integer from 0 to 100, got {volume!r}")
        async with self._changing():
            await self._act("set_volume", lambda r: r.set_volume(volume))
            self._note(volume=volume)

    async def set_autonomous_ability(self, ability: Ability, enabled: bool) -> None:
        """Turn an autonomous ability on or off (blinking, background_movement,
        listening_movement, speaking_movement). ``NotSupportedError`` for one the
        robot lacks (NAOqi 2.1 has no blinking or speaking)."""
        self._running_robot()  # NotRunningError while stopped, before the value
        if ability not in ABILITIES:
            raise ValueError(
                f"unknown ability {ability!r}; choose from {', '.join(ABILITIES)}"
            )
        verb = "set_autonomous_ability"
        if enabled:
            self._require_free(verb)
        async with self._changing():
            if enabled:
                self._require_free(verb)
            await self._act(verb, lambda r: r.set_ability(ability, enabled))
            target = self._target
            if target is not None:
                target.abilities[ability] = enabled

    # endregion

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.disconnect()

    # endregion

    # region Streams

    @property
    def posture(self) -> Observable[PostureState | None]:
        """The robot's posture (``None`` outside a session, or when it couldn't be
        read at start), and the posture a bridge verb is moving it to."""
        return self._posture

    @property
    def faces(self) -> Observable[FaceReport]:
        """The faces in view now, from Naoqi's face detection while the bridge runs it
        (``set_face_detection``, specs/perception.md)."""
        return self._perception.faces

    @property
    def people(self) -> Observable[PeopleReport]:
        """Who is in front of the robot, and who arrived or left, from Naoqi's people
        perception while the bridge runs it (``set_people_perception``)."""
        return self._perception.people

    @property
    def awareness(self) -> Observable[AwarenessReport]:
        """The person basic awareness follows, while a session runs."""
        return self._awareness.report

    @property
    def joints(self) -> Observable[JointsState | None]:
        """The latest joints sample (``None`` outside a session); ``BridgeError`` when
        the joints stream is disabled."""
        if not self._config.streams.joints.enabled:
            raise BridgeError("the joints stream is disabled (streams.joints.enabled)")
        return self._joints

    @property
    def mic(self) -> MicFeed:
        """The mic feed: ``latest()`` and ``published_count`` for samplers."""
        return self._mic

    @property
    def cameras(self) -> Mapping[Camera, CameraFeed]:
        """Both camera feeds, enabled or not, from construction: ``latest()`` /
        ``frames()`` / ``wait_for`` per camera (specs/camera.md)."""
        return MappingProxyType(self._cameras)

    @property
    def depth_camera(self) -> DepthCameraFeed:
        """The depth camera's feed, enabled or not, from construction: ``latest()`` /
        ``frames()`` / ``wait_for`` (specs/depth_camera.md)."""
        return self._depth_camera

    def audio_input(self, *, preroll_s: float = 0.0) -> AsyncIterator[bytes]:
        """A new subscriber to the microphone: int16 LE mono ``bytes`` per chunk at
        ``mic.sample_rate``, every chunk in order. ``BridgeError`` when the audio stream
        is disabled, ``NotRunningError`` when the bridge is not running."""
        if not self._config.streams.audio.enabled:
            raise BridgeError("the audio stream is disabled (streams.audio.enabled)")
        self._running_robot()  # NotRunningError while stopped
        return self._mic.subscribe(preroll_s=preroll_s)

    def _forward_touch(self, key: TouchPart, value: float) -> None:
        """Naoqi's touch callback, on Naoqi's thread: emit on the bridge's loop."""
        loop = self._loop
        if loop is None or key not in TOUCH_KEYS:
            return
        event = TouchEvent(part=key, touched=int(value) == 1)
        try:
            loop.call_soon_threadsafe(self.on_touch.emit, event)
        except RuntimeError:  # the loop is closed: the session is over
            pass

    async def _start_posture(self, robot: NaoqiRobot) -> None:
        """Read the posture, publish it, then follow Naoqi's posture events; a failure
        is logged and leaves ``posture`` at ``None`` (specs/bridge.md "Posture")."""
        try:
            names = await asyncio.to_thread(robot.get_posture)
            await asyncio.to_thread(robot.subscribe_posture, self._forward_posture)
        except Exception:
            logger.warning(
                "Posture read or subscription failed; posture stays None",
                exc_info=True,
            )
            return
        self._posture_names = names
        self._publish_posture()

    def _end_posture(self) -> None:
        if self._posture_read is not None:
            self._posture_read.cancel()
            self._posture_read = None
        self._posture_names = None
        self._moving_to = None
        self._move_run = None
        if self._posture.value is not None:
            self._posture.set(None)

    def _publish_posture(self) -> None:
        """Publish the posture state, when any of its fields changed."""
        if self._posture_names is None:
            return
        posture, family = self._posture_names
        current = self._posture.value
        if current is not None and (
            current.posture,
            current.family,
            current.moving,
            current.moving_to,
        ) == (posture, family, self._move_run is not None, self._moving_to):
            return
        self._posture.set(
            PostureState(
                posture,
                family,
                self._move_run is not None,
                self._moving_to,
                time.monotonic(),
            )
        )

    def _forward_posture(self, key: PostureKey, value: str) -> None:
        """Naoqi's posture callback, on Naoqi's thread: apply it on the bridge's loop."""
        loop = self._loop
        if loop is None or key not in POSTURE_KEYS:
            return
        try:
            loop.call_soon_threadsafe(self._apply_posture_event, key, str(value))
        except RuntimeError:  # the loop is closed: the session is over
            pass

    def _apply_posture_event(self, key: PostureKey, value: str) -> None:
        if self._posture_names is None:
            return
        posture, family = self._posture_names
        if key == "PostureChanged":
            posture = value
        else:
            family = value
        self._posture_names = (posture, family)
        self._publish_posture()

    def _posture_move(
        self, target: str | None
    ) -> Callable[[asyncio.Future[Any]], None]:
        """The ``started`` hook of a verb that moves the robot (to ``target``, when it
        has one): ``moving`` while its robot call runs, then read where it ended."""

        def started(run: asyncio.Future[Any]) -> None:
            self._moving_to = target
            self._move_run = run
            self._publish_posture()
            run.add_done_callback(self._posture_move_ended)

        return started

    def _posture_move_ended(self, run: asyncio.Future[Any]) -> None:
        robot = self._robot if self._started else None
        if self._move_run is not run or robot is None:
            return
        self._posture_read = asyncio.ensure_future(self._read_posture(robot, run))

    async def _read_posture(self, robot: NaoqiRobot, run: asyncio.Future[Any]) -> None:
        """Naoqi's last event lags a move's end: read the posture it ended in, then
        clear ``moving`` and ``moving_to``, unless a newer move began meanwhile."""
        try:
            names: tuple[str, str] | None = await asyncio.to_thread(robot.get_posture)
        except Exception:
            logger.debug("Reading the posture after a move failed", exc_info=True)
            names = None
        if self._move_run is not run:
            return
        self._move_run = None
        self._moving_to = None
        if names is not None and self._posture_names is not None:
            self._posture_names = names
        self._publish_posture()

    async def _posture_settled(self) -> None:
        """Wait for the read that ends the bridge's last posture move."""
        read = self._posture_read
        if read is not None:
            await asyncio.shield(read)

    async def _joints_loop(self, robot: NaoqiRobot, period_s: float) -> None:
        while True:
            try:
                names, angles = await asyncio.to_thread(robot.get_joints)
                self._joints.set(
                    JointsState(tuple(names), tuple(angles), time.monotonic())
                )
            except Exception:
                logger.exception("Joints read failed")
            await asyncio.sleep(period_s)

    # endregion

    # region Verbs

    async def _act[T](
        self,
        verb: str,
        call: Callable[[NaoqiRobot], T],
        started: Callable[[asyncio.Future[T]], None] | None = None,
    ) -> T:
        """Run ``call`` on the robot off the loop; ``started`` is handed its future.
        ``NotRunningError`` while stopped; a robot exception becomes
        ``CommandFailedError``, chained to it. Cancelled, it returns at once and the
        call runs on to its end in its thread."""
        return await self._call(verb, self._running_robot(), call, started)

    @staticmethod
    async def _call[T](
        verb: str,
        robot: NaoqiRobot,
        call: Callable[[NaoqiRobot], T],
        started: Callable[[asyncio.Future[T]], None] | None = None,
    ) -> T:
        run = asyncio.ensure_future(asyncio.to_thread(call, robot))
        if started is not None:
            started(run)
        try:
            return await asyncio.shield(run)
        except asyncio.CancelledError:
            run.add_done_callback(_drop_outcome)  # the caller gets the cancel only
            raise
        except BridgeError:  # the seam's own verdict (NotSupportedError)
            raise
        except Exception as e:
            raise CommandFailedError(f"{verb} failed: {e or type(e).__name__}") from e

    async def _span[T](
        self,
        verb: str,
        call: Callable[[NaoqiRobot], T],
        stop: Callable[[NaoqiRobot], None],
        started: Callable[[asyncio.Future[T]], None] | None = None,
    ) -> T:
        """Run the spanning robot ``call`` like ``_act``; ``started`` is handed its
        future. Cancelled, it sends ``stop`` and waits for ``call`` to return before
        re-raising, so the robot has stopped what the verb started (specs/bridge.md
        "How a spanning verb stops")."""
        robot = self._running_robot()
        run = asyncio.ensure_future(asyncio.to_thread(call, robot))
        if started is not None:
            started(run)
        try:
            return await asyncio.shield(run)
        except asyncio.CancelledError:
            run.add_done_callback(_drop_outcome)  # the caller gets the cancel only
            with contextlib.suppress(asyncio.CancelledError):
                await _owned(self._stop_span(verb, robot, run, stop))
            raise
        except Exception as e:
            raise CommandFailedError(f"{verb} failed: {e or type(e).__name__}") from e

    async def _stop_span(
        self,
        verb: str,
        robot: NaoqiRobot,
        run: asyncio.Future[Any],
        stop: Callable[[NaoqiRobot], None],
        attempts: int = STOP_ATTEMPTS,
    ) -> None:
        for _ in range(attempts):
            if run.done():
                return
            try:
                await asyncio.to_thread(stop, robot)
            except Exception:
                logger.warning("%s: stopping it failed", verb, exc_info=True)
                return
            await asyncio.wait({run}, timeout=STOP_RETRY_S)
        if not run.done():
            logger.warning(
                "%s: the robot did not confirm the stop after %d attempts",
                verb,
                STOP_ATTEMPTS,
            )

    def _warn_unknown_exclusive_names(self, packages: list[dict[str, Any]]) -> None:
        """Log the ``exclusive.behaviors`` names that match no behavior and no package
        installed: one config serves several robots, so they are ignored, not refused."""
        installed: set[str] = set()
        for behavior in _parse_behaviors(packages):
            installed.add(behavior.behavior_name)
            installed.add(behavior.package_uuid)
        unknown = [n for n in self._config.exclusive.behaviors if n not in installed]
        if unknown:
            logger.warning(
                "exclusive.behaviors: not installed on this robot, ignored: %s",
                ", ".join(unknown),
            )

    def is_exclusive(self, kind: ExclusiveKind, item_id: str) -> bool:
        """Whether the catalog item ``item_id`` of ``kind`` plays alone (specs/bridge.md
        "Exclusive behaviors"): its kind is exclusive, or its behavior is named. A
        reaction type plays one of several behaviors, picked at random: it plays alone
        when every one of them is named. ``False`` for an id the catalog doesn't hold."""
        exclusive = self._config.exclusive
        if kind in exclusive.kinds:
            return True
        catalog = self._catalog
        if kind == "reaction":
            behaviors = catalog.reactions.get(item_id) or []
            return bool(behaviors) and all(
                exclusive.names(b.behavior_name) for b in behaviors
            )
        entries: Mapping[str, BehaviorInfos] = {
            "app": catalog.apps,
            "dance": catalog.dances,
            "body_action": catalog.body_actions,
        }[kind]
        entry = entries.get(item_id)
        return entry is not None and exclusive.names(entry.behavior_name)

    def _exclusive_playing(self) -> str | None:
        """The exclusive behavior playing, as a message names it; ``None`` when none
        is. A catalog item is named by its kind and id, any other behavior by its name."""
        exclusive = self._config.exclusive
        for (kind, item_id), behavior in self._running.items():
            if exclusive.covers(_EXCLUSIVE_KIND[kind], behavior):
                return f"{_KIND_WORD[kind]} '{item_id}'"
        catalog_runs = set(self._running.values())
        for behavior in self._running_behaviors:
            if behavior not in catalog_runs and exclusive.covers(None, behavior):
                return f"behavior '{behavior}'"
        return None

    def _in_flight(self) -> str | None:
        """What the bridge has in flight that an exclusive item doesn't start over."""
        if self._speaking:
            return "the robot is speaking"
        if self._move_run is not None and not self._move_run.done():
            return "the robot is changing posture"
        for kind, item_id in self._running:
            return f"{_KIND_WORD[kind]} '{item_id}' is playing"
        if self._running_behaviors:
            return f"behavior '{self._running_behaviors[0]}' is running"
        return None

    def _require_free(self, verb: str) -> None:
        """``BusyError`` while an exclusive item plays (specs/bridge.md "Exclusive
        behaviors"). ``NotRunningError`` first while stopped."""
        self._running_robot()
        playing = self._exclusive_playing()
        if playing is not None:
            raise BusyError(
                f"{verb}: {playing} is playing and runs alone; "
                "stop it or wait for it to end"
            )

    def _require_alone(
        self, verb: str, kind: str | None, item_id: str, behavior_name: str
    ) -> None:
        """``BusyError`` when the behavior ``behavior_name``, run as the catalog item
        ``(kind, item_id)`` or outside the catalog (``kind`` ``None``), plays alone and
        would start over something in flight."""
        exclusive_kind = _EXCLUSIVE_KIND[kind] if kind is not None else None
        if not self._config.exclusive.covers(exclusive_kind, behavior_name):
            return
        busy = self._in_flight()
        if busy is not None:
            what = (
                f"{_KIND_WORD[kind]} '{item_id}'"
                if kind is not None
                else f"behavior '{behavior_name}'"
            )
            raise BusyError(
                f"{verb}: {what} runs alone, and {busy}; start it once nothing else runs"
            )

    def _require_capability(
        self, verb: str, capability: RobotCapability, what: str
    ) -> None:
        """``NotSupportedError`` when the robot doesn't offer ``capability``
        (specs/bridge.md "Capabilities")."""
        if capability not in self._capabilities:
            raise NotSupportedError(f"{verb}: this robot has no {what}")

    async def _require_awake(self, verb: str) -> None:
        """``MotorsOffError`` unless the robot's motors are on. The robot is asked each
        time: it can go to rest without the bridge (fall manager, chest button)."""
        if not await self._act(verb, lambda r: r.is_awake()):
            raise MotorsOffError(f"{verb}: the motors are off; call wake_up() first")

    async def is_awake(self) -> bool:
        """Whether the robot's motors are on, asked of the robot each time: it can go
        to rest without the bridge (fall manager, chest button). A read: it needs the
        connection only, not a running bridge."""
        return await self._call("is_awake", self.robot, lambda r: r.is_awake())

    async def set_tts_language(self, language: str) -> None:
        """Set the text-to-speech language (e.g. 'English', 'French')."""
        self._running_robot()  # NotRunningError while stopped
        async with self._changing():
            await self._act("set_tts_language", lambda r: r.set_language(language))
            self._note(language=language)

    async def say(self, text: str) -> None:
        """Make the robot say ``text`` (animated speech); returns once spoken.
        Cancelling it stops the speech."""
        self._require_free("say")
        await self._settled()
        self._require_free("say")
        self._speaking += 1
        try:
            await self._span("say", lambda r: r.say(text), lambda r: r.stop_speech())
        finally:
            self._speaking -= 1

    async def stop_say(self) -> None:
        """Stop the robot talking."""
        await self._act("stop_say", lambda r: r.stop_speech())

    async def wake_up(self) -> None:
        """Enable the robot motors."""
        self._require_free("wake_up")
        async with self._changing():
            self._require_free("wake_up")
            await self._act("wake_up", lambda r: r.wake_up())
            self._note(awake=True)

    async def rest(self) -> None:
        """Relax into a safe posture (Naoqi's choice: Crouch from Stand) and disable
        the robot motors."""
        self._require_free("rest")
        async with self._changing():
            self._require_free("rest")
            await self._act(
                "rest", lambda r: r.rest(), started=self._posture_move(None)
            )
            self._note(awake=False)
            await self._posture_settled()

    def _require_posture(self, verb: str, posture: str) -> None:
        """``NotSupportedError`` when the robot names its postures and ``posture`` isn't
        one: a Pepper has no Sit. A robot that names none is asked anyway."""
        info = self.robot_info
        if info.postures and posture not in info.postures:
            robot = _MODEL_NAMES[info.model] if info.model else "this robot"
            raise NotSupportedError(
                f"{verb}: {robot} has no {posture} posture; "
                f"it has {', '.join(info.postures)}"
            )

    async def _go_to_posture(self, verb: str, posture: str) -> None:
        self._running_robot()  # NotRunningError while stopped, before the posture
        self._require_posture(verb, posture)
        self._require_free(verb)
        async with self._changing():
            await self._require_awake(verb)
            self._require_free(verb)  # again: an exclusive item may have started
            reached = await self._span(
                verb,
                lambda r: r.go_to_posture(posture, POSTURE_SPEED, POSTURE_MAX_TRIES),
                lambda r: r.stop_posture(),
                started=self._posture_move(posture),
            )
            await self._posture_settled()
            if not reached:
                raise CommandFailedError(
                    f"{verb} failed: the robot did not reach the {posture} posture"
                )
            names = self._posture_names
            self._note(
                posture=posture,
                posture_family=names[1] if names is not None else None,
            )

    async def stand_up(self) -> None:
        """Go to the Stand posture; cancelling it stops the move."""
        await self._go_to_posture("stand_up", "Stand")

    async def sit_down(self) -> None:
        """Go to the Sit posture; cancelling it stops the move. ``NotSupportedError``
        on a robot without one (a Pepper)."""
        await self._go_to_posture("sit_down", "Sit")

    async def change_eyes_color(self, color: str) -> None:
        """Change the eyes color ('white', 'red', 'green', 'blue', 'yellow', 'magenta', 'cyan')."""
        self._require_free("change_eyes_color")
        async with self._changing():
            self._require_free("change_eyes_color")
            await self._act("change_eyes_color", lambda r: r.fade_eyes(color))
            self._eyes = color
            self._note(eyes=color)

    async def start_awareness(
        self,
        *,
        engagement_mode: EngagementMode = "Unengaged",
        tracking_mode: TrackingMode = "Head",
        person_id: int | None = None,
    ) -> None:
        """Start Naoqi's basic awareness, which turns the robot toward people and
        stimuli, or change it while it runs (specs/awareness.md).

        ``person_id`` (a ``Person.person_id``) has it engage that person; left out, it
        chooses whom to follow itself. Naoqi cannot disengage a person, so returning
        to automatic from an engaged person restarts awareness. Whom awareness then
        follows is ``bridge.awareness.value.tracked_person_id``. ``ValueError`` for an
        unknown mode, or a person ``bridge.people`` doesn't hold while it runs."""
        verb = "start_awareness"
        self._running_robot()  # NotRunningError while stopped, before the values
        if engagement_mode not in ENGAGEMENT_MODES:
            raise ValueError(
                f"unknown engagement_mode {engagement_mode!r}; "
                f"choose from {', '.join(ENGAGEMENT_MODES)}"
            )
        if tracking_mode not in TRACKING_MODES:
            raise ValueError(
                f"unknown tracking_mode {tracking_mode!r}; "
                f"choose from {', '.join(TRACKING_MODES)}"
            )
        people = self.people.value
        if (
            person_id is not None
            and people.active
            and person_id not in {p.person_id for p in people.people}
        ):
            present = ", ".join(str(p.person_id) for p in people.people) or "nobody"
            raise ValueError(f"person {person_id} is not present; present: {present}")
        self._require_capability(
            verb, "awareness", "basic awareness (ALBasicAwareness)"
        )
        self._require_free(verb)
        async with self._changing(), self._awareness_lock:
            self._require_free(verb)
            current = self.awareness.value
            if person_id is None and current.engaged_person_id is not None:
                await self._act(verb, lambda r: r.stop_awareness())
            await self._act(
                verb, lambda r: r.start_awareness(engagement_mode, tracking_mode)
            )
            self._note(awareness=AwarenessRead(True, engagement_mode, tracking_mode))
            if person_id is not None:
                # Naoqi's answer is no verdict: a Nao answers True, the 2.1 and 2.8
                # sims False with no reason logged, and both engage the person. The
                # person followed, from HumanTracked, confirms it.
                accepted = await self._act(verb, lambda r: r.engage_person(person_id))
                if not accepted:
                    logger.debug("engagePerson(%d) answered False", person_id)
            await self._awareness.refresh(person_id)

    async def stop_awareness(self) -> None:
        """Stop basic awareness; ``bridge.awareness`` then follows nobody."""
        self._running_robot()  # NotRunningError while stopped
        async with self._changing(), self._awareness_lock:
            await self._act("stop_awareness", lambda r: r.stop_awareness())
            current = self.awareness.value
            self._note(
                awareness=AwarenessRead(
                    False,
                    current.engagement_mode or "Unengaged",
                    current.tracking_mode or "Head",
                )
            )
            await self._awareness.refresh(None)

    async def set_face_detection(self, enabled: bool) -> None:
        """Run Naoqi's face detection for ``bridge.faces``, or stop it
        (specs/perception.md "Verbs")."""
        await self._perception_switch(
            "set_face_detection",
            self._perception.set_faces,
            enabled,
            "faces",
            "face detection (ALFaceDetection)",
        )

    async def set_people_perception(self, enabled: bool) -> None:
        """Run Naoqi's people perception for ``bridge.people``, or stop it; stopped,
        everyone present leaves as ``"stopped"``."""
        await self._perception_switch(
            "set_people_perception",
            self._perception.set_people,
            enabled,
            "people",
            "people perception (ALPeoplePerception)",
        )

    async def _perception_switch(
        self,
        verb: str,
        switch: Callable[[bool], Coroutine[Any, Any, None]],
        on: bool,
        capability: RobotCapability,
        what: str,
    ) -> None:
        self._running_robot()  # NotRunningError while stopped
        if on:
            self._require_capability(verb, capability, what)
        try:
            await switch(on)
        except Exception as e:
            raise CommandFailedError(f"{verb} failed: {e or type(e).__name__}") from e

    async def set_breathing_enabled(self, enabled: bool, chain_name: str) -> None:
        """Enable or disable breathing on a chain (e.g. 'Body'); enabling it needs the
        motors on."""
        if enabled:
            self._require_free("set_breathing_enabled")
        else:
            self._running_robot()  # NotRunningError while stopped
        async with self._changing():
            if enabled:
                await self._require_awake("set_breathing_enabled")
                self._require_free("set_breathing_enabled")  # again, after the awaits
            await self._act(
                "set_breathing_enabled",
                lambda r: r.set_breathing(chain_name, enabled),
            )
            target = self._target
            if target is not None:
                target.set_breathing(chain_name, enabled)

    async def run_behavior(self, behavior_name: str) -> None:
        """Run an installed behavior (motors on); returns when it ends. Cancelling it
        stops the behavior."""
        self._require_free("run_behavior")
        self._require_alone("run_behavior", None, behavior_name, behavior_name)
        await self._settled()
        await self._require_awake("run_behavior")

        def ready() -> None:
            # Again, right before it is tracked: something may have started meanwhile.
            self._running_robot()  # the session may have stopped during the read
            self._require_free("run_behavior")
            self._require_alone("run_behavior", None, behavior_name, behavior_name)

        await self._run_behavior(behavior_name, ready)

    async def _run_behavior(
        self, behavior_name: str, ready: Callable[[], None] | None = None
    ) -> None:
        """Run a behavior, tracked in ``current_behaviors`` until it ends (or, when
        cancelled, until it has stopped). With ``restore_after_behaviors``, the state is
        read before the first behavior and put back after the last, which this verb
        waits for (specs/state.md "Restoring after behaviors"). ``ready`` runs once
        the state is read, right before the behavior is tracked and sent, with no
        await between: tracked means sent."""
        runs = self._behavior_runs
        run: asyncio.Future[Any] | None = None
        tracked = False
        session = self._session
        restoring = self._config.state.restore_after_behaviors
        if restoring:
            self._behaviors_in_flight += 1

        def started(future: asyncio.Future[Any]) -> None:
            nonlocal run
            run = runs[behavior_name] = future

        try:
            if restoring:
                await self._settled()  # a restore in flight ends before the read
                await self._before_behavior()
            if ready is not None:
                ready()
            self._running_behaviors.append(behavior_name)
            tracked = True
            await self._span(
                "run_behavior",
                lambda r: r.run_behavior(behavior_name),
                lambda r: r.stop_behavior(behavior_name),
                started,
            )
        finally:
            if tracked and behavior_name in self._running_behaviors:  # stop() clears it
                self._running_behaviors.remove(behavior_name)
            if run is not None and runs.get(behavior_name) is run:
                del runs[behavior_name]
            if restoring and self._session == session:  # a later session restarts it
                self._behaviors_in_flight -= 1
                if self._behaviors_in_flight == 0:
                    await self._after_behaviors()

    async def stop_behavior(self, behavior_name: str) -> None:
        """Stop a running behavior."""
        await self._act("stop_behavior", lambda r: r.stop_behavior(behavior_name))

    # endregion

    # region Catalog verbs

    def _entry[T](self, kind: str, entries: Mapping[str, T], item_id: str) -> T:
        """The catalog entry ``item_id`` of ``kind``. ``NotRunningError`` while stopped;
        ``ValueError`` naming the known ids for an unknown one."""
        self._running_robot()  # NotRunningError while stopped
        entry = entries.get(item_id)
        if entry is None:
            known = ", ".join(entries) or "none"
            raise ValueError(f"unknown {kind} '{item_id}' (known: {known})")
        return entry

    async def _play(
        self, verb: str, kind: str, item_id: str, behavior_name: str
    ) -> None:
        """Run ``behavior_name`` for the catalog item ``(kind, item_id)`` (motors on),
        tracked as playing until it ends. Refused while an exclusive item plays, and,
        when it is exclusive itself, while anything is in flight; both checked again
        right before it is tracked, with no await between (specs/bridge.md
        "Exclusive behaviors")."""
        self._require_free(verb)
        self._require_alone(verb, kind, item_id, behavior_name)
        await self._settled()
        await self._require_awake(verb)
        key = (kind, item_id)
        tracked = False

        def track() -> None:
            nonlocal tracked
            self._running_robot()  # the session may have stopped during the read
            self._require_free(verb)
            self._require_alone(verb, kind, item_id, behavior_name)
            self._running[key] = behavior_name
            tracked = True

        try:
            await self._run_behavior(behavior_name, track)
        finally:
            if tracked and self._running.get(key) == behavior_name:
                del self._running[key]

    async def _stop(self, kind: str, known: Mapping[str, object], item_id: str) -> None:
        """Stop the behavior playing for ``(kind, item_id)``; ``ValueError`` for an
        unknown id, ``NotPlayingError`` for one that isn't playing."""
        self._entry(kind, known, item_id)
        behavior_name = self._running.get((kind, item_id))
        if behavior_name is None:
            raise NotPlayingError(f"{kind} '{item_id}' is not playing")
        await self.stop_behavior(behavior_name)
        # The stop may have beaten the behavior to Naoqi, which then plays it anyway:
        # confirm the stop as a cancelled verb does (specs/bridge.md "Catalog verbs").
        run = self._behavior_runs.get(behavior_name)
        if run is None or run.done():
            return
        await asyncio.wait({run}, timeout=STOP_RETRY_S)
        await self._stop_span(
            f"stop {kind}",
            self.robot,
            run,
            lambda r: r.stop_behavior(behavior_name),
            attempts=STOP_ATTEMPTS - 1,
        )

    def _playing(self, kind: str) -> tuple[str, ...]:
        return tuple(item_id for k, item_id in self._running if k == kind)

    @property
    def current_dances(self) -> tuple[str, ...]:
        return self._playing("dance")

    @property
    def current_body_actions(self) -> tuple[str, ...]:
        return self._playing("body action")

    @property
    def current_apps(self) -> tuple[str, ...]:
        return self._playing("app")

    @property
    def current_expressive_reactions(self) -> Mapping[str, str]:
        """Reaction type → the behavior ``expressive_reaction`` is playing for it."""
        return MappingProxyType(
            {
                item_id: behavior
                for (k, item_id), behavior in self._running.items()
                if k == "reaction type"
            }
        )

    @property
    def current_behaviors(self) -> tuple[str, ...]:
        """Every behavior ``run_behavior`` is running, catalog verbs included."""
        return tuple(self._running_behaviors)

    def get_dance_behaviors(self) -> list[BehaviorInfos]:
        return list(self._catalog.dances.values())

    async def dance(self, dance_id: str) -> None:
        """Run a dance from ``get_dance_behaviors``; returns when it ends.
        Cancelling it stops the behavior."""
        dance = self._entry("dance", self._catalog.dances, dance_id)
        await self._play("dance", "dance", dance_id, dance.behavior_name)

    async def stop_dance(self, dance_id: str) -> None:
        await self._stop("dance", self._catalog.dances, dance_id)

    def get_expressive_reaction_types(self) -> list[str]:
        return list(self._catalog.reactions)

    async def expressive_reaction(self, reaction_type: str) -> None:
        """Play a random reaction of ``reaction_type``; returns when it ends.
        Cancelling it stops the behavior."""
        reactions = self._entry("reaction type", self._catalog.reactions, reaction_type)
        if not reactions:
            raise ValueError(
                f"no behaviors installed for reaction type '{reaction_type}'"
            )
        behavior_name = random.choice(reactions).behavior_name
        await self._play(
            "expressive_reaction", "reaction type", reaction_type, behavior_name
        )

    async def stop_expressive_reaction(self, reaction_type: str) -> None:
        """Stop the reaction ``expressive_reaction`` is playing for ``reaction_type``."""
        await self._stop("reaction type", self._catalog.reactions, reaction_type)

    def get_body_action_behaviors(self) -> list[BehaviorInfos]:
        return list(self._catalog.body_actions.values())

    async def body_action(self, body_action_id: str) -> None:
        """Run a body action from ``get_body_action_behaviors``; returns when it ends.
        Cancelling it stops the behavior."""
        action = self._entry("body action", self._catalog.body_actions, body_action_id)
        await self._play(
            "body_action", "body action", body_action_id, action.behavior_name
        )

    async def stop_body_action(self, body_action_id: str) -> None:
        await self._stop("body action", self._catalog.body_actions, body_action_id)

    def get_app_behaviors(self) -> list[BehaviorInfos]:
        return list(self._catalog.apps.values())

    async def run_app(self, app_id: str) -> None:
        """Run an installed app from ``get_app_behaviors``; returns when it ends.
        Cancelling it stops the behavior."""
        app = self._entry("app", self._catalog.apps, app_id)
        await self._play("run_app", "app", app_id, app.behavior_name)

    async def stop_app(self, app_id: str) -> None:
        await self._stop("app", self._catalog.apps, app_id)

    # endregion
