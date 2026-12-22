"""The WebSocket server (specs/naoqi-websocket-server.md) on the ``fake`` backend: the
JSON protocol through ``ClientSession`` over an in-memory connection, the listener /
single-client policy through ``NaoqiWebsocketServer`` on a loopback socket, and the CLI
as a subprocess.

No robot or external network needed. Async runs via ``asyncio.run``.
"""

import asyncio
import base64
import io
import json
import logging
import signal
import socket as socket_module
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self

import numpy as np
import pytest
import websockets
from PIL import Image

from naoqi_bridge import naoqi_websocket_server
from naoqi_bridge.bridge import NaoqiBridge
from naoqi_bridge.config import (
    AudioStream,
    CameraStream,
    CameraStreams,
    DepthCameraStream,
    JointsStream,
    NaoqiBridgeConfig,
    StateSettings,
    StreamSettings,
)
from naoqi_bridge.fake_robot import (
    FAKE_CAMERA_TRANSFORMS,
    FAKE_DEPTH_CAMERA_FOV,
    FAKE_DEPTH_CAMERA_TRANSFORM,
    JOINT_NAMES,
    NAO_V5,
    POSTURE_ANGLES,
    FakeNaoqiRobot,
)
from naoqi_bridge.naoqi_websocket_server import (
    ClientSession,
    NaoqiWebsocketServer,
    NaoqiWebsocketServerConfig,
    WebsocketServerSettings,
)
from naoqi_bridge.robot import CAPABILITIES

LOOPBACK = WebsocketServerSettings(host="127.0.0.1", port=0)
# The version is part of the contract: bumping it should take a test change too.
NAOQI_STATE = {
    "protocolVersion": 3,
    "connected": True,
    "fakeRobot": True,
    "robot": {  # the fake is a NAO V5
        "model": "nao",
        "bodyType": "Nao",
        "bodyVersion": "5.0.0",
        "postures": list(NAO_V5.postures),
    },
}
TOUCH_ONLY = NaoqiWebsocketServerConfig(  # no stream switched on: touch is always on
    bridge=NaoqiBridgeConfig(),
    server=LOOPBACK,
)
# What the old connect ritual did, now the config's: awake and breathing per client.
AWAKE = NaoqiWebsocketServerConfig(
    bridge=NaoqiBridgeConfig(
        state=StateSettings(awake=True, breathing={"Body": True}),
    ),
    server=LOOPBACK,
)
ALL_STREAMS = NaoqiWebsocketServerConfig(
    bridge=NaoqiBridgeConfig(
        streams=StreamSettings(
            joints=JointsStream(enabled=True, period_s=0.02),
            audio=AudioStream(enabled=True),
        )
    ),
    server=LOOPBACK,
)


async def wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


class MemorySocket:
    """A client connection: yields ``incoming`` messages (and whatever ``push`` adds
    later), then stays open until the server has answered ``answers`` commands and
    ``until`` holds; records what the server sends."""

    def __init__(
        self,
        incoming: Sequence[dict[str, Any] | str],
        answers: int = 0,
        until: Callable[["MemorySocket"], bool] = lambda _: True,
    ) -> None:
        self.incoming = incoming
        self.answers = answers
        self.until = until
        self.sent: list[dict[str, Any]] = []
        self.closed = False
        self._later: asyncio.Queue[str] = asyncio.Queue()

    def push(self, message: dict[str, Any]) -> None:
        """Send ``message`` from the client, mid-session."""
        self._later.put_nowait(json.dumps(message))

    def of(self, message_id: str) -> list[dict[str, Any]]:
        return [m["data"] for m in self.sent if m["id"] == message_id]

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    async def close(self) -> None:
        self.closed = True

    async def _messages(self) -> AsyncIterator[str]:
        for message in self.incoming:
            yield message if isinstance(message, str) else json.dumps(message)
        async with asyncio.timeout(2.0):
            while not (
                len(self.of("CommandEnded")) >= self.answers and self.until(self)
            ):
                try:
                    yield await asyncio.wait_for(self._later.get(), 0.01)
                except TimeoutError:
                    pass

    def __aiter__(self) -> AsyncIterator[str]:
        return self._messages()


def command(uuid: str, command_id: str, **data: Any) -> dict[str, Any]:
    return {
        "id": "Command",
        "data": {"commandUuid": uuid, "commandId": command_id, "commandData": data},
    }


def fake(bridge: NaoqiBridge) -> FakeNaoqiRobot:
    robot = bridge.robot
    assert isinstance(robot, FakeNaoqiRobot)
    return robot


@asynccontextmanager
async def connected(config: NaoqiWebsocketServerConfig) -> AsyncIterator[NaoqiBridge]:
    """A bridge connected as the server connects it at launch: each session runs it."""
    bridge = NaoqiBridge(config.bridge)
    await bridge.connect()
    try:
        yield bridge
    finally:
        await bridge.disconnect()


