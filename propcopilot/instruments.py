"""Instrument specs and position sizing (risk in currency -> lots/contracts).

``point_value`` is the account-currency P&L of a 1.0 price move for 1 lot /
1 contract. CFD contract sizes differ between brokers (indices especially):
override any entry with ``--instruments my.json`` or ``Portfolio.instruments``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Instrument:
    symbol: str
    point_value: float          # P&L per 1.0 price move per lot, in quote currency
    lot_step: float = 0.01
    min_lot: float = 0.01
    max_lot: float = 100.0
    quote: str = "USD"          # quote currency of point_value
    base: str = ""
    group: str = ""             # correlation group for exposure checks

    def value_per_point_usd(self, price: float, fx_to_usd: Optional[float] = None) -> float:
        if self.quote == "USD":
            return self.point_value
        if self.base == "USD" and price > 0:   # e.g. USDJPY, USDCAD: quote -> USD at the pair's own rate
            return self.point_value / price
        if fx_to_usd:
            return self.point_value * fx_to_usd
        raise ValueError(f"{self.symbol}: quote {self.quote} needs fx_to_usd to size in USD")


def _fx(sym: str, group: str = "fx") -> Instrument:
    base, quote = sym[:3], sym[3:]
    return Instrument(sym, 100_000.0, 0.01, 0.01, 50.0, quote=quote, base=base, group=group)


_FX = ["EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "USDJPY", "USDCAD", "USDCHF", "EURJPY", "GBPJPY", "EURGBP", "AUDJPY"]

DEFAULT_INSTRUMENTS: dict[str, Instrument] = {s: _fx(s, "usd" if "USD" in s else "crosses") for s in _FX}
DEFAULT_INSTRUMENTS.update({
    # CFD metals / indices / energy (typical MT5 specs - CHECK your broker's contract size)
    "XAUUSD": Instrument("XAUUSD", 100.0, 0.01, 0.01, 50.0, group="gold"),
    "XAGUSD": Instrument("XAGUSD", 5000.0, 0.01, 0.01, 50.0, group="silver"),
    "US30": Instrument("US30", 1.0, 0.1, 0.1, 500.0, group="us_index"),
    "NAS100": Instrument("NAS100", 1.0, 0.1, 0.1, 500.0, group="us_index"),
    "US500": Instrument("US500", 1.0, 0.1, 0.1, 500.0, group="us_index"),
    "GER40": Instrument("GER40", 1.0, 0.1, 0.1, 500.0, quote="EUR", group="eu_index"),
    "USOIL": Instrument("USOIL", 1000.0, 0.01, 0.01, 50.0, group="oil"),
    "BTCUSD": Instrument("BTCUSD", 1.0, 0.01, 0.01, 20.0, group="crypto"),
    # CME futures (contracts)
    "ES": Instrument("ES", 50.0, 1, 1, 50, group="us_index"),
    "MES": Instrument("MES", 5.0, 1, 1, 500, group="us_index"),
    "NQ": Instrument("NQ", 20.0, 1, 1, 50, group="us_index"),
    "MNQ": Instrument("MNQ", 2.0, 1, 1, 500, group="us_index"),
    "YM": Instrument("YM", 5.0, 1, 1, 50, group="us_index"),
    "MYM": Instrument("MYM", 0.5, 1, 1, 500, group="us_index"),
    "RTY": Instrument("RTY", 50.0, 1, 1, 50, group="us_index"),
    "M2K": Instrument("M2K", 5.0, 1, 1, 500, group="us_index"),
    "CL": Instrument("CL", 1000.0, 1, 1, 50, group="oil"),
    "MCL": Instrument("MCL", 100.0, 1, 1, 500, group="oil"),
    "GC": Instrument("GC", 100.0, 1, 1, 50, group="gold"),
    "MGC": Instrument("MGC", 10.0, 1, 1, 500, group="gold"),
    "6E": Instrument("6E", 125_000.0, 1, 1, 50, group="usd"),
    "M6E": Instrument("M6E", 12_500.0, 1, 1, 500, group="usd"),
})


def base_symbol(symbol: str) -> str:
    """Broker symbol without its suffix: EURUSD.r, EURUSDm, US30.cash, XAUUSD+ -> EURUSD, EURUSD, US30, XAUUSD."""
    import re
    head = re.split(r"[._\-+#!]", symbol.strip(), maxsplit=1)[0]
    head = re.sub(r"[a-z]+$", "", head) if head[:1].isupper() else head
    return re.sub(r"[^A-Za-z0-9]", "", head).upper()


def lookup(symbol: str, table: Optional[dict[str, Instrument]] = None) -> Instrument:
    table = table or DEFAULT_INSTRUMENTS
    s = symbol.upper().replace("/", "").replace(".", "")
    for cand in (s, s.rstrip("M"), s[:6]):
        if cand in table:
            return table[cand]
    raise KeyError(f"unknown instrument {symbol!r}; add it to an instruments file")


def lookup_group(symbol: str, table: Optional[dict[str, Instrument]] = None) -> str:
    try:
        return lookup(symbol, table).group
    except KeyError:
        return ""


def size_position(inst: Instrument, entry: float, stop: float, max_risk: float,
                  fx_to_usd: Optional[float] = None, round_trip_cost: float = 0.0) -> tuple[float, float]:
    """Largest lot size whose stop-out loss (plus costs per lot) stays <= max_risk.

    Returns (lots, actual_risk). lots == 0 when even the minimum size is too big.
    """
    dist = abs(entry - stop)
    if dist <= 0:
        raise ValueError("stop must differ from entry")
    per_lot = dist * inst.value_per_point_usd(entry, fx_to_usd) + round_trip_cost
    raw = max_risk / per_lot
    lots = math.floor(raw / inst.lot_step + 1e-9) * inst.lot_step
    lots = min(round(lots, 8), inst.max_lot)
    if lots < inst.min_lot:
        return 0.0, 0.0
    return lots, round(lots * per_lot, 2)
