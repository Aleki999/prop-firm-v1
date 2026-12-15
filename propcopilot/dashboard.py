"""Local web dashboard: ``propcopilot dashboard`` → http://127.0.0.1:8765

Standard library only. Binds to localhost by default; state stays on disk in
your state file. Orders are never sent from the dashboard (planning only) -
execution stays an explicit CLI step.
"""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from .portfolio import Portfolio, Signal
from .rules import build_program, load_catalog
from .sim import TraderProfile, simulate


def _page() -> bytes:
    return (resources.files("propcopilot") / "web" / "index.html").read_bytes()


def make_handler(state: Optional[Path], rules: Optional[str]):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def _send(self, code: int, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = urlparse(self.path).path
            try:
                if path in ("/", "/index.html"):
                    return self._send(200, _page(), "text/html; charset=utf-8")
                if path == "/api/status":
                    pf = Portfolio.load(state, rules)
                    st = pf.status()
                    pf.save()
                    return self._send(200, {"accounts": st, "policy": pf.policy.to_dict(), "log": pf.log[-30:]})
                if path == "/api/firms":
                    cat = load_catalog(rules)
                    return self._send(200, [{"id": k, "firm": v["firm"], "name": v["name"], "sizes": v["sizes"]} for k, v in cat.items()])
                return self._send(404, {"error": "not found"})
            except Exception as e:
                return self._send(500, {"error": str(e)})

        def do_POST(self):
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self._send(415, {"error": "json only"})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                path = urlparse(self.path).path
                pf = Portfolio.load(state, rules)
                if path == "/api/signal":
                    sig = Signal(body["symbol"], body["side"], float(body["entry"]), float(body["stop"]),
                                 float(body["target"]) if body.get("target") else None)
                    plans = pf.plan(sig, body.get("accounts") or None)
                    return self._send(200, {"rr": sig.rr, "plans": [p.to_dict() for p in plans]})
                if path == "/api/trade":
                    st = pf.record_close(body["id"], float(body["pnl"]), symbol=body.get("symbol", ""))
                    pf.save()
                    return self._send(200, {"status": st})
                if path == "/api/account":
                    a = pf.add_account(body["id"], body["program"], float(body["size"]), int(body.get("phase", 0)))
                    pf.save()
                    return self._send(200, a.snapshot())
                if path == "/api/advance":
                    a = pf.get(body["id"])
                    a.advance_phase()
                    pf.tick()
                    pf.save()
                    return self._send(200, a.snapshot())
                if path == "/api/simulate":
                    prog = build_program(load_catalog(rules)[body["program"]], float(body["size"]))
                    prof = TraderProfile(win_rate=float(body.get("win_rate", 0.45)), avg_win_r=float(body.get("avg_win", 2)),
                                         avg_loss_r=float(body.get("avg_loss", 1)), trades_per_day=int(body.get("tpd", 3)))
                    out = {}
                    for pol in ("fixed", "adaptive"):
                        out[pol] = simulate(prog, prof, risk_pct=float(body.get("risk", 0.5)), policy=pol,
                                            paths=min(3000, int(body.get("paths", 1000)))).to_dict()
                    return self._send(200, out)
                return self._send(404, {"error": "not found"})
            except (KeyError, ValueError) as e:
                return self._send(400, {"error": str(e)})
            except Exception as e:
                return self._send(500, {"error": str(e)})
    return H


def serve(state: Optional[Path] = None, rules: Optional[str] = None, host: str = "127.0.0.1", port: int = 8765) -> None:
    srv = ThreadingHTTPServer((host, port), make_handler(state, rules))
    print(f"propcopilot dashboard on http://{host}:{port}  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
