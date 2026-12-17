"""The ``fake`` backend: an offline ``NaoqiRobot`` that records every command.

Specified by [specs/robot.md](../../specs/robot.md). It serves a fixed ``packages2``-shaped
package list, simulates behavior runs, speech and posture moves that take time, and
sensor events, reports the joints of the posture it's in, pushes silent audio and
serves paced, deterministic camera frames.
"""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from .config import (
    ABILITIES,
    BREATH_LEAVES,
    AudioChannel,
    CameraResolution,
    DepthCameraResolution,
)
from .errors import NotSupportedError
from .robot import (
    AUDIO_SAMPLE_RATE,
    CAPABILITIES,
    AudioCallback,
    AwarenessCallback,
    AwarenessKey,
    AwarenessRead,
    Camera,
    CameraRead,
    DepthCameraRead,
    FacesCallback,
    PeopleCallback,
    PeopleKey,
    PersonRead,
    PostureCallback,
    PostureKey,
    RobotCapability,
    RobotConnectionError,
    RobotRead,
    StateRead,
    TouchCallback,
    TouchPart,
)

__all__ = [
    "CAMERA_SIZES",
    "FAKE_CAMERA_FOV",
    "FAKE_CAMERA_TRANSFORMS",
    "FAKE_DEPTH_CAMERA_FOV",
    "FAKE_DEPTH_CAMERA_TRANSFORM",
    "JOINT_NAMES",
    "NAO_V5",
    "PEPPER",
    "POSTURE_ANGLES",
    "POSTURE_FAMILIES",
    "REST_POSTURE",
    "FakeFace",
    "FakeNaoqiRobot",
    "fake_camera_pixels",
    "fake_depth_pixels",
    "fake_person",
]


def _root_package(
    uuid: str, name_en: str, name_fr: str, description: str
) -> dict[str, Any]:
    """A package whose single behavior is its root (``path == "."``), in packages2 shape."""
    return {
        "uuid": uuid,
        "elems": {
            "names": {"en_US": name_en, "fr_FR": name_fr},
            "descriptions": {"en_US": description},
            "contents": {"behaviors": [{"path": ".", "langToTags": {}}]},
        },
    }


def _sub_behaviors_package(
    uuid: str,
    name_en: str,
    name_fr: str,
    description: str,
    behaviors: list[tuple[str, list[str]]],
) -> dict[str, Any]:
    """A package of sub-behaviors, each a ``(path, en_US tags)`` pair, in packages2 shape."""
    return {
        "uuid": uuid,
        "elems": {
            "names": {"en_US": name_en, "fr_FR": name_fr},
            "descriptions": {"en_US": description},
            "contents": {
                "behaviors": [
                    {
                        "path": path,
                        "langToName": {},
                        "langToDesc": {},
                        "langToTags": {"en_US": tags},
                    }
                    for path, tags in behaviors
                ]
            },
        },
    }


