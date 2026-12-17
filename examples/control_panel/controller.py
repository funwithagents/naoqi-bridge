"""The control panel's gradio-free core: one `NaoqiBridge` session on a background event
loop, exposed to synchronous callers (specs/control_panel.md "The controller").

Gradio runs its handlers in worker threads, so the bridge (async, one session that must
outlive every request) lives on a thread of its own with its own asyncio loop. Instant
verbs submit a coroutine there and wait. The spanning verbs (speech, a posture move, the
catalog verbs, a behaviour) block for their whole effect and can be stopped from any
other thread: a stop cancels the task on the loop and waits until the verb has
returned. The bridge stops the effect before re-raising its `CancelledError`, so
"returned" means "stopped on the robot".
"""

from __future__ import annotations

import asyncio
import concurrent.futures as cf
import logging
import math
import threading
import time
from collections import deque
from collections.abc import Coroutine, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Self, cast

import numpy as np
import numpy.typing as npt

from naoqi_bridge import (
    AwarenessReport,
    BridgeError,
    FaceReport,
    NaoqiBridge,
    NaoqiBridgeConfig,
    PeopleReport,
    Person,
    PostureState,
    RobotState,
    TouchEvent,
)
from naoqi_bridge.config import (
    Ability,
    AutonomousLifeState,
    Backend,
    EngagementMode,
    ExclusiveKind,
    TrackingMode,
)
from naoqi_bridge.robot import CAMERAS, Camera

_logger = logging.getLogger(__name__)

Slot = Literal["say", "posture", "dance", "reaction", "body_action", "app", "behavior"]
SLOTS: tuple[Slot, ...] = (
    "say",
    "posture",
    "dance",
    "reaction",
    "body_action",
    "app",
    "behavior",
)

# The mic level decays by this factor per chunk when quieter than the last, so a short
# burst survives until the panel's next 0.5 s refresh (chunks are ~85 ms).
MIC_LEVEL_DECAY = 0.8
# How long a stop waits for the cancelled verbs to return before giving up on them.
STOP_TIMEOUT_S = 10.0
# How many events the panel keeps.
EVENTS = 50
# The depth picture's range: nearer is light, farther dark (millimetres).
DEPTH_NEAR_MM = 300
DEPTH_FAR_MM = 4000
# `draw_faces`: the marker's colour (RGB), the label's plate, the frame height per
# glyph pixel.
FACE_MARKER_RGB = (0, 255, 0)
FACE_LABEL_PLATE_RGB = (0, 0, 0)
FACE_LABEL_SCALE_DIV = 80

# The head's tactile sensors, by their Naoqi key, as the panel names them.
TOUCH_NAMES: Mapping[str, str] = {
    "FrontTactilTouched": "front",
    "MiddleTactilTouched": "middle",
    "RearTactilTouched": "rear",
}
_ROBOT_NAMES = {"nao": "a NAO", "pepper": "a Pepper"}

# A 3x5 bitmap font, enough for a face id label ("#12").
_GLYPHS: dict[str, tuple[str, ...]] = {
    "0": ("###", "#.#", "#.#", "#.#", "###"),
    "1": (".#.", "##.", ".#.", ".#.", "###"),
    "2": ("###", "..#", "###", "#..", "###"),
    "3": ("###", "..#", ".##", "..#", "###"),
    "4": ("#.#", "#.#", "###", "..#", "..#"),
    "5": ("###", "#..", "###", "..#", "###"),
    "6": ("###", "#..", "###", "#.#", "###"),
    "7": ("###", "..#", ".#.", ".#.", ".#."),
    "8": ("###", "#.#", "###", "#.#", "###"),
    "9": ("###", "#.#", "###", "..#", "###"),
    "#": ("#.#", "###", "#.#", "###", "#.#"),
}


@dataclass(frozen=True)
class CatalogItem:
    """One playable item: its id, what the panel shows, whether it plays alone."""

    id: str
    label: str
    exclusive: bool = False


