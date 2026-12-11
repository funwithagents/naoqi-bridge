"""Naoqi WebSocket server: a single-client JSON protocol over ``NaoqiBridge``.

Specified by [specs/naoqi-websocket-server.md](../../specs/naoqi-websocket-server.md).
Two objects: ``ClientSession`` is the protocol over one connection-like object
(commands in, results and the robot's touch / joints / audio / camera frame / log
events out), and
``NaoqiWebsocketServer`` owns the bridge and the listener, serving one session at a
time, built from a ``NaoqiWebsocketServerConfig``.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import logging
import socket
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol, Self

import websockets
from websockets.asyncio.server import Server, ServerConnection

from .bridge import BehaviorInfos, NaoqiBridge, TouchEvent
from .camera import CameraFrame
from .config import (
    ConfigError,
    JsonConfig,
    NaoqiBridgeConfig,
    as_int,
    as_str,
    parse_block,
)
from .errors import BridgeError, ViewerError
from .robot import CAMERAS, Camera, RobotConnectionError

__all__ = [
    "PROTOCOL_VERSION",
    "ClientSession",
    "Connection",
    "NaoqiWebsocketServer",
    "NaoqiWebsocketServerConfig",
    "WebsocketServerSettings",
]

logger = logging.getLogger(__name__)

# Sent on NaoqiState; bumped on incompatible protocol changes only (specs/
# naoqi-websocket-server.md "Protocol version").
PROTOCOL_VERSION = 3

# The quality the frames are JPEG-encoded at (specs/camera.md "Consumers").
JPEG_QUALITY = 80

# A command's ``commandData`` object.
type CommandData = dict[str, Any]
# A verb: runs the command, raising why it failed. A query: answers with a payload.
type Verb = Callable[[CommandData], Awaitable[None]]
type Query = Callable[[], Any]


@dataclass(frozen=True)
class WebsocketServerSettings(JsonConfig):
    """The WebSocket server's own settings: the ``server`` block.

    ``host`` is the address to bind; empty means the machine's LAN IP, found at
    start. ``port`` 0 lets the OS pick a free port.
    """

    host: str = ""
    port: int = 8002

    def __post_init__(self) -> None:
        if not 0 <= self.port < 65536:
            raise ConfigError(
                f"must be between 0 and 65535, got {self.port}", key="port"
            )

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(cls, data, path, host=as_str, port=as_int)


@dataclass(frozen=True)
class NaoqiWebsocketServerConfig(JsonConfig):
    """``{"bridge": NaoqiBridgeConfig, "server": WebsocketServerSettings}``; both optional."""

    bridge: NaoqiBridgeConfig = field(default_factory=NaoqiBridgeConfig)
    server: WebsocketServerSettings = field(default_factory=WebsocketServerSettings)

    @classmethod
    def parse(cls, data: Any, path: str) -> Self:
        return parse_block(
            cls,
            data,
            path,
            bridge=NaoqiBridgeConfig.parse,
            server=WebsocketServerSettings.parse,
        )


class Connection(Protocol):
    """What a session needs from a client connection: incoming text messages,
    ``send`` and ``close``. A ``websockets`` connection is one; so is an in-memory
    stand-in in a test."""

    def __aiter__(self) -> AsyncIterator[str | bytes]: ...
    async def send(self, message: str) -> None: ...
    async def close(self) -> None: ...


def encode_jpeg(frame: CameraFrame) -> bytes:
    """``frame`` as a JPEG. Blocking: run it off the event loop."""
    from PIL import Image  # here: a bridge without cameras never imports Pillow

    image = Image.frombuffer(
        "RGB", (frame.width, frame.height), frame.data, "raw", "BGR", 0, 1
    )
    out = io.BytesIO()
    image.save(out, "JPEG", quality=JPEG_QUALITY)
    return out.getvalue()


def _behavior_payload(behavior: BehaviorInfos) -> dict[str, Any]:
    """A ``BehaviorInfos`` as the protocol's camelCase object."""
    return {
        "id": behavior.id,
        "behaviorName": behavior.behavior_name,
        "localizedName": asdict(behavior.localized_name),
        "description": behavior.description,
    }


