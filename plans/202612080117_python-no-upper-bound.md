# Python: no upper bound

**Status:** Done

Implements the settled behavior in `specs/project.md` ("Python version"): `requires-python` becomes `>=3.12`, with no upper bound, as naoqi-sim and naoqi-viewer did on their `main`. It leaves the naoqi-sim and naoqi-viewer pins where they are (uv ignores their own `<3.14`), and a Python matrix in CI ([ci.md](../specs/ci.md), open question 1).

## Scope

- `pyproject.toml` — `requires-python = ">=3.12"`
- `uv.lock` — re-locked for the wider range
- `src/naoqi_bridge/real_robot.py` — the missing-`qi` message says "CPython 3.12 or later"
- `specs/project.md`, `specs/robot.md`, `specs/ci.md`, `specs/_overview.md`, `README.md`, `docs/getting-started.md`, `docs/reference/backends.md` — the range, and why it is open-ended

## Steps

1. Drop the bound, `uv lock`.
2. Check the libqi index: `qi` has cp314 and cp315 wheels for macOS arm64, Linux x86_64 and Windows x64.
3. Run the fast tier on Python 3.14 in a separate environment: `UV_PROJECT_ENVIRONMENT=… uv sync --locked --python 3.14 --all-extras`, then pytest.

## Verification

Lint, format check, type check and the fast tier on 3.12 (the dev venv); the fast tier on 3.14.6 with every extra: 312 passed (Dec 8, 2026).
