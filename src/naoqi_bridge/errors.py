"""The bridge's own error types (specs/bridge.md "Errors").

Their own module so the bridge's parts (``bridge.py``, ``microphone.py``) raise them
without importing each other.
"""

__all__ = [
    "BridgeError",
    "BusyError",
    "CommandFailedError",
    "MotorsOffError",
    "NotConnectedError",
    "NotPlayingError",
    "NotRunningError",
    "NotSupportedError",
    "ViewerError",
]


class BridgeError(RuntimeError):
    """The base of the bridge's errors; raised as such for lifecycle and stream misuse:
    starting a running bridge, using a stream the config disabled."""


class NotRunningError(BridgeError):
    """A verb or ``audio_input()`` on a bridge that isn't running."""


class NotConnectedError(NotRunningError):
    """The same on a bridge that isn't even connected, and what the reads raise there:
    ``robot``, ``robot_info``, ``capabilities``, ``is_awake()``. A ``NotRunningError``,
    so code that catches that one is unchanged."""


class NotPlayingError(BridgeError):
    """A catalog stop verb for an item that isn't playing."""


class MotorsOffError(BridgeError):
    """A verb that moves the body while the robot's motors are off (call ``wake_up()``)."""


class BusyError(BridgeError):
    """A verb that speaks or moves while an exclusive catalog item plays, or an
    exclusive item started while something else is in flight (specs/bridge.md
    "Exclusive behaviors"). Nothing was sent to the robot."""


class NotSupportedError(BridgeError):
    """A verb or a config the robot can't serve by its make: ``sit_down()`` on a
    Pepper, which has no Sit posture (specs/bridge.md "The robot"); a stream it doesn't
    offer at ``connect()`` (specs/bridge.md "Capabilities")."""


class CommandFailedError(BridgeError):
    """The robot failed a verb; a Naoqi exception is chained as ``__cause__``."""


class ViewerError(BridgeError):
    """``connect()`` couldn't open the viewer (specs/viewer.md); naoqi-viewer's
    ``LaunchError`` is chained as ``__cause__``."""
