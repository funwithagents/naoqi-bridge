# Awareness: a module of its own

**Status:** Done

Implements [awareness.md](../specs/awareness.md) ("Lifecycle"): basic awareness's code moves out of `perception.py` into `awareness.py`, as its spec moved out of perception.md. Nothing a caller sees changes: `bridge.awareness`, the verbs, the report and the order of NAOqi calls stay the same. It deliberately leaves the awareness verbs and the session's ownership on `NaoqiBridge`.

## Scope

- `src/naoqi_bridge/awareness.py` — new: `AwarenessReport`, `NO_AWARENESS`, `Awareness` (the observable, `start` / `stop`, `refresh`, `people_left`, the `ALBasicAwareness` callback)
- `src/naoqi_bridge/perception.py` — faces and people only; `Perception(on_people_left=…)` hears who left or went with a reset
- `src/naoqi_bridge/bridge.py`, `src/naoqi_bridge/__init__.py` — `Awareness` started before perception and stopped after it; the export from its new home
- `tests/test_awareness.py` — new: the awareness tests, moved from `tests/test_perception.py`
- `specs/awareness.md`, `specs/_overview.md`, `AGENTS.md` — the frontmatter, the code's home, the module maps

## Steps

1. `awareness.py` with the report and `Awareness`, its own loop and robot.
2. `Perception` without awareness; its people departures (left, reset) go to an `on_people_left` callback.
3. The bridge wires `Awareness.people_left` into `Perception`, starts awareness before perception's modules and stops it after them.
4. The tests split by module; the spec's frontmatter and the maps follow.

## Verification

- `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`: pass (367 tests).
