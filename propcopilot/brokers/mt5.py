"""MetaTrader 5 adapter (official ``MetaTrader5`` package, Windows only).

Each portfolio account stores ``broker = {"kind": "mt5", "login": 123, "server": "FTMO-Demo",
"path": "C:/Program Files/FTMO MetaTrader 5/terminal64.exe"}``. The password is read from the
environment variable ``PROPCOPILOT_MT5_<LOGIN>`` and never written to the state file.
One terminal can only be logged in to one account at a time, so multi-account use
means one terminal install per account (pass ``path``), as trade copiers do.

NOTE: written against the documented MetaTrader5 API; it cannot be exercised in CI.
Run ``propcopilot sync`` on a demo account first.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from .base import BrokerAccount, Fill


class MT5Broker:
    def __init__(self, **_):
        try:
            import MetaTrader5 as mt5  # type: ignore
        except ImportError as e:  # pragma: no cover
            raise RuntimeError("pip install MetaTrader5 (Windows, with a MetaTrader 5 terminal installed)") from e
        self.mt5 = mt5

    def _connect(self, account: dict) -> None:
        mt5 = self.mt5
        login = int(account["login"])
        pw = os.environ.get(f"PROPCOPILOT_MT5_{login}")
        kw = {"login": login, "server": account.get("server")}
        if pw:
            kw["password"] = pw
        if account.get("path"):
            kw["path"] = account["path"]
        if not mt5.initialize(**{k: v for k, v in kw.items() if v is not None}):
            raise RuntimeError(f"MT5 initialize failed for {login}: {mt5.last_error()}")
        info = mt5.account_info()
        if info is None or info.login != login:
            if not mt5.login(login, password=pw, server=account.get("server")):
                raise RuntimeError(f"MT5 login failed for {login}: {mt5.last_error()}")

    def snapshot(self, account: dict) -> BrokerAccount:
        mt5 = self.mt5
        self._connect(account)
        info = mt5.account_info()
        positions = []
        for p in mt5.positions_get() or []:
            positions.append({"ticket": str(p.ticket), "symbol": p.symbol,
                              "side": "buy" if p.type == mt5.POSITION_TYPE_BUY else "sell",
                              "lots": p.volume, "entry": p.price_open, "stop": p.sl or None, "profit": p.profit})
        since = account.get("last_sync")
        start = datetime.fromisoformat(since) if since else datetime.now(timezone.utc) - timedelta(days=1)
        closed = []
        for d in mt5.history_deals_get(start, datetime.now(timezone.utc) + timedelta(hours=12)) or []:
            if d.entry in (mt5.DEAL_ENTRY_OUT, mt5.DEAL_ENTRY_INOUT, mt5.DEAL_ENTRY_OUT_BY):
                closed.append({"deal": str(d.ticket), "ticket": str(d.position_id), "symbol": d.symbol,
                               "pnl": d.profit + d.commission + d.swap + getattr(d, "fee", 0.0), "time": d.time})
        return BrokerAccount(info.balance, info.equity, positions, closed)

    def place(self, account: dict, symbol: str, side: str, lots: float, stop: float,
              target: Optional[float] = None, comment: str = "propcopilot") -> Fill:
        mt5 = self.mt5
        self._connect(account)
        if not mt5.symbol_select(symbol, True):
            return Fill(False, message=f"symbol {symbol} not available")
        tick = mt5.symbol_info_tick(symbol)
        price = tick.ask if side == "buy" else tick.bid
        req = {
            "action": mt5.TRADE_ACTION_DEAL, "symbol": symbol, "volume": float(lots),
            "type": mt5.ORDER_TYPE_BUY if side == "buy" else mt5.ORDER_TYPE_SELL,
            "price": price, "sl": float(stop), "deviation": 20, "magic": 770077,
            "comment": comment[:31], "type_time": mt5.ORDER_TIME_GTC, "type_filling": mt5.ORDER_FILLING_IOC,
        }
        if target:
            req["tp"] = float(target)
        res = mt5.order_send(req)
        if res is None or res.retcode != mt5.TRADE_RETCODE_DONE:
            return Fill(False, message=f"order_send failed: {getattr(res, 'retcode', None)} {mt5.last_error()}")
        return Fill(True, str(res.order), res.price, "filled")

    def flatten(self, account: dict) -> list[Fill]:
        mt5 = self.mt5
        self._connect(account)
        fills = []
        for p in mt5.positions_get() or []:
            tick = mt5.symbol_info_tick(p.symbol)
            buy = p.type == mt5.POSITION_TYPE_BUY
            res = mt5.order_send({"action": mt5.TRADE_ACTION_DEAL, "symbol": p.symbol, "volume": p.volume,
                                  "type": mt5.ORDER_TYPE_SELL if buy else mt5.ORDER_TYPE_BUY,
                                  "position": p.ticket, "price": tick.bid if buy else tick.ask,
                                  "deviation": 20, "magic": 770077, "comment": "propcopilot flatten",
                                  "type_filling": mt5.ORDER_FILLING_IOC})
            fills.append(Fill(res is not None and res.retcode == mt5.TRADE_RETCODE_DONE, str(p.ticket)))
        return fills