def session(
    incoming: Sequence[dict[str, Any] | str],
    answers: int,
    config: NaoqiWebsocketServerConfig = TOUCH_ONLY,
) -> tuple[MemorySocket, list[str]]:
    """Serve one in-memory client over a connected bridge; the robot calls it made."""
    socket = MemorySocket(incoming, answers)

    async def run() -> list[str]:
        async with connected(config) as bridge:
            robot = fake(bridge)
            await ClientSession(bridge, config, socket).serve()
        return [name for name, _ in robot.commands]

    return socket, asyncio.run(run())


# --- the protocol, over an in-memory connection -------------------------------


def test_a_client_session_runs_the_bridge_and_puts_the_robot_back():
    async def run() -> tuple[MemorySocket, list[bool], list[str], FakeNaoqiRobot]:
        async with connected(AWAKE) as bridge:
            robot = fake(bridge)
            socket = MemorySocket([command("c1", "Say", text="Hi")], answers=1)
            during: list[bool] = []
            original = socket.send

            async def send(message: str) -> None:  # what the robot is at NaoqiState
                if '"NaoqiState"' in message:
                    during.extend(
                        [bridge.running, robot.awake, robot.breathing["Head"]]
                    )
                await original(message)

            socket.send = send  # type: ignore[method-assign]
            await ClientSession(bridge, AWAKE, socket).serve()
            after = [bridge.running, bridge.connected]
            return socket, during + after, [name for name, _ in robot.commands], robot

    socket, flags, robot_calls, robot = asyncio.run(run())
    assert socket.sent[0] == {"id": "NaoqiState", "data": NAOQI_STATE}  # the first
    assert flags == [True, True, True, False, True]  # running, then connected only
    assert not robot.awake and not any(robot.breathing.values())  # put back as found
    assert "fade_eyes" not in robot_calls  # no ritual: only the state block
    assert socket.closed


def test_nothing_reaches_the_client_before_naoqi_state():
    socket, _ = session([], answers=0, config=AWAKE)
    ids = [m["id"] for m in socket.sent]
    assert ids[0] == "NaoqiState" and "Log" in ids


def test_a_failed_start_is_told_to_the_client_and_the_connection_closed(
    monkeypatch: pytest.MonkeyPatch,
):
    def broken_camera(self: FakeNaoqiRobot, *args: object) -> None:
        raise RuntimeError("camera busy")

    monkeypatch.setattr(FakeNaoqiRobot, "subscribe_camera", broken_camera)
    config = NaoqiWebsocketServerConfig(
        bridge=NaoqiBridgeConfig(
            streams=StreamSettings(
                cameras=CameraStreams(top=CameraStream(enabled=True))
            )
        ),
        server=LOOPBACK,
    )

    async def run() -> tuple[MemorySocket, bool]:
        async with connected(config) as bridge:
            socket = MemorySocket([], until=lambda s: s.closed)
            await ClientSession(bridge, config, socket).serve()
            return socket, bridge.connected

    socket, still_connected = asyncio.run(run())
    assert socket.sent[0]["data"] == {
        **NAOQI_STATE,
        "connected": False,
        "robot": None,
    }
    [error] = [m for m in socket.of("Log") if m["logLevel"] == "ERROR"]
    assert error["log"].startswith("Could not start the robot session:")
    assert "camera busy" in error["log"]
    assert socket.closed
    assert still_connected  # the next client may try again


def test_commands_answer_with_their_uuid_and_result():
    socket, robot_calls = session(
        [
            command("c1", "Say", text="Hello"),
            command("c2", "Dance", danceId="macarena"),
        ],
        answers=2,
    )
    ended = {r["commandUuid"]: r for r in socket.of("CommandEnded")}
    assert (ended["c1"]["resultType"], ended["c1"]["message"]) == ("Success", "")
    assert ended["c2"]["resultType"] == "Error"
    assert ended["c2"]["message"].startswith(
        "unknown dance 'macarena' (known: caravan-palace-se, "
    )
    assert "say" in robot_calls


def test_every_command_result_carries_the_four_keys():
    socket, _ = session(
        [command("c9", "Fly"), command("c8", "Say")],  # unknown; missing `text`
        answers=2,
    )
    ended = {r["commandUuid"]: r for r in socket.of("CommandEnded")}
    assert all(
        set(r) == {"commandUuid", "resultType", "message", "data"}
        for r in ended.values()
    )
    assert ended["c9"]["resultType"] == "Error" and "Fly" in ended["c9"]["message"]
    assert ended["c8"] == {
        "commandUuid": "c8",
        "resultType": "Error",
        "message": "commandData is missing 'text'",
        "data": None,
    }


