"""The setup contract (specs/setup.md): naoqi_bridge.setup's seven functions, on dicts,
with Docker and naoqi-sim's images behind seams; and app-setup's conformance check over
every config document the repo ships."""

from __future__ import annotations

import json
import logging
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip(
    "app_setup"
)  # the demo group (`uv sync --no-group demo` leaves it out)

from app_setup.contract import check_contract, parse_description

from naoqi_bridge import BridgeError, setup
from naoqi_bridge.fake_robot import FakeNaoqiRobot

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def _shipped_configs() -> list[dict[str, Any]]:
    """Every bridge config document the repo ships: each profile of examples/configs/,
    and the `bridge` block of each server config in examples/server_configs/."""
    documents = []
    for path in sorted(EXAMPLES.glob("*configs/*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        documents.append(data.get("bridge", data))
    return documents


def test_the_contract_holds_over_every_shipped_config() -> None:
    check_contract(setup, _shipped_configs())


def test_every_shipped_config_is_accepted() -> None:
    assert [setup.check_config(c) for c in _shipped_configs()] == [
        [] for _ in _shipped_configs()
    ]


# region config_schema


def test_the_schema_has_the_backend_field_and_the_blocks_as_raw_json() -> None:
    described = setup.config_schema()
    assert (described["contract"], described["distribution"]) == (1, "naoqi-bridge")
    properties = described["schema"]["properties"]
    assert properties["backend"]["enum"] == ["real", "fake", "sim"]
    assert properties["backend"]["default"] == "fake"
    assert set(properties) == {
        "backend",
        "robot",
        "streams",
        "perception",
        "state",
        "sim",
        "exclusive",
        "viewer",
    }
    advanced = {n for n, p in properties.items() if p.get("x-advanced")}
    assert advanced == {"exclusive", "viewer"}
    parse_description(described)  # inside the contract's subset
    assert setup.config_schema() == described


def test_every_top_level_key_the_loader_takes_is_in_the_schema() -> None:
    from naoqi_bridge.config import NaoqiBridgeConfig

    fields = set(NaoqiBridgeConfig.__dataclass_fields__)
    assert fields == set(setup.config_schema()["schema"]["properties"])


# endregion

# region required_extras


@pytest.mark.parametrize(
    ("config", "extras"),
    [
        ({}, []),
        ({"backend": "fake", "viewer": {"enabled": True}}, []),
        ({"backend": "sim"}, ["naoqi-bridge[sim]"]),
        ({"backend": "sim", "sim": {"spawn": "never"}}, ["naoqi-bridge[sim]"]),
        ({"backend": "sim", "viewer": {"enabled": True}}, ["naoqi-bridge[sim]"]),
        ({"backend": "real", "robot": {"ip": "nao.local"}}, []),
        ({"backend": "real", "viewer": {"enabled": True}}, ["naoqi-bridge[viewer]"]),
        # Malformed: ignored, never a raise.
        ({"backend": 3, "viewer": "on"}, []),
        ({"backend": "real", "viewer": {"enabled": "yes"}}, []),
    ],
)
def test_required_extras_follow_the_backend_and_the_viewer(
    config: dict[str, Any], extras: list[str]
) -> None:
    assert setup.required_extras(config) == extras


# endregion

# region check_config


@pytest.mark.parametrize(
    ("config", "path"),
    [
        ({"backend": "real"}, "/robot/ip"),
        ({"backend": "nope"}, "/backend"),
        ({"streams": {"bogus": {}}}, "/streams/bogus"),
        ({"streams": {"cameras": {"top": {"fps": 99}}}}, "/streams/cameras/top/fps"),
        (
            {"sim": {"config": {"naoqi": {"version": "3.0"}}}},
            "/sim/config/naoqi/version",
        ),
        ({"speed": 1}, "/speed"),
        ([], ""),
    ],
)
def test_a_refused_config_is_one_problem_at_the_field_it_is_about(
    config: Any, path: str
) -> None:
    problems = setup.check_config(config)
    assert [p["path"] for p in problems] == [path]
    assert problems[0]["message"]


def test_a_missing_extra_is_no_config_problem_but_a_setup_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A platform without naoqi-sim: the loader refuses the sim backend for the machine.
    monkeypatch.setitem(sys.modules, "naoqi_sim", None)
    monkeypatch.setitem(sys.modules, "naoqi_sim.config", None)
    config = {"backend": "sim"}
    assert setup.check_config(config) == []
    items = {i["id"]: i for i in setup.check_setup(config)}
    assert items["extra:naoqi-bridge[sim]"]["status"] == "missing"
    assert "install naoqi-bridge[sim]" in items["extra:naoqi-bridge[sim]"]["detail"]
    # No sim can start without the extra: no Docker or images item to ask.
    assert "docker" not in items


# endregion

# region check_setup


@pytest.fixture
def sim_machine(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Docker and the images, as a test sets them: None is ready, a string the reason."""
    state: dict[str, Any] = {"docker": None, "images": {}, "asked": []}

    def images(version: str) -> str | None:
        state["asked"].append(version)
        return state["images"].get(version)

    monkeypatch.setattr(setup, "_docker_problem", lambda: state["docker"])
    monkeypatch.setattr(setup, "_images_problem", images)
    return state


def test_the_fake_needs_nothing_on_the_machine() -> None:
    assert setup.check_setup({}) == []
    assert setup.check_setup({"backend": "fake", "viewer": {"enabled": True}}) == []


def test_real_needs_libqi_and_says_when_this_platform_has_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = {"backend": "real", "robot": {"ip": "nao.local"}}
    assert [(i["id"], i["status"]) for i in setup.check_setup(config)] == [
        ("package:qi", "ready")
    ]
    monkeypatch.setitem(sys.modules, "qi", None)  # no wheel for this platform
    (item,) = setup.check_setup(config)
    assert (item["status"], item["required"], item["preparable"]) == (
        "missing",
        True,
        False,
    )
    assert "fake backend only" in item["detail"]


def test_a_sim_the_bridge_starts_needs_docker_and_its_versions_images(
    sim_machine: dict[str, Any],
) -> None:
    config = {"backend": "sim", "sim": {"config": {"naoqi": {"version": "2.8"}}}}
    items = setup.check_setup(config)
    assert [(i["id"], i["status"]) for i in items] == [
        ("package:qi", "ready"),
        ("extra:naoqi-bridge[sim]", "ready"),
        ("docker", "ready"),
        ("images:naoqi-2.8", "ready"),
    ]
    assert all(i["required"] for i in items)
    assert [i["preparable"] for i in items] == [False, False, False, True]
    # The default version for a sim block with no config of its own.
    assert setup.check_setup({"backend": "sim"})[-1]["id"] == "images:naoqi-2.1"


def test_images_not_built_are_missing_with_naoqi_sims_reason(
    sim_machine: dict[str, Any],
) -> None:
    sim_machine["images"]["2.1"] = "naoqi-sim/naoqi:2.1.4.13 is not built: run ..."
    images = setup.check_setup({"backend": "sim"})[-1]
    assert images["status"] == "missing"
    assert images["detail"].startswith("naoqi-sim/naoqi:2.1.4.13 is not built")


def test_without_docker_the_images_cannot_be_asked(
    sim_machine: dict[str, Any],
) -> None:
    sim_machine["docker"] = "Docker is not available: install it or start it"
    docker, images = setup.check_setup({"backend": "sim"})[-2:]
    assert (docker["status"], images["status"]) == ("missing", "unknown")
    assert sim_machine["asked"] == []


def test_a_borrowed_sim_needs_neither_docker_nor_images(
    sim_machine: dict[str, Any],
) -> None:
    ids = [
        i["id"]
        for i in setup.check_setup({"backend": "sim", "sim": {"spawn": "never"}})
    ]
    assert ids == ["package:qi", "extra:naoqi-bridge[sim]"]


def test_an_upstream_change_is_unknown_never_a_raise(
    monkeypatch: pytest.MonkeyPatch, sim_machine: dict[str, Any]
) -> None:
    def broken(version: str) -> str | None:
        raise AttributeError("check_images moved")

    monkeypatch.setattr(setup, "_images_problem", broken)
    images = setup.check_setup({"backend": "sim"})[-1]
    assert images["status"] == "unknown"
    assert "check_images moved" in images["detail"]


def test_a_missing_viewer_extra_is_named_on_real(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "naoqi_viewer", None)
    monkeypatch.setitem(sys.modules, "naoqi_viewer.config", None)
    config = {
        "backend": "real",
        "robot": {"ip": "nao.local"},
        "viewer": {"enabled": True},
    }
    assert setup.check_config(config) == []
    viewer = setup.check_setup(config)[-1]
    assert (viewer["id"], viewer["status"]) == ("extra:naoqi-bridge[viewer]", "missing")


# endregion

# region prepare


def test_prepare_builds_the_images_on_its_own_thread_with_naoqi_sims_lines(
    monkeypatch: pytest.MonkeyPatch, sim_machine: dict[str, Any]
) -> None:
    sim_machine["images"]["2.1"] = "not built"
    built: list[tuple[str, bool]] = []
    caller = threading.current_thread()

    def build(version: str) -> None:
        logging.getLogger("naoqi_sim.docker_images").info("building %s", version)
        built.append((version, threading.current_thread() is not caller))
        sim_machine["images"].pop(version)

    monkeypatch.setattr(setup, "_build_images", build)
    progress: list[dict[str, Any]] = []
    setup.prepare({"backend": "sim"}, "images:naoqi-2.1", on_progress=progress.append)
    assert built == [("2.1", True)]
    assert progress[0]["fraction"] is None
    assert {"fraction": None, "message": "building 2.1"} in progress
    assert progress[-1]["fraction"] == 1.0
    # Ready now: a second call returns at once.
    progress.clear()
    setup.prepare({"backend": "sim"}, "images:naoqi-2.1", on_progress=progress.append)
    assert built == [("2.1", True)]
    assert progress == [{"fraction": 1.0, "message": "Built and verified."}]


def test_a_failed_build_is_a_bridge_error_with_naoqi_sims_reason(
    monkeypatch: pytest.MonkeyPatch, sim_machine: dict[str, Any]
) -> None:
    sim_machine["images"]["2.1"] = "not built"

    def build(version: str) -> None:
        raise RuntimeError("download failed")

    monkeypatch.setattr(setup, "_build_images", build)
    with pytest.raises(BridgeError, match="NAOqi 2.1 images: download failed"):
        setup.prepare({"backend": "sim"}, "images:naoqi-2.1")


@pytest.mark.parametrize(
    ("config", "item"),
    [
        ({"backend": "sim"}, "images:naoqi-2.8"),  # another version than the config's
        ({"backend": "sim"}, "docker"),  # not preparable
        ({"backend": "fake"}, "images:naoqi-2.1"),  # no sim to start
        ({"backend": "sim", "sim": {"spawn": "never"}}, "images:naoqi-2.1"),
    ],
)
def test_prepare_refuses_what_is_no_preparable_item_of_the_config(
    config: dict[str, Any], item: str
) -> None:
    with pytest.raises(ValueError, match=item):
        setup.prepare(config, item)


# endregion

# region options and probe


def test_no_field_has_options() -> None:
    assert setup.options("voices", {"backend": "real"}) == []


def test_the_probe_connects_reads_the_robot_and_disconnects_quietly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[FakeNaoqiRobot] = []
    original = FakeNaoqiRobot.__init__

    def recording(self: FakeNaoqiRobot) -> None:
        original(self)
        built.append(self)

    monkeypatch.setattr(FakeNaoqiRobot, "__init__", recording)
    config = {
        "streams": {"audio": {"enabled": True}, "cameras": {"top": {"enabled": True}}},
        "perception": {"faces": {"enabled": True}},
        "state": {"awake": True, "awareness": {"enabled": True}},
    }
    outcome = setup.probe(config)
    assert outcome["ok"] is True
    assert outcome["message"] == (
        "Connected to the fake robot (a NAO (Nao 5.0.0), motors off), then disconnected."
    )
    (robot,) = built
    # A connection: nothing that moves the robot or subscribes anything, the
    # enabled streams included.
    assert [name for name, _ in robot.commands] == ["connect", "close"]


def test_the_probe_reports_a_stream_the_robot_cannot_serve() -> None:
    # The fake is a NAO V5: no depth camera, which a connection checks.
    outcome = setup.probe({"streams": {"depth_camera": {"enabled": True}}})
    assert outcome["ok"] is False
    assert outcome["message"] == (
        "Could not connect to the fake robot: this robot has no depth camera; "
        "disable streams.depth_camera"
    )


def test_the_probe_reports_a_problem_or_a_failure_and_never_raises() -> None:
    refused = setup.probe({"backend": "real"})
    assert refused["ok"] is False
    assert "at /robot/ip" in refused["message"]
    unreachable = setup.probe(
        {
            "backend": "real",
            "robot": {"ip": "127.0.0.1", "port": 1, "connect_timeout_s": 1},
        }
    )
    assert unreachable["ok"] is False
    assert unreachable["message"].startswith("Could not connect to the real robot")


# endregion
