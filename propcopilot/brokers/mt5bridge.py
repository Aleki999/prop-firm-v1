"""MT5 file bridge: talks to the PropCopilotBridge EA through files.

Works on macOS (MetaTrader 5 for Mac runs the EA unchanged), Windows and Linux/Wine,
with no MetaTrader5 Python package. The EA writes ``<login>_state.json`` into
``MQL5/Files/propcopilot`` every few seconds; propcopilot appends orders to
``<login>_commands.txt`` and reads the outcome from ``<login>_results.txt``.

Account config: ``{"kind": "mt5bridge", "login": 1234567, "files_dir": optional}``.
Without ``files_dir`` the folder is found automatically (see ``find_bridge_dirs``).
"""
from __future__ import annotations

import json
import os
import time
from glob import glob
from pathlib import Path
from typing import Optional

from .base import BrokerAccount, Fill

STALE_AFTER_S = 30.0


def _candidate_mql5_dirs() -> list[Path]:
    home = Path.home()
    roots: list[Path] = []
    env = os.environ.get("PROPCOPILOT_MT5_FILES")
    if env:
        p = Path(env).expanduser()
        # accept MQL5, MQL5/Files or MQL5/Files/propcopilot
        for _ in range(3):
            if p.name == "MQL5":
                return [p]
            p = p.parent
    # MetaTrader 5 for Mac (MetaQuotes' own app), CrossOver bottles, plain Wine
    roots += [home / "Library/Application Support/net.metaquotes.wine.metatrader5"]
    roots += [Path(p) for p in glob(str(home / "Library/Application Support/CrossOver/Bottles/*"))]
    roots += [home / ".wine", home / ".mt5"]
    patterns = []
    for r in roots:
        patterns += [str(r / "drive_c/Program Files/*/MQL5"),
                     str(r / "drive_c/Program Files (x86)/*/MQL5"),
                     str(r / "drive_c/users/*/AppData/Roaming/MetaQuotes/Terminal/*/MQL5")]
    appdata = os.environ.get("APPDATA")  # Windows
    if appdata:
        patterns.append(str(Path(appdata) / "MetaQuotes/Terminal/*/MQL5"))
    found = []
    for pat in patterns:
        found += [Path(p) for p in glob(pat) if Path(p).is_dir()]
    return list(dict.fromkeys(found))


def find_mql5_dirs() -> list[Path]:
    """Every MetaTrader 5 MQL5 data folder found on this machine."""
    return _candidate_mql5_dirs()


def find_bridge_dirs() -> list[dict]:
    """Bridge folders with at least one state file: [{dir, login, age_s, balance, equity, server}]."""
    out = []
    for mql5 in find_mql5_dirs():
        d = mql5 / "Files" / "propcopilot"
        for f in sorted(d.glob("*_state.json")) if d.is_dir() else []:
            try:
                st = json.loads(f.read_text(encoding="latin-1"))
            except (OSError, ValueError):
                continue
            out.append({"dir": str(d), "login": st.get("login"), "server": st.get("server"),
                        "balance": st.get("balance"), "equity": st.get("equity"),
                        "trade_allowed": st.get("trade_allowed"),
                        "age_s": round(time.time() - f.stat().st_mtime, 1)})
    return out


def _resolve_dir(account: dict) -> Path:
    if account.get("files_dir"):
        return Path(account["files_dir"]).expanduser()
    login = str(account.get("login", ""))
    for b in find_bridge_dirs():
        if str(b["login"]) == login:
            return Path(b["dir"])
    raise RuntimeError(
        f"no bridge state for login {login}: attach PropCopilotBridge to a chart in that account's MT5 terminal "
        "(propcopilot bridge install), or pass --files-dir / set PROPCOPILOT_MT5_FILES")


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="latin-1")
    for attempt in range(20):           # Windows: the EA may hold the file open for a moment
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.1 * (attempt + 1))
    raise RuntimeError(f"could not write {path}")


