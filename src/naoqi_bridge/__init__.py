"""naoqi-bridge: drive a Naoqi robot (a real one, a simulated one, or the offline fake) from Python, MCP or WebSocket."""

from .awareness import AwarenessReport
from .bridge import (
    BehaviorInfos,
    JointsState,
    LocalizedString,
    NaoqiBridge,
    PostureState,
    TouchEvent,
)
from .camera import CameraFrame
from .config import (
    AudioStream,
    AwarenessSettings,
    Backend,
    CameraResolution,
    CameraStream,
    CameraStreams,
    ConfigError,
    JointsStream,
    NaoqiBridgeConfig,
    PerceptionModuleSettings,
    PerceptionSettings,
    RobotSettings,
    SimSettings,
    SimSpawn,
    StreamSettings,
    ViewerSettings,
)
from .errors import (
    BridgeError,
    CommandFailedError,
    MotorsOffError,
    NotPlayingError,
    NotRunningError,
    ViewerError,
)
from .events import Event
from .microphone import MicChunk
from .observable import CHANGE_HISTORY, Observable
from .perception import (
    Face,
    FaceReport,
    PeopleReport,
    PerceptionSource,
    Person,
    PersonDeparture,
)
from .robot import (
    Camera,
    EngagementMode,
    RobotConnectionError,
    TouchPart,
    TrackingMode,
)

__all__ = [
    "CHANGE_HISTORY",
    "AudioStream",
    "AwarenessReport",
    "AwarenessSettings",
    "Backend",
    "BehaviorInfos",
    "BridgeError",
    "Camera",
    "CameraFrame",
    "CameraResolution",
    "CameraStream",
    "CameraStreams",
    "CommandFailedError",
    "ConfigError",
    "EngagementMode",
    "Event",
    "Face",
    "FaceReport",
    "JointsState",
    "JointsStream",
    "LocalizedString",
    "MicChunk",
    "MotorsOffError",
    "NaoqiBridge",
    "NaoqiBridgeConfig",
    "NotPlayingError",
    "NotRunningError",
    "Observable",
    "PeopleReport",
    "PerceptionModuleSettings",
    "PerceptionSettings",
    "PerceptionSource",
    "Person",
    "PersonDeparture",
    "PostureState",
    "RobotConnectionError",
    "RobotSettings",
    "SimSettings",
    "SimSpawn",
    "StreamSettings",
    "TouchEvent",
    "TouchPart",
    "TrackingMode",
    "ViewerError",
    "ViewerSettings",
]