_FAKE_PACKAGES: list[dict[str, Any]] = [
    _root_package(
        "caravan-palace-se",
        "Electro Swing",
        "Electro Swing",
        "Nao dances on Electro Swing music.",
    ),
    _root_package(
        "eagle-dance",
        "Eagle Dance",
        "La danse de l'aigle",
        "This is a slow dance with impressive moves balanced on one foot.",
    ),
    _root_package(
        "gangnam-style", "Gangnam Style", "Gangnam Style", "Gangnam style dance."
    ),
    _root_package(
        "thriller-dance",
        "The thriller dance",
        "La danse thriller",
        "Nao dances on Michael Jackson's thriller.",
    ),
    _root_package(
        "follow-me",
        "Follow me",
        "Suis moi",
        "Nao gives you its hand and walks with you as long as its arm is raised.",
    ),
    _root_package(
        "presentation",
        "Presentation",
        "Présentation",
        "Nao speaks about itself and what it can be used for.",
    ),
    _root_package(
        "soccer-demonstration",
        "Soccer Demonstration",
        "Démo de foot",
        "Nao asks for a red ball, throws it, tracks it, walks to it and shoots.",
    ),
    _root_package(
        "walktotheball",
        "Walk to the ball",
        "Marche vers la balle",
        "Show a red ball to Nao and it walks towards it.",
    ),
    _root_package("boot-config", "Boot config", "Boot config", "System package."),
    _sub_behaviors_package(
        "animations",
        "Animations",
        "Animations",
        "Emotional and expressive animations, standing and sitting.",
        [
            ("Stand/Emotions/Positive/Happy_1", ["happy"]),
            ("Stand/Emotions/Positive/Happy_2", ["happy"]),
            ("Stand/Emotions/Positive/Proud_1", ["proud"]),
            ("Stand/Emotions/Positive/Laugh_1", ["laugh"]),
            ("Stand/Emotions/Negative/Sad_1", ["sad"]),
            # One of each other type, tagged as the library tags it.
            ("Stand/Emotions/Negative/Surprise_1", ["surprised", "fear", "scared"]),
            ("Stand/Emotions/Negative/Angry_1", ["angry", "furious"]),
            ("Stand/Emotions/Positive/Excited_1", ["excited", "happy"]),
            ("Stand/Emotions/Negative/Bored_1", ["bored"]),
            ("Stand/Emotions/Neutral/Embarrassed_1", ["embarrassed", "shy"]),
            ("Stand/Emotions/Negative/Disappointed_1", ["disappointed"]),
            ("Stand/Emotions/Neutral/AskForAttention_1", ["hey", "call"]),
            ("Stand/Emotions/Positive/Winner_1", ["victory", "winner"]),
            ("Stand/Emotions/Negative/Exhausted_1", ["exhausted"]),
            ("Stand/Emotions/Negative/Hurt_1", ["hurt", "ouch"]),
            ("Stand/Emotions/Negative/Sorry_1", ["sorry", "apology"]),
            ("Stand/Emotions/Positive/Interested_1", ["curious", "interested"]),
            ("Sit/Emotions/Positive/Happy_1", ["happy"]),
        ],
    ),
    _sub_behaviors_package(
        "dialog_touch",
        "Touch dialog",
        "Dialogue tactile",
        "Nao reacts when its head is touched.",
        [("animations/head_touched", [])],
    ),
    _sub_behaviors_package(
        "dialog_move_arms",
        "Move arms dialog",
        "Dialogue bouger les bras",
        "Nao raises or stretches one or both arms.",
        [
            ("animations/StretchBothArms", []),
            ("animations/StretchLArm", []),
            ("animations/StretchRArm", []),
            ("animations/UpBothArms", []),
            ("animations/UpLArm", []),
            ("animations/UpRArm", []),
        ],
    ),
]

# The postures the fake can be in, as joint angles (radians), one row per joint in
# Naoqi's ``getBodyNames("Body")`` order. Measured on a simulated Nao (naoqi-sim):
# each posture reached with ``ALRobotPosture``, then read with ``get_joints()``.
_POSTURE_TABLE: list[tuple[str, float, float, float]] = [
    # joint, Crouch, Stand, Sit
    ("HeadYaw", 0.00, 0.00, -0.03),
    ("HeadPitch", 0.10, -0.17, -0.04),
    ("LShoulderPitch", 1.41, 1.47, 0.88),
    ("LShoulderRoll", 0.19, 0.18, 0.25),
    ("LElbowYaw", -0.80, -1.19, -0.45),
    ("LElbowRoll", -1.06, -0.42, -1.21),
    ("LWristYaw", 0.15, 0.10, 0.04),
    ("LHand", 0.00, 0.30, 0.30),
    ("LHipYawPitch", -0.25, -0.17, -0.62),
    ("LHipRoll", -0.08, 0.10, 0.28),
    ("LHipPitch", -0.70, 0.13, -1.54),
    ("LKneePitch", 2.11, -0.09, 1.40),
    ("LAnklePitch", -1.18, 0.09, 0.84),
    ("LAnkleRoll", 0.08, -0.13, -0.01),
    ("RHipYawPitch", -0.25, -0.17, -0.62),
    ("RHipRoll", 0.08, -0.10, -0.27),
    ("RHipPitch", -0.70, 0.13, -1.54),
    ("RKneePitch", 2.11, -0.09, 1.41),
    ("RAnklePitch", -1.18, 0.09, 0.85),
    ("RAnkleRoll", -0.08, 0.13, 0.02),
    ("RShoulderPitch", 1.41, 1.47, 0.94),
    ("RShoulderRoll", -0.19, -0.18, -0.29),
    ("RElbowYaw", 0.80, 1.19, 0.51),
    ("RElbowRoll", 1.06, 0.42, 1.25),
    ("RWristYaw", -0.15, 0.10, -0.03),
    ("RHand", 0.00, 0.30, 0.30),
]
JOINT_NAMES = tuple(row[0] for row in _POSTURE_TABLE)
POSTURE_ANGLES: dict[str, tuple[float, ...]] = {
    "Crouch": tuple(crouch for _, crouch, _, _ in _POSTURE_TABLE),
    "Stand": tuple(stand for _, _, stand, _ in _POSTURE_TABLE),
    "Sit": tuple(sit for _, _, _, sit in _POSTURE_TABLE),
}
# Where a robot is when it starts and after rest(): Naoqi's rest posture on a Nao.
REST_POSTURE = "Crouch"
# Each posture's family, as ALRobotPosture.getPostureFamily() reports it on a Nao
# with NAOqi 2.1 (2.8 calls Crouch's family "Crouching").
POSTURE_FAMILIES: dict[str, str] = {
    "Crouch": "Standing",
    "Stand": "Standing",
    "Sit": "Sitting",
    "SitRelax": "Sitting",  # no angles: a test sets it, as a behavior would leave it
}

