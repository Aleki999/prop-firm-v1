import pytest

from propcopilot.account import Account
from propcopilot.guard import RiskPolicy, advise, check_trade
from propcopilot.instruments import lookup, size_position
from propcopilot.portfolio import Portfolio, Signal
from propcopilot.rules import get_program


@pytest.fixture
def ftmo():
    a = Account.new("f", get_program("ftmo_2step", 100_000))
    a.roll_day("d1")
    return a


def test_fresh_account_gets_base_risk(ftmo):
    adv = advise(ftmo, RiskPolicy())
    assert adv.allowed and adv.max_risk == 500 and adv.mode == "normal"


def test_personal_daily_stop_kicks_in_before_firm_limit(ftmo):
    pol = RiskPolicy()
    ftmo.record_trade(-2_500)          # 50% of the 5k daily allowance
    adv = advise(ftmo, pol)
    assert not adv.allowed and "daily stop" in adv.reasons[0]
    assert ftmo.status == "active"     # the firm rule was never touched


def test_losses_per_day_and_streak_throttle(ftmo):
    pol = RiskPolicy()
    ftmo.record_trade(-500); ftmo.record_trade(-500)
    adv = advise(ftmo, pol)
    assert adv.allowed and adv.max_risk == 250    # halved after 2 losses, and day room split
    ftmo.record_trade(-250)
    assert not advise(ftmo, pol).allowed           # 3 losses -> done for the day
    ftmo.roll_day("d2")
    adv = advise(ftmo, pol)
    assert adv.allowed and adv.max_risk >= 125     # streak cut is floored, never deadlocks


def test_near_the_floor_risk_shrinks_with_room():
    a = Account.new("a", get_program("ftmo_2step", 100_000))
    a.roll_day("d1"); a.record_trade(-2_000)
    a.roll_day("d2"); a.record_trade(-2_000)
    a.roll_day("d3"); a.record_trade(-2_000)
    a.roll_day("d4"); a.consecutive_losses = 0
    adv = advise(a, RiskPolicy())
    # room to 90k floor = 4,000 minus 10% buffer of the 10k allowance = 3,000 / 8 losers
    assert adv.max_risk == pytest.approx(375)
    assert adv.room["binding_cap"] == "total_room"


def test_glide_into_target(ftmo):
    ftmo.record_trade(9_600)
    ftmo.roll_day("d2")
    adv = advise(ftmo, RiskPolicy())
    assert adv.mode == "glide" and adv.max_risk == pytest.approx(200)   # 400 left / 2R


def test_lock_after_target_until_min_days(ftmo):
    ftmo.record_trade(10_200)
    adv = advise(ftmo, RiskPolicy())
    assert not adv.allowed                     # today's day already counted
    ftmo.roll_day("d2")
    adv = advise(ftmo, RiskPolicy())
    assert adv.allowed and adv.mode == "lock" and adv.max_risk == 100


def test_consistency_day_cap():
    a = Account.new("t", get_program("topstep_combine", 50_000))
    a.roll_day("d1"); a.record_trade(1_500)    # 50% of the 3k target already today
    adv = advise(a, RiskPolicy())
    assert not adv.allowed and "consistency" in adv.reasons[0]


def test_check_trade_rejects_oversize_and_no_stop(ftmo):
    assert not check_trade(ftmo, RiskPolicy(), 900).allowed
    assert check_trade(ftmo, RiskPolicy(), 400).allowed
    assert not check_trade(ftmo, RiskPolicy(), float("inf")).allowed


def test_failed_account_never_trades(ftmo):
    ftmo.record_trade(-5_000)
    assert ftmo.status == "failed" and not advise(ftmo, RiskPolicy()).allowed


def test_sizing():
    eu = lookup("EURUSD")
    assert size_position(eu, 1.0850, 1.0830, 500) == (2.5, 500.0)
    jpy = lookup("USDJPY")
    lots, risk = size_position(jpy, 150.00, 149.50, 500)
    assert lots == pytest.approx(1.5) and risk <= 500
    mnq = lookup("MNQ")
    assert size_position(mnq, 21000, 20980, 225) == (5, 200.0)
    assert size_position(lookup("NQ"), 21000, 20900, 500) == (0.0, 0.0)
    assert lookup("eurusd.pro").symbol == "EURUSD"


def test_signal_validation():
    with pytest.raises(ValueError):
        Signal("EURUSD", "buy", 1.08, 1.09)


@pytest.fixture
def pf(tmp_path):
    p = Portfolio(tmp_path / "s.json")
    p.add_account("A", "ftmo_2step", 100_000)
    p.add_account("B", "the5ers_high_stakes", 100_000)
    p.add_account("T", "topstep_combine", 50_000)
    return p


def test_plan_sizes_each_account_from_its_own_room(pf):
    pf.get("A").record_trade(-1_000); pf.get("A").record_trade(-1_000)
    plans = {p.account_id: p for p in pf.plan(Signal("EURUSD", "buy", 1.0850, 1.0830))}
    assert plans["A"].action == "trade" and plans["B"].action == "trade"
    assert plans["A"].risk < plans["B"].risk
    assert plans["T"].action == "skip"         # CFD symbol on a futures account


def test_cross_account_hedge_is_blocked(pf):
    sig = Signal("EURUSD", "buy", 1.0850, 1.0830)
    pf.record_fill("A", sig, 1.0, 200)
    plans = pf.plan(Signal("EURUSD", "sell", 1.0850, 1.0870), ["B"])
    assert plans[0].action == "skip" and "hedging" in plans[0].reasons[0]
    same = pf.plan(Signal("EURUSD", "buy", 1.0850, 1.0830), ["B"])
    assert same[0].action == "trade"


def test_open_risk_counts_against_room(pf):
    a = pf.get("A")
    base = advise(a, pf.policy).room["personal_daily_room"]
    pf.record_fill("A", Signal("EURUSD", "buy", 1.0850, 1.0830), 2.0, 400)
    assert advise(a, pf.policy).room["personal_daily_room"] == pytest.approx(base - 400)


def test_portfolio_persistence(pf, tmp_path):
    pf.get("A").record_trade(750)
    pf.policy.base_risk_pct = 0.4
    pf.save()
    q = Portfolio.load(tmp_path / "s.json")
    assert set(q.accounts) == {"A", "B", "T"}
    assert q.get("A").profit == 750 and q.policy.base_risk_pct == 0.4
