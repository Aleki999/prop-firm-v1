"""Many accounts, one trader: persistence, status and signal fan-out.

A *signal* (symbol, side, entry, stop) is planned for every selected account:
each account gets its own size from its own remaining room (guard.advise),
so a struggling account trades small while a healthy one trades normally, and
an account that must not trade today is skipped with the reason.

Compliance checks run before any size is computed. Opposite positions on the
same instrument across your accounts (hedging between accounts, at one firm or
several) are forbidden by every firm in the catalog and are blocked here -
the copilot will not help "pass by hedging".
"""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .account import FAILED, Account, Position
from .guard import RiskPolicy, advise
from .instruments import DEFAULT_INSTRUMENTS, Instrument, base_symbol, lookup, lookup_group, size_position
from .rules import build_program, load_catalog

DEFAULT_STATE = Path(os.environ.get("PROPCOPILOT_STATE", Path.home() / ".propcopilot" / "state.json"))


@dataclass
class Signal:
    symbol: str
    side: str                  # buy | sell
    entry: float
    stop: float
    target: Optional[float] = None
    fx_to_usd: Optional[float] = None
    note: str = ""

    def __post_init__(self):
        self.side = self.side.lower()
        if self.side not in ("buy", "sell"):
            raise ValueError("side must be buy or sell")
        if self.side == "buy" and self.stop >= self.entry:
            raise ValueError("buy stop must be below entry")
        if self.side == "sell" and self.stop <= self.entry:
            raise ValueError("sell stop must be above entry")

    @property
    def rr(self) -> Optional[float]:
        if self.target is None:
            return None
        return abs(self.target - self.entry) / abs(self.entry - self.stop)


@dataclass
class OrderPlan:
    account_id: str
    action: str                # trade | skip
    symbol: str = ""           # the account's own broker symbol (e.g. EURUSD.r)
    lots: float = 0.0
    risk: float = 0.0
    max_risk: float = 0.0
    mode: str = ""
    reasons: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