@dataclass(frozen=True)
class Catalog:
    """The robot's catalog, read at start (specs/bridge.md "Behavior catalog")."""

    dances: list[CatalogItem] = field(default_factory=list)
    reactions: list[CatalogItem] = field(default_factory=list)
    body_actions: list[CatalogItem] = field(default_factory=list)
    apps: list[CatalogItem] = field(default_factory=list)


@dataclass(frozen=True)
class ShownFace:
    """A face as the picture shows it: its normalised centre and size."""

    face_id: int
    box: tuple[float, float, float, float]  # x, y (centre), w, h; 0..1 of the frame
    distance: float
    identity: str | None


@dataclass(frozen=True)
class FaceView:
    """The faces of one report, as a camera's picture shows them."""

    active: bool
    camera: str | None  # the camera they were found in
    faces: list[ShownFace]


@dataclass(frozen=True)
class PeopleView:
    """The people present and what awareness does, from one read of each."""

    active: bool
    people: list[Person]
    tracked_person_id: int | None
    engaged_person_id: int | None
    awareness_running: bool
    engagement_mode: str | None
    tracking_mode: str | None


@dataclass
class PanelState:
    """Everything the state table shows, read in one call."""

    backend: str
    robot: str
    motors: str
    posture: str
    awareness: str
    faces: int  # -1 while face detection is off
    people: int  # -1 while people perception is off
    touch: dict[str, bool]
    running: list[str]
    busy: list[str]
    mic_level: float
    mic_sample_rate: int | None


@dataclass
class _InFlight:
    """A spanning verb in progress: the caller-side future (set once submitted) and,
    once the coroutine has started on the loop, the task to cancel."""

    future: cf.Future[bool] | None = None
    task: asyncio.Task[bool] | None = None


