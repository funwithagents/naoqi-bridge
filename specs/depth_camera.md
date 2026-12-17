---
code:
  - src/naoqi_bridge/camera.py
  - src/naoqi_bridge/bridge.py
  - src/naoqi_bridge/config.py
  - src/naoqi_bridge/robot.py
  - src/naoqi_bridge/real_robot.py
  - src/naoqi_bridge/fake_robot.py
  - src/naoqi_bridge/naoqi_websocket_server.py
  - src/naoqi_bridge/testing/capabilities.py
tests:
  - tests/test_depth_camera.py
  - tests/test_config.py
  - tests/test_real_robot.py
  - tests/test_naoqi_websocket_server.py
  - tests/test_testing.py
  - tests-e2e/test_live_streams.py
---

# Depth camera — a Pepper's 3D sensor, beside the colour cameras (`camera.py`)

**Status:** Implemented

## Purpose

A Pepper 1.8a carries a depth sensor behind its eyes, an ASUS Xtion, which Naoqi serves through `ALVideoDevice` like the head's two colour cameras. The bridge streams it as **one more pulled feed**: the newest depth image, in millimetres, with the sensor's pose and field of view, for any number of consumers to sample or follow, as `bridge.depth_camera`. A client's perception reads how far the people and things in view are; a WebSocket client gets the depth image beside the colour frames.

It is the colour feed's design ([camera.md](camera.md)) with a different image: the same subscription, pull grid, latest-wins `Observable`, lifecycle and failure handling, so this spec states what differs and refers to that one for the rest.

### Why a feed of its own, not a third camera

The depth sensor is configured and read **beside** the colour cameras, not among them:

| | Colour | Depth |
|---|---|---|
| Config | `streams.cameras.top` / `.bottom` | `streams.depth_camera` |
| Bridge | `bridge.cameras["top"]`: a `CameraFeed` of `CameraFrame` | `bridge.depth_camera`: a `DepthCameraFeed` of `DepthFrame` |

