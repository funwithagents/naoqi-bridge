---
code:
  - .github/workflows/ci.yml
  - pyproject.toml
tests:
---

# Continuous integration

**Status:** Implemented

## Purpose

The verification gate of [AGENTS.md](../AGENTS.md) — lint, type check, tests — runs on GitHub's hosted runners for every pull request and every push to `main`, so it is a machine's verdict on each change and not only a local command. CI runs what needs no hardware ([testing.md](testing.md)): the static checks, the fast tier, and the live tier against a simulated Nao the runner builds itself ([sim.md](sim.md)). Like [testing.md](testing.md) this is a cross-cutting practice, not a runtime concept: nothing here ships in the library, and the one file that implements it is the workflow.

## Decided

### The runner

- **GitHub-hosted runners, the free tier.** `check` runs on `ubuntu-24.04`; `fast-tier` runs on `ubuntu-24.04`, `macos-15` and `windows-2025`, the three platforms with a `qi` wheel ([project.md](project.md)). Each image is pinned by name rather than `*-latest`, so it moves only when the pin is bumped on purpose. No self-hosted runner.
- **CI is where every platform is exercised.** Development happens on macOS; the runners are where the bridge's Linux and Windows paths run. Each one's `qi` wheel installs with `uv sync`, so the fast-tier tests gated on `pytest.importorskip("qi")` run on all three, including the MCP server's stdout guard against libqi's real console log ([naoqi-mcp-server.md](naoqi-mcp-server.md)). A failure on one platform is a bridge bug to fix, not a reason to leave the platform out.
- **One Python**, 3.12 — the floor of `requires-python`, the version `.python-version` names; uv installs it on the runner.
- **No system packages for `check` and `fast-tier`.** Nothing in the dependency tree builds from source or needs a system library, so those jobs install nothing beyond the sync. `e2e-sim` adds Mesa's EGL for the headless viewer (below).
- **The live tier on Linux only.** naoqi-sim's NAOqi runs in Linux containers: GitHub's Linux runners run them natively, its macOS runners have no Docker, and its Windows runners run Windows containers only.

### The workflow

One file, `.github/workflows/ci.yml`. It triggers on `pull_request`, on `push` to `main`, and on `workflow_dispatch`. Concurrency is one run per ref: a newer push cancels the older run still in flight.

| Job | What |
|---|---|
| `check` | `uv sync --locked`, then `ruff check .`, `ruff format --check .`, `pyright` — the static gate |
| `fast-tier` | a matrix over the three runners above, `fail-fast: false`; the same environment; `pytest -rs` — the fast tier, `tests/` only (`testpaths`) |
| `e2e-sim` | a matrix over the NAOqi versions (`2.1`, `2.5`, `2.8`) on `ubuntu-24.04`, `fail-fast: false`: restore or build the version's sim images, then `pytest tests-e2e -rs` against a headless sim of that version (below) |

The jobs and the matrix entries run side by side, each on its own runner, and none waits on another: a run takes as long as its slowest job. One platform failing leaves the others running, so a run shows every platform's verdict. Each job sets up its own environment; with uv's cache that costs seconds.

- **`--locked`.** The sync fails when `uv.lock` does not match `pyproject.toml`, so a dependency edit lands with its relock or not at all.
- **The dev and demo groups install** with the sync (`[tool.uv] default-groups`, [project.md](project.md)): the demo group's Gradio and app-setup let pyright check `examples/` and the fast tier run the control panel's tests and the setup contract's conformance check ([control_panel.md](control_panel.md), [setup.md](setup.md)).
- **The format check covers the whole repo** (`.`): `specs/` and `plans/` are excluded in `pyproject.toml`, so `ruff format` touches Python files only — the same command as a local run.
- **uv's cache** is kept by `astral-sh/setup-uv` (`enable-cache`, keyed on `uv.lock`).
- **Timeouts.** Each job carries a `timeout-minutes` well under GitHub's default (10, and 45 for an `e2e-sim` entry, whose cold image build is the longest step), so a hung test fails the job in minutes rather than hours.

### The `e2e-sim` job

One entry per NAOqi version, each on its own runner, since one sim runs per machine. The bridge is verified on 2.1; the 2.8 entry is where `RealNaoqiRobot`'s 2.8 gaps show, and the 2.5 entry, a Pepper, where a Pepper's do; both are held to the same bar. In order:

1. **Disk.** The 2.8 image is about 6 GB and its `docker save` archive as much again: the entry first deletes the runner's preinstalled toolchains the project never uses (Android SDK, .NET, GHC, CodeQL), about 25 GB. Every entry does it, so they stay alike.
2. **Sync**: `uv sync --locked`, which installs the `[sim]` extra through the dev group ([project.md](project.md)).
3. **The image data folder** is `$RUNNER_TEMP/image-data` (`NAOQI_SIM_IMAGE_DATA` for the whole job), so the cache below finds naoqi-sim's record of verified images at a known path.
4. **The cache key**, computed from the installed naoqi-sim: `naoqi-<version>-<naoqi-sim version>-<recipes digest>-<hash of naoqi-sim's suite pins>` (`naoqi_sim.docker_images.naoqi_sim_version()`, `recipes_digest()`, and a SHA-256 of `naoqi_sim/suite.py`). The first two are what naoqi-sim compares to the image labels, so the key changes exactly when a start would find the images outdated: moving the naoqi-sim pin to a commit that changed its container recipes rebuilds, one that didn't reuses the cache.
5. **Restore** (`actions/cache/restore`): one archive per version, the `docker save` of every image a start of the version needs (naoqi-sim's `IMAGES[<version>].tags`: its NAOqi image, the engines' `tts`, `perception`, `asr`, and on 2.5 a Pepper's `tablet`), with `images.json`, naoqi-sim's record of the verified image IDs. On a hit, `docker load`, then the archive is deleted to free its space; the IDs survive the save and load, so naoqi-sim accepts the images as verified.
6. **On a miss**: `uv run naoqi-sim fetch-and-build-images --naoqi <version>`, which downloads Aldebaran's public suite, builds the images and checks they boot, as on a user's machine; then `docker save` and **save** (`actions/cache/save`) right away, before the tests, so a failing live tier doesn't rebuild next run. The image data (the downloads) are deleted, never cached.
7. **System packages**: `libegl1` and `libgl1-mesa-dri`, Mesa's display-less GL, which the headless viewer renders the sim's camera through.
8. **The live tier**: `uv run pytest tests-e2e -rs` with `NAOQI_E2E_TARGET=sim` (a sim that can't run fails, never skips), `NAOQI_E2E_SIM_VERSION` set to the entry's version, the `sim` profile applying by default (below), warnings and errors logged live (`-o log_cli=true --log-cli-level=WARNING`).
9. **On failure**: the end of the sim's container logs (`docker logs` on the `naoqi-sim-*` containers still there).

**Licensing.** The images contain Aldebaran's software, downloaded from its public repositories as a user does. They go to this repository's Actions cache only: nothing is pushed to a registry, attached to a release or uploaded as an artifact.

### Required capabilities and expected skips

Each `e2e-sim` entry runs on the `sim` target, so the harness holds it to the `sim` profile (`sim`, `audio_in`, `audio_inject`, `camera`, `face_props`, `room_to_move`: [testing_support.md](testing_support.md) "Profiles") with no variable to set. A sim that comes up without one of them, an audio input or a render camera that didn't start, fails the run, every test erroring at setup with the missing name, instead of turning green with the tests that needed it skipped. CI declares nothing; `room_to_move` comes with the `sim` target.

What a sim lacks then skips by design, named by the skip reason (`-rs`), and is the same on every entry but for `sit`:

| Missing | Skipped | Why |
|---|---|---|
| `dances` | `stop_dance`, cancelling a dance (both cases) | The sim has the `animations` package only ([sim.md](sim.md)) |
| `body_actions` | A body action and a reaction run to their end, cancelling a body action | Same reason |
| `apps` | The app tests | Same reason |
| `touch_sensors`, `person_present` | A head touch reaches `on_touch` | naoqi-sim has no touch input yet, and nobody stands at a runner |
| `display` | The viewer test | The runners have no display (`NAOQI_E2E_VIEWER` unset) |
| `sit` (2.5 only) | Sitting down and standing up again, cancelling a stand-up from Sit | A Pepper has no Sit posture ([bridge.md](bridge.md) "The robot") |

A capability the sim gains (naoqi-sim's touch input, a test package with a dance) needs no workflow change: the tests that need it start running, and the harness's `live target` summary shows it. Add it to the `sim` profile once it should never go missing.

### What CI does not run

- **A real robot**, ever: the live tier on a robot (`NAOQI_E2E_TARGET=real`) stays a local command.
- **The sim window** (`NAOQI_E2E_SIM_VIEWER`): the runners have no display; the job runs the headless viewer.
- **The live tier on macOS or Windows**: no Linux containers there (above).

### Secrets and protection

- **No secret is required**, and none is used: forks' pull requests run the same jobs as the owner's.
- **The status checks to require on `main`** are `check`, the three `fast-tier` entries and both `e2e-sim` entries. Requiring them is a repository setting on GitHub, outside the repo.


### Measured

On PR #6 (Oct 13, 2026), the first runs:

| | Cold (fetch and build) | Cache hit |
|---|---|---|
| `e2e-sim` 2.1 | 10 min (tests 3 min 30 s) | 5 min 30 s (tests 3 min 25 s) |
| `e2e-sim` 2.8 | 15 min | 7 min 25 s (tests 3 min 50 s) |

- Both entries: 21 passed and the six expected skips (before the capabilities: the dance, body action and touch tests above). On PR #8, with the capabilities: 22 passed and 9 skipped on each, the skips those of "Required capabilities and expected skips", the `sim` profile met (probed: `audio_in`, `audio_inject`, `camera`, `sim`). Cancel latencies: `say` 40 ms on 2.1 and 370 ms on 2.8, `stand_up` 2.4 s on both, the audio chunk 1365 samples at 16 kHz.
- One cold build failed on both entries, before any test: naoqi-sim's `tts` image got an empty Piper voice file from Hugging Face (its download has no `--fail`), and the engine did not start. The next cold build passed. If it recurs, it is naoqi-sim's to make the download fail loudly and retry.

## Relationship to the other specs

- **[testing.md](testing.md):** the two tiers and the hardware-free fast tier CI runs. CI is the hosted run of that strategy, with no rule of its own about what a test does.
- **[project.md](project.md):** the `qi` platform dependency each runner installs, the tooling the `check` job runs, `.github/workflows/` in the repo shape.
- **[sim.md](sim.md):** the `sim` backend and the naoqi-sim images `e2e-sim` builds and caches.
- **[AGENTS.md](../AGENTS.md):** the verification gate CI automates.

## Open questions

1. **A Python matrix.** `requires-python` has no upper bound, and `qi` ships wheels up to cp315; a second fast-tier entry on a later Python (3.13, 3.14) would cover it. Deferred until a regression on a later Python shows the need.
