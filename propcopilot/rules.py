"""Prop-firm rulesets: loading, and the exact semantics of each loss rule.

The semantics follow the vocabulary used by the open rules datasets this project
is modelled on (kburrus64-max/prop-firm-rules, LuxAlgo/prop-firm-sim):

* daily loss = allowance (pct of initial, pct of a day-start reference, or a
  fixed amount) measured from a day-start reference (balance, or the higher of
  balance and equity). ``hard`` breaches fail the account, ``pause`` breaches
  only stop trading for the day.
* max drawdown = allowance below a floor anchor that is either the initial
  balance (static) or a high-water mark (end-of-day balance, closed balance or
  intraday equity peak) that may lock at ``initial * (1 + lock_at_pct/100)``.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any, Optional

DD_MODES = ("static", "trailing_eod", "trailing_closed", "trailing_intraday")


def _amount(spec: dict, size: float, *, pct_of: Optional[float] = None) -> Optional[float]:
    """Resolve an allowance given either ``pct`` or ``amount`` / ``amount_by_size``."""
    if spec is None:
        return None
    if "amount" in spec and spec["amount"] is not None:
        return float(spec["amount"])
    if "amount_by_size" in spec:
        table = spec["amount_by_size"]
        key = str(int(size))
        if key not in table:
            raise KeyError(f"no amount for account size {key}; known sizes: {', '.join(table)}")
        return float(table[key])
    if "pct" in spec:
        base = size if pct_of is None else pct_of
        return float(spec["pct"]) / 100.0 * base
    raise ValueError(f"allowance needs pct, amount or amount_by_size: {spec}")


@dataclass(frozen=True)
class DailyLossRule:
    allowance: float              # currency amount when base == initial; else pct is applied each day
    pct: Optional[float]          # pct of the day-start reference (base == reference)
    base: str = "initial"         # initial | reference
    reference: str = "balance"    # balance | max
    kind: str = "hard"            # hard | pause

    def floor(self, day_start_balance: float, day_start_equity: float) -> float:
        ref = day_start_balance
        if self.reference == "max":
            ref = max(day_start_balance, day_start_equity)
        if self.base == "reference" and self.pct is not None:
            return ref - self.pct / 100.0 * ref
        return ref - self.allowance


@dataclass(frozen=True)
class MaxDrawdownRule:
    allowance: float
    mode: str = "static"
    lock_at_pct: Optional[float] = None

    def floor(self, initial: float, eod_high: float, closed_high: float, equity_peak: float) -> float:
        if self.mode == "static":
            anchor = initial
        elif self.mode == "trailing_eod":
            anchor = max(initial, eod_high)
        elif self.mode == "trailing_closed":
            anchor = max(initial, closed_high)
        elif self.mode == "trailing_intraday":
            anchor = max(initial, equity_peak)
        else:  # pragma: no cover - validated on load
            raise ValueError(self.mode)
        floor = anchor - self.allowance
        if self.lock_at_pct is not None and self.mode != "static":
            floor = min(floor, initial * (1 + self.lock_at_pct / 100.0))
        return floor


@dataclass(frozen=True)
class Phase:
    name: str
    target: float                 # currency amount of profit required
    min_days: int = 0
    max_days: Optional[int] = None
    consistency_pct: Optional[float] = None   # best day <= pct% of total profit


@dataclass(frozen=True)
class Program:
    """One firm program at one account size (everything resolved to currency)."""

    id: str
    firm: str
    name: str
    market: str
    size: float
    currency: str
    reset_tz: str
    reset_hour: int
    daily_loss: Optional[DailyLossRule]
    max_dd: MaxDrawdownRule
    phases: tuple[Phase, ...]
    funded_split: float = 0.8
    funded_consistency_pct: Optional[float] = None
    fee: Optional[float] = None
    fee_billing: str = "one_time"
    policy: dict = field(default_factory=dict)
    verified: dict = field(default_factory=dict)
    sources: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        name = self.name if self.name.lower().startswith(self.firm.lower()) else f"{self.firm} {self.name}"
        return f"{name} {int(self.size):,}"

    def funded_phase(self) -> Phase:
        return Phase("Funded", target=float("inf"), consistency_pct=self.funded_consistency_pct)


def _default_rules_path() -> Path:
    return Path(str(resources.files("propcopilot") / "data" / "firms.json"))


def load_catalog(path: Optional[str | Path] = None) -> dict[str, dict[str, Any]]:
    """Return raw program specs keyed by program id."""
    p = Path(path) if path else _default_rules_path()
    data = json.loads(p.read_text())
    out = {}
    for spec in data["programs"]:
        if spec["max_dd"]["mode"] not in DD_MODES:
            raise ValueError(f"{spec['id']}: unknown max_dd.mode {spec['max_dd']['mode']}")
        out[spec["id"]] = spec
    return out


def build_program(spec: dict[str, Any], size: float) -> Program:
    size = float(size)
    dl = spec.get("daily_loss")
    daily = None
    if dl:
        daily = DailyLossRule(
            allowance=_amount(dl, size) or 0.0,
            pct=dl.get("pct"),
            base=dl.get("base", "initial"),
            reference=dl.get("reference", "balance"),
            kind=dl.get("kind", "hard"),
        )
    md = spec["max_dd"]
    max_dd = MaxDrawdownRule(allowance=_amount(md, size), mode=md["mode"], lock_at_pct=md.get("lock_at_pct"))
    phases = []
    for ph in spec["phases"]:
        if "target_by_size" in ph:
            target = _amount({"amount_by_size": ph["target_by_size"]}, size)
        else:
            target = ph["target_pct"] / 100.0 * size
        phases.append(Phase(ph["name"], target, ph.get("min_days", 0) or 0, ph.get("max_days"), ph.get("consistency_pct")))
    funded = spec.get("funded", {})
    fees = spec.get("fee_by_size", {})
    return Program(
        id=spec["id"], firm=spec["firm"], name=spec["name"], market=spec.get("market", "cfd"),
        size=size, currency=spec.get("currency", "USD"),
        reset_tz=spec["reset"]["tz"], reset_hour=int(spec["reset"]["hour"]),
        daily_loss=daily, max_dd=max_dd, phases=tuple(phases),
        funded_split=float(funded.get("split", 0.8)),
        funded_consistency_pct=funded.get("consistency_pct"),
        fee=fees.get(str(int(size))),
        fee_billing=spec.get("fee_billing", "one_time"),
        policy=spec.get("policy", {}), verified=spec.get("verified", {}),
        sources=tuple(spec.get("sources", [])),
    )


def get_program(program_id: str, size: float, rules_path: Optional[str | Path] = None) -> Program:
    catalog = load_catalog(rules_path)
    if program_id not in catalog:
        raise KeyError(f"unknown program {program_id!r}; known: {', '.join(sorted(catalog))}")
    return build_program(catalog[program_id], size)
