# Navtark: a multi-agent LLM + algorithmic trading desk (paper money)

Group 7 project for **AI in Finance**. **Navtark** (*nav*: nine, and new; *tark*: reasoned argument)
is a web app in which a team of AI agents analyses
NSE equities, MCX commodities and NSE currency futures on live Zerodha Kite (or Upstox) prices, debates the evidence, and either gives the
user a signal or trades a **paper** account by itself. No real money is involved anywhere.

![AI desk](docs/screenshots/desk.png)

## What's in the app

| Page | What it does |
|---|---|
| **Setup** | The start page. Explains each part of the dashboard, asks whether you are a **retail trader** or an **institutional player** (picked at sign-up once sign-in is on), and runs a 9-question **investment questionnaire** (goal, holding period, drawdown you can bear, markets, view of markets, experience, signals or autonomous, how many markets, your own strategy). It then recommends three strategies with the reasons, desk settings to match (timeframe, risk per trade, max open positions, daily loss limit, leverage, markets) and what to do with your own strategies; **Apply my plan** puts it on a desk. Retail traders get the Hybrid desk as a signal feed with simple, capped risk settings; institutional players also get the Algorithmic desk, portfolio risk limits, the decision graph and strategy tuning. Profiles are saved per user in `data/profiles.json` (`backend/profile.py`, `GET/PUT /api/profile`); the quiz and recommendations are in `frontend/js/setup.js`, the profile features in `frontend/js/profile.js`. |
| **Trade** | Market list (equities, commodities, forex), live candlestick chart, paper order panel (market / limit / stop, leverage, take-profit and stop-loss), positions, orders, history and news. **Ask the desk** runs the agents on the market you're looking at. |
| **AI Desk** | Two tabs: **Hybrid** (LLM agents + algorithms) and **Algorithmic** (algorithms only). The agents sit around a table and talk in speech bubbles as they work. Agent status cards, the desk's paper balance and equity curve, the latest decision with its full debate transcript, and a `desk.py` view of every rule the desk follows. Start, Pause, Stop, Run now, Setup (markets, timeframe, risk, leverage, limits, debate settings), Strategies and **Ask Claude**. |
| **Strategies** | 23 built-in strategies (trend, mean reversion, breakout, intraday), filterable by style, each with a **Best for** line, plus your own. Every strategy opens as one form: **name**, **type**, a stepper for each setting with its allowed range and a one-line explanation, **Trade** (Both, Long only, Short only), **Exits** (stop loss, take profit), **Safety** switches (skip wild markets, wait after a stop), the rules with the numbers filled in, and **Test on past data** (7, 30 or 90 days or all history, after Indian costs) with the result and chart next to it. **New strategy** starts from one of 6 ready types, from your own words, from rules you write, or from a chat with Claude. A test that makes no trades says why, for example which entry conditions never happen on the same bar. **Let the AI tune the settings** (train, validation, test) and walk-forward are still there for the full history. Save, or save and put it on a desk in one click. |
| **Results** | Hybrid desk vs algorithmic desk vs your manual trades, all on separate paper accounts. |

![Trade page](docs/screenshots/trade.png)

## Ask Claude: your strategy, traded by the desk

The **✦ Ask Claude** button (bottom right on every page, and on the AI Desk header) opens a chat.
Describe your strategy in your own words, for example *"Buy when the 9 EMA crosses above the 21 EMA
and RSI is above 50. Long only, 2 ATR stop, target 1:2. Test it on gold and add it to the algorithmic
desk."* Claude then:

1. writes the strategy in the app's rule language (the rule checker rejects anything invalid and
   Claude fixes it),
2. saves it, backtests it after Indian costs and tunes its settings (train, validation, one test),
3. puts it on the desk you choose, and tells you honestly how it tested.

From then on the agents trade with it. QUANT runs your rules on every closed bar, the BULL and BEAR
debate sees each strategy's reading, and COS says in its call how the decision relates to your
strategy (*"Your strategy: 'Gold breakout' says long."*). On the **Algorithmic** desk with only your
strategy selected, your rules alone decide; on the **Hybrid** desk COS blends them with the analysts
and the debate (weight θ in Setup). You can also ask why the desk made a call, or tell Claude to
change a desk's markets, timeframe, risk or strategies.

