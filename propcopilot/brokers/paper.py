"""Paper broker: fills at the signal price, keeps nothing outside the portfolio."""
from __future__ import annotations

import uuid
from typing import Optional

from .base import BrokerAccount, Fill


class PaperBroker:
    def __init__(self, **_):
        self.orders: list = []

    def snapshot(self, account: dict) -> BrokerAccount:
        raise NotImplementedError("paper accounts are tracked by the portfolio itself")

    def place(self, account: dict, symbol: str, side: str, lots: float, stop: float,
              target: Optional[float] = None, comment: str = "propcopilot", price: Optional[float] = None) -> Fill:
        ticket = "P" + uuid.uuid4().hex[:8]
        self.orders.append({"account": account.get("login"), "ticket": ticket, "symbol": symbol, "side": side,
                            "lots": lots, "stop": stop, "target": target})
        return Fill(True, ticket, price, "paper fill")

    def flatten(self, account: dict) -> list[Fill]:
        return []
