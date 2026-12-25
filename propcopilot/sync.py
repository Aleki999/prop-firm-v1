"""Bring the portfolio in line with reality: broker sync and CSV import."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .account import Account
from .brokers import get_broker
from .instruments import lookup, DEFAULT_INSTRUMENTS


def sync_account(acct: Account, broker=None, instruments=None) -> dict:
    """Pull balance/equity/positions/closed deals from the account's broker.

    The first sync of an account does not replay older history: deals before
    the current trading day are only marked as seen (use ``import`` for those),
    and the day-start balance comes from the broker when it reports one.
    """
    cfg = acct.broker or {}
    if cfg.get("kind", "paper") == "paper":
        return {"account": acct.id, "skipped": "paper account"}
    broker = broker or get_broker(cfg["kind"])
    snap = broker.snapshot(cfg)
    extra = getattr(snap, "extra", {}) or {}
    now = datetime.now(timezone.utc)
    acct.roll_to(now)
    first_sync = "last_sync" not in cfg
    warnings = []
    if first_sync:
        dsb = extra.get("day_start_balance")
        if dsb is not None:
            acct.day_start_balance = acct.day_start_equity = float(dsb)
        acct.closed_high = max(acct.closed_high, snap.balance)
        if acct.program.max_dd.mode != "static" and abs(snap.balance - acct.initial) > 0.01:
            warnings.append("trailing drawdown: the high-water mark before the first sync is unknown - "
                            "it starts from today's balance; correct it if the firm's dashboard shows a higher floor")
    seen = set(cfg.get("seen_deals", []))
    booked = 0
    for c in snap.closed_today:
        key = str(c.get("deal") or c.get("ticket"))
        if key in seen:
            continue
        seen.add(key)
        if first_sync and not c.get("today", False):
            continue
        pnl = float(c["pnl"])
        acct.day_pnl[acct.day_key] = acct.day_pnl.get(acct.day_key, 0.0) + pnl
        if not c.get("close", True):      # entry-side commission: money, not a trade
            continue
        acct.trades.append({"day": acct.day_key, "pnl": round(pnl, 2), "symbol": c.get("symbol", "")})
        acct.trades_today += 1
        if pnl < 0:
            acct.consecutive_losses += 1
            acct.losses_today += 1
        elif pnl > 0:
            acct.consecutive_losses = 0
        acct.note_trading_day()
        booked += 1
    positions = []
    for p in snap.positions:
        risk = p.get("risk")
        if risk is None:
            risk = float("inf")
            if p.get("stop"):
                try:
                    inst = lookup(p["symbol"], instruments or DEFAULT_INSTRUMENTS)
                    risk = abs(p["entry"] - p["stop"]) * inst.value_per_point_usd(p["entry"]) * p["lots"]
                except (KeyError, ValueError):
                    pass
        if risk == float("inf"):
            warnings.append(f"{p['symbol']} position {p['ticket']} has no stop - its risk is unbounded, no new trades")
        positions.append({"ticket": p["ticket"], "symbol": p["symbol"], "side": p["side"], "lots": p["lots"],
                          "entry": p["entry"], "stop": p.get("stop"), "risk": float(risk)})
    acct.positions = positions
    if positions:
        acct.note_trading_day()
    acct.mark(snap.equity, snap.balance)
    if extra.get("specs"):
        cfg["specs"] = extra["specs"]
    for k in ("trade_allowed", "server", "currency", "max_risk_pct"):
        if extra.get(k) is not None:
            cfg[k] = extra[k]
    cfg["seen_deals"] = list(seen)[-2000:]
    cfg["last_sync"] = now.isoformat()
    acct.broker = cfg
    return {"account": acct.id, "balance": snap.balance, "equity": snap.equity,
            "positions": len(positions), "new_closed": booked, "status": acct.status, "warnings": warnings}


def import_csv(acct: Account, path: str | Path, *, tz: Optional[str] = None) -> int:
    """Replay a closed-trade history into a fresh account.

    Columns (header names, case-insensitive): ``time`` (ISO date/time, close time),
    ``pnl`` (net profit incl. commission/swap), optional ``symbol``. MT5 'Deals'
    exports with columns Time/Symbol/Profit/Commission/Swap also work.
    """
    rows = []
    with open(path, newline="") as fh:
        for r in csv.DictReader(fh):
            r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
            t = r.get("time") or r.get("close time") or r.get("date")
            if not t:
                continue
            pnl_s = r.get("pnl") or r.get("profit") or r.get("net")
            if pnl_s in (None, ""):
                continue
            pnl = float(pnl_s.replace(",", "").replace(" ", ""))
            for extra in ("commission", "swap", "fee"):
                if extra in r and r[extra] and "pnl" not in r:
                    pnl += float(r[extra].replace(",", "").replace(" ", ""))
            ts = datetime.fromisoformat(t.replace(".", "-", 2) if t[4:5] == "." else t)
            if ts.tzinfo is None:
                from zoneinfo import ZoneInfo
                ts = ts.replace(tzinfo=ZoneInfo(tz) if tz else timezone.utc)
            rows.append((ts, pnl, r.get("symbol", "")))
    rows.sort(key=lambda x: x[0])
    for ts, pnl, sym in rows:
        acct.roll_to(ts)
        acct.record_trade(pnl, symbol=sym)
    return len(rows)
