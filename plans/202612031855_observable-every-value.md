# Observable: the owner's history, the subscriber's every

**Status:** Done

Implements the updated [observable.md](../specs/observable.md): the owner sets how many published values a subscriber may fall behind by (`history`, default 1); a subscriber reads the newest (`changes()`) or every value in order (`changes(every=True)`), a lapped one losing the oldest with one logged gap; `wait_for` checks every published value; `set_threadsafe(loop, value)` publishes from another thread; `CHANGE_HISTORY = 64` for the perception observables. The existing observables (posture, joints, the camera feeds) keep a history of 1 and behave as before. It deliberately leaves out the perception observables themselves ([202612031856_perception-observables.md](202612031856_perception-observables.md)).

## Scope

- `src/naoqi_bridge/observable.py` — `history`, a per-subscriber buffer with `every`, the gap warning, `set_threadsafe`, `CHANGE_HISTORY`
- `tests/test_observable.py` — the semantics above, both policies on one observable, the gap warning, `set_threadsafe` from a thread and on a closed loop
- `specs/observable.md`, `specs/_index.md` — the surface and semantics

## Steps

1. Replace the one-slot queue per subscriber with a bounded deque and an `asyncio.Event`: capacity `history` for an `every` subscriber, 1 otherwise; a push past capacity drops the oldest and, for an `every` subscriber, counts it.
2. `changes(*, every=False)`; the iterator logs one `WARNING` per gap with the count before yielding on.
3. `wait_for` subscribes with `every=True`.
4. `set_threadsafe(loop, value)`: `loop.call_soon_threadsafe(self.set, value)`.
5. The tests and the spec.

## Verification

`uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`: pass.
