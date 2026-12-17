"""The ``real`` backend: ``NaoqiRobot`` over a ``qi`` session to a Nao.

Specified by [specs/robot.md](../../specs/robot.md). ``qi`` is imported lazily on
``connect()``, so this module (and ``naoqi_bridge``) imports where ``qi`` isn't installed.
"""

from __future__ import annotations

import importlib
import logging
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from .config import (
    ABILITIES,
    BREATH_LEAVES,
    AudioChannel,
    CameraResolution,
    DepthCameraResolution,
)
from .errors import NotSupportedError
from .qi_transport import (
    CAPABILITIES_VARIABLE,
    METAOBJECT_CACHE,
    accept_metaobject_cache,
)
from .robot import (
    AUDIO_CHANNEL_CODES,
    AUDIO_SAMPLE_RATE,
    AWARENESS_KEYS,
    CAMERA_COLORSPACE_YUV422,
    CAMERA_HANDLES_PER_NAME,
    CAMERA_INDEXES,
    CAMERA_NAMES,
    CAMERA_RESOLUTION_CODES,
    CAMERA_SUBSCRIBER_NAMES,
    CAPABILITY_SERVICES,
    DEPTH_CAMERA_INDEX,
    DEPTH_CAMERA_NAME,
    DEPTH_CAMERA_SUBSCRIBER_NAME,
    DEPTH_COLORSPACE,
    FACES_KEY,
    FRAME_ROBOT,
    PEOPLE_KEYS,
    PERCEPTION_PERIOD_MS,
    PERCEPTION_SUBSCRIBER_NAMES,
    POSTURE_KEYS,
    ROBOT_KEYS,
    TOUCH_KEYS,
    AudioCallback,
    AwarenessCallback,
    AwarenessRead,
    Camera,
    CameraRead,
    DepthCameraRead,
    FacesCallback,
    PeopleCallback,
    PersonRead,
    PostureCallback,
    RobotCapability,
    RobotConnectionError,
    RobotRead,
    StateRead,
    TouchCallback,
)

__all__ = ["RealNaoqiRobot", "yuv422_to_bgr"]

logger = logging.getLogger(__name__)

# How often a pending connect checks its cancel event.
CONNECT_POLL_S = 0.05

# The bridge's abilities by ALAutonomousLife's names, on NAOqi 2.5 and 2.8
# (specs/state.md "Autonomous abilities").
_LIFE_ABILITIES = {
    "blinking": "AutonomousBlinking",
    "background_movement": "BackgroundMovement",
    "listening_movement": "ListeningMovement",
    "speaking_movement": "SpeakingMovement",
}


class _AudioSink:
    """The service object Naoqi pushes microphone buffers to.

    Naoqi calls a method named exactly ``processRemote`` on the registered service.
    """

    def __init__(self, callback: AudioCallback) -> None:
        self._callback = callback

    def processRemote(
        self,
        nbOfChannels: int,
        nbOfSamplesByChannel: int,
        timeStamp: Any,
        inputBuffer: Any,
    ) -> None:
        self._callback(nbOfChannels, nbOfSamplesByChannel, bytes(inputBuffer))


