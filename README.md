# propcopilot: a prop-firm challenge copilot

A local, dependency-free (Python 3.10+, stdlib only) copilot for running **several
prop-firm accounts at once**. It enforces each firm's rules exactly, sizes every
trade from the room an account has left, tracks progress across accounts, and
simulates your pass odds before you pay for a challenge.

> **Read this first.** No tool can make a losing strategy pass. Industry pass rates
> are roughly 5–15 %, and around 7 % of buyers are ever paid (see
> [docs/RESEARCH.md](docs/RESEARCH.md)). Most failures come from loss rules, not from
> bad ideas: one oversized day, a losing streak, a trailing floor. propcopilot
> removes those failure modes. Your edge still has to come from you. If
> `propcopilot simulate` shows a negative expectancy after costs, fix that first.
> Not financial advice, and not affiliated with any firm.

## What it does

| | |
|---|---|
| **Rules engine** | All four max-loss modes (static, trailing end-of-day, trailing closed balance, trailing intraday equity, with locks), daily-loss variants (pct of initial or of the day's reference, balance vs. max(balance, equity), *hard* vs. *pause*), the firm's reset clock, profit targets, minimum days, and consistency rules as a moving target. 11 programs from FTMO, FundedNext, The5ers, FundingPips, Alpha Capital, E8, Blue Guardian, Topstep and Apex, in an editable `firms.json`. |
| **Risk guard** (the "passer") | For every trade it returns the most the account may risk. That's the minimum of: base risk (0.5 %), the personal daily stop (half the firm's daily limit) split across today's allowed losers, room to the max-loss floor split across 8 losers (re-computed as trailing floors move), a streak throttle, a glide into the target, a consistency day-cap, and a "lock" once the target is hit (minimum-size trades only, to complete trading days). Every number comes with the reason. |
| **Multi-account planner / copier** | One trade idea (symbol, side, entry, stop) gets a lot size per account, each from that account's own room. It blocks opposite positions across your accounts (cross-account hedging is banned at every firm), CFD/futures mismatches, and copying into accounts whose firm forbids it. It also warns when several accounts at one firm take the same trade. |
| **Tracker** | Equity, floors, headroom, progress, days and consistency for every account, from manual entries, CSV history import, or MetaTrader 5 sync. |
| **Simulator / optimizer** | Monte Carlo of complete challenges (all phases, then a funded stage with payouts and EV after fees), run through *the same* account engine and guard used live. Fixed-risk vs. copilot, sweep of risk per trade, and bootstrap from your own R-multiples to keep streaks. |
| **Dashboard** | `propcopilot dashboard` serves a local page with account cards (floor → target track), the trade planner and the pass-odds comparison. |

![dashboard](docs/dashboard.png)

## Quick start

```bash
pip install -e .            # or run in place with: python -m propcopilot …
```

<details>
<summary><b>macOS setup</b></summary>

