"""libqi's transport settings for the bridge's qi sessions (specs/robot.md "Objects
from the robot").

Shared by every backend that talks qi: ``RealNaoqiRobot.connect()`` (so the ``sim``
backend's ``SimNaoqiRobot`` too) and ``acquire_sim``, which connects to naoqi-sim
before the bridge does. No ``qi`` import: it only sets the environment libqi reads.
"""

from __future__ import annotations

import os
from collections.abc import MutableMapping

__all__ = ["CAPABILITIES_VARIABLE", "METAOBJECT_CACHE", "accept_metaobject_cache"]

# libqi's transport capabilities, read from the environment once, at the process's
# first connection; MetaObjectCache is the one the bridge adds.
CAPABILITIES_VARIABLE = "QI_TRANSPORT_CAPABILITIES"
METAOBJECT_CACHE = "MetaObjectCache"


def accept_metaobject_cache(environ: MutableMapping[str, str] | None = None) -> None:
    """Tell libqi the client reads objects sent with the metaobject cache, by adding
    ``MetaObjectCache`` to ``QI_TRANSPORT_CAPABILITIES`` (``environ``: os.environ by
    default). A value already there is kept, a capability it names left alone, and one
    it disables (``-MetaObjectCache``) stays disabled.

    The capability is negotiated per connection: a NAOqi that doesn't offer the cache
    doesn't use it, one that does uses it on both sides, and one that uses it even when
    the client declines (a Pepper's NAOqi 2.5.10.7) is now read correctly."""
    env = os.environ if environ is None else environ
    current = env.get(CAPABILITIES_VARIABLE, "")
    names = [name.strip() for name in current.split(":") if name.strip()]
    if any(name.lstrip("+-") == METAOBJECT_CACHE for name in names):
        return
    env[CAPABILITIES_VARIABLE] = ":".join([*names, METAOBJECT_CACHE])
