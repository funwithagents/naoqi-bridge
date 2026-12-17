"""Setting the bridge up from an application, as data (specs/setup.md).

Seven functions over the bridge's config document (the object
``NaoqiBridgeConfig.from_dict`` takes): what the config looks like
(``config_schema``), which extras it needs (``required_extras``), what is wrong in it
(``check_config``), what this machine is missing to run it (``check_setup``: libqi, the
extras, Docker and naoqi-sim's images for a sim the bridge may start), preparing one of
them (``prepare``: the images), the choices of a named list (``options``: none), and one
light, real run (``probe``). They implement version 1 of app-setup's module contract
and exchange JSON-compatible data only.

Nothing here imports ``qi``, naoqi-sim or naoqi-viewer at module level, and the bridge
itself never imports this module.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from .config import (
    BACKENDS,
    SIM_EXTRA,
    VIEWER_EXTRA,
    MissingExtraError,
    NaoqiBridgeConfig,
    PerceptionModuleSettings,
    PerceptionSettings,
    StreamSettings,
    ViewerSettings,
)
from .errors import BridgeError

__all__ = [
    "check_config",
    "check_setup",
    "config_schema",
    "options",
    "prepare",
    "probe",
    "required_extras",
]

_DISTRIBUTION = "naoqi-bridge"
# The NAOqi a sim block without its own config runs (specs/sim.md): sim.py's
# DEFAULT_SIM_VERSION, repeated here so the schema-side functions import nothing heavy.
_DEFAULT_SIM_VERSION = "2.1"

# The bridge's blocks, edited as raw JSON and checked by its loader:
# name -> (title, description, advanced).
_RAW_BLOCKS: dict[str, tuple[str, str, bool]] = {
    "robot": (
        "Robot address",
        (
            "Where the real robot is: ip (required for the real backend), port (9559), "
            "connect_timeout_s; as JSON."
        ),
        False,
    ),
    "streams": (
        "Streams",
        (
            "What the robot streams to the bridge: joints (enabled, period_s), audio "
            "(enabled, channel), cameras (top, bottom: enabled, resolution, fps), "
            "depth_camera (a Pepper's); as JSON. Touch is always on."
        ),
        False,
    ),
    "perception": (
        "Perception",
        (
            "Naoqi's perception modules subscribed at start: faces (enabled), people "
            "(enabled); as JSON."
        ),
        False,
    ),
    "awareness": (
        "Basic awareness",
        (
            "Whether the robot turns toward people from the start (enabled), and how: "
            "engagement_mode, tracking_mode; as JSON."
        ),
        False,
    ),
    "sim": (
        "Simulator",
        (
            "The naoqi-sim the sim backend starts or borrows: spawn (auto, always, never) "
            "and naoqi-sim's own config (config: the NAOqi version, its window, its "
            "cameras); as JSON."
        ),
        False,
    ),
    "exclusive": (
        "Exclusive behaviors",
        (
            "Catalog items that play alone: kinds (app, dance, reaction, body_action) and "
            "behaviors by Naoqi name; as JSON."
        ),
        True,
    ),
    "viewer": (
        "Viewer",
        (
            "A naoqi-viewer window mirroring the robot: enabled, and naoqi-viewer's own "
            "config; as JSON."
        ),
        True,
    ),
}

# The imports each extra provides, tried by check_setup.
_EXTRA_IMPORTS: dict[str, tuple[str, ...]] = {
    SIM_EXTRA: ("naoqi_sim", "naoqi_viewer", "cv2"),
    VIEWER_EXTRA: ("naoqi_viewer",),
}
_EXTRA_TITLES = {
    SIM_EXTRA: "Simulator (sim extra)",
    VIEWER_EXTRA: "Viewer (viewer extra)",
}

_QI = "package:qi"
_DOCKER = "docker"
_IMAGES_PREFIX = "images:naoqi-"


# --- config_schema ---------------------------------------------------------------


def _raw_block(name: str) -> dict[str, Any]:
    title, description, advanced = _RAW_BLOCKS[name]
    block: dict[str, Any] = {
        "type": "object",
        "title": title,
        "description": description,
        "additionalProperties": True,
    }
    if advanced:
        block["x-advanced"] = True
    return block


def config_schema() -> dict[str, Any]:
    properties: dict[str, Any] = {
        "backend": {
            "type": "string",
            "title": "Backend",
            "description": "Which robot the bridge drives: a robot on the network "
            "('real', which needs robot.ip), a simulated one naoqi-sim runs in Docker "
            "('sim'), or an offline stand-in that needs nothing ('fake').",
            "enum": list(BACKENDS),
            "default": "fake",
        }
    }
    for name in _RAW_BLOCKS:
        properties[name] = _raw_block(name)
    return {
        "contract": 1,
        "distribution": _DISTRIBUTION,
        "title": "Naoqi robot",
        "schema": {"type": "object", "properties": properties},
    }


# --- required_extras ---------------------------------------------------------------


def _block(config: Any, name: str) -> dict[str, Any]:
    value = config.get(name) if isinstance(config, dict) else None
    return value if isinstance(value, dict) else {}


def _backend(config: Any) -> Any:
    return config.get("backend", "fake") if isinstance(config, dict) else None


def required_extras(config: dict[str, Any]) -> list[str]:
    """The bridge's extras this config needs, read from the deciding fields only;
    anything malformed is ignored (check_config reports it)."""
    backend = _backend(config)
    if backend == "sim":
        return [SIM_EXTRA]  # naoqi-sim brings naoqi-viewer
    if backend == "real" and _block(config, "viewer").get("enabled") is True:
        return [VIEWER_EXTRA]
    return []


# --- check_config ------------------------------------------------------------------

_UNKNOWN_KEY = re.compile(r"unknown key '([^']+)'")


def _pointer(key: str, message: str) -> str:
    """The JSON Pointer of the field an error is about: its key path, else the full
    path an unknown key's message quotes; "" for the document as a whole."""
    if not key:
        unknown = _UNKNOWN_KEY.search(message)
        key = unknown.group(1) if unknown is not None else ""
    if not key or key == "config":
        return ""
    return "/" + "/".join(key.split("."))


