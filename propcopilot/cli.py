"""propcopilot command line."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from . import __version__
from .account import FAILED, PASSED
from .guard import RiskPolicy, check_trade
from .portfolio import Portfolio, Signal
from .rules import build_program, load_catalog
from .sim import TraderProfile, simulate, sweep

STATUS_ICON = {"active": "●", "funded": "★", "target_reached": "◎", "passed": "✔", "failed": "✖", "paused_today": "‖"}


def _money(x) -> str:
    return "-" if x is None else f"{x:,.0f}"


def _table(rows: list[list], header: list[str]) -> str:
    cols = [header] + [[str(c) for c in r] for r in rows]
    w = [max(len(r[i]) for r in cols) for i in range(len(header))]
    line = lambda r: "  ".join(c.ljust(w[i]) if i == 0 else c.rjust(w[i]) for i, c in enumerate(r))
    return "\n".join([line(header), line(["-" * x for x in w])] + [line(r) for r in cols[1:]])


def _pf(args) -> Portfolio:
    return Portfolio.load(Path(args.state) if args.state else None, args.rules)


def _out(args, obj, text: str) -> None:
    print(json.dumps(obj, indent=2, default=str) if args.json else text)


# ---------------------------------------------------------------- commands
def cmd_firms(args) -> None:
    cat = load_catalog(args.rules)
    rows = []
    for pid, spec in cat.items():
        size = args.size or spec["sizes"][min(len(spec["sizes"]) - 1, 3)]
        try:
            p = build_program(spec, size)
        except KeyError:
            continue
        dl = p.daily_loss
        daily = "-" if dl is None else (f"{dl.pct}%" if dl.pct and dl.base == "reference" else _money(dl.allowance)) + (" pause" if dl and dl.kind == "pause" else "")
        targets = " / ".join(_money(ph.target) for ph in p.phases)
        cons = ",".join(f"{ph.consistency_pct:.0f}%" for ph in p.phases if ph.consistency_pct) or "-"
        ver = "yes" if all(p.verified.values()) else ("dd" if p.verified.get("drawdown") else "no")
        rows.append([pid, p.firm, f"{int(size):,}", targets, daily, f"{_money(p.max_dd.allowance)} {p.max_dd.mode}", cons, ver])
    _out(args, list(cat.values()), _table(rows, ["program", "firm", "size", "targets", "daily", "max loss", "consist.", "verified"]) +
         "\n\nverified: yes = all fields checked, dd = drawdown rules checked (targets/fees unverified), no = unverified.\n"
         "Rules change: always confirm on the firm's site. Edit propcopilot/data/firms.json or pass --rules.")


def cmd_account(args) -> None:
    pf = _pf(args)
    if args.action == "add":
        broker = {"kind": args.broker}
        if args.broker in ("mt5", "mt5bridge") and not args.login:
            sys.exit(f"--broker {args.broker} needs --login (the MT5 account number)")
        if args.login:
            broker["login"] = int(args.login) if str(args.login).isdigit() else args.login
            for k in ("server", "path", "files_dir"):
                if getattr(args, k, None):
                    broker[k] = getattr(args, k)
        a = pf.add_account(args.id, args.program, args.size, args.phase, broker)
        pf.save()
        print(f"added {a.id}: {a.program.label} - phase {a.phase.name}, target {_money(a.phase.target)}, "
              f"max floor {_money(a.max_floor())}" + ("" if a.program.verified.get("targets") else
                                                       "\n  ! targets for this program are unverified - confirm them on the firm's site"))
    elif args.action == "remove":
        pf.accounts.pop(args.id)
        pf.save()
        print(f"removed {args.id}")
    elif args.action == "advance":
        a = pf.get(args.id)
        a.advance_phase()
        a.roll_to(datetime.now(timezone.utc))
        pf.save()
        print(f"{a.id} now in {a.phase.name}")
    elif args.action == "set":
        a = pf.get(args.id)
        pf.tick()
        a.mark(args.equity if args.equity is not None else a.equity, args.balance)
        pf.save()
        print(f"{a.id}: equity {_money(a.equity)} balance {_money(a.balance)} status {a.status}")


def cmd_status(args) -> None:
    pf = _pf(args)
    st = pf.status()
    pf.save()
    rows = []
    for s in st:
        nt = s["next_trade"]
        rows.append([
            f"{STATUS_ICON.get(s['status'], '?')} {s['id']}", s["program"], s["phase"],
            _money(s["equity"]), f"{s['profit']:+,.0f}",
            "-" if s["target"] is None else f"{s['progress_pct']:.0f}%",
            _money(s["daily_headroom"]), _money(s["max_headroom"]),
            f"{s['days_traded']}/{s['min_days']}",
            (f"{_money(nt['max_risk'])} ({nt['risk_pct']}%) {nt['mode']}" if nt["allowed"] else "no trade"),
        ])
    text = _table(rows, ["account", "program", "phase", "equity", "P&L", "target", "day room", "max room", "days", "next trade risk"]) if rows else \
        "no accounts yet - add one: propcopilot account add A1 --program ftmo_2step --size 100000"
    for s in st:
        nt = s["next_trade"]
        msgs = ([] if nt["allowed"] else nt["reasons"]) + nt["warnings"] + ([s["reason"]] if s["status"] == FAILED else [])
        if s["status"] == PASSED:
            msgs.append(f"PASSED {s['phase']} - run: propcopilot account advance {s['id']}")
        for m in msgs:
            text += f"\n  {s['id']}: {m}"
    _out(args, st, text)


def cmd_brief(args) -> None:
    """Daily game plan across all accounts."""
    pf = _pf(args)
    st = pf.status()
    pf.save()
    lines = ["PROP COPILOT - today's plan", ""]
    for s in st:
        nt = s["next_trade"]
        lines.append(f"[{s['id']}] {s['program']} · {s['phase']} · {s['status']}")
        if s["status"] in (FAILED,):
            lines.append(f"   failed: {s['reason']}")
            continue
        if s["target"] is not None:
            left = s["required_profit"] - s["profit"]
            lines.append(f"   to target: {_money(max(0, left))}  ·  progress {s['progress_pct']}%  ·  days {s['days_traded']}/{s['min_days']}")
        if s["daily_headroom"] is not None:
            lines.append(f"   firm daily floor {_money(s['daily_floor'])} (room {_money(s['daily_headroom'])})")
        lines.append(f"   max-loss floor {_money(s['max_floor'])} ({s['dd_mode']}, room {_money(s['max_headroom'])})")
        if nt["allowed"]:
            lines.append(f"   next trade: risk up to {_money(nt['max_risk'])} ({nt['risk_pct']}% · {nt['mode']})")
        else:
            lines.append(f"   next trade: NONE - {'; '.join(nt['reasons'])}")
        for w in nt["warnings"]:
            lines.append(f"   ! {w}")
        if s["consistency_pct"]:
            state = "no profit yet" if s["profit"] <= 0 else ("ok" if s["consistency_ok"] else "NOT ok yet - spread profit over more days")
            lines.append(f"   consistency {s['consistency_pct']:.0f}%: best day {_money(s['best_day'])} of {_money(max(0, s['profit']))} - {state}")
    pol = pf.policy
    lines += ["", f"Rules of the day: ≤{pol.max_losses_per_day} losers per account then stop · cut size after "
              f"{pol.streak_cut_after} losses in a row · no trade without a stop · no opposite positions across accounts · "
              "check the news calendar before entries."]
    _out(args, st, "\n".join(lines))


def cmd_trade(args) -> None:
    pf = _pf(args)
    status = pf.record_close(args.id, args.pnl, ticket=args.ticket, symbol=args.symbol or "")
    pf.save()
    a = pf.get(args.id)
    print(f"{a.id}: booked {args.pnl:+,.2f} → balance {_money(a.balance)} · status {status}" +
          (f" ({a.fail_reason})" if a.fail_reason else ""))


def cmd_check(args) -> None:
    pf = _pf(args)
    pf.tick()
    adv = check_trade(pf.get(args.id), pf.policy, args.risk)
    _out(args, adv.to_dict(), ("ALLOWED" if adv.allowed else "BLOCKED") + f" - max risk {_money(adv.max_risk)}\n  " +
         "\n  ".join(adv.reasons + adv.warnings))


def cmd_signal(args) -> None:
    pf = _pf(args)
    sig = Signal(args.symbol, args.side, args.entry, args.stop, args.target, args.fx)
    ids = args.accounts.split(",") if args.accounts else None
    plans = pf.plan(sig, ids)
    rows = [[p.account_id, p.action, p.lots or "-", _money(p.risk) if p.risk else "-", _money(p.max_risk), p.mode] for p in plans]
    text = f"{sig.side.upper()} {sig.symbol} @ {sig.entry} SL {sig.stop}" + (f" TP {sig.target} (R:R {sig.rr:.2f})" if sig.target else "") + "\n"
    text += _table(rows, ["account", "action", "lots", "risk", "allowed", "mode"])
    for p in plans:
        for m in (p.reasons if p.action == "skip" else []) + p.warnings:
            text += f"\n  {p.account_id}: {m}"
    if args.execute:
        from .brokers import get_broker
        fills = []
        for p in plans:
            if p.action != "trade":
                continue
            a = pf.get(p.account_id)
            kind = (a.broker or {}).get("kind", "paper")
            br = get_broker(kind)
            fill = br.place(a.broker, p.symbol or sig.symbol, sig.side, p.lots, sig.stop, sig.target, comment="propcopilot")
            if fill.ok:
                pf.record_fill(a.id, sig, p.lots, p.risk, fill.ticket)
            fills.append({"account": a.id, "ok": fill.ok, "ticket": fill.ticket, "message": fill.message})
            text += f"\n  → {a.id}: {'sent' if fill.ok else 'FAILED'} {fill.ticket or ''} {fill.message}"
        pf.save()
    else:
        text += "\n\n(dry run - add --execute to send through each account's broker; record results with `propcopilot trade`)"
    _out(args, [p.to_dict() for p in plans], text)


def _sync_once(args) -> list[dict]:
    from .sync import sync_account
    pf = _pf(args)
    ids = args.ids or [i for i, a in pf.accounts.items() if (a.broker or {}).get("kind", "paper") != "paper"]
    out = []
    for i in ids:
        try:
            r = sync_account(pf.get(i), instruments=pf.instruments)
        except Exception as e:  # report and continue with the other accounts
            r = {"account": i, "error": str(e)}
        out.append(r)
    pf.save()
    return out


def cmd_sync(args) -> None:
    import time
    if not args.watch:
        for r in _sync_once(args):
            print(json.dumps(r, default=str))
        return
    print(f"syncing every {args.watch:g}s - Ctrl+C to stop")
    last = {}
    try:
        while True:
            for r in _sync_once(args):
                key = r.get("account")
                line = json.dumps({k: v for k, v in r.items() if k != "warnings"}, default=str)
                if last.get(key) != line or r.get("error"):
                    stamp = datetime.now().strftime("%H:%M:%S")
                    print(f"{stamp} {line}")
                    for w in r.get("warnings", []):
                        print(f"{stamp}   ! {w}")
                    last[key] = line
            time.sleep(args.watch)
    except KeyboardInterrupt:
        pass


def cmd_bridge(args) -> None:
    import shutil
    from importlib import resources
    from .brokers.mt5bridge import find_bridge_dirs, find_mql5_dirs
    ea = Path(str(resources.files("propcopilot") / "mql5" / "PropCopilotBridge.mq5"))
    if args.action == "find":
        dirs = find_mql5_dirs()
        bridges = find_bridge_dirs()
        if not dirs:
            print("no MetaTrader 5 data folder found. Open MT5 once, or pass the folder with "
                  "PROPCOPILOT_MT5_FILES=/path/to/MQL5")
            return
        print("MetaTrader 5 data folders:")
        for d in dirs:
            print(f"  {d}")
        if not bridges:
            print("\nno running bridge yet - `propcopilot bridge install`, then attach PropCopilotBridge to a chart")
        for b in bridges:
            state = "live" if b["age_s"] < 30 else f"stale ({b['age_s']:.0f}s old)"
            print(f"\nlogin {b['login']} on {b['server']}: balance {_money(b['balance'])}, equity {_money(b['equity'])}, "
                  f"{state}, trading {'enabled' if b['trade_allowed'] else 'off'}\n  {b['dir']}")
    elif args.action == "install":
        targets = [Path(args.mql5_dir).expanduser()] if args.mql5_dir else find_mql5_dirs()
        if not targets:
            sys.exit("no MetaTrader 5 data folder found - pass --mql5-dir (in MT5: File > Open Data Folder > MQL5)")
        for t in targets:
            dest = t / "Experts" / "PropCopilotBridge.mq5"
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ea, dest)
            print(f"copied → {dest}")
        print("\nIn MetaTrader 5: press F4 (MetaEditor), open Experts > PropCopilotBridge.mq5, press Compile.\n"
              "Then Navigator > Expert Advisors > right-click > Refresh, and drag PropCopilotBridge onto one chart.\n"
              "Read-only by default; set InpAllowTrading=true and turn on Algo Trading to let\n"
              "`propcopilot signal --execute` place orders.")
    elif args.action == "path":
        print(ea)


def cmd_import(args) -> None:
    from .sync import import_csv
    pf = _pf(args)
    a = pf.get(args.id)
    n = import_csv(a, args.file, tz=args.tz)
    pf.save()
    print(f"{a.id}: imported {n} trades → balance {_money(a.balance)}, status {a.status}" + (f" ({a.fail_reason})" if a.fail_reason else ""))


def _profile(args) -> TraderProfile:
    rs = None
    if args.r_file:
        rs = [float(x) for x in Path(args.r_file).read_text().replace(",", "\n").split() if x.strip()]
    return TraderProfile(win_rate=args.win_rate, avg_win_r=args.avg_win, avg_loss_r=args.avg_loss,
                         trades_per_day=args.trades_per_day, cost_r=args.cost_r, r_multiples=rs)


def cmd_simulate(args) -> None:
    prog = build_program(load_catalog(args.rules)[args.program], args.size)
    prof = _profile(args)
    res = simulate(prog, prof, risk_pct=args.risk, policy=args.policy, paths=args.paths, seed=args.seed)
    phase = " · ".join(f"{ph.name} {p*100:.1f}%" for ph, p in zip(prog.phases, res.phase_pass) if p is not None)
    text = (f"{prog.label} · {res.policy} · {res.paths} paths · expectancy {res.expectancy_r:+.3f}R/trade\n"
            f"pass probability      {res.pass_prob*100:.1f}%   ({phase})\n"
            f"failure breakdown     " + (", ".join(f"{k} {v*100:.1f}%" for k, v in res.fail_reasons.items()) or "none") + "\n"
            f"days to pass          p50 {res.days_to_pass['p50']} · p90 {res.days_to_pass['p90']}\n"
            f"median eval drawdown  {res.max_dd_p50*100:.2f}% of size\n"
            f"funded payout prob.   {res.funded_payout_prob*100:.1f}% · mean payout {_money(res.funded_mean_payout)}\n"
            f"EV per attempt        {_money(res.ev)} {prog.currency} (fee {_money(prog.fee)})\n")
    if res.expectancy_r <= 0:
        text += "\n! your expectancy is ≤ 0 after costs: no risk policy can make this pass reliably. Fix the edge first.\n"
    if args.policy == "adaptive" and res.timeouts > 0:
        text += "  timeout under the adaptive policy = the guard parked the account near its floor instead of blowing it.\n"
    text += "\n".join("  · " + n for n in res.notes)
    _out(args, res.to_dict(), text)


def cmd_optimize(args) -> None:
    prog = build_program(load_catalog(args.rules)[args.program], args.size)
    prof = _profile(args)
    rows = sweep(prog, prof, paths=args.paths)
    best_pass = max(rows, key=lambda r: r["pass_prob"])
    best_ev = max(rows, key=lambda r: (r["ev"] if r["ev"] is not None else -1e18))
    tbl = _table([[r["policy"], f"{r['risk_pct']}%", f"{r['pass_prob']*100:.1f}%", r["days_p50"] or "-",
                   f"{r['payout_prob']*100:.0f}%", _money(r["ev"]), r["top_fail"] or "-"] for r in rows],
                 ["policy", "risk", "pass", "days p50", "payout", "EV", "main failure"])
    text = (f"{prog.label} · expectancy {prof.expectancy_r:+.3f}R\n{tbl}\n\n"
            f"max pass probability: {best_pass['policy']} @ {best_pass['risk_pct']}%\n"
            f"max expected value:   {best_ev['policy']} @ {best_ev['risk_pct']}%\n"
            f"apply with: propcopilot policy set base_risk_pct={best_pass['risk_pct']}")
    _out(args, rows, text)


def cmd_policy(args) -> None:
    pf = _pf(args)
    if args.action == "set":
        for kv in args.pairs:
            k, v = kv.split("=", 1)
            if not hasattr(pf.policy, k):
                sys.exit(f"unknown policy field {k}; fields: {', '.join(pf.policy.to_dict())}")
            cur = getattr(pf.policy, k)
            setattr(pf.policy, k, type(cur)(v.lower() in ("1", "true", "yes")) if isinstance(cur, bool) else type(cur)(v))
        pf.save()
    _out(args, pf.policy.to_dict(), "\n".join(f"{k} = {v}" for k, v in pf.policy.to_dict().items()))


def cmd_dashboard(args) -> None:
    from .dashboard import serve
    serve(Path(args.state) if args.state else None, args.rules, args.host, args.port)


# ------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="propcopilot", description="Prop-firm challenge copilot: rules, risk guard, multi-account tracker, simulator.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--state", help="state file (default ~/.propcopilot/state.json or $PROPCOPILOT_STATE)")
    p.add_argument("--rules", help="custom firms.json")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("firms", help="list programs and their rules")
    s.add_argument("--size", type=float)
    s.set_defaults(fn=cmd_firms)

    s = sub.add_parser("account", help="add / remove / advance / set an account")
    s.add_argument("action", choices=["add", "remove", "advance", "set"])
    s.add_argument("id")
    s.add_argument("--program")
    s.add_argument("--size", type=float)
    s.add_argument("--phase", type=int, default=0, help="0 = first phase; number of phases = funded")
    s.add_argument("--broker", default="paper", choices=["paper", "mt5bridge", "mt5"],
                   help="mt5bridge = MT5 via the PropCopilotBridge EA (macOS, Windows, Wine); mt5 = MetaTrader5 Python package (Windows)")
    s.add_argument("--files-dir", help="mt5bridge: the terminal's MQL5/Files/propcopilot folder (default: found automatically)")
    s.add_argument("--login")
    s.add_argument("--server")
    s.add_argument("--path", help="terminal64.exe of this account's MT5 install")
    s.add_argument("--equity", type=float)
    s.add_argument("--balance", type=float)
    s.set_defaults(fn=cmd_account)

    s = sub.add_parser("status", help="all accounts at a glance")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("brief", help="today's plan for every account")
    s.set_defaults(fn=cmd_brief)

    s = sub.add_parser("trade", help="book a closed trade's net P&L")
    s.add_argument("id")
    s.add_argument("pnl", type=float)
    s.add_argument("--ticket")
    s.add_argument("--symbol")
    s.set_defaults(fn=cmd_trade)

    s = sub.add_parser("check", help="may this account risk X on the next trade?")
    s.add_argument("id")
    s.add_argument("risk", type=float)
    s.set_defaults(fn=cmd_check)

    s = sub.add_parser("signal", help="size one trade idea for every account")
    s.add_argument("symbol")
    s.add_argument("side", choices=["buy", "sell"])
    s.add_argument("--entry", type=float, required=True)
    s.add_argument("--stop", type=float, required=True)
    s.add_argument("--target", type=float)
    s.add_argument("--fx", type=float, help="quote→USD rate for crosses (e.g. EURGBP: GBPUSD rate)")
    s.add_argument("--accounts", help="comma-separated ids (default: all live accounts)")
    s.add_argument("--execute", action="store_true")
    s.set_defaults(fn=cmd_signal)

    s = sub.add_parser("sync", help="pull balances/positions/deals from brokers")
    s.add_argument("ids", nargs="*")
    s.add_argument("--watch", type=float, metavar="SECONDS", help="keep syncing every N seconds")
    s.set_defaults(fn=cmd_sync)

    s = sub.add_parser("bridge", help="MetaTrader 5 file bridge (works on macOS): find / install / path")
    s.add_argument("action", choices=["find", "install", "path"])
    s.add_argument("--mql5-dir", help="install: the terminal's MQL5 folder (default: every one found)")
    s.set_defaults(fn=cmd_bridge)

    s = sub.add_parser("import", help="replay a CSV trade history into an account")
    s.add_argument("id")
    s.add_argument("file")
    s.add_argument("--tz", help="timezone of naive timestamps (default UTC)")
    s.set_defaults(fn=cmd_import)

    for name, fn, hlp in (("simulate", cmd_simulate, "Monte Carlo pass odds for a program"),
                          ("optimize", cmd_optimize, "sweep risk per trade, fixed vs adaptive")):
        s = sub.add_parser(name, help=hlp)
        s.add_argument("--program", required=True)
        s.add_argument("--size", type=float, required=True)
        s.add_argument("--win-rate", type=float, default=0.45)
        s.add_argument("--avg-win", type=float, default=2.0, help="average win in R")
        s.add_argument("--avg-loss", type=float, default=1.0, help="average loss in R")
        s.add_argument("--trades-per-day", type=int, default=3)
        s.add_argument("--cost-r", type=float, default=0.03, help="costs per trade in R")
        s.add_argument("--r-file", help="file of your real R-multiples (bootstrap)")
        s.add_argument("--paths", type=int, default=2000 if name == "simulate" else 600)
        if name == "simulate":
            s.add_argument("--risk", type=float, default=0.5, help="% of initial per trade")
            s.add_argument("--policy", choices=["adaptive", "fixed"], default="adaptive")
            s.add_argument("--seed", type=int, default=42)
        s.set_defaults(fn=fn)

    s = sub.add_parser("policy", help="show / set the risk policy")
    s.add_argument("action", choices=["show", "set"])
    s.add_argument("pairs", nargs="*", help="key=value")
    s.set_defaults(fn=cmd_policy)

    s = sub.add_parser("dashboard", help="local web dashboard")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.set_defaults(fn=cmd_dashboard)
    return p


def main(argv: Optional[list[str]] = None) -> None:
    for stream in (sys.stdout, sys.stderr):   # Windows consoles may not be UTF-8
        if hasattr(stream, "reconfigure") and (stream.encoding or "").lower().replace("-", "") != "utf8":
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        args.fn(args)
    except (KeyError, ValueError) as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
