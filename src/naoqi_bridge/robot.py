"""Connection seam between naoqi-bridge and a Naoqi robot.

Specified by [specs/robot.md](../../specs/robot.md). ``NaoqiRobot`` is the Protocol listing
the Naoqi capabilities the bridge consumes, with the types and constants both
implementations share. ``RealNaoqiRobot`` ([real_robot.py](real_robot.py)) implements it
over a ``qi`` session and ``FakeNaoqiRobot`` ([fake_robot.py](fake_robot.py)) offline,
recording every command. ``build_robot`` selects one from the bridge config.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from .config import (
    ENGAGEMENT_MODES,
    TRACKING_MODES,
    AudioChannel,
    CameraResolution,
    DepthCameraResolution,
    EngagementMode,
    NaoqiBridgeConfig,
    TrackingMode,
)

__all__ = [
    "AUDIO_CHANNEL_CODES",
    "AUDIO_SAMPLE_RATE",
    "AWARENESS_KEYS",
    "CAMERAS",
    "CAMERA_COLORSPACE_YUV422",
    "CAMERA_INDEXES",
    "CAMERA_NAMES",
    "CAMERA_RESOLUTION_CODES",
    "CAMERA_SUBSCRIBER_NAMES",
    "DEPTH_CAMERA_INDEX",
    "DEPTH_CAMERA_NAME",
    "DEPTH_CAMERA_SUBSCRIBER_NAME",
    "DEPTH_COLORSPACE",
    "ENGAGEMENT_MODES",
    "FACES_KEY",
    "FRAME_ROBOT",
    "PEOPLE_KEYS",
    "PERCEPTION_PERIOD_MS",
    "PERCEPTION_SUBSCRIBER_NAMES",
    "POSTURE_KEYS",
    "ROBOT_KEYS",
    "TOUCH_KEYS",
    "TRACKING_MODES",
    "AudioCallback",
    "AwarenessCallback",
    "AwarenessKey",
    "AwarenessRead",
    "Camera",
    "CameraRead",
    "DepthCameraRead",
    "EngagementMode",
    "FacesCallback",
    "NaoqiRobot",
    "PeopleCallback",
    "PeopleKey",
    "PersonRead",
    "PostureCallback",
    "PostureKey",
    "RobotConnectionError",
    "RobotRead",
    "StateRead",
    "TouchCallback",
    "TouchPart",
    "TrackingMode",
    "build_robot",
]

# The head's tactile sensors, by their ALMemory key.
type TouchPart = Literal[
    "FrontTactilTouched", "MiddleTactilTouched", "RearTactilTouched"
]
TOUCH_KEYS: tuple[TouchPart, ...] = (
    "FrontTactilTouched",
    "MiddleTactilTouched",
    "RearTactilTouched",
)

# Called on Naoqi's threads: (memory key, value 0/1).
type TouchCallback = Callable[[TouchPart, float], None]

# ALRobotPosture's events in ALMemory: the posture's name, and its family's.
type PostureKey = Literal["PostureChanged", "PostureFamilyChanged"]
POSTURE_KEYS: tuple[PostureKey, ...] = ("PostureChanged", "PostureFamilyChanged")
# Called on Naoqi's threads: (memory key, the new posture or family name).
type PostureCallback = Callable[[PostureKey, str], None]
# Perception (specs/perception.md): the extractors the bridge subscribes to, under its own
# names, at awareness's own rate; and the ALMemory events it follows.
PERCEPTION_PERIOD_MS = 200
PERCEPTION_SUBSCRIBER_NAMES: dict[str, str] = {
    "ALFaceDetection": "NaoqiBridgeFaces",
    "ALPeoplePerception": "NaoqiBridgePeople",
}
FACES_KEY = "FaceDetected"
# Called on Naoqi's threads: FaceDetected's value as Naoqi raised it.
type FacesCallback = Callable[[Any], None]
type PeopleKey = Literal[
    "PeoplePerception/PopulationUpdated",
    "PeoplePerception/JustArrived",
    "PeoplePerception/JustLeft",
    "PeoplePerception/PopulationReset",
]
PEOPLE_KEYS: tuple[PeopleKey, ...] = (
    "PeoplePerception/PopulationUpdated",
    "PeoplePerception/JustArrived",
    "PeoplePerception/JustLeft",
    "PeoplePerception/PopulationReset",
)
# Called on Naoqi's threads: (memory key, its value).
type PeopleCallback = Callable[[PeopleKey, Any], None]
type AwarenessKey = Literal[
    "ALBasicAwareness/HumanTracked", "ALBasicAwareness/HumanLost"
]
AWARENESS_KEYS: tuple[AwarenessKey, ...] = (
    "ALBasicAwareness/HumanTracked",
    "ALBasicAwareness/HumanLost",
)
# Called on Naoqi's threads: (memory key, its value: a person id, -1, or nothing).
type AwarenessCallback = Callable[[AwarenessKey, Any], None]
# What a Naoqi offers (specs/bridge.md "Capabilities"), read once at connect().
type RobotCapability = Literal[
    "audio_in", "camera", "depth_camera", "faces", "people", "awareness"
]
CAPABILITIES: frozenset[RobotCapability] = frozenset(
    {"audio_in", "camera", "depth_camera", "faces", "people", "awareness"}
)
# The service whose presence says each capability; depth_camera is asked of
# ALVideoDevice instead (hasDepthCamera).
CAPABILITY_SERVICES: dict[RobotCapability, str] = {
    "audio_in": "ALAudioDevice",
    "camera": "ALVideoDevice",
    "faces": "ALFaceDetection",
    "people": "ALPeoplePerception",
    "awareness": "ALBasicAwareness",
}

# Called on Naoqi's threads: (channels, samples per channel, 16-bit LE PCM buffer).
type AudioCallback = Callable[[int, int, bytes], None]
AUDIO_SAMPLE_RATE = 16000
# ALAudioDevice.setClientPreferences channel configurations for one microphone at 16 kHz.
AUDIO_CHANNEL_CODES: dict[AudioChannel, int] = {
    "left": 1,
    "right": 2,
    "front": 3,
    "rear": 4,
}

# The robot's cameras (specs/camera.md "The cameras"): the bridge says "top" /
# "bottom", Naoqi has its own names and indexes.
type Camera = Literal["top", "bottom"]
CAMERAS: tuple[Camera, ...] = ("top", "bottom")
CAMERA_INDEXES: dict[Camera, int] = {"top": 0, "bottom": 1}
# ALMotion's names for the cameras' frames, for getTransform.
CAMERA_NAMES: dict[Camera, str] = {"top": "CameraTop", "bottom": "CameraBottom"}
# ALVideoDevice.subscribeCamera's resolution codes.
CAMERA_RESOLUTION_CODES: dict[CameraResolution, int] = {
    "qqvga": 0,
    "qvga": 1,
    "vga": 2,
    "4vga": 3,
}
# The subscriber name per camera; Naoqi allows seven handles per name (_0 … _6).
CAMERA_SUBSCRIBER_NAMES: dict[Camera, str] = {
    "top": "NaoqiBridgeCameraTop",
    "bottom": "NaoqiBridgeCameraBottom",
}
CAMERA_HANDLES_PER_NAME = 7
# The colorspace the bridge asks for: the camera's own, so the robot converts nothing and
# sends 2 bytes a pixel; the seam converts to BGR (specs/camera.md "Colorspace").
CAMERA_COLORSPACE_YUV422 = 9  # kYUV422ColorSpace: Y0 U Y1 V for each pair of pixels
FRAME_ROBOT = 2  # ALMotion's frame on the ground between the feet

# A Pepper 1.8a's depth sensor (specs/depth_camera.md "The seam"): its ALVideoDevice
# index, ALMotion's name for its frame, the bridge's subscriber name and the colorspace
# the bridge asks for, uint16 millimetres (kDepthColorSpace).
DEPTH_CAMERA_INDEX = 2
DEPTH_CAMERA_NAME = "CameraDepth"
DEPTH_CAMERA_SUBSCRIBER_NAME = "NaoqiBridgeCameraDepth"
DEPTH_COLORSPACE = 17


@dataclass(frozen=True)
class CameraRead:
    """What one camera pull returns, in Naoqi's terms (specs/camera.md "The seam")."""

    width: int
    height: int
    data: bytes  # BGR, 3 bytes per pixel, row-major (converted from Naoqi's YUV422)
    naoqi_ts: float  # Naoqi's capture timestamp, seconds on the robot's clock
    fov: tuple[float, float]  # (left - right, top - bottom) angles, radians
    transform: tuple[float, ...]  # camera -> FRAME_ROBOT, a row-major 4x4


