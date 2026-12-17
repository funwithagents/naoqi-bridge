"""The real backend (specs/robot.md): its connection rules and Naoqi calls, against a
stub ``qi`` module. No robot, network or real ``qi`` needed.
"""

import sys
import threading
import time
from typing import Any

import numpy as np
import pytest
from qi_stub import StubSession

from naoqi_bridge.errors import NotSupportedError
from naoqi_bridge.real_robot import RealNaoqiRobot, yuv422_to_bgr
from naoqi_bridge.robot import POSTURE_KEYS, TOUCH_KEYS, RobotConnectionError


def test_real_backend_without_qi_fails_loudly_instead_of_faking(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setitem(sys.modules, "qi", None)  # makes `import qi` raise ImportError
    with pytest.raises(RobotConnectionError, match="qi"):
        RealNaoqiRobot("10.0.0.5").connect()


def test_real_backend_needs_an_address(stub_qi: type[StubSession]):
    with pytest.raises(RobotConnectionError, match="IP"):
        RealNaoqiRobot("").connect()
    assert stub_qi.connects == 0


def test_real_backend_connects_and_reaches_naoqi(stub_qi: type[StubSession]):
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    robot.say("hello")
    assert stub_qi.calls == [("ALAnimatedSpeech", "say", ("hello",))]


def test_real_backend_does_not_retry_a_failed_connect(stub_qi: type[StubSession]):
    stub_qi.failures = 1  # a second attempt would succeed
    with pytest.raises(RobotConnectionError, match="cannot reach") as caught:
        RealNaoqiRobot("10.0.0.5").connect()
    assert stub_qi.connects == 1
    assert stub_qi.closed == 1  # the failed attempt's session is released
    assert isinstance(caught.value.__cause__, RuntimeError)


def test_real_backend_gives_up_on_a_silent_host_at_its_timeout(
    stub_qi: type[StubSession],
):
    stub_qi.silent = 1
    started = time.monotonic()
    with pytest.raises(RobotConnectionError, match="no answer within 0.2 s"):
        RealNaoqiRobot("10.0.0.5", connect_timeout_s=0.2).connect()
    assert 0.2 <= time.monotonic() - started < 1.0
    assert stub_qi.connects == 1
    assert stub_qi.futures[0].cancelled
    assert stub_qi.closed == 1


def test_real_backend_gives_up_a_connect_in_flight_when_cancelled(
    stub_qi: type[StubSession],
):
    stub_qi.silent = 1
    cancel = threading.Event()
    threading.Timer(0.1, cancel.set).start()
    started = time.monotonic()
    with pytest.raises(RobotConnectionError, match="cancelled"):
        RealNaoqiRobot("10.0.0.5", connect_timeout_s=10.0).connect(cancel)
    assert time.monotonic() - started < 1.0  # not the 10 s timeout
    assert stub_qi.futures[0].cancelled
    assert stub_qi.closed == 1


def test_real_backend_already_cancelled_makes_no_attempt(
    stub_qi: type[StubSession],
):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(RobotConnectionError, match="cancelled"):
        RealNaoqiRobot("10.0.0.5").connect(cancel)
    assert stub_qi.connects == 0


@pytest.mark.parametrize(
    ("channel", "code"), [("front", 3), ("rear", 4), ("left", 1), ("right", 2)]
)
def test_real_backend_subscribes_to_the_configured_microphone(
    stub_qi: type[StubSession], channel: Any, code: int
):
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    robot.subscribe_audio(lambda *_: None, channel)
    assert (
        "ALAudioDevice",
        "setClientPreferences",
        ("NaoqiBridgeAudio", 16000, code, 0),
    ) in (stub_qi.calls)


def test_real_backend_refuses_robot_calls_while_disconnected(
    stub_qi: type[StubSession],
):
    robot = RealNaoqiRobot("10.0.0.5")
    with pytest.raises(RobotConnectionError, match="not connected"):
        robot.say("hello")
    with pytest.raises(RobotConnectionError, match="not connected"):
        robot.subscribe_audio(lambda *_: None, "front")
    assert stub_qi.calls == []


def test_real_backend_close_forgets_its_subscriptions(stub_qi: type[StubSession]):
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    robot.subscribe_touch(lambda key, value: None)
    robot.subscribe_posture(lambda key, value: None)
    robot.subscribe_audio(lambda *_: None, "front")
    robot.close()
    stub_qi.calls.clear()
    # Nothing left to release: no disconnect, no unregister, and no error either.
    robot.unsubscribe_touch()
    robot.unsubscribe_posture()
    robot.unsubscribe_audio()
    assert stub_qi.calls == []


def test_real_backend_asks_motion_whether_the_robot_is_awake(
    stub_qi: type[StubSession],
):
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    assert robot.is_awake() is True
    assert stub_qi.calls == [("ALMotion", "robotIsWakeUp", ())]


def test_real_backend_sets_posture_retries_before_moving(stub_qi: type[StubSession]):
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    assert robot.go_to_posture("Sit", 0.5, 2) is True
    assert stub_qi.calls == [
        ("ALRobotPosture", "setMaxTryNumber", (2,)),
        ("ALRobotPosture", "goToPosture", ("Sit", 0.5)),
    ]


def test_real_backend_stops_a_posture_move(stub_qi: type[StubSession]):
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    robot.stop_posture()
    assert stub_qi.calls == [("ALRobotPosture", "stopMove", ())]


def test_real_backend_reads_the_posture_and_its_family(stub_qi: type[StubSession]):
    stub_qi.returns = {
        ("ALRobotPosture", "getPosture"): "Sit",
        ("ALRobotPosture", "getPostureFamily"): "Sitting",
    }
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    assert robot.get_posture() == ("Sit", "Sitting")


def test_real_backend_reads_which_robot_it_is(stub_qi: type[StubSession]):
    # As naoqi-sim's Pepper publishes itself (specs/robot.md "The robot").
    stub_qi.returns[("ALMemory", "getListData")] = ["Juliette", " 1.1.0 "]
    stub_qi.returns[("ALRobotPosture", "getPostureList")] = [
        "Crouch", "Stand", "StandInit", "StandZero",
    ]  # fmt: skip
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    read = robot.read_robot()
    assert (read.body_type, read.body_version) == ("Juliette", "1.1.0")
    assert read.postures == ("Crouch", "Stand", "StandInit", "StandZero")
    assert ("ALMemory", "getListData", (
        ["RobotConfig/Body/Type", "RobotConfig/Body/Version"],
    )) in stub_qi.calls  # fmt: skip


def test_a_robot_that_publishes_no_identity_reads_as_unknown(
    stub_qi: type[StubSession],
):
    # A desktop naoqi-bin answers None for keys it doesn't hold.
    stub_qi.returns[("ALMemory", "getListData")] = [None, ""]
    stub_qi.returns[("ALRobotPosture", "getPostureList")] = ["Stand"]
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    read = robot.read_robot()
    assert (read.body_type, read.body_version, read.postures) == (
        None,
        None,
        ("Stand",),
    )


def test_real_backend_follows_naoqis_posture_events_until_unsubscribed(
    stub_qi: type[StubSession],
):
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    robot.subscribe_posture(lambda key, value: None)
    robot.unsubscribe_posture()
    robot.unsubscribe_posture()  # nothing left to release
    assert stub_qi.calls == [
        ("ALMemory", "connect", ("PostureChanged",)),
        ("ALMemory", "connect", ("PostureFamilyChanged",)),
        ("ALMemory", "disconnect", ("PostureChanged",)),
        ("ALMemory", "disconnect", ("PostureFamilyChanged",)),
    ]


def test_connect_accepts_the_metaobject_cache_before_the_first_session(
    stub_qi: type[StubSession],
):
    import os

    seen: list[str | None] = []
    session = stub_qi.connect

    def connect(self: StubSession, url: str, _async: bool = False) -> Any:
        seen.append(os.environ.get("QI_TRANSPORT_CAPABILITIES"))
        return session(self, url, _async)

    stub_qi.connect = connect  # type: ignore[method-assign]
    try:
        RealNaoqiRobot("10.0.0.5").connect()
    finally:
        stub_qi.connect = session  # type: ignore[method-assign]
    # Set when the session connects: libqi reads it at the process's first session.
    assert seen == ["MetaObjectCache"]


def test_a_registered_service_is_reachable_the_session_listens_first(
    stub_qi: type[StubSession],
):
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    robot.subscribe_audio(lambda *_: None, "front")
    robot.unsubscribe_audio()
    robot.subscribe_audio(lambda *_: None, "front")
    session_calls = [call for call in stub_qi.calls if call[0] == "session"]
    # A real robot calls the audio sink back at an address of this host: listening
    # on 127.0.0.1 alone, it can't reach it. Once per session.
    assert session_calls == [
        ("session", "listen", ("tcp://0.0.0.0:0",)),
        ("session", "registerService", ("NaoqiBridgeAudio",)),
        ("session", "unregisterService", (7,)),
        ("session", "registerService", ("NaoqiBridgeAudio",)),
    ]


def test_a_robot_refusing_memory_subscribers_is_followed_through_events(
    stub_qi: type[StubSession],
):
    stub_qi.refuse_subscribers = True
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    touches: list[tuple[str, Any]] = []
    postures: list[tuple[str, Any]] = []
    robot.subscribe_touch(lambda key, value: touches.append((key, value)))
    robot.subscribe_posture(lambda key, value: postures.append((key, value)))

    (name,) = stub_qi.registered
    assert name.startswith("NaoqiBridgeEvents_")
    subscribed = [
        args for service, method, args in stub_qi.calls if method == "subscribeToEvent"
    ]
    assert subscribed == [(key, name, "onEvent") for key in TOUCH_KEYS + POSTURE_KEYS]

    # Naoqi calls the service: each key reaches its own callback, with its value.
    events = stub_qi.registered[name]
    events.onEvent("FrontTactilTouched", 1.0, name)
    events.onEvent("PostureChanged", "Stand", name)
    events.onEvent("SomethingElse", 3, name)
    assert touches == [("FrontTactilTouched", 1.0)]
    assert postures == [("PostureChanged", "Stand")]

    stub_qi.calls.clear()
    robot.unsubscribe_touch()
    events.onEvent("FrontTactilTouched", 0.0, name)
    assert touches == [("FrontTactilTouched", 1.0)]  # no longer followed
    assert stub_qi.calls == [
        ("ALMemory", "unsubscribeToEvent", (key, name)) for key in TOUCH_KEYS
    ]

    # ALMemory keeps a module's subscriptions past its session: close gives them back.
    stub_qi.calls.clear()
    robot.close()
    assert stub_qi.calls == [
        ("ALMemory", "unsubscribeToEvent", (key, name)) for key in POSTURE_KEYS
    ]


def test_memory_events_stay_with_the_session_that_registered_them(
    stub_qi: type[StubSession],
):
    stub_qi.refuse_subscribers = True
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    robot.subscribe_touch(lambda key, value: None)
    robot.close()
    robot.connect()
    robot.subscribe_touch(lambda key, value: None)
    # A new session registers its own service, and listens again to reach it.
    assert len(stub_qi.registered) == 2
    listens = [call for call in stub_qi.calls if call[1] == "listen"]
    assert len(listens) == 2


class _AnimatedSpeech:
    """ALAnimatedSpeech: ``say`` runs until ``_stopAll`` ends it with Naoqi's
    "Future canceled" error, or raises ``fails_with``."""

    def __init__(self, fails_with: str = "") -> None:
        self.fails_with = fails_with
        self.stopped = threading.Event()
        self.calls: list[str] = []

    def say(self, text: str) -> None:
        if self.fails_with:
            raise RuntimeError(self.fails_with)
        if self.stopped.wait(5.0):
            raise RuntimeError("Future canceled.")

    def _stopAll(self, blocking: bool) -> None:
        self.calls.append(f"_stopAll({blocking})")
        self.stopped.set()


def _speaking_robot(
    stub_qi: type[StubSession], speech: _AnimatedSpeech
) -> RealNaoqiRobot:
    robot = RealNaoqiRobot("127.0.0.1")
    robot.connect()
    robot._services["ALAnimatedSpeech"] = speech  # pyright: ignore[reportPrivateUsage]
    return robot


def test_stop_speech_ends_a_say_at_once_and_the_say_returns(
    stub_qi: type[StubSession],
):
    speech = _AnimatedSpeech()
    robot = _speaking_robot(stub_qi, speech)
    outcome: list[object] = []

    def say() -> None:
        try:
            robot.say("a long sentence")
            outcome.append("returned")
        except RuntimeError as e:
            outcome.append(e)

    saying = threading.Thread(target=say)
    saying.start()
    time.sleep(0.05)
    robot.stop_speech()
    saying.join(1.0)
    # Stopped is how a say ends, though Naoqi's call raised "Future canceled".
    assert outcome == ["returned"]
    # ALAnimatedSpeech's own stop (at once), then the TTS's.
    assert speech.calls == ["_stopAll(False)"]
    assert ("ALTextToSpeech", "stopAll", ()) in stub_qi.calls


def test_a_say_naoqi_fails_without_a_stop_still_raises(stub_qi: type[StubSession]):
    robot = _speaking_robot(stub_qi, _AnimatedSpeech(fails_with="no voice"))
    robot.stop_speech()  # a stop before this say does not excuse its failure
    with pytest.raises(RuntimeError, match="no voice"):
        robot.say("hello")


# --- Cameras (specs/camera.md "The seam") ---

TRANSFORM = [float(i) for i in range(16)]


# One pair of pixels in YUV422 (Y0 U Y1 V): black then white, no colour.
BLACK_WHITE_YUV422 = bytes([16, 128, 235, 128])


def _image(ts_s: int = 12, ts_us: int = 500000) -> list[Any]:
    """An ALVideoDevice image: width, height, layers, colorspace, ts_s, ts_us, buffer,
    camera id, left, top, right, bottom angles."""
    return [
        *(2, 1, 2, 9, ts_s, ts_us),
        bytearray(BLACK_WHITE_YUV422),
        *(0, 0.5, 0.4, -0.5, -0.4),
    ]


def _camera_robot(stub_qi: type[StubSession]) -> RealNaoqiRobot:
    stub_qi.returns[("ALVideoDevice", "unsubscribe")] = False  # no stale handle
    stub_qi.returns[("ALVideoDevice", "subscribeCamera")] = "NaoqiBridgeCameraTop_0"
    stub_qi.returns[("ALVideoDevice", "getImageRemote")] = _image()
    stub_qi.returns[("ALMotion", "getTransform")] = TRANSFORM
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    return robot


def test_subscribing_a_camera_clears_stale_handles_then_asks_for_yuv422(
    stub_qi: type[StubSession],
):
    robot = _camera_robot(stub_qi)
    robot.subscribe_camera("bottom", "vga", 15)
    assert stub_qi.calls == [
        *(
            ("ALVideoDevice", "unsubscribe", (f"NaoqiBridgeCameraBottom_{n}",))
            for n in range(7)
        ),
        ("ALVideoDevice", "subscribeCamera", ("NaoqiBridgeCameraBottom", 1, 2, 9, 15)),
    ]


def test_a_camera_naoqi_refuses_to_subscribe_raises(stub_qi: type[StubSession]):
    robot = _camera_robot(stub_qi)
    stub_qi.returns[("ALVideoDevice", "subscribeCamera")] = ""
    with pytest.raises(RuntimeError, match="NaoqiBridgeCameraTop"):
        robot.subscribe_camera("top", "qvga", 10)


def test_reading_a_camera_pulls_the_image_then_the_pose_then_releases(
    stub_qi: type[StubSession],
):
    robot = _camera_robot(stub_qi)
    robot.subscribe_camera("top", "qvga", 10)
    stub_qi.calls.clear()
    read = robot.read_camera("top")
    assert stub_qi.calls == [
        ("ALVideoDevice", "getImageRemote", ("NaoqiBridgeCameraTop_0",)),
        ("ALMotion", "getTransform", ("CameraTop", 2, True)),
        ("ALVideoDevice", "releaseImage", ("NaoqiBridgeCameraTop_0",)),
    ]
    assert read is not None
    assert (read.width, read.height) == (2, 1)
    assert read.data == bytes([0, 0, 0, 255, 255, 255])  # BGR, converted
    assert read.naoqi_ts == 12.5
    assert read.fov == pytest.approx((1.0, 0.8))
    assert read.transform == tuple(TRANSFORM)


def test_yuv422_converts_to_the_bgr_naoqi_would_serve():
    # Each pixel keeps its own luma and shares its pair's colour; BT.601 limited range,
    # Naoqi's own conversion: Y 16 is black, Y 235 white, and (81, 90, 240) pure red.
    pixels = bytes([16, 128, 235, 128, 81, 90, 81, 240])
    bgr = yuv422_to_bgr(pixels, 2, 2)
    assert bgr[:6] == bytes([0, 0, 0, 255, 255, 255])  # first row: black, white
    blue, green, red = bgr[6:9]
    assert (blue, green) == (0, 0) and red >= 250  # second row: red, twice
    assert bgr[9:12] == bgr[6:9]


def test_yuv422_round_trips_a_bgr_image():
    rng = np.random.default_rng(7)
    # Colour that is constant over each pair of pixels, as YUV422 can carry it.
    pairs = rng.integers(20, 236, size=(24, 16, 3)).astype(np.float64)
    bgr = np.repeat(pairs, 2, axis=1)
    b, g, r = bgr[..., 0], bgr[..., 1], bgr[..., 2]
    y = 16 + (65.738 * r + 129.057 * g + 25.064 * b) / 256
    u = 128 + (-37.945 * r - 74.494 * g + 112.439 * b) / 256
    v = 128 + (112.439 * r - 94.154 * g - 18.285 * b) / 256
    yuyv = np.empty((24, 16, 4))
    yuyv[..., 0], yuyv[..., 2] = y[:, 0::2], y[:, 1::2]
    yuyv[..., 1], yuyv[..., 3] = u[:, 0::2], v[:, 0::2]
    data = np.clip(np.rint(yuyv), 0, 255).astype(np.uint8).tobytes()
    back = np.frombuffer(yuv422_to_bgr(data, 32, 24), np.uint8).reshape(24, 32, 3)
    assert np.abs(back.astype(int) - bgr.astype(int)).max() <= 2


def test_a_yuv422_buffer_of_the_wrong_size_is_refused():
    with pytest.raises(ValueError, match="2x1 YUV422 image has 4 bytes, got 6"):
        yuv422_to_bgr(bytes(6), 2, 1)


def test_a_camera_that_returns_no_image_reads_as_none(stub_qi: type[StubSession]):
    robot = _camera_robot(stub_qi)
    stub_qi.returns[("ALVideoDevice", "getImageRemote")] = None
    robot.subscribe_camera("top", "qvga", 10)
    assert robot.read_camera("top") is None


def test_unsubscribing_a_camera_gives_its_handle_back_once(
    stub_qi: type[StubSession],
):
    robot = _camera_robot(stub_qi)
    robot.subscribe_camera("top", "qvga", 10)
    stub_qi.calls.clear()
    robot.unsubscribe_camera("top")
    robot.unsubscribe_camera("top")
    assert stub_qi.calls == [
        ("ALVideoDevice", "unsubscribe", ("NaoqiBridgeCameraTop_0",))
    ]
    with pytest.raises(RuntimeError, match="not subscribed"):
        robot.read_camera("top")


def test_close_unsubscribes_the_cameras_still_held(stub_qi: type[StubSession]):
    robot = _camera_robot(stub_qi)
    robot.subscribe_camera("top", "qvga", 10)
    stub_qi.calls.clear()
    robot.close()
    assert stub_qi.calls == [
        ("ALVideoDevice", "unsubscribe", ("NaoqiBridgeCameraTop_0",))
    ]
    assert stub_qi.closed == 1


# --- The depth camera (specs/depth_camera.md "The seam") ---


def _depth_image(colorspace: int = 17, buffer: bytes | None = None) -> list[Any]:
    """An ALVideoDevice depth image: 2x1 pixels, 1000 mm then no reading (0)."""
    data = buffer if buffer is not None else (1000).to_bytes(2, "little") + bytes(2)
    return [
        *(2, 1, 2, colorspace, 30, 250000),
        bytearray(data),
        2,
        0.5,
        0.4,
        -0.5,
        -0.4,
    ]


def _depth_robot(stub_qi: type[StubSession]) -> RealNaoqiRobot:
    robot = _camera_robot(stub_qi)
    stub_qi.returns[("ALVideoDevice", "subscribeCamera")] = "NaoqiBridgeCameraDepth_0"
    stub_qi.returns[("ALVideoDevice", "getImageRemote")] = _depth_image()
    return robot


# A stock NAO's services, as far as the capabilities go.
NAO_SERVICES = [
    "ALMemory",
    "ALMotion",
    "ALAudioDevice",
    "ALVideoDevice",
    "ALFaceDetection",
    "ALPeoplePerception",
    "ALBasicAwareness",
]


def test_the_capabilities_are_read_from_the_service_list(
    stub_qi: type[StubSession],
):
    stub_qi.service_names = NAO_SERVICES
    stub_qi.returns[("ALVideoDevice", "hasDepthCamera")] = False
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    assert robot.read_capabilities() == {
        "audio_in", "camera", "faces", "people", "awareness",
    }  # fmt: skip
    # a read: nothing subscribed to find out
    assert not [c for c in stub_qi.calls if "subscribe" in c[1].lower()]

    stub_qi.service_names = ["ALMemory", "ALMotion"]  # a desktop naoqi-bin's few
    assert robot.read_capabilities() == frozenset()


def test_whether_the_robot_has_a_depth_camera_is_asked_of_its_video_device(
    stub_qi: type[StubSession],
):
    stub_qi.service_names = NAO_SERVICES
    robot = _depth_robot(stub_qi)
    stub_qi.returns[("ALVideoDevice", "hasDepthCamera")] = False
    assert "depth_camera" not in robot.read_capabilities()
    stub_qi.returns[("ALVideoDevice", "hasDepthCamera")] = True
    assert "depth_camera" in robot.read_capabilities()


def test_a_depth_camera_question_that_fails_leaves_only_it_absent(
    stub_qi: type[StubSession], caplog: pytest.LogCaptureFixture
):
    stub_qi.service_names = NAO_SERVICES

    def refuse() -> bool:
        raise RuntimeError("ALVideoDevice::hasDepthCamera: no such method")

    stub_qi.returns[("ALVideoDevice", "hasDepthCamera")] = refuse
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    with caplog.at_level("WARNING"):
        offered = robot.read_capabilities()
    assert offered == {"audio_in", "camera", "faces", "people", "awareness"}
    assert "depth camera" in caplog.text


def test_without_a_video_device_the_depth_camera_is_not_asked(
    stub_qi: type[StubSession],
):
    stub_qi.service_names = [s for s in NAO_SERVICES if s != "ALVideoDevice"]
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    assert robot.read_capabilities() == {"audio_in", "faces", "people", "awareness"}
    assert ("ALVideoDevice", "hasDepthCamera", ()) not in stub_qi.calls


def test_subscribing_the_depth_camera_clears_stale_handles_then_asks_for_depth(
    stub_qi: type[StubSession],
):
    robot = _depth_robot(stub_qi)
    robot.subscribe_depth_camera("qqvga", 10)
    assert stub_qi.calls == [
        *(
            ("ALVideoDevice", "unsubscribe", (f"NaoqiBridgeCameraDepth_{n}",))
            for n in range(7)
        ),
        ("ALVideoDevice", "subscribeCamera", ("NaoqiBridgeCameraDepth", 2, 0, 17, 10)),
    ]


def test_reading_the_depth_camera_pulls_the_image_then_its_pose_then_releases(
    stub_qi: type[StubSession],
):
    robot = _depth_robot(stub_qi)
    robot.subscribe_depth_camera("qvga", 10)
    stub_qi.calls.clear()
    read = robot.read_depth_camera()
    assert stub_qi.calls == [
        ("ALVideoDevice", "getImageRemote", ("NaoqiBridgeCameraDepth_0",)),
        ("ALMotion", "getTransform", ("CameraDepth", 2, True)),
        ("ALVideoDevice", "releaseImage", ("NaoqiBridgeCameraDepth_0",)),
    ]
    assert read is not None
    assert (read.width, read.height) == (2, 1)
    assert read.data == bytes([0xE8, 0x03, 0, 0])  # Naoqi's millimetres, untouched
    assert read.naoqi_ts == 30.25
    assert read.fov == pytest.approx((1.0, 0.8))
    assert read.transform == tuple(TRANSFORM)


@pytest.mark.parametrize(
    ("image", "error"),
    [
        # Asked for YUV422, the depth camera serves depth; asked for depth, a camera
        # that isn't one would serve its own colorspace: only the image tells.
        (_depth_image(colorspace=9), "served colorspace 9, not depth"),
        (_depth_image(buffer=bytes(6)), "2x1 depth image has 4 bytes, got 6"),
    ],
)
def test_a_depth_image_naoqi_substituted_is_a_failed_read(
    stub_qi: type[StubSession], image: list[Any], error: str
):
    robot = _depth_robot(stub_qi)
    robot.subscribe_depth_camera("qqvga", 10)
    stub_qi.returns[("ALVideoDevice", "getImageRemote")] = image
    with pytest.raises(ValueError, match=error):
        robot.read_depth_camera()


def test_closing_gives_the_depth_camera_back(stub_qi: type[StubSession]):
    robot = _depth_robot(stub_qi)
    robot.subscribe_depth_camera("qqvga", 10)
    stub_qi.calls.clear()
    robot.close()
    assert ("ALVideoDevice", "unsubscribe", ("NaoqiBridgeCameraDepth_0",)) in (
        stub_qi.calls
    )
    with pytest.raises(RobotConnectionError, match="not connected"):
        robot.read_depth_camera()


def test_camera_calls_while_disconnected_raise(stub_qi: type[StubSession]):
    robot = RealNaoqiRobot("10.0.0.5")
    with pytest.raises(RobotConnectionError, match="not connected"):
        robot.subscribe_camera("top", "qvga", 10)
    with pytest.raises(RobotConnectionError, match="not connected"):
        robot.read_camera("top")
    assert stub_qi.calls == []


# --- Perception (specs/perception.md "The seam") ---


def _perception_robot(stub_qi: type[StubSession]) -> RealNaoqiRobot:
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    stub_qi.calls.clear()
    return robot


def test_face_detection_subscribes_the_extractor_after_clearing_its_name(
    stub_qi: type[StubSession],
):
    robot = _perception_robot(stub_qi)
    robot.subscribe_faces(lambda value: None)
    robot.unsubscribe_faces()
    robot.unsubscribe_faces()  # nothing left to give back
    assert stub_qi.calls == [
        ("ALFaceDetection", "unsubscribe", ("NaoqiBridgeFaces",)),
        ("ALFaceDetection", "subscribe", ("NaoqiBridgeFaces", 200, 0.0)),
        ("ALMemory", "connect", ("FaceDetected",)),
        ("ALMemory", "disconnect", ("FaceDetected",)),
        ("ALFaceDetection", "unsubscribe", ("NaoqiBridgeFaces",)),
    ]


def test_a_stale_subscription_naoqi_does_not_hold_is_no_error(
    stub_qi: type[StubSession],
):
    def unknown(name: str) -> None:
        raise RuntimeError(f"{name} is not subscribed")

    robot = _perception_robot(stub_qi)
    stub_qi.returns[("ALPeoplePerception", "unsubscribe")] = unknown
    robot.subscribe_people(lambda key, value: None)
    assert ("ALPeoplePerception", "subscribe", ("NaoqiBridgePeople", 200, 0.0)) in (
        stub_qi.calls
    )
    assert [
        args[0] for service, method, args in stub_qi.calls if method == "connect"
    ] == [
        "PeoplePerception/PopulationUpdated",
        "PeoplePerception/JustArrived",
        "PeoplePerception/JustLeft",
        "PeoplePerception/PopulationReset",
    ]


def test_the_population_is_read_in_one_call_and_a_person_already_gone_is_skipped(
    stub_qi: type[StubSession],
):
    keys_read: list[list[str]] = []

    def values(keys: list[str]) -> list[Any]:
        keys_read.append(keys)
        person = {
            "IsVisible": True,
            "Distance": 1.2,
            "AnglesYawPitch": [0.3, -0.1],
            "PositionInRobotFrame": [1.0, 0.3, 0.5],
            "PositionInWorldFrame": [2.0, 0.3, 0.5],
            "PresentSince": 4,
            "NotSeenSince": 0,
            "IsFaceDetected": None,  # never said: not detected
            "RealHeight": 1.7,
        }
        # person 3 is complete; person 9 left between the two reads
        return [person[k.rsplit("/", 1)[1]] if "/3/" in k else None for k in keys]

    stub_qi.returns[("ALMemory", "getData")] = [3, 9]
    stub_qi.returns[("ALMemory", "getListData")] = values
    robot = _perception_robot(stub_qi)
    [person] = robot.read_people()
    assert len(keys_read) == 1 and len(keys_read[0]) == 18  # 9 keys, 2 people
    assert person.person_id == 3
    assert (person.visible, person.distance, person.yaw, person.pitch) == (
        True,
        1.2,
        0.3,
        -0.1,
    )
    assert person.position_robot == (1.0, 0.3, 0.5)
    assert person.position_world == (2.0, 0.3, 0.5)
    assert (person.present_since, person.face_detected, person.real_height) == (
        4.0,
        False,
        1.7,
    )


def test_no_population_yet_reads_as_nobody(stub_qi: type[StubSession]):
    def missing(key: str) -> None:
        raise RuntimeError(f"ALMemory: {key} does not exist")

    stub_qi.returns[("ALMemory", "getData")] = missing
    robot = _perception_robot(stub_qi)
    assert robot.read_people() == []
    assert not [call for call in stub_qi.calls if call[1] == "getListData"]


def test_close_gives_the_extractors_back(stub_qi: type[StubSession]):
    robot = _perception_robot(stub_qi)
    robot.subscribe_faces(lambda value: None)
    robot.subscribe_people(lambda key, value: None)
    stub_qi.calls.clear()
    robot.close()
    assert sorted(call for call in stub_qi.calls if call[1] == "unsubscribe") == [
        ("ALFaceDetection", "unsubscribe", ("NaoqiBridgeFaces",)),
        ("ALPeoplePerception", "unsubscribe", ("NaoqiBridgePeople",)),
    ]


def test_engaging_a_person_is_awareness_engage_person(stub_qi: type[StubSession]):
    robot = _perception_robot(stub_qi)
    stub_qi.returns[("ALBasicAwareness", "engagePerson")] = False
    assert robot.engage_person(12) is False
    assert stub_qi.calls == [("ALBasicAwareness", "engagePerson", (12,))]


def test_awareness_starts_in_its_modes_stops_and_is_read_back(
    stub_qi: type[StubSession],
):
    robot = _perception_robot(stub_qi)
    stub_qi.returns[("ALBasicAwareness", "isAwarenessRunning")] = True
    stub_qi.returns[("ALBasicAwareness", "getEngagementMode")] = "SemiEngaged"
    stub_qi.returns[("ALBasicAwareness", "getTrackingMode")] = "WholeBody"
    robot.start_awareness("SemiEngaged", "WholeBody")
    read = robot.read_awareness()
    robot.stop_awareness()
    robot.set_awareness_modes(
        "FullyEngaged", "Head"
    )  # stopped: kept for the next start
    assert [call[1:] for call in stub_qi.calls] == [
        ("setEngagementMode", ("SemiEngaged",)),
        ("setTrackingMode", ("WholeBody",)),
        ("startAwareness", ()),
        ("isAwarenessRunning", ()),
        ("getEngagementMode", ()),
        ("getTrackingMode", ()),
        ("stopAwareness", ()),
        ("setEngagementMode", ("FullyEngaged",)),
        ("setTrackingMode", ("Head",)),
    ]
    assert (read.running, read.engagement_mode, read.tracking_mode) == (
        True,
        "SemiEngaged",
        "WholeBody",
    )


# --- The state (specs/state.md "The seam") ---------------------------------------


def test_real_backend_reads_the_state_with_abilities_on_autonomous_life(
    stub_qi: type[StubSession],
):
    stub_qi.returns = {
        ("ALAutonomousLife", "getState"): "solitary",
        ("ALMotion", "robotIsWakeUp"): True,
        ("ALRobotPosture", "getPosture"): "Stand",
        ("ALRobotPosture", "getPostureFamily"): "Standing",
        ("ALMotion", "getBreathEnabled"): lambda chain: chain == "Head",
        ("ALBasicAwareness", "isAwarenessRunning"): False,
        ("ALBasicAwareness", "getEngagementMode"): "Unengaged",
        ("ALBasicAwareness", "getTrackingMode"): "Head",
        ("ALAutonomousLife", "getAutonomousAbilityEnabled"): (
            lambda name: name == "AutonomousBlinking"
        ),
        ("ALTextToSpeech", "getLanguage"): "French",
        ("ALAudioDevice", "getOutputVolume"): 60,
    }
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    read = robot.read_state()
    assert (read.autonomous_life, read.awake) == ("solitary", True)
    assert (read.posture, read.posture_family) == ("Stand", "Standing")
    assert read.breathing == {"Head": True, "LArm": False, "RArm": False, "Legs": False}
    assert read.awareness is not None and not read.awareness.running
    assert read.abilities == {
        "blinking": True,
        "background_movement": False,
        "listening_movement": False,
        "speaking_movement": False,
    }
    assert (read.language, read.volume) == ("French", 60)
    assert not any(service == "ALAutonomousMoves" for service, _, _ in stub_qi.calls)


def test_real_backend_falls_back_on_autonomous_moves_without_abilities(
    stub_qi: type[StubSession],
):
    # NAOqi 2.1: no abilities on ALAutonomousLife, two switches on ALAutonomousMoves.
    stub_qi.missing = {("ALAutonomousLife", "getAutonomousAbilityEnabled")}
    stub_qi.returns = {
        ("ALAutonomousMoves", "getBackgroundStrategy"): "none",
        ("ALAutonomousMoves", "getExpressiveListeningEnabled"): True,
    }
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    assert robot.read_state().abilities == {
        "blinking": None,
        "background_movement": False,
        "listening_movement": True,
        "speaking_movement": None,
    }
    stub_qi.calls.clear()
    robot.set_ability("background_movement", True)
    robot.set_ability("listening_movement", False)
    assert stub_qi.calls == [
        ("ALAutonomousMoves", "setBackgroundStrategy", ("backToNeutral",)),
        ("ALAutonomousMoves", "setExpressiveListeningEnabled", (False,)),
    ]
    with pytest.raises(NotSupportedError, match="no blinking ability"):
        robot.set_ability("blinking", True)


def test_real_backend_sets_abilities_life_and_volume(stub_qi: type[StubSession]):
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    robot.set_ability("speaking_movement", False)
    robot.set_autonomous_life("disabled")
    robot.set_volume(40)
    assert stub_qi.calls == [
        (
            "ALAutonomousLife",
            "setAutonomousAbilityEnabled",
            ("SpeakingMovement", False),
        ),
        ("ALAutonomousLife", "setState", ("disabled",)),
        ("ALAudioDevice", "setOutputVolume", (40,)),
    ]


def test_real_backend_leaves_a_field_it_cannot_read_unknown(
    stub_qi: type[StubSession],
):
    def refused(*_: Any) -> Any:
        raise RuntimeError("ALAudioDevice is not ready")

    stub_qi.returns = {
        ("ALAudioDevice", "getOutputVolume"): refused,
        ("ALTextToSpeech", "getLanguage"): "English",
    }
    robot = RealNaoqiRobot("10.0.0.5")
    robot.connect()
    read = robot.read_state()
    assert read.volume is None
    assert read.language == "English"