# Which robot the fake is (``FakeNaoqiRobot.ROBOT``): a NAO V5, as a Nao's NAOqi 2.1
# publishes it, with the postures ALRobotPosture.getPostureList() names. PEPPER is a
# Pepper 1.8 as naoqi-sim's 2.5 publishes it, for a test that sets it.
NAO_V5 = RobotRead(
    body_type="Nao",
    body_version="5.0.0",
    postures=(
        "Crouch", "LyingBack", "LyingBelly", "Sit", "SitRelax", "Stand", "StandInit",
        "StandZero",
    ),
)  # fmt: skip
PEPPER = RobotRead(
    body_type="Juliette",
    body_version="1.1.0",
    postures=("Crouch", "Stand", "StandInit", "StandZero"),
)

# (width, height) per resolution, as ALVideoDevice serves them.
CAMERA_SIZES: dict[CameraResolution, tuple[int, int]] = {
    "qqvga": (160, 120),
    "qvga": (320, 240),
    "vga": (640, 480),
    "4vga": (1280, 960),
}
# A Nao v5 camera's (horizontal, vertical) field of view, radians.
FAKE_CAMERA_FOV = (1.063, 0.831)
# Each camera's pose in FRAME_ROBOT (row-major 4x4), measured on a simulated Nao
# (naoqi-sim 2.1) at Crouch, as for the joint angles above.
FAKE_CAMERA_TRANSFORMS: dict[Camera, tuple[float, ...]] = {
    "top": (
        0.9975, -0.0001, 0.0711, 0.0621,
        0.0019, 0.9997, -0.0254, -0.0106,
        -0.0711, 0.0255, 0.9971, 0.4143,
        0.0, 0.0, 0.0, 1.0,
    ),
    "bottom": (
        0.7363, -0.0001, 0.6766, 0.0518,
        0.0173, 0.9997, -0.0187, -0.0094,
        -0.6764, 0.0255, 0.7361, 0.3689,
        0.0, 0.0, 0.0, 1.0,
    ),
}  # fmt: skip


