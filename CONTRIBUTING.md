# Contributing

Thanks for your interest in naoqi-bridge. This page says how the project is run, so you know what to expect before you spend time on it.

## Feedback: yes, please

Issues are the way in, at [github.com/funwithagents/naoqi-bridge/issues](https://github.com/funwithagents/naoqi-bridge/issues):

- **Bug reports.** Say what you ran (the backend and the target: a Nao or a Pepper and its NAOqi version, a simulator and its version, or the fake; your OS; your config), what you expected, what happened, and the log output. A small script that reproduces it is the best possible report.
- **Reports from a Nao v6.** The author has none: the bridge runs NAOqi 2.8 on the simulator only. A report that the bridge works on one, or does not, is especially valuable, even when everything went fine. The live tier run against your robot ([docs/guides/testing.md](docs/guides/testing.md)) and the summary it prints are a good start.
- **API and design feedback.** What you would want a verb, a config field, a tool or a protocol message to do differently, and why. Pointing at the spec you are reacting to helps.
- **Questions.** If the README or a page under [docs/](docs/index.md) left you guessing, that is a documentation bug worth an issue too.

## Pull requests

Pull requests are welcome. For anything more than a small fix, open an issue first, so we agree on the approach before you write the code.

The project is spec-driven (see below): a change to behaviour updates its spec under [specs/](specs/_index.md) in the same pull request, and keeps the statuses and the spec frontmatter honest, as [AGENTS.md](AGENTS.md) describes. A change to what a user sees updates its page under [docs/](docs/index.md) too. Before pushing, run lint, format, the type check and the fast tier (the commands are below). CI runs the live tier on a simulator of each NAOqi version for every pull request, forks included, so you need neither Docker nor a robot on your machine. Contributions are under the project's license, Apache-2.0.

What 1.0 keeps stable (the names `naoqi_bridge` exports, the config's JSON, the MCP tools, the WebSocket protocol) is in the [README](README.md#compatibility): a change that breaks one of them needs a major version, so say so in the issue.

## How it is developed

- **Specs first.** Each concept has one spec under [specs/](specs/_index.md), the design with its reasons, its measurements and its open questions; [specs/_overview.md](specs/_overview.md) is the architecture. Each spec names the code and tests it governs, and a test keeps that map and the statuses honest.
- **Plans.** A settled spec becomes an implementation plan under [plans/](plans/_index.md), then code.
- **Two test tiers.** `tests/` is fast and deterministic, with no robot, no Docker and no network: the bridge and both servers on the offline fake, the robot layer against a stub `qi`. `tests-e2e/` runs the verbs, the streams, cancellation and both servers against a simulated robot or a real one; each test declares the capabilities it needs and skips where the target lacks them.
- **CI on every change**: lint, format and types; the fast tier on Linux, macOS and Windows; the live tier on a headless simulator of each NAOqi version, 2.1, 2.5 and 2.8 ([specs/ci.md](specs/ci.md)).
- **The docs are tested too.** The README's quick start, the first application and the examples the pages show run in the fast tier, and the reference pages are checked against the code ([tests/test_docs_examples.py](tests/test_docs_examples.py)).
- **[AGENTS.md](AGENTS.md) is the operating manual** for anyone, or any coding agent, working in the repository: the project map, the verification gate, how specs and plans are kept in step with the code.

## Working in a checkout

```bash
uv sync --dev                              # everything, extras included, and the two server commands

uv run ruff check .
uv run ruff format .
uv run pyright
uv run pytest                              # the fast tier, offline

uv run naoqi-sim fetch-and-build-images --naoqi 2.1   # the simulator's images, once (Docker)
uv run pytest tests-e2e -rs                # the live tier, on a simulator the harness starts
NAOQI_E2E_TARGET=real NAOQI_E2E_IP=192.168.1.42 uv run pytest tests-e2e -rs   # or on your robot; nothing moves its limbs unless you allow it
```

[docs/guides/testing.md](docs/guides/testing.md) has the live tier's variables. Without Docker or the images it skips, so it is safe to run on any machine.
