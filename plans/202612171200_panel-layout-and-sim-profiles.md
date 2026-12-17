# The panel's layout, and the sim profiles on the webcam

**Status:** Done

Implements the layout part of [specs/control_panel.md](../specs/control_panel.md) "The UI" as revised, and the profiles of [specs/config.md](../specs/config.md) "Example files" and [specs/sim.md](../specs/sim.md).

## Scope

- **The Robot tab in the order of use.** It was one flat list of headings: hard to read, and the most used controls weren't first. Now each section sits in a frame of its own (`PAGE_CSS`), in this order:
  1. what the robot senses: the camera, the perception, the state table as one field a row;
  2. motors and posture;
  3. awareness and perception;
  4. speak and play: say, then the catalog in a two-by-two grid, then a behavior by name;
  5. the settings (language, eyes, breathing), folded;
  6. the logs, folded.
- **The picture as a mirror.** The camera (and depth) picture is flipped left to right, as the person in front of the robot sees themselves; the face boxes are mirrored with it and their labels drawn after, so they read.
- **The profiles, one item per line.** Every profile and server config is written with `json.dumps(indent=2)`.
- **The sim profiles on the webcam.** `sim-nao.json`, `sim-pepper.json`, `full.json` and the two server configs:
  - feed the top camera from the host's webcam (`video_input.top.source: "webcam"`);
  - draw the head cameras and the people NAOqi perceives in the sim's window (`cameras_display`, `people_display`);
  - render the bottom camera from the window's scene (`video_input.bottom.source: "render"`), and the sim profiles stream it.
  - `real.json`'s and `full.json`'s viewer draws them too, beside the ghost.
- **`[sim]` brings the webcam.** It is now `naoqi-sim[viewer,webcam]` (OpenCV). `check_setup` checks `cv2` with naoqi-sim and naoqi-viewer.

## Verification

- `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright` and `uv run pytest` pass.
- The page was rendered on the fake and looked at in a headless Chrome screenshot.