def test_command_data_is_checked_not_coerced():
    socket, robot_calls = session(
        [
            command("c1", "SetBreathingEnabled", enabled="false", chainName="Body"),
            command("c2", "Say", text=42),
            command("c3", "StartAwareness", personId=True),
            {
                "id": "Command",
                "data": {"commandUuid": "c4", "commandId": "Say", "commandData": []},
            },
        ],
        answers=4,
        config=AWAKE,
    )
    ended = {r["commandUuid"]: r["message"] for r in socket.of("CommandEnded")}
    assert ended == {
        "c1": "commandData.enabled must be a boolean, got 'false'",
        "c2": "commandData.text must be a string, got 42",
        "c3": "commandData.personId must be an integer, got True",
        "c4": "commandData must be an object, got []",
    }
    # Breathing was turned on by the state block only, never by the "false".
    assert robot_calls.count("say") == 0
    assert "start_awareness" not in robot_calls


def test_start_awareness_leaves_null_and_missing_modes_to_the_bridge(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(FakeNaoqiRobot, "CAPABILITIES", CAPABILITIES)

    async def run() -> tuple[MemorySocket, list[dict[str, Any]]]:
        async with connected(TOUCH_ONLY) as bridge:
            robot = fake(bridge)
            socket = MemorySocket(
                [command("a1", "StartAwareness", engagementMode=None)], answers=1
            )
            await ClientSession(bridge, TOUCH_ONLY, socket).serve()
            started = [
                args for name, args in robot.commands if name == "start_awareness"
            ]
            return socket, started

    socket, started = asyncio.run(run())
    [ended] = socket.of("CommandEnded")
    assert (ended["resultType"], ended["message"]) == ("Success", "")
    assert started[0] == {"engagement_mode": "Unengaged", "tracking_mode": "Head"}


def test_a_command_logs_reach_the_client_before_its_result():
    socket, _ = session([command("c1", "Say", text="Hello")], answers=1)
    ids = [m["id"] if m["id"] != "Log" else m["data"]["log"] for m in socket.sent]
    assert ids.index("command 'Say' ended: Success") < ids.index("CommandEnded")


def test_bad_messages_are_reported_and_the_session_goes_on():
    socket, robot_calls = session(
        [
            "not json",
            {"id": "Telemetry", "data": {}},
            {"id": "Command", "data": {"commandId": "Say"}},  # no uuid / data
            command("c1", "Say", text="still here"),
        ],
        answers=1,
    )
    [ended] = socket.of("CommandEnded")
    assert (ended["commandUuid"], ended["resultType"]) == ("c1", "Success")
    assert "say" in robot_calls
    errors = [m for m in socket.of("Log") if m["logLevel"] == "ERROR"]
    assert len(errors) == 3


def test_catalog_commands_use_camel_case_payloads():
    socket, _ = session([command("c3", "GetBodyActionBehaviors")], answers=1)
    [ended] = socket.of("CommandEnded")
    assert ended["resultType"] == "Success"
    assert {
        "id": "UpLArm",
        "behaviorName": "dialog_move_arms/animations/UpLArm",
    }.items() <= next(a for a in ended["data"] if a["id"] == "UpLArm").items()
    assert set(ended["data"][0]) == {
        "id",
        "behaviorName",
        "localizedName",
        "description",
    }


def test_apply_state_and_read_state_speak_camel_case():
    apply = command(
        "c1",
        "ApplyState",
        awake=True,
        breathing={"Arms": True},
        abilities={"backgroundMovement": True, "blinking": None},
        awareness={"enabled": False, "engagementMode": "SemiEngaged"},
        leds={"eyes": "red"},
        volume=30,
    )
    socket = MemorySocket([apply], answers=2)

    async def run() -> None:
        async with connected(TOUCH_ONLY) as bridge:
            serving = asyncio.ensure_future(
                ClientSession(bridge, TOUCH_ONLY, socket).serve()
            )
            await wait_until(lambda: len(socket.of("CommandEnded")) == 1)
            socket.push(command("c2", "ReadState"))  # once the change is done
            await serving

    asyncio.run(run())
    applied, read = socket.of("CommandEnded")
    assert (applied["commandUuid"], applied["resultType"]) == ("c1", "Success")
    assert read["resultType"] == "Success"
    assert read["data"] == {
        "autonomousLife": "disabled",
        "awake": True,
        "posture": "Crouch",  # woken where it rested, as NAOqi 2.1 names it
        "postureFamily": "Standing",
        "breathing": {"Head": False, "LArm": True, "RArm": True, "Legs": False},
        "awareness": {
            "running": False,
            "engagementMode": "SemiEngaged",
            "trackingMode": "Head",
        },
        "abilities": {
            "blinking": False,
            "backgroundMovement": True,
            "listeningMovement": False,
            "speakingMovement": False,
        },
        "leds": {"eyes": "red"},
        "language": "English",
        "volume": 30,
    }


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (
            {"abilities": {"blinkng": True}},
            (
                "unknown key 'commandData.abilities.blinkng'; expected one of: "
                "blinking, backgroundMovement, listeningMovement, speakingMovement"
            ),
        ),
        ({"restoreAtStop": False}, "unknown key 'commandData.restoreAtStop'"),
        # The bridge disables Autonomous Life for the session: not a client's to set.
        (
            {"autonomousLife": "solitary"},
            "unknown key 'commandData.autonomousLife'",
        ),
        ({"volume": 101}, "commandData.volume must be an integer from 0 to 100"),
        ({"awake": "yes"}, "commandData.awake must be a boolean, got 'yes'"),
        (
            {"awareness": {"trackingMode": "Eyes"}},
            "commandData.awareness.trackingMode must be one of",
        ),
        ({"breathing": {"Tail": True}}, "commandData.breathing.Tail must be one of"),
        (
            {"posture": "Stand", "awake": False},
            "commandData.posture needs the motors on",
        ),
    ],
)
def test_apply_state_checks_its_fields_as_the_config_does(
    data: dict[str, Any], message: str
):
    socket, robot_calls = session([command("c1", "ApplyState", **data)], answers=1)
    [ended] = socket.of("CommandEnded")
    assert ended["resultType"] == "Error"
    assert ended["message"].startswith(message), ended["message"]
    assert not {"wake_up", "set_volume", "set_ability"} & set(robot_calls)


