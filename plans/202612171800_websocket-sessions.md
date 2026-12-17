# WebSocket sessions on the bridge's lifecycle

**Status:** In progress

Implements the settled behavior in `specs/naoqi-websocket-server.md` ("Lifecycle", "Single client", the streams, the commands): the server connects the bridge at launch and runs it per client, so the config's `state` block replaces the server's connect and disconnect ritual (audit D1), and the session handling is fixed (audit B5 to B9, B16). It leaves out an `ApplyState` / `ReadState` command and the bridge verb behind it, a follow-up through [state.md](../specs/state.md).

## Scope

- `src/naoqi_bridge/naoqi_websocket_server.py`: the server on `connect()` / `disconnect()`; the session starting and stopping the bridge; `close()` one close; command tasks cancelled; an ordered, bounded outgoing queue; stream failures reported; `commandData` checked; the CLI cleaning up on Enter, Ctrl-C, `SIGTERM` and a closed stdin.
- `tests/test_naoqi_websocket_server.py`: the ritual tests replaced by the lifecycle ones; tests for each fixed bug.
- `tests-e2e/test_live_servers.py`: the WebSocket test with a `state` block, its comments.
- `examples/server_configs/websocket-sim.json`: a `state` block (awake, breathing on `Body`).
- `docs/servers/websocket-server.md`: the session without a ritual, `connected: false`, the order of the first messages, the CLI's ends, the example config's streams, an unknown command's two answers.
- `specs/naoqi-websocket-server.md` (`Updated`, then `Implemented`), `specs/bridge.md` (open question 6), `specs/testing.md`, the indexes, the audit's items ticked.

## Steps

1. **The server's lifecycle.** `start_connection()` calls `bridge.connect()` and catches `RobotConnectionError` and `BridgeError`; a listener that can't bind disconnects the bridge. `stop_connection()` closes the session, the listener, then `bridge.disconnect()`, each step run even if one fails.
2. **`attach()` in arrival order.** An `asyncio.Lock` around "close the current session, install the new one", so two connections arriving during a close are served one after the other.
3. **The session's opening.** `serve()` runs `_open()` inside its `try`. `_open()` returns at once if the session is closing; otherwise it marks the bridge as started by it and awaits `bridge.start()`. A failure sends `NaoqiState` (`connected: false`, `robot: null`), an `ERROR` `Log`, and closes. Then `NaoqiState`, then the streams, unless a close began meanwhile.
4. **`close()` one close.** The first call creates a task running `_close()`; every call awaits it under `asyncio.shield`. `_close()`: sets closing (the read loop stops, sends stop), cancels and awaits the command tasks, stops the streams, unsubscribes touch, `bridge.stop()` if this session started it, flushes the outgoing queue for at most `FLUSH_S`, stops the writer, closes the connection.
5. **The outgoing queue.** `asyncio.Queue(OUTBOX_SIZE)`, one writer task started in `serve()`. `_send` awaits room (streams, results); `_post` puts without waiting and drops with a warning when full (`Log`, `Touch`). The writer swallows `ConnectionClosed` and logs other send failures.
6. **Stream failures.** `_spawn` for stream tasks adds a done callback: an exception is logged at `ERROR` and posted as a `Log` naming the stream.
7. **`commandData` checked.** `_text(d, key)`, `_flag(d, key)`, `_optional_text`, `_optional_int`: a missing field or a wrong type raises `ValueError` naming it; `StartAwareness` passes only the fields given. A `commandData` that isn't an object is an `Error`.
8. **The CLI.** `_main` waits on a future set by a daemon thread reading stdin (an `EOFError` leaves it unset: run until a signal), with `SIGTERM` cancelling the main task where the loop supports it; `try` / `finally` around the wait runs `stop_connection()`. `main()` exits 0 on `KeyboardInterrupt` and on the cancel.
9. **Docs, example, live test, statuses.**

## Verification

Fast tier, on the fake:

- a client's session starts the bridge with the `state` block applied, and its end puts the robot back (no ritual calls); a `start()` that fails gives `NaoqiState` `connected: false`, an `ERROR` `Log` and a closed connection;
- `NaoqiState` is the first message, even with logs produced while opening;
- a second client arriving while the first closes waits for the robot to be put back; two arriving during a close are served one after the other, one ending the other;
- a `Dance` in flight is stopped when its client leaves; a command sent during a close is not run;
- `SetBreathingEnabled` with `"enabled": "false"` is an `Error` naming the field; `StartAwareness` with `null` modes takes the bridge's defaults;
- a stream that fails is reported as a `Log`; a command's `Log` lines arrive before its `CommandEnded`;
- the CLI, as a subprocess: Ctrl-C (`SIGINT`) and `SIGTERM` stop it with exit 0 after "Stopping"; with stdin closed it keeps running until a signal.

Then `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`. CI runs the live tier on the sims.