def fake_camera_pixels(width: int, height: int, index: int) -> bytes:
    """The fake's BGR image for frame ``index``: a horizontal ramp on blue, the frame
    index modulo 256 on green, no red."""
    green = index % 256
    row = bytes(
        b for x in range(width) for b in (x * 255 // max(width - 1, 1), green, 0)
    )
    return row * height


# A Pepper 1.8a's depth sensor (specs/depth_camera.md "What the robot serves"): its field
# of view, and its pose in FRAME_ROBOT measured on the robot with its head level.
FAKE_DEPTH_CAMERA_FOV = (1.0226, 0.7966)
FAKE_DEPTH_CAMERA_TRANSFORM = (
    1.0, 0.0, -0.01, 0.072,
    0.0, 1.0, -0.01, 0.034,
    0.01, 0.01, 1.0, 1.040,
    0.0, 0.0, 0.0, 1.0,
)  # fmt: skip


def fake_depth_pixels(width: int, height: int, index: int) -> bytes:
    """The fake's depth image for frame ``index``, uint16 little-endian millimetres:
    no reading (0) on row 0, then a ramp from 1 m on the left to 5 m on the right,
    shifted by the frame index modulo 256."""
    row = b"".join(
        (1000 + 4000 * x // max(width - 1, 1) + index % 256).to_bytes(2, "little")
        for x in range(width)
    )
    return bytes(2 * width) + row * (height - 1)


@dataclass
class _FakeCamera[R: (CameraRead, DepthCameraRead)]:
    """A subscribed camera: the frame it serves until its period is up, and how to
    make the next one from its index and Naoqi timestamp."""

    fps: int
    make: Callable[[int, float], R]
    frame: R
    index: int
    served_at: float  # time.monotonic() when ``frame`` became current


@dataclass(frozen=True)
class FakeFace:
    """A face for ``FakeNaoqiRobot.emit_faces``, in ALFaceDetection's terms."""

    face_id: int
    alpha: float = 0.0
    beta: float = 0.0
    size_x: float = 0.1
    size_y: float = 0.1
    label: str = ""
    score: float = 0.0


def fake_person(
    person_id: int,
    position_robot: tuple[float, float, float] = (1.0, 0.0, 0.5),
    *,
    visible: bool = True,
) -> PersonRead:
    """A person of the fake's population, ``position_robot`` their head in FRAME_ROBOT."""
    x, y, z = position_robot
    return PersonRead(
        person_id=person_id,
        visible=visible,
        distance=(x * x + y * y + z * z) ** 0.5,
        yaw=0.0,
        pitch=0.0,
        position_robot=position_robot,
        position_world=position_robot,
        present_since=0.0,
        not_seen_since=0.0,
        face_detected=visible,
        real_height=z + 0.12,
    )


class FakeNaoqiRobot:
    """Offline ``NaoqiRobot``: records commands, serves a fixed package list.

    Tests reach it through ``bridge.robot`` to assert on ``commands``, tune
    ``behavior_duration_s`` / ``speech_duration_s`` / ``posture_duration_s`` /
    ``posture_succeeds`` / ``awake`` / ``posture``, and fire sensor events with
    ``touch`` / ``posture_event`` / ``emit_audio``. For perception it acts as Naoqi:
    ``emit_faces`` raises ``FaceDetected``, ``people`` is the population
    ``read_people`` serves, ``people_event`` raises a population event and
    ``awareness_event`` an awareness one; ``awareness`` is basic awareness's state, which
    ``start_awareness`` / ``stop_awareness`` change and ``engage_person`` needs running. A subscribed posture callback hears
    every change of ``posture`` made by ``rest()`` or a completed move, as Naoqi's
    posture events. ``get_joints()`` reports the angles of ``posture``,
    which starts at ``REST_POSTURE`` and follows ``rest()`` and completed
    ``go_to_posture`` moves; ``wake_up()`` keeps it, as on a Nao. While audio is subscribed, a thread pushes a silent
    mono chunk every ``audio_chunk_s`` seconds, as Naoqi pushes its buffers; setting
    ``audio_chunk_s`` to ``None`` pauses it, so a test pushes only what it emits.
    A subscribed camera serves a new frame every ``camera_period_s`` seconds (the
    subscribed ``1 / fps`` while it is ``"fps"``) and the same one in between, as
    Naoqi does; ``None`` freezes every camera on its current frame.
    """

    # How long a behavior runs unless stopped: long enough to be seen running and
    # stopped, as on a robot. The fast tier sets it to 0 (tests/conftest.py).
    DEFAULT_BEHAVIOR_DURATION_S = 5.0
    # Likewise for a ``say`` and a posture move, so a cancel can be seen stopping them.
    DEFAULT_SPEECH_DURATION_S = 1.0
    DEFAULT_POSTURE_DURATION_S = 2.0
    # Which robot it is (read_robot): a NAO V5; a test sets PEPPER on the class before
    # the bridge connects, since the bridge reads it at connect().
    ROBOT: RobotRead = NAO_V5
    # What it offers (read_capabilities): everything but a depth camera, as a NAO V5.
    # A test sets it on the class, independently of ROBOT, to add the depth camera
    # (a Pepper 1.8a's) or take a module away.
    CAPABILITIES: frozenset[RobotCapability] = CAPABILITIES - {"depth_camera"}
    # The autonomous abilities it has (specs/state.md): all four, as NAOqi 2.5 and 2.8;
    # a test sets fewer on the class for a NAOqi 2.1 (no blinking, no speaking).
    ABILITIES: frozenset[str] = frozenset(ABILITIES)

    def __init__(self) -> None:
        self.commands: list[tuple[str, dict[str, Any]]] = []
        self.connected = False
        self.awake = False  # motors at rest, as a robot starts
        self.behavior_duration_s = self.DEFAULT_BEHAVIOR_DURATION_S
        self.speech_duration_s = self.DEFAULT_SPEECH_DURATION_S
        self.posture_duration_s = self.DEFAULT_POSTURE_DURATION_S
        self.posture_succeeds = True
        self.posture = REST_POSTURE
        self._running: dict[str, threading.Event] = {}
        self._speeches: set[threading.Event] = set()
        self._posture_moves: set[threading.Event] = set()
        self._lock = threading.Lock()
        self._touch_callback: TouchCallback | None = None
        self._posture_callback: PostureCallback | None = None
        self._audio_callback: AudioCallback | None = None
        self.audio_chunk_s: float | None = 0.085
        self._audio_stop = threading.Event()
        self._audio_thread: threading.Thread | None = None
        self.camera_period_s: float | None | Literal["fps"] = "fps"
        self._cameras: dict[Camera, _FakeCamera[CameraRead]] = {}
        self._depth_camera: _FakeCamera[DepthCameraRead] | None = None
        self._faces_callback: FacesCallback | None = None
        self._people_callback: PeopleCallback | None = None
        self._awareness_callback: AwarenessCallback | None = None
        # The population read_people serves, by person id.
        self.people: dict[int, PersonRead] = {}
        # Basic awareness, stopped at boot with Naoqi's default modes.
        self.awareness = AwarenessRead(False, "Unengaged", "Head")
        # The rest of the state (specs/state.md), as the sims answer at boot: a test
        # changes a field directly, as a behavior would on the robot.
        self.autonomous_life = "disabled"
        self.breathing: dict[str, bool] = dict.fromkeys(BREATH_LEAVES, False)
        self.abilities: dict[str, bool] = dict.fromkeys(self.ABILITIES, False)
        self.language = "English"
        self.volume = 50

    def _record(self, method: str, **args: Any) -> None:
        self.commands.append((method, args))

    def _wait_unless_ended(
        self, pending: set[threading.Event], duration: float
    ) -> bool:
        """Block for ``duration`` s, or until ``_end_all(pending)`` ends the wait;
        ``True`` when it was ended early."""
        ended = threading.Event()
        with self._lock:
            pending.add(ended)
        try:
            return ended.wait(duration)
        finally:
            with self._lock:
                pending.discard(ended)

    def _end_all(self, pending: set[threading.Event]) -> None:
        """End every wait in ``pending``; over once this returns, as on the robot."""
        with self._lock:
            waits = list(pending)
            pending.clear()
        for ended in waits:
            ended.set()

    @property
    def running_behaviors(self) -> list[str]:
        with self._lock:
            return list(self._running)

    @property
    def speaking(self) -> bool:
        with self._lock:
            return bool(self._speeches)

    @property
    def moving_posture(self) -> bool:
        with self._lock:
            return bool(self._posture_moves)

    def connect(self, cancel: threading.Event | None = None) -> None:
        if cancel is not None and cancel.is_set():
            raise RobotConnectionError("connection cancelled")
        self._record("connect")
        self.connected = True

    def read_robot(self) -> RobotRead:
        return self.ROBOT

    def read_capabilities(self) -> frozenset[RobotCapability]:
        if not self.connected:
            raise RobotConnectionError("not connected")
        return self.CAPABILITIES

    def close(self) -> None:
        self._record("close")
        self.connected = False
        self._stop_audio_push()
        with self._lock:
            self._cameras.clear()
            self._depth_camera = None
        with self._lock:  # over once this returns, as on the robot
            for stop in self._running.values():
                stop.set()
            self._running.clear()
        self._end_all(self._speeches)
        self._end_all(self._posture_moves)

    def set_language(self, language: str) -> None:
        self._record("set_language", language=language)
        self.language = language

    def say(self, text: str) -> None:
        self._record("say", text=text)
        self._wait_unless_ended(self._speeches, self.speech_duration_s)

    def stop_speech(self) -> None:
        self._record("stop_speech")
        self._end_all(self._speeches)

    def wake_up(self) -> None:
        self._record("wake_up")
        self.awake = True

    def rest(self) -> None:
        self._record("rest")
        self.awake = False
        self._settle_in(REST_POSTURE)

    def is_awake(self) -> bool:
        return self.awake

    def go_to_posture(self, posture: str, speed: float, max_tries: int) -> bool:
        self._record("go_to_posture", posture=posture, speed=speed, max_tries=max_tries)
        if posture not in self.ROBOT.postures:
            return False  # as ALRobotPosture answers a posture its library doesn't hold
        stopped = self._wait_unless_ended(self._posture_moves, self.posture_duration_s)
        if self.posture_succeeds and not stopped and posture in POSTURE_ANGLES:
            self._settle_in(posture)
        return self.posture_succeeds

    def stop_posture(self) -> None:
        self._record("stop_posture")
        self._end_all(self._posture_moves)

    def _settle_in(self, posture: str) -> None:
        """Be in ``posture``, and report the change the way Naoqi's events do."""
        before = self.posture
        self.posture = posture
        if posture == before:
            return
        self.posture_event("PostureChanged", posture)
        family = POSTURE_FAMILIES[posture]
        if family != POSTURE_FAMILIES[before]:
            self.posture_event("PostureFamilyChanged", family)

    def get_posture(self) -> tuple[str, str]:
        return self.posture, POSTURE_FAMILIES[self.posture]

    def subscribe_posture(self, callback: PostureCallback) -> None:
        self._record("subscribe_posture")
        self._posture_callback = callback

    def unsubscribe_posture(self) -> None:
        self._record("unsubscribe_posture")
        self._posture_callback = None

    def set_breathing(self, chain_name: str, enabled: bool) -> None:
        self._record("set_breathing", chain_name=chain_name, enabled=enabled)
        leaves = {"Body": BREATH_LEAVES, "Arms": ("LArm", "RArm")}.get(
            chain_name, (chain_name,)
        )
        for leaf in leaves:
            if leaf in self.breathing:
                self.breathing[leaf] = enabled

    def read_state(self) -> StateRead:
        posture, family = self.get_posture()
        return StateRead(
            autonomous_life=self.autonomous_life,
            awake=self.awake,
            posture=posture,
            posture_family=family,
            breathing=dict(self.breathing),
            awareness=self.awareness,
            abilities={a: self.abilities.get(a) for a in ABILITIES},
            language=self.language,
            volume=self.volume,
        )

    def set_autonomous_life(self, state: str) -> None:
        """As measured on the sims: ``solitary`` and ``interactive`` wake the robot,
        ``disabled`` rests it."""
        self._record("set_autonomous_life", state=state)
        self.autonomous_life = state
        if state in ("solitary", "interactive"):
            self.awake = True
        elif state == "disabled" and self.awake:
            self.awake = False
            self._settle_in(REST_POSTURE)

    def set_ability(self, ability: str, enabled: bool) -> None:
        self._record("set_ability", ability=ability, enabled=enabled)
        if ability not in self.abilities:
            raise NotSupportedError(f"this robot has no {ability} ability")
        self.abilities[ability] = enabled

    def set_volume(self, volume: int) -> None:
        self._record("set_volume", volume=volume)
        self.volume = volume

    def fade_eyes(self, color: str) -> None:
        self._record("fade_eyes", color=color)

    def start_awareness(self, engagement_mode: str, tracking_mode: str) -> None:
        self._record(
            "start_awareness",
            engagement_mode=engagement_mode,
            tracking_mode=tracking_mode,
        )
        self.awareness = AwarenessRead(True, engagement_mode, tracking_mode)

    def set_awareness_modes(self, engagement_mode: str, tracking_mode: str) -> None:
        # Kept while stopped, as ALBasicAwareness keeps them.
        self._record(
            "set_awareness_modes",
            engagement_mode=engagement_mode,
            tracking_mode=tracking_mode,
        )
        self.awareness = AwarenessRead(
            self.awareness.running, engagement_mode, tracking_mode
        )

    def stop_awareness(self) -> None:
        self._record("stop_awareness")
        self.awareness = AwarenessRead(
            False, self.awareness.engagement_mode, self.awareness.tracking_mode
        )

    def read_awareness(self) -> AwarenessRead:
        return self.awareness

    def list_packages(self) -> list[dict[str, Any]]:
        return copy.deepcopy(_FAKE_PACKAGES)

    def run_behavior(self, name: str) -> None:
        stop = threading.Event()
        with self._lock:
            self._running[name] = stop
        self._record("run_behavior", name=name)
        try:
            stop.wait(self.behavior_duration_s)
        finally:
            with self._lock:
                if self._running.get(name) is stop:
                    del self._running[name]

    def stop_behavior(self, name: str) -> None:
        self._record("stop_behavior", name=name)
        with self._lock:  # over once this returns, as on the robot
            stop = self._running.pop(name, None)
        if stop is not None:
            stop.set()

    def get_joints(self) -> tuple[list[str], list[float]]:
        return list(JOINT_NAMES), list(POSTURE_ANGLES[self.posture])

    def subscribe_touch(self, callback: TouchCallback) -> None:
        self._record("subscribe_touch")
        self._touch_callback = callback

    def unsubscribe_touch(self) -> None:
        self._record("unsubscribe_touch")
        self._touch_callback = None

    def subscribe_audio(self, callback: AudioCallback, channel: AudioChannel) -> None:
        self._record("subscribe_audio", channel=channel)
        self._audio_callback = callback
        self._audio_stop.clear()
        self._audio_thread = threading.Thread(
            target=self._push_audio, name="fake-naoqi-audio", daemon=True
        )
        self._audio_thread.start()

    def unsubscribe_audio(self) -> None:
        self._record("unsubscribe_audio")
        self._stop_audio_push()
        self._audio_callback = None

    def _stop_audio_push(self) -> None:
        self._audio_stop.set()
        thread, self._audio_thread = self._audio_thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join()

    def _push_audio(self) -> None:
        while not self._audio_stop.is_set():
            period = self.audio_chunk_s
            if period is None:
                self._audio_stop.wait(0.01)
                continue
            if self._audio_stop.wait(period):
                return
            samples = round(period * AUDIO_SAMPLE_RATE)
            callback = self._audio_callback
            if callback is not None:
                callback(1, samples, bytes(2 * samples))

    def subscribe_camera(
        self, camera: Camera, resolution: CameraResolution, fps: int
    ) -> None:
        self._record("subscribe_camera", camera=camera, resolution=resolution, fps=fps)
        width, height = CAMERA_SIZES[resolution]

        def make(index: int, naoqi_ts: float) -> CameraRead:
            return CameraRead(
                width=width,
                height=height,
                data=fake_camera_pixels(width, height, index),
                naoqi_ts=naoqi_ts,
                fov=FAKE_CAMERA_FOV,
                transform=FAKE_CAMERA_TRANSFORMS[camera],
            )

        with self._lock:
            self._cameras[camera] = _FakeCamera(
                fps, make, make(0, 0.0), 0, time.monotonic()
            )

    def read_camera(self, camera: Camera) -> CameraRead | None:
        if not self.connected:
            raise RobotConnectionError("not connected")
        with self._lock:
            state = self._cameras.get(camera)
            if state is None:
                raise RuntimeError(f"the {camera} camera is not subscribed")
            return self._serve(state)

    def unsubscribe_camera(self, camera: Camera) -> None:
        self._record("unsubscribe_camera", camera=camera)
        with self._lock:
            self._cameras.pop(camera, None)

    def subscribe_depth_camera(
        self, resolution: DepthCameraResolution, fps: int
    ) -> None:
        self._record("subscribe_depth_camera", resolution=resolution, fps=fps)
        if "depth_camera" not in self.CAPABILITIES:  # as ALVideoDevice refuses it
            raise RuntimeError(
                "ALVideoDevice refused to subscribe NaoqiBridgeCameraDepth"
            )
        width, height = CAMERA_SIZES[resolution]

        def make(index: int, naoqi_ts: float) -> DepthCameraRead:
            return DepthCameraRead(
                width=width,
                height=height,
                data=fake_depth_pixels(width, height, index),
                naoqi_ts=naoqi_ts,
                fov=FAKE_DEPTH_CAMERA_FOV,
                transform=FAKE_DEPTH_CAMERA_TRANSFORM,
            )

        with self._lock:
            self._depth_camera = _FakeCamera(
                fps, make, make(0, 0.0), 0, time.monotonic()
            )

    def read_depth_camera(self) -> DepthCameraRead | None:
        if not self.connected:
            raise RobotConnectionError("not connected")
        with self._lock:
            state = self._depth_camera
            if state is None:
                raise RuntimeError("the depth camera is not subscribed")
            return self._serve(state)

    def unsubscribe_depth_camera(self) -> None:
        self._record("unsubscribe_depth_camera")
        with self._lock:
            self._depth_camera = None

    def _serve[R: (CameraRead, DepthCameraRead)](self, state: _FakeCamera[R]) -> R:
        """The camera's current frame, a new one once its period is up, as
        ``getImageRemote`` serves it. Called under the lock."""
        period = self.camera_period_s
        if period == "fps":
            period = 1.0 / state.fps
        now = time.monotonic()
        if period is not None and now - state.served_at >= period:
            state.index += 1
            state.served_at = now
            state.frame = state.make(state.index, state.frame.naoqi_ts + period)
        return state.frame

    # region Perception (specs/perception.md "The seam")

    def subscribe_faces(self, callback: FacesCallback) -> None:
        self._record("subscribe_faces")
        self._faces_callback = callback

    def unsubscribe_faces(self) -> None:
        self._record("unsubscribe_faces")
        self._faces_callback = None

    def subscribe_people(self, callback: PeopleCallback) -> None:
        self._record("subscribe_people")
        self._people_callback = callback

    def unsubscribe_people(self) -> None:
        self._record("unsubscribe_people")
        self._people_callback = None

    def read_people(self) -> list[PersonRead]:
        return [self.people[i] for i in sorted(self.people)]

    def subscribe_awareness(self, callback: AwarenessCallback) -> None:
        self._record("subscribe_awareness")
        self._awareness_callback = callback

    def unsubscribe_awareness(self) -> None:
        self._record("unsubscribe_awareness")
        self._awareness_callback = None

    def engage_person(self, person_id: int) -> bool:
        self._record("engage_person", person_id=person_id)
        engaged = self.awareness.running and person_id in self.people
        if engaged and self._awareness_callback is not None:
            # As Naoqi does, at once here: awareness now follows them.
            self._awareness_callback("ALBasicAwareness/HumanTracked", person_id)
        return engaged

    def emit_faces(
        self,
        faces: Sequence[FakeFace],
        *,
        camera: int = 0,
        naoqi_ts: tuple[int, int] = (0, 0),
    ) -> None:
        """Raise ``FaceDetected`` with ``faces``, in Naoqi's format; no faces is
        Naoqi's empty value."""
        if self._faces_callback is None:
            return
        if not faces:
            self._faces_callback([])
            return
        infos: list[Any] = [
            [
                [0, f.alpha, f.beta, f.size_x, f.size_y],
                [f.face_id, f.score, f.label, [], [], [], [], [], []],
            ]
            for f in faces
        ]
        infos.append([])  # Time_Filtered_Reco_Info: nothing new
        pose = [0.05, 0.0, 0.45, 0.0, 0.0, 0.0]
        self._faces_callback([list(naoqi_ts), infos, pose, pose, camera])

    def people_event(self, key: PeopleKey, value: Any = None) -> None:
        """Raise a population event, as Naoqi would; ``people`` is what a read finds."""
        if self._people_callback is not None:
            self._people_callback(key, value)

    def awareness_event(self, key: AwarenessKey, value: Any = None) -> None:
        """Raise a basic awareness event, as Naoqi would."""
        if self._awareness_callback is not None:
            self._awareness_callback(key, value)

    # endregion

    def touch(self, key: TouchPart, value: float) -> None:
        """Simulate a tactile sensor event, as Naoqi would fire it."""
        if self._touch_callback is not None:
            self._touch_callback(key, value)

    def posture_event(self, key: PostureKey, value: str) -> None:
        """Simulate a posture event, as Naoqi would fire it (a fall, a push); leaves
        ``posture`` as it is."""
        if self._posture_callback is not None:
            self._posture_callback(key, value)

    def emit_audio(
        self, channels: int, samples_per_channel: int, buffer: bytes
    ) -> None:
        """Simulate a microphone buffer, as Naoqi would push it."""
        if self._audio_callback is not None:
            self._audio_callback(channels, samples_per_channel, buffer)