Claude can only do what the buttons on the page do: the chat's tools are the app's own API, called
from your browser, and the app has no real-order code. To connect it, sign in with `ant auth login`
or set `ANTHROPIC_API_KEY` in `.env`, then restart. Without Claude the chat falls back to the
built-in keyword reader, which recognises common building blocks (moving-average crosses, RSI,
breakouts, Bollinger, MACD, stochastic, ADX, VWAP, stops and targets).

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

### The desk is a LangGraph graph

One decision on one market is a run of a [LangGraph](https://docs.langchain.com/oss/python/langgraph/graph-api)
state graph (`backend/graph.py`). Each agent is a node and the desk's procedure is the edges:

```mermaid
graph TD
  frame["frame · COS frames the new bar"] --> quant["quant · QUANT runs the strategies"] & fund["fund · FUND"] & tech["tech · TECH"] & news["news · NEWS"]
  quant & fund & tech & news --> reports["reports · analysts speak in turn"]
  reports --> openings["openings · BULL and BEAR, independently"]
  openings --> debate_round["debate_round · cross-exam + commutator check"]
  debate_round -. "δ above threshold" .-> debate_round
  debate_round -. "δ small, or round cap" .-> synthesis["synthesis · minority report"]
  synthesis --> cos["cos · COS blends and calls"]
  cos --> risk["risk · RISK sizes or refuses"]
  risk -. approved .-> exec["exec · EXEC fills in TWAP slices"]
  risk -. "hold / no trade / veto" .-> record["record · decision saved"]
  exec --> record
```

* QUANT and the three analysts run **in parallel** and are joined before anyone speaks.
* The debate is a **loop** with a conditional edge: it repeats until the commutator check passes or the round cap is hit.
* RISK **routes**: only an approved order reaches EXEC.
* The Algorithmic desk is the same graph without the analysts and the debate (`frame → quant → reports → cos → risk → exec → record`).
* LangGraph saves a **checkpoint after every step**. **Decision graph** on the AI Desk page shows the
  route the latest decision took and the state at each step; `GET /api/desk/hybrid/graph` returns the same
  with the Mermaid source.

LangGraph only does the sequencing. The agents' reasoning (`agents.py`), the rules and backtester, RISK's
limits and the paper broker are plain Python, and the model calls go straight to Claude or Ollama
(`llm.py`), not through LangChain model wrappers.

## Traceability, guardrails and execution controls (Oversight page)

Everything below is on the **Oversight** tab and in `backend/` as named.

| What | How it works | Where |
|---|---|---|
| **Audit log** | Every prompt and model answer (with model, tokens, latency, cost), every verified-math call, every LangGraph node's state update, every guardrail check, every broker request and response, every human click and every settings change is appended to `data/audit/audit.jsonl`. Each line stores the hash of the line before it, so editing, deleting or reordering any past line is detected by **Verify**. One decision can be pulled out whole ("Trace one decision"). | `audit.py`, `GET /api/audit`, `/api/audit/verify`, `/api/audit/cycle/{id}` |
| **Deterministic math** | Position size, stop, target, margin, pip value and P&L come only from the functions in `finmath.py`, each logged with its inputs, output and a fingerprint of its code. The LLM schemas have no field for a size or a price level, and any such field a model sends anyway is dropped and logged. | `finmath.py`, `risk.py`, `POST /api/math/{name}` |
| **Co-pilot mode** | The desk decides as usual, but RISK's approved order becomes a trade card (side, size, stop, target, risk at the stop, each agent's vote, the evidence COS saw). Nothing reaches the paper broker until you press **Execute**, when the card is checked again against your guardrails and the live price. A newer card for the same market replaces a waiting one; cards expire after 30 minutes. In LangGraph this is the `copilot` node after `risk`. | `graph.py`, `desk.py`, `/api/desk/{name}/cards` |
| **Autonomous mode guardrails** | Before any new entry: allowed tickers/pairs, a session window in IST, max new trades per day, max daily loss, the economic calendar, and a correlated-exposure check. Exits are never blocked. RISK's own limits still apply. | `guardrails.py`, Desk settings `mode` and `guardrails` |
| **Economic calendar** | High-impact releases (FOMC, US CPI, NFP, RBI MPC, India CPI) from the official schedules, merged with an automatic weekly feed (`ECON_CALENDAR_URL`, Forex Factory export) when it is reachable. Around a release the desk pauses new entries in the affected markets (or trades with a wider stop and half size) and widens the stops it already holds there. | `econ_calendar.py`, `/api/calendar` |
| **Cross-asset correlation** | Rolling correlations of log returns for macro pairs (crude vs Reliance, crude vs the rupee, the rupee vs Nifty, gold vs the dollar, USDJPY vs gold and more), a matrix of the desk's markets, and a z-score that flags a broken relationship. RISK halves a trade that repeats an open bet. Bond yields are not sold by Kite or Upstox, so pairs against US 10Y are not available. | `correlation.py`, `/api/correlation/*` |
| **Knowledge base (RAG)** | A local vector index (TF-IDF, cosine similarity) of market playbooks and central bank history (`knowledge/*.md`), filings and notes you add in the app, and your own strategies' words. Before every COS decision the closest passages are retrieved, given to COS with ids to cite, saved with the decision and logged with their scores. | `knowledge.py`, `knowledge/`, `/api/knowledge` |
| **Agent votes vs consensus** | Each decision records every agent's vote (BUY/SELL/HOLD from its own score), the confidence-weighted consensus, COS's call, the agreement rate and who dissented, shown as a live feed. | `agents.votes`, `/api/desk/{name}/votes` |
| **Post-trade journal** | Every closed trade is reviewed when it closes: the thesis (score, conviction, planned entry/stop/target, votes) against the execution, R multiple, and mistake tags with their evidence (overtrading and revenge trades, news slippage, stop slippage, early exit, low conviction, trading against the consensus, no stop). Weekly reviews give win rate, P&L, profit factor, average R and what each mistake cost. | `journal.py`, `/api/journal`, `/api/journal/weekly` |
| **Latency and cost routing** | Analysts and the BULL/BEAR debate use a fast, low-cost model (`ROUTE_FAST_MODEL`, default `claude-haiku-5-5`); COS's final trade synthesis and macro synthesis use the reasoning model (`ANTHROPIC_MODEL`, default `claude-opus-5-5`). Set `ROUTE_DEEP_AGENTS` to change who gets the big model. Spend by route is in the audit log. | `llm.py`, `config.py`, `/api/routing` |

