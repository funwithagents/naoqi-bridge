# Bridge config profiles

**Status:** Done

Implements `specs/config.md` ("Example files"): the examples become bridge configs, one per way of running the bridge, plus `full.json` with every field, which is the control panel's default. Only two server configs stay, in their own folder. No library code changes.

## Scope

- `examples/configs/`: new `fake.json`, `real.json`, `sim-nao.json` (2.1), `sim-pepper.json` (2.5) and `full.json`. `panel.json` is removed. The README is rewritten as a table of the profiles.
- `examples/server_configs/`: new. `mcp-sim.json` and `websocket-sim.json` move here from `examples/configs/`, and a README shows how to wrap another profile. `mcp-fake.json`, `mcp-real.json`, `websocket-fake.json` and `websocket-real.json` are removed.
- `examples/control_panel/app.py`: the default config is now `full.json`. `examples/config_app/__init__.py`: the docstring is updated.
- `tests/test_config.py`:
  - every profile loads;
  - `full.json` names every field of the config (checked against the dataclasses, recursively);
  - both server configs load.
- `tests/test_setup.py`: the conformance check now covers both folders.
- `tests/test_control_panel.py`:
  - the default config is `full.json`;
  - the panel can run every profile.
- `tests/test_docs_examples.py`: the server configs' README is added to the checked pages.
- Specs updated:
  - `config.md`: "Example files" and the frontmatter;
  - `viewer.md` and `sim.md`: "Example files" and the frontmatter;
  - `control_panel.md`: the default config, the bare documents, the config app;
  - `setup.md`: the conformance check;
  - `naoqi-mcp-server.md` and `naoqi-websocket-server.md`: the CLI's ready-made files;
  - `project.md` and `_overview.md`: the layout.
- Docs updated: `README.md`, `AGENTS.md`, `docs/index.md`, `docs/getting-started.md`, `docs/reference/configuration.md`, `docs/guides/control-panel.md`, `docs/guides/simulator.md`, and both server pages.

## Steps

1. Write the five profiles and validate each with `NaoqiBridgeConfig.from_json_file`. Move the two sim server configs and remove the other server configs and `panel.json`.
2. Write the two READMEs.
3. Point the panel at `full.json`.
4. Update the tests, the specs and the docs listed above.

## Verification

- `uv run ruff check .`, `uv run ruff format .`, `uv run pyright` and `uv run pytest` all pass.
- The new tests: every profile loads and runs in the panel; `full.json` is complete, and the completeness check itself notices a missing field.