The Python that ships with macOS (`/usr/bin/python3`, from the Xcode command-line tools) is
3.9, and propcopilot needs 3.10 or newer. Install a current Python with
[Homebrew](https://brew.sh) or from [python.org](https://www.python.org/downloads/macos/):

```bash
brew install python
```

Then, from the repository folder:

```bash
python3 -m venv .venv
```

```bash
source .venv/bin/activate
```

```bash
pip install -e .
```

```bash
propcopilot dashboard
```

Open http://127.0.0.1:8765 in your browser. Everything except the MT5 connection works the
same on macOS (see [Brokers](#brokers)). Run `source .venv/bin/activate` again in each new
terminal window before using `propcopilot`.
</details>

```bash
propcopilot firms
```

```bash
propcopilot account add FTMO-1 --program ftmo_2step --size 100000
```

```bash
propcopilot account add TOP-1  --program topstep_combine --size 50000
```

```bash
propcopilot brief
```

```bash
propcopilot signal EURUSD buy --entry 1.0850 --stop 1.0830 --target 1.0890
```

```bash
propcopilot trade FTMO-1 -250
```

```bash
propcopilot status
```

```bash
propcopilot dashboard
```

`propcopilot brief` prints today's plan for every account. `signal` sizes one idea for all of
them (dry run). `trade` books a closed trade's net P&L, after which the guard re-sizes
everything. The dashboard runs at http://127.0.0.1:8765.

### Know your odds before paying the fee

```bash
propcopilot simulate --program ftmo_1step --size 100000 --win-rate 0.45 --avg-win 1.8 --risk 1 --policy fixed
```

```bash
propcopilot simulate --program ftmo_1step --size 100000 --win-rate 0.45 --avg-win 1.8 --risk 1 --policy adaptive
```

```bash
propcopilot optimize --program ftmo_2step --size 100000 --win-rate 0.45 --avg-win 1.8
```

Example (1,000 paths, 45 % win rate, 1.8R average win, 3 trades/day, 0.03R costs):

| Program | Fixed 1 % risk | Copilot @ 1 % base |
|---|---|---|
| FTMO 1-Step (3 % daily) | 29 % pass, 71 % fail on the daily rule | 94 % pass, 0 % blown |
| FTMO 2-Step | 87 % pass, 13 % blown | 94 % pass, 0 % blown |
| Topstep 50k | 57 % pass, 43 % blown | 76 % pass, 0 % blown |
| Apex 50k intraday trail | 50 % pass, 50 % blown | 69 % pass, 0 % blown |

Under the copilot, the accounts that don't pass weren't blown. The guard
"parked" them near the floor at minimum size, and the simulator counts that as a
timeout. With a strong edge, a plain fixed 0.5 % does about as well. The guard
earns its keep when sizing is aggressive, the daily rule is tight, the floor
trails, or the edge is thin. EV is a separate question: fees are fixed and
payouts scale, so EV often peaks at more risk than pass probability does.
`optimize` shows both.

Use your real trade history with `--r-file my_r_multiples.txt`. It
block-bootstraps your own streaks.

## Brokers

* **paper** (default): fills recorded in the state file.
* **mt5** (Windows only): `pip install MetaTrader5`, then
  `propcopilot account add FTMO-1 --program ftmo_2step --size 100000 --broker mt5 --login 1234567 --server FTMO-Demo --path "C:/…/terminal64.exe"`.
  Put the password in the `PROPCOPILOT_MT5_1234567` environment variable; it's never stored.
  `propcopilot sync` pulls balance, equity, positions and closed deals.
  `propcopilot signal … --execute` sends the planned orders with stops. Use one terminal
  install per account, as trade copiers do. *The MT5 adapter follows the documented API but
  could not be run in CI. Test on a demo account first.*
* **On a Mac:** MetaQuotes' `MetaTrader5` Python package is Windows-only, and MetaTrader 5
  for Mac is a Windows build running inside a compatibility layer, so `--broker mt5` won't
  work there. Your options: track MT5 accounts with `propcopilot trade` (after each close)
  or `propcopilot import` (the terminal's history exported as CSV), or run propcopilot with
  `--broker mt5` on a Windows PC or Windows VPS. Avoid cloud copy/bridge services: several
  firms ban them (FundedNext, for example).
* Futures platforms (Tradovate, Rithmic, ProjectX): book trades with `propcopilot trade` or
  `propcopilot import` for now. An adapter only needs `snapshot / place / flatten`
  (see `propcopilot/brokers/base.py`).

## Tuning the policy

```bash
propcopilot policy show
```

```bash
propcopilot policy set base_risk_pct=0.4 daily_stop_frac=0.4 survive_losses=10
```

| Field | Default | Meaning |
|---|---|---|
| `base_risk_pct` | 0.5 | % of initial balance per trade, before throttles |
| `daily_stop_frac` | 0.5 | personal daily stop as a share of the firm's daily allowance |
| `max_losses_per_day` / `stop_day_after_losses` | 2 / 3 | split the daily room across these losers; stop after this many |
| `survive_losses` | 8 | room to the max-loss floor is split across this many losers |
| `buffer_frac` | 0.1 | share of each allowance never used (spread, slippage, commission) |
| `streak_cut_after` | 2 | halve size after this many consecutive losses (floored at ¼) |
| `target_glide_rr` | 2.0 | R:R assumed when gliding into the target |
| `funded_risk_scale` | 0.6 | funded accounts trade smaller: protect the payout stream |

## Rules data

`propcopilot/data/firms.json`. Drawdown semantics come from the MIT-licensed
[kburrus64-max/prop-firm-rules](https://github.com/kburrus64-max/prop-firm-rules) dataset
(verified 2026-10-04). Targets, minimum days and fees are the commonly published values and
are flagged `"targets": false` until you confirm them. Firms change rules often: edit the
file, or pass `--rules my_firms.json`.

## Project layout

```
propcopilot/
  rules.py        rule semantics + catalog loader
  account.py      one account's live state, floors, phase/pass/fail evaluation
  guard.py        RiskPolicy + advise(): the per-trade risk budget
  portfolio.py    many accounts: persistence, status, signal planning, compliance checks
  instruments.py  contract specs + lot sizing
  sim.py          Monte Carlo + risk sweep (uses account.py + guard.py)
  sync.py         broker sync, CSV import
  brokers/        paper, mt5
  dashboard.py    local web UI (web/index.html)
  cli.py
tests/            33 tests, including hand-computed rule examples
docs/RESEARCH.md  research notes, sources, reference repos
```

```bash
python -m pytest -q
```

## Credits

The design draws on these MIT-licensed projects from the `prop-firm` / `funded-account`
GitHub topics: LuxAlgo/prop-firm-sim (rule semantics, bootstrap), kburrus64-max/prop-firm-rules
(rules data), MT5-Automation-Labs/mt5-prop-firm-guard (guard features), Makeph/prop-ev (EV
framing), Viprasol-Tech/claude-prop-firm-skills (restricted practices), Do-T224/propcopy
(multi-account copying). See [NOTICE](NOTICE).