## Trained models: XGBoost in QUANT, an LSTM for TECH, reinforcement learning for COS

| Model | Agent | What it does | How it is used |
|---|---|---|---|
| XGBoost (gradient-boosted trees, `backend/ml/xgb_model.py`) | QUANT | P(next bar closes higher) from 19 indicator features on the last closed bar | Becomes one more strategy row in QUANT's average |
| LSTM (1 layer x 16 units, NumPy, `backend/ml/lstm.py`) | TECH | P(next bar closes higher) from the last 30 bars (return, range, body, RSI, volume) | 35% of TECH's score; given to the LLM as a forecast in LLM mode |
| Policy-gradient RL agent (REINFORCE, `backend/ml/rl.py`) | COS | Learns weights on QUANT rules, XGBoost, TECH rules and the LSTM | Replaces the fixed algo/LLM blend inside COS; RISK still sizes every trade |

- **No look-ahead.** Features use bars up to the decision bar only, the label is the next bar, and the data is split by time,
  never shuffled: the proposal's calendar split (train to 2021, validation 2022-23, test 2024 on) when the history covers it
  (Kite or Upstox daily bars go back about ten years), otherwise 60/20/20 in time order. XGBoost's tree count and the
  LSTM's epoch are chosen on validation; the test split is scored once. XGBoost is also re-scored walk-forward over the
  test period. The RL agent trains on the validation period, where the two models' forecasts are out of sample, and is
  compared on the test period with the fixed equal-weight blend.
