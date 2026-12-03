---
code:
  - src/naoqi_bridge/observable.py
tests:
  - tests/test_observable.py
---

# Observable (`observable.py`)

**Status:** Implemented

## Purpose

`Observable[T]` is a value a caller can read directly and also subscribe to: `value` for the current state, `changes()` to be woken when a new value is published. The bridge uses it for **states**: `bridge.posture` and `bridge.joints` ([bridge.md](bridge.md)), the camera feeds ([camera.md](camera.md)) and the perception observables ([perception.md](perception.md)).

It fills the gap between the bridge's other two shapes. A read-only property has to be polled. A stream (like `audio_input()`, [microphone.md](microphone.md)) delivers every item, so a slow consumer falls behind. A pose should be readable at any moment *and* push its updates, without polling and without a backlog.

## Core concepts / Decided

### The surface

```python
class Observable[T]:
    def __init__(self, initial: T, *, history: int = 1) -> None: ...
    @property
    def value(self) -> T: ...                              # the current value; no await
    @property
    def history(self) -> int: ...                          # how far behind a subscriber may fall
    def changes(self, *, every: bool = False) -> AsyncIterator[T]: ...
                                                           # yields published values from now on:
                                                           # the newest (default), or each in order
    async def wait_for(self, predicate: Callable[[T], bool]) -> T: ...  # the current value if it
                                                           # matches, else the first published one that does
    def set(self, value: T) -> None: ...                   # replace and publish
    def update(self, value: T) -> None: ...                # replace silently (no wake-up)
    def set_threadsafe(self, loop: asyncio.AbstractEventLoop, value: T) -> None: ...
                                                           # set, from another thread, through loop

CHANGE_HISTORY = 64                                        # the history of the bridge's perception observables
```

### Semantics

- **Read any time, subscribe from the event loop.** `value` is a plain attribute read, from any thread. `changes()` is an async iterator: each subscriber has its own buffer of pending values, created when the iterator is first driven and removed when it closes, so a subscriber only sees values published after it subscribed. Nothing ever blocks the producer, and a slow subscriber costs no other.
- **Two policies, split between the owner and the subscriber.** The owner knows what a value costs to keep and whether skipping one loses anything; the subscriber knows what it does with the values.
  - **The owner sets the history** at construction (`history`, at least 1, default 1): how many published values a subscriber may fall behind by. A whole state published a few times a minute (who is in front of the robot) gets a history; a value that is costly to hold or useless once superseded (a camera frame, a joints sample) keeps 1.
  - **The subscriber chooses how it reads.** `changes()`, the default, yields the **newest** published value whenever it comes back: one that keeps up sees every value, one that falls behind skips to the latest, never a backlog. `changes(every=True)` yields **every** published value in order, up to the owner's history: a client that counts or records events (an arrival, a departure) misses none. A subscriber further behind than the history loses the oldest values it had not read; the gap is logged at `WARNING` with the number lost, once per gap, and costs no other subscriber.
  - With `history=1`, `every=True` reads the same as the default.
- **One value per iteration**, either way: `every` changes which values are yielded, not their type.
- **Cancellation.** Cancelling the task blocked in `async for` ends the iteration promptly and detaches that subscriber ([bridge.md](bridge.md) "Cancellation"). The others keep being served.
- **Producers publish on the loop.** `set` and `update` run on the event-loop thread and raise `RuntimeError` elsewhere (no running loop). A producer on another thread (a Naoqi callback) calls `set_threadsafe(loop, value)`, which queues the `set` on that loop (`call_soon_threadsafe`) and raises `RuntimeError` on a closed loop, the producer's to handle. Subscribers are woken in publication order, and `value` changes on the loop's thread, a hop after the call.
- **The owner decides what counts as a change.** It's not decided by equality: `update` replaces the value for readers, and `set` also wakes subscribers. The joints task `set`s every sample, since a new pose sample is the change ([bridge.md](bridge.md)); the perception observables `set` on a change of who is there and `update` otherwise ([perception.md](perception.md)).
- **`wait_for`** returns `value` at once if the predicate already holds, otherwise the first published value that does. It reads every published value within the history (`every=True`), so a matching value followed by a non-matching one within the same loop step is still found.
- **The bridge's observables.** `bridge.posture`, `bridge.joints` and the camera feeds keep a history of 1: each value supersedes the last. `bridge.faces`, `bridge.people` and `bridge.awareness` are published on meaningful changes only, a few a minute, so they keep `CHANGE_HISTORY = 64` values: a client subscribed with `every=True` reads each change in order through any slow step of its own.
- **Lifetime.** An observable belongs to the object that exposes it (`bridge.joints` belongs to the bridge) and outlives that object's sessions. A caller can keep iterating across sessions; a published value tells it the state reset.

### Testable without a robot

It's pure asyncio, so `tests/` pin it directly:
- reading the initial and latest value; `set` wakes subscribers and `update` doesn't;
- every subscriber receives every published value when it keeps up, the latest of a burst when it doesn't (default), every value of a burst in order with `every=True`, the newest only with `every=True` on a history of 1;
- a burst longer than the history loses its oldest values, with one `WARNING` naming the count, and the subscriber reads on; a default subscriber and an `every` one on the same observable each served by its own policy; a history below 1 refused;
- a cancelled subscriber detaches, and later publications still work;
- `wait_for`, both ways, and finding a matching value published just before a non-matching one;
- `set` from a plain thread raises; `set_threadsafe` from one publishes on the loop and raises on a closed loop.

## Open questions

1. ~~**Thread-safe producers.**~~ Decided with the perception observables, whose producers are Naoqi's callback threads: `set_threadsafe(loop, value)` ("Semantics").
