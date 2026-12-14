# Deck fact check: Navtark Glass Box Trading Desk (v2)

Checked on 15 Dec 2026 against `main` after PR 16 (chart timeframes) and PR 17 (trained models), 169 tests passing.
The deck is `Navtark_Glass_Box_Trading_Desk_v2_AI_and_Data.pptx` in this folder: 21 visible slides, plus the
three original results, synthesis and roadmap slides kept as hidden slides.

## Corrected in the deck

| Slide | Said | Now says | Source in the code |
|---|---|---|---|
| 3 Experimental design | Hybrid desk diagram with garbled labels ("Agnos Analyst", "Debate Noderator", "Trading Decision (88.575, SK.86, 67)") | FUND, TECH, NEWS, QUANT feed BULL vs BEAR and the COS blend, then RISK + EXEC, then BUY/SELL/HOLD | `backend/graph.py` |
| 5 Data foundation | "Backtest utilizes the last 1,500 daily bars" | Demo feed 1,500 bars; live daily history up to 10 years | `feed.py` (demo 1,500), `kite.py` / `upstox.py` (3,650 days of daily bars) |
| 5 Data foundation | HDFCBANK listed twice | ICICIBANK, SBIN, ITC, LT | `markets.py` |
| 5 Data foundation | Fundamentals "latest quarter" | Ratios from `data/fundamentals.json`, otherwise a 3-year value z-score | `fundamentals.py` (brokers do not supply ratios) |
| 6 Strategy Lab | "3 research defaults or 6 templates" | 23 built-in strategies, each with a Best for label | `strategies.py` (3 defaults + 20 in `LIBRARY`) |
| 7 Architecture | Debate "max 10 rounds" | max 3 rounds (setting allows 1 to 5) | `desk.py` `max_rounds: 3` |
| 9 Agent roles | COS "Planned RL" | Claude (deep model) | `config.py` `ROUTE_DEEP_AGENTS = COS, MACRO` |
| 9 Agent roles | News "12hr half-life" | 12-hour decay (weight is exp(-age / 12 h); the half-life would be about 8.3 h) | `agents.py` |
| 11 Integrity | "76 automated tests pass" | 150+ (158 pass on main) | `pytest` |
| 11 Integrity | "no adding to losers" | no pyramiding (any add in the same direction is blocked) | `risk.py` |
| 12 Results | 6/15 beat buy-and-hold, 2.98 Sharpe, +150%, 0/9, 10/15, 3/15 | First test runs on both desks (interim report Table 6) | No run in the repository or project produces those numbers |
| 13, 14 | Built on the same unsourced numbers; 76 tests; correlation-aware sizing "planned" | Rebuilt: verified evidence only; oversight layer done | `correlation.py`, `audit.py`, `finmath.py` |

## True in the code, not yet shown on real data

- Live Kite and Upstox feeds: built, never run against a real account (needs a paid Kite Connect plan or an Upstox app and a daily login).
- Claude agents (Opus 5.5 for COS, Haiku 5.5 for analysts and debate): wired with routing, but every result in the deck comes from the offline rule agents.
- Google sign-in: built; needs the Google OAuth client and admin addresses to be set before it works.
- XGBoost, LSTM and RL blend (PR 17, on by default): on demo data, 43 to 56% out-of-sample accuracy, about the majority baseline. No edge shown.
- Slide 7's COS formula is the fixed blend, which applies when the trained models are switched off. With them on (the default), an RL agent sets the weights on QUANT, XGBoost, TECH and the LSTM; slide 11 shows that version.
- Economic calendar feed (Forex Factory) and Google News: the official dates are built in; the live feeds were not reachable from the test environment.

## Avoid saying

- That Navtark beats buy-and-hold, any Sharpe ratio, or any return figure. No real-data backtest has been run.
- That a CNN is used. It is not.
- That the commutator check "proves" consensus. It tests whether the order of argument still matters; offline debates all settle in one round.
- That the hosted app trades live or with real money. Paper money only; there is no order API.
