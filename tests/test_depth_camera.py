"""The depth camera (specs/depth_camera.md) on the ``fake`` backend, driven through
``bridge.depth_camera`` the way a caller uses it: publishing, the frame and its depth
view, the session's lifecycle, the checks at the call, a robot without one, failures.

The pull itself is the colour feeds' (tests/test_camera.py covers its pacing and
subscribers); these tests cover what the depth feed adds. No robot needed.
"""

import asyncio
import logging
from collections.abc import Iterator

import numpy as np
import pytest

from naoqi_bridge import (
    BridgeError,
    DepthCameraStream,
    DepthFrame,
    NaoqiBridge,
    NaoqiBridgeConfig,
    NotRunningError,
    NotSupportedError,
    StreamSettings,
)
from naoqi_bridge import camera as camera_module
from naoqi_bridge.fake_robot import (
    FAKE_DEPTH_CAMERA_FOV,
    FAKE_DEPTH_CAMERA_TRANSFORM,
    FakeNaoqiRobot,
)
from naoqi_bridge.robot import CAPABILITIES, DepthCameraRead

DEPTH_ONLY = NaoqiBridgeConfig(
    streams=StreamSettings(
        depth_camera=DepthCameraStream(enabled=True, resolution="qqvga", fps=30)
    )
)


