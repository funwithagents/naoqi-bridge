"""Bridge configuration: ``NaoqiBridgeConfig`` and its blocks (specs/config.md).

One declarative description of which robot to drive and what to stream from it, built
in code or loaded with the ``from_dict`` / ``from_json`` / ``from_json_file`` trio.
Invalid input raises ``ConfigError`` naming the offending key path. Each block checks
its own ranges on construction; the loaders also check shape, types and unknown keys.

A default is declared once, on the dataclass field: ``parse_block`` reads only the
keys present in the JSON and lets the dataclass apply its defaults for the rest. The
value readers (``as_*``), ``parse_block`` and the ``JsonConfig`` base are public so
configs that wrap a ``NaoqiBridgeConfig`` (the servers') validate the same way. This
module imports neither ``qi`` nor ``mcp`` nor ``websockets``, and naoqi-sim's and
naoqi-viewer's config modules only when it reads a ``sim.config`` (specs/sim.md) or a
``viewer.config`` (specs/viewer.md).
"""

from __future__ import annotations

import importlib
import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Self

if TYPE_CHECKING:
    from naoqi_sim import NaoqiSimConfig
    from naoqi_viewer import NaoqiViewerConfig

__all__ = [
    "ABILITIES",
    "AUDIO_CHANNELS",
    "BACKENDS",
    "BREATH_CHAINS",
    "BREATH_LEAVES",
    "CAMERA_RESOLUTIONS",
    "DEPTH_CAMERA_RESOLUTIONS",
    "ENGAGEMENT_MODES",
    "EXCLUSIVE_KINDS",
    "SIM_SPAWNS",
    "TRACKING_MODES",
    "Ability",
    "AbilitySettings",
    "AudioChannel",
    "AudioStream",
    "AwarenessSettings",
    "Backend",
    "BreathChain",
    "CameraResolution",
    "CameraStream",
    "CameraStreams",
    "ConfigError",
    "DepthCameraResolution",
    "DepthCameraStream",
    "EngagementMode",
    "ExclusiveKind",
    "ExclusiveSettings",
    "JointsStream",
    "JsonConfig",
    "LedSettings",
    "MissingExtraError",
    "NaoqiBridgeConfig",
    "PerceptionModuleSettings",
    "PerceptionSettings",
    "Reader",
    "RobotSettings",
    "SimSettings",
    "SimSpawn",
    "StateChange",
    "StateSettings",
    "StreamSettings",
    "TrackingMode",
    "ViewerSettings",
    "as_bool",
    "as_choice",
    "as_int",
    "as_number",
    "as_str",
    "key_path",
    "parse_block",
]

type Backend = Literal["real", "fake", "sim"]
type AudioChannel = Literal["front", "rear", "left", "right"]
type SimSpawn = Literal["never", "auto", "always"]
type CameraResolution = Literal["qqvga", "qvga", "vga", "4vga"]
# The depth camera serves QVGA at most; asked for more, it serves 80x60 (specs/depth_camera.md).
type DepthCameraResolution = Literal["qqvga", "qvga"]
BACKENDS: tuple[Backend, ...] = ("real", "fake", "sim")
AUDIO_CHANNELS: tuple[AudioChannel, ...] = ("front", "rear", "left", "right")
# The catalog kinds an `exclusive` block can name whole (specs/bridge.md "Exclusive
# behaviors").
type ExclusiveKind = Literal["app", "dance", "reaction", "body_action"]
EXCLUSIVE_KINDS: tuple[ExclusiveKind, ...] = ("app", "dance", "reaction", "body_action")

# ALBasicAwareness's modes, by their Naoqi names (specs/awareness.md): how long it
# stays on someone, and how it follows them.
type EngagementMode = Literal["Unengaged", "SemiEngaged", "FullyEngaged"]
ENGAGEMENT_MODES: tuple[EngagementMode, ...] = (
    "Unengaged",
    "SemiEngaged",
    "FullyEngaged",
)
type TrackingMode = Literal["Head", "BodyRotation", "WholeBody", "MoveContextually"]
TRACKING_MODES: tuple[TrackingMode, ...] = (
    "Head",
    "BodyRotation",
    "WholeBody",
    "MoveContextually",
)
SIM_SPAWNS: tuple[SimSpawn, ...] = ("never", "auto", "always")

