# Control panel on the setup contract

**Status:** Done

Implements [setup.md](../specs/setup.md) (the whole spec), [control_panel.md](../specs/control_panel.md) (the whole spec), and two small library changes they rely on: `bridge.is_awake()` ([bridge.md](../specs/bridge.md) "Action verb contract") and `MissingExtraError` ([config.md](../specs/config.md) "Validation"). It delivers a Gradio control panel built on app-setup's Setup panel over a new `naoqi_bridge.setup` module. It leaves out the panel's deferred extensions and the setup contract's open questions (robot discovery, the meshes).

## Scope

- `src/naoqi_bridge/config.py`: `MissingExtraError(ConfigError)` with `extra`, raised for `backend: "sim"` without naoqi-sim and `viewer.enabled` without naoqi-viewer.
- `src/naoqi_bridge/bridge.py`: `async is_awake() -> bool`.
- `src/naoqi_bridge/setup.py`: new, the seven functions of the module contract.
- `examples/control_panel/` (`__init__`, `__main__`, `controller`, `session`, `app`): new, the panel.
- `examples/config_app/` (`__init__`, `__main__`): new, the config app.
- `examples/configs/panel.json`: new, the panel's default config (a bare bridge config); `examples/configs/README.md` lists it.
- `pyproject.toml`: the `demo` group (`gradio`, `app-setup[ui]`), app-setup pinned in `[tool.uv.sources]`, `default-groups = ["dev", "demo"]`, pytest's `pythonpath = ["."]`, pyright's `include` gains `examples`; `uv.lock` re-locked.
- `tests/test_setup.py`: the contract's functions, and app-setup's conformance check over every shipped config.
- `tests/test_control_panel.py`: the controller, the session, the launch and the page on the fake.
- `tests/test_config.py`, `tests/test_bridge.py`: `MissingExtraError` and `is_awake`.
- Specs: [setup.md](../specs/setup.md), [control_panel.md](../specs/control_panel.md) new; [bridge.md](../specs/bridge.md), [config.md](../specs/config.md) Updated then Implemented; [project.md](../specs/project.md) gets the `demo` group and the `examples/` layout; [_index.md](../specs/_index.md), [_overview.md](../specs/_overview.md).
- Docs: `docs/guides/control-panel.md` new; `docs/index.md`, `docs/reference/api.md` (`is_awake`), `README.md` link to it.
- `AGENTS.md`: the project map gets `setup.py` and the `examples/` folders.

## Steps

1. **Library.** Add `MissingExtraError` to `config.py` and raise it from `NaoqiBridgeConfig.__post_init__`'s two extra checks; export it from `config.py`'s `__all__`. Add `NaoqiBridge.is_awake()` (`self._act("is_awake", lambda r: r.is_awake())`). Test both.
2. **Setup contract.** Write `setup.py`:
   - `config_schema`: the `backend` field and the seven raw blocks.
   - `required_extras`.
   - `check_config`: through `from_dict`, dropping a `MissingExtraError`; the pointer from `ConfigError.key`, else from the quoted path in an unknown-key message.
   - `check_setup`: `package:qi`, the extras, then `docker` and `images:naoqi-<v>` through `naoqi_sim.docker_images`, behind seams a test replaces.
   - `prepare`: `fetch_and_build_images` on its own thread, with naoqi-sim's log lines as progress.
   - `options`: `[]`.
   - `probe`: a quiet copy of the config, on its own thread.
3. **Dependencies.** Add the `demo` group and the app-setup source (pinned commit), `default-groups`, `pythonpath`, pyright `include`; `uv lock`; `uv sync`.
4. **Setup tests.** Each function on dicts, with the Docker and image seams replaced; `check_contract` over every shipped config.
5. **Controller.** Write `controller.py`:
   - the lifecycle (copied in shape from the precedent: a loop thread, `_call`, `_run_spanning`, `_stop_slot`);
   - the catalog cache and the slots;
   - `snapshot`, `face_view` / `draw_faces`, `people_view`, `joints`, the camera and depth frames;
   - the mic meter, the event followers and the pure `describe_*` functions.
6. **Session, app, config app.** `session.py` (`RobotSession`), `app.py` (`APP`, `build_page`, `open_panel`, `main`), `__main__.py`, and `examples/config_app/`; `examples/configs/panel.json`.
7. **Panel tests.** As [control_panel.md](../specs/control_panel.md) "Tests" lists.
8. **Docs and map.** The control-panel guide, links from `docs/index.md` and `README.md`, `is_awake` in the API reference, the configs README row, the AGENTS.md map, project.md.
9. **Statuses.** setup.md and control_panel.md `Implemented`, bridge.md and config.md back to `Implemented`, this plan `Done`, the indexes and the overview.

## Verification

`uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`, all green. By hand: `uv run python -m examples.control_panel` opens on the fake with every control answering; `--config` with a sim config builds nothing new on a machine whose images are built. CI on the pull request: `check`, `fast-tier` on Linux, macOS and Windows, `e2e-sim`.