class MT5BridgeBroker:
    def __init__(self, timeout: float = 20.0, poll: float = 0.25, **_):
        self.timeout, self.poll = timeout, poll

    # -------------------------------------------------------------- state
    def read_state(self, account: dict) -> dict:
        d = _resolve_dir(account)
        f = d / f"{account['login']}_state.json"
        if not f.exists():
            raise RuntimeError(f"{f} not found - is PropCopilotBridge attached in the terminal logged in to {account['login']}?")
        age = time.time() - f.stat().st_mtime
        if age > STALE_AFTER_S:
            raise RuntimeError(f"bridge state is {age:.0f}s old - the terminal or the EA is not running")
        for _ in range(5):
            try:
                return json.loads(f.read_text(encoding="latin-1"))
            except ValueError:          # caught mid-write on a filesystem without atomic rename
                time.sleep(0.1)
        raise RuntimeError(f"could not parse {f}")

    def snapshot(self, account: dict) -> BrokerAccount:
        st = self.read_state(account)
        positions = [{"ticket": p["ticket"], "symbol": p["symbol"], "side": p["side"], "lots": p["lots"],
                      "entry": p["entry"], "stop": p.get("stop"), "profit": p.get("profit", 0.0),
                      "risk": p.get("risk")} for p in st.get("positions", [])]
        ba = BrokerAccount(float(st["balance"]), float(st["equity"]), positions, list(st.get("deals", [])))
        ba.extra = {"specs": st.get("specs", {}), "day_start_balance": st.get("day_start_balance"),
                    "trade_allowed": st.get("trade_allowed"), "max_risk_pct": st.get("max_risk_pct"),
                    "server": st.get("server"), "currency": st.get("currency")}
        return ba

    # ------------------------------------------------------------ orders
    def _send(self, account: dict, fields: list) -> Fill:
        d = _resolve_dir(account)
        login = account["login"]
        st = self.read_state(account)
        cmd_id = max(int(time.time() * 1000), int(st.get("last_cmd", 0)) + 1)
        cmds = d / f"{login}_commands.txt"
        keep = []
        if cmds.exists():               # drop lines the EA has already processed
            for ln in cmds.read_text(encoding="latin-1").splitlines():
                head = ln.split("|", 1)[0]
                if head.isdigit() and int(head) > int(st.get("last_cmd", 0)):
                    keep.append(ln)
        line = "|".join([str(cmd_id), str(int(time.time()))] + [str(x) for x in fields])
        _write_atomic(cmds, "\r\n".join(keep + [line]) + "\r\n")
        results = d / f"{login}_results.txt"
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            if results.exists():
                for ln in reversed(results.read_text(encoding="latin-1").splitlines()):
                    parts = ln.strip().split("|")
                    if parts and parts[0] == str(cmd_id):
                        status = parts[1] if len(parts) > 1 else "error"
                        if status == "ok":
                            ticket = parts[2] if len(parts) > 2 else None
                            price = float(parts[3]) if len(parts) > 3 and parts[3] else None
                            return Fill(True, ticket, price, "filled" if fields[0] == "open" else "|".join(parts[2:]))
                        return Fill(False, message=f"{status}: {'|'.join(parts[2:])}")
            time.sleep(self.poll)
        return Fill(False, message=f"no answer from the EA within {self.timeout:.0f}s - check the terminal's Experts tab; "
                                   "the command may still execute, run `propcopilot sync` before retrying")

    def place(self, account: dict, symbol: str, side: str, lots: float, stop: float,
              target: Optional[float] = None, comment: str = "propcopilot") -> Fill:
        return self._send(account, ["open", symbol, side, f"{lots:.4f}".rstrip("0").rstrip("."), repr(float(stop)),
                                    repr(float(target)) if target else "0"])

    def flatten(self, account: dict) -> list[Fill]:
        return [self._send(account, ["flatten"])]