@dataclass(frozen=True)
class DepthCameraRead:
    """What one depth pull returns, in Naoqi's terms (specs/depth_camera.md "The
    seam")."""

    width: int
    height: int
    data: bytes  # uint16 little-endian, millimetres, 0 = no reading, row-major
    naoqi_ts: float  # Naoqi's capture timestamp, seconds on the robot's clock
    fov: tuple[float, float]  # (left - right, top - bottom) angles, radians
    transform: tuple[float, ...]  # sensor -> FRAME_ROBOT, a row-major 4x4


# Which robot it is, as NAOqi publishes it in ALMemory: its body's type ("Nao", or
# "Juliette" for a Pepper) and version ("5.0.0", "6.0.0", a Pepper's "1.1.0").
ROBOT_KEYS: tuple[str, str] = ("RobotConfig/Body/Type", "RobotConfig/Body/Version")


@dataclass(frozen=True)
class RobotRead:
    """Which robot the bridge drives, in Naoqi's terms (specs/robot.md "The robot")."""

    body_type: str | None  # RobotConfig/Body/Type: "Nao", "Juliette" (a Pepper)
    body_version: str | None  # RobotConfig/Body/Version: "5.0.0", "1.1.0"
    postures: tuple[str, ...]  # ALRobotPosture.getPostureList(): what goToPosture takes