Everything that walks `bridge.cameras` (the bridge's `start()`, the WebSocket server's `Frame` streams, a consumer's vision graph) assumes a BGR frame: a `uint8` `(h, w, 3)` `image`, a JPEG encoder, a colour detector. A depth image is one `uint16` channel. With `"depth"` as a third `Camera`, every walk would branch on the kind of frame and `CameraFrame.image` would be one of two array types that pyright can't tell apart. As its own feed, a depth frame never reaches a colour consumer by accident, and each consumer's type says which image it holds. `Camera` stays `"top" | "bottom"`.

## What the robot serves

Measured on a Pepper 1.8a (NAOqi 2.5.10.7, body `Juliette` `1.7.1`) over its network, Dec 8, 2026, Autonomous Life disabled:

- **The sensor.** `ALVideoDevice.hasDepthCamera()` is `True`; `getCameraIndexes()` is `[0, 1, 2]`, index 2 being `CameraDepth` (model 4). `ALMotion.getTransform("CameraDepth", FRAME_ROBOT, True)` works, with the colour cameras' convention (x along the optical axis, y left, z up): head level, the sensor is at (0.072, 0.034, 1.040) m, 3.4 cm left of the top camera, 4.4 cm below it and 3.3 cm behind. Its field of view is 1.0226 × 0.7966 rad (58.6° × 45.6°) at every resolution.
- **Formats.** Depth (`kDepthColorSpace`, 17) is little-endian `uint16` millimetres, 2 bytes a pixel, **0 where the sensor has no reading**. Naoqi also serves distance (21), infrared (20), raw depth (23) and XYZ (19, 12 bytes a pixel). Asked for YUV422 (9), the depth camera **silently serves depth**: only the image's colorspace field (17) tells.
- **Resolutions.** 40×30, 80×60, QQVGA (160×120) and QVGA (320×240). Asked for VGA or 4VGA, it **silently serves 80×60**.
- **Values.** In a living room, head level: no reading on about 30% of the pixels (windows in daylight, dark or glossy surfaces), the rest from 0.97 to 6.2 m (median 3.5 m). The depth image matches the top camera's picture of the room. The minimum range is not measured (nothing was closer than about 1 m).
- **Rates**, pulled flat out:

  | Pulled | Depth | Top (QVGA, YUV422) |
  |---|---|---|
  | Depth QQVGA alone | 18.0 fps, 28 ms a pull | |
  | Depth QVGA alone | 11.8 fps, 73 ms a pull | |
  | Top alone | | 12.0 fps, 71 ms a pull |
  | Top + depth QVGA | 7.8 fps | 6.7 fps |
  | Top + depth QQVGA | 11.2 fps | 10.2 fps |

  The bytes set the rate: a QVGA depth frame (153.6 KB) costs a pull what a QVGA YUV422 frame does, and the two at once halve each other. QQVGA depth beside the top camera keeps both near 10 fps, which makes it the default.

**Which robots have one.** A Pepper 1.8a. A NAO has none; a Pepper 1.8 replaced the Xtion with a stereo pair, which this spec does not cover. naoqi-sim's virtual robots (2.1 NAO, 2.5 Pepper) **report a depth camera that never produces a frame**: its depth device refuses every `putImage` ([sim.md](sim.md)).

## Core concepts / Decided

### The frame

```python
@dataclass(frozen=True)
class DepthFrame:
    frame_id: int                      # 1, 2, 3, … on this feed, counting on across sessions
    ts: float                          # time.monotonic() when the bridge received the frame
    width: int
    height: int
    data: bytes                        # uint16 little-endian, millimetres, 0 = no reading, row-major
    naoqi_ts: float                    # Naoqi's capture timestamp, seconds on the robot's clock
    camera_transform: tuple[float, ...]  # 16 floats, a row-major 4×4: sensor → FRAME_ROBOT, read with the frame
    fov: tuple[float, float]           # horizontal and vertical field of view, radians

    @property
    def depth(self) -> npt.NDArray[np.uint16]: ...  # (height, width), a read-only view of data
```

- Every field means what it means on `CameraFrame` ([camera.md](camera.md) "The frame"), but `data` and the array view: one channel, `uint16` in millimetres, 0 where the sensor has no reading. `depth` is a read-only, zero-copy view (`np.frombuffer(data, "<u2")`), built only when asked.
- **No `image` property.** A vision graph that reads `image` from frames must not take a depth frame for a picture by accident.
- **A point from a pixel.** Naoqi's depth is the distance along the optical axis (its distance colorspace, 21, is the distance to the sensor; the two are equal at the image's centre). For pixel `(u, v)` (normalised to 0–1, origin top-left) with depth `d` > 0, a pinhole gives the point in the sensor's frame as `(d, d · (1 − 2u) · tan(fov[0] / 2), d · (1 − 2v) · tan(fov[1] / 2))`, x forward, y left, z up. Through `camera_transform` it is a point in FRAME_ROBOT. The bridge does not build point clouds: a consumer that wants one has what it needs in the frame.
- **Pairing with a colour frame.** The sensors sit centimetres apart and capture at their own moments. Each frame carries its own pose, field of view and `naoqi_ts`, so a consumer pairs and projects them; the bridge does not register one image onto the other.

### The feed

```
DepthCameraFeed()
  .enabled -> bool
  .running -> bool
  async .start(robot, settings) / async .stop()   # the bridge's to call
  .latest() -> DepthFrame | None
  .published_count -> int
  .frames() -> AsyncIterator[DepthFrame]          # latest-wins; ends with the session
  async .wait_for(predicate) -> DepthFrame
```