def test_apply_state_reports_the_bridge_s_refusal():
    # A posture with the motors off: the bridge's MotorsOffError, nothing sent.
    socket, robot_calls = session(
        [command("c1", "ApplyState", posture="Stand")], answers=1
    )
    [ended] = socket.of("CommandEnded")
    assert ended["resultType"] == "Error"
    assert ended["message"] == "apply_state: the motors are off; call wake_up() first"
    assert "go_to_posture" not in robot_calls


def test_a_stop_command_ends_a_running_dance():
    async def run() -> MemorySocket:
        async with connected(AWAKE) as bridge:
            robot = fake(bridge)
            robot.behavior_duration_s = 5.0
            socket = MemorySocket(
                [command("d1", "Dance", danceId="eagle-dance")],
                answers=2,
            )
            serving = asyncio.create_task(ClientSession(bridge, AWAKE, socket).serve())
            await wait_until(lambda: "eagle-dance" in robot.running_behaviors)
            socket.push(command("d2", "StopDance", danceId="eagle-dance"))
            async with asyncio.timeout(2.0):
                await serving
        return socket

    socket = asyncio.run(run())
    results = {r["commandUuid"]: r["resultType"] for r in socket.of("CommandEnded")}
    assert results == {"d1": "Success", "d2": "Success"}


def test_touch_events_are_streamed_only_during_the_session():
    async def run() -> tuple[MemorySocket, int]:
        async with connected(TOUCH_ONLY) as bridge:
            robot = fake(bridge)
            socket = MemorySocket([], until=lambda s: bool(s.of("Touch")))
            serving = asyncio.create_task(
                ClientSession(bridge, TOUCH_ONLY, socket).serve()
            )
            await wait_until(lambda: bool(socket.of("NaoqiState")))
            robot.touch("MiddleTactilTouched", 1.0)
            async with asyncio.timeout(2.0):
                await serving
            robot.touch("MiddleTactilTouched", 0.0)  # the client is gone
            await asyncio.sleep(0.05)
        return socket, len(socket.of("Touch"))

    socket, touches = asyncio.run(run())
    assert socket.of("Touch") == [{"part": "MiddleTactilTouched", "touched": True}]
    assert touches == 1


def test_a_session_closed_while_opening_streams_nothing(
    monkeypatch: pytest.MonkeyPatch,
):
    wake_up = FakeNaoqiRobot.wake_up

    def slow_wake_up(self: FakeNaoqiRobot) -> None:
        time.sleep(0.3)  # start() is still applying the state when the session closes
        wake_up(self)

    async def run() -> tuple[MemorySocket, bool, bool]:
        monkeypatch.setattr(FakeNaoqiRobot, "wake_up", slow_wake_up)
        async with connected(AWAKE) as bridge:
            socket = MemorySocket([], until=lambda s: s.closed)
            session = ClientSession(bridge, AWAKE, socket)
            serving = asyncio.create_task(session.serve())
            await asyncio.sleep(0.1)
            await session.close()  # waits for start(), then stops the bridge
            running, awake = bridge.running, fake(bridge).awake
            async with asyncio.timeout(2.0):
                await serving
            fake(bridge).touch("MiddleTactilTouched", 1.0)  # after the session
            await asyncio.sleep(0.05)
        return socket, running, awake

    socket, running, awake = asyncio.run(run())
    assert socket.closed
    assert socket.sent == []  # not even NaoqiState
    assert (running, awake) == (False, False)  # the robot put back


def test_a_session_closed_before_it_began_never_starts_the_bridge():
    async def run() -> tuple[MemorySocket, list[str]]:
        async with connected(AWAKE) as bridge:
            robot = fake(bridge)
            robot.commands.clear()
            socket = MemorySocket([])
            session = ClientSession(bridge, AWAKE, socket)
            await session.close()
            await session.serve()
            return socket, [name for name, _ in robot.commands]

    socket, robot_calls = asyncio.run(run())
    assert socket.closed and socket.sent == []
    assert "wake_up" not in robot_calls


