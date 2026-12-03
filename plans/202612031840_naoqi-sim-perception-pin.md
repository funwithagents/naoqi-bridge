# naoqi-sim moved to its perception release

**Status:** Done

Moves the pinned naoqi-sim from its 2026-10-13 commit to 2026-12-03's (`0cebbf0`), and naoqi-viewer with it to the commit naoqi-sim pins (`e16c92b`), as [project.md](../specs/project.md) asks the two to move together. The new naoqi-sim detects faces and people (`ALFaceDetection`, `ALPeoplePerception`), spawns face props, renders both cameras and has touch input: what the perception observables' live tests need. It adapts the bridge to naoqi-sim's changed config ([config.md](../specs/config.md) "The `sim` block", [sim.md](../specs/sim.md)) and leaves out any use of the new features, which the perception plan brings.

## Scope

- `pyproject.toml`, `uv.lock` — the two pins
- `src/naoqi_bridge/sim.py` — `DEFAULT_SIM_VERSION`: naoqi-sim now requires `naoqi.version`, so a `sim` block without a config runs 2.1, as before
- `src/naoqi_bridge/testing/target.py` — the live tier's sim config: `video_input` is one block per camera (`top` rendered)
- `examples/configs/mcp-sim.json`, `websocket-sim.json` — ask for the sim window and the top camera, which are no longer naoqi-sim's defaults (headless, no camera source)
- `.github/workflows/ci.yml` — `fetch-and-build-images --naoqi <version>`; the `perception` and `asr` images saved in the cache with `tts`
- `tests/test_config.py`, `tests/test_viewer.py` — the new config shape; a sim started with naoqi-sim's defaults is now headless, so the bridge's viewer mirrors it
- `specs/config.md`, `specs/sim.md`, `specs/ci.md`, `specs/project.md`, `AGENTS.md`, `docs/guides/simulator.md`, `docs/guides/viewer.md`, `docs/reference/configuration.md`, `examples/configs/README.md` — the default version, the headless default, the build command, the cached images

## Steps

1. Move both pins, relock.
2. `naoqi_sim_config`: the `sim` block's config, else `{"naoqi": {"version": "2.1"}}` with naoqi-sim's defaults.
3. The harness's sim config and the tests to the per-camera `video_input`.
4. The examples name their window and top camera; the docs say naoqi-sim's defaults are headless.
5. CI: the build command's `--naoqi`, and the engines' images in the cache.

## Verification

- `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`: pass (312 tests).
- The live tier: CI's `e2e-sim` jobs on 2.1 and 2.8, which build the images from the new pin. The images on the development machine belonged to other naoqi-sim work and were not rebuilt for this change.
