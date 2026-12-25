# CronDayTrader

Automated **Alpaca paper-trading** strategies, with shared symbol configuration and a public GitHub Pages activity dashboard.

> **Paper trading only.** The ORB workflow uses Alpaca's paper-trading mode. This project is experimental software, not investment advice. Review the strategy and test it carefully before relying on automated execution.

## Strategies

- **ORB (Opening Range Breakout):** `strategies/ORB/bot.py`
- **VWAP mean reversion:** `strategies/VWAP/bot.py`
- **First Candle FVG:** `strategies/FirstCandleFVG/bot.py`
- **Shared symbols and risk settings:** `shared/symbols.yml`

The ORB bot builds its opening range from 9:30–9:45 a.m. New York time, then scans for setups. The VWAP strategy looks for a close back across session VWAP after price has deviated from it by the configured threshold. All three use the shared symbol list and risk limits. First Candle FVG marks the 9:30–9:35 a.m. New York opening candle, requires a one-minute fair value gap breakout, a retest, and an engulfing confirmation, then targets a fixed 3:1 reward-to-risk. It only evaluates entries until 11:30 a.m. New York time; setups do not carry into another session.

## Required GitHub Actions secrets

Add these secrets to the **`dev` GitHub Actions environment** under **Settings → Environments → dev**:

| Secret | Purpose |
| --- | --- |
| `ALPACA_KEY_ORB` | Alpaca paper-trading API key for ORB |
| `ALPACA_SECRET_ORB` | Alpaca paper-trading API secret for ORB |
| `ALPACA_KEY_VWAP` | Alpaca paper-trading API key for VWAP |
| `ALPACA_SECRET_VWAP` | Alpaca paper-trading API secret for VWAP |
| `ALPACA_KEY_FirstCandleFVG` | Alpaca paper-trading API key for First Candle FVG |
| `ALPACA_SECRET_FirstCandleFVG` | Alpaca paper-trading API secret for First Candle FVG |

The strategy and data-sync jobs select the `dev` environment and map these secrets to the environment variables expected by the bots and read-only account refresh. Add the following Supabase settings to the same **`dev` environment**: variables `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY`, plus secret `SUPABASE_SERVICE_ROLE_KEY`. The publishable key is intentionally public and is embedded in the Pages JavaScript; the service-role key is server-side only. The Pages workflow reads the two variables in a separate `dev`-environment job, then deploys through the `github-pages` environment.

**Google Drive is not used.** No Google Drive credentials or folder ID are required.

Never put API keys, secrets, account identifiers, or raw broker responses in source files, commits, or the public dashboard. The dashboard intentionally publishes numeric paper-account snapshots (cash, equity, buying power, portfolio value, daily P/L) for both strategies; these exact financial figures are public.

## Shared Python container

The ORB, VWAP, First Candle FVG, and read-only Alpaca-to-Supabase sync workflow use the shared image:

`ghcr.io/barakbd/crondaytrader:latest`

The image is defined by `container-image/Dockerfile` and contains **Python 3.12 and the pinned packages in `container-image/requirements.txt`**, including `supabase==2.34.1`. It does not contain application source code or credentials. Each workflow checks out the repository commit it is running and mounts that checkout into the container, so the code stays versioned with the workflow run.

The `.github/workflows/build-container-image.yml` workflow builds and publishes the image to GitHub Container Registry when files under `container-image/` or the image workflow change on `main`. It publishes both the `latest` tag and a commit-specific `sha-<commit>` tag. You can also start the image build manually from **Actions → build-container-image → Run workflow**.

Alpaca credentials remain in the `dev` GitHub Actions environment and are passed to containers at runtime; they are never included in the image.

## Manual strategy validation

The manual-only workflow `.github/workflows/manual-validate-strategies.yml` is available under **Actions → manual-validate-strategies → Run workflow**. It checks Python syntax, offline trade-reconciliation and flatten-exposure tests, and the shared symbols/risk configuration. It does not depend on generated CSV files or contact Alpaca. It is manual-only, uses no Alpaca secrets, and does not connect to a broker or submit orders.

## Running strategies

The scheduled workflow is `.github/workflows/cron-strategy-all.yml`. On weekdays it launches ORB, VWAP, and First Candle FVG concurrently at 15:00 UTC (10:00 a.m. New York during standard time; 11:00 a.m. during daylight time). Both calls use the shared `.github/workflows/manual-strategy.yml` implementation, which selects the correct Alpaca paper-account credentials based on the `strategy` input. Each bot writes decision events directly to Supabase during execution. The cron workflow performs one Alpaca-to-Supabase sync after both strategy jobs finish (even if one strategy job fails, unless the run is cancelled); generated reports are no longer committed to the repository.

For a single-strategy manual run, open **Actions → manual-strategy → Run workflow** and choose `ORB`, `VWAP`, or `FirstCandleFVG`. A direct manual run synchronizes Alpaca data to Supabase after the strategy completes; the dashboard reads the updated data directly. The cron workflow passes `refresh_dashboard: false` to each parallel strategy call so Alpaca data is synchronized only once after both finish.