def test_a_dance_in_flight_is_stopped_when_its_client_leaves():
    async def run() -> tuple[list[str], list[str], float]:
        async with connected(AWAKE) as bridge:
            robot = fake(bridge)
            robot.behavior_duration_s = 30.0
            socket = MemorySocket(
                [command("d1", "Dance", danceId="eagle-dance")],
                until=lambda s: s.closed,
            )
            session = ClientSession(bridge, AWAKE, socket)
            serving = asyncio.create_task(session.serve())
            await wait_until(lambda: "eagle-dance" in robot.running_behaviors)
            began = time.monotonic()
            await session.close()
            took = time.monotonic() - began
            await serving
            return robot.running_behaviors, [n for n, _ in robot.commands], took

    playing, robot_calls, took = asyncio.run(run())
    assert playing == []
    assert "stop_behavior" in robot_calls
    assert robot_calls.index("stop_behavior") < len(robot_calls) - robot_calls[
        ::-1
    ].index("rest")  # stopped before the robot was put to rest
    assert took < 5.0


def test_a_command_sent_during_a_close_is_not_run(monkeypatch: pytest.MonkeyPatch):
    rest = FakeNaoqiRobot.rest

    def slow_rest(self: FakeNaoqiRobot) -> None:
        time.sleep(0.3)  # the close is putting the robot back
        rest(self)

    async def run() -> list[str]:
        monkeypatch.setattr(FakeNaoqiRobot, "rest", slow_rest)
        async with connected(AWAKE) as bridge:
            robot = fake(bridge)
            socket = MemorySocket([], until=lambda s: s.closed)
            session = ClientSession(bridge, AWAKE, socket)
            serving = asyncio.create_task(session.serve())
            await wait_until(lambda: bool(socket.of("NaoqiState")))
            closing = asyncio.create_task(session.close())
            await asyncio.sleep(0.1)
            socket.push(command("late", "Say", text="too late"))
            await closing
            await serving
            return [name for name, _ in robot.commands]

    assert "say" not in asyncio.run(run())


def test_a_stream_that_fails_is_reported_and_the_session_goes_on(
    monkeypatch: pytest.MonkeyPatch,
):
    def broken_encode(frame: object) -> bytes:
        raise ValueError("bad frame")

    monkeypatch.setattr(naoqi_websocket_server, "encode_jpeg", broken_encode)
    config = NaoqiWebsocketServerConfig(
        bridge=NaoqiBridgeConfig(
            streams=StreamSettings(
                cameras=CameraStreams(top=CameraStream(enabled=True, fps=30))
            )
        ),
        server=LOOPBACK,
    )
    report = {
        "log": "The top camera stream stopped: ValueError('bad frame')",
        "logLevel": "ERROR",
    }
    # Open until the report and the answer to a command sent after it have come.
    socket = MemorySocket([], answers=1, until=lambda s: report in s.of("Log"))

    async def run() -> None:
        async with connected(config) as bridge:
            serving = asyncio.create_task(ClientSession(bridge, config, socket).serve())
            await wait_until(lambda: report in socket.of("Log"))
            socket.push(command("c1", "Say", text="still here"))
            await serving

    asyncio.run(run())
    assert socket.of("Frame") == []
    [ended] = socket.of("CommandEnded")
    assert ended["resultType"] == "Success"


def test_joints_and_audio_stream_to_the_client_during_its_session():
    async def run() -> tuple[MemorySocket, int]:
        async with connected(ALL_STREAMS) as bridge:
            fake(bridge).audio_chunk_s = 0.01
            socket = MemorySocket(
                [],
                until=lambda s: len(s.of("Joints")) >= 2 and len(s.of("Audio")) >= 3,
            )
            await ClientSession(bridge, ALL_STREAMS, socket).serve()
            sent_at_close = len(socket.sent)
            await asyncio.sleep(
                0.1
            )  # the client is gone: its streams must have stopped
            late = len(socket.sent) - sent_at_close
        return socket, late

    socket, late = asyncio.run(run())
    assert late == 0
    assert socket.of("Joints")[0] == {
        "jointsNames": list(JOINT_NAMES),
        "jointsAngles": list(POSTURE_ANGLES["Crouch"]),
    }
    audio = socket.of("Audio")[-1]
    assert (audio["rate"], audio["channels"]) == (16000, 1)
    assert len(base64.b64decode(audio["data"])) == 2 * audio["nbSamplesPerChannel"]


def test_disabled_streams_send_nothing():
    socket, _ = session([command("c1", "WakeUp")], answers=1)
    assert socket.of("Joints") == [] and socket.of("Audio") == []
    assert socket.of("Frame") == [] and socket.of("DepthFrame") == []


