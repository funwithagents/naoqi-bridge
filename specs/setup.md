---
code:
  - src/naoqi_bridge/setup.py
  - src/naoqi_bridge/config.py
tests:
  - tests/test_setup.py
---

# The setup contract (`naoqi_bridge.setup`)

**Status:** Implemented

## Purpose

An application that runs the bridge has to set it up before a session can start: choose the backend, edit the config, install the extra the config needs, check that the machine has what a session will ask of it (libqi, Docker, naoqi-sim's images) and get what can be got ahead of time. `naoqi_bridge.setup` says all of that **as plain data**, so an application sets the bridge up without knowing it: it implements version 1 of the **module contract** that app-setup's panels are drawn from (the funwithagents `app-setup` library, its `specs/module-contract.md`). The [control panel](control_panel.md) is its first user; any other app built on app-setup gets the same Setup tab for the bridge.

The module is a reader and a checker. It never installs a package and never runs uv (that is the host app's business), and the bridge itself never imports it.

## Core concepts / Decided

### The `setup` module

`naoqi_bridge.setup` exposes seven functions over the **bridge's config document**, the object `NaoqiBridgeConfig.from_dict` takes:

```python
def config_schema() -> dict: ...
def required_extras(config: dict) -> list[str]: ...
def check_config(config: dict) -> list[dict]: ...
def check_setup(config: dict, *, base_dir: str | None = None) -> list[dict]: ...
def prepare(
    config: dict, item: str, *, on_progress: Callable[[dict], None] | None = None, base_dir: str | None = None
) -> None: ...
def options(name: str, config: dict, *, base_dir: str | None = None) -> list[dict]: ...
def probe(config: dict, *, base_dir: str | None = None) -> dict: ...
```

They take and return JSON-compatible data and are synchronous. Nothing in the module imports `qi`, `naoqi_sim` or `naoqi_viewer` at module level: `config_schema`, `required_extras` and `check_config` read nothing but the config and run on the base install with no network. `check_setup` also tries imports and asks the local Docker, still with no network. `prepare` and `probe` may use the network. `options` has no list to offer.

The module imports nothing from app-setup: the contract is plain data. app-setup is a test dependency only, for its conformance check (below).

### The schema: one field, the blocks as raw JSON

`config_schema()` returns `{"contract": 1, "distribution": "naoqi-bridge", "title": "Naoqi robot", "schema": …}`, the same value on every call. The schema is an object with these properties. None is required: every block of the config is optional ([config.md](config.md)).

| Property | In the schema | Drawn as |
|---|---|---|
| `backend` | a string, `enum` `real` / `sim` / `fake`, default `fake`, the loader's own default | a dropdown |
| `robot` | a free-form object: where the real robot is (`ip`, `port`, `connect_timeout_s`) | raw JSON |
| `streams` | a free-form object: joints, audio, cameras, depth camera | raw JSON |
| `perception` | a free-form object: the faces and the people | raw JSON |
| `state` | a free-form object: the robot's state set at `start()` and put back ([state.md](state.md)) | raw JSON |
| `sim` | a free-form object: `spawn` and naoqi-sim's own config | raw JSON |
| `exclusive` | a free-form object: behaviours that play alone (`x-advanced`) | raw JSON |
| `viewer` | a free-form object: the naoqi-viewer mirror window (`x-advanced`) | raw JSON |

- **The blocks are not modules.** They never change shape with a choice, and they are nested and documented in [config.md](config.md) and the configuration reference. The form edits them as JSON, and the bridge's own loader checks them (`check_config`, below). The schema does not re-declare them field by field, so nothing in them can drift from the loader.
- **`backend` is the one field.** It is a plain choice of three, not a module `oneOf`, because the blocks under it do not change with it: one file goes from `fake` to `sim` or `real` by changing `backend` alone ([config.md](config.md)).
- **No `fields.py`.** With one field, the schema is written out in `setup.py`. A field declared as data (the `Field` helper some sibling libraries copy) pays off with several fields; it can come with the second.
- Every free-form object carries `"additionalProperties": true`, a `title` and a `description`, as the contract's subset requires. `exclusive` and `viewer` are `x-advanced`: a first-time user does not need them. `robot`, `streams`, `perception`, `state` and `sim` are not, since they are where a user names the robot's address, turns a camera on or chooses the simulated NAOqi.

### `required_extras`

The bridge's extras this config needs, as requirement strings:

| Requirement | When |
|---|---|
| `naoqi-bridge[sim]` | `backend` is `sim`. The bridge imports naoqi-sim to start a sim and also to borrow one (it reads the running sim's status), so the extra is needed whatever `sim.spawn` says ([sim.md](sim.md)) |
| `naoqi-bridge[viewer]` | `viewer.enabled` is `true` and `backend` is `real`. On `sim`, the `sim` extra brings naoqi-viewer already. On `fake`, the viewer is skipped with a warning ([viewer.md](viewer.md)) |

It reads only those fields, never raises, and ignores anything malformed (an unknown backend, a `viewer` that is not an object): `check_config` reports those.

`qi` is not an extra. It is a base dependency with a platform marker ([project.md](project.md)), so it appears in `check_setup` (below), not here.

### `check_config`

Every problem that makes the bridge refuse this config, each `{"path": <JSON Pointer>, "message": …}`, `[]` when it is accepted.

- **One validation path.** The config goes through `NaoqiBridgeConfig.from_dict`, the loader every constructor uses, so what `check_config` accepts is what the bridge accepts. The loader stops at the first error, so this reports one problem at a time. The message is the `ConfigError`'s, word for word.
- **The pointer comes from the error's key.** `ConfigError.key` is the offending key path (`streams.cameras.top.fps` → `/streams/cameras/top/fps`). An unknown key's error carries no key, so its pointer is read from the message, which quotes the full path (`unknown key 'streams.foo'` → `/streams/foo`). A message about the document as a whole has the pointer `""`.
- **A missing extra is not a config problem.** The loader refuses `backend: "sim"` without naoqi-sim, and `viewer.enabled` without naoqi-viewer: the config is fine, the machine is not. The contract puts that in `check_setup`, so the loader raises those two as **`MissingExtraError`**, a `ConfigError` subclass in `config.py` that carries the extra (`naoqi-bridge[sim]`, `naoqi-bridge[viewer]`), with the same message as before. `check_config` drops a `MissingExtraError`. Nothing is lost: those checks are the last the loader makes (every block is parsed first, and `robot.ip` is checked before them), so a config refused only for an extra has no other problem.
- **What stays unchecked without the extra.** Without naoqi-sim, the loader cannot check `sim.config` (naoqi-sim's own config), and it leaves it unchecked ([config.md](config.md), "The `sim` block"). The same goes for `viewer.config` without naoqi-viewer. A config can then pass `check_config` and be refused once the extra is installed. The Setup tab shows the missing extra meanwhile, and a check after the install reports the refusal.

It constructs no robot and reads no environment.

### `base_dir`

The four functions that look at the machine take `base_dir`, the folder a config's relative paths are relative to. The bridge's config names no file of its own, so they accept it and ignore it. naoqi-sim's config can name files (a video or audio file to play into the sim). The bridge's loader reads them as naoqi-sim reads a dict, relative to the working directory, and this module does not look at them.

### `check_setup`

What this machine is missing to run the config. Each item is `{"id", "title", "status", "detail", "preparable", "required"}`, and the function is asked only about a config `check_config` accepts. `required` says whether a session can start without the item. The items come in this order:

1. **libqi** (`package:qi`), when `backend` is `real` or `sim`: both reach Naoqi over a `qi` session. Found by trying `import qi`. `ready` ("Installed."); else `missing`: no libqi wheel exists for this platform (macOS x86_64, Linux aarch64, Windows arm64), which runs the fake only ([project.md](project.md)). Never preparable, required.
2. **The bridge's extras**: one item per requirement of `required_extras`, `extra:naoqi-bridge[sim]` / `extra:naoqi-bridge[viewer]`, found by trying the imports the extra provides (`naoqi_sim` and `naoqi_viewer` for `sim`, `naoqi_viewer` for `viewer`). `ready` ("Installed."), else `missing` with the reason and the install hint. Never preparable, required.
3. **For a sim the bridge may start** (`backend` `sim`, `sim.spawn` not `never`, naoqi-sim importable). A borrowed sim (`spawn: "never"`) needs neither item: it was started with its own images.
   - **Docker** (`docker`): naoqi-sim runs the simulated NAOqi in containers. Asked as naoqi-sim asks it (`docker_images.require_docker()`: the command exists and `docker info` answers). `ready`, else `missing` ("Docker is not available: install it or start it (Docker Desktop, OrbStack)"). Never preparable, required.
   - **The images** (`images:naoqi-<version>`, `<version>` being `sim.config.naoqi.version`, else the bridge's default `2.1`, [sim.md](sim.md)): the version's NAOqi image and the engines' images, built by this naoqi-sim and verified. Asked as a sim's start asks it (`docker_images.check_images(version)`, which downloads and builds nothing). `ready`; `missing` with naoqi-sim's reason (not built, built by another naoqi-sim, built from other recipes, not verified); `unknown` while Docker is missing (it cannot be asked). **Preparable, and required**: a sim does not build its images when it starts. It refuses to start without them. With `spawn: "auto"` and a sim already running, the session would borrow it and need no images, but a check cannot count on a sim that may be gone by Start.

   An exception from naoqi-sim other than its own errors (a change upstream) gives an `unknown` item, never a raise.

Left out on purpose: **Aldebaran's meshes** for the viewer (`naoqi-viewer fetch-meshes`). Their license must be accepted by typing `yes` twice in a terminal, so `prepare` cannot fetch them. The viewer runs without them on its placeholder model, so they would be an item that is neither required nor preparable, which the contract has no room for ([viewer.md](viewer.md)).

It is local: imports, the environment, the local Docker, no network. Asking Docker (`docker info`, then an inspect per image) takes a few seconds (4 s measured on a Mac with OrbStack), and longer when Docker Desktop is starting.

### `prepare`

`prepare(config, "images:naoqi-<version>", on_progress=…)` fetches, builds and verifies that version's images: naoqi-sim's `fetch_and_build_images([version])`, the same work as `uv run naoqi-sim fetch-and-build-images --naoqi <version>`. That means gigabytes of downloads and tens of minutes the first time.

- **Idempotent.** Images already `ready` report `1.0` and return at once.
- **Progress.** One report as it starts (`fraction` `None`: naoqi-sim reports no share done), then each line naoqi-sim logs while it works, as the progress `message` (a handler on the `naoqi_sim` logger for the call), then `1.0` when it is done.
- **Failures.** Docker missing, a failed download, a failed build or boot: raised as `BridgeError("Could not build the NAOqi <version> images: <naoqi-sim's reason>")`, chained.
- **Its own thread.** naoqi-sim's call is async, and `prepare`'s caller may already run a loop. It runs `asyncio.run` on a thread of its own and waits for it, as `probe` does.
- Any other `item` raises `ValueError` naming it.

### `options`

The bridge's config has no field whose choices come from the machine, so `options` returns `[]` for every name. Discovering robots on the network (mDNS, `_naoqi._tcp`) to fill `robot.ip` is the natural first list (open question 1).

### `probe`

`probe(config)` runs the config once, briefly, and never raises. It returns `{"ok", "message", "duration_s"}`.

- A config with a problem gives `ok: false` with its first problem, and the probe connects to nothing.
- Otherwise it **connects** a bridge and disconnects it at once (`connect()` / `disconnect()`, [bridge.md](bridge.md) "Construction and lifecycle"). A connection subscribes nothing and moves nothing, and it checks the config against what the robot offers, so a stream the robot can't serve is reported here. The one thing the probe turns off is the viewer, which a connection would open: a probe opens no window. The `sim` block and the backend stay as they are.
- On success, `ok: true` and `"Connected to the <backend> robot (<a NAO / a Pepper / an unknown robot> <body version>, motors <on/off>), then disconnected."`. On failure, `ok: false` with the reason (`RobotConnectionError`, a sim that could not start, `NotSupportedError` for a stream the robot lacks).
- **On `sim` it may start a sim.** With `spawn` `auto` or `always` and no sim running, the bridge starts one and stops it after, which takes 15 to 60 s. That is what running the config means, so the probe does it.
- It runs `asyncio.run` on a thread of its own, since the caller may be on a loop's thread.

### The conformance check

`tests/test_setup.py` runs app-setup's `check_contract(setup, examples)` over every config document the repo ships: each profile in `examples/configs/`, and the `bridge` block of each server config in `examples/server_configs/`. It checks the shape of every answer, the defaults and the schema against `check_config`. app-setup is in the `demo` dependency group ([control_panel.md](control_panel.md)), so the fast tier has it.

## Open questions

1. **Robots on the network.** `options("robots", config)` could list the Naos and Peppers announcing `_naoqi._tcp` over mDNS, with `fields` `{"robot": {"ip": …}}`, drawn next to the `robot` block. That needs the block to be a field object rather than raw JSON, or the form to accept `x-options` on a free-form object. Deferred until a user asks.
2. **The meshes.** If naoqi-viewer gains a non-interactive way to accept the meshes' license (the license shown in the page, accepted there), the meshes become a preparable item that is not required. Deferred to naoqi-viewer.
