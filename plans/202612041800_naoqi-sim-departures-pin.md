# naoqi-sim moved to its departures release

**Status:** Done

Moves the pinned naoqi-sim from `0cebbf0` to 2026-12-04's `b354c86`, and naoqi-viewer with it to the commit naoqi-sim pins (`727e136`), as [project.md](../specs/project.md) asks the two to move together. The new naoqi-sim forgets people as a Nao does ([perception.md](../specs/perception.md) "When NAOqi forgets a person"): out of view at the first detection that misses them, forgotten after `TimeBeforeVisiblePersonDisappears` (2 s) when their place is in the camera's view, `TimeBeforePersonDisappears` (10 s) otherwise. The live perception test waits for a departure accordingly. The commits between bring a Pepper on NAOqi 2.5, which the bridge leaves out: its live tier keeps the Nao's 2.1 and 2.8.

## Scope

- `pyproject.toml`, `uv.lock` — the two pins
- `tests-e2e/test_live_perception.py` — a despawned face's person forgotten within `DEPARTURE_S = 6.0` s of its face (was 20 s), the time measured

## Steps

1. The pins and the lock; naoqi-sim's config changes are additive (a Pepper, optional perception switches), so the bridge's sim configs stand.
2. The live test's wait and measurement.

## Verification

- `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`: pass.
- The live tier on the 2.1 and 2.8 sims (CI's `e2e-sim`, which builds the pinned naoqi-sim's images): 29 passed, 9 skipped on each; a despawned face's person forgotten 1.8 s (2.1) and 2.0 s (2.8) after its face, as the Nao's 2.0 s.
