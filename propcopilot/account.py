"""Live state of one prop-firm account and exact evaluation of its rules."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from .rules import Phase, Program

ACTIVE = "active"
PAUSED = "paused_today"          # soft daily limit hit (pause rule or personal stop)
TARGET = "target_reached"        # target met, waiting for min days / consistency
PASSED = "passed"                # phase complete, ready to advance
FAILED = "failed"
FUNDED = "funded"


def day_key_for(dt: datetime, tz: str, hour: int) -> str:
    """Trading-day key in the firm's reset clock (a day runs from `hour` to `hour`)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(ZoneInfo(tz)) - timedelta(hours=hour)
    return local.date().isoformat()


@dataclass
class Position:
    ticket: str
    symbol: str
    side: str            # buy | sell
    lots: float
    entry: float
    stop: Optional[float]
    risk: float          # currency lost if the stop is hit (inf if no stop)


@dataclass
class Account:
    id: str
    program_id: str
    size: float
    phase_index: int = 0
    balance: float = 0.0
    equity: float = 0.0
    day_key: str = ""
    day_start_balance: float = 0.0
    day_start_equity: float = 0.0
    eod_high: float = 0.0
    closed_high: float = 0.0
    equity_peak: float = 0.0
    day_pnl: dict = field(default_factory=dict)
    trading_days: list = field(default_factory=list)
    status: str = ACTIVE
    fail_reason: str = ""
    positions: list = field(default_factory=list)
    consecutive_losses: int = 0
    trades_today: int = 0
    losses_today: int = 0
    trades: list = field(default_factory=list)
    payouts: float = 0.0
    broker: dict = field(default_factory=dict)
    notes: str = ""

    program: Optional[Program] = field(default=None, repr=False, compare=False)

    # ---------------------------------------------------------------- set-up
    @classmethod
    def new(cls, id: str, program: Program, phase_index: int = 0, broker: Optional[dict] = None) -> "Account":
        a = cls(id=id, program_id=program.id, size=program.size, phase_index=phase_index, broker=broker or {})
        a.program = program
        a.reset_to_initial()
        return a

    def reset_to_initial(self) -> None:
        s = self.size
        self.balance = self.equity = s
        self.day_start_balance = self.day_start_equity = s
        self.eod_high = self.closed_high = self.equity_peak = s
        self.day_pnl, self.trading_days, self.trades, self.positions = {}, [], [], []
        self.consecutive_losses = self.trades_today = self.losses_today = 0
        self.status = FUNDED if self.is_funded else ACTIVE
        self.fail_reason = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("program", None)
        return d

    @classmethod
    def from_dict(cls, d: dict, program: Program) -> "Account":
        d = dict(d)
        d["positions"] = [p if isinstance(p, dict) else asdict(p) for p in d.get("positions", [])]
        a = cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__ and k != "program"})
        a.program = program
        return a

    # ------------------------------------------------------------ properties
    @property
    def initial(self) -> float:
        return self.size

    @property
    def is_funded(self) -> bool:
        return self.program is not None and self.phase_index >= len(self.program.phases)

    @property
    def phase(self) -> Phase:
        assert self.program is not None
        if self.is_funded:
            return self.program.funded_phase()
        return self.program.phases[self.phase_index]

    @property
    def open_risk(self) -> float:
        return sum(float(p["risk"]) for p in self.positions)

    @property
    def profit(self) -> float:
        return self.balance - self.initial

    def daily_floor(self) -> Optional[float]:
        dl = self.program.daily_loss
        if dl is None:
            return None
        return dl.floor(self.day_start_balance, self.day_start_equity)

    def max_floor(self) -> float:
        return self.program.max_dd.floor(self.initial, self.eod_high, self.closed_high, self.equity_peak)

    def binding_floor(self) -> float:
        f = self.max_floor()
        d = self.daily_floor()
        return f if d is None else max(f, d)

    def today_pnl(self) -> float:
        """Realized + floating result of the current trading day."""
        return self.equity - self.day_start_balance

    def best_day(self) -> float:
        return max([v for v in self.day_pnl.values()] + [0.0])

    def consistency_ok(self, consistency_pct: Optional[float] = None) -> bool:
        pct = consistency_pct if consistency_pct is not None else self.phase.consistency_pct
        if pct is None:
            return True
        if self.profit <= 0:
            return False
        return self.best_day() <= pct / 100.0 * self.profit + 1e-9

    def required_profit(self) -> float:
        """Profit needed to pass, including what a consistency rule adds."""
        ph = self.phase
        need = ph.target
        if ph.consistency_pct:
            need = max(need, self.best_day() / (ph.consistency_pct / 100.0))
        return need

    def days_traded(self) -> int:
        return len(self.trading_days)

    # -------------------------------------------------------------- updates
    def roll_day(self, day_key: str) -> None:
        if day_key == self.day_key:
            return
        if self.day_key:
            self.eod_high = max(self.eod_high, self.balance)
        self.day_key = day_key
        self.day_start_balance = self.balance
        self.day_start_equity = self.equity
        self.trades_today = self.losses_today = 0
        if self.status == PAUSED:
            self.status = FUNDED if self.is_funded else ACTIVE
        self._evaluate()

    def roll_to(self, when: datetime) -> None:
        self.roll_day(day_key_for(when, self.program.reset_tz, self.program.reset_hour))

    def mark(self, equity: float, balance: Optional[float] = None) -> str:
        """Update from a live equity/balance reading (e.g. a broker poll)."""
        if balance is not None:
            if balance > self.balance:
                self.closed_high = max(self.closed_high, balance)
            self.balance = balance
        self.equity = equity
        self.equity_peak = max(self.equity_peak, equity)
        return self._evaluate()

    def note_trading_day(self) -> None:
        if self.day_key and self.day_key not in self.trading_days:
            self.trading_days.append(self.day_key)

    def open_position(self, pos: Position) -> None:
        self.positions.append(asdict(pos))
        self.note_trading_day()

    def close_position(self, ticket: str, pnl: float) -> None:
        sym = ""
        for i, p in enumerate(self.positions):
            if p["ticket"] == ticket:
                sym = p["symbol"]
                self.positions.pop(i)
                break
        self.record_trade(pnl, symbol=sym)

    def record_trade(self, pnl: float, symbol: str = "", floating_after: Optional[float] = None) -> str:
        """Book a closed trade. ``floating_after`` is open P&L remaining (default unchanged)."""
        floating = (self.equity - self.balance) if floating_after is None else floating_after
        self.balance += pnl
        self.equity = self.balance + floating
        self.closed_high = max(self.closed_high, self.balance)
        self.equity_peak = max(self.equity_peak, self.equity)
        self.day_pnl[self.day_key] = self.day_pnl.get(self.day_key, 0.0) + pnl
        self.note_trading_day()
        self.trades_today += 1
        if pnl < 0:
            self.consecutive_losses += 1
            self.losses_today += 1
        elif pnl > 0:
            self.consecutive_losses = 0
        self.trades.append({"day": self.day_key, "pnl": round(pnl, 2), "symbol": symbol})
        return self._evaluate()

    def pause_today(self, reason: str = "") -> None:
        if self.status in (ACTIVE, FUNDED, TARGET):
            self.status = PAUSED
            self.fail_reason = reason

    def _evaluate(self) -> str:
        if self.status in (FAILED, PASSED):
            return self.status
        eps = 1e-9
        mf = self.max_floor()
        if self.equity <= mf + eps:
            self.status, self.fail_reason = FAILED, f"max drawdown: equity {self.equity:,.2f} <= floor {mf:,.2f}"
            return self.status
        df = self.daily_floor()
        if df is not None and self.equity <= df + eps:
            if self.program.daily_loss.kind == "hard":
                self.status, self.fail_reason = FAILED, f"daily loss: equity {self.equity:,.2f} <= floor {df:,.2f}"
                return self.status
            self.pause_today("daily loss limit (pause rule)")
            return self.status
        if self.is_funded or self.status == PAUSED:
            return self.status
        ph = self.phase
        if ph.max_days is not None and self.days_traded() > ph.max_days:
            self.status, self.fail_reason = FAILED, "time limit exceeded"
            return self.status
        if self.profit >= ph.target - eps:
            if self.days_traded() >= ph.min_days and self.consistency_ok() and not self.positions:
                self.status = PASSED
            else:
                self.status = TARGET
        elif self.status == TARGET:
            self.status = ACTIVE
        return self.status

    def advance_phase(self) -> None:
        """Move to the next phase (or funded) on a fresh account at the initial balance."""
        if self.status != PASSED:
            raise ValueError(f"account {self.id} has not passed its phase (status {self.status})")
        self.phase_index += 1
        self.reset_to_initial()

    # --------------------------------------------------------------- report
    def snapshot(self) -> dict:
        ph = self.phase
        df = self.daily_floor()
        mf = self.max_floor()
        return {
            "id": self.id,
            "program": self.program.label,
            "program_id": self.program_id,
            "market": self.program.market,
            "phase": ph.name,
            "status": self.status,
            "reason": self.fail_reason,
            "balance": round(self.balance, 2),
            "equity": round(self.equity, 2),
            "profit": round(self.profit, 2),
            "target": None if self.is_funded else round(ph.target, 2),
            "required_profit": None if self.is_funded else round(self.required_profit(), 2),
            "progress_pct": None if self.is_funded else round(100 * max(0.0, self.profit) / ph.target, 1),
            "daily_floor": None if df is None else round(df, 2),
            "daily_headroom": None if df is None else round(self.equity - df, 2),
            "max_floor": round(mf, 2),
            "max_headroom": round(self.equity - mf, 2),
            "today_pnl": round(self.today_pnl(), 2),
            "best_day": round(self.best_day(), 2),
            "consistency_pct": ph.consistency_pct,
            "consistency_ok": self.consistency_ok(),
            "days_traded": self.days_traded(),
            "min_days": ph.min_days,
            "open_positions": len(self.positions),
            "open_risk": round(self.open_risk, 2),
            "consecutive_losses": self.consecutive_losses,
            "dd_mode": self.program.max_dd.mode,
        }