class ControlPanelController:
    """Owns one ``NaoqiBridge`` session on a background loop; a sync facade over it.

    ``start()`` brings the session up (blocking until it runs, or re-raising what
    bring-up raised); ``stop()`` stops every verb in flight, stops the session and joins
    the thread. ``with controller:`` does both.
    """

    def __init__(self, config: NaoqiBridgeConfig | Backend = "fake") -> None:
        self._bridge = NaoqiBridge(config)
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._loop_ready = threading.Event()
        self._ready: cf.Future[None] | None = None
        self._in_flight: dict[Slot, list[_InFlight]] = {slot: [] for slot in SLOTS}
        self._in_flight_lock = threading.Lock()
        self._mic_level = 0.0
        self._catalog = Catalog()
        self._behavior_names: dict[str, str] = {}  # catalog id -> Naoqi behavior name
        self._touch: dict[str, bool] = dict.fromkeys(TOUCH_NAMES.values(), False)
        self._events: deque[str] = deque(maxlen=EVENTS)
        self._events_lock = threading.Lock()  # appended on the loop, read by handlers

    # --- lifecycle -----------------------------------------------------------------

    @property
    def bridge(self) -> NaoqiBridge:
        """The bridge this controller drives (its config is readable at any time)."""
        return self._bridge

    @property
    def running(self) -> bool:
        """Whether the session runs and takes verbs."""
        ready = self._ready
        return (
            ready is not None
            and ready.done()
            and ready.exception() is None
            and self._thread is not None
            and self._thread.is_alive()
        )

    def start(self, *, timeout: float | None = None) -> None:
        """Bring the session up; returns once it runs, re-raises what bring-up raised.

        ``timeout`` (seconds) bounds the wait: on expiry the bring-up is cancelled, the
        bridge unwinds what it had started, and ``TimeoutError`` is raised.
        """
        if self._thread is not None:
            raise BridgeError("the controller is already started")
        self._ready = cf.Future()
        self._loop_ready.clear()
        self._thread = threading.Thread(
            target=self._run, name="control-panel-bridge", daemon=True
        )
        self._thread.start()
        try:
            self._ready.result(timeout)
        except cf.TimeoutError:
            self.stop()
            raise TimeoutError(
                f"the robot session did not come up within {timeout} s"
            ) from None
        except BaseException:
            self._thread.join()
            self._reset()
            raise

    def stop(self) -> None:
        """Stop the verbs in flight, stop the session, and join the loop thread."""
        thread = self._thread
        if thread is None:
            return
        self._loop_ready.wait()
        loop, task, stop_event = self._loop, self._main_task, self._stop_event
        assert loop is not None and task is not None and stop_event is not None
        for slot in SLOTS:
            self._stop_slot(slot)
        ready = self._ready
        if ready is not None and not ready.done():
            # Still in bring-up: cancel it (specs/bridge.md "Cancellation").
            loop.call_soon_threadsafe(task.cancel)
        else:
            loop.call_soon_threadsafe(stop_event.set)
        thread.join()
        self._reset()

    def _reset(self) -> None:
        self._thread = None
        self._loop = None
        self._main_task = None
        self._stop_event = None

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def _run(self) -> None:
        asyncio.run(self._main())

    async def _main(self) -> None:
        ready = self._ready
        assert ready is not None
        self._loop = asyncio.get_running_loop()
        self._main_task = asyncio.current_task()
        self._stop_event = asyncio.Event()
        self._loop_ready.set()
        try:
            bridge = self._bridge
            await bridge.start()
            try:
                self._catalog = self._read_catalog(bridge)
                bridge.on_touch.subscribe(self._on_touch)
                followers = [
                    asyncio.create_task(self._people_events(bridge)),
                    asyncio.create_task(self._awareness_events(bridge)),
                    asyncio.create_task(self._posture_events(bridge)),
                ]
                if bridge.config.streams.audio.enabled:
                    followers.append(asyncio.create_task(self._mic_meter(bridge)))
                ready.set_result(None)
                try:
                    await self._stop_event.wait()
                finally:
                    bridge.on_touch.unsubscribe(self._on_touch)
                    for follower in followers:
                        follower.cancel()
                    for follower in followers:
                        with suppress(BaseException):
                            await follower
            finally:
                await bridge.stop()
        except BaseException as exc:
            if not ready.done():
                ready.set_exception(exc)
                return
            _logger.exception("the robot session ended with an error")
        finally:
            self._mic_level = 0.0

    def _read_catalog(self, bridge: NaoqiBridge) -> Catalog:
        """The catalog, each item marked when it plays alone."""

        def items(kind: ExclusiveKind, behaviors: Sequence[Any]) -> list[CatalogItem]:
            found = []
            for b in behaviors:
                self._behavior_names[f"{kind}:{b.id}"] = b.behavior_name
                found.append(
                    CatalogItem(
                        b.id,
                        b.localized_name.en_US or b.id,
                        bridge.is_exclusive(kind, b.id),
                    )
                )
            return found

        return Catalog(
            dances=items("dance", bridge.get_dance_behaviors()),
            reactions=[
                CatalogItem(t, t, bridge.is_exclusive("reaction", t))
                for t in bridge.get_expressive_reaction_types()
            ],
            body_actions=items("body_action", bridge.get_body_action_behaviors()),
            apps=items("app", bridge.get_app_behaviors()),
        )

    # --- the meters and the events ----------------------------------------------------

    async def _mic_meter(self, bridge: NaoqiBridge) -> None:
        """Keep :attr:`mic_level` from the microphone (specs/control_panel.md)."""
        try:
            rate = bridge.mic.sample_rate
            async for chunk in bridge.audio_input():
                pcm = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768.0
                rms = float(np.sqrt(np.mean(np.square(pcm)))) if pcm.size else 0.0
                self._mic_level = max(rms, self._mic_level * MIC_LEVEL_DECAY)
                # Half the chunk's duration: drains faster than real time on a live
                # backend, and stops a backend that always has a chunk from spinning.
                await asyncio.sleep(0.5 * pcm.size / rate)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a dead meter must not end the panel
            _logger.warning("the mic meter stopped: %s", exc)
            self._mic_level = 0.0

    def _event(self, message: str) -> None:
        now = time.time()
        stamp = time.strftime("%H:%M:%S", time.localtime(now))
        with self._events_lock:
            self._events.appendleft(f"{stamp}.{int(now % 1 * 1000):03d}  {message}")

    def _on_touch(self, event: TouchEvent) -> None:
        name = TOUCH_NAMES.get(event.part)
        if name is not None:
            self._touch[name] = event.touched
        self._event(describe_touch(event))

    async def _people_events(self, bridge: NaoqiBridge) -> None:
        previous = bridge.people.value
        async for report in bridge.people.changes(every=True):
            for line in describe_people_change(previous, report):
                self._event(line)
            previous = report

    async def _awareness_events(self, bridge: NaoqiBridge) -> None:
        previous = bridge.awareness.value
        async for report in bridge.awareness.changes(every=True):
            for line in describe_awareness_change(previous, report):
                self._event(line)
            previous = report

    async def _posture_events(self, bridge: NaoqiBridge) -> None:
        previous = bridge.posture.value
        async for state in bridge.posture.changes(every=True):
            for line in describe_posture_change(previous, state):
                self._event(line)
            previous = state

    # --- submitting to the loop ------------------------------------------------------

    def _require_loop(self) -> asyncio.AbstractEventLoop:
        if not self.running or self._loop is None:
            raise BridgeError("the controller is not running (call start() first)")
        return self._loop

    def _call[T](self, coro: Coroutine[Any, Any, T]) -> T:
        """Run an instant verb on the loop and return its result (or raise its error)."""
        try:
            loop = self._require_loop()
        except BridgeError:
            coro.close()
            raise
        return asyncio.run_coroutine_threadsafe(coro, loop).result()

    def _run_spanning(self, slot: Slot, coro: Coroutine[Any, Any, None]) -> bool:
        """Run a spanning verb to its end; ``False`` if a stop cancelled it."""
        try:
            loop = self._require_loop()
        except BridgeError:
            coro.close()
            raise
        entry = _InFlight()

        async def guarded() -> bool:
            entry.task = asyncio.current_task()
            try:
                await coro
            except asyncio.CancelledError:
                # The verb has already stopped its effect (specs/bridge.md
                # "Cancellation"): report the stop, not the cancel.
                return False
            return True

        with self._in_flight_lock:
            self._in_flight[slot].append(entry)
        try:
            entry.future = asyncio.run_coroutine_threadsafe(guarded(), loop)
            try:
                return entry.future.result()
            except cf.CancelledError:
                return False  # cancelled before the coroutine ever started
        finally:
            with self._in_flight_lock:
                self._in_flight[slot].remove(entry)

    def _stop_slot(self, slot: Slot) -> int:
        """Cancel every verb in ``slot`` and wait for them to return; how many stopped."""
        with self._in_flight_lock:
            entries = list(self._in_flight[slot])
        loop = self._loop
        if not entries or loop is None:
            return 0
        for entry in entries:
            if entry.task is not None:
                loop.call_soon_threadsafe(entry.task.cancel)
            elif entry.future is not None:
                entry.future.cancel()
        # A verb's future completes once its guarded coroutine has returned, i.e. once
        # the bridge has stopped the effect: waiting on it is the stop's guarantee.
        futures = [entry.future for entry in entries if entry.future is not None]
        _, pending = cf.wait(futures, timeout=STOP_TIMEOUT_S)
        if pending:
            _logger.warning(
                "%d %s verb(s) did not stop within %s s",
                len(pending),
                slot,
                STOP_TIMEOUT_S,
            )
        return len(entries)

    @property
    def busy(self) -> list[str]:
        """The slots that hold a spanning verb."""
        with self._in_flight_lock:
            return [slot for slot in SLOTS if self._in_flight[slot]]

    # --- state ------------------------------------------------------------------

    @property
    def catalog(self) -> Catalog:
        """The catalog read at start (empty before)."""
        return self._catalog

    @property
    def mic_level(self) -> float:
        """The mic meter's current level, 0-1."""
        return self._mic_level

    def robot_line(self) -> str:
        """Which robot the session drives, as a line: 'a NAO (Nao 5.0.0)'."""
        info = self._bridge.robot_info
        robot = _ROBOT_NAMES.get(info.model or "", "an unknown robot")
        body = " ".join(p for p in (info.body_type, info.body_version) if p)
        return f"{robot} ({body})" if body else robot

    def postures(self) -> tuple[str, ...]:
        """The postures the robot named at start (empty when it named none)."""
        return self._bridge.robot_info.postures

    def snapshot(self) -> PanelState:
        bridge = self._bridge
        try:
            motors = "on" if self.is_awake() else "off"
        except BridgeError as exc:
            motors = f"error: {exc}"
        faces = bridge.faces.value
        people = bridge.people.value
        audio = bridge.config.streams.audio.enabled
        return PanelState(
            backend=bridge.backend,
            robot=self.robot_line(),
            motors=motors,
            posture=posture_text(bridge.posture.value),
            awareness=awareness_text(bridge.awareness.value),
            faces=len(faces.faces) if faces.active else -1,
            people=len(people.people) if people.active else -1,
            touch=dict(self._touch),
            running=self.running_items(),
            busy=self.busy,
            mic_level=self._mic_level,
            mic_sample_rate=bridge.mic.sample_rate if audio else None,
        )

    def running_items(self) -> list[str]:
        """What the bridge says is playing: the catalog items by kind, then any other
        behaviour by its Naoqi name."""
        bridge = self._bridge
        items = [f"dance {i}" for i in bridge.current_dances]
        reactions = bridge.current_expressive_reactions
        items += [f"reaction {t}" for t in reactions]
        items += [f"body action {i}" for i in bridge.current_body_actions]
        items += [f"app {i}" for i in bridge.current_apps]
        catalog_names = set(reactions.values())
        for kind, ids in (
            ("dance", bridge.current_dances),
            ("body_action", bridge.current_body_actions),
            ("app", bridge.current_apps),
        ):
            catalog_names |= {self._behavior_names.get(f"{kind}:{i}", "") for i in ids}
        items += [
            f"behavior {name}"
            for name in bridge.current_behaviors
            if name not in catalog_names
        ]
        return items

    @property
    def cameras(self) -> list[str]:
        """What the picture can show: each enabled colour camera, then the depth."""
        streams = self._bridge.config.streams
        shown: list[str] = [c for c in CAMERAS if getattr(streams.cameras, c).enabled]
        if streams.depth_camera.enabled:
            shown.append("depth")
        return shown

    def camera_frame_rgb(self, camera: str) -> npt.NDArray[np.uint8] | None:
        """The newest frame of a colour camera, as an RGB copy; ``None`` before one."""
        feed = self._bridge.cameras.get(cast(Camera, camera))
        if feed is None:
            raise BridgeError(f"the {camera} camera is not streamed")
        frame = feed.latest()
        if frame is None:
            return None
        return np.ascontiguousarray(frame.image[:, :, ::-1])

    def camera_fov(self, camera: str) -> tuple[float, float] | None:
        feed = self._bridge.cameras.get(cast(Camera, camera))
        frame = feed.latest() if feed is not None else None
        return frame.fov if frame is not None else None

    def depth_frame_rgb(self) -> npt.NDArray[np.uint8] | None:
        """The newest depth frame as a grey picture: near light, far dark, no reading
        black; ``None`` before one."""
        frame = self._bridge.depth_camera.latest()
        if frame is None:
            return None
        return depth_to_rgb(frame.depth)

    def face_view(self, camera: str | None = None) -> FaceView:
        """The faces of one report, boxed through ``camera``'s field of view; faces
        found in another camera are left out."""
        report: FaceReport = self._bridge.faces.value
        if not report.active:
            return FaceView(False, None, [])
        found_in = report.camera
        if camera is not None and found_in is not None and found_in != camera:
            return FaceView(True, found_in, [])
        fov = self.camera_fov(camera or found_in or "top")
        return FaceView(True, found_in, shown_faces(report, fov))

    def people_view(self) -> PeopleView:
        people: PeopleReport = self._bridge.people.value
        awareness: AwarenessReport = self._bridge.awareness.value
        return PeopleView(
            active=people.active,
            people=list(people.people),
            tracked_person_id=awareness.tracked_person_id,
            engaged_person_id=awareness.engaged_person_id,
            awareness_running=awareness.running,
            engagement_mode=awareness.engagement_mode,
            tracking_mode=awareness.tracking_mode,
        )

    def joints(self) -> list[tuple[str, float]]:
        """The newest joints sample, in degrees; empty with the stream off."""
        sample = self._bridge.joints.value
        if sample is None:
            return []
        return [
            (name, math.degrees(angle))
            for name, angle in zip(sample.names, sample.angles, strict=False)
        ]

    def events(self) -> list[str]:
        """The panel's events, newest first."""
        with self._events_lock:
            return list(self._events)

    # --- instant verbs ------------------------------------------------------------

    def is_awake(self) -> bool:
        return self._call(self._bridge.is_awake())

    def wake_up(self) -> None:
        self._call(self._bridge.wake_up())

    def rest(self) -> None:
        self._call(self._bridge.rest())

    def set_language(self, language: str) -> None:
        self._call(self._bridge.set_tts_language(language))

    def set_eyes(self, color: str) -> None:
        self._call(self._bridge.change_eyes_color(color))

    def set_breathing(self, enabled: bool, chain: str) -> None:
        self._call(self._bridge.set_breathing_enabled(enabled, chain))

    def start_awareness(
        self,
        engagement_mode: str,
        tracking_mode: str,
        person_id: int | None = None,
    ) -> None:
        self._call(
            self._bridge.start_awareness(
                engagement_mode=cast(EngagementMode, engagement_mode),
                tracking_mode=cast(TrackingMode, tracking_mode),
                person_id=person_id,
            )
        )

    def stop_awareness(self) -> None:
        self._call(self._bridge.stop_awareness())

    def set_face_detection(self, enabled: bool) -> None:
        self._call(self._bridge.set_face_detection(enabled))

    def read_state(self) -> RobotState:
        return self._call(self._bridge.read_state())

    def set_volume(self, volume: int) -> None:
        self._call(self._bridge.set_volume(volume))

    def set_autonomous_life(self, state: str) -> None:
        self._call(self._bridge.set_autonomous_life(cast(AutonomousLifeState, state)))

    def set_autonomous_ability(self, ability: str, enabled: bool) -> None:
        self._call(self._bridge.set_autonomous_ability(cast(Ability, ability), enabled))

    def set_people_perception(self, enabled: bool) -> None:
        self._call(self._bridge.set_people_perception(enabled))

    # --- spanning verbs -----------------------------------------------------------

    def say(self, text: str) -> bool:
        return self._run_spanning("say", self._bridge.say(text))

    def stop_saying(self) -> int:
        return self._stop_slot("say")

    def stand_up(self) -> bool:
        return self._run_spanning("posture", self._bridge.stand_up())

    def sit_down(self) -> bool:
        return self._run_spanning("posture", self._bridge.sit_down())

    def stop_posture(self) -> int:
        return self._stop_slot("posture")

    def dance(self, dance_id: str) -> bool:
        return self._run_spanning("dance", self._bridge.dance(dance_id))

    def stop_dance(self) -> int:
        return self._stop_slot("dance")

    def expressive_reaction(self, reaction_type: str) -> bool:
        return self._run_spanning(
            "reaction", self._bridge.expressive_reaction(reaction_type)
        )

    def stop_reaction(self) -> int:
        return self._stop_slot("reaction")

    def body_action(self, body_action_id: str) -> bool:
        return self._run_spanning(
            "body_action", self._bridge.body_action(body_action_id)
        )

    def stop_body_action(self) -> int:
        return self._stop_slot("body_action")

    def run_app(self, app_id: str) -> bool:
        return self._run_spanning("app", self._bridge.run_app(app_id))

    def stop_app(self) -> int:
        return self._stop_slot("app")

    def run_behavior(self, name: str) -> bool:
        return self._run_spanning("behavior", self._bridge.run_behavior(name))

    def stop_behavior(self) -> int:
        return self._stop_slot("behavior")