class ClientSession:
    """The protocol over one connection, for as long as it lasts.

    ``serve()`` readies the robot, sends ``NaoqiState``, starts the streams the bridge
    config enables, then reads commands until the connection ends; ``close()`` ends
    the session from the server's side (a newer client, shutdown). Every command runs
    as its own task, so a long one (``Dance``) doesn't block its stop command.
    """

    def __init__(
        self,
        bridge: NaoqiBridge,
        config: NaoqiWebsocketServerConfig,
        connection: Connection,
    ) -> None:
        self._bridge = bridge
        self._config = config
        self._connection = connection
        self._closing = False
        self._touch_subscribed = False
        self._closed = False
        # Strong references so running tasks aren't garbage-collected mid-flight.
        self._tasks: set[asyncio.Task[None]] = set()
        self._stream_tasks: set[asyncio.Task[None]] = set()

        b = bridge
        self._verbs: dict[str, Verb] = {
            "GenericNao": self._generic,
            "SetTTSLanguage": lambda d: b.set_tts_language(str(d["language"])),
            "Say": lambda d: b.say(str(d["text"])),
            "StopSay": lambda d: b.stop_say(),
            "WakeUp": lambda d: b.wake_up(),
            "Rest": lambda d: b.rest(),
            "StandUp": lambda d: b.stand_up(),
            "SitDown": lambda d: b.sit_down(),
            "ChangeEyesColor": lambda d: b.change_eyes_color(str(d["color"])),
            "Dance": lambda d: b.dance(str(d["danceId"])),
            "StopDance": lambda d: b.stop_dance(str(d["danceId"])),
            "ExpressiveReaction": lambda d: b.expressive_reaction(
                str(d["reactionType"])
            ),
            "StopExpressiveReaction": lambda d: b.stop_expressive_reaction(
                str(d["reactionType"])
            ),
            "BodyAction": lambda d: b.body_action(str(d["bodyActionId"])),
            "StopBodyAction": lambda d: b.stop_body_action(str(d["bodyActionId"])),
            "RunApp": lambda d: b.run_app(str(d["appId"])),
            "StopApp": lambda d: b.stop_app(str(d["appId"])),
            "StartAwareness": lambda d: b.start_awareness(
                engagement_mode=str(d.get("engagementMode", "Unengaged")),  # type: ignore[arg-type]
                tracking_mode=str(d.get("trackingMode", "Head")),  # type: ignore[arg-type]
                person_id=None if d.get("personId") is None else int(d["personId"]),
            ),
            "StopAwareness": lambda d: b.stop_awareness(),
            "SetBreathingEnabled": lambda d: b.set_breathing_enabled(
                bool(d["enabled"]), str(d["chainName"])
            ),
            "RunBehavior": lambda d: b.run_behavior(str(d["name"])),
            "StopBehavior": lambda d: b.stop_behavior(str(d["name"])),
        }
        self._queries: dict[str, Query] = {
            "GetDanceBehaviors": lambda: [
                _behavior_payload(x) for x in b.get_dance_behaviors()
            ],
            "GetExpressiveReactionTypes": b.get_expressive_reaction_types,
            "GetBodyActionBehaviors": lambda: [
                _behavior_payload(x) for x in b.get_body_action_behaviors()
            ],
            "GetAppBehaviors": lambda: [
                _behavior_payload(x) for x in b.get_app_behaviors()
            ],
        }

    @property
    def closed(self) -> bool:
        return self._closed

    # --- lifecycle ---

    async def serve(self) -> None:
        """Run the session until the connection ends (or ``close()`` is called)."""
        await self._open()
        try:
            async for raw in self._connection:
                await self._receive(raw)
        except websockets.ConnectionClosed:
            pass
        finally:
            await self.close()

    async def close(self) -> None:
        """End the session: stop its streams, reset the robot, close the connection.
        A no-op once done, so the server and ``serve()`` can both call it."""
        if self._closing:
            return
        self._closing = True
        await self._stop_streams()
        if self._touch_subscribed:
            self._bridge.on_touch.unsubscribe(self._on_touch)
            self._touch_subscribed = False
        self._log(logging.INFO, "Reset Nao state after disconnection")
        await self._ritual_step(self._bridge.change_eyes_color("white"))
        await self._ritual_step(self._bridge.set_breathing_enabled(False, "Body"))
        await self._ritual_step(self._bridge.rest())
        await self._connection.close()
        self._closed = True

    def _robot(self) -> dict[str, Any] | None:
        """Which robot this is, for ``NaoqiState`` (specs/naoqi-websocket-server.md)."""
        if not self._bridge.running:
            return None
        info = self._bridge.robot_info
        return {
            "model": info.model,
            "bodyType": info.body_type,
            "bodyVersion": info.body_version,
            "postures": list(info.postures),
        }

    async def _open(self) -> None:
        self._log(logging.INFO, "Init Nao state after connection")
        await self._ritual_step(self._bridge.change_eyes_color("cyan"))
        await self._ritual_step(self._bridge.wake_up())
        await self._ritual_step(self._bridge.set_breathing_enabled(True, "Body"))
        await self._send(
            "NaoqiState",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "connected": self._bridge.running,
                "fakeRobot": self._bridge.backend == "fake",
                "robot": self._robot(),
            },
        )
        if self._closing:  # closed while opening: nothing left to stream to
            return
        streams = self._config.bridge.streams
        self._bridge.on_touch.subscribe(self._on_touch)  # always on, as on the bridge
        self._touch_subscribed = True
        if streams.joints.enabled:
            self._spawn(self._stream_joints(), self._stream_tasks)
        if streams.audio.enabled:
            self._spawn(self._stream_audio(), self._stream_tasks)
        for camera in CAMERAS:
            if getattr(streams.cameras, camera).enabled:
                self._spawn(self._stream_frames(camera), self._stream_tasks)
        if streams.depth_camera.enabled:
            self._spawn(self._stream_depth_frames(), self._stream_tasks)

    async def _ritual_step(self, step: Awaitable[None]) -> None:
        """One step of the connect / disconnect ritual: a failure is a warning, and
        the ritual goes on."""
        try:
            await step
        except BridgeError as e:
            self._log(logging.WARNING, f"Session ritual step skipped: {e}")

    def _spawn(
        self, coro: Coroutine[Any, Any, None], tasks: set[asyncio.Task[None]]
    ) -> None:
        task = asyncio.create_task(coro)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def _stop_streams(self) -> None:
        tasks = list(self._stream_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # --- outgoing ---

    async def _send(self, message_id: str, data: Any) -> None:
        if self._closing:
            return
        try:
            await self._connection.send(json.dumps({"id": message_id, "data": data}))
        except websockets.ConnectionClosed:
            pass
        except Exception:
            logger.exception("failed to send a %s message", message_id)

    def _log(self, level: int, message: str) -> None:
        """Log, and mirror the line to the client as a ``Log`` message."""
        logger.log(level, message)
        if not self._closing:
            self._spawn(
                self._send(
                    "Log", {"log": message, "logLevel": logging.getLevelName(level)}
                ),
                self._tasks,
            )

    # --- streams ---

    def _on_touch(self, event: TouchEvent) -> None:
        """``bridge.on_touch`` handler, on the event loop: forward as a Touch message."""
        self._log(
            logging.INFO,
            f"Touch detected with key = {event.part}, touched = {event.touched}",
        )
        self._spawn(
            self._send("Touch", {"part": event.part, "touched": event.touched}),
            self._tasks,
        )

    async def _stream_joints(self) -> None:
        async for state in self._bridge.joints.changes():
            if state is None:
                continue
            await self._send(
                "Joints",
                {"jointsNames": list(state.names), "jointsAngles": list(state.angles)},
            )

    async def _stream_audio(self) -> None:
        mic = self._bridge.mic
        async for chunk in self._bridge.audio_input():
            await self._send(
                "Audio",
                {
                    "rate": mic.sample_rate,
                    "channels": mic.channels,
                    "nbSamplesPerChannel": len(chunk) // (2 * mic.channels),
                    "data": base64.b64encode(chunk).decode("ascii"),
                },
            )

    async def _stream_frames(self, camera: Camera) -> None:
        # Latest-wins: a slow encode or connection skips frames, never lags.
        async for frame in self._bridge.cameras[camera].frames():
            jpeg = await asyncio.to_thread(encode_jpeg, frame)
            await self._send(
                "Frame",
                {
                    "camera": camera,
                    "frameId": frame.frame_id,
                    "width": frame.width,
                    "height": frame.height,
                    "format": "jpeg",
                    "data": base64.b64encode(jpeg).decode("ascii"),
                    "cameraTransform": list(frame.camera_transform),
                    "fov": list(frame.fov),
                },
            )

    async def _stream_depth_frames(self) -> None:
        # Raw little-endian uint16 millimetres: JPEG can't carry 16 bits, and a raw
        # buffer is one Uint16Array away in any client (specs/depth_camera.md).
        async for frame in self._bridge.depth_camera.frames():
            await self._send(
                "DepthFrame",
                {
                    "frameId": frame.frame_id,
                    "width": frame.width,
                    "height": frame.height,
                    "format": "uint16le",
                    "unit": "mm",
                    "data": base64.b64encode(frame.data).decode("ascii"),
                    "cameraTransform": list(frame.camera_transform),
                    "fov": list(frame.fov),
                },
            )

    # --- incoming ---

    async def _receive(self, raw: str | bytes) -> None:
        """Dispatch one incoming message; a bad one is reported, never fatal."""
        logger.info("Received message: %s", raw)
        try:
            message = json.loads(raw)
            message_id = message["id"]
            if message_id != "Command":
                raise ValueError(f"unknown message id {message_id!r}")
            payload = message["data"]
            command_uuid = str(payload["commandUuid"])
            command_id = str(payload["commandId"])
            command_data = payload["commandData"]
        except Exception as e:  # noqa: BLE001 - reported to the client, never fatal
            self._log(logging.ERROR, f"Bad message ignored: {e!r}")
            return
        self._spawn(
            self._run_command(command_uuid, command_id, command_data), self._tasks
        )

    async def _run_command(
        self, command_uuid: str, command_id: str, command_data: CommandData
    ) -> None:
        self._log(
            logging.INFO, f"applying command '{command_id}' with data = {command_data}"
        )
        result, data, message = False, None, ""
        try:
            if command_id in self._verbs:
                await self._verbs[command_id](command_data)
                result = True
            elif command_id in self._queries:
                result, data = True, self._queries[command_id]()
            else:
                message = f"command not found: {command_id}"
        except (BridgeError, ValueError) as e:  # a verb's own reason
            message = str(e)
        except Exception as e:  # noqa: BLE001 - reported to the client as an Error result
            message = f"error in command '{command_id}': {e!r}"
        if message:
            self._log(logging.ERROR, message)
        self._log(
            logging.INFO,
            f"command '{command_id}' ended: {'Success' if result else 'Error'}",
        )
        await self._send(
            "CommandEnded",
            {
                "commandUuid": command_uuid,
                "resultType": "Success" if result else "Error",
                "message": message,
                "data": data,
            },
        )

    async def _generic(self, command_data: CommandData) -> None:
        self._log(logging.INFO, f"text = {command_data['text']}")


def _lan_ip() -> str:
    """The address of the interface that routes out, via a UDP socket (no packet);
    ``127.0.0.1`` when there's no route out, so local clients can still connect."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("8.8.8.8", 80))
        except OSError as e:
            logger.warning("No route out (%s); listening on 127.0.0.1 only", e)
            return "127.0.0.1"
        return s.getsockname()[0]


class NaoqiWebsocketServer:
    """The bridge plus a WebSocket listener serving one ``ClientSession`` at a time.

    ``start_connection()`` starts the bridge and listens; ``stop_connection()``
    undoes both. ``attach(connection)`` is what the listener calls for each accepted
    connection, and a host with its own transport can call it too.
    """

    def __init__(self, config: NaoqiWebsocketServerConfig | None = None) -> None:
        self.config = config or NaoqiWebsocketServerConfig()
        self.naoqi_bridge = NaoqiBridge(self.config.bridge)
        self._server: Server | None = None
        self._session: ClientSession | None = None

    @property
    def address(self) -> tuple[str, int] | None:
        """The ``(host, port)`` the listener is bound to; ``None`` while not serving."""
        if self._server is None:
            return None
        host, port = self._server.sockets[0].getsockname()[:2]
        return str(host), int(port)

    @property
    def session(self) -> ClientSession | None:
        """The client being served, if any."""
        return self._session

    async def start_connection(self) -> bool:
        """Start the bridge and listen; ``False``, with nothing left running, if the
        robot is unreachable or the listener can't bind."""
        logger.info("Starting nao connection")
        try:
            await self.naoqi_bridge.start()
        except RobotConnectionError as e:
            logger.error("Could not connect to the robot: %s", e)
            return False
        except ViewerError as e:
            logger.error("Could not open the viewer: %s", e)
            return False
        settings = self.config.server
        host = settings.host or _lan_ip()
        try:
            self._server = await websockets.serve(self.attach, host, settings.port)
        except OSError as e:
            logger.error("Could not listen on %s:%d: %s", host, settings.port, e)
            await self.naoqi_bridge.stop()
            return False
        logger.info("WebSocket server listening on %s:%d", *(self.address or (host, 0)))
        return True

    async def stop_connection(self) -> None:
        """End the client's session, close the listener, stop the bridge."""
        logger.info("Stopping nao connection")
        if self._session is not None:
            await self._session.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        await self.naoqi_bridge.stop()

    async def attach(self, connection: Connection | ServerConnection) -> None:
        """Serve ``connection`` as the client until it ends, replacing the current one."""
        if self._session is not None:
            logger.info(
                "Received connection from another client, disconnecting previous one"
            )
            await self._session.close()
        session = ClientSession(self.naoqi_bridge, self.config, connection)
        self._session = session
        try:
            await session.serve()
        finally:
            if self._session is session:
                self._session = None


async def _main(config: NaoqiWebsocketServerConfig) -> None:
    server = NaoqiWebsocketServer(config)
    if not await server.start_connection():
        logger.error("failed to connect to the robot, exiting")
        raise SystemExit(1)
    await asyncio.to_thread(input, "Press Enter to end...\n")
    logger.info("Ending received")
    await server.stop_connection()


def main() -> None:
    """Main entry point for the application."""
    parser = argparse.ArgumentParser(description="Naoqi WebSocket server")
    parser.add_argument(
        "--config",
        help="Path to a JSON server config (default: the fake robot on port 8002)",
    )
    args = parser.parse_args()
    try:
        config = (
            NaoqiWebsocketServerConfig.from_json_file(args.config)
            if args.config
            else NaoqiWebsocketServerConfig()
        )
    except ConfigError as e:
        parser.error(str(e))

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    asyncio.run(_main(config))


if __name__ == "__main__":
    main()