# The robot's state (specs/state.md): the chains breathing takes (the groups and the
# four leaves the state holds), the autonomous abilities. Autonomous Life is not one of
# its settings: the bridge disables it for the session ("Autonomous Life").
type BreathChain = Literal["Body", "Arms", "Head", "LArm", "RArm", "Legs"]
BREATH_CHAINS: tuple[BreathChain, ...] = (
    "Body",
    "Arms",
    "Head",
    "LArm",
    "RArm",
    "Legs",
)
BREATH_LEAVES: tuple[BreathChain, ...] = ("Head", "LArm", "RArm", "Legs")
type Ability = Literal[
    "blinking", "background_movement", "listening_movement", "speaking_movement"
]
ABILITIES: tuple[Ability, ...] = (
    "blinking",
    "background_movement",
    "listening_movement",
    "speaking_movement",
)
CAMERA_RESOLUTIONS: tuple[CameraResolution, ...] = ("qqvga", "qvga", "vga", "4vga")
DEPTH_CAMERA_RESOLUTIONS: tuple[DepthCameraResolution, ...] = ("qqvga", "qvga")
# The frame rates a camera stream may ask of Naoqi, inclusive.
CAMERA_FPS_RANGE = (1, 30)

# What to install for the sim backend.
SIM_EXTRA = "naoqi-bridge[sim]"
# What to install for the viewer; the sim extra brings it too.
VIEWER_EXTRA = "naoqi-bridge[viewer]"

# Turns a raw JSON value found at a key path into a field's value, or raises
# ``ConfigError``. A block's ``parse`` classmethod is one too.
type Reader[T] = Callable[[Any, str], T]


class ConfigError(ValueError):
    """A malformed configuration. ``key`` is the offending key path (empty when the
    error isn't about one key) and ``detail`` the complaint; ``str()`` joins them."""

    def __init__(self, detail: str, *, key: str = "") -> None:
        super().__init__(f"{key} {detail}" if key else detail)
        self.key = key
        self.detail = detail


class MissingExtraError(ConfigError):
    """A config the loader refuses for want of an extra (naoqi-sim, naoqi-viewer), not
    for anything in it: ``extra`` is what to install (specs/config.md "Validation")."""

    def __init__(self, detail: str, *, key: str, extra: str) -> None:
        super().__init__(detail, key=key)
        self.extra = extra