- **Where they show.** QUANT's and TECH's speech bubbles quote the model forecasts, COS's call names its learned weights,
  and Oversight → Trained models shows a card per market and timeframe (data, splits, out-of-sample accuracy, AUC,
  return of trading the sign, top features, the RL weights) with switches per desk. Every model call is in the audit log
  (kind `model`), and so is every training run (`model_train`).
- **Training.** A market's models train the first time a desk with them switched on decides on it (2 to 4 seconds per
  market on demo data), are saved in `data/models/`, and retrain after 6 to 24 hours or when the data source changes.
  To train ahead of time: `python -m backend.ml.train` (or `--tf 1d --markets GOLD RELIANCE`).
- **Install.** `pip install xgboost` (in requirements.txt; about 50 MB on Windows). The LSTM and the RL agent need only NumPy.
- **Switch off.** Per desk in Oversight → Trained models, or `NAVTARK_MODELS=off` in `.env` for new desks; the desk then
  runs exactly as before (rule-based agents and COS's fixed blend).
- **Honest limits.** On the demo feed (a synthetic random walk) the models score near 50%, which is the right answer and
  shows only that the pipeline works. Whether they add anything on real prices is what the Kite/Upstox run measures.

## Default strategies (from the research)

| Strategy | Evidence |
|---|---|
| **Time-series momentum**: sign of past returns over 3 lookbacks, volatility-scaled | Moskowitz, Ooi & Pedersen (2012), *Journal of Financial Economics*; Hurst, Ooi & Pedersen (2017), *Journal of Portfolio Management*: positive across 67 markets and every decade since 1880 |
| **Short-term reversal (RSI-2)** with a 200-bar trend filter | Lehmann (1990), *QJE*; Lo & MacKinlay (1990), *Review of Financial Studies*; Connors & Alvarez (2009) |
| **Channel breakout (Donchian)**: 55-bar entry, 20-bar exit, 2×ATR stop | The managed-futures trend rule set; same trend family as Hurst et al. (2017) |

These three are on both desks by default. Twenty more built-ins sit next to them on the Strategies page,
written in the rule language so anyone can read their exact rules (`LIBRARY` in `backend/strategies.py`):

| Style | Built-ins |
|---|---|
| Trend | 200-day trend filter (Faber 2007), Golden cross 50/200 (Brock, Lakonishok & LeBaron 1992), EMA crossover 9/21, MACD trend (Chong & Ng 2008), ADX trend (Wilder 1978), Absolute momentum 12 months (Antonacci 2014), 52-week-high momentum (George & Hwang 2004), Trend pullback (Stochastic + ADX) |
| Mean reversion | Bollinger mean reversion, Z-score reversion (Poterba & Summers 1988), IBS reversal (Pagonidis 2014), Double 7s (Connors & Alvarez 2009), RSI 30/70 (Wilder 1978), VWAP reversion (intraday) |
| Breakout | Opening range breakout, ORB (Holmberg et al. 2013; Zarattini, Barbon & Aziz 2024), Previous-day high/low breakout (Crabel 1990), Keltner channel breakout, Bollinger breakout, NR7 breakout (Crabel 1990), Volume-confirmed breakout (Gervais, Kaniel & Mingelgrin 2001) |

Each strategy carries a `fit` label (style, holding period, risk, level, published evidence, markets, best timeframe)
that the Strategies page shows and the Setup quiz ranks by. Intraday ones stop opening trades at 2:30 PM IST, are flat
by 3:15 PM IST and never trade on daily bars. The rule language gained the session helpers they need:
`or_high(n)`, `or_low(n)`, `prev_day_high()`, `prev_day_low()`, `prev_day_close()`, `bar_of_day()` and `ist_time()`.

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

Open **http://localhost:8000**. Until you connect Kite or Upstox (below) the app runs on a clearly labelled
demo feed, with the **offline** agents (transparent rule-based reasoning, free, no key).

### Sign-in: admins and Google

Everyone signs in. On the sign-up page a new user picks **Retail trader** or **Institutional player**;
that choice is stored with the account (only an admin can change it later, on the Admin page).

- **Admins**: Aditya Chitale, Geetanjali Dwivedi and Karan Baid. They sign in with a username
  (`aditya`, `geetanjali`, `karan`) and a password, or with Google once their Google address is on the
  admin list. Only admins can switch the agents' models, reset paper accounts,
  reconfigure the AI desks (anyone signed in can start, pause, stop and run them), trade the desks' accounts, and open the **Admin** page
  (who has signed in, and their profile).
- **Everyone else** signs in with Google and gets the trader role: the Trade page with their paper
  account, strategies, backtests, results and Ask Claude.

Set it up on your computer (everything goes into `.env`, which git ignores; nothing secret is committed):

```
python set_up_login.py password aditya      # each admin's password; only a scrypt hash is saved
python set_up_login.py google               # the Google OAuth client ID and secret
python set_up_login.py admins a@gmail.com b@gmail.com c@gmail.com   # admins' Google addresses
```

The Google client is a "Web application" OAuth client from Google Cloud Console (APIs & Services >
Credentials). Its authorised redirect URIs: `http://127.0.0.1:8000/auth/google/callback` for this
computer and `https://<your-app>.streamlit.app/oauth2callback` for the hosted app.

On Streamlit Community Cloud, Google sign-in uses Streamlit's own `st.login`. Put this in the app's
Settings > Secrets, together with the lines `set_up_login.py` printed:

```toml
NAVTARK_ADMIN_PASSWORD_ADITYA = "scrypt$..."      # from set_up_login.py, one line per admin
NAVTARK_ADMIN_EMAILS = "a@gmail.com,b@gmail.com,c@gmail.com"

[auth]
redirect_uri = "https://<your-app>.streamlit.app/oauth2callback"
cookie_secret = "<any long random text>"

[auth.google]
client_id = "<client id>.apps.googleusercontent.com"
client_secret = "<client secret>"
server_metadata_url = "https://accounts.google.com/.well-known/openid-configuration"
```

Sign-in switches on by itself as soon as an admin password or a Google client is set
(`NAVTARK_AUTH=auto`). `NAVTARK_AUTH=off` runs the app without sign-in (everyone is an admin), as
before; the tests use that.

### Live prices from Zerodha Kite

The app uses only Kite Connect's *data* APIs (no order APIs), so it needs no static IP whitelist and
can never place a real order. Market data needs the paid **Connect** plan on the Kite developer
console (about ₹500 a month per app); the free Personal plan has no quotes, stream or candles.

1. Create an app at [developers.kite.trade](https://developers.kite.trade) and set its **redirect
   URL** to `http://127.0.0.1:8000/kite/callback` exactly.
2. The key and secret of the repository owner's Kite app are already in `.env.shared` (committed by
   the owner's choice, see the LangSmith section below for what that means), so there is nothing to
   enter. To use a different Kite app, run `python connect_kite.py`: it asks for that app's API key
   and API secret (typing is hidden) and saves them to your own `.env`, which wins over `.env.shared`.
3. Run `python run.py`, open **http://127.0.0.1:8000** (use this address, not `localhost`, so the
   login comes back to the same place) and click the **DEMO DATA · Connect Kite** chip at the top.
   Log in on Zerodha's page; you come back to the app and the chip turns to **LIVE · Kite**.

Kite logins expire at 6 AM every day, so click the chip once each morning. The day's token is stored
only in `data/kite_token.json` on your machine.

What comes from Kite: historical and intraday candles (5m, 15m, 1h, 1d), previous closes, and live
prices over Kite's WebSocket stream (with `websocket-client` installed, as in `requirements.txt`;
otherwise the app polls the quote API every couple of seconds). Instruments are found in Kite's daily
instrument list: NSE stocks and the NIFTY 50 and NIFTY Bank indices, the nearest MCX futures for
commodities and the nearest NSE currency futures for forex, rolled two days before expiry. Day bars
for commodity futures use Kite's continuous series. If a market has no live data (for example the
exchange is not enabled on your Zerodha account, or the app is on the free plan), that market stays
on demo data and the chip says how many are affected; hover it for the reason.

