# Awareness: the engagement ends with the person

**Status:** Done

Implements [perception.md](../specs/perception.md) ("Basic awareness", whom it follows): `AwarenessReport.engaged_person_id` turns `None` once the person engaged leaves `bridge.people` (`"left"` or `"reset"`), or once awareness, having followed them, follows someone else. On a Nao a person moving in front of the robot comes back under a new id within seconds, and the report kept the forgotten id as the one engaged. It also records the spec's open questions the Nao answered (a face's id is not its person's, `FaceDetected`'s cadence, `engagePerson`'s answer). It deliberately leaves out re-engaging the person's new id, which NAOqi does not link to the old one.

## Scope

- `src/naoqi_bridge/perception.py` — the engagement ended by a departure in `_apply_people` and by `HumanTracked` naming someone else once the person engaged was followed
- `tests/test_perception.py` — the person engaged leaving; awareness moving on, an earlier choice's event not ending it; the people switch off keeping it
- `specs/perception.md`, `docs/reference/api.md` — the rule; the Nao's measurements in the open questions

## Steps

1. `Perception` keeps whether awareness has followed the person engaged since the request (set by `refresh_awareness`, raised by a `HumanTracked` naming them).
2. A read whose departures (`"left"`, `"reset"`) include the person engaged publishes the report with `engaged_person_id` `None`; `"stopped"` departures don't go through it.
3. A `HumanTracked` with another id, once the person engaged was followed, publishes `None` for them with the new person followed.
4. The fast tests, the spec and the API reference.

## Verification

- `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`: pass.
- On a Nao (NAOqi 2.1.4.13): the measurements recorded in the spec's open questions 1, 2 and 6, from a guided session (awake, awareness running, a person leaving and coming back, then engaged in `FullyEngaged`) run before this change; the engaged person going stale in that session is what this plan fixes.
