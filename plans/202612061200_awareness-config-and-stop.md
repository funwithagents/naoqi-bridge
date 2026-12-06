# Awareness: a config block to start it, and stopped with the session that started it

**Status:** Done

Implements [perception.md](../specs/perception.md) ("A session's awareness ends with it", "Config: the `awareness` block", "Lifecycle") and [config.md](../specs/config.md): a top-level `awareness` block (`enabled`, `engagement_mode`, `tracking_mode`, off by default) starts basic awareness at `start()`; `stop()` stops awareness when this session started it, and leaves running awareness that was running before the session. Until now `start_awareness()` left awareness running on the robot after the bridge was gone. It leaves out restoring the modes of awareness the session found running and changed.

## Scope

- `src/naoqi_bridge/config.py` — `EngagementMode`, `TrackingMode` and their tuples move here from `robot.py` (which re-exports them), `AwarenessSettings`, `NaoqiBridgeConfig.awareness`
- `src/naoqi_bridge/robot.py` — the modes imported from `config.py`
- `src/naoqi_bridge/bridge.py` — `_start_configured_awareness` in the bring-up after perception; `_awareness_owned`, set when a start finds awareness stopped and cleared by `stop_awareness`; `_teardown` stops owned awareness first
- `src/naoqi_bridge/__init__.py` — `AwarenessSettings`
- `tests/test_config.py` — the block parsed, off by default, unknown modes refused, still not under `perception`
- `tests/test_perception.py` — the config starting awareness in its modes and `stop()` stopping it; a session's `stop_awareness` not repeated; awareness running before the session outliving it; the verb's session stopping it
- `specs/perception.md`, `specs/config.md`, `specs/bridge.md`, `docs/reference/configuration.md`, `docs/reference/api.md`

## Steps

1. The modes in `config.py`, the block and its parser.
2. The bridge: start from the config after perception's start (a failure logged), ownership from whether awareness ran before the start, the stop in `_teardown`.
3. The tests, the specs and the docs.

## Verification

- `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`: pass.
