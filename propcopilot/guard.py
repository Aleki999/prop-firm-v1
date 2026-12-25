"""The copilot's risk brain: how much may this account risk on the next trade?

Every rule here comes from one observation in the research (docs/RESEARCH.md):
most challenges are not failed by bad ideas but by a loss *rule* - one oversized
day, a losing streak or a trailing floor. So the advisor sizes each trade from
the room that is actually left, not from a fixed percentage:

1. Base risk is small (0.5% by default) - risk that maximises pass odds is far
   below the risk most traders use.
2. A personal daily stop sits well inside the firm's daily limit
   (``daily_stop_frac`` of the allowance), and the remaining daily room is
   split across the losses you are prepared to take today.
3. Total room to the max-loss floor is split across ``survive_losses`` losers,
   so no streak shorter than that can end the account. Under trailing rules the
   floor moves up with you, so this is re-computed on every call.
4. After a loss streak the risk is cut (anti-martingale); never increased.
5. Near the target the risk glides down so the target is hit, not overshot -
   which also keeps a consistency rule happy and avoids needless exposure.
6. Under a consistency rule the day's profit is capped so no single day can
   exceed the allowed share of total profit.
7. Once the target is met the account goes into "lock" - only minimum-size
   trades to complete required trading days.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .account import FAILED, PASSED, PAUSED, TARGET, Account


@dataclass
class RiskPolicy:
    base_risk_pct: float = 0.5          # % of initial balance per trade, before throttles
    min_risk_pct: float = 0.1           # smallest meaningful trade; below this -> no trade
    max_risk_pct: float = 1.0           # hard ceiling whatever the room
    daily_stop_frac: float = 0.5        # personal daily stop = this share of the firm daily allowance
    max_losses_per_day: int = 2         # daily room is split across this many losers
    survive_losses: int = 8             # total room is split across this many losers
    buffer_frac: float = 0.1            # keep this share of each allowance untouched (slippage, spread, commissions)
    streak_cut_after: int = 2           # halve risk after this many consecutive losses
    stop_day_after_losses: int = 3      # no more trades today after this many losses
    max_trades_per_day: int = 6
    target_glide_rr: float = 2.0        # assumed reward:risk used to glide into the target
    lock_after_target: bool = True
    funded_risk_scale: float = 0.6      # funded accounts: protect the account, payouts compound

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class Advice:
    account_id: str
    allowed: bool
    max_risk: float                      # currency
    risk_pct: float                      # % of initial
    mode: str                            # normal | throttled | glide | lock | stop
    reasons: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    room: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def _personal_daily_room(acct: Account, pol: RiskPolicy) -> Optional[float]:
    """Money that may still be lost today before the *personal* daily stop."""
    dl = acct.program.daily_loss
    if dl is None:
        # No firm daily rule (e.g. some futures evals): impose a personal one
        # as a share of the max-loss allowance so a single day cannot end it.
        allowance = acct.program.max_dd.allowance * 0.5
        firm_floor = None
    else:
        firm_floor = acct.daily_floor()
        allowance = acct.day_start_balance - firm_floor if firm_floor is not None else dl.allowance
    personal_floor = acct.day_start_balance - pol.daily_stop_frac * allowance
    if firm_floor is not None:
        buffered_firm = firm_floor + pol.buffer_frac * allowance
        personal_floor = max(personal_floor, buffered_firm)
    return acct.equity - acct.open_risk - personal_floor


def advise(acct: Account, pol: RiskPolicy, *, extra_open_risk: float = 0.0) -> Advice:
    """Maximum currency risk for the next trade on ``acct`` (0 = do not trade)."""
    init = acct.initial
    adv = Advice(acct.id, False, 0.0, 0.0, "stop")
    if acct.status == FAILED:
        adv.reasons.append(f"account failed: {acct.fail_reason}")
        return adv
    if acct.status == PASSED:
        adv.reasons.append("phase passed - advance to the next phase before trading")
        return adv
    if acct.status == PAUSED:
        adv.reasons.append(f"paused for today: {acct.fail_reason or 'daily stop'}")
        return adv

    open_risk = acct.open_risk + extra_open_risk
    base = pol.base_risk_pct / 100.0 * init
    if acct.is_funded:
        base *= pol.funded_risk_scale
    mode = "normal"
    caps = {"base": base, "ceiling": pol.max_risk_pct / 100.0 * init}

    # 3. total room to the max-loss floor
    dd_allow = acct.program.max_dd.allowance
    total_room = acct.equity - open_risk - (acct.max_floor() + pol.buffer_frac * dd_allow)
    caps["total_room"] = total_room / max(1, pol.survive_losses)
    if acct.program.max_dd.mode == "trailing_intraday":
        adv.warnings.append("intraday trailing floor: open profit raises the floor - take partials / move stops, don't let winners round-trip")

    # 2. daily room (personal stop)
    day_room = _personal_daily_room(acct, pol)
    losses_left = max(1, pol.max_losses_per_day - acct.losses_today)
    caps["daily_room"] = day_room / losses_left
    adv.room = {
        "to_max_floor": round(acct.equity - acct.max_floor(), 2),
        "to_daily_floor": None if acct.daily_floor() is None else round(acct.equity - acct.daily_floor(), 2),
        "personal_daily_room": round(day_room, 2),
        "open_risk": round(open_risk, 2),
    }
    if day_room <= 0:
        adv.reasons.append("personal daily stop reached - done for today")
        return adv

    # day-level stops
    if acct.losses_today >= pol.stop_day_after_losses:
        adv.reasons.append(f"{acct.losses_today} losses today - stop for the day")
        return adv
    if acct.trades_today >= pol.max_trades_per_day:
        adv.reasons.append(f"max {pol.max_trades_per_day} trades per day reached")
        return adv

    # 4. streak throttle
    if acct.consecutive_losses >= pol.streak_cut_after:
        cut = base * (0.5 ** (acct.consecutive_losses - pol.streak_cut_after + 1))
        caps["streak"] = max(cut, base * 0.25, pol.min_risk_pct / 100.0 * init)
        mode = "throttled"

    if not acct.is_funded:
        ph = acct.phase
        remaining = acct.required_profit() - acct.profit
        # 7. lock after target
        if acct.status == TARGET or remaining <= 0:
            if pol.lock_after_target:
                missing_days = max(0, ph.min_days - acct.days_traded())
                if missing_days > 0 and acct.day_key not in acct.trading_days:
                    caps["lock"] = pol.min_risk_pct / 100.0 * init
                    mode = "lock"
                    adv.reasons.append(f"target met - {missing_days} trading day(s) left: one minimum-risk trade per day")
                elif missing_days > 0:
                    adv.reasons.append("target met - today's trading day already counted, wait for tomorrow")
                    return adv
                else:
                    adv.reasons.append("target met - close positions to finalize the phase")
                    return adv
        else:
            # 5. glide into target
            glide = remaining / max(0.1, pol.target_glide_rr)
            if glide < base:
                caps["glide"] = max(glide, pol.min_risk_pct / 100.0 * init)
                mode = "glide"
            # 6. consistency: cap today's profit
            if ph.consistency_pct:
                c = ph.consistency_pct / 100.0
                prior = acct.profit - acct.day_pnl.get(acct.day_key, 0.0)
                day_cap = max(c * ph.target, c * prior / (1 - c) if c < 1 else float("inf"))
                today_realized = acct.day_pnl.get(acct.day_key, 0.0)
                left = day_cap - today_realized
                if left <= 0:
                    adv.reasons.append(f"consistency: today's profit already {today_realized:,.0f} >= cap {day_cap:,.0f} - stop for today")
                    return adv
                caps["consistency"] = max(left / max(0.1, pol.target_glide_rr), pol.min_risk_pct / 100.0 * init)
                adv.room["consistency_day_cap"] = round(day_cap, 2)
    else:
        cp = acct.program.funded_consistency_pct
        if cp:
            adv.warnings.append(f"funded consistency {cp}%: keep each day below {cp}% of payout-window profit")

    risk = max(0.0, min(caps.values()))
    binding = min(caps, key=caps.get)
    adv.room["binding_cap"] = binding
    adv.max_risk = round(risk, 2)
    adv.risk_pct = round(100 * risk / init, 3)
    if risk < pol.min_risk_pct / 100.0 * init - 1e-9:
        adv.reasons.append(f"available risk {risk:,.2f} below minimum ({pol.min_risk_pct}% of initial) - binding: {binding}")
        adv.max_risk = 0.0
        adv.risk_pct = 0.0
        return adv
    adv.allowed = True
    if mode == "lock" or binding == "glide":
        adv.mode = mode if mode == "lock" else "glide"
    elif binding in ("base", "ceiling"):
        adv.mode = "normal"
    else:
        adv.mode = "throttled"
    adv.reasons.append(f"risk {risk:,.2f} ({adv.risk_pct}% of initial); binding cap: {binding}")
    return adv


def check_trade(acct: Account, pol: RiskPolicy, risk: float) -> Advice:
    """Pre-trade check of a specific risk amount."""
    adv = advise(acct, pol)
    if adv.allowed and risk > adv.max_risk + 1e-6:
        adv.allowed = False
        adv.reasons.append(f"requested risk {risk:,.2f} exceeds allowed {adv.max_risk:,.2f}")
    if risk == float("inf"):
        adv.allowed = False
        adv.reasons.append("no stop loss - every trade needs a stop for risk to be bounded")
    return adv