def key_path(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


# region Value readers


def as_bool(value: Any, key: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"must be a boolean, got {value!r}", key=key)
    return value


def as_int(value: Any, key: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"must be an integer, got {value!r}", key=key)
    return value


def as_number(value: Any, key: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"must be a number, got {value!r}", key=key)
    return float(value)


def as_str(value: Any, key: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"must be a string, got {value!r}", key=key)
    return value


def as_choice[C: str](choices: tuple[C, ...]) -> Reader[C]:
    def read(value: Any, key: str) -> C:
        for choice in choices:
            if value == choice:
                return choice
        expected = ", ".join(repr(c) for c in choices)
        raise ConfigError(f"must be one of {expected}, got {value!r}", key=key)

    return read


def parse_block[T](
    factory: Callable[..., T], data: Any, path: str, **readers: Reader[Any]
) -> T:
    """Build the block ``factory`` from the JSON object ``data`` found at ``path``.

    ``readers`` names the allowed keys and how to read each; a key that's absent is
    left to the dataclass default, an unknown one is an error. The block's own
    validation errors (``__post_init__``) are prefixed with ``path``.
    """
    if not isinstance(data, dict):
        raise ConfigError(
            f"must be an object, got {type(data).__name__}", key=path or "config"
        )
    obj: dict[str, Any] = data
    for key in obj:
        if key not in readers:
            raise ConfigError(
                f"unknown key {key_path(path, key)!r}; expected one of: "
                + ", ".join(readers)
            )
    kwargs = {
        name: reader(obj[name], key_path(path, name))
        for name, reader in readers.items()
        if name in obj
    }
    try:
        return factory(**kwargs)
    except MissingExtraError as e:  # keeps saying it is the machine's, not the file's
        raise MissingExtraError(
            e.detail, key=key_path(path, e.key), extra=e.extra
        ) from None
    except ConfigError as e:
        raise ConfigError(e.detail, key=key_path(path, e.key)) from None


def _require(condition: bool, key: str, detail: str) -> None:
    if not condition:
        raise ConfigError(detail, key=key)


# endregion


class JsonConfig:
    """The loader trio, shared by every config class: ``from_json_file`` reads,
    ``from_json`` parses, ``from_dict`` validates and builds."""

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        """Validate ``data`` found at key ``path`` and build the block."""
        raise NotImplementedError

    @classmethod
    def from_dict(cls, data: Any) -> Self:
        return cls.parse(data, "")

    @classmethod
    def from_json(cls, text: str) -> Self:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise ConfigError(f"invalid JSON: {e}") from e
        return cls.from_dict(data)

    @classmethod
    def from_json_file(cls, path: str | Path) -> Self:
        file = Path(path)
        try:
            text = file.read_text(encoding="utf-8")
        except OSError as e:
            raise ConfigError(f"cannot read config file {file}: {e}") from e
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise ConfigError(f"{file}: invalid JSON: {e}") from e
        return cls.from_dict(data)


@dataclass(frozen=True)
class RobotSettings(JsonConfig):
    """Where the real robot is; validated but not applied on ``fake``."""

    ip: str = ""
    port: int = 9559
    # A host that doesn't answer would otherwise hold the connection for the OS TCP
    # timeout (over a minute).
    connect_timeout_s: float = 5.0

    def __post_init__(self) -> None:
        _require(self.port > 0, "port", f"must be a positive integer, got {self.port}")
        _require(
            math.isfinite(self.connect_timeout_s) and self.connect_timeout_s > 0,
            "connect_timeout_s",
            f"must be a positive, finite number, got {self.connect_timeout_s}",
        )

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(
            cls,
            data,
            path,
            ip=as_str,
            port=as_int,
            connect_timeout_s=as_number,
        )


@dataclass(frozen=True)
class JointsStream(JsonConfig):
    enabled: bool = False
    period_s: float = 0.2

    def __post_init__(self) -> None:
        _require(
            math.isfinite(self.period_s) and self.period_s > 0,
            "period_s",
            f"must be a positive, finite number, got {self.period_s}",
        )

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(cls, data, path, enabled=as_bool, period_s=as_number)


@dataclass(frozen=True)
class AudioStream(JsonConfig):
    enabled: bool = False
    channel: AudioChannel = "front"

    def __post_init__(self) -> None:
        _require(
            self.channel in AUDIO_CHANNELS,
            "channel",
            f"must be one of {', '.join(map(repr, AUDIO_CHANNELS))}, "
            f"got {self.channel!r}",
        )

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(
            cls, data, path, enabled=as_bool, channel=as_choice(AUDIO_CHANNELS)
        )


@dataclass(frozen=True)
class CameraStream(JsonConfig):
    """One camera's feed (specs/camera.md "Config"): the resolution and rate asked of
    Naoqi, which are also the feed's pull rate."""

    enabled: bool = False
    resolution: CameraResolution = "qvga"
    fps: int = 10

    def __post_init__(self) -> None:
        _require(
            self.resolution in CAMERA_RESOLUTIONS,
            "resolution",
            f"must be one of {', '.join(map(repr, CAMERA_RESOLUTIONS))}, "
            f"got {self.resolution!r}",
        )
        _require_camera_fps(self.fps)

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(
            cls,
            data,
            path,
            enabled=as_bool,
            resolution=as_choice(CAMERA_RESOLUTIONS),
            fps=as_int,
        )


def _require_camera_fps(fps: int) -> None:
    low, high = CAMERA_FPS_RANGE
    _require(
        not isinstance(fps, bool) and isinstance(fps, int) and low <= fps <= high,
        "fps",
        f"must be an integer from {low} to {high}, got {fps!r}",
    )


@dataclass(frozen=True)
class CameraStreams(JsonConfig):
    """The robot's two cameras, each with its own block."""

    top: CameraStream = field(default_factory=CameraStream)
    bottom: CameraStream = field(default_factory=CameraStream)

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(
            cls, data, path, top=CameraStream.parse, bottom=CameraStream.parse
        )


@dataclass(frozen=True)
class DepthCameraStream(JsonConfig):
    """The depth camera's feed (specs/depth_camera.md "Config"): QQVGA or QVGA, and
    the rate asked of Naoqi, which is also the feed's pull rate."""

    enabled: bool = False
    resolution: DepthCameraResolution = "qqvga"
    fps: int = 10

    def __post_init__(self) -> None:
        _require(
            self.resolution in DEPTH_CAMERA_RESOLUTIONS,
            "resolution",
            f"must be one of {', '.join(map(repr, DEPTH_CAMERA_RESOLUTIONS))} (the "
            f"depth camera serves 80x60 for more), got {self.resolution!r}",
        )
        _require_camera_fps(self.fps)

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(
            cls,
            data,
            path,
            enabled=as_bool,
            resolution=as_choice(DEPTH_CAMERA_RESOLUTIONS),
            fps=as_int,
        )


@dataclass(frozen=True)
class StreamSettings(JsonConfig):
    """Which robot streams the bridge subscribes to at ``start()``. Touch has no
    switch: it costs nothing and is always on."""

    joints: JointsStream = field(default_factory=JointsStream)
    audio: AudioStream = field(default_factory=AudioStream)
    cameras: CameraStreams = field(default_factory=CameraStreams)
    depth_camera: DepthCameraStream = field(default_factory=DepthCameraStream)

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(
            cls,
            data,
            path,
            joints=JointsStream.parse,
            audio=AudioStream.parse,
            cameras=CameraStreams.parse,
            depth_camera=DepthCameraStream.parse,
        )


@dataclass(frozen=True)
class PerceptionModuleSettings(JsonConfig):
    """A Naoqi perception module the bridge subscribes to at ``start()``."""

    enabled: bool = False

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(cls, data, path, enabled=as_bool)


@dataclass(frozen=True)
class AwarenessSettings(JsonConfig):
    """Basic awareness as ``state.awareness`` sets it at ``start()`` (specs/state.md):
    started in the two modes, or stopped."""

    enabled: bool = False
    engagement_mode: EngagementMode = "Unengaged"
    tracking_mode: TrackingMode = "Head"

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(
            cls,
            data,
            path,
            enabled=as_bool,
            engagement_mode=as_choice(ENGAGEMENT_MODES),
            tracking_mode=as_choice(TRACKING_MODES),
        )


def _optional[T](read: Reader[T]) -> Reader[T | None]:
    """``read``, or ``None`` for a JSON ``null``: "leave it as found"."""

    def optional(value: Any, key: str) -> T | None:
        return None if value is None else read(value, key)

    return optional


def _as_breathing(value: Any, key: str) -> dict[BreathChain, bool]:
    if not isinstance(value, dict):
        raise ConfigError(f"must be an object of chains, got {value!r}", key=key)
    obj: dict[Any, Any] = value
    read_chain: Reader[BreathChain] = as_choice(BREATH_CHAINS)
    return {
        read_chain(chain, key_path(key, str(chain))): as_bool(
            on, key_path(key, str(chain))
        )
        for chain, on in obj.items()
    }


@dataclass(frozen=True)
class AbilitySettings(JsonConfig):
    """The autonomous abilities ``state`` sets at ``start()``; ``None``: leave it."""

    blinking: bool | None = None
    background_movement: bool | None = None
    listening_movement: bool | None = None
    speaking_movement: bool | None = None

    def items(self) -> list[tuple[Ability, bool]]:
        """The abilities set, in order."""
        return [
            (ability, on)
            for ability in ABILITIES
            if (on := getattr(self, ability)) is not None
        ]

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        flag = _optional(as_bool)
        return parse_block(cls, data, path, **dict.fromkeys(ABILITIES, flag))


@dataclass(frozen=True)
class LedSettings(JsonConfig):
    """The LEDs ``state`` sets at ``start()``: the eyes' colour, a name NAOqi knows
    (``white``, ``red``…); ``None``: leave them."""

    eyes: str | None = None

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(cls, data, path, eyes=_optional(as_str))


@dataclass(frozen=True)
class StateChange(JsonConfig):
    """The robot's state to set (specs/state.md "The `state` block"), each field
    ``None`` to leave it as found: the ``state`` block's fields, and what
    ``bridge.apply_state()`` takes. No Autonomous Life: the bridge disables it for
    the session (specs/state.md "Autonomous Life")."""

    awake: bool | None = None
    posture: str | None = None
    # Chains to switches, applied in order: {"Body": false, "Arms": true}.
    breathing: Mapping[BreathChain, bool] | None = None
    awareness: AwarenessSettings | None = None
    abilities: AbilitySettings = field(default_factory=AbilitySettings)
    leds: LedSettings = field(default_factory=LedSettings)
    language: str | None = None
    volume: int | None = None

    def __post_init__(self) -> None:
        _require(
            self.posture is None or bool(self.posture),
            "posture",
            "must not be empty",
        )
        _require(
            not (self.posture is not None and self.awake is False),
            "posture",
            "needs the motors on: it can't be set with awake false",
        )
        for chain in self.breathing or {}:
            _require(
                chain in BREATH_CHAINS,
                f"breathing.{chain}",
                f"is not a chain; expected one of {', '.join(BREATH_CHAINS)}",
            )
        _require(
            self.volume is None
            or (
                not isinstance(self.volume, bool)
                and isinstance(self.volume, int)
                and 0 <= self.volume <= 100
            ),
            "volume",
            f"must be an integer from 0 to 100, got {self.volume!r}",
        )
        _require(
            self.language is None or bool(self.language),
            "language",
            "must not be empty",
        )

    def is_empty(self) -> bool:
        """Whether the change sets no field."""
        blank = StateChange()
        return all(
            getattr(self, name) == getattr(blank, name) for name in _STATE_READERS
        )

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(cls, data, path, **_STATE_READERS)


_STATE_READERS: dict[str, Reader[Any]] = {
    "awake": _optional(as_bool),
    "posture": _optional(as_str),
    "breathing": _optional(_as_breathing),
    "awareness": _optional(AwarenessSettings.parse),
    "abilities": AbilitySettings.parse,
    "leds": LedSettings.parse,
    "language": _optional(as_str),
    "volume": _optional(as_int),
}


@dataclass(frozen=True)
class StateSettings(StateChange):
    """The ``state`` block (specs/state.md): the fields ``start()`` sets, and whether
    the bridge restores the state after its behaviors and at ``stop()``."""

    restore_after_behaviors: bool = True
    restore_at_stop: bool = True

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(
            cls,
            data,
            path,
            **_STATE_READERS,
            restore_after_behaviors=as_bool,
            restore_at_stop=as_bool,
        )


def _as_str_tuple(value: Any, key: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ConfigError(f"must be a list of strings, got {value!r}", key=key)
    items: list[Any] = value
    return tuple(as_str(item, f"{key}[{i}]") for i, item in enumerate(items))


def _as_kinds(value: Any, key: str) -> tuple[ExclusiveKind, ...]:
    if not isinstance(value, list):
        raise ConfigError(f"must be a list, got {value!r}", key=key)
    items: list[Any] = value
    read: Reader[ExclusiveKind] = as_choice(EXCLUSIVE_KINDS)
    return tuple(read(item, f"{key}[{i}]") for i, item in enumerate(items))


@dataclass(frozen=True)
class ExclusiveSettings(JsonConfig):
    """What plays alone (specs/config.md "The `exclusive` block"): whole kinds of the
    catalog, and behaviors by the names Naoqi gives them, a behavior's own name
    (``package/path``, or a package's root behavior) or a package's, which covers every
    behavior in it. Empty by default: nothing is exclusive."""

    kinds: tuple[ExclusiveKind, ...] = ()
    behaviors: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for i, kind in enumerate(self.kinds):
            _require(
                kind in EXCLUSIVE_KINDS,
                f"kinds[{i}]",
                f"must be one of {', '.join(map(repr, EXCLUSIVE_KINDS))}, got {kind!r}",
            )
        for i, name in enumerate(self.behaviors):
            _require(bool(name.strip("/")), f"behaviors[{i}]", "must not be empty")

    def names(self, behavior_name: str) -> bool:
        """Whether ``behaviors`` names the behavior ``behavior_name``: by itself, or by
        its package (the part before the first ``/``)."""
        package = behavior_name.split("/", 1)[0]
        return behavior_name in self.behaviors or package in self.behaviors

    def covers(self, kind: ExclusiveKind | None, behavior_name: str) -> bool:
        """Whether the behavior ``behavior_name``, run as a catalog item of ``kind`` (or
        outside the catalog: ``None``), plays alone."""
        return (kind is not None and kind in self.kinds) or self.names(behavior_name)

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(cls, data, path, kinds=_as_kinds, behaviors=_as_str_tuple)


@dataclass(frozen=True)
class PerceptionSettings(JsonConfig):
    """Which of Naoqi's perception modules the bridge subscribes to at ``start()``
    (specs/perception.md "Config"): off by default, each one makes the robot process
    its camera."""

    faces: PerceptionModuleSettings = field(default_factory=PerceptionModuleSettings)
    people: PerceptionModuleSettings = field(default_factory=PerceptionModuleSettings)

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(
            cls,
            data,
            path,
            faces=PerceptionModuleSettings.parse,
            people=PerceptionModuleSettings.parse,
        )


def sim_installed() -> bool:
    """Whether naoqi-sim (the ``[sim]`` extra) can be imported."""
    try:
        importlib.import_module("naoqi_sim.config")
    except ImportError:
        return False
    return True


def _as_naoqi_sim_config(value: Any, key: str) -> NaoqiSimConfig | None:
    """naoqi-sim's own config, checked by naoqi-sim; unchecked (``None``) without the
    extra, which only the ``sim`` backend needs (specs/config.md, "The `sim` block")."""
    try:
        sim_config = importlib.import_module("naoqi_sim.config")
    except ImportError:
        return None
    try:
        return sim_config.NaoqiSimConfig.from_dict(value)
    except sim_config.ConfigError as e:
        raise ConfigError(e.message, key=key_path(key, e.key or "")) from None


@dataclass(frozen=True)
class SimSettings(JsonConfig):
    """The sim the ``sim`` backend starts or borrows (specs/sim.md); validated but not
    applied on the other backends."""

    # "auto": borrow a running naoqi-sim, else start one and own it; "always": start
    # one (one already running is an error); "never": borrow only.
    spawn: SimSpawn = "auto"
    # naoqi-sim's own config, as a naoqi-sim config file holds it; None: its defaults.
    config: NaoqiSimConfig | None = None

    def __post_init__(self) -> None:
        _require(
            self.spawn in SIM_SPAWNS,
            "spawn",
            f"must be one of {', '.join(map(repr, SIM_SPAWNS))}, got {self.spawn!r}",
        )

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(
            cls,
            data,
            path,
            spawn=as_choice(SIM_SPAWNS),
            config=_as_naoqi_sim_config,
        )


def viewer_installed() -> bool:
    """Whether naoqi-viewer (the ``[viewer]`` or ``[sim]`` extra) can be imported."""
    try:
        importlib.import_module("naoqi_viewer.config")
    except ImportError:
        return False
    return True


# What the bridge sets in naoqi-viewer's config, so a viewer block can't
# (specs/viewer.md, "Config: the `viewer` block").
_VIEWER_FIELDS_SET = {
    "mode": "always 'mirror'",
    "headless": "always false: a mirror has a window",
    "naoqi.url": "the robot it connects to",
}


def _as_naoqi_viewer_config(value: Any, key: str) -> NaoqiViewerConfig | None:
    """naoqi-viewer's own config minus the fields the bridge sets, checked by
    naoqi-viewer; unchecked (``None``) without it, which only a viewer that opens
    needs."""
    if isinstance(value, dict):
        naoqi = value.get("naoqi")
        present = {k for k in ("mode", "headless") if k in value}
        if isinstance(naoqi, dict) and "url" in naoqi:
            present.add("naoqi.url")
        for field_key, set_to in _VIEWER_FIELDS_SET.items():
            if field_key in present:
                raise ConfigError(
                    f"is set by the bridge ({set_to})", key=key_path(key, field_key)
                )
    try:
        viewer_config = importlib.import_module("naoqi_viewer.config")
    except ImportError:
        return None
    try:
        return viewer_config.NaoqiViewerConfig.from_dict(value)
    except viewer_config.ConfigError as e:
        raise ConfigError(e.detail, key=key_path(key, e.key)) from None


@dataclass(frozen=True)
class ViewerSettings(JsonConfig):
    """A naoqi-viewer window mirroring the robot (specs/viewer.md); opened on ``real``
    and ``sim``, ignored with a warning on ``fake``."""

    enabled: bool = False
    # naoqi-viewer's own config, without mode, headless and naoqi.url, which the
    # bridge sets; None: its defaults.
    config: NaoqiViewerConfig | None = None

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(
            cls, data, path, enabled=as_bool, config=_as_naoqi_viewer_config
        )


@dataclass(frozen=True)
class NaoqiBridgeConfig(JsonConfig):
    """Which robot and what to stream (specs/config.md). Defaults to the offline fake."""

    backend: Backend = "fake"
    robot: RobotSettings = field(default_factory=RobotSettings)
    streams: StreamSettings = field(default_factory=StreamSettings)
    perception: PerceptionSettings = field(default_factory=PerceptionSettings)
    state: StateSettings = field(default_factory=StateSettings)
    exclusive: ExclusiveSettings = field(default_factory=ExclusiveSettings)
    sim: SimSettings = field(default_factory=SimSettings)
    viewer: ViewerSettings = field(default_factory=ViewerSettings)

    def __post_init__(self) -> None:
        _require(
            self.backend in BACKENDS,
            "backend",
            f"must be one of {', '.join(map(repr, BACKENDS))}, got {self.backend!r}",
        )
        _require(
            self.backend != "real" or bool(self.robot.ip),
            "robot.ip",
            "is required for the real backend",
        )
        # Last: a config refused here is refused for the machine, not for itself
        # (specs/setup.md "check_config").
        if self.backend == "sim" and not sim_installed():
            raise MissingExtraError(
                f"'sim' needs naoqi-sim: install {SIM_EXTRA} (macOS arm64, Linux "
                "x86_64, Windows x64)",
                key="backend",
                extra=SIM_EXTRA,
            )
        if self.viewer.enabled and self.backend != "fake" and not viewer_installed():
            raise MissingExtraError(
                f"needs naoqi-viewer: install {VIEWER_EXTRA} (macOS arm64, Linux "
                "x86_64, Windows x64)",
                key="viewer.enabled",
                extra=VIEWER_EXTRA,
            )

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        if isinstance(data, dict) and "awareness" in data:
            raise ConfigError(
                "has moved into the state block: use state.awareness (specs/state.md)",
                key=key_path(path, "awareness"),
            )
        return parse_block(
            cls,
            data,
            path,
            backend=as_choice(BACKENDS),
            robot=RobotSettings.parse,
            streams=StreamSettings.parse,
            perception=PerceptionSettings.parse,
            state=StateSettings.parse,
            exclusive=ExclusiveSettings.parse,
            sim=SimSettings.parse,
            viewer=ViewerSettings.parse,
        )