A manual strategy run executes a paper-trading bot; it is not merely a dashboard refresh. Only run it when you intend to run the strategy.

## End-of-day position flattening

The scheduled workflow `.github/workflows/end-of-day-flatten.yml` checks for a live market close during the final 15 minutes of the session. Its UTC schedules cover **12:50 p.m. and 12:55 p.m.** (early-close sessions) and **3:50 p.m. and 3:55 p.m. New York time** (regular sessions), in daylight and standard time. The second invocation retries a rejected close or one canceled after a partial fill; an already-working close order is never duplicated. The Alpaca market clock determines whether a scheduled invocation is actually within 15 minutes of that day's close; other invocations are no-ops. A delayed run after the market close never submits a DAY order that could queue for the next session. The job runs separately with each strategy's paper-account credentials, cancels only that strategy's tagged entry orders and active bracket exit legs, then submits a market close for the remaining filled quantity attributable to that strategy. It logs cancellation requests, cancellations, and flatten intents/submissions to `strategy_events`, then refreshes the dashboard ledger.

**Important account-safety limitation:** Alpaca positions are netted by symbol; they are not separate lots tagged by `client_order_id`. The job therefore never calls an account-wide close. It closes only the quantity calculated from that strategy's tagged bracket fills, and fails closed (logging `flatten_skipped`) if the broker's net side/quantity does not safely cover that exposure or another order is still working in the symbol. If both strategies share an account and have opposing exposure in the same symbol, the job skips that symbol rather than guessing which strategy owns the net position. A submitted market close is not proof of a fill; verify the final order status and dashboard position after each run.


### Supabase data model

The `shared/` directory contains reusable strategy and reporting code. Runtime event and dashboard records are stored in Supabase rather than committed CSV files. The shared `supabase_store.py` uses the official Supabase Python SDK; the SDK is installed in the shared Docker image used by strategy, sync, and flatten workflows.

Strategy decisions are stored in Supabase table `strategy_events`; Alpaca-derived trade, position, and account records are stored separately in `dashboard_records`. The browser reads these records directly using the Supabase publishable key. Bots and synchronization jobs write using the server-side `SUPABASE_SERVICE_ROLE_KEY`; that key is never included in Pages or browser JavaScript. Run `supabase/schema.sql` once in the Supabase SQL Editor to create the tables and public read-only policies.

New bracket orders are tagged with an ORB, VWAP, or FCFVG client-order ID so fills remain attributable even if both API keys access the same paper account. The `manual-sync-alpaca-to-supabase.yml` workflow runs the reconciliation and account-snapshot scripts in the shared Docker image. The reconciler applies filled, strategy-tagged EOD market closes to matching open trade rows in FIFO entry order; unfilled close orders do not reduce reported exposure. It retrieves broker order history and latest market marks, then upserts trade, position, and account records into Supabase. Realized P/L is calculated from reported fills and is gross before fees. Unrealized P/L is marked per remaining strategy-tagged trade quantity using the latest IEX trade price; it is an estimate, not an account-statement value. Historical bracket orders created before this tagging change are not attributed to either strategy and will not appear in the new ledger. Unfilled orders are not counted as trades.

## TODO: Make ORB-versus-VWAP comparisons rigorous