# --- pure functions: the texts --------------------------------------------------------


def posture_text(state: PostureState | None) -> str:
    """The posture as the state table shows it: 'Stand (Standing)', with '→ Sit' while
    a bridge move is under way; '—' when unknown."""
    if state is None:
        return "—"
    text = f"{state.posture} ({state.family})"
    if state.moving:
        text += f" → {state.moving_to}" if state.moving_to else " → moving"
    return text


def awareness_text(report: AwarenessReport) -> str:
    """Basic awareness as a line: 'off', or its modes and whom it follows."""
    if not report.running:
        return "off"
    following = (
        f"following #{report.tracked_person_id}"
        if report.tracked_person_id is not None
        else "following nobody"
    )
    return f"{following} ({report.engagement_mode}, {report.tracking_mode})"


def _switch(value: bool | None) -> str:
    return "—" if value is None else ("on" if value else "off")


def state_markdown(state: RobotState) -> str:
    """``read_state()`` as a two-column Markdown table: a field NAOqi couldn't read, or
    an ability the robot lacks, shows as '—'."""
    awareness = state.awareness
    rows = [
        ("Autonomous Life", state.autonomous_life or "—"),
        ("motors", _switch(state.awake)),
        (
            "posture",
            f"{state.posture} ({state.posture_family})" if state.posture else "—",
        ),
        (
            "breathing",
            ", ".join(f"{k} {_switch(v)}" for k, v in state.breathing.items()) or "—",
        ),
        (
            "awareness",
            "—"
            if awareness is None
            else (
                f"on ({awareness.engagement_mode}, {awareness.tracking_mode})"
                if awareness.running
                else "off"
            ),
        ),
        (
            "abilities",
            ", ".join(f"{k} {_switch(v)}" for k, v in state.abilities.items()) or "—",
        ),
        ("eyes", state.leds.get("eyes") or "— (not set by the bridge)"),
        ("language", state.language or "—"),
        ("volume", "—" if state.volume is None else str(state.volume)),
    ]
    return "\n".join(
        ["| | |", "|---|---|", *(f"| **{name}** | {value} |" for name, value in rows)]
    )


