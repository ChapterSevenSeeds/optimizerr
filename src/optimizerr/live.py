from __future__ import annotations

import math

from fast_channels.layers import InMemoryChannelLayer, register_channel_layer


def register_live_channel(alias: str) -> None:
    """Set up what a ChanX consumer needs to broadcast to its connections.

    By default, a connection silently stops receiving broadcasts after a day.
    """
    register_channel_layer(alias, InMemoryChannelLayer(expiry=math.inf, group_expiry=math.inf))
