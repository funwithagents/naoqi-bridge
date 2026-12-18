"""Naoqi WebSocket server: a single-client JSON protocol over ``NaoqiBridge``.

Specified by [specs/naoqi-websocket-server.md](../../specs/naoqi-websocket-server.md).
Two objects: ``ClientSession`` is the protocol over one connection-like object
(commands in, results and the robot's touch / joints / audio / camera frame / log
events out), running the bridge while it lasts, and ``NaoqiWebsocketServer`` owns the
bridge (connected at launch) and the listener, serving one session at a time, built
from a ``NaoqiWebsocketServerConfig``.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import inspect
import io
import json
import logging
import os
import signal
import socket
import sys
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import suppress
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Protocol, Self, cast

import websockets
from websockets.asyncio.server import Server, ServerConnection

from .bridge import BehaviorInfos, NaoqiBridge, TouchEvent
from .camera import CameraFrame
from .config import (
    ABILITIES,
    AwarenessSettings,
    ConfigError,
    JsonConfig,
    LedSettings,
    NaoqiBridgeConfig,
    StateChange,
    as_int,
    as_str,
    parse_block,
)
from .errors import BridgeError
from .robot import CAMERAS, Camera, RobotConnectionError
from .state import RobotState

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

# The messages queued for the client; a stream waits for room, a Log or a Touch is
# dropped when full (specs/naoqi-websocket-server.md "The outgoing queue").
OUTBOX_SIZE = 256
# How long a closing session keeps sending what is queued before closing.
FLUSH_S = 1.0

# A command's ``commandData`` object.
type CommandData = dict[str, Any]
# A verb: runs the command, raising why it failed. A query: answers with a payload,
# or an awaitable of one.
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


def _camel(name: str) -> str:
    """A snake_case name as the protocol spells it: ``background_movement`` →
    ``backgroundMovement``. A name without ``_`` (NAOqi's ``LArm``) is kept."""
    head, *rest = name.split("_")
    return head + "".join(word.capitalize() for word in rest)


def _state_payload(state: RobotState) -> dict[str, Any]:
    """``read_state()`` as the protocol's camelCase object (``ReadState``)."""
    awareness = state.awareness
    return {
        "autonomousLife": state.autonomous_life,
        "awake": state.awake,
        "posture": state.posture,
        "postureFamily": state.posture_family,
        "breathing": dict(state.breathing),
        "awareness": (
            None
            if awareness is None
            else {
                "running": awareness.running,
                "engagementMode": awareness.engagement_mode,
                "trackingMode": awareness.tracking_mode,
            }
        ),
        "abilities": {_camel(k): v for k, v in state.abilities.items()},
        "leds": dict(state.leds),
        "language": state.language,
        "volume": state.volume,
    }


# The keys of a state change, and of its blocks, as the config spells them; the
# protocol spells them in camelCase. Breathing's keys are NAOqi's chain names, kept.
_STATE_KEYS: dict[str, tuple[str, ...]] = {
    "": tuple(f.name for f in fields(StateChange)),
    "awareness": tuple(f.name for f in fields(AwarenessSettings)),
    "abilities": ABILITIES,
    "leds": tuple(f.name for f in fields(LedSettings)),
}


def _snake_keys(data: dict[str, Any], block: str) -> dict[str, Any]:
    """``data``'s camelCase keys as the config's; one it doesn't know is refused."""
    table = {_camel(name): name for name in _STATE_KEYS[block]}
    out: dict[str, Any] = {}
    for key, value in data.items():
        if key not in table:
            path = ".".join(p for p in ("commandData", _camel(block), key) if p)
            raise CommandDataError(
                f"unknown key {path!r}; expected one of: {', '.join(table)}"
            )
        out[table[key]] = value
    return out


def _state_change(data: CommandData) -> StateChange:
    """``ApplyState``'s ``commandData``, checked as the config's ``state`` block is
    (specs/naoqi-websocket-server.md "Commands"), its errors naming the camelCase
    field."""
    change = _snake_keys(data, "")
    for block in ("awareness", "abilities", "leds"):
        value = change.get(block)
        if isinstance(value, dict):
            change[block] = _snake_keys(cast(dict[str, Any], value), block)
    try:
        return StateChange.from_dict(change)
    except ConfigError as e:
        if not e.key:
            raise CommandDataError(f"commandData {e.detail}") from None
        key = ".".join(_camel(part) for part in e.key.split("."))
        raise CommandDataError(f"commandData.{key} {e.detail}") from None


class CommandDataError(ValueError):
    """A ``commandData`` field missing or of the wrong type: the command's ``Error``."""


def _field(data: CommandData, key: str) -> Any:
    if key not in data:
        raise CommandDataError(f"commandData is missing {key!r}")
    return data[key]


def _text(data: CommandData, key: str) -> str:
    """A required string field of ``commandData``: checked, never coerced."""
    value = _field(data, key)
    if not isinstance(value, str):
        raise CommandDataError(f"commandData.{key} must be a string, got {value!r}")
    return value


def _flag(data: CommandData, key: str) -> bool:
    """A required boolean field: ``"false"`` is refused, not read as true."""
    value = _field(data, key)
    if not isinstance(value, bool):
        raise CommandDataError(f"commandData.{key} must be a boolean, got {value!r}")
    return value


def _optional_text(data: CommandData, key: str) -> str | None:
    """An optional string field: ``None`` when left out or ``null``."""
    value = data.get(key)
    if value is not None and not isinstance(value, str):
        raise CommandDataError(f"commandData.{key} must be a string, got {value!r}")
    return value


def _optional_int(data: CommandData, key: str) -> int | None:
    """An optional integer field (a boolean is not one): ``None`` when left out."""
    value = data.get(key)
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
        raise CommandDataError(f"commandData.{key} must be an integer, got {value!r}")
    return value


class ClientSession:
    """The protocol over one connection, for as long as it lasts.

    ``serve()`` starts the bridge (which applies the config's ``state`` block), sends
    ``NaoqiState``, starts the streams the bridge config enables, then reads commands
    until the connection ends; ``close()`` ends the session from the server's side (a
    newer client, shutdown) and stops the bridge, which puts the robot back as it was
    found. Every command runs as its own task, so a long one (``Dance``) doesn't block
    its stop command. Every message goes out through one bounded queue, in order.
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
        self._closed = False
        self._close_task: asyncio.Task[None] | None = None
        self._started_bridge = False
        self._touch_subscribed = False
        # Strong references so running tasks aren't garbage-collected mid-flight.
        self._command_tasks: set[asyncio.Task[None]] = set()
        self._stream_tasks: set[asyncio.Task[None]] = set()
        self._outbox: asyncio.Queue[tuple[str, str]] = asyncio.Queue(OUTBOX_SIZE)
        self._writer: asyncio.Task[None] | None = None

        b = bridge
        self._verbs: dict[str, Verb] = {
            "GenericNao": self._generic,
            "SetTTSLanguage": lambda d: b.set_tts_language(_text(d, "language")),
            "Say": lambda d: b.say(_text(d, "text")),
            "StopSay": lambda d: b.stop_say(),
            "WakeUp": lambda d: b.wake_up(),
            "Rest": lambda d: b.rest(),
            "StandUp": lambda d: b.stand_up(),
            "SitDown": lambda d: b.sit_down(),
            "ChangeEyesColor": lambda d: b.change_eyes_color(_text(d, "color")),
            "Dance": lambda d: b.dance(_text(d, "danceId")),
            "StopDance": lambda d: b.stop_dance(_text(d, "danceId")),
            "ExpressiveReaction": lambda d: b.expressive_reaction(
                _text(d, "reactionType")
            ),
            "StopExpressiveReaction": lambda d: b.stop_expressive_reaction(
                _text(d, "reactionType")
            ),
            "BodyAction": lambda d: b.body_action(_text(d, "bodyActionId")),
            "StopBodyAction": lambda d: b.stop_body_action(_text(d, "bodyActionId")),
            "RunApp": lambda d: b.run_app(_text(d, "appId")),
            "StopApp": lambda d: b.stop_app(_text(d, "appId")),
            "StartAwareness": self._start_awareness,
            "StopAwareness": lambda d: b.stop_awareness(),
            "SetBreathingEnabled": lambda d: b.set_breathing_enabled(
                _flag(d, "enabled"), _text(d, "chainName")
            ),
            "RunBehavior": lambda d: b.run_behavior(_text(d, "name")),
            "StopBehavior": lambda d: b.stop_behavior(_text(d, "name")),
            "ApplyState": lambda d: b.apply_state(_state_change(d)),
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
            "ReadState": self._read_state,
        }

    @property
    def closed(self) -> bool:
        return self._closed

    # --- lifecycle ---

    async def serve(self) -> None:
        """Run the session until the connection ends (or ``close()`` is called)."""
        if self._closing:  # closed before it began: nothing to start
            await self.close()
            return
        self._writer = asyncio.create_task(self._write())
        try:
            if await self._open():
                async for raw in self._connection:
                    if self._closing:  # a command sent during a close is dropped
                        break
                    self._receive(raw)
        except websockets.ConnectionClosed:
            pass
        finally:
            await self.close()

    async def close(self) -> None:
        """End the session: cancel its commands, stop its streams and the bridge (which
        puts the robot back), close the connection. One close: a call while it runs
        waits for it, and a cancel of one caller doesn't interrupt it."""
        if self._close_task is None:
            self._closing = True
            self._close_task = asyncio.create_task(self._close())
        await asyncio.shield(self._close_task)

    async def _close(self) -> None:
        commands = list(self._command_tasks)
        for task in commands:
            task.cancel()  # each verb stops as a cancelled verb does (bridge.md)
        await asyncio.gather(*commands, return_exceptions=True)
        await self._stop_streams()
        if self._touch_subscribed:
            self._bridge.on_touch.unsubscribe(self._on_touch)
            self._touch_subscribed = False
        if self._started_bridge:
            self._started_bridge = False
            try:
                await self._bridge.stop()  # waits for a start() still in flight
            except Exception:
                logger.exception("Stopping the bridge after the client failed")
        logger.info("Client session ended")
        await self._flush()
        try:
            await self._connection.close()
        except Exception:
            logger.exception("Closing the client's connection failed")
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

    async def _send_state(self, *, connected: bool) -> None:
        await self._send(
            "NaoqiState",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "connected": connected,
                "fakeRobot": self._bridge.backend == "fake",
                "robot": self._robot() if connected else None,
            },
        )

    async def _open(self) -> bool:
        """Start the bridge for this client, send ``NaoqiState`` (the first message),
        then start the streams. ``False`` when the session can't go on."""
        logger.info("Client connected: starting the robot session")
        self._started_bridge = True
        try:
            await self._bridge.start()
        except Exception as e:  # told to the client, which may retry
            self._started_bridge = False  # a failed start() undoes itself
            if not isinstance(e, (BridgeError, RobotConnectionError)):
                logger.exception("Starting the bridge for the client failed")
            await self._send_state(connected=False)
            self._log(logging.ERROR, f"Could not start the robot session: {e}")
            return False
        if self._closing:  # closed while starting: nothing left to stream to
            return False
        await self._send_state(connected=True)
        self._log(logging.INFO, "Robot session started")
        streams = self._config.bridge.streams
        self._bridge.on_touch.subscribe(self._on_touch)  # always on, as on the bridge
        self._touch_subscribed = True
        if streams.joints.enabled:
            self._spawn_stream(self._stream_joints(), "joints")
        if streams.audio.enabled:
            self._spawn_stream(self._stream_audio(), "audio")
        for camera in CAMERAS:
            if getattr(streams.cameras, camera).enabled:
                self._spawn_stream(self._stream_frames(camera), f"{camera} camera")
        if streams.depth_camera.enabled:
            self._spawn_stream(self._stream_depth_frames(), "depth camera")
        return True

    def _spawn_stream(self, coro: Coroutine[Any, Any, None], name: str) -> None:
        """A stream task; one that fails is reported, and its stream stays silent."""
        task = asyncio.create_task(coro)
        self._stream_tasks.add(task)

        def done(task: asyncio.Task[None]) -> None:
            self._stream_tasks.discard(task)
            if task.cancelled() or task.exception() is None:
                return
            error = task.exception()
            logger.error("The %s stream stopped", name, exc_info=error)
            self._post(
                "Log",
                {"log": f"The {name} stream stopped: {error!r}", "logLevel": "ERROR"},
            )

        task.add_done_callback(done)

    async def _stop_streams(self) -> None:
        tasks = list(self._stream_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # --- outgoing ---

    async def _write(self) -> None:
        """The one writer: sends the queued messages in order."""
        while True:
            message_id, text = await self._outbox.get()
            try:
                await self._connection.send(text)
            except websockets.ConnectionClosed:
                pass
            except Exception:
                logger.exception("failed to send a %s message", message_id)
            finally:
                self._outbox.task_done()

    async def _flush(self) -> None:
        """Send what is queued, for at most ``FLUSH_S``, then stop the writer."""
        if self._writer is None:
            return
        with suppress(TimeoutError):
            async with asyncio.timeout(FLUSH_S):
                await self._outbox.join()
        self._writer.cancel()
        await asyncio.gather(self._writer, return_exceptions=True)

    async def _send(self, message_id: str, data: Any) -> None:
        """Queue a message, waiting for room (a slow client slows the streams)."""
        if self._closing:
            return
        await self._outbox.put(
            (message_id, json.dumps({"id": message_id, "data": data}))
        )

    def _post(self, message_id: str, data: Any) -> None:
        """Queue a message from a callback that can't wait: dropped when full."""
        if self._closing:
            return
        try:
            self._outbox.put_nowait(
                (message_id, json.dumps({"id": message_id, "data": data}))
            )
        except asyncio.QueueFull:
            logger.warning(
                "The client's queue is full: a %s message was dropped", message_id
            )

    def _log(self, level: int, message: str) -> None:
        """Log, and mirror the line to the client as a ``Log`` message."""
        logger.log(level, message)
        self._post("Log", {"log": message, "logLevel": logging.getLevelName(level)})

    # --- streams ---

    def _on_touch(self, event: TouchEvent) -> None:
        """``bridge.on_touch`` handler, on the event loop: forward as a Touch message."""
        self._log(
            logging.INFO,
            f"Touch detected with key = {event.part}, touched = {event.touched}",
        )
        self._post("Touch", {"part": event.part, "touched": event.touched})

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

    def _receive(self, raw: str | bytes) -> None:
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
        task = asyncio.create_task(
            self._run_command(command_uuid, command_id, command_data)
        )
        self._command_tasks.add(task)
        task.add_done_callback(self._command_tasks.discard)

    async def _run_command(
        self, command_uuid: str, command_id: str, command_data: Any
    ) -> None:
        self._log(
            logging.INFO, f"applying command '{command_id}' with data = {command_data}"
        )
        result, data, message = False, None, ""
        try:
            if command_id in self._verbs:
                if not isinstance(command_data, dict):
                    raise CommandDataError(
                        f"commandData must be an object, got {command_data!r}"
                    )
                await self._verbs[command_id](cast(CommandData, command_data))
                result = True
            elif command_id in self._queries:
                data = self._queries[command_id]()
                if inspect.isawaitable(data):
                    data = await data
                result = True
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

    async def _read_state(self) -> dict[str, Any]:
        return _state_payload(await self._bridge.read_state())

    async def _generic(self, command_data: CommandData) -> None:
        self._log(logging.INFO, f"text = {_text(command_data, 'text')}")

    async def _start_awareness(self, command_data: CommandData) -> None:
        """Only the fields given reach the bridge: the others take its defaults."""
        modes: dict[str, Any] = {}
        engagement = _optional_text(command_data, "engagementMode")
        if engagement is not None:
            modes["engagement_mode"] = engagement
        tracking = _optional_text(command_data, "trackingMode")
        if tracking is not None:
            modes["tracking_mode"] = tracking
        await self._bridge.start_awareness(
            person_id=_optional_int(command_data, "personId"), **modes
        )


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

    ``start_connection()`` connects the bridge and listens; each client's session then
    runs the bridge (``start()`` / ``stop()``) while it lasts; ``stop_connection()``
    undoes everything. ``attach(connection)`` is what the listener calls for each
    accepted connection, and a host with its own transport can call it too.
    """

    def __init__(self, config: NaoqiWebsocketServerConfig | None = None) -> None:
        self.config = config or NaoqiWebsocketServerConfig()
        self.naoqi_bridge = NaoqiBridge(self.config.bridge)
        self._server: Server | None = None
        self._session: ClientSession | None = None
        self._attaching = asyncio.Lock()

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
        """Connect the bridge and listen; ``False``, with nothing left running, if the
        robot is unreachable, the bridge refuses the robot or the listener can't bind."""
        logger.info("Connecting to the robot")
        try:
            await self.naoqi_bridge.connect()
        except RobotConnectionError as e:
            logger.error("Could not connect to the robot: %s", e)
            return False
        except BridgeError as e:  # the viewer, a stream the robot can't serve
            logger.error("Could not connect the bridge: %s", e)
            return False
        settings = self.config.server
        host = settings.host or _lan_ip()
        try:
            self._server = await websockets.serve(self.attach, host, settings.port)
        except OSError as e:
            logger.error("Could not listen on %s:%d: %s", host, settings.port, e)
            await self.naoqi_bridge.disconnect()
            return False
        logger.info("WebSocket server listening on %s:%d", *(self.address or (host, 0)))
        return True

    async def stop_connection(self) -> None:
        """Stop listening, end the client's session (which stops the bridge), then
        disconnect the bridge; every step runs even if one fails."""
        logger.info("Stopping the WebSocket server")
        server, self._server = self._server, None
        try:
            if server is not None:
                server.close()
            if self._session is not None:
                await self._session.close()
            if server is not None:
                await server.wait_closed()
        finally:
            await self.naoqi_bridge.disconnect()

    async def attach(self, connection: Connection | ServerConnection) -> None:
        """Serve ``connection`` as the client until it ends, replacing the current one
        once it has closed; connections are taken in the order they arrive."""
        session = ClientSession(self.naoqi_bridge, self.config, connection)
        async with self._attaching:
            previous = self._session
            if previous is not None:
                logger.info(
                    "Received connection from another client, disconnecting previous one"
                )
                await previous.close()
            self._session = session
        try:
            await session.serve()
        finally:
            if self._session is session:
                self._session = None


async def _until_ended() -> None:
    """Wait for Enter, Ctrl-C or SIGTERM. stdin is read on a daemon thread, which
    never holds up the exit; with no stdin (a service), only a signal ends the wait."""
    loop = asyncio.get_running_loop()
    ended: asyncio.Future[None] = loop.create_future()

    def end() -> None:
        if not ended.done():
            ended.set_result(None)

    def read_stdin() -> None:
        # os.read, not input(): a thread blocked in sys.stdin's buffered read holds
        # its lock, and the interpreter aborts when it closes stdin at exit.
        try:
            fd = sys.stdin.fileno()
        except (AttributeError, OSError, ValueError):  # no stdin at all
            fd = None
        if fd is not None:
            print("Press Enter to end...", flush=True)
            while True:
                try:
                    chunk = os.read(fd, 1024)
                except OSError:
                    break
                if not chunk:  # end of file
                    break
                if b"\n" in chunk:
                    loop.call_soon_threadsafe(end)
                    return
        logger.info("No terminal on stdin: running until Ctrl-C or SIGTERM")

    task = asyncio.current_task()
    handles_sigterm = False
    if task is not None:
        with suppress(NotImplementedError, RuntimeError):  # Windows: no handlers
            loop.add_signal_handler(signal.SIGTERM, task.cancel)
            handles_sigterm = True
    threading.Thread(target=read_stdin, name="stdin", daemon=True).start()
    try:
        await ended
    finally:
        if handles_sigterm:
            loop.remove_signal_handler(signal.SIGTERM)


async def _main(config: NaoqiWebsocketServerConfig) -> None:
    server = NaoqiWebsocketServer(config)
    if not await server.start_connection():
        logger.error("failed to connect to the robot, exiting")
        raise SystemExit(1)
    try:
        await _until_ended()
        logger.info("Ending received")
    finally:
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
    try:
        asyncio.run(_main(config))
    except (KeyboardInterrupt, asyncio.CancelledError):  # Ctrl-C, SIGTERM: a clean end
        pass


if __name__ == "__main__":
    main()
