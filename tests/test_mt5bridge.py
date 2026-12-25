"""MT5 file bridge, driven by a Python stand-in for PropCopilotBridge.mq5 that follows
the same file protocol (state json, commands txt, results txt)."""
import json
import threading
import time
from pathlib import Path

import pytest

from propcopilot.brokers.mt5bridge import MT5BridgeBroker, find_bridge_dirs, find_mql5_dirs
from propcopilot.cli import main
from propcopilot.portfolio import Portfolio, Signal
from propcopilot.sync import sync_account

LOGIN = 5100123


class FakeEA:
    """Mimics the EA: exports state, executes commands once, appends results."""

    def __init__(self, files: Path, login=LOGIN, balance=100_000.0, trade_allowed=True):
        self.dir = files / "propcopilot"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.login, self.balance, self.equity = login, balance, balance
        self.trade_allowed = trade_allowed
        self.positions, self.deals = [], []
        self.last_cmd = 0
        self.day_start_balance = balance
        self.specs = {"EURUSD.r": {"point_value": 100000.0, "lot_step": 0.01, "min_lot": 0.01, "max_lot": 50, "digits": 5},
                      "US30.cash": {"point_value": 10.0, "lot_step": 0.01, "min_lot": 0.01, "max_lot": 100, "digits": 2}}
        self.export()

    def export(self):
        st = {"version": 1, "login": self.login, "server": "Demo-Server", "currency": "USD",
              "balance": self.balance, "equity": self.equity, "trade_allowed": self.trade_allowed,
              "max_risk_pct": 1.0, "last_cmd": self.last_cmd, "positions": self.positions, "deals": self.deals,
              "day_start_balance": self.day_start_balance, "specs": self.specs}
        tmp = self.dir / f"{self.login}_state.tmp"
        tmp.write_text(json.dumps(st))
        for _ in range(50):
            try:
                tmp.replace(self.dir / f"{self.login}_state.json")
                return
            except PermissionError:   # Windows: a reader has the file open. The real EA's FileMove
                time.sleep(0.02)      # fails the same way and simply retries on its next timer tick

    def process(self) -> int:
        f = self.dir / f"{self.login}_commands.txt"
        done = 0
        if not f.exists():
            return done
        for ln in f.read_text().splitlines():
            p = ln.strip().split("|")
            if len(p) < 3 or int(p[0]) <= self.last_cmd:
                continue
            self.last_cmd = int(p[0])
            if not self.trade_allowed:
                res = "rejected|trading is disabled in the EA inputs (InpAllowTrading=false)"
            elif p[2] == "open":
                ticket = str(900000 + len(self.positions))
                self.positions.append({"ticket": ticket, "symbol": p[3], "side": p[4], "lots": float(p[5]),
                                       "entry": 1.085, "stop": float(p[6]), "profit": 0.0, "risk": 200.0})
                res = f"ok|{ticket}|1.08500"
            elif p[2] == "flatten":
                n = len(self.positions)
                self.positions = []
                res = f"ok|closed {n}, failed 0"
            else:
                res = "error|unknown action"
            with open(self.dir / f"{self.login}_results.txt", "a") as fh:
                fh.write(f"{p[0]}|{res}\r\n")
            done += 1
        if done:
            self.export()
        return done

    def run_in_background(self, seconds=15.0):
        """Answer the next command (or give up after `seconds`)."""
        def loop():
            end = time.time() + seconds
            while time.time() < end:
                if self.process():
                    return
                time.sleep(0.05)
        t = threading.Thread(target=loop, daemon=True)
        t.start()
        return t