- [ ] Define a common evaluation session and cutoff, and compare results over the same dates and market-data interval.
- [ ] Align the data source, bar interval, timestamp/time-zone handling, and treatment of incomplete candles for both strategies.
- [ ] Use equivalent starting capital, buying power, risk limits, and account conditions; document any unavoidable account or execution differences.
- [ ] Record comparable execution assumptions and include commissions and fees. (Slippage versus the bracket order's expected entry, stop, and target prices is now recorded and shown on the dashboard; end-of-day market closes have no expected price. Commissions and fees are not yet included.)
- [ ] Compare normalized metrics, not just raw dollar P/L. (The dashboard now shows drawdown, trade count, win rate, profit factor, average win/loss, and expectancy per strategy. Return on starting equity is not yet included.)
- [ ] Run the comparison over a sufficiently large sample of trading days and report results by day as well as in aggregate.
- [ ] Preserve the paired run's shared launch timestamp and record each strategy's actual first-data/first-signal timestamps so timing differences are visible.

Starting both strategies together makes their launch more comparable, but does not by itself control their signal windows, data inputs, fills, or risk exposure.

## GitHub Pages setup (one-time)

The workflow and dashboard files are committed, but the Pages deployment source must be enabled once in repository settings:

1. Open [CronDayTrader → Settings → Pages](https://github.com/barakbd/CronDayTrader/settings/pages).
2. Under **Build and deployment**, set **Source** to **GitHub Actions**.
3. Save the setting if GitHub presents a Save button.
4. Add `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY` as variables, and `SUPABASE_SERVICE_ROLE_KEY` as a secret, in the `dev` Actions environment. Run `supabase/schema.sql` in the Supabase SQL Editor. To synchronize Alpaca data without running either trading strategy, open **Actions → manual-sync-alpaca-to-supabase → Run workflow**. This workflow reconciles both strategy ledgers and snapshots both accounts into Supabase using the shared Docker image; it never submits orders and does not redeploy Pages because the dashboard reads Supabase directly. The `cron-strategy-all` workflow calls the same sync workflow once after both strategy jobs complete. The root-level `index.html` dashboard deploys automatically through `dashboard-pages-trigger.yml` and `manual-update-pages-dashboard.yml`; deployment stages only the dashboard HTML and generated browser configuration, not repository source files.

After the first successful deployment, the dashboard should be available at:

**https://barakbd.github.io/CronDayTrader/**

If the Pages URL does not load, check the latest **cron-strategy-all** run in the Actions tab for a failure message.

## Dashboard and report data

The dashboard reads directly from Supabase and displays the exact cash balance, equity, buying power, portfolio value, and daily P/L from each strategy's Alpaca paper account. These figures and strategy events are public because the dashboard and repository are public. Exact numeric paper-account balances are intentionally published at the user's direction. Both account snapshots refresh after each `cron-strategy-all` run, or on demand through the manual **manual-sync-alpaca-to-supabase** workflow; no strategy bot or order submission runs during sync. The dashboard also reports gross realized P/L from actual Alpaca entry/exit fills, unrealized P/L from open strategy-tagged trades, open-trade counts, and trade status. The ORB-versus-VWAP chart compares cumulative realized gross P/L by exit date. A head-to-head table reports, per strategy and for closed trades only, win rate, profit factor, average win and loss, expectancy per trade, best and worst trade, and max and current drawdown, with a drawdown-from-peak chart. Drawdown is measured on cumulative realized P/L by exit date starting from $0, so it ignores open-trade marks and intraday swings. An execution-quality table compares each fill with the price the bracket order asked for (entry limit, stop price, or take-profit limit) and counts exit reasons (take profit, stop loss, end-of-day flatten); positive slippage cost is worse than expected. These metrics are computed in the browser from the trade records the dashboard already loads, and the functions are tested offline with `node --test "tests/*.test.js"`. Strategy decision events are stored separately from broker-confirmed trade records; an `order_placed` event is not evidence of a fill. P/L is before fees and is not audited accounting.

## Dashboard layout preview

The following is a **conceptual text mockup**, not a screenshot of the live site. It illustrates the intended information hierarchy; the live dashboard may differ as it evolves.

```text
+--------------------------------------------------------------+
| CronDayTrader                         Paper-trading activity |
+------------------+------------------+------------------------+
| Recorded events  | Orders submitted | Skipped / no setup     |
|       0          |        0         |          0             |
+--------------------------------------------------------------+
| Activity by symbol                                             |
| QQQ   .............                                           |
| SPY   .........                                               |
| IWM   ....                                                     |
| DIA   ...                                                      |
+--------------------------------------------------------------+
| Recent events                                                  |
| Time (NY)    Strategy  Symbol  Event            Side   Qty    |
| --           ORB       --      Waiting for first run           |
+--------------------------------------------------------------+
| Strategy events and trade ledger (loaded from Supabase)       |
+--------------------------------------------------------------+
```

The zeroes and empty activity above are placeholders for illustration, not live trading results.

## Public repository and data warning

This repository is public, and a GitHub Pages site published from it is public too. Anyone may be able to view the dashboard and its publicly displayed Supabase data. Exact numeric paper-account balances are intentionally published at the user's direction. Do not publish credentials, account numbers, account identifiers, or raw/private broker responses.

## Project layout

```text
.github/workflows/build-container-image.yml  Build and publish Python runtime image
container-image/Dockerfile                     Python 3.12 runtime image definition
container-image/requirements.txt               Container Python dependencies
.github/workflows/cron-strategy-all.yml           Scheduled parallel ORB + VWAP workflow
.github/workflows/end-of-day-flatten.yml          Scheduled strategy-scoped EOD flattening
.github/workflows/manual-strategy.yml              Shared/manual single-strategy workflow
.github/workflows/manual-sync-alpaca-to-supabase.yml  Shared/manual read-only Alpaca-to-Supabase sync
.github/workflows/manual-update-pages-dashboard.yml  Shared GitHub Pages deployment
.github/workflows/manual-validate-strategies.yml Manual offline validation
strategies/ORB/bot.py                        ORB paper-trading strategy
strategies/VWAP/bot.py                       VWAP mean-reversion paper strategy
strategies/FirstCandleFVG/bot.py             First Candle FVG paper strategy
strategies/FirstCandleFVG/signals.py         Pure FVG/retest/engulfing signal logic
strategies/FirstCandleFVG/test_signals.py    Offline First Candle FVG signal tests
shared/symbols.yml                            Shared symbols and risk configuration
shared/alpaca_to_supabase.py                   Read-only broker fill/position reconciliation
shared/flatten_positions.py                   Strategy-scoped EOD order cancellation and flattening
shared/test_flatten_positions.py              EOD flatten exposure calculation tests
shared/publish_account_snapshot.py           Read-only public account balance snapshot
shared/test_alpaca_to_supabase.py              Reconciliation unit tests
index.html                                   Dashboard
Supabase `strategy_events` and `dashboard_records`  Runtime events, trades, positions, account snapshots
```