def test_frames_of_the_enabled_camera_stream_as_jpeg_during_the_session():
    config = NaoqiWebsocketServerConfig(
        bridge=NaoqiBridgeConfig(
            streams=StreamSettings(
                cameras=CameraStreams(
                    top=CameraStream(enabled=True, resolution="qvga", fps=30)
                )
            )
        ),
        server=LOOPBACK,
    )

    async def run() -> tuple[MemorySocket, int, int]:
        async with connected(config) as bridge:
            socket = MemorySocket([], until=lambda s: len(s.of("Frame")) >= 3)
            await ClientSession(bridge, config, socket).serve()
            sent_at_close = len(socket.sent)
            await asyncio.sleep(0.1)  # the client is gone: its frames must stop
            late = len(socket.sent) - sent_at_close
            published = bridge.cameras["top"].published_count
        return socket, late, published

    socket, late, published = asyncio.run(run())
    assert late == 0
    frames = socket.of("Frame")
    assert {f["camera"] for f in frames} == {"top"}  # the bottom camera is off
    ids = [f["frameId"] for f in frames]
    assert ids == sorted(set(ids)) and ids[-1] <= published  # each frame once
    frame = frames[-1]
    assert (frame["width"], frame["height"], frame["format"]) == (320, 240, "jpeg")
    image = Image.open(io.BytesIO(base64.b64decode(frame["data"])))
    assert (image.format, image.size) == ("JPEG", (320, 240))
    # The fake's blue ramp survives the BGR -> JPEG trip: blue on the right edge.
    red, _, blue = image.convert("RGB").getpixel((315, 120))  # type: ignore[misc]
    assert blue > 200 and red < 50
    assert frame["cameraTransform"] == list(FAKE_CAMERA_TRANSFORMS["top"])
    assert len(frame["fov"]) == 2


