# Research notes: how prop-firm challenges are failed and passed

Compiled 2026-12-15 for propcopilot. Figures marked *(vendor)* come from firms or
vendors and are not independently audited.

## 1. The base rates

| Metric | Range seen | Notes |
|---|---|---|
| Challenge pass rate (any phase → funded) | **~5–15 %** | Most firms that disclose report 5–10 %; one live firm dashboard shows 13.5 % (1-step) / 8.7 % (2-step) *(vendor)*. Only ~13 of 50 firms disclose anything. |
| Buyers ever paid | **~7 %** | 2025 industry-disclosure summary *(vendor)* |
| Funded traders with ≥1 payout | ~45 % | *(vendor)* |
| Funded accounts kept long term | < 5 % | *(vendor)* |

The conclusion every source agrees on: **the default outcome is failure, and
the fee is the firm's revenue.** A copilot can't create an edge. What it can
do is keep a trader who has an edge from losing the account to the rules.

## 2. Why accounts fail

* **About 70 % of failures are loss-rule breaches** (daily loss or max
  drawdown), not slow bleeds *(vendor estimate, no methodology given)*.
* **The daily limit is the main trap.** It's smaller than the max loss, so one
  oversized or revenge-traded session ends an attempt that was on track.
  Revenge trading is the single most cited behavioural cause.
* **Costs push you over the line.** Commission, spread, swap and slippage count
  toward the limit. Example: risking exactly 1 % three times against a 3 %
  daily limit fails once costs are added. The simulator reproduces this: FTMO
  1-Step at a fixed 1 % with 3 trades a day fails about 70 % of attempts on the
  daily rule alone.
* **"Trailing drawdown" covers four different rules.** Static, trailing
  end-of-day, trailing closed balance and trailing intraday equity (the
  futures-style rule) have very different odds at the same headline number.
  The intraday trail cuts pass probability by a third or more versus static,
  and it means an account can fail while still above breakeven.
* **"5 % daily" is four switches:** 5 % of what (initial vs. the day's
  reference), anchored on what (day-start balance vs. max(balance, equity)),
  whether open P&L counts, and whether the check is intraday or at the close.
* **Streaks, not averages, breach rules.** Win-rate math that assumes i.i.d.
  trades overstates pass odds. Bootstrapping real R-multiples in blocks keeps
  the streaks.
* **Consistency rules move the target.** "Best day ≤ X % of total profit" means
  one big day raises the profit you need to `best_day / X`, and it forces extra
  days at risk.

## 3. What the traders who pass do

1. **Risk 0.25–1 % per trade**, even when the rules would allow 2–3 %. At 1 % a
   trader can lose ten in a row inside most max-loss limits. Some sources go to
   0.35 % until a 2 % cushion is built.
2. **A personal daily stop 30–50 % inside the firm's limit**, e.g. stop at
   −2.5 % on a 5 % rule (FTMO guidance: stop at 4.5 % or lower on a 5 % rule).
3. **Work backwards from the daily limit:** `risk ≤ (daily room − cost buffer) / max losers per day`.
4. **Cut size after losses and never add after losses** (anti-martingale).
5. **Stop when the target is hit.** Then only make the minimum trades needed to
   reach the required trading days.
6. **Know the exact rule semantics** of each account: reset time and timezone,
   balance vs. equity, trailing mode and lock level.
7. **Avoid restricted practices:** news-window trading where it's banned,
   hedging between accounts, copying third-party signals, tick scalping and
   latency arbitrage. These void accounts even when the numbers are fine.
8. **The risk that maximises pass odds isn't the risk that maximises EV.**
   Fees are fixed and payouts scale, so EV prefers somewhat more risk than
   passing does. Pick consciously (`propcopilot optimize`).

## 4. Rules per firm (summary; full data in `propcopilot/data/firms.json`)

| Program | Daily loss | Max loss | Target(s) | Notes |
|---|---|---|---|---|
| FTMO 2-Step | 5 % of initial, from day-start balance, equity-based, reset 00:00 Prague | 10 % static | 10 % / 5 % | min 4 days per phase |
| FTMO 1-Step | 3 % of initial | 10 % trailing EOD | 10 % | best-day rule 50 % |
| FundedNext Stellar 2-Step | 5 % of initial | 10 % static | 8 % / 5 % | copying only between challenge accounts, $300k cap; cloud copiers banned |
| The5ers High Stakes | 5 % of max(day-start balance, equity) | 10 % static | 8 % / 5 % | |
| FundingPips 2-Step | 5 % of max(balance, equity) | 10 % static | 8 % / 5 % | |
| Alpha Capital Pro 8 | 4 % of day-start balance | 8 % static | 8 % / 5 % | |
| E8 One | 4 % | 6 % trailing (closed), locks at initial | 9 % | unverified |
| Blue Guardian 2-Step | 4 % | 8 % static | 8 % / 4 % | |
| Topstep Combine 50/100/150k | none (optional) | $2k/$3k/$4.5k trailing EOD, locks at initial | $3k/$6k/$9k | 50 % consistency in the Combine; payouts need 5 winning days of $150+ *(vendor)* |
| Apex EOD 25–150k | $500–2,000, **pause** (not fail) | $1–4k trailing EOD | $1.5–9k | funded consistency 30–50 % (sources disagree; Apex 4.0) |
| Apex Intraday 25–150k | none | $1–4k trailing **intraday** | $1.5–9k | the harshest mode |

