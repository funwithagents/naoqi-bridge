---
code:
  - src/naoqi_bridge/naoqi_websocket_server.py
tests:
  - tests/test_naoqi_websocket_server.py
  - tests-e2e/test_live_servers.py
---

# Naoqi WebSocket server

**Status:** Implemented

## Purpose

Gives non-MCP clients (a game engine, a web app, a custom agent loop) network access to [NaoqiBridge](bridge.md) over a JSON WebSocket protocol — commands in, results and live robot events (touch, joints, audio, camera frames, logs) out. Like the MCP server, it is an adapter with no robot logic of its own.

## Core concepts / Decided

### Lifecycle

- **Config:** `NaoqiWebsocketServerConfig` is `{"bridge": NaoqiBridgeConfig, "server": WebsocketServerSettings}`, with `WebsocketServerSettings(host: str = "", port: int = 8002)` (port 0–65535; `0` lets the OS pick a free port, which `address` then reports). `host` is the address to bind; empty means the host's **LAN IP** (found via a UDP socket towards 8.8.8.8; with no route out, e.g. offline, it falls back to `127.0.0.1` with a warning, so local clients can still connect), `"0.0.0.0"` every interface, `"127.0.0.1"` local only. Both blocks are optional and share the loaders and `ConfigError` rules of [config.md](config.md). The bridge's `streams` decide which events the server streams to its client: none is forced on.
- `NaoqiWebsocketServer(config=None)` (default: `NaoqiWebsocketServerConfig()`, the fake with no streams) builds a `NaoqiBridge(config.bridge)`.
- **Two objects.** `NaoqiWebsocketServer` owns the bridge and the listener; `ClientSession` is the protocol over one connection — it takes the bridge, the config and a *connection-like* object (anything with `send(str)`, `close()` and `async for` over incoming text, which is what `websockets` gives and what a test can fake in memory) and runs `serve()` until the connection ends. The server builds one session per accepted connection. A session runs the bridge for its lifetime: `serve()` starts it, `close()` stops it. On the server's connected bridge that leaves it connected between clients; a host handing a session a disconnected bridge gets `start()`'s own connection, undone by `stop()` ([bridge.md](bridge.md) "A call undoes what it took"). So the protocol is tested through its public surface without a network listener.
- **The bridge runs while a client is attached.** The server connects the bridge at launch and runs it for each client: `bridge.start()` when a client attaches, `bridge.stop()` when it leaves ([bridge.md](bridge.md) "Construction and lifecycle"). So what the robot does when a client comes and goes is the bridge config's `state` block, not the server's: `start()` applies it, and `stop()` puts back the state found when the client attached (`state.restore_at_stop`, [state.md](state.md)). The server holds no ritual of its own. Between clients the bridge is connected and nothing streams: the cameras and the microphone are subscribed only while someone listens.
- `async start_connection()` connects the bridge (`bridge.connect()`). On `RobotConnectionError` or a `BridgeError` (a viewer that can't launch, `ViewerError`; a stream the robot can't serve, `NotSupportedError`) it logs and returns `False`. Otherwise it listens on `server.host` (the LAN IP when empty) at `server.port`; `address` then gives the `(host, port)` actually bound. If the listener can't bind (port in use, an address that isn't this host's), it logs the error naming `host:port`, disconnects the bridge again and returns `False`: a `False` start leaves nothing running. The listener is the `websockets` `Server` object, held by the server and closed with it. Each accepted connection goes to `attach(connection)`, which is public: a host with its own transport can hand the server any connection-like object and get the same single-client policy.
- `async stop_connection()` stops listening (no new client comes in), ends the client's session (which stops the bridge), waits for the listener to close, then disconnects the bridge. It runs every step even if one fails.
- CLI: the `naoqi-websocket-server` console script (also `python -m naoqi_bridge.naoqi_websocket_server`) takes `--config path.json` only; without it the server runs on its default config. An invalid config exits 2 with the `ConfigError` message. It runs until Enter is pressed, Ctrl-C or `SIGTERM`, each of which stops the server as `stop_connection()` does (the client's session ended, the robot put back, an owned sim released) and exits 0. With no terminal on stdin (a service, Docker, `nohup`), it runs until a signal. It exits 1 if `start_connection()` fails (an unreachable robot, a sim that can't start, a viewer that can't launch, a stream the robot can't serve, a port that can't be bound). Ready-made file: `examples/server_configs/websocket-sim.json` (the joints, the audio and the top camera on; a `state` block that wakes the robot and turns breathing on while a client is attached); any profile of `examples/configs/` is a `bridge` block ([config.md](config.md), "Example files").

### Single client

Exactly one client at a time. A new connection ends the previous session (its commands cancelled, its streams stopped, the bridge stopped, its connection closed) before the new one starts. Connections are taken in the order they arrive: two arriving while a session closes are served one after the other, the first then ended by the second, never both at once.

- **On client connect:** the session starts the bridge (`bridge.start()`, which applies the `state` block), then sends `NaoqiState`, then starts the client's streams. On a Pepper a `state` with `awake: true` also stands the robot up, so `NaoqiState` comes after it, 16 s later on the 2.5 sim ([bridge.md](bridge.md) "The robot").
- **`NaoqiState` is the session's first message.** Nothing is sent before it, not even a `Log`.
- **A `start()` that fails** (a robot gone since launch, a device that refuses its subscription) is told to the client: `NaoqiState` with `connected: false` and `robot: null`, then a `Log` at `ERROR` naming the reason, then the server closes the connection. The client may connect again to retry.
- **On client disconnect** (the client closing, a newer client, the server stopping), in order: commands are no longer read; the commands still running are cancelled, and their tasks awaited, so a `Dance` in flight is stopped as a cancelled verb stops it ([bridge.md](bridge.md) "Cancellation"); the streams stop; the bridge stops, which puts the robot back as it was found when the client attached. Then the messages already queued are flushed, for a bounded time, and the connection is closed.
- **`close()` is one close.** Called again while it runs (the server, the session's own end), it waits for the close in progress rather than returning at once; a cancel of one caller doesn't interrupt it. So `attach()` and `stop_connection()` find the robot put back when it returns.
- **A command arriving during a close** is dropped: the session no longer reads.

**Streams per client session** (touch always; the others only when enabled in the bridge config):
- **Touch:** always on, as on the bridge ([config.md](config.md), "Streams"): the session subscribes its handler to `bridge.on_touch` for its lifetime and sends a `Touch` message for each event.
- **A session closed while opening streams nothing.** `close()` can run while `bridge.start()` is still going (the server stopping, a newer client). Its `bridge.stop()` waits for that `start()` to end, as the bridge runs its lifecycle calls one at a time; the session then subscribes no stream, sends nothing, and `close()` releases only what was subscribed. A session closed before it began starting doesn't start the bridge at all.
- **Joints:** a task follows `bridge.joints.changes()` and sends a `Joints` message per published sample. It is latest-wins, so a slow connection skips poses rather than lagging.
- **Audio:** a task drains one `bridge.audio_input()` subscriber and sends an `Audio` message per chunk, base64-encoding it here, where the JSON transport needs it ([microphone.md](microphone.md)).
- **Frames:** for each enabled camera, a task follows `bridge.cameras[camera].frames()` and sends a `Frame` message per frame it gets, JPEG-encoded with Pillow off the event loop (`asyncio.to_thread`, quality 80) and base64-encoded here ([camera.md](camera.md)). `frames()` is latest-wins, so a slow connection or encode skips frames rather than lagging.
- **Depth frames:** when the config enables the depth camera, a task follows `bridge.depth_camera.frames()` and sends a `DepthFrame` message per frame it gets: the raw millimetres, base64, not compressed, since JPEG can't carry 16 bits ([depth_camera.md](depth_camera.md) "The WebSocket server"). Latest-wins, as `Frame`.

The joints, audio and frame tasks are cancelled and the touch handler unsubscribed when the client leaves, so nothing is sent after it. **A stream task that fails** is logged at `ERROR`, mirrored to the client as a `Log` naming the stream, and that stream stays silent for the rest of the session; the others go on.

**The outgoing queue.** Every message to the client goes through one queue, written by one task, so messages reach the client in the order the session produced them (a command's `Log` lines before its `CommandEnded`). The queue is bounded (`OUTBOX_SIZE`, 256 messages): a stream waits for room, so a slow connection slows the streams (which skip, being latest-wins) rather than growing memory; a `Log` or a `Touch`, produced from a callback that can't wait, is dropped when the queue is full, with a warning in the server's log.

**Bad input doesn't end the session.** A message that isn't JSON, isn't the envelope, or has an unknown `id` is answered with a `Log` message at `ERROR` level naming the problem, and the session keeps reading. A well-formed `Command` that fails (an unknown `commandId`, bad `commandData`) is answered with a `CommandEnded` `Error`, and its reason is also mirrored as an `ERROR` `Log`. Only the connection closing (by the client or by the server) ends a session.

### Message envelope

Every message, both directions, is `{"id": <string>, "data": <object>}`.

**Client → server:** only `id: "Command"`, with `data = {"commandUuid", "commandId", "commandData"}`. Each command runs as its own task (the server keeps a reference until it finishes), so long-running commands (e.g. `Dance`) don't block later ones (e.g. `StopDance`).

**Server → client:**

| `id` | `data` |
|---|---|
| `NaoqiState` | `{protocolVersion, connected, fakeRobot, robot}`: the first message of every session. `protocolVersion` is an integer (see "Protocol version"); `connected` is true once the bridge runs for this client, false when its `start()` failed (above; `robot` is then `null`); `fakeRobot` is true on the `fake` backend; `robot` is which robot this is, `{model, bodyType, bodyVersion, postures}` from `bridge.robot_info` ([bridge.md](bridge.md) "The robot"): `model` `"nao"`, `"pepper"` or `null`, Naoqi's own body type and version (`null` when unread), the postures it can go to (a Pepper's has no `Sit`, so a client can leave `SitDown` out). An addition: the version stays 3 |
| `CommandEnded` | `{commandUuid, resultType: "Success"\|"Error", message, data}` — always all four keys (`data` is `null` when a command has no payload); `Success` has an empty `message`. An unknown `commandId`, a `commandData` that isn't an object, misses a field or has one of the wrong type, or a failed verb yields `Error` with the reason in `message`: a bridge error's own message (`BridgeError`, `ValueError`), the field at fault (`commandData.enabled must be a boolean, got 'false'`; `commandData is missing 'text'`), or `error in command '<id>': <repr>` for anything else |
| `Touch` | `{part, touched: bool}` |
| `Joints` | `{jointsNames, jointsAngles}` (every `streams.joints.period_s`) |
| `Audio` | `{rate, channels, nbSamplesPerChannel, data: base64 PCM16LE}`, one per mic chunk |
| `Frame` | `{camera: "top" \| "bottom", frameId, width, height, format: "jpeg", data: base64 JPEG, cameraTransform: [16 floats, row-major 4×4, camera → FRAME_ROBOT], fov: [horizontal, vertical] radians}`, one per published frame of each enabled camera ([camera.md](camera.md)) |
| `DepthFrame` | `{frameId, width, height, format: "uint16le", unit: "mm", data: base64 of the raw depth (little-endian `uint16` millimetres, 0 = no reading, row-major), cameraTransform: [16 floats, row-major 4×4, sensor → FRAME_ROBOT], fov: [horizontal, vertical] radians}`, one per published depth frame while `streams.depth_camera` is enabled. An addition: the version stays 3 |
| `Log` | `{log, logLevel}` — the session's own log lines (connection, each command's start and result, bad input) mirrored to the client; the listener's and the library's logs aren't |

### Commands (`commandId` → `commandData` → `NaoqiBridge` verb)

| commandId | commandData | Result `data` |
|---|---|---|
| `GenericNao` | `{text}` | none (logs only) |
| `SetTTSLanguage` | `{language}` | — |
| `Say` / `StopSay` | `{text}` / `{}` | — |
| `WakeUp` / `Rest` / `StandUp` / `SitDown` | `{}` | — |
| `ChangeEyesColor` | `{color}` | — |
| `GetDanceBehaviors` / `GetBodyActionBehaviors` / `GetAppBehaviors` | `{}` | list of `{id, behaviorName, localizedName: {en_US, fr_FR}, description}` (camelCase) |
| `Dance` / `StopDance` | `{danceId}` | — |
| `GetExpressiveReactionTypes` | `{}` | list of strings |
| `ExpressiveReaction` / `StopExpressiveReaction` | `{reactionType}` | — |
| `BodyAction` / `StopBodyAction` | `{bodyActionId}` | — |
| `RunApp` / `StopApp` | `{appId}` | — |
| `StartAwareness` | `{engagementMode?, trackingMode?, personId?}`: a field left out or `null` takes the bridge's default (`Unengaged`, `Head`, no person, [awareness.md](awareness.md)) | — |
| `StopAwareness` | `{}` | — |
| `SetBreathingEnabled` | `{enabled, chainName}` | — |
| `RunBehavior` / `StopBehavior` | `{name}` | — |
| `ReadState` | `{}` | the robot's state, `read_state()` in camelCase: `{autonomousLife, awake, posture, postureFamily, breathing: {Head, LArm, RArm, Legs}, awareness: {running, engagementMode, trackingMode} \| null, abilities: {blinking, backgroundMovement, listeningMovement, speakingMovement}, leds: {eyes}, language, volume}`, `null` where NAOqi couldn't read a field ([state.md](state.md) "Verbs"). An addition: the version stays 3 |
| `ApplyState` | the fields of a `state` block, in camelCase, each optional: `{awake?, posture?, breathing?: {<chain>: bool}, awareness?: {enabled?, engagementMode?, trackingMode?}, abilities?: {blinking?, backgroundMovement?, listeningMovement?, speakingMovement?}, leds?: {eyes?}, language?, volume?}`; a field left out or `null` is left as it is | — (`apply_state`, [state.md](state.md) "`apply_state`"). An addition: the version stays 3 |

A verb that returns maps to `Success`, one that raises to `Error`; payloads use **camelCase** keys (unlike the MCP server's snake_case JSON).

**`commandData` is checked, not coerced.** A string field must be a JSON string, `enabled` a JSON boolean, `personId` an integer (not a boolean); a field of the wrong type is an `Error` naming it, before anything reaches the bridge. The values themselves (a mode, a chain, a colour) are the bridge's to check. Extra fields are ignored, except in `ApplyState`.

**`ApplyState` is checked as the config's `state` block is** (`StateChange.from_dict`): a field it doesn't know (`autonomousLife` among them: the bridge disables Autonomous Life for the session, [state.md](state.md) "Autonomous Life"), an unknown chain, mode or ability, a volume outside 0–100 or `posture` with `awake: false` is an `Error` naming the field in camelCase (`unknown key 'commandData.abilities.blinkng'; expected one of: blinking, backgroundMovement, …`, `commandData.volume must be an integer from 0 to 100, got 101`), before anything reaches the bridge. An unknown field is refused there, not ignored: a misspelt one would otherwise leave the robot as it is without a word. The chain names (`Body`, `LArm`, …) are NAOqi's, kept as they are. The switches `restoreAfterBehaviors` and `restoreAtStop` are the config's, not a change's, and are refused as unknown.

### Protocol version

`NaoqiState.protocolVersion` is `PROTOCOL_VERSION`, a module constant, currently `3`. It is bumped on an **incompatible** change only: a message, command or field removed or renamed, or its meaning changed. Additions (a new command, a new message, a new field in an existing payload) keep the version, so a client must ignore message ids and fields it doesn't know. A client checks the version on `NaoqiState` and can refuse a server it wasn't written for. The tables above are the reference for the current version.

| Version | Change |
|---|---|
| 1 | The first protocol; its first message was `NaoState` |
| 2 | `NaoState` renamed `NaoqiState` (the bridge targets any robot running Naoqi); nothing else changed |
| 3 | `SetBasicAwarenessState` replaced by `StartAwareness` (the modes and a person to engage, all optional) and `StopAwareness` |

## Open questions

1. **JSON Schema.** The protocol has no machine-readable schema; the tables above are the reference. Deferred until a second client implementation (e.g. Unity/C#) needs one.
2. **No auth.** Anyone on the LAN can drive the robot; acceptable for a local tool, revisit if exposed further.
3. **Which streams the server sends.** Today the server streams every stream the bridge config enables, so a client that doesn't want the frames (or the audio) needs a bridge config without them. A `server.streams` list naming what this server sends to its client, independent of what the bridge subscribes, would let one bridge config serve different clients. Deferred until a second client wants a different set.