def test_depth_frames_stream_as_raw_millimetres_during_the_session(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(FakeNaoqiRobot, "CAPABILITIES", CAPABILITIES)
    config = NaoqiWebsocketServerConfig(
        bridge=NaoqiBridgeConfig(
            streams=StreamSettings(
                depth_camera=DepthCameraStream(enabled=True, resolution="qqvga", fps=30)
            )
        ),
        server=LOOPBACK,
    )

    async def run() -> MemorySocket:
        async with connected(config) as bridge:
            socket = MemorySocket([], until=lambda s: len(s.of("DepthFrame")) >= 3)
            await ClientSession(bridge, config, socket).serve()
        return socket

    socket = asyncio.run(run())
    assert socket.of("Frame") == []  # no colour camera is on
    frames = socket.of("DepthFrame")
    ids = [f["frameId"] for f in frames]
    assert ids == sorted(set(ids))  # each frame once
    frame = frames[-1]
    assert (frame["width"], frame["height"]) == (160, 120)
    assert (frame["format"], frame["unit"]) == ("uint16le", "mm")
    depth = np.frombuffer(base64.b64decode(frame["data"]), "<u2").reshape(120, 160)
    assert not depth[0].any()  # the fake's row without a reading
    assert int(depth[1, -1]) - int(depth[1, 0]) == 4000  # its 1 m to 5 m ramp
    assert frame["cameraTransform"] == list(FAKE_DEPTH_CAMERA_TRANSFORM)
    assert frame["fov"] == list(FAKE_DEPTH_CAMERA_FOV)


# --- the server: listener and single-client policy ----------------------------


def test_a_second_client_replaces_the_first_one_cleanly(
    caplog: pytest.LogCaptureFixture,
):
    async def run() -> tuple[MemorySocket, MemorySocket, list[str]]:
        server = NaoqiWebsocketServer(AWAKE)
        assert await server.start_connection()
        robot = fake(server.naoqi_bridge)
        first = MemorySocket([], until=lambda s: s.closed)
        first_serving = asyncio.create_task(server.attach(first))
        await wait_until(lambda: bool(first.of("NaoqiState")))
        robot.commands.clear()
        second = MemorySocket([])
        await server.attach(second)
        async with asyncio.timeout(2.0):
            await first_serving
        await server.stop_connection()
        return first, second, [name for name, _ in robot.commands]

    first, second, robot_calls = asyncio.run(run())
    assert first.closed and second.closed
    # The first client's robot is put back (rest) before the second's start (wake_up).
    assert robot_calls.index("rest") < robot_calls.index("wake_up")
    assert robot_calls.count("rest") == 2
    assert second.of("NaoqiState") == [NAOQI_STATE]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def slow_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    """A close that takes a while to put the robot back."""
    rest = FakeNaoqiRobot.rest

    def slow(self: FakeNaoqiRobot) -> None:
        time.sleep(0.3)
        rest(self)

    monkeypatch.setattr(FakeNaoqiRobot, "rest", slow)


async def first_client_leaving(server: NaoqiWebsocketServer) -> asyncio.Task[None]:
    """A first client, served, then leaving: its close has begun on return."""
    leave = asyncio.Event()
    first = MemorySocket([], until=lambda s: leave.is_set())
    serving = asyncio.create_task(server.attach(first))
    await wait_until(lambda: bool(first.of("NaoqiState")))
    leave.set()
    await asyncio.sleep(0.05)
    return serving


def test_a_client_arriving_during_a_close_finds_the_robot_readied_and_kept(
    monkeypatch: pytest.MonkeyPatch,
):
    slow_rest(monkeypatch)

    async def run() -> tuple[bool, bool, list[str]]:
        server = NaoqiWebsocketServer(AWAKE)
        assert await server.start_connection()
        robot = fake(server.naoqi_bridge)
        first_serving = await first_client_leaving(server)
        robot.commands.clear()
        second = MemorySocket([], until=lambda s: s.closed)
        serving = asyncio.create_task(server.attach(second))
        await wait_until(lambda: bool(second.of("NaoqiState")), timeout=5.0)
        await asyncio.sleep(0.5)  # longer than a rest: nothing of the close left
        awake, live = robot.awake, not second.closed
        calls = [name for name, _ in robot.commands]
        await server.stop_connection()
        await asyncio.gather(first_serving, serving)
        return awake, live, calls

    awake, live, calls = asyncio.run(run())
    assert (awake, live) == (True, True)
    assert calls.index("rest") < calls.index("wake_up")  # put back, then readied


def test_two_clients_arriving_during_a_close_are_served_one_after_the_other(
    monkeypatch: pytest.MonkeyPatch,
):
    slow_rest(monkeypatch)

    async def run() -> tuple[bool, bool, MemorySocket]:
        server = NaoqiWebsocketServer(AWAKE)
        assert await server.start_connection()
        first_serving = await first_client_leaving(server)
        second = MemorySocket([], until=lambda s: s.closed)
        third = MemorySocket([], until=lambda s: s.closed)
        serving = [
            asyncio.create_task(server.attach(second)),
            asyncio.create_task(server.attach(third)),
        ]
        await wait_until(lambda: bool(third.of("NaoqiState")), timeout=5.0)
        served = server.session
        second_closed, third_live = (
            second.closed,
            served is not None and not served.closed,
        )
        await server.stop_connection()
        await asyncio.gather(first_serving, *serving)
        return second_closed, third_live, third

    second_closed, third_live, third = asyncio.run(run())
    assert (second_closed, third_live) == (True, True)
    assert third.of("NaoqiState") == [NAOQI_STATE]


def test_the_listener_serves_a_real_websocket_client_on_the_configured_host():
    async def run() -> tuple[tuple[str, int] | None, dict[str, Any], dict[str, Any]]:
        server = NaoqiWebsocketServer(TOUCH_ONLY)
        assert await server.start_connection()
        address = server.address
        assert address is not None
        host, port = address
        async with websockets.connect(f"ws://{host}:{port}") as client:

            async def receive(message_id: str) -> dict[str, Any]:
                async with asyncio.timeout(2.0):
                    while True:  # Log lines are interleaved with everything else
                        message = json.loads(await client.recv())
                        if message["id"] == message_id:
                            return message["data"]

            state = await receive("NaoqiState")
            await client.send(json.dumps(command("c1", "Say", text="over the wire")))
            ended = await receive("CommandEnded")
        await wait_until(lambda: server.session is None)
        await server.stop_connection()
        return address, state, ended

    address, state, ended = asyncio.run(run())
    assert address is not None and address[0] == "127.0.0.1" and address[1] > 0
    assert state == NAOQI_STATE
    assert (ended["commandUuid"], ended["resultType"]) == ("c1", "Success")


def test_stopping_the_server_ends_the_client_and_the_bridge():
    async def run() -> tuple[bool, bool, bool]:
        server = NaoqiWebsocketServer(TOUCH_ONLY)
        assert await server.start_connection()
        socket = MemorySocket([], until=lambda s: s.closed)
        serving = asyncio.create_task(server.attach(socket))
        await wait_until(lambda: server.session is not None)
        await server.stop_connection()
        async with asyncio.timeout(2.0):
            await serving
        return socket.closed, server.address is None, server.naoqi_bridge.connected

    assert asyncio.run(run()) == (True, True, False)


def test_the_bridge_is_connected_between_clients_and_streams_nothing():
    async def run() -> tuple[list[object], list[object], list[str]]:
        server = NaoqiWebsocketServer(ALL_STREAMS)
        assert await server.start_connection()
        bridge = server.naoqi_bridge
        idle = [bridge.connected, bridge.running, bridge.joints.value]
        socket = MemorySocket([], until=lambda s: bool(s.of("Joints")))
        await server.attach(socket)
        after = [bridge.connected, bridge.running, bridge.joints.value]
        await server.stop_connection()
        return idle, after, [m["id"] for m in socket.sent]

    idle, after, ids = asyncio.run(run())
    assert idle == [True, False, None]  # connected, not running, no joints
    assert after == [True, False, None]  # the same once the client has left
    assert "Joints" in ids  # streamed while the client was there


def test_an_unreachable_robot_is_reported_not_raised():
    config = NaoqiWebsocketServerConfig(
        bridge=NaoqiBridgeConfig.from_dict(
            {
                "backend": "real",
                "robot": {"ip": "127.0.0.1", "port": 1},
            }
        ),
        server=LOOPBACK,
    )
    pytest.importorskip("qi")
    server = NaoqiWebsocketServer(config)
    assert asyncio.run(server.start_connection()) is False
    assert server.address is None


class _NoRouteSocket:
    """A UDP socket whose ``connect`` fails, as with no network."""

    def __init__(self, *args: object) -> None:
        pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def connect(self, address: object) -> None:
        raise OSError(51, "Network is unreachable")


def test_with_no_route_out_an_empty_host_listens_on_loopback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    # Only the server module's view of ``socket`` is offline; websockets binds as usual.
    offline = SimpleNamespace(
        socket=_NoRouteSocket,
        AF_INET=socket_module.AF_INET,
        SOCK_DGRAM=socket_module.SOCK_DGRAM,
    )
    monkeypatch.setattr(naoqi_websocket_server, "socket", offline)

    async def run() -> tuple[str, int] | None:
        server = NaoqiWebsocketServer(
            NaoqiWebsocketServerConfig(server=WebsocketServerSettings(port=0))
        )
        assert await server.start_connection()
        address = server.address
        await server.stop_connection()
        return address

    with caplog.at_level(logging.WARNING, logger="naoqi_bridge.naoqi_websocket_server"):
        address = asyncio.run(run())
    assert address is not None and address[0] == "127.0.0.1"
    assert any("listening on 127.0.0.1 only" in m for m in caplog.messages)


def test_a_port_already_in_use_fails_the_start_and_stops_the_bridge(
    caplog: pytest.LogCaptureFixture,
):
    with socket_module.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        server = NaoqiWebsocketServer(
            NaoqiWebsocketServerConfig(
                server=WebsocketServerSettings(host="127.0.0.1", port=port)
            )
        )
        with caplog.at_level(
            logging.ERROR, logger="naoqi_bridge.naoqi_websocket_server"
        ):
            started = asyncio.run(server.start_connection())
    assert started is False
    assert server.address is None
    assert not server.naoqi_bridge.connected
    assert any(f"Could not listen on 127.0.0.1:{port}" in m for m in caplog.messages)


# --- the CLI, as a subprocess ------------------------------------------------


@pytest.fixture
def cli_config(tmp_path: Path) -> Path:
    path = tmp_path / "server.json"
    path.write_text(json.dumps({"server": {"host": "127.0.0.1", "port": 0}}))
    return path


class Cli:
    """``naoqi-websocket-server`` on the fake, its log lines read as they come."""

    def __init__(self, config: Path, stdin: int) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-m", "naoqi_bridge.naoqi_websocket_server"]
            + ["--config", str(config)],
            stdin=stdin,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.lines: list[str] = []
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        assert self.process.stderr is not None
        for line in self.process.stderr:
            self.lines.append(line)

    def wait_for(self, text: str, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while not any(text in line for line in self.lines):
            assert self.process.poll() is None, "".join(self.lines)
            assert time.monotonic() < deadline, "".join(self.lines)
            time.sleep(0.05)

    def wait_for_exit_lines(self) -> None:
        """Every line the process wrote, once it has exited."""
        self._reader.join(timeout=5)

    def end(self, signum: int) -> int:
        """Send ``signum`` and wait for the exit; the server's output if it fails."""
        self.process.send_signal(signum)
        code = self.process.wait(timeout=15)
        self._reader.join(timeout=5)
        assert code == 0, f"exit {code}:\n" + "".join(self.lines)
        return code


@pytest.fixture
def cli(cli_config: Path) -> Iterator[Callable[[int], Cli]]:
    started: list[Cli] = []

    def start(stdin: int) -> Cli:
        started.append(Cli(cli_config, stdin))
        return started[-1]

    yield start
    for one in started:
        if one.process.poll() is None:
            one.process.kill()
            one.process.wait()


posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


@posix_only
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_the_cli_stops_the_server_cleanly_on_a_signal(
    cli: Callable[[int], Cli], signum: int
):
    server = cli(subprocess.PIPE)  # a terminal that never sends Enter
    server.wait_for("WebSocket server listening on")
    assert server.end(signum) == 0
    assert any("Stopping the WebSocket server" in line for line in server.lines)
    assert not any("Traceback" in line for line in server.lines)


@posix_only
def test_the_cli_without_stdin_runs_until_a_signal(cli: Callable[[int], Cli]):
    server = cli(subprocess.DEVNULL)  # a service: stdin closed at once
    server.wait_for("No terminal on stdin")
    time.sleep(0.3)
    assert server.process.poll() is None  # still serving, not dead of an EOFError
    assert server.end(signal.SIGTERM) == 0
    assert any("Stopping the WebSocket server" in line for line in server.lines)


def test_the_cli_stops_the_server_cleanly_on_enter(cli: Callable[[int], Cli]):
    server = cli(subprocess.PIPE)
    server.wait_for("WebSocket server listening on")
    stdin = server.process.stdin
    assert stdin is not None
    stdin.write("\n")
    stdin.flush()
    assert server.process.wait(timeout=15) == 0, "".join(server.lines)
    server.wait_for_exit_lines()
    assert any("Stopping the WebSocket server" in line for line in server.lines)