def describe_touch(event: TouchEvent) -> str:
    name = TOUCH_NAMES.get(event.part, event.part)
    return f"head {name} {'touched' if event.touched else 'released'}"


def describe_people_change(previous: PeopleReport, report: PeopleReport) -> list[str]:
    """The lines a new people report adds to the events."""
    lines: list[str] = []
    if report.active != previous.active:
        lines.append(f"people perception {'on' if report.active else 'off'}")
    lines += [f"#{person_id} arrived" for person_id in report.arrived]
    lines += [f"#{d.person_id} left ({d.reason})" for d in report.left]
    by_id = {p.person_id: p for p in report.people}
    for person_id in report.identified:
        person = by_id.get(person_id)
        who = person.identity if person is not None and person.identity else "?"
        lines.append(f"#{person_id} identified as {who}")
    return lines


def describe_awareness_change(
    previous: AwarenessReport, report: AwarenessReport
) -> list[str]:
    """The lines a new awareness report adds to the events."""
    lines: list[str] = []
    if report.running != previous.running or (
        report.running
        and (report.engagement_mode, report.tracking_mode)
        != (previous.engagement_mode, previous.tracking_mode)
    ):
        lines.append(
            f"awareness on ({report.engagement_mode}, {report.tracking_mode})"
            if report.running
            else "awareness off"
        )
    if report.engaged_person_id != previous.engaged_person_id:
        lines.append(
            f"engaged #{report.engaged_person_id}"
            if report.engaged_person_id is not None
            else "engagement ended"
        )
    if report.tracked_person_id != previous.tracked_person_id:
        lines.append(
            f"awareness follows #{report.tracked_person_id}"
            if report.tracked_person_id is not None
            else "awareness follows nobody"
        )
    return lines