class _MemoryEvents:
    """The service ALMemory calls an event's subscribers on, when its ``subscriber``
    objects can't be had (specs/robot.md "Objects from the robot"): one per session, every
    watched key dispatched to its callbacks. Called on Naoqi's threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._callbacks: dict[str, list[Callable[[Any], None]]] = {}

    def add(self, key: str, callback: Callable[[Any], None]) -> bool:
        """Watch ``key`` with ``callback``; True when it's the key's first."""
        with self._lock:
            callbacks = self._callbacks.setdefault(key, [])
            callbacks.append(callback)
            return len(callbacks) == 1

    def remove(self, key: str, callback: Callable[[Any], None]) -> bool:
        """Stop watching; True when ``key`` has no callback left."""
        with self._lock:
            callbacks = self._callbacks.get(key, [])
            if callback in callbacks:
                callbacks.remove(callback)
            if callbacks:
                return False
            self._callbacks.pop(key, None)
            return True

    def watched(self) -> list[str]:
        with self._lock:
            return list(self._callbacks)

    def onEvent(self, key: str, value: Any, message: Any) -> None:
        with self._lock:
            callbacks = list(self._callbacks.get(key, ()))
        for callback in callbacks:
            callback(value)


# One ALMemory watch: the subscriber object and its signal link, or (the event
# route) None and the callback registered with _MemoryEvents.
type _Watch = tuple[str, Any, Any]


class RealNaoqiRobot:
    """``NaoqiRobot`` over a ``qi`` session to a real (or Choregraphe-simulated) robot."""

    AUDIO_SERVICE_NAME = "NaoqiBridgeAudio"
    EVENTS_SERVICE_PREFIX = "NaoqiBridgeEvents"

    def __init__(
        self,
        ip: str,
        port: int = 9559,
        *,
        connect_timeout_s: float = 5.0,
    ) -> None:
        self.ip = ip
        self.port = port
        self.connect_timeout_s = connect_timeout_s
        self._speech_stopped = threading.Event()
        self._session: Any = None
        self._services: dict[str, Any] = {}
        self._touch_links: list[_Watch] = []
        self._posture_links: list[_Watch] = []
        # Set once the session listens: a robot reaches the services it registers.
        self._listening = False
        # The event route, once a robot refuses ALMemory subscriber objects: its
        # service, the id it was registered under and the name ALMemory calls it by.
        self._memory_events: _MemoryEvents | None = None
        self._memory_events_id: Any = None
        self._memory_events_name = ""
        self._audio_service_id: Any = None
        # The ALVideoDevice handle of each subscribed camera.
        self._camera_handles: dict[Camera, str] = {}
        self._depth_camera_handle: str | None = None
        # ALMemory subscriptions, per perception service (and "awareness"), and the
        # extractors the bridge subscribed to (specs/perception.md "The seam").
        self._perception_links: dict[str, list[_Watch]] = {}
        self._extractors: set[str] = set()

    def connect(self, cancel: threading.Event | None = None) -> None:
        if not self.ip or self.port <= 0:
            raise RobotConnectionError(
                "the real backend needs a robot IP address and port"
            )
        # Before the first connection: libqi fixes its capabilities at the
        # process's first (on sim, acquire_sim has already done it, before naoqi-sim's
        # own connections).
        accept_metaobject_cache()
        try:
            qi = importlib.import_module("qi")
        except ImportError as e:
            raise RobotConnectionError(
                "the real backend needs the `qi` package, which naoqi-bridge installs on "
                "macOS arm64, Linux x86_64 and Windows x64 with CPython 3.12 or later "
                "(run `uv sync`); there is no qi wheel for other platforms, which run "
                "the fake backend only"
            ) from e

        url = f"tcp://{self.ip}:{self.port}"
        if cancel is not None and cancel.is_set():
            raise RobotConnectionError(f"connection to {url} cancelled")
        # One attempt: libqi 3.1.8 fixed the spurious `disconnected` failures that
        # 3.1.6 needed retries for. Asynchronous, so a silent host costs
        # connect_timeout_s, not the OS TCP timeout, and a cancel is heard in flight.
        session = qi.Session()
        future = session.connect(url, _async=True)
        deadline = time.monotonic() + self.connect_timeout_s
        while not future.isFinished():
            if cancel is not None and cancel.is_set():
                future.cancel()
                session.close()
                raise RobotConnectionError(f"connection to {url} cancelled")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                future.cancel()
                session.close()
                raise RobotConnectionError(
                    f"could not connect to {url}: no answer within "
                    f"{self.connect_timeout_s:g} s"
                ) from TimeoutError(url)
            future.wait(max(1, round(min(CONNECT_POLL_S, remaining) * 1000)))
        if future.hasError():
            session.close()
            error = RuntimeError(future.error())
            raise RobotConnectionError(
                f"could not connect to {url}: {error}"
            ) from error
        self._session = session
        logger.debug("Connected to %s", url)

    def close(self) -> None:
        if self._session is not None:
            # A subscription outlives the session on the robot: give it back first.
            for camera in list(self._camera_handles):
                try:
                    self.unsubscribe_camera(camera)
                except Exception:
                    logger.exception("Unsubscribing the %s camera failed", camera)
            if self._depth_camera_handle is not None:
                try:
                    self.unsubscribe_depth_camera()
                except Exception:
                    logger.exception("Unsubscribing the depth camera failed")
            for service in list(self._extractors):
                try:
                    self._unsubscribe_extractor(service)
                except Exception:
                    logger.exception("Unsubscribing from %s failed", service)
            if self._memory_events is not None:
                # ALMemory keeps a module's event subscriptions past its session.
                for key in self._memory_events.watched():
                    try:
                        self._service("ALMemory").unsubscribeToEvent(
                            key, self._memory_events_name
                        )
                    except Exception:
                        logger.exception("Unsubscribing from %s failed", key)
            self._session.close()
        self._session = None
        self._services.clear()
        self._touch_links.clear()
        self._posture_links.clear()
        self._listening = False
        self._memory_events = None
        self._memory_events_id = None
        self._memory_events_name = ""
        self._audio_service_id = None
        self._camera_handles.clear()
        self._depth_camera_handle = None
        self._perception_links.clear()
        self._extractors.clear()

    def _connected_session(self) -> Any:
        if self._session is None:
            raise RobotConnectionError("not connected")
        return self._session

    def _service(self, name: str) -> Any:
        session = self._connected_session()
        service = self._services.get(name)
        if service is None:
            service = self._services[name] = session.service(name)
        return service

    def _register(self, name: str, service: Any) -> Any:
        """Register a service the robot calls back: the session listens first, on
        every interface, or a robot has no address to reach it at (only a NAOqi that
        routes calls back over the client's own connection, as naoqi-sim's does,
        manages without)."""
        session = self._connected_session()
        if not self._listening:
            session.listen("tcp://0.0.0.0:0")
            self._listening = True
        return session.registerService(name, service)

    # region ALMemory events (specs/robot.md "Objects from the robot")

    def _watch(self, key: str, callback: Callable[[Any], None]) -> _Watch:
        """Call ``callback(value)`` on each ``key`` event: through an ALMemory
        subscriber object, or through the event route once the robot refuses those."""
        memory = self._service("ALMemory")
        if self._memory_events is None:
            try:
                subscriber = memory.subscriber(key)
            except RuntimeError as e:
                # An object libqi can't read: a NAOqi that sends it with the metaobject
                # cache the client declined, because qi started in this process before
                # the bridge could accept it (specs/robot.md "Objects from the robot").
                logger.warning(
                    "ALMemory subscriber objects can't be read (%s): following ALMemory "
                    "through events instead. Set %s=%s before the process's first qi "
                    "session to read them",
                    e,
                    CAPABILITIES_VARIABLE,
                    METAOBJECT_CACHE,
                )
                self._start_memory_events()
            else:
                return ("signal", subscriber, subscriber.signal.connect(callback))
        events = self._memory_events
        assert events is not None
        if events.add(key, callback):
            memory.subscribeToEvent(key, self._memory_events_name, "onEvent")
        return ("event", key, callback)

    def _unwatch(self, watch: _Watch) -> None:
        kind, target, link = watch
        if kind == "signal":
            target.signal.disconnect(link)
        elif self._memory_events is not None and self._memory_events.remove(
            target, link
        ):
            self._service("ALMemory").unsubscribeToEvent(
                target, self._memory_events_name
            )

    def _start_memory_events(self) -> None:
        events = _MemoryEvents()
        # Unique per session: two bridges on one robot must not take each other's.
        name = f"{self.EVENTS_SERVICE_PREFIX}_{uuid.uuid4().hex[:8]}"
        self._memory_events_id = self._register(name, events)
        self._memory_events = events
        self._memory_events_name = name

    # endregion

    def read_capabilities(self) -> frozenset[RobotCapability]:
        # One read of the service list; the depth camera is asked of ALVideoDevice
        # (specs/bridge.md "Capabilities"). Nothing is subscribed.
        names: set[str] = set()
        for info in self._connected_session().services():
            names.add(str(info["name"] if isinstance(info, Mapping) else info[0]))
        offered: set[RobotCapability] = {
            capability
            for capability, service in CAPABILITY_SERVICES.items()
            if service in names
        }
        if "camera" in offered:
            try:
                if self._service("ALVideoDevice").hasDepthCamera():
                    offered.add("depth_camera")
            except RuntimeError:
                logger.warning(
                    "Asking whether the robot has a depth camera failed; taken as "
                    "absent",
                    exc_info=True,
                )
        return frozenset(offered)

    def read_robot(self) -> RobotRead:
        # NAOqi answers a key it doesn't hold with None in its slot (a desktop naoqi-bin
        # publishes none of them); a failed read leaves the robot unknown.
        try:
            values = list(self._service("ALMemory").getListData(list(ROBOT_KEYS)))
        except RuntimeError:
            logger.warning("Reading which robot this is failed", exc_info=True)
            values = []
        body_type, body_version = (
            _robot_value(values[n] if n < len(values) else None)
            for n in range(len(ROBOT_KEYS))
        )
        postures = self._service("ALRobotPosture").getPostureList()
        return RobotRead(
            body_type=body_type,
            body_version=body_version,
            postures=tuple(str(p) for p in postures or ()),
        )

    def set_language(self, language: str) -> None:
        self._service("ALTextToSpeech").setLanguage(language)

    def say(self, text: str) -> None:
        self._speech_stopped.clear()
        try:
            self._service("ALAnimatedSpeech").say(text)
        except RuntimeError:
            # ALAnimatedSpeech._stopAll ends a say with an error ("Future canceled"):
            # stopped is how a say ends, not how it fails.
            if not self._speech_stopped.is_set():
                raise

    def stop_speech(self) -> None:
        self._speech_stopped.set()
        # ALAnimatedSpeech's own stop ends a say at once; without it, NAOqi 2.8's say
        # waits for its current gesture, up to 2.5 s after ALTextToSpeech.stopAll.
        self._service("ALAnimatedSpeech")._stopAll(False)
        self._service("ALTextToSpeech").stopAll()

    def wake_up(self) -> None:
        self._service("ALMotion").wakeUp()

    def rest(self) -> None:
        self._service("ALMotion").rest()

    def is_awake(self) -> bool:
        return bool(self._service("ALMotion").robotIsWakeUp())

    def go_to_posture(self, posture: str, speed: float, max_tries: int) -> bool:
        robot_posture = self._service("ALRobotPosture")
        robot_posture.setMaxTryNumber(max_tries)
        return bool(robot_posture.goToPosture(posture, speed))

    def stop_posture(self) -> None:
        self._service("ALRobotPosture").stopMove()

    def get_posture(self) -> tuple[str, str]:
        robot_posture = self._service("ALRobotPosture")
        return str(robot_posture.getPosture()), str(robot_posture.getPostureFamily())

    def subscribe_posture(self, callback: PostureCallback) -> None:
        for key in POSTURE_KEYS:
            self._posture_links.append(self._watch(key, partial(callback, key)))

    def unsubscribe_posture(self) -> None:
        for watch in self._posture_links:
            self._unwatch(watch)
        self._posture_links.clear()

    def set_breathing(self, chain_name: str, enabled: bool) -> None:
        self._service("ALMotion").setBreathEnabled(chain_name, enabled)

    def fade_eyes(self, color: str) -> None:
        self._service("ALLeds").fadeRGB("FaceLeds", color, 0)

    # region The state (specs/state.md "The seam")

    def read_state(self) -> StateRead:
        def read[T](what: str, call: Callable[[], T]) -> T | None:
            try:
                return call()
            except Exception:
                logger.debug("Reading %s failed", what, exc_info=True)
                return None

        motion = lambda: self._service("ALMotion")  # noqa: E731
        posture = read("the posture", self.get_posture)
        return StateRead(
            autonomous_life=read(
                "Autonomous Life",
                lambda: str(self._service("ALAutonomousLife").getState()),
            ),
            awake=read("the motors", self.is_awake),
            posture=posture[0] if posture else None,
            posture_family=posture[1] if posture else None,
            breathing={
                leaf: read(
                    f"breathing on {leaf}",
                    lambda leaf=leaf: bool(motion().getBreathEnabled(leaf)),
                )
                for leaf in BREATH_LEAVES
            },
            awareness=read("basic awareness", self.read_awareness),
            abilities={
                ability: read(
                    f"the {ability} ability",
                    lambda ability=ability: self._read_ability(ability),
                )
                for ability in ABILITIES
            },
            language=read(
                "the language",
                lambda: str(self._service("ALTextToSpeech").getLanguage()),
            ),
            volume=read(
                "the volume",
                lambda: int(self._service("ALAudioDevice").getOutputVolume()),
            ),
        )

    def _life_abilities(self) -> Any:
        """ALAutonomousLife when it runs abilities (NAOqi 2.5, 2.8), else ``None``:
        chosen by what the robot offers, never by its version."""
        life = self._service("ALAutonomousLife")
        try:
            getattr(life, "getAutonomousAbilityEnabled")  # noqa: B009
        except AttributeError:
            return None
        return life

    def _read_ability(self, ability: str) -> bool | None:
        life = self._life_abilities()
        if life is not None:
            return bool(life.getAutonomousAbilityEnabled(_LIFE_ABILITIES[ability]))
        moves = self._service("ALAutonomousMoves")
        if ability == "background_movement":
            return str(moves.getBackgroundStrategy()) != "none"
        if ability == "listening_movement":
            return bool(moves.getExpressiveListeningEnabled())
        return None  # NAOqi 2.1 has no blinking or speaking ability

    def set_ability(self, ability: str, enabled: bool) -> None:
        life = self._life_abilities()
        if life is not None:
            life.setAutonomousAbilityEnabled(_LIFE_ABILITIES[ability], enabled)
            return
        moves = self._service("ALAutonomousMoves")
        if ability == "background_movement":
            moves.setBackgroundStrategy("backToNeutral" if enabled else "none")
        elif ability == "listening_movement":
            moves.setExpressiveListeningEnabled(enabled)
        else:
            raise NotSupportedError(f"this robot has no {ability} ability")

    def set_autonomous_life(self, state: str) -> None:
        self._service("ALAutonomousLife").setState(state)

    def set_volume(self, volume: int) -> None:
        self._service("ALAudioDevice").setOutputVolume(volume)

    # endregion

    def set_awareness_modes(self, engagement_mode: str, tracking_mode: str) -> None:
        awareness = self._service("ALBasicAwareness")
        awareness.setEngagementMode(engagement_mode)
        awareness.setTrackingMode(tracking_mode)

    def start_awareness(self, engagement_mode: str, tracking_mode: str) -> None:
        self.set_awareness_modes(engagement_mode, tracking_mode)
        self._service("ALBasicAwareness").startAwareness()

    def stop_awareness(self) -> None:
        self._service("ALBasicAwareness").stopAwareness()

    def read_awareness(self) -> AwarenessRead:
        awareness = self._service("ALBasicAwareness")
        return AwarenessRead(
            running=bool(awareness.isAwarenessRunning()),
            engagement_mode=str(awareness.getEngagementMode()),
            tracking_mode=str(awareness.getTrackingMode()),
        )

    def list_packages(self) -> list[dict[str, Any]]:
        return list(self._service("PackageManager").packages2())

    def run_behavior(self, name: str) -> None:
        self._service("ALBehaviorManager").runBehavior(name)

    def stop_behavior(self, name: str) -> None:
        self._service("ALBehaviorManager").stopBehavior(name)

    def get_joints(self) -> tuple[list[str], list[float]]:
        motion = self._service("ALMotion")
        return list(motion.getBodyNames("Body")), list(motion.getAngles("Body", False))

    def subscribe_touch(self, callback: TouchCallback) -> None:
        for key in TOUCH_KEYS:
            self._touch_links.append(self._watch(key, partial(callback, key)))

    def unsubscribe_touch(self) -> None:
        for watch in self._touch_links:
            self._unwatch(watch)
        self._touch_links.clear()

    def subscribe_audio(self, callback: AudioCallback, channel: AudioChannel) -> None:
        self._audio_service_id = self._register(
            self.AUDIO_SERVICE_NAME, _AudioSink(callback)
        )
        audio_device = self._service("ALAudioDevice")
        audio_device.setClientPreferences(
            self.AUDIO_SERVICE_NAME, AUDIO_SAMPLE_RATE, AUDIO_CHANNEL_CODES[channel], 0
        )
        audio_device.subscribe(self.AUDIO_SERVICE_NAME)

    def unsubscribe_audio(self) -> None:
        if self._audio_service_id is None:
            return
        self._service("ALAudioDevice").unsubscribe(self.AUDIO_SERVICE_NAME)
        self._connected_session().unregisterService(self._audio_service_id)
        self._audio_service_id = None

    def _subscribe_video(
        self,
        name: str,
        index: int,
        resolution: CameraResolution,
        colorspace: int,
        fps: int,
    ) -> str:
        """Subscribe ``name`` to camera ``index``, after giving back the handles a bridge
        that died without unsubscribing left behind: Naoqi keeps them until a reboot and
        allows seven per name. An unknown one answers False."""
        video = self._service("ALVideoDevice")
        for n in range(CAMERA_HANDLES_PER_NAME):
            video.unsubscribe(f"{name}_{n}")
        handle = video.subscribeCamera(
            name, index, CAMERA_RESOLUTION_CODES[resolution], colorspace, fps
        )
        if not handle:
            raise RuntimeError(f"ALVideoDevice refused to subscribe {name}")
        return str(handle)

    def _pull_image(
        self, handle: str, frame_name: str
    ) -> tuple[list[Any], tuple[float, ...]] | None:
        """The newest image of ``handle`` and the camera's pose in FRAME_ROBOT, read
        right after it; ``None`` when Naoqi returned no image."""
        video = self._service("ALVideoDevice")
        image = video.getImageRemote(handle)
        transform = self._service("ALMotion").getTransform(
            frame_name, FRAME_ROBOT, True
        )
        video.releaseImage(handle)
        if not image:
            return None
        return list(image), tuple(float(x) for x in transform)

    def subscribe_camera(
        self, camera: Camera, resolution: CameraResolution, fps: int
    ) -> None:
        self._camera_handles[camera] = self._subscribe_video(
            CAMERA_SUBSCRIBER_NAMES[camera],
            CAMERA_INDEXES[camera],
            resolution,
            CAMERA_COLORSPACE_YUV422,
            fps,
        )

    def read_camera(self, camera: Camera) -> CameraRead | None:
        self._connected_session()  # not connected is said first
        handle = self._camera_handles.get(camera)
        if handle is None:
            raise RuntimeError(f"the {camera} camera is not subscribed")
        pulled = self._pull_image(handle, CAMERA_NAMES[camera])
        if pulled is None:
            return None
        image, transform = pulled
        width, height = int(image[0]), int(image[1])
        return CameraRead(
            width=width,
            height=height,
            data=yuv422_to_bgr(bytes(image[6]), width, height),
            naoqi_ts=_image_ts(image),
            fov=_image_fov(image),
            transform=transform,
        )

    def unsubscribe_camera(self, camera: Camera) -> None:
        handle = self._camera_handles.pop(camera, None)
        if handle is not None:
            self._service("ALVideoDevice").unsubscribe(handle)

    # region The depth camera (specs/depth_camera.md "The seam")

    def subscribe_depth_camera(
        self, resolution: DepthCameraResolution, fps: int
    ) -> None:
        self._depth_camera_handle = self._subscribe_video(
            DEPTH_CAMERA_SUBSCRIBER_NAME,
            DEPTH_CAMERA_INDEX,
            resolution,
            DEPTH_COLORSPACE,
            fps,
        )

    def read_depth_camera(self) -> DepthCameraRead | None:
        self._connected_session()  # not connected is said first
        handle = self._depth_camera_handle
        if handle is None:
            raise RuntimeError("the depth camera is not subscribed")
        pulled = self._pull_image(handle, DEPTH_CAMERA_NAME)
        if pulled is None:
            return None
        image, transform = pulled
        width, height, colorspace = int(image[0]), int(image[1]), int(image[3])
        data = bytes(image[6])
        # Naoqi substitutes silently (another colorspace, a smaller size): only the
        # image says what it is.
        if colorspace != DEPTH_COLORSPACE:
            raise ValueError(
                f"the depth camera served colorspace {colorspace}, "
                f"not depth ({DEPTH_COLORSPACE})"
            )
        if len(data) != width * height * 2:
            raise ValueError(
                f"a {width}x{height} depth image has {width * height * 2} bytes, "
                f"got {len(data)}"
            )
        return DepthCameraRead(
            width=width,
            height=height,
            data=data,
            naoqi_ts=_image_ts(image),
            fov=_image_fov(image),
            transform=transform,
        )

    def unsubscribe_depth_camera(self) -> None:
        handle, self._depth_camera_handle = self._depth_camera_handle, None
        if handle is not None:
            self._service("ALVideoDevice").unsubscribe(handle)

    # endregion

    # region Perception (specs/perception.md "The seam")

    def _follow(
        self, group: str, keys: tuple[str, ...], callback: Callable[..., None]
    ) -> None:
        links = self._perception_links.setdefault(group, [])
        for key in keys:
            links.append(self._watch(key, partial(callback, key)))

    def _unfollow(self, group: str) -> None:
        for watch in self._perception_links.pop(group, []):
            self._unwatch(watch)

    def _subscribe_extractor(self, service: str) -> None:
        extractor = self._service(service)
        name = PERCEPTION_SUBSCRIBER_NAMES[service]
        # A bridge that died may have left its subscription behind: give it back first.
        try:
            extractor.unsubscribe(name)
        except Exception:  # noqa: BLE001  (Naoqi raises for a name it doesn't hold)
            logger.debug("%s held no %s subscription", service, name)
        extractor.subscribe(name, PERCEPTION_PERIOD_MS, 0.0)
        self._extractors.add(service)

    def _unsubscribe_extractor(self, service: str) -> None:
        if service in self._extractors:
            self._extractors.discard(service)
            self._service(service).unsubscribe(PERCEPTION_SUBSCRIBER_NAMES[service])

    def subscribe_faces(self, callback: FacesCallback) -> None:
        self._subscribe_extractor("ALFaceDetection")
        self._follow("faces", (FACES_KEY,), lambda _key, value: callback(value))

    def unsubscribe_faces(self) -> None:
        self._unfollow("faces")
        self._unsubscribe_extractor("ALFaceDetection")

    def subscribe_people(self, callback: PeopleCallback) -> None:
        self._subscribe_extractor("ALPeoplePerception")
        self._follow("people", PEOPLE_KEYS, callback)

    def unsubscribe_people(self) -> None:
        self._unfollow("people")
        self._unsubscribe_extractor("ALPeoplePerception")

    def read_people(self) -> list[PersonRead]:
        memory = self._service("ALMemory")
        try:
            ids = [int(i) for i in memory.getData("PeoplePerception/PeopleList") or []]
        except RuntimeError:  # the key doesn't exist before the first population
            return []
        keys = [
            f"PeoplePerception/Person/{i}/{key}" for i in ids for key in PERSON_KEYS
        ]
        values = list(memory.getListData(keys)) if keys else []
        people: list[PersonRead] = []
        for n, person_id in enumerate(ids):
            row = dict(zip(PERSON_KEYS, values[n * len(PERSON_KEYS) :], strict=False))
            person = _person(person_id, row)
            if person is not None:
                people.append(person)
        return people

    def subscribe_awareness(self, callback: AwarenessCallback) -> None:
        self._follow("awareness", AWARENESS_KEYS, callback)

    def unsubscribe_awareness(self) -> None:
        self._unfollow("awareness")

    def engage_person(self, person_id: int) -> bool:
        return bool(self._service("ALBasicAwareness").engagePerson(person_id))

    # endregion


# One person's keys under PeoplePerception/Person/<id>/, in the order read_people reads.
PERSON_KEYS: tuple[str, ...] = (
    "IsVisible",
    "Distance",
    "AnglesYawPitch",
    "PositionInRobotFrame",
    "PositionInWorldFrame",
    "PresentSince",
    "NotSeenSince",
    "IsFaceDetected",
    "RealHeight",
)


def _robot_value(value: Any) -> str | None:
    """A RobotConfig value as a stripped string; None for a missing or empty one."""
    text = str(value).strip() if value is not None else ""
    return text or None


def _xyz(value: Any) -> tuple[float, float, float]:
    x, y, z = (float(v) for v in value[:3])
    return (x, y, z)


def _person(person_id: int, row: dict[str, Any]) -> PersonRead | None:
    """A person from their keys; None when the keys are already gone (they left between
    the population's read and theirs), or don't read as Naoqi documents them."""
    try:
        yaw, pitch = (float(v) for v in row["AnglesYawPitch"][:2])
        return PersonRead(
            person_id=person_id,
            visible=bool(row["IsVisible"]),
            distance=float(row["Distance"]),
            yaw=yaw,
            pitch=pitch,
            position_robot=_xyz(row["PositionInRobotFrame"]),
            position_world=_xyz(row["PositionInWorldFrame"]),
            present_since=float(row["PresentSince"] or 0.0),
            not_seen_since=float(row["NotSeenSince"] or 0.0),
            face_detected=bool(row.get("IsFaceDetected")),
            real_height=float(row.get("RealHeight") or 0.0),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _image_ts(image: list[Any]) -> float:
    """An ALVideoDevice image's capture time: its seconds and microseconds."""
    return image[4] + image[5] / 1e6


def _image_fov(image: list[Any]) -> tuple[float, float]:
    """An ALVideoDevice image's field of view: (left - right, top - bottom) angles."""
    left, top, right, bottom = (float(a) for a in image[8:12])
    return (left - right, top - bottom)


def yuv422_to_bgr(data: bytes, width: int, height: int) -> bytes:
    """Naoqi's YUV422 image (``Y0 U Y1 V`` for each pair of pixels, row-major) as BGR
    bytes, 3 a pixel (specs/camera.md "Colorspace").

    BT.601 at limited range (Y from 16 to 235), the conversion Naoqi itself applies: on a
    sim it reproduces Naoqi's own BGR of the same capture to within one level. Raises
    ``ValueError`` when ``data`` is not ``width x height x 2`` bytes."""
    import numpy as np

    if width % 2 or len(data) != width * height * 2:
        raise ValueError(
            f"a {width}x{height} YUV422 image has {width * height * 2} bytes, "
            f"got {len(data)}"
        )
    pairs = np.frombuffer(data, np.uint8).reshape(height, width // 2, 4)
    luma = (pairs[..., 0::2].reshape(height, width).astype(np.float32) - 16) * 1.164
    u = np.repeat(pairs[..., 1], 2, axis=1).astype(np.float32) - 128
    v = np.repeat(pairs[..., 3], 2, axis=1).astype(np.float32) - 128
    bgr = np.empty((height, width, 3), np.float32)
    bgr[..., 0] = luma + 2.017 * u
    bgr[..., 1] = luma - 0.392 * u - 0.813 * v
    bgr[..., 2] = luma + 1.596 * v
    return np.clip(np.rint(bgr), 0, 255).astype(np.uint8).tobytes()
