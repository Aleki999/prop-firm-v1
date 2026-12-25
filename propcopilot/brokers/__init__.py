"""Broker adapters. Each adapter reads account state and (optionally) places orders.

* ``paper``  - in-process simulated fills, used for dry runs and tests.
* ``mt5bridge`` - MetaTrader 5 through the PropCopilotBridge EA and plain files.
               Works on macOS (MetaTrader 5 for Mac), Windows and Wine.
* ``mt5``    - MetaTrader 5 terminal through the official ``MetaTrader5`` Python
               package (Windows only, terminal running and logged in).

Adapters are deliberately thin: every order goes through Portfolio.plan()
(the guard) first, and nothing is sent unless the CLI is given ``--execute``.
"""
from .base import Broker, BrokerAccount, Fill


def get_broker(kind: str, **kw) -> Broker:
    kind = (kind or "paper").lower()
    if kind == "paper":
        from .paper import PaperBroker
        return PaperBroker(**kw)
    if kind == "mt5bridge":
        from .mt5bridge import MT5BridgeBroker
        return MT5BridgeBroker(**kw)
    if kind == "mt5":
        from .mt5 import MT5Broker
        return MT5Broker(**kw)
    raise ValueError(f"unknown broker {kind!r} (paper, mt5bridge, mt5)")


__all__ = ["Broker", "BrokerAccount", "Fill", "get_broker"]