`CameraFeed`'s contract, word for word ([camera.md](camera.md) "The feed"): a bridge task pulls every `1 / fps` on a grid of the loop's clock, follows an overrun read at once, publishes a frame only when its `naoqi_ts` is new, logs one `WARNING` after `CAMERA_DOWN_S` of failing reads or of no new frame (and one `INFO` when reads work again), keeps the last frame meanwhile, and publishes `None` at `stop()`. `frames()` and `wait_for` raise `BridgeError` when the depth camera is disabled (naming `streams.depth_camera.enabled`) and `NotRunningError` outside a session, at the call; `latest()` never raises. The log lines and errors say "depth camera".

**One implementation.** `CameraFeed` and `DepthCameraFeed` are two subclasses of one generic pulled feed in `camera.py`, which holds the observable, the counter, the task and the pull. Each subclass says how to subscribe, read, unsubscribe and build its frame. Nothing about the pull is written twice.

### Lifecycle and the robot without one

- **`bridge.depth_camera` exists from construction**, enabled or not, like `bridge.cameras` ([camera.md](camera.md) "The feed"), so a consumer wires itself before the session starts.
- **`connect()` asks the robot first**, when `streams.depth_camera.enabled` is set: the `depth_camera` capability (`ALVideoDevice.hasDepthCamera()`, [bridge.md](bridge.md) "Capabilities"), never its model ([robot.md](robot.md) "The robot"). A robot that has none fails `connect()` with **`NotSupportedError`** ("this robot has no depth camera; disable streams.depth_camera") before anything is subscribed, and `connect()` tears down what came up, as for any failed connection ([bridge.md](bridge.md) "Construction and lifecycle"). The bridge never pretends: a config that asks for depth on a NAO is a mistake to report, not a stream to leave silently empty.
- **`start()`** starts the depth feed after the colour cameras, when `streams.depth_camera.enabled` is set.
- **A camera that answers but never serves** (a naoqi-sim) starts, then warns once after `CAMERA_DOWN_S` that nothing feeds it, as the colour feed does for a sim's unfed camera.
- **`stop()`** stops the depth feed before the colour cameras: it cancels the task, publishes `None`, and unsubscribes on the robot.

### Config: `streams.depth_camera`

```json
"streams": {
  "cameras": { "top": { "enabled": true } },
  "depth_camera": { "enabled": true, "resolution": "qqvga", "fps": 10 }
}
```

```python
type DepthCameraResolution = Literal["qqvga", "qvga"]

@dataclass(frozen=True)
class DepthCameraStream(JsonConfig):
    enabled: bool = False
    resolution: DepthCameraResolution = "qqvga"
    fps: int = 10                      # an integer, 1 to 30
```

- `resolution` is `qqvga` (the default: 38.4 KB a frame, about 10 fps beside the top camera) or `qvga` (153.6 KB). **`vga` and `4vga` are `ConfigError`s** naming `streams.depth_camera.resolution`: the robot would serve 80×60 for them.
- `fps` is checked as a colour camera's is (an integer, 1–30), the same rate asked of Naoqi and pulled.
- The colorspace is not configurable: depth in millimetres. Distance, infrared, raw depth and XYZ are left out (open question 2).
- Off by default, as every stream.

### The seam ([robot.md](robot.md))

```python
@dataclass(frozen=True)
class DepthCameraRead:
    width: int
    height: int
    data: bytes                        # uint16 little-endian, millimetres, 0 = no reading
    naoqi_ts: float
    fov: tuple[float, float]
    transform: tuple[float, ...]       # ALMotion.getTransform("CameraDepth", FRAME_ROBOT, True)

class NaoqiRobot(Protocol):
    def read_capabilities(self) -> frozenset[RobotCapability]: ...   # "depth_camera" in it: this robot has one
    def subscribe_depth_camera(self, resolution: DepthCameraResolution, fps: int) -> None: ...
    def read_depth_camera(self) -> DepthCameraRead | None: ...   # None: Naoqi returned no image
    def unsubscribe_depth_camera(self) -> None: ...
```

