"""propcopilot - a prop-firm challenge copilot.

Rules engine, adaptive risk guard, multi-account tracker and Monte Carlo
simulator for passing (and keeping) prop-firm accounts.
"""
__version__ = "0.1.0"

from .account import Account
from .guard import Advice, RiskPolicy, advise, check_trade
from .portfolio import Portfolio, Signal
from .rules import Program, get_program, load_catalog
from .sim import TraderProfile, simulate, sweep

__all__ = ["Account", "Advice", "RiskPolicy", "advise", "check_trade", "Portfolio", "Signal",
           "Program", "get_program", "load_catalog", "TraderProfile", "simulate", "sweep", "__version__"]