@pytest.fixture
def mac_home(tmp_path, monkeypatch):
    """A fake macOS home with MetaTrader 5 for Mac's Wine layout."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))   # Path.home() on Windows
    monkeypatch.delenv("PROPCOPILOT_MT5_FILES", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    mql5 = tmp_path / "Library/Application Support/net.metaquotes.wine.metatrader5/drive_c/Program Files/MetaTrader 5/MQL5"
    (mql5 / "Files").mkdir(parents=True)
    (mql5 / "Experts").mkdir()
    return mql5


def test_finds_mac_terminal_and_bridge(mac_home):
    assert find_mql5_dirs() == [mac_home]
    assert find_bridge_dirs() == []
    FakeEA(mac_home / "Files")
    b = find_bridge_dirs()
    assert len(b) == 1 and b[0]["login"] == LOGIN and b[0]["age_s"] < 5


def test_env_override(tmp_path, monkeypatch):
    mql5 = tmp_path / "custom" / "MQL5"
    (mql5 / "Files" / "propcopilot").mkdir(parents=True)
    monkeypatch.setenv("PROPCOPILOT_MT5_FILES", str(mql5 / "Files" / "propcopilot"))
    assert find_mql5_dirs() == [mql5]


def test_stale_state_is_an_error(mac_home):
    ea = FakeEA(mac_home / "Files")
    f = ea.dir / f"{LOGIN}_state.json"
    old = time.time() - 120
    import os
    os.utime(f, (old, old))
    with pytest.raises(RuntimeError, match="not running"):
        MT5BridgeBroker().read_state({"kind": "mt5bridge", "login": LOGIN})


def test_first_sync_takes_broker_state_but_not_old_history(mac_home, tmp_path):
    ea = FakeEA(mac_home / "Files", balance=101_200.0)
    ea.equity = 101_050.0
    ea.day_start_balance = 100_700.0
    ea.deals = [{"deal": "1", "ticket": "11", "symbol": "EURUSD.r", "pnl": 700.0, "close": True, "today": False},
                {"deal": "2", "ticket": "12", "symbol": "EURUSD.r", "pnl": -7.0, "close": False, "today": True},
                {"deal": "3", "ticket": "12", "symbol": "EURUSD.r", "pnl": 507.0, "close": True, "today": True}]
    ea.positions = [{"ticket": "13", "symbol": "US30.cash", "side": "buy", "lots": 1.0, "entry": 42000.0,
                     "stop": 41980.0, "profit": -150.0, "risk": 200.0}]
    ea.export()
    pf = Portfolio(tmp_path / "s.json")
    a = pf.add_account("FTMO-1", "ftmo_2step", 100_000, broker={"kind": "mt5bridge", "login": LOGIN})
    r = sync_account(a)
    assert r["new_closed"] == 1                             # only today's close is a trade
    assert a.balance == 101_200 and a.equity == 101_050
    assert a.day_start_balance == 100_700                   # daily floor anchored on the real day start
    assert a.daily_floor() == 95_700
    assert a.day_pnl[a.day_key] == pytest.approx(500.0)     # 507 close - 7 entry commission
    assert a.open_risk == 200 and a.positions[0]["symbol"] == "US30.cash"
    assert a.broker["specs"]["EURUSD.r"]["point_value"] == 100000.0
    # a second sync with nothing new books nothing
    assert sync_account(a)["new_closed"] == 0
    ea.deals.append({"deal": "4", "ticket": "13", "symbol": "US30.cash", "pnl": -200.0, "close": True, "today": True})
    ea.positions, ea.balance, ea.equity = [], 101_000.0, 101_000.0
    ea.export()
    r = sync_account(a)
    assert r["new_closed"] == 1 and a.consecutive_losses == 1 and a.open_risk == 0


def test_plan_uses_broker_symbol_and_spec(mac_home, tmp_path):
    FakeEA(mac_home / "Files")
    pf = Portfolio(tmp_path / "s.json")
    a = pf.add_account("A", "ftmo_2step", 100_000, broker={"kind": "mt5bridge", "login": LOGIN})
    sync_account(a)
    plan = pf.plan(Signal("US30", "buy", 42000, 41950))[0]
    # broker spec: $10 per point per lot -> 500 risk / (50 pts * 10) = 1.0 lot (default table would say 10 lots)
    assert plan.symbol == "US30.cash" and plan.lots == pytest.approx(1.0) and plan.risk == pytest.approx(500)


def test_hedge_check_sees_through_broker_suffixes(mac_home, tmp_path):
    ea = FakeEA(mac_home / "Files")
    ea.positions = [{"ticket": "1", "symbol": "EURUSD.r", "side": "buy", "lots": 1, "entry": 1.085, "stop": 1.083, "risk": 200.0}]
    ea.export()
    pf = Portfolio(tmp_path / "s.json")
    a = pf.add_account("A", "ftmo_2step", 100_000, broker={"kind": "mt5bridge", "login": LOGIN})
    pf.add_account("B", "the5ers_high_stakes", 100_000)
    sync_account(a)
    plans = pf.plan(Signal("EURUSD", "sell", 1.0850, 1.0870), ["B"])
    assert plans[0].action == "skip" and "hedging" in plans[0].reasons[0]


def test_execute_round_trip_through_files(mac_home, tmp_path, capsys):
    ea = FakeEA(mac_home / "Files")
    st = str(tmp_path / "s.json")
    main(["--state", st, "account", "add", "A", "--program", "ftmo_2step", "--size", "100000",
          "--broker", "mt5bridge", "--login", str(LOGIN)])
    main(["--state", st, "sync"])
    t = ea.run_in_background()
    main(["--state", st, "signal", "EURUSD", "buy", "--entry", "1.0850", "--stop", "1.0830", "--execute"])
    t.join()
    out = capsys.readouterr().out
    assert "→ A: sent 900000" in out
    cmd = (ea.dir / f"{LOGIN}_commands.txt").read_text().strip().split("|")
    assert cmd[2:7] == ["open", "EURUSD.r", "buy", "2.5", "1.083"]   # broker symbol, sized from broker spec
    assert ea.positions and ea.positions[0]["lots"] == 2.5
    # the EA's own answer is passed through when it refuses
    ea.trade_allowed = False
    ea.export()
    t = ea.run_in_background()
    fill = MT5BridgeBroker().place({"kind": "mt5bridge", "login": LOGIN}, "EURUSD.r", "buy", 0.5, 1.083)
    t.join()
    assert not fill.ok and "InpAllowTrading" in fill.message


def test_no_answer_times_out_with_advice(mac_home):
    FakeEA(mac_home / "Files")
    fill = MT5BridgeBroker(timeout=0.5).place({"kind": "mt5bridge", "login": LOGIN}, "EURUSD.r", "buy", 0.5, 1.083)
    assert not fill.ok and "propcopilot sync" in fill.message


def test_bridge_install_copies_ea(mac_home, capsys):
    main(["bridge", "install"])
    dest = mac_home / "Experts" / "PropCopilotBridge.mq5"
    assert dest.exists() and "OnTimer" in dest.read_text()