class Portfolio:
    def __init__(self, path: Optional[Path] = None, rules_path: Optional[str] = None):
        self.path = Path(path) if path else DEFAULT_STATE
        self.rules_path = rules_path
        self.catalog = load_catalog(rules_path)
        self.accounts: dict[str, Account] = {}
        self.policy = RiskPolicy()
        self.instruments: dict[str, Instrument] = dict(DEFAULT_INSTRUMENTS)
        self.log: list = []

    # ---------------------------------------------------------- persistence
    @classmethod
    def load(cls, path: Optional[Path] = None, rules_path: Optional[str] = None) -> "Portfolio":
        pf = cls(path, rules_path)
        if pf.path.exists():
            data = json.loads(pf.path.read_text())
            pf.rules_path = rules_path or data.get("rules_path")
            if pf.rules_path:
                pf.catalog = load_catalog(pf.rules_path)
            pol = RiskPolicy()
            for k, v in data.get("policy", {}).items():
                if hasattr(pol, k):
                    setattr(pol, k, v)
            pf.policy = pol
            for sym, spec in data.get("instruments", {}).items():
                pf.instruments[sym] = Instrument(symbol=sym, **spec)
            for d in data.get("accounts", []):
                prog = build_program(pf.catalog[d["program_id"]], d["size"])
                pf.accounts[d["id"]] = Account.from_dict(d, prog)
            pf.log = data.get("log", [])[-500:]
        return pf

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        custom = {s: {k: v for k, v in i.__dict__.items() if k != "symbol"}
                  for s, i in self.instruments.items() if DEFAULT_INSTRUMENTS.get(s) != i}
        data = {
            "version": 1,
            "saved_at": datetime.now(timezone.utc).isoformat(),
            "rules_path": self.rules_path,
            "policy": self.policy.to_dict(),
            "instruments": custom,
            "accounts": [a.to_dict() for a in self.accounts.values()],
            "log": self.log[-500:],
        }
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".state-")
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=1)
        os.replace(tmp, self.path)

    def _log(self, kind: str, **kw) -> None:
        self.log.append({"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": kind, **kw})

    # ------------------------------------------------------------- accounts
    def add_account(self, id: str, program_id: str, size: float, phase_index: int = 0,
                    broker: Optional[dict] = None) -> Account:
        if id in self.accounts:
            raise ValueError(f"account {id} already exists")
        if program_id not in self.catalog:
            raise KeyError(f"unknown program {program_id!r}; run `propcopilot firms`")
        acct = Account.new(id, build_program(self.catalog[program_id], size), phase_index, broker)
        acct.roll_to(datetime.now(timezone.utc))
        self.accounts[id] = acct
        self._log("add_account", account=id, program=program_id, size=size)
        return acct

    def get(self, id: str) -> Account:
        if id not in self.accounts:
            raise KeyError(f"unknown account {id!r}")
        return self.accounts[id]

    def tick(self, now: Optional[datetime] = None) -> None:
        now = now or datetime.now(timezone.utc)
        for a in self.accounts.values():
            a.roll_to(now)

    def status(self, now: Optional[datetime] = None) -> list[dict]:
        self.tick(now)
        out = []
        for a in self.accounts.values():
            snap = a.snapshot()
            adv = advise(a, self.policy)
            snap["next_trade"] = {"allowed": adv.allowed, "max_risk": adv.max_risk, "risk_pct": adv.risk_pct,
                                  "mode": adv.mode, "reasons": adv.reasons, "warnings": adv.warnings}
            snap["verified"] = a.program.verified
            out.append(snap)
        return out

    # ------------------------------------------------------- compliance
    def compliance_issues(self, sig: Signal, targets: list[Account]) -> dict[str, list[str]]:
        """Per-account blocking issues for this signal (empty list = ok)."""
        issues: dict[str, list[str]] = {a.id: [] for a in targets}
        sym = base_symbol(sig.symbol)
        opposite = "sell" if sig.side == "buy" else "buy"
        holders = [a for a in self.accounts.values()
                   if any(base_symbol(p["symbol"]) == sym and p["side"] == opposite for p in a.positions)]
        if holders:
            names = ", ".join(a.id for a in holders)
            for a in targets:
                issues[a.id].append(f"opposite {sym} position open on {names}: cross-account hedging is banned by prop firms")
        # firms that only allow copying between challenge accounts
        for a in targets:
            pol = a.program.policy
            if pol.get("copy_own_accounts") == "challenge_only_300k_cap" and a.is_funded and len(targets) > 1:
                issues[a.id].append(f"{a.program.firm}: copying into a funded account is not allowed - trade it separately")
        return issues

    # ------------------------------------------------------------ planning
    def instrument_for(self, acct: Account, symbol: str) -> Instrument:
        """The account's broker spec when its bridge reported one, else the default table."""
        specs = (acct.broker or {}).get("specs") or {}
        if specs:
            want = symbol.upper().replace("/", "")
            names = sorted(specs, key=len)
            match = next((n for n in names if n.upper() == want), None)
            match = match or next((n for n in names if n.upper().startswith(want)), None)
            if match:
                sp = specs[match]
                # point_value from the terminal is already in the account currency
                return Instrument(match, float(sp["point_value"]), float(sp["lot_step"]), float(sp["min_lot"]),
                                  float(sp["max_lot"]), quote="USD", group=lookup_group(want, self.instruments))
        return lookup(symbol, self.instruments)

    def plan(self, sig: Signal, account_ids: Optional[list[str]] = None,
             now: Optional[datetime] = None) -> list[OrderPlan]:
        self.tick(now)
        targets = [self.get(i) for i in account_ids] if account_ids else [
            a for a in self.accounts.values() if a.status != FAILED]
        issues = self.compliance_issues(sig, targets)
        same_firm: dict[str, int] = {}
        for a in targets:
            same_firm[a.program.firm] = same_firm.get(a.program.firm, 0) + 1
        plans = []
        for a in targets:
            plan = OrderPlan(a.id, "skip", symbol=sig.symbol.upper())
            try:
                inst = self.instrument_for(a, sig.symbol)
            except KeyError as e:
                plan.reasons.append(str(e).strip("'\""))
                plans.append(plan)
                continue
            plan.symbol = inst.symbol
            if issues[a.id]:
                plan.reasons += issues[a.id]
                plans.append(plan)
                continue
            from_broker = bool((a.broker or {}).get("specs")) and inst.symbol in (a.broker or {}).get("specs", {})
            if not from_broker and a.program.market == "futures" and inst.lot_step < 1:
                plan.reasons.append(f"{inst.symbol} is a CFD symbol; {a.program.firm} is a futures account")
                plans.append(plan)
                continue
            if not from_broker and a.program.market == "cfd" and inst.lot_step >= 1 and inst.symbol not in ("6E", "M6E"):
                plan.reasons.append(f"{inst.symbol} is a futures contract; {a.program.firm} is a CFD account")
                plans.append(plan)
                continue
            adv = advise(a, self.policy)
            plan.mode, plan.max_risk = adv.mode, adv.max_risk
            plan.warnings += adv.warnings
            if same_firm[a.program.firm] > 1:
                plan.warnings.append(f"{same_firm[a.program.firm]} {a.program.firm} accounts take this trade: "
                                     "allowed for own accounts at most firms, but check its copy-trading / max-allocation rules")
            if not adv.allowed:
                plan.reasons += adv.reasons
                plans.append(plan)
                continue
            lots, risk = size_position(inst, sig.entry, sig.stop, adv.max_risk, sig.fx_to_usd)
            if lots <= 0:
                plan.reasons.append(f"minimum size {inst.min_lot} risks more than allowed {adv.max_risk:,.2f} - widen nothing, skip")
                plans.append(plan)
                continue
            plan.action, plan.lots, plan.risk = "trade", lots, risk
            plan.reasons += adv.reasons
            if sig.rr is not None and sig.rr < 1:
                plan.warnings.append(f"reward:risk {sig.rr:.2f} < 1 - needs a high win rate to pay")
            plans.append(plan)
        return plans

    def record_fill(self, account_id: str, sig: Signal, lots: float, risk: float, ticket: Optional[str] = None) -> str:
        a = self.get(account_id)
        ticket = ticket or uuid.uuid4().hex[:10]
        a.open_position(Position(ticket, sig.symbol.upper(), sig.side, lots, sig.entry, sig.stop, risk))
        self._log("open", account=account_id, ticket=ticket, symbol=sig.symbol, side=sig.side, lots=lots, risk=risk)
        return ticket

    def record_close(self, account_id: str, pnl: float, ticket: Optional[str] = None, symbol: str = "") -> str:
        a = self.get(account_id)
        a.roll_to(datetime.now(timezone.utc))
        if ticket:
            a.close_position(ticket, pnl)
        else:
            a.record_trade(pnl, symbol=symbol)
        self._log("close", account=account_id, ticket=ticket, pnl=pnl, status=a.status)
        return a.status