def describe_posture_change(
    previous: PostureState | None, state: PostureState | None
) -> list[str]:
    """The lines a new posture state adds to the events: a move starting, and the
    posture it settles on."""
    if state is None:
        return []
    lines: list[str] = []
    was_moving = previous is not None and previous.moving
    moved_to = previous.moving_to if previous is not None else None
    if state.moving and (not was_moving or moved_to != state.moving_to):
        lines.append(f"moving to {state.moving_to}" if state.moving_to else "moving")
    settled = not state.moving and (
        was_moving
        or previous is None
        or (previous.posture, previous.family) != (state.posture, state.family)
    )
    if settled:
        lines.append(f"posture {state.posture} ({state.family})")
    return lines


# --- pure functions: the pictures -----------------------------------------------------


def shown_faces(report: FaceReport, fov: tuple[float, float] | None) -> list[ShownFace]:
    """Each face's box in the picture, projected from Naoqi's angles through the
    frame's field of view (alpha + left, beta + down); none without a field of view."""
    if fov is None:
        return []
    hfov, vfov = fov
    return [
        ShownFace(
            face.face_id,
            (
                0.5 - face.alpha / hfov,
                0.5 + face.beta / vfov,
                face.size_x / hfov,
                face.size_y / vfov,
            ),
            face.distance,
            face.identity,
        )
        for face in report.faces
    ]