### Live / Demo switch

The **Live | Demo** control in the top bar switches the whole app (charts, quotes, AI desks,
backtests) between live broker prices and demo prices. Every signed-in user can switch it and connect the broker; the choice is kept
in `data/data_source.json` across restarts. Click the data chip next to it for the **Market data**
panel: which broker to use when live (Upstox by default, Kite, or whichever is logged in), the
Connect / Log out buttons, the redirect URL each broker must have, exchange hours, and any market
that fell back to demo prices with the reason.

Under the hood this sets `DATA_SOURCE`: `upstox` or `kite` uses that broker only, `auto` uses Kite
when you are logged in to it, otherwise Upstox, and `demo` uses the synthetic feed. A market the
broker cannot price (for example MCX not enabled on your account) shows demo prices, marked "Demo
data" on its chart. `DATA_SOURCE=demo` in the environment always wins (tests, offline work).

### Live prices from Upstox (free, the alternative)

The app uses only Upstox's *data* APIs (no order APIs), so it needs no static IP and can never place
a real order.

1. Open an Upstox account if you don't have one, then go to
   [Upstox developer apps](https://account.upstox.com/developer/apps) and create an app.
2. Set its **redirect URL** to `http://127.0.0.1:8000/api/upstox/callback` exactly.
3. Run `python connect_upstox.py` and paste the API key and secret when asked (typing is hidden;
   they go into `.env`, which git ignores). Or copy `.env.example` to `.env` and fill in
   `UPSTOX_API_KEY` and `UPSTOX_API_SECRET` yourself. Never paste the secret into chats or commits.
4. Run `python run.py`, open the app, press **Live** in the top bar, then **Connect Upstox** in the
   Market data panel. Log in on Upstox's page; you come back to the app and the chip shows
   **Upstox · streaming**.

Upstox tokens expire every night (about 03:30 IST), so log in once each day. The token is
stored only in `data/upstox_token.json` on your machine.

What comes from Upstox: historical and intraday candles (5m, 15m, 1h, 1d), and live prices over
Upstox's WebSocket stream (with `websocket-client` installed, as in `requirements.txt`; otherwise
the app polls the quote API every couple of seconds). Commodities are the nearest MCX futures
(gold, silver, crude oil, natural gas, copper) and forex is the nearest NSE currency futures
(USD/INR, EUR/INR, GBP/INR, JPY/INR, plus EUR/USD, GBP/USD and USD/JPY), rolled two days before
expiry. Paper market orders only fill while the real exchange is open; outside hours use limit or
stop orders.