@dataclass(frozen=True)
class PersonRead:
    """One person of ALPeoplePerception's population, from their
    ``PeoplePerception/Person/<id>/`` keys (specs/perception.md "The seam")."""

    person_id: int
    visible: bool
    distance: float
    yaw: float
    pitch: float
    position_robot: tuple[float, float, float]
    position_world: tuple[float, float, float]
    present_since: float
    not_seen_since: float
    face_detected: bool
    real_height: float


@dataclass(frozen=True)
class AwarenessRead:
    """ALBasicAwareness's state, as it answers it: whether it runs, and its modes."""

    running: bool
    engagement_mode: str
    tracking_mode: str


@dataclass(frozen=True)
class StateRead:
    """The robot's state as NAOqi answers it (specs/state.md "The seam"): every field
    ``None`` when its read failed; an ability ``None`` when the robot lacks it. The
    LEDs can't be read, so they're not here."""

    autonomous_life: str | None
    awake: bool | None
    posture: str | None
    posture_family: str | None
    breathing: Mapping[str, bool | None]  # the leaves: Head, LArm, RArm, Legs
    awareness: AwarenessRead | None
    abilities: Mapping[str, bool | None]  # blinking, background_movement, …
    language: str | None
    volume: int | None


class RobotConnectionError(RuntimeError):
    """The robot could not be reached, or the real backend lacks the ``qi`` package."""


