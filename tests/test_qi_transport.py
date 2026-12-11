"""libqi's transport settings (specs/robot.md "Objects from the robot"): the
capability the bridge adds before the process's first qi connection. No qi needed.
"""

import pytest

from naoqi_bridge.qi_transport import accept_metaobject_cache


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (None, "MetaObjectCache"),
        ("", "MetaObjectCache"),
        ("ClientServerSocket", "ClientServerSocket:MetaObjectCache"),
        ("MetaObjectCache", "MetaObjectCache"),  # already accepted: unchanged
        (
            "RemoteCancelableCalls:+MetaObjectCache",
            "RemoteCancelableCalls:+MetaObjectCache",
        ),
        ("-MetaObjectCache", "-MetaObjectCache"),  # disabled on purpose: kept so
    ],
)
def test_the_capability_is_added_to_what_is_set_never_over_it(
    before: str | None, after: str
):
    environ: dict[str, str] = {}
    if before is not None:
        environ["QI_TRANSPORT_CAPABILITIES"] = before
    accept_metaobject_cache(environ)
    accept_metaobject_cache(environ)  # idempotent: a second connect adds nothing
    assert environ == {"QI_TRANSPORT_CAPABILITIES": after}
