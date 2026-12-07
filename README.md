# Sabha: a multi-agent LLM + algorithmic trading desk (paper money)

Group 7 project for **AI in Finance**. Sabha is a web app in which a team of AI agents analyses
NSE equities, commodities and forex on live prices, debates the evidence, and either gives the
user a signal or trades a **paper** account by itself. No real money is involved anywhere.

![AI desk](docs/screenshots/desk.png)

## What's in the app

| Page | What it does |
|---|---|
| **Trade** | Market list (equities, commodities, forex), live candlestick chart, paper order panel (market / limit / stop, leverage, take-profit and stop-loss), positions, orders, history and news. **Ask the desk** runs the agents on the market you're looking at. |
| **AI Desk** | Two tabs: **Hybrid** (LLM agents + algorithms) and **Algorithmic** (algorithms only). The agents sit around a table and talk in speech bubbles as they work. Agent status cards, the desk's paper balance and equity curve, the latest decision with its full debate transcript, and a `desk.py` view of every rule the desk follows. Start, Pause, Stop, Run now, Setup (markets, timeframe, risk, leverage, limits, debate settings) and Strategies. |
| **Strategies** | The three default strategies, plus your own. **New strategy** offers three ways in: describe it in words (the AI writes the rules), start from one of 6 ready templates, or write rules yourself. **Backtest** with Indian costs; **let the AI tune the settings** to fit your strategy to a market (train, validation, test); optional walk-forward. |
| **Results** | Hybrid desk vs algorithmic desk vs your manual trades, all on separate paper accounts. |

![Trade page](docs/screenshots/trade.png)

## The agents

| Agent | Role |
|---|---|
| **COS** (Chief of Strategy) | Portfolio manager. Runs the debate, checks when to stop it, blends every view into one call. |
| FUND | Fundamental analyst: P/E vs sector, ROE, growth, leverage; for commodities and FX a value signal (price vs its 3-year mean). |
| TECH | Technical analyst: trend, MACD, RSI, ADX, ATR. |
| NEWS | Sentiment analyst: timestamped Google News headlines, scored with a finance word list, point-in-time. |
| QUANT | Algorithmic engine: runs the selected strategies and averages their signals. |
| BULL / BEAR | Researchers who debate. |
| RISK | Sizes every trade and can veto it: risk per trade with a 2×ATR stop, 10% per instrument, 25% per sector, max open positions, daily loss limit, drawdown brake, NSE intraday cut-off. |
| EXEC | Fills orders in TWAP slices and reports slippage against the arrival price. |

### How the debate decides when to stop (from the *Agentic Debate Orchestration* lecture)

1. BULL and BEAR write **independent openings** (neither sees the other).
2. **Cross-examination**: each revises, naming what changed and why.
3. **Commutator check**: from the same state, branch A runs one more round and then synthesises
   (P then Q); branch B synthesises an interim consensus, shows it, then runs one more round
   (Q then P). **δ = |A − B|**. If δ ≤ threshold, the order no longer matters, so COS consolidates.
   Otherwise it expands (another round). At the round cap the answer is marked *unsettled* and sized down.
4. **Evidence share** (changes backed by a specific argument) splits the result into genuine convergence,
   premature consensus, genuine disagreement or conformity.
5. A neutral synthesis plus a **minority report** goes to COS, which blends:
   `score = θ · (0.6·debate + 0.4·analysts) + (1 − θ) · algorithms`, conviction scaled by (1 − δ).

## Default strategies (from the research)

| Strategy | Evidence |
|---|---|
| **Time-series momentum**: sign of past returns over 3 lookbacks, volatility-scaled | Moskowitz, Ooi & Pedersen (2012), *Journal of Financial Economics*; Hurst, Ooi & Pedersen (2017), *Journal of Portfolio Management*: positive across 67 markets and every decade since 1880 |
| **Short-term reversal (RSI-2)** with a 200-bar trend filter | Lehmann (1990), *QJE*; Lo & MacKinlay (1990), *Review of Financial Studies*; Connors & Alvarez (2009) |
| **Channel breakout (Donchian)**: 55-bar entry, 20-bar exit, 2×ATR stop | The managed-futures trend rule set; same trend family as Hurst et al. (2017) |

Position sizing in RISK follows volatility-managed portfolios (Moreira & Muir (2017), *Journal of Finance*).

![Strategy backtest](docs/screenshots/strategy-backtest.png)

## Run it

Needs Python 3.10 or newer.

```bash
git clone https://github.com/adityachitale1-web/Multiagent-LLM-Trading.git
cd Multiagent-LLM-Trading
pip install -r requirements.txt
python run.py
```

Open **http://localhost:8000**. Out of the box it uses live Yahoo Finance prices and the
**offline** agents (transparent rule-based reasoning, free, no key). If Yahoo can't be reached the
app switches to a clearly labelled demo feed.

### Turning on the LLM agents

Copy `.env.example` to `.env` and pick a provider:

* **Claude**: run `ant auth login` (or set `ANTHROPIC_API_KEY`) and set
  `AGENT_PROVIDER=anthropic` and/or `COS_PROVIDER=anthropic`. Default model `claude-opus-5-5`.
  Every answer is structured JSON. Server-side fallback is enabled, so if the model declines a
  request the API retries it on a fallback model.
* **Ollama** (free, local): install Ollama, run `ollama pull qwen2.5:7b-instruct`, then set
  `AGENT_PROVIDER=ollama`.
* The proposal's split: analysts on Ollama, COS on Claude (`AGENT_PROVIDER=ollama`, `COS_PROVIDER=anthropic`).

Cost note: one hybrid cycle makes roughly 10–15 model calls per market (3 analysts, the debate
rounds and both commutator branches, and COS). All answers are cached on disk
(`data/llm_cache.json`), so re-runs are free. Start with 1h bars and a few markets.

### Tests

```bash
DATA_SOURCE=demo python -m pytest -q
```

These cover look-ahead (every strategy is recomputed on data cut at random bars and must give the
same signal), rule-language safety, NSE costs, next-bar-open fills, an offline desk cycle and the
LLM code path with a stub model.

## Design notes and limits

* **Point-in-time**: decisions use closed bars only; orders fill at the next price; news is filtered
  to the decision time.
* **Costs**: STT (0.1% each side delivery; 0.025% on intraday sells), stamp duty, exchange and SEBI
  fees, GST, discount brokerage and 1–3 bps slippage. Commodities and FX use spread estimates.
* **Data**: Yahoo NSE quotes can be delayed; commodities are COMEX/NYMEX futures in USD (MCX is not on
  Yahoo); P&L is converted to INR at the live USD/INR rate.
* **Offline δ**: the rule-based researchers update linearly, which tends to give small δ values. The
  commutator matters most with real LLMs, where order effects are larger. Calibrate the threshold in
  Setup.
* **Paper only.** Real-money trading in India would need a SEBI-compliant broker API (algo ID, static
  IP, 2FA, exchange approval above 10 orders a second, rules in force since 1 April 2026).

## Project layout

```
backend/   FastAPI app: feed, news, fundamentals, indicators, rules, strategies, backtest, tuner,
           costs, risk, broker (paper), llm, agents, desk (orchestration), strategy_ai, main
frontend/  index.html + vanilla JS modules (trade, desk, strategies, results) and CSS
tests/     pytest suite
data/      created at run time: paper accounts, desks, strategies, LLM cache (git-ignored)
```

Charts use [TradingView Lightweight Charts™](https://www.tradingview.com/lightweight-charts/)
(Apache 2.0, vendored in `frontend/vendor`).