def mirrored(faces: Sequence[ShownFace]) -> list[ShownFace]:
    """The boxes of a picture flipped left to right: each centre mirrored about the
    middle, the size kept."""
    return [replace(face, box=(1.0 - face.box[0], *face.box[1:])) for face in faces]


def depth_to_rgb(depth: npt.NDArray[np.uint16]) -> npt.NDArray[np.uint8]:
    """Millimetres to a grey RGB picture: DEPTH_NEAR_MM light, DEPTH_FAR_MM dark, 0
    (no reading) black."""
    mm = depth.astype(np.float32)
    span = DEPTH_FAR_MM - DEPTH_NEAR_MM
    level = 40.0 + 215.0 * np.clip((DEPTH_FAR_MM - mm) / span, 0.0, 1.0)
    grey = np.where(depth == 0, 0.0, level).astype(np.uint8)
    return np.repeat(grey[:, :, None], 3, axis=2)


def draw_faces(
    frame: npt.NDArray[np.uint8], faces: Sequence[ShownFace]
) -> npt.NDArray[np.uint8]:
    """A copy of an RGB frame with a rectangle on each face's box and its '#id' above
    it (below when there is no room)."""
    out = frame.copy()
    height, width = out.shape[:2]
    thickness = max(1, height // 120)
    color = np.array(FACE_MARKER_RGB, np.uint8)
    for face in faces:
        cx, cy, w, h = face.box
        left = round((cx - w / 2) * width)
        right = round((cx + w / 2) * width)
        top = round((cy - h / 2) * height)
        bottom = round((cy + h / 2) * height)
        x0, x1 = max(left, 0), min(right, width)
        y0, y1 = max(top, 0), min(bottom, height)
        if x0 >= x1 or y0 >= y1:
            continue  # outside the picture
        for y in (top, bottom - thickness):
            if 0 <= y < height:
                out[max(y, 0) : min(y + thickness, height), x0:x1] = color
        for x in (left, right - thickness):
            if 0 <= x < width:
                out[y0:y1, max(x, 0) : min(x + thickness, width)] = color
        _stamp_label(out, f"#{face.face_id}", x0, top, bottom)
    return out


def _stamp_label(
    frame: npt.NDArray[np.uint8], text: str, left: int, top: int, bottom: int
) -> None:
    """Stamp ``text`` in the 3x5 font on a plate above ``top``, else below ``bottom``."""
    height, width = frame.shape[:2]
    scale = max(1, height // FACE_LABEL_SCALE_DIV)
    glyph_w, glyph_h = 3 * scale, 5 * scale
    pad = scale
    plate_w = len(text) * (glyph_w + scale) - scale + 2 * pad
    plate_h = glyph_h + 2 * pad
    y = top - plate_h - scale
    if y < 0:
        y = bottom + scale
    if y + plate_h > height:
        return  # no room above or below
    x = min(max(left, 0), max(width - plate_w, 0))
    frame[y : y + plate_h, x : min(x + plate_w, width)] = FACE_LABEL_PLATE_RGB
    pen = x + pad
    for char in text:
        rows = _GLYPHS.get(char)
        if rows is None:
            continue
        for r, row in enumerate(rows):
            for c, cell in enumerate(row):
                if cell != "#":
                    continue
                gy = y + pad + r * scale
                gx = pen + c * scale
                frame[gy : gy + scale, gx : min(gx + scale, width)] = FACE_MARKER_RGB
        pen += glyph_w + scale
