"""Rule semantics, pinned to hand-computed examples (same worked examples as
LuxAlgo/prop-firm-sim docs/rule-semantics.md: $100k account)."""
import pytest

from propcopilot.account import FAILED, PASSED, PAUSED, TARGET, Account
from propcopilot.rules import DailyLossRule, MaxDrawdownRule, Phase, Program, get_program


def prog(max_dd=None, daily=None, phases=None, size=100_000.0):
    return Program(id="t", firm="T", name="Test", market="cfd", size=size, currency="USD",
                   reset_tz="UTC", reset_hour=0, daily_loss=daily,
                   max_dd=max_dd or MaxDrawdownRule(10_000, "static"),
                   phases=tuple(phases or [Phase("P1", 10_000, 0)]))


def test_static_floor_never_moves():
    a = Account.new("a", prog())
    a.roll_day("d1"); a.record_trade(4_000)
    a.roll_day("d2")
    assert a.max_floor() == 90_000
    a.record_trade(-13_000)            # back to 91k, above the static floor
    assert a.status != FAILED


def test_trailing_eod_ignores_intraday_spikes():
    a = Account.new("a", prog(MaxDrawdownRule(3_000, "trailing_eod")))
    a.roll_day("d1"); a.mark(104_000); a.mark(99_500, 99_500)
    a.roll_day("d2")
    assert a.max_floor() == 97_000
    a.mark(104_500, 104_500)
    a.roll_day("d3")
    assert a.max_floor() == 101_500
    a.mark(101_000, 101_000)          # above breakeven and dead
    assert a.status == FAILED


def test_trailing_intraday_is_harsher_than_static():
    a = Account.new("a", prog(MaxDrawdownRule(3_000, "trailing_intraday")))
    a.roll_day("d1"); a.mark(102_000)  # floating peak
    assert a.max_floor() == 99_000
    a.mark(98_500)
    assert a.status == FAILED
    b = Account.new("b", prog(MaxDrawdownRule(3_000, "static")))
    b.roll_day("d1"); b.mark(102_000); b.mark(98_500)
    assert b.status != FAILED


def test_trailing_locks_at_initial():
    a = Account.new("a", prog(MaxDrawdownRule(3_000, "trailing_intraday", lock_at_pct=0)))
    a.roll_day("d1"); a.mark(104_000, 104_000)
    assert a.max_floor() == 100_000
    a.mark(100_100, 100_100)
    assert a.status != FAILED


def test_daily_loss_initial_vs_reference_basis():
    initial = DailyLossRule(5_000, 5, base="initial")
    ref = DailyLossRule(5_000, 5, base="reference")
    assert initial.floor(102_000, 102_000) == 97_000
    assert ref.floor(102_000, 102_000) == pytest.approx(96_900)


def test_daily_reference_max_uses_day_start_equity():
    r = DailyLossRule(5_000, 5, base="initial", reference="max")
    assert r.floor(100_000, 101_500) == 96_500


def test_daily_hard_fails_and_pause_only_pauses():
    hard = Account.new("h", prog(daily=DailyLossRule(5_000, 5)))
    hard.roll_day("d1"); hard.record_trade(-5_000)
    assert hard.status == FAILED and "daily" in hard.fail_reason
    soft = Account.new("s", prog(daily=DailyLossRule(1_000, None, kind="pause"), max_dd=MaxDrawdownRule(3_000, "trailing_eod")))
    soft.roll_day("d1"); soft.record_trade(-1_000)
    assert soft.status == PAUSED
    soft.roll_day("d2")
    assert soft.status == "active"


def test_daily_floor_resets_from_new_day_balance():
    a = Account.new("a", prog(daily=DailyLossRule(5_000, 5)))
    a.roll_day("d1"); a.record_trade(-4_000)
    a.roll_day("d2")
    assert a.daily_floor() == 91_000
    a.record_trade(-4_000)             # 92k: above both floors
    assert a.status != FAILED


def test_phase_needs_target_min_days_and_flat_book():
    a = Account.new("a", prog(phases=[Phase("P1", 10_000, 3), Phase("P2", 5_000, 3)]))
    a.roll_day("d1"); a.record_trade(10_500)
    assert a.status == TARGET          # min days missing
    a.roll_day("d2"); a.note_trading_day()
    a.roll_day("d3"); a.note_trading_day(); a._evaluate()
    assert a.status == PASSED
    a.advance_phase()
    assert a.phase.name == "P2" and a.balance == 100_000 and a.status == "active"


def test_consistency_raises_effective_target():
    a = Account.new("a", prog(phases=[Phase("P1", 3_000, 0, consistency_pct=50)]))
    a.roll_day("d1"); a.record_trade(3_000)
    assert a.status == TARGET and a.required_profit() == 6_000
    a.roll_day("d2"); a.record_trade(1_000)
    assert a.status == TARGET
    a.roll_day("d3"); a.record_trade(2_000)
    assert a.status == PASSED


def test_catalog_programs_resolve():
    for pid, size in [("ftmo_2step", 100_000), ("topstep_combine", 50_000), ("apex_intraday_eval", 50_000), ("the5ers_high_stakes", 100_000)]:
        p = get_program(pid, size)
        assert p.max_dd.allowance > 0 and p.phases
    p = get_program("topstep_combine", 50_000)
    assert p.max_dd.allowance == 2_000 and p.phases[0].target == 3_000
    with pytest.raises(KeyError):
        get_program("topstep_combine", 75_000)


def test_roundtrip_serialization():
    p = get_program("ftmo_2step", 100_000)
    a = Account.new("a", p)
    a.roll_day("d1"); a.record_trade(1_234)
    b = Account.from_dict(a.to_dict(), p)
    assert b.snapshot() == a.snapshot()