- `RealNaoqiRobot`: `depth_camera` is in `read_capabilities()` when `ALVideoDevice.hasDepthCamera()` says so ([robot.md](robot.md) "The consumed slice"). `subscribe_depth_camera` clears the stale handles of `NaoqiBridgeCameraDepth` (`_0` … `_6`, as for the colour cameras), then `subscribeCamera("NaoqiBridgeCameraDepth", 2, code, 17, fps)`. `read_depth_camera` is the colour read's three calls (`getImageRemote`, `getTransform("CameraDepth", 2, True)`, `releaseImage`) through the same private helper, and **checks what came back**: an image whose colorspace isn't 17, or whose buffer isn't `width × height × 2` bytes, is a failed read (`ValueError`, logged and retried by the feed), since Naoqi substitutes silently. `unsubscribe_depth_camera` gives the handle back; `close()` gives back one still held.
- Constants in `robot.py`: `DEPTH_CAMERA_INDEX = 2`, `DEPTH_CAMERA_NAME = "CameraDepth"`, `DEPTH_CAMERA_SUBSCRIBER_NAME = "NaoqiBridgeCameraDepth"`, `DEPTH_COLORSPACE = 17`. The resolution codes are the colour cameras'.

### `fake` backend support

- `FakeNaoqiRobot.CAPABILITIES` holds no `depth_camera`: the fake is a NAO V5, which has none. A test adds it on the class, as it sets `PEPPER`; the two are independent (a Pepper 1.8 has none either).
- The depth camera is paced like the fake's colour cameras: a new frame every `camera_period_s` (the subscribed `1 / fps` while it is `"fps"`), the same one in between, frozen while it is `None`.
- The image, deterministic and different frame to frame: row 0 has no reading (0); every other pixel is `1000 + 4000 · x / (width − 1) + index mod 256` mm, a ramp from 1 m on the left to 5 m on the right that the frame index shifts. `fov` and `transform` are the Pepper 1.8a's above (`FAKE_DEPTH_CAMERA_FOV`, `FAKE_DEPTH_CAMERA_TRANSFORM`).
- `subscribe_depth_camera` and `unsubscribe_depth_camera` are recorded in `commands`; reads are not.

### The WebSocket server ([naoqi-websocket-server.md](naoqi-websocket-server.md))

When the config enables the depth camera, a task per client session follows `bridge.depth_camera.frames()` and sends a `DepthFrame` message per frame it gets:

```
{"id": "DepthFrame", "payload": {frameId, width, height, format: "uint16le", unit: "mm",
  data: base64 of the raw depth, cameraTransform: [16 floats], fov: [h, v]}}
```

