import json

from propcopilot.cli import main
from propcopilot.rules import get_program
from propcopilot.sim import TraderProfile, simulate
from propcopilot.sync import import_csv
from propcopilot.account import Account


def test_simulation_is_deterministic():
    p = get_program("ftmo_2step", 100_000)
    prof = TraderProfile(win_rate=0.45, avg_win_r=1.8)
    a = simulate(p, prof, paths=200, seed=1)
    b = simulate(p, prof, paths=200, seed=1)
    assert a.to_dict() == b.to_dict()


def test_negative_edge_cannot_pass():
    p = get_program("ftmo_2step", 100_000)
    prof = TraderProfile(win_rate=0.30, avg_win_r=1.5)
    for pol in ("fixed", "adaptive"):
        assert simulate(p, prof, policy=pol, risk_pct=1.0, paths=300).pass_prob < 0.05


def test_guard_beats_fixed_risk_on_tight_daily_rule():
    # FTMO 1-Step: 3% daily. 3 trades/day at a fixed 1% + costs breaches it on a 3-loss day.
    p = get_program("ftmo_1step", 100_000)
    prof = TraderProfile(win_rate=0.45, avg_win_r=1.8, trades_per_day=3)
    fixed = simulate(p, prof, policy="fixed", risk_pct=1.0, paths=400)
    guard = simulate(p, prof, policy="adaptive", risk_pct=1.0, paths=400)
    assert fixed.fail_reasons.get("fail:daily loss", 0) > 0.3
    assert guard.pass_prob > fixed.pass_prob + 0.3


def test_bootstrap_profile_runs():
    p = get_program("topstep_combine", 50_000)
    prof = TraderProfile(r_multiples=[2, -1, -1, 1.5, -1, 3, -1, 0.5, -1, 2], trades_per_day=2)
    res = simulate(p, prof, paths=100)
    assert 0 <= res.pass_prob <= 1


def test_csv_import(tmp_path):
    f = tmp_path / "h.csv"
    f.write_text("time,symbol,pnl\n2026-12-01T10:00:00,EURUSD,1200\n2026-12-01T15:00:00,EURUSD,-300\n2026-12-02T10:00:00,XAUUSD,900\n")
    a = Account.new("a", get_program("ftmo_2step", 100_000))
    assert import_csv(a, f) == 3
    assert a.profit == 1_800 and a.days_traded() == 2 and a.best_day() == 900


def test_cli_end_to_end(tmp_path, capsys):
    st = str(tmp_path / "s.json")
    main(["--state", st, "account", "add", "A1", "--program", "ftmo_2step", "--size", "100000"])
    main(["--state", st, "trade", "A1", "-400"])
    main(["--state", st, "--json", "status"])
    out = capsys.readouterr().out
    status = json.loads(out[out.index("["):])
    assert status[0]["profit"] == -400 and status[0]["next_trade"]["allowed"]
    main(["--state", st, "--json", "signal", "XAUUSD", "sell", "--entry", "2650", "--stop", "2660"])
    out = capsys.readouterr().out
    plans = json.loads(out)
    assert plans[0]["action"] == "trade" and plans[0]["risk"] <= plans[0]["max_risk"]
    main(["--state", st, "brief"])
    assert "today's plan" in capsys.readouterr().out