@pytest.fixture
def has_depth(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The fake as a Pepper 1.8a's head: with a depth camera."""
    monkeypatch.setattr(FakeNaoqiRobot, "CAPABILITIES", CAPABILITIES)
    yield


def fake(bridge: NaoqiBridge) -> FakeNaoqiRobot:
    robot = bridge.robot
    assert isinstance(robot, FakeNaoqiRobot)
    return robot


@pytest.mark.usefixtures("has_depth")
def test_the_feed_publishes_each_new_depth_frame_once_in_order():
    async def run() -> tuple[list[DepthFrame], int, int]:
        async with NaoqiBridge(DEPTH_ONLY) as bridge:
            feed = bridge.depth_camera
            frames: list[DepthFrame] = []
            async with asyncio.timeout(2.0):
                async for frame in feed.frames():
                    frames.append(frame)
                    if len(frames) == 3:
                        break
            fake(bridge).camera_period_s = None  # the fake repeats its frame now
            await asyncio.sleep(0.05)
            frozen_at = feed.published_count
            await asyncio.sleep(0.15)  # several pulls at 30 fps
            return frames, frozen_at, feed.published_count

    frames, frozen_at, later = asyncio.run(run())
    ids = [f.frame_id for f in frames]
    assert ids == sorted(set(ids))
    stamps = [f.naoqi_ts for f in frames]
    assert stamps == sorted(set(stamps))  # each a new capture
    assert later == frozen_at  # a repeated frame is not published again


@pytest.mark.usefixtures("has_depth")
def test_a_depth_frame_is_millimetres_with_the_sensors_pose_and_field_of_view():
    async def run() -> DepthFrame:
        async with NaoqiBridge(DEPTH_ONLY) as bridge:
            return await bridge.depth_camera.wait_for(lambda f: f.frame_id >= 2)

    frame = asyncio.run(run())
    assert (frame.width, frame.height) == (160, 120)
    assert len(frame.data) == 160 * 120 * 2
    depth = frame.depth
    assert depth.shape == (120, 160) and depth.dtype == np.uint16
    assert not depth.flags.writeable
    assert np.frombuffer(frame.data, "<u2").reshape(120, 160).tobytes() == (
        depth.tobytes()
    )
    # The fake's image: no reading on row 0, then 1 m on the left to 5 m on the
    # right, shifted by the frame's index.
    assert not depth[0].any()
    shift = int(depth[1, 0]) - 1000
    assert 0 <= shift < 256
    assert int(depth[1, -1]) == 5000 + shift
    assert (np.diff(depth[1:].astype(int), axis=1) >= 0).all()
    assert (depth[1:] == depth[1]).all()
    assert frame.fov == FAKE_DEPTH_CAMERA_FOV
    assert frame.camera_transform == FAKE_DEPTH_CAMERA_TRANSFORM
    assert not hasattr(frame, "image")  # never taken for a picture


@pytest.mark.usefixtures("has_depth")
def test_latest_is_none_outside_a_session_and_frames_end_with_it():
    async def run() -> tuple[DepthFrame | None, int, DepthFrame | None, int]:
        bridge = NaoqiBridge(DEPTH_ONLY)
        before = bridge.depth_camera.latest()
        async with bridge:
            await bridge.depth_camera.wait_for(lambda _: True)
            seen = 0

            async def follow() -> None:
                nonlocal seen
                async for _ in bridge.depth_camera.frames():
                    seen += 1

            follower = asyncio.create_task(follow())
            await asyncio.sleep(0.1)
        async with asyncio.timeout(1.0):
            await follower  # ended with the session, not cancelled
        first_session = bridge.depth_camera.published_count
        after = bridge.depth_camera.latest()
        async with bridge:
            frame = await bridge.depth_camera.wait_for(lambda _: True)
        return before, seen, after, frame.frame_id - first_session

    before, seen, after, counted_on = asyncio.run(run())
    assert before is None and after is None
    assert seen >= 1
    assert counted_on >= 1  # frame_id counts on across sessions


def test_frames_on_a_disabled_or_stopped_depth_camera_raise_at_the_call(
    has_depth: None,
):
    enabled = NaoqiBridge(DEPTH_ONLY)
    assert enabled.depth_camera.enabled
    with pytest.raises(NotRunningError):
        enabled.depth_camera.frames()  # enabled, but no session

    async def run() -> None:
        async with NaoqiBridge() as running:  # the default config: depth off
            assert not running.depth_camera.enabled
            with pytest.raises(BridgeError, match=r"streams\.depth_camera\.enabled"):
                running.depth_camera.frames()
            with pytest.raises(BridgeError, match=r"streams\.depth_camera\.enabled"):
                await running.depth_camera.wait_for(lambda _: True)
            assert running.depth_camera.latest() is None

    asyncio.run(run())


@pytest.mark.usefixtures("has_depth")
def test_the_bridge_subscribes_the_depth_camera_only_when_enabled_and_gives_it_back():
    config = NaoqiBridgeConfig(
        streams=StreamSettings(
            depth_camera=DepthCameraStream(enabled=True, resolution="qvga", fps=5)
        )
    )

    async def run(config: NaoqiBridgeConfig) -> list[tuple[str, dict[str, object]]]:
        async with NaoqiBridge(config) as bridge:
            robot = fake(bridge)
        return [c for c in robot.commands if "depth" in c[0]]

    assert asyncio.run(run(config)) == [
        ("subscribe_depth_camera", {"resolution": "qvga", "fps": 5}),
        ("unsubscribe_depth_camera", {}),
    ]
    assert asyncio.run(run(NaoqiBridgeConfig())) == []


def test_a_robot_without_a_depth_camera_fails_start_and_leaves_nothing_behind(
    monkeypatch: pytest.MonkeyPatch,
):
    robots: list[FakeNaoqiRobot] = []
    real_init = FakeNaoqiRobot.__init__

    def recording_init(self: FakeNaoqiRobot) -> None:
        real_init(self)
        robots.append(self)

    monkeypatch.setattr(FakeNaoqiRobot, "__init__", recording_init)
    bridge = NaoqiBridge(DEPTH_ONLY)  # the fake is a NAO V5: no depth camera

    with pytest.raises(NotSupportedError, match="no depth camera"):
        asyncio.run(bridge.connect())
    assert not bridge.connected
    with pytest.raises(NotSupportedError, match="disable streams.depth_camera"):
        asyncio.run(bridge.start())
    assert not bridge.running
    for robot in robots:
        assert not robot.connected  # closed
        # refused at connect(), before anything is subscribed
        assert [name for name, _ in robot.commands] == ["connect", "close"]


@pytest.mark.usefixtures("has_depth")
def test_a_failing_depth_read_keeps_the_last_frame_and_warns_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setattr(camera_module, "CAMERA_DOWN_S", 0.1)

    async def run() -> tuple[bool, bool]:
        async with NaoqiBridge(DEPTH_ONLY) as bridge:
            robot = fake(bridge)
            feed = bridge.depth_camera
            kept = await feed.wait_for(lambda _: True)
            working = robot.read_depth_camera

            def broken() -> DepthCameraRead | None:
                raise ValueError("the depth camera served colorspace 9")

            robot.read_depth_camera = broken  # type: ignore[method-assign]
            await asyncio.sleep(0.05)
            kept = feed.latest()
            await asyncio.sleep(0.3)  # well past CAMERA_DOWN_S
            stayed = feed.latest() is kept
            robot.read_depth_camera = working  # type: ignore[method-assign]
            assert kept is not None
            recovered = await feed.wait_for(lambda f: f.frame_id > kept.frame_id)
            return stayed, recovered.frame_id > kept.frame_id

    with caplog.at_level(logging.INFO, logger="naoqi_bridge.camera"):
        stayed, recovered = asyncio.run(run())
    assert stayed and recovered
    warnings = [r.message for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].startswith("depth camera: every read has failed")
    assert any(r.message == "depth camera: reads work again" for r in caplog.records)