- **Raw, not PNG.** JPEG cannot carry 16 bits. A 16-bit PNG would be smaller on the wire but costs an encode per frame, and a browser's canvas reads PNGs at 8 bits; raw little-endian `uint16` is one `Uint16Array` (or `numpy.frombuffer`) away in any client. At QQVGA and 10 fps it is 384 KB/s before base64, on the host's own link to its client, not the robot's.
- **An addition:** a new message, so `protocolVersion` stays 3 (a client ignores ids it doesn't know).
- Latest-wins, as `Frame`: a slow client skips depth frames rather than lagging.

The MCP server exposes no depth camera, as it exposes no colour camera ([camera.md](camera.md) open question 7).

### Testing ([testing.md](testing.md), [testing_support.md](testing_support.md))

`tests/` on the fake (`depth_camera` among its `CAPABILITIES`) and a stub `qi`:
- the feed publishes each new depth frame once, in order, `frame_id` from 1; `latest()` is `None` outside a session; `frames()` ends with it;
- `depth` is a read-only `(height, width)` `uint16` view of `data` with the fake's values; `fov` and `camera_transform` are what the fake served;
- `frames()` on a disabled depth camera raises `BridgeError` naming `streams.depth_camera.enabled`, on a stopped bridge `NotRunningError`;
- the bridge subscribes the depth camera with the configured settings only when enabled, and gives it back at `stop()`;
- a robot without one (the fake's default) fails `connect()`, and a `start()` that connects, with `NotSupportedError`, the robot closed and nothing subscribed;
- a failing depth read keeps the last frame and warns once after a shortened `CAMERA_DOWN_S`;
- the config: the default block, `qqvga` / `qvga` accepted, `vga` / `4vga` and a bad `fps` refused with their key paths;
- on a stub `qi`: `read_capabilities` asks `hasDepthCamera`; the subscription clears the stale handles then asks index 2 in colorspace 17; a read pulls the image, then `CameraDepth`'s pose, then releases; a buffer in another colorspace or of the wrong size is a `ValueError`;
- the WebSocket session sends a `DepthFrame` per published frame whose decoded data is the frame's.

**Live tier.** A new probed capability, **`depth_camera`**: Naoqi serves depth frames. Absent on naoqi-sim (whose depth device is fed nothing, though it reports one), elsewhere `ALVideoDevice.hasDepthCamera()`. A test gated on it enables the depth camera at `qqvga`, 10 fps, waits up to 3 s for `latest()`, and asserts a 160×120 frame of `width × height × 2` bytes, a plausible pose (last row `0 0 0 1`, the sensor between 0.85 and 1.3 m on a Pepper), a field of view between 0.5 and 1.5 rad each way, readings on at least a tenth of the pixels and every reading under 10 m, and at least 5 frames in the next second; it records the rate and the share of pixels read. It runs on a real Pepper 1.8a only: not in CI, which has only sims. On the Pepper 1.8a (Dec 8, 2026, the head down at rest, Autonomous Life off), three runs gave 6, 7 and 7 fps at 10 asked, with readings on 75 to 77% of the pixels: the sensor serves somewhat below the rate asked at QQVGA (8 new frames a second pulled flat out at 10 asked, 18 at 30).

## Relationship to the other specs

- **[camera.md](camera.md):** the colour feeds, whose pull, lifecycle and failure handling the depth feed shares; `camera.py` holds both.
- **[config.md](config.md):** the `streams.depth_camera` block; `DepthCameraStream`, `DepthCameraResolution`.
- **[bridge.md](bridge.md):** `bridge.depth_camera`; its place in `start()` / `stop()`; `NotSupportedError` for a robot without one; `DepthFrame` exported from the front door.
- **[robot.md](robot.md):** the three seam methods and the `depth_camera` capability, `DepthCameraRead`, the constants; the fake's `CAPABILITIES` and paced depth frames.
- **[naoqi-websocket-server.md](naoqi-websocket-server.md):** the `DepthFrame` message.
- **[testing_support.md](testing_support.md):** the `depth_camera` capability.
- **[sim.md](sim.md):** a sim reports a depth camera it never feeds.

## Open questions

1. **Who reads it first.** Nothing in this repo consumes depth beyond the WebSocket stream. The first consumer (distances to the people in view, obstacles in front, an agent asking how far something is) will say whether the frame needs more: the point cloud, or a depth registered onto the colour image.
2. **Other formats.** Distance, infrared, raw depth and XYZ are left out. Infrared would show what the sensor sees in the dark; XYZ is six times the bytes of what a consumer computes from depth, field of view and pose.
3. **Unmeasured on the robot:** the sensor's minimum range (whether depth tells "someone is close" at the distances an interaction happens at); whether Autonomous Life's people perception, reading the sensor in 3D, competes with the bridge's subscription; whether the depth and colour cameras' `naoqi_ts` share a clock.
4. **A Pepper 1.8's stereo pair.** A different sensor (two images side by side, index 3); a block and a feed of its own if it is ever supported.
5. **naoqi-sim rendering depth**, which would put the live test in CI. A 3D scene renderer can produce depth, but NAOqi's depth device refuses `putImage`, so the injection path is naoqi-sim's question.
