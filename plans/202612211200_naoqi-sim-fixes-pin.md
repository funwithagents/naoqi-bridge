# naoqi-sim moved to its fixes after 1.0.0

**Status:** Done

Moves the pinned naoqi-sim from `b3d658e` (2026-12-12, version 1.0.0) to `35c752b` (2026-12-21, still 1.0.0). naoqi-viewer stays at `8748114`: the new naoqi-sim pins the same commit, and [project.md](../specs/project.md) asks the two to move together.

The new naoqi-sim brings fixes:
- the audio output and the host link listen on 127.0.0.1 (and Docker's bridge on a Linux Docker Engine), not on every interface (#107);
- video input: one thread per source, a stuck source reported once; worker threads outlive their failures (#108, #109);
- stopping never hangs, leaves containers behind or kills NAOqi mid-way (#110);
- slow boots waited for instead of failed on `unhealthy`, the TTS voices checked at build, a Docker that hangs reported as unavailable (#112);
- the webcam opened at a size the camera block asks (`width` / `height`, default 1280x720), so it no longer changes other programs' picture (#114).

Its images change (the TTS engine, NAOqi's services), so a local sim needs `uv run naoqi-sim fetch-and-build-images --naoqi <version>` again; `check_setup` reports the outdated images until then.

The API the bridge uses (`NaoqiSim`, `NaoqiSimConfig`, `NaoqiSimError`, `StackStatus`, `docker_images`, `errors`, `stack`) only adds things with defaults: the webcam size, and `check_images`'s second parameter renamed from `image_data` to `records`, which the bridge never passes (`setup.py` calls `check_images(version)`). So the bridge needs no code change.

Left out: exposing the webcam size in the bridge's `sim` block. naoqi-sim's own config takes it.

## Scope

- `pyproject.toml`, `uv.lock`: the naoqi-sim pin.
- `plans/_index.md`: this plan's row.

## Steps

1. Move the pin and relock.
2. Run the gate: lint, format, types, fast tier.
3. Run the live tier on the sims at the new pin: CI's `e2e-sim` jobs on 2.1, 2.5 and 2.8, which build their images from the pin.

## Verification

- `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`: pass (630 tests).
- The live tier at the new pin: CI's `e2e-sim` on `main` after the merge (run 50794082400, 2026-12-21), images built from the new pin — the pull request's jobs were cancelled by the merge:

  | Sim | Result |
  |---|---|
  | 2.1 | 37 passed, 11 skipped |
  | 2.5 (a Pepper) | 35 passed, 13 skipped |
  | 2.8 | 37 passed, 11 skipped |