def check_config(config: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        NaoqiBridgeConfig.from_dict(config)
    except MissingExtraError:
        return []  # the machine's, not the config's: check_setup says it
    except Exception as exc:  # noqa: BLE001 - every refusal is a problem, never a raise
        message = str(exc) or type(exc).__name__
        key = getattr(exc, "key", "")
        return [
            {
                "path": _pointer(key if isinstance(key, str) else "", message),
                "message": message,
            }
        ]
    return []


# --- check_setup -------------------------------------------------------------------


def _item(
    item_id: str,
    title: str,
    status: str,
    detail: str,
    *,
    preparable: bool = False,
) -> dict[str, Any]:
    return {
        "id": item_id,
        "title": title,
        "status": status,
        "detail": detail,
        "preparable": preparable,
        "required": True,
    }


def _qi_item() -> dict[str, Any]:
    try:
        importlib.import_module("qi")
    except Exception as exc:  # noqa: BLE001 - reported: a broken install is missing too
        return _item(
            _QI,
            "libqi (qi)",
            "missing",
            f"Not usable ({type(exc).__name__}: {exc}). libqi has wheels for macOS "
            "arm64, Linux x86_64 and Windows x64 only; elsewhere the bridge runs the "
            "fake backend only.",
        )
    return _item(_QI, "libqi (qi)", "ready", "Installed.")


def _extra_item(extra: str) -> dict[str, Any]:
    try:
        for name in _EXTRA_IMPORTS[extra]:
            importlib.import_module(name)
    except Exception as exc:  # noqa: BLE001 - reported: a broken install is missing too
        status = "missing"
        detail = f"Not usable ({type(exc).__name__}: {exc}): install {extra}."
    else:
        status, detail = "ready", "Installed."
    return _item(f"extra:{extra}", _EXTRA_TITLES[extra], status, detail)


def _sim_version(config: dict[str, Any]) -> str:
    """The NAOqi version a sim of this config runs: sim.config.naoqi.version, else
    the bridge's default."""
    naoqi = _block(_block(config, "sim").get("config"), "naoqi")
    version = naoqi.get("version")
    return version if isinstance(version, str) else _DEFAULT_SIM_VERSION


def _starts_a_sim(config: dict[str, Any]) -> bool:
    """A sim the bridge may start: the sim backend, and spawn not never."""
    return (
        _backend(config) == "sim"
        and _block(config, "sim").get("spawn", "auto") != "never"
    )


# The two questions asked of naoqi-sim, looked up at call time so a test replaces them.
# Each returns None when ready, else naoqi-sim's reason; a raise is "unknown".


def _docker_problem() -> str | None:
    from naoqi_sim import docker_images
    from naoqi_sim.errors import DockerUnavailableError

    try:
        docker_images.require_docker()
    except DockerUnavailableError as exc:
        return str(exc)
    return None


def _images_problem(version: str) -> str | None:
    from naoqi_sim import docker_images
    from naoqi_sim.errors import ImagesMissingError, ImagesOutdatedError

    try:
        docker_images.check_images(version)
    except (ImagesMissingError, ImagesOutdatedError) as exc:
        return str(exc)
    return None


def _docker_item() -> tuple[dict[str, Any], bool]:
    """Docker's item, and whether it is ready."""
    title = "Docker"
    try:
        problem = _docker_problem()
    except Exception as exc:  # noqa: BLE001 - an upstream change: unknown, not a raise
        return _item(_DOCKER, title, "unknown", f"Could not ask Docker ({exc})."), False
    if problem is not None:
        return _item(_DOCKER, title, "missing", problem), False
    return _item(_DOCKER, title, "ready", "Running."), True


def _images_item(version: str, docker_ready: bool) -> dict[str, Any]:
    item_id = f"{_IMAGES_PREFIX}{version}"
    title = f"NAOqi {version} sim images"
    if not docker_ready:
        return _item(
            item_id,
            title,
            "unknown",
            "Docker is not available, so the images cannot be checked.",
            preparable=True,
        )
    try:
        problem = _images_problem(version)
    except Exception as exc:  # noqa: BLE001 - an upstream change: unknown, not a raise
        return _item(
            item_id, title, "unknown", f"Could not check them ({exc}).", preparable=True
        )
    if problem is not None:
        return _item(
            item_id,
            title,
            "missing",
            f"{problem}. Preparing them fetches and builds them: gigabytes, and tens "
            "of minutes the first time.",
            preparable=True,
        )
    return _item(item_id, title, "ready", "Built and verified.", preparable=True)


def check_setup(
    config: dict[str, Any], *, base_dir: str | None = None
) -> list[dict[str, Any]]:
    """What this machine is missing to run ``config``. The bridge's config names no
    file, so ``base_dir`` is accepted and ignored."""
    del base_dir
    items: list[dict[str, Any]] = []
    if _backend(config) in ("real", "sim"):
        items.append(_qi_item())
    extras = [_extra_item(extra) for extra in required_extras(config)]
    items += extras
    sim_ready = any(
        i["id"] == f"extra:{SIM_EXTRA}" and i["status"] == "ready" for i in extras
    )
    if _starts_a_sim(config) and sim_ready:
        docker, docker_ready = _docker_item()
        items.append(docker)
        items.append(_images_item(_sim_version(config), docker_ready))
    return items


# --- prepare -----------------------------------------------------------------------


class _ProgressHandler(logging.Handler):
    """naoqi-sim's log lines, each forwarded as a progress message."""

    def __init__(self, report: Callable[[str], None]) -> None:
        super().__init__(logging.INFO)
        self._report = report

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._report(record.getMessage())
        except Exception:  # noqa: BLE001 - progress must never break the build
            self.handleError(record)


def _build_images(version: str) -> None:
    """naoqi-sim's fetch, build and verify of one version's images (looked up at call
    time, so a test replaces it)."""
    from naoqi_sim.docker_images import fetch_and_build_images

    asyncio.run(fetch_and_build_images([version]))


def _on_own_thread(work: Callable[[], None], name: str) -> None:
    """Run ``work`` on a thread of its own and wait: ``asyncio.run`` needs a thread
    with no running loop, and the caller may be on a loop's thread. Re-raises."""
    failure: list[BaseException] = []

    def run() -> None:
        try:
            work()
        except BaseException as exc:  # noqa: BLE001 - handed back to the caller
            failure.append(exc)

    worker = threading.Thread(target=run, name=name)
    worker.start()
    worker.join()
    if failure:
        raise failure[0]


def prepare(
    config: dict[str, Any],
    item: str,
    *,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    base_dir: str | None = None,
) -> None:
    """Make one preparable item of this config ready: the sim's images, fetched,
    built and verified. Idempotent; ``ValueError`` for an id that is no preparable
    item of this config; ``BridgeError`` when the build fails."""
    del base_dir

    def report(fraction: float | None, message: str) -> None:
        if on_progress is not None:
            on_progress({"fraction": fraction, "message": message})

    version = _sim_version(config)
    if item != f"{_IMAGES_PREFIX}{version}" or not _starts_a_sim(config):
        raise ValueError(f"{item!r} is not a preparable item of this config")
    _, docker_ready = _docker_item()
    if _images_item(version, docker_ready)["status"] == "ready":
        report(1.0, "Built and verified.")
        return
    report(None, f"Fetching and building the NAOqi {version} images")
    handler = _ProgressHandler(lambda line: report(None, line))
    sim_logger = logging.getLogger("naoqi_sim")
    sim_logger.addHandler(handler)
    previous_level = sim_logger.level
    if sim_logger.getEffectiveLevel() > logging.INFO:
        sim_logger.setLevel(logging.INFO)
    try:
        _on_own_thread(lambda: _build_images(version), "naoqi-bridge-prepare")
    except Exception as exc:
        raise BridgeError(
            f"Could not build the NAOqi {version} images: {exc or type(exc).__name__}"
        ) from exc
    finally:
        sim_logger.removeHandler(handler)
        sim_logger.setLevel(previous_level)
    report(1.0, "Built and verified.")


# --- options -----------------------------------------------------------------------


def options(
    name: str, config: dict[str, Any], *, base_dir: str | None = None
) -> list[dict[str, Any]]:
    """No field of the bridge's config takes its choices from the machine."""
    del name, config, base_dir
    return []


# --- probe -------------------------------------------------------------------------


def _quiet(config: NaoqiBridgeConfig) -> NaoqiBridgeConfig:
    """The config as the probe runs it: nothing that moves the robot, opens a window
    or subscribes a stream; the backend, the robot's address and the sim kept."""
    return replace(
        config,
        streams=StreamSettings(),
        perception=PerceptionSettings(
            faces=PerceptionModuleSettings(enabled=False),
            people=PerceptionModuleSettings(enabled=False),
        ),
        awareness=replace(config.awareness, enabled=False),
        viewer=ViewerSettings(enabled=False, config=config.viewer.config),
    )


_ROBOT_NAMES = {"nao": "a NAO", "pepper": "a Pepper"}


def _connect(config: NaoqiBridgeConfig) -> str:
    """Start a bridge, read which robot it is and its motors, stop; what was read."""
    from .bridge import NaoqiBridge

    async def run() -> str:
        async with NaoqiBridge(config) as bridge:
            info = bridge.robot_info
            awake = await bridge.is_awake()
        robot = _ROBOT_NAMES.get(info.model or "", "an unknown robot")
        body = " ".join(p for p in (info.body_type, info.body_version) if p)
        what = f"{robot} ({body})" if body else robot
        return f"{what}, motors {'on' if awake else 'off'}"

    return asyncio.run(run())


def _probe(config: dict[str, Any]) -> tuple[bool, str]:
    problems = check_config(config)
    if problems:
        first = problems[0]
        where = f" at {first['path']}" if first["path"] else ""
        return False, f"The config has a problem{where}: {first['message']}"
    try:
        loaded = NaoqiBridgeConfig.from_dict(config)
    except MissingExtraError as exc:
        return False, f"Not ready to run: {exc}"
    read: list[str] = []
    try:
        _on_own_thread(
            lambda: read.append(_connect(_quiet(loaded))), "naoqi-bridge-probe"
        )
    except Exception as exc:  # noqa: BLE001 - reported
        reason = str(exc) or type(exc).__name__
        return False, f"Could not connect to the {loaded.backend} robot: {reason}"
    return (
        True,
        f"Connected to the {loaded.backend} robot ({read[0]}), then disconnected.",
    )


def probe(config: dict[str, Any], *, base_dir: str | None = None) -> dict[str, Any]:
    """Start a bridge on a quiet copy of the config, read which robot it drives and
    its motors, stop it. Never raises."""
    del base_dir
    started = time.monotonic()
    try:
        ok, message = _probe(config)
    except Exception as exc:  # noqa: BLE001 - a probe reports, it never raises
        ok, message = False, str(exc) or type(exc).__name__
    return {
        "ok": ok,
        "message": message,
        "duration_s": round(time.monotonic() - started, 3),
    }