Drawdown semantics: the MIT-licensed `kburrus64-max/prop-firm-rules` dataset,
verified against firm pages on 2026-10-04. Targets, minimum days and fees are
the commonly published values and are flagged `verified.targets = false`.
**Firms change rules often. Confirm on the firm's site before relying on any
number.**

## 5. Reference repos studied (github.com/topics/prop-firm, /funded-account)

| Repo | Licence | What was taken from it |
|---|---|---|
| LuxAlgo/prop-firm-sim | MIT | Rule-semantics model (4 max-loss modes, 4 daily-loss switches, consistency as a moving target), block bootstrap of R-multiples, "not simulated, never silent" assumption flags. Re-implemented in Python, no code copied. |
| kburrus64-max/prop-firm-rules | MIT | Sourced drawdown dataset and vocabulary, adapted into `firms.json`. |
| MT5-Automation-Labs/mt5-prop-firm-guard | MIT | Guard feature set: buffer before limits, max open risk, block on no-stop, max trades per day, consistency monitor, flatten on target. |
| Makeph/prop-ev | MIT | EV after fees framing; "most challenges are −EV by construction". |
| Viprasol-Tech/claude-prop-firm-skills | MIT | Restricted-practices checklist, challenge planner idea. |
| Do-T224/propcopy | MIT | Multi-account copy architecture (one master signal → per-account sizing, symbol mapping). |

Skipped: several high-star repos under the same topics are HTML-only, with
keyword-stuffed names ("…2026 FTMO Risk Manager", "automated deployment
pipeline…"). Some links also don't resolve. That pattern is common in
GitHub-hosted malware lures, so none were used. Don't run downloads from them.

The X/Twitter search link could not be fetched: x.com is outside this
environment's network allowlist.

## Sources

- [Prop Firm Challenge Pass Rate Statistics 2026, Fortunly](https://fortunly.com/statistics/prop-firm-challenge-pass-rate-statistics/)
- [Prop Firm Pass Rates: What Our Live Numbers Show, HyroTrader](https://www.hyrotrader.com/blog/prop-firm-pass-rates/)
- [Prop Trading Industry Statistics 2026, Track360](https://track360.io/blog/prop-trading-industry-statistics-2026)
- [Prop Firm Statistics 2026, The Prop Firm Guide](https://thepropfirmguide.com/prop-firm-statistics/)
- [Evaluation pass rates reality check, DamnPropFirms](https://damnpropfirms.com/trading-guides/prop-firm-evaluation-pass-rates-statistics-reality-check/)
- [How to pass a prop firm challenge 2026, Track360](https://www.track360.io/blog/how-to-pass-prop-firm-challenge-trader-tactics-operator-insights-2026)
- [The maths behind prop firm challenge failures, DEV](https://dev.to/preciousanusiem/the-maths-behind-prop-firm-challenge-failures-and-how-to-fix-it-with-code-4pon)
- [How much can you risk per trade before a daily-loss rule ends your challenge, MQL5](https://www.mql5.com/en/blogs/post/779669)
- [Why prop-firm accounts fail on one bad day, MQL5](https://www.mql5.com/en/blogs/post/779983)
- [How NOT to Prop Trade Futures, NinjaTrader](https://prop.ninjatrader.com/blogs/prop-firm-evaluation-mistakes/)
- [How to Manage Risk in Prop Trading, NinjaTrader](https://prop.ninjatrader.com/blogs/how-to-manage-risk-in-prop-trading/)
- [Why traders fail prop challenges, DamnPropFirms](https://damnpropfirms.com/trading-guides/why-traders-fail-prop-challenges-drawdown-mistakes/)
- [Prop firm challenge rules, BabyPips](https://www.babypips.com/prop-firms/challenge-rules)
- [Topstep vs Apex, Topstep](https://topstep.com/blog/topstep-vs-apex)
- [Apex Trader Funding Rules 2026, TradeTanto](https://tradetanto.com/learn/apex-trader-funding-rules-what-you-need-to-know)
- [Topstep Funded Account Rules 2026, For Traders](https://fortraders.com/blog/topstep-funded-account-rules)
- [FTMO trading objectives](https://ftmo.com/en/trading-objectives/) · [FundedNext daily loss](https://help.fundednext.com/en/articles/8019811-how-can-i-calculate-the-daily-loss-limit)
