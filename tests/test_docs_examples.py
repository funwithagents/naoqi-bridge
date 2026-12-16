"""The documentation's runnable examples, executed as written.

The first code a new user runs is extracted from its Markdown file and executed on the
``fake``, so none of it can drift from the bridge: the README's quick start, the
getting-started application, the perception guide's greeter and the testing guide's
unit-test example. The facts the pages repeat from the code are checked against it
too: the exported names, the config's blocks, the protocol version, the package
version, and every relative link (specs/project.md "Repo shape").
"""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest

import naoqi_bridge
from naoqi_bridge import NaoqiBridgeConfig
from naoqi_bridge.naoqi_websocket_server import PROTOCOL_VERSION

ROOT = Path(__file__).resolve().parent.parent


def _first_python_block(path: Path, heading: str) -> str:
    """The first fenced ``python`` block under the Markdown ``heading`` of ``path``."""
    text = path.read_text(encoding="utf-8")
    start = text.index(f"\n{heading}\n")
    match = re.search(r"```python\n(.*?)```", text[start:], re.DOTALL)
    assert match is not None, f"no python block under {heading!r} in {path}"
    return match.group(1)


def _run_as_main(path: Path, heading: str, capsys: Any) -> str:
    """Execute the block as a script and return what it printed."""
    code = _first_python_block(path, heading)
    assert "asyncio.run(main())" in code  # the block runs a whole session
    exec(compile(code, path.name, "exec"), {"__name__": "__main__"})  # noqa: S102
    return capsys.readouterr().out


def test_the_readme_quick_start_runs_on_the_fake(capsys) -> None:
    out = _run_as_main(ROOT / "README.md", "## Quick start", capsys)
    # It printed the fake's dances, and the first one is a dance the fake can play.
    assert "'eagle-dance'" in out


def test_the_getting_started_application_prints_what_the_page_says(capsys) -> None:
    out = _run_as_main(
        ROOT / "docs" / "getting-started.md", "## Your first application", capsys
    )
    page = (ROOT / "docs" / "getting-started.md").read_text(encoding="utf-8")
    shown = re.search(r"It prints:\n\n```\n(.*?)```", page, re.DOTALL)
    assert shown is not None
    assert out == shown.group(1)


def test_the_perception_guide_greeter_prints_what_the_page_says(capsys) -> None:
    path = ROOT / "docs" / "guides" / "perception.md"
    out = _run_as_main(path, "## Greet whoever arrives", capsys)
    shown = re.search(
        r"It prints:\n\n```\n(.*?)```", path.read_text(encoding="utf-8"), re.DOTALL
    )
    assert shown is not None
    assert out == shown.group(1)


def test_the_testing_guide_unit_example_passes() -> None:
    code = _first_python_block(
        ROOT / "docs" / "guides" / "testing.md", "## Unit tests: the `fake` backend"
    )
    namespace: dict[str, Any] = {"__name__": "docs_example"}
    exec(compile(code, "testing.md", "exec"), namespace)  # noqa: S102
    tests = [v for k, v in namespace.items() if k.startswith("test_") and callable(v)]
    assert len(tests) == 1, "the guide's example defines one test"
    tests[0]()


# The pages a user reads: the landing page, the project's rules, the docs, the examples.
PAGES = [
    ROOT / "README.md",
    ROOT / "CONTRIBUTING.md",
    ROOT / "examples" / "configs" / "README.md",
    ROOT / "examples" / "server_configs" / "README.md",
    *sorted((ROOT / "docs").rglob("*.md")),
]


def _page_id(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _anchors(path: Path) -> set[str]:
    """The anchors GitHub gives the Markdown headings of ``path``."""
    anchors: set[str] = set()
    for heading in re.findall(
        r"^#+ (.+)$", path.read_text(encoding="utf-8"), re.MULTILINE
    ):
        kept = re.sub(r"[^\w\- ]", "", heading.lower())
        anchors.add(kept.replace(" ", "-"))
    return anchors


def _only_on_this_machine(path: Path) -> bool:
    """Whether git ignores ``path``: it exists here and in no other checkout."""
    try:
        ignored = subprocess.run(
            ["git", "check-ignore", "--quiet", str(path)], cwd=ROOT, check=False
        )
    except OSError:  # no git: an sdist, not a checkout
        return False
    return ignored.returncode == 0


@pytest.mark.parametrize("page", PAGES, ids=_page_id)
def test_every_relative_link_of_a_page_leads_somewhere(page: Path) -> None:
    text = re.sub(r"```.*?```", "", page.read_text(encoding="utf-8"), flags=re.DOTALL)
    broken: list[str] = []
    for target in re.findall(r"\]\(([^)\s]+)\)", text):
        if re.match(r"[a-z]+:", target):  # https:, mailto:
            continue
        file, _, anchor = target.partition("#")
        linked = (page.parent / file).resolve() if file else page
        if (
            not linked.exists()
            or _only_on_this_machine(linked)
            or (anchor and linked.suffix == ".md" and anchor not in _anchors(linked))
        ):
            broken.append(target)
    assert not broken, f"{_page_id(page)} links to nothing: {broken}"


def test_the_api_reference_names_everything_the_package_exports() -> None:
    page = (ROOT / "docs" / "reference" / "api.md").read_text(encoding="utf-8")
    missing = [name for name in naoqi_bridge.__all__ if f"`{name}`" not in page]
    assert not missing, f"docs/reference/api.md doesn't name {missing}"


def test_the_configuration_reference_shows_every_block_of_the_config() -> None:
    page = (ROOT / "docs" / "reference" / "configuration.md").read_text(
        encoding="utf-8"
    )
    shown = re.search(r"```json\n(.*?)```", page, re.DOTALL)
    assert shown is not None
    example = json.loads(shown.group(1))
    # The page calls it "every field": each block of the config is there, and it loads.
    assert set(example) == {f.name for f in dataclasses.fields(NaoqiBridgeConfig)}
    assert NaoqiBridgeConfig.from_dict(example).backend == "real"
    for block in (
        "robot",
        "streams",
        "perception",
        "awareness",
        "exclusive",
        "sim",
        "viewer",
    ):
        assert f"\n## `{block}`" in page, f"no section for the {block} block"


def test_the_pages_show_the_current_protocol_version() -> None:
    shown: dict[str, set[int]] = {}
    for page in PAGES:
        text = page.read_text(encoding="utf-8")
        versions = re.findall(r"""["']protocolVersion["']: (\d+)""", text)
        if versions:
            shown[_page_id(page)] = {int(v) for v in versions}
    assert shown, "no page shows a NaoqiState message any more"
    assert all(versions == {PROTOCOL_VERSION} for versions in shown.values()), shown


def test_the_readme_compatibility_table_is_the_package_version() -> None:
    with (ROOT / "pyproject.toml").open("rb") as f:
        version = tomllib.load(f)["project"]["version"]
    major_minor = ".".join(version.split(".")[:2])
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    start = readme.index("\n## Compatibility\n")
    row = re.search(r"\| naoqi-bridge \|.*\n\|[-|]+\|\n\| ([\d.]+) \|", readme[start:])
    assert row is not None, "no compatibility table under ## Compatibility"
    assert row.group(1) == major_minor
