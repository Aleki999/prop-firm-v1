"""Monte Carlo of whole challenges, run through the *same* account engine and
risk guard the live copilot uses - so the odds you see are the odds of the
policy you will actually trade, not of a textbook formula.

Trader model: each trade is +avg_win R with probability ``win_rate`` else
-avg_loss R, minus ``cost_r`` per trade, or resampled from your own R-multiples
with a stationary block bootstrap (keeps streaks, which is what breaks
daily/trailing rules). Equity is checked at each trade close; intra-trade
excursions are not modelled, so trailing-intraday odds are optimistic.
"""
from __future__ import annotations

import random
import statistics
from dataclasses import dataclass, field
from typing import Optional

from .account import FAILED, PASSED, PAUSED, TARGET, Account
from .guard import RiskPolicy, advise
from .rules import Program


@dataclass
class TraderProfile:
    win_rate: float = 0.45
    avg_win_r: float = 2.0
    avg_loss_r: float = 1.0
    trades_per_day: int = 3
    cost_r: float = 0.03                 # spread + commission per trade, in R
    r_multiples: Optional[list] = None   # bootstrap source (overrides win_rate/avg_*)
    block_len: float = 5.0

    @property
    def expectancy_r(self) -> float:
        if self.r_multiples:
            return statistics.fmean(self.r_multiples) - self.cost_r
        return self.win_rate * self.avg_win_r - (1 - self.win_rate) * self.avg_loss_r - self.cost_r


class _Draw:
    def __init__(self, prof: TraderProfile, rng: random.Random):
        self.p, self.rng = prof, rng
        self.i = rng.randrange(len(prof.r_multiples)) if prof.r_multiples else 0

    def next(self) -> float:
        p, rng = self.p, self.rng
        if p.r_multiples:
            if rng.random() < 1.0 / p.block_len:
                self.i = rng.randrange(len(p.r_multiples))
            else:
                self.i = (self.i + 1) % len(p.r_multiples)
            return p.r_multiples[self.i] - p.cost_r
        return (p.avg_win_r if rng.random() < p.win_rate else -p.avg_loss_r) - p.cost_r


@dataclass
class SimResult:
    paths: int
    pass_prob: float
    phase_pass: list
    fail_reasons: dict
    days_to_pass: dict
    timeouts: float
    max_dd_p50: float
    funded_payout_prob: float
    funded_mean_payout: float
    ev: Optional[float]
    expectancy_r: float
    policy: str
    notes: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def _fixed_policy(risk_pct: float) -> RiskPolicy:
    """'Fixed %' baseline: no throttles, no personal stops - how most people trade."""
    return RiskPolicy(base_risk_pct=risk_pct, min_risk_pct=0.0, max_risk_pct=risk_pct, daily_stop_frac=1.0,
                      max_losses_per_day=1, survive_losses=1, buffer_frac=0.0, streak_cut_after=10_000,
                      stop_day_after_losses=10_000, max_trades_per_day=10_000, target_glide_rr=1e-9,
                      lock_after_target=True, funded_risk_scale=1.0)


def _run_phase(acct: Account, pol: RiskPolicy, prof: TraderProfile, draw: _Draw,
               day_cap: int, fixed: bool, start_day: int) -> tuple[str, int, float]:
    """Run one phase to completion. Returns (outcome, days_used, max_dd_from_initial)."""
    worst = acct.initial
    for d in range(day_cap):
        acct.roll_day(f"d{start_day + d}")
        for _ in range(prof.trades_per_day):
            if acct.status in (FAILED, PASSED, PAUSED):
                break
            if acct.status == TARGET and acct.consistency_ok():
                break                      # only trading days missing: stop risking money
            if fixed:
                risk = pol.base_risk_pct / 100 * acct.initial
            else:
                adv = advise(acct, pol)
                if not adv.allowed or adv.mode == "lock":
                    break
                risk = adv.max_risk
            if risk <= 0:
                break
            acct.record_trade(draw.next() * risk)
            worst = min(worst, acct.equity)
        if acct.status == TARGET and acct.consistency_ok():
            acct.note_trading_day()        # one minimum-size trade to count the day (P&L ~ 0)
            acct._evaluate()
        if acct.status == FAILED:
            return "fail:" + acct.fail_reason.split(":")[0], d + 1, acct.initial - worst
        if acct.status == PASSED:
            return "pass", d + 1, acct.initial - worst
    return "timeout", day_cap, acct.initial - worst