Equity ratios for the fundamental analyst (P/E, ROE, growth, debt) are not part of Upstox's API.
Put them in `data/fundamentals.json` if you have them, e.g.
`{"RELIANCE": {"pe": 24.1, "roe": 0.09, "earnings_growth": 0.05, "debt_to_equity": 40}}`;
without it, FUND uses the price-based value signal.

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

### Run it on Streamlit, from GitHub

The same app also runs as a Streamlit app, so it can be hosted on
[Streamlit Community Cloud](https://share.streamlit.io) straight from this repository with nothing to
install. On your own computer the command is:

```bash
streamlit run streamlit_app.py
```

To host it:

1. Go to **share.streamlit.io** and sign in with the GitHub account that owns this repository. When
   GitHub asks, allow Streamlit to read your **private** repositories.
2. Click **Create app** and choose to deploy from GitHub. Repository
   `adityachitale1-web/Multiagent-LLM-Trading`, branch `main`, main file path **`streamlit_app.py`**.
   Pick an app URL you like, then **Deploy**. The first start takes a few minutes while it installs
   `requirements.txt`.
3. Keep the repository **private**. `.env.shared` in it holds the Kite and LangSmith keys, and the
   hosted app reads them from there, so there is nothing to type into Streamlit. An app deployed from
   a private repository is private too: only you, and people you invite by email under the app's
   **Share** button, can open it. Community Cloud allows one private app per account.
4. Optional: anything from `.env.example` can also be set under the app's **Settings > Secrets**, one
   `NAME = "value"` per line (for example `ANTHROPIC_API_KEY` with `COS_PROVIDER = "anthropic"` to
   put Claude behind the agents and the Ask Claude chat, since `ant auth login` is not available on
   a hosted app; Ollama is local-only and does not work there). Secrets win over `.env.shared`.

**Kite login on the hosted app.** Click the data chip as usual. Kite opens in a new tab, and after
you log in Kite sends that tab to the redirect URL registered for your Kite app. A Kite app has only
one redirect URL, so choose one of these:

- Leave it as `http://127.0.0.1:8000/kite/callback` (so `python run.py` on your computer keeps
  working). After a hosted login the tab ends on a page that does not load. Copy its whole address
  and paste it into the "Log in to Kite" box that is waiting in the hosted app, then click
  **Finish login**.
- Or change it in the Kite developer console to your Streamlit address (for example
  `https://your-app.streamlit.app/`). Then the hosted login completes by itself, and it is the local
  app that no longer gets the login back.

What is different on the hosted app: it is the same pages and the same Python backend, but the page
talks to the backend through Streamlit, so prices and speech bubbles arrive about once a second
instead of instantly. Community Cloud puts an app to sleep when nobody has used it for a while and
its disk does not survive a restart, so the desks pause while it sleeps and **paper accounts, saved
strategies and the day's Kite login start fresh** after a wake-up. For the paper-trading week, the
copy on your own computer (`python run.py`) is the one that keeps its history. Community Cloud runs
in the United States; if Kite refuses calls from there, the app says so on the data chip and stays
on demo data.

### The workflow on the LangChain site: LangSmith and LangGraph Studio

[LangSmith](https://smith.langchain.com) is LangChain's site for watching LangGraph apps. The desk
connects to it in two ways: traces of every decision, and LangGraph Studio.

**1. The key**

Nothing to set up: the repository carries a LangSmith key in `.env.shared`, committed on purpose by
the repository owner, so tracing and Studio work straight after download. Settings are read in this
order: the real environment, your own `.env` (git-ignored), then `.env.shared`.

* Anyone who can read this repository can use that key. **Before the repository is made public or
  shared more widely, delete the key in LangSmith (Settings > API Keys) and remove `.env.shared`.**
  The old key stays in git history, which is why deleting it in LangSmith is the step that matters.
* `.env.shared` also holds the API key and secret of the owner's Kite app. Those alone give no access
  (a Zerodha login with password and 2FA is still needed each day), but before sharing the repository
  more widely, regenerate the app's secret at developers.kite.trade as well.
* To switch tracing off on your machine, put `LANGSMITH_TRACING=false` in your `.env`.
* To send traces to your own LangSmith account instead, run `python connect_langsmith.py`. It asks
  for your key (typing is hidden), checks it with LangSmith, works out whether your account is in
  the US or EU region, and writes the lines to your `.env`, which wins over `.env.shared`.
* The tests and the preview build never read `.env.shared` and never send traces.

**2. Traces: every decision, step by step**

Start the app (`python run.py`) and press **Run now** on the AI Desk. In LangSmith open **Tracing**,
project `navtark`. Every decision is one trace named like `Hybrid desk · GOLD 1h`, with a step for
each node of the graph (frame, quant, fund, tech, news, reports, openings, debate_round, synthesis,
cos, risk, exec, record), what went into the step, what it wrote, and how long it took. When the
agents run on Claude or Ollama, each model call sits under the agent that made it, with its prompt
and answer. Traces are tagged with the desk, market and timeframe (`desk:hybrid`, `market:GOLD`,
`tf:1h`) so you can filter. **Decision graph** on the AI Desk shows whether tracing is on.

**3. LangGraph Studio: the graph drawn and run on the LangChain site**

```bash
pip install -U "langgraph-cli[inmem]"          # once; needs Python 3.11 or newer
langgraph dev --allow-blocking --no-reload
```

This serves the two desk graphs from your machine (`langgraph.json` lists them: `hybrid_desk` and
`algo_desk`) and opens Studio in your browser at
`https://smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2024`. Studio draws the workflow,
including the parallel analysts and the debate loop. Pick a graph, type an input such as
`{"market": "GOLD"}` (`tf` and `trigger` are optional) and press Submit to watch a decision move
through the nodes, with the state after every step. If port 2024 is busy the command prints the
address it used instead. Safari blocks pages from talking to localhost; use Chrome, or add `--tunnel`.

Studio runs are real desk cycles on paper money, but they keep their own paper accounts and settings
in `data/studio`, so they do not disturb the app if it is running at the same time. They use demo
prices unless `UPSTOX_ACCESS_TOKEN` is set in `.env`.

What leaves your machine: with tracing on, the market snapshot, the agents' views and the paper
orders of each cycle go to LangSmith (to the account that owns the key). If LangSmith cannot be reached
the desk keeps working and only the upload is skipped. The `langgraph` command sends anonymous usage
statistics to LangChain; set `LANGGRAPH_CLI_NO_ANALYTICS=1` to turn that off.

### Tests

```bash
DATA_SOURCE=demo python -m pytest -q
```

These cover look-ahead (every strategy is recomputed on data cut at random bars and must give the
same signal), rule-language safety, NSE costs, next-bar-open fills, an offline desk cycle, the
LLM code path with a stub model, the words reader on a real mean-reversion description, warnings for rules that can never be true together, the Trade switch and safety switches, tests on a recent period, saving without duplicates, the Ask Claude endpoint, a trader's own strategy reaching QUANT and
COS, several manual positions per market, the LangGraph graph (shape, parallel step, debate loop,
RISK routing, checkpoints), the Kite and Upstox data layers against stubbed responses, LangSmith tracing and the connect script against a local stand-in server, the Studio graphs, the Streamlit build (the bridge that carries the page's API calls, the events feed, a broker login coming back to the app's address or pasted in), and (with Node installed) that the preview's JavaScript
engine gives the same signals and backtests as the Python backend.

## Design notes and limits

* **Point-in-time**: decisions use closed bars only; orders fill at the next price; news is filtered
  to the decision time.
* **Costs**: STT (0.1% each side delivery; 0.025% on intraday sells), stamp duty, exchange and SEBI
  fees, GST, discount brokerage and 1–3 bps slippage. MCX futures add commodities transaction tax
  (0.01% on sells); NSE currency futures have no transaction tax.
* **Data**: every market is on an Indian exchange via Kite or Upstox and priced in rupees, except the three
  cross-currency pairs (P&L converted at the live USD/INR and JPY/INR futures). Futures history covers
  the current contract only, so backtests on commodities and currencies are shorter than on stocks.
  Exchange holidays are not modelled yet.
* **Offline δ**: the rule-based researchers update linearly, which tends to give small δ values. The
  commutator matters most with real LLMs, where order effects are larger. Calibrate the threshold in
  Setup.
* **Paper only.** Real-money trading in India would need a SEBI-compliant broker API (algo ID, static
  IP, 2FA, exchange approval above 10 orders a second, rules in force since 1 April 2026).

## Project layout

```
backend/   FastAPI app: feed, news, fundamentals, indicators, rules, strategies, backtest, tuner,
           costs, risk, broker (paper), llm, agents, graph (the decision cycle as a LangGraph
           state graph), desk (runs the graph per market, streams speech to the UI), strategy_ai, main
           chat (Ask Claude relay), kite and upstox (live data), tracing (LangSmith tracing), studio (graphs for
           LangGraph Studio, listed in langgraph.json), auth (sign-in, admins, roles, retail/institutional)
frontend/  index.html + vanilla JS modules (trade, desk, strategies, results, chat, auth) and CSS
set_up_login.py   admin passwords, the Google client and the admins' Google addresses, into .env
streamlit_app.py  the same app as a Streamlit app (for Streamlit Community Cloud); backend/streamlit_bridge.py
           and frontend/js/streamlit.js carry the page's API calls through Streamlit
preview/   the page that runs inside Claude with no server: build.py assembles it from the same
           frontend; demo.js answers the API in the browser from recorded demo data; engine.js and
           words.js are JavaScript copies of the rule language, backtester, tuner and keyword
           reader (verify.py checks them against the backend)
tests/     pytest suite
data/      created at run time: paper accounts, desks, strategies, LLM cache (git-ignored)
```

Charts use [TradingView Lightweight Charts™](https://www.tradingview.com/lightweight-charts/)
(Apache 2.0, vendored in `frontend/vendor`).