class NaoqiRobot(Protocol):
    """The Naoqi slice the bridge consumes. Every method blocks and raises on failure."""

    def connect(self, cancel: threading.Event | None = None) -> None: ...
    def close(self) -> None: ...
    def read_robot(self) -> RobotRead: ...
    def read_capabilities(self) -> frozenset[RobotCapability]: ...
    def set_language(self, language: str) -> None: ...
    def say(self, text: str) -> None: ...
    def stop_speech(self) -> None: ...
    def wake_up(self) -> None: ...
    def rest(self) -> None: ...
    def is_awake(self) -> bool: ...
    def go_to_posture(self, posture: str, speed: float, max_tries: int) -> bool: ...
    def stop_posture(self) -> None: ...
    def get_posture(self) -> tuple[str, str]: ...
    def subscribe_posture(self, callback: PostureCallback) -> None: ...
    def unsubscribe_posture(self) -> None: ...
    def set_breathing(self, chain_name: str, enabled: bool) -> None: ...
    def fade_eyes(self, color: str) -> None: ...
    def read_state(self) -> StateRead: ...
    def set_autonomous_life(self, state: str) -> None: ...
    def set_ability(self, ability: str, enabled: bool) -> None: ...
    def set_volume(self, volume: int) -> None: ...
    def set_awareness_modes(self, engagement_mode: str, tracking_mode: str) -> None: ...
    def start_awareness(self, engagement_mode: str, tracking_mode: str) -> None: ...
    def stop_awareness(self) -> None: ...
    def read_awareness(self) -> AwarenessRead: ...
    def list_packages(self) -> list[dict[str, Any]]: ...
    def run_behavior(self, name: str) -> None: ...
    def stop_behavior(self, name: str) -> None: ...
    def get_joints(self) -> tuple[list[str], list[float]]: ...
    def subscribe_touch(self, callback: TouchCallback) -> None: ...
    def unsubscribe_touch(self) -> None: ...
    def subscribe_audio(
        self, callback: AudioCallback, channel: AudioChannel
    ) -> None: ...
    def unsubscribe_audio(self) -> None: ...
    def subscribe_camera(
        self, camera: Camera, resolution: CameraResolution, fps: int
    ) -> None: ...
    def read_camera(self, camera: Camera) -> CameraRead | None: ...
    def unsubscribe_camera(self, camera: Camera) -> None: ...
    def subscribe_depth_camera(
        self, resolution: DepthCameraResolution, fps: int
    ) -> None: ...
    def read_depth_camera(self) -> DepthCameraRead | None: ...
    def unsubscribe_depth_camera(self) -> None: ...
    def subscribe_faces(self, callback: FacesCallback) -> None: ...
    def unsubscribe_faces(self) -> None: ...
    def subscribe_people(self, callback: PeopleCallback) -> None: ...
    def unsubscribe_people(self) -> None: ...
    def read_people(self) -> list[PersonRead]: ...
    def subscribe_awareness(self, callback: AwarenessCallback) -> None: ...
    def unsubscribe_awareness(self) -> None: ...
    def engage_person(self, person_id: int) -> bool: ...


def build_robot(config: NaoqiBridgeConfig) -> NaoqiRobot:
    """Build (not connect) the robot for ``config.backend``: ``FakeNaoqiRobot``,
    ``RealNaoqiRobot`` at ``robot.ip``, or ``SimNaoqiRobot`` at naoqi-sim's fixed
    address."""
    # Imported here: both modules import this one for the shared types.
    from .fake_robot import FakeNaoqiRobot
    from .real_robot import RealNaoqiRobot

    if config.backend == "fake":
        return FakeNaoqiRobot()
    robot = config.robot
    if config.backend == "sim":
        from .sim import naoqi_sim_config
        from .sim_robot import SimNaoqiRobot

        return SimNaoqiRobot(
            connect_timeout_s=robot.connect_timeout_s,
            sit_through_crouch=naoqi_sim_config(config.sim).naoqi.version == "2.8",
        )
    return RealNaoqiRobot(
        robot.ip, robot.port, connect_timeout_s=robot.connect_timeout_s
    )