def simulate(program: Program, prof: TraderProfile, *, risk_pct: float = 0.5,
             policy: str = "adaptive", custom_policy: Optional[RiskPolicy] = None,
             paths: int = 2000, seed: int = 42, day_cap: int = 120,
             funded_days: int = 60, payout_every: int = 20) -> SimResult:
    rng = random.Random(seed)
    fixed = policy == "fixed"
    pol = _fixed_policy(risk_pct) if fixed else (custom_policy or RiskPolicy(base_risk_pct=risk_pct,
                                                                               max_risk_pct=max(1.0, risk_pct)))
    n_ph = len(program.phases)
    phase_reached = [0] * n_ph
    phase_passed = [0] * n_ph
    reasons: dict[str, int] = {}
    days_pass, dds, payouts = [], [], []
    passes = timeouts = paid = 0
    for _ in range(paths):
        draw = _Draw(prof, rng)
        acct = Account.new("sim", program)
        days_total, ok, day0 = 0, True, 0
        for ph in range(n_ph):
            phase_reached[ph] += 1
            acct.phase_index = ph
            acct.reset_to_initial()
            acct.day_key = ""
            outcome, used, dd = _run_phase(acct, pol, prof, draw, day_cap, fixed, day0)
            day0 += used
            days_total += used
            dds.append(dd / program.size)
            if outcome != "pass":
                ok = False
                if outcome == "timeout":
                    timeouts += 1
                reasons[outcome] = reasons.get(outcome, 0) + 1
                break
            phase_passed[ph] += 1
            acct.status = PASSED
        if not ok:
            payouts.append(0.0)
            continue
        passes += 1
        days_pass.append(days_total)
        # funded stage: same trader, funded rules, periodic withdrawals
        acct.phase_index = n_ph
        acct.reset_to_initial()
        acct.day_key = ""
        total = 0.0
        for d in range(funded_days):
            acct.roll_day(f"f{day0 + d}")
            for _t in range(prof.trades_per_day):
                if acct.status in (FAILED, PAUSED):
                    break
                adv = advise(acct, pol)
                risk = (pol.base_risk_pct / 100 * acct.initial) if fixed else adv.max_risk
                if (not fixed and not adv.allowed) or risk <= 0:
                    break
                acct.record_trade(draw.next() * risk)
            if acct.status == FAILED:
                break
            if (d + 1) % payout_every == 0 and acct.profit > 0 and acct.consistency_ok(program.funded_consistency_pct):
                total += acct.profit * program.funded_split
                acct.balance = acct.equity = acct.initial   # withdraw; approximation: floors keep their anchors
        if total > 0:
            paid += 1
        payouts.append(total)

    fee = program.fee
    mean_payout = statistics.fmean(payouts) if payouts else 0.0
    ev = None
    if fee is not None:
        months = (statistics.fmean(days_pass) / 21 if days_pass else 1) if program.fee_billing == "monthly" else 1
        ev = mean_payout - fee * max(1.0, months)
    pct = lambda xs, q: sorted(xs)[min(len(xs) - 1, int(q * len(xs)))] if xs else None
    notes = [
        "equity is checked at trade closes and at each stop-out low; intra-trade excursions of winners are not modelled",
        "funded stage: withdrawals every %d trading days of %d; floors are not re-anchored after withdrawals" % (payout_every, funded_days),
        "EV is per attempt: mean payout - fee (monthly fees scaled by time to pass)",
    ]
    if not program.verified.get("targets", True):
        notes.append("profit target / min days for this program are unverified - check the firm's current terms")
    return SimResult(
        paths=paths,
        pass_prob=passes / paths,
        phase_pass=[round(phase_passed[i] / phase_reached[i], 4) if phase_reached[i] else None for i in range(n_ph)],
        fail_reasons={k: round(v / paths, 4) for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])},
        days_to_pass={"p50": pct(days_pass, 0.5), "p90": pct(days_pass, 0.9)},
        timeouts=timeouts / paths,
        max_dd_p50=round(pct(dds, 0.5) or 0.0, 4),
        funded_payout_prob=paid / paths,
        funded_mean_payout=round(mean_payout, 2),
        ev=None if ev is None else round(ev, 2),
        expectancy_r=round(prof.expectancy_r, 4),
        policy=f"{policy} @ {risk_pct}%",
        notes=notes,
    )


def sweep(program: Program, prof: TraderProfile, risks=(0.25, 0.5, 0.75, 1.0, 1.5, 2.0),
          policies=("fixed", "adaptive"), paths: int = 1000, seed: int = 7) -> list[dict]:
    rows = []
    for pol in policies:
        for r in risks:
            res = simulate(program, prof, risk_pct=r, policy=pol, paths=paths, seed=seed)
            rows.append({"policy": pol, "risk_pct": r, "pass_prob": round(res.pass_prob, 4),
                         "timeouts": round(res.timeouts, 4), "days_p50": res.days_to_pass["p50"],
                         "payout_prob": round(res.funded_payout_prob, 4), "ev": res.ev,
                         "top_fail": next(iter(res.fail_reasons), None)})
    return rows
