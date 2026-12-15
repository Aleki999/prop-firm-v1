from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol


@dataclass
class BrokerAccount:
    balance: float
    equity: float
    positions: list          # [{ticket, symbol, side, lots, entry, stop, profit}]
    closed_today: list       # [{ticket, symbol, pnl}] realized since the last sync


@dataclass
class Fill:
    ok: bool
    ticket: Optional[str] = None
    price: Optional[float] = None
    message: str = ""


class Broker(Protocol):
    def snapshot(self, account: dict) -> BrokerAccount: ...
    def place(self, account: dict, symbol: str, side: str, lots: float, stop: float,
              target: Optional[float] = None, comment: str = "propcopilot") -> Fill: ...
    def flatten(self, account: dict) -> list[Fill]: ...
