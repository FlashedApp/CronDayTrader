"""First Candle FVG paper strategy.

Uses the 9:30-9:35 New York opening candle, a 1-minute FVG breakout,
a gap retest, and an engulfing confirmation. Risk/reward target is 3:1.
"""
import os
import sys
from datetime import datetime, time as clock_time
from zoneinfo import ZoneInfo

import yaml
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import OrderSide, TimeInForce, QueryOrderStatus
from alpaca.trading.requests import LimitOrderRequest, StopLossRequest, TakeProfitRequest, GetOrdersRequest

NY = ZoneInfo("America/New_York")
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
from shared.supabase_store import insert_strategy_event
from signals import find_first_candle_setup

with open(os.path.join(ROOT, "shared", "symbols.yml"), encoding="utf-8") as f:
    CFG = yaml.safe_load(f)
SYMBOLS = CFG["symbols"]
RISK_USD = float(CFG.get("risk_per_trade_usd", 100))
MAX_QTY = int(CFG.get("max_shares", 500))
REWARD_RISK = 3.0
TICK_SIZE = float(CFG.get("first_candle_tick_size", 0.01))
KEY, SECRET = os.environ["ALPACA_KEY"], os.environ["ALPACA_SECRET"]
trading = TradingClient(KEY, SECRET, paper=True)
data = StockHistoricalDataClient(KEY, SECRET)


def log(symbol, event, side="", qty="", entry="", stop="", target="", note=""):
    now = datetime.now(NY)
    row = dict(strategy="FirstCandleFVG", timestamp_ny=now.isoformat(timespec="seconds"),
               date=now.strftime("%Y-%m-%d"), symbol=symbol, event=event, side=side,
               qty=qty or None, entry=entry or None, stop=stop or None,
               target=target or None, note=note)
    try:
        insert_strategy_event(row)
    except Exception as exc:
        print(f"WARNING: event logging failed: {type(exc).__name__}: {exc}")


def minute_bars(symbol, start, end):
    request = StockBarsRequest(symbol_or_symbols=symbol, timeframe=TimeFrame.Minute,
                               start=start, end=end, feed="iex")
    frame = data.get_stock_bars(request).df
    if frame.empty:
        return frame
    if getattr(frame.index, "nlevels", 1) > 1:
        frame = frame.xs(symbol, level="symbol")
    frame.index = frame.index.tz_convert(NY)
    return frame.sort_index()


def main():
    now = datetime.now(NY)
    if now.weekday() >= 5 or not trading.get_clock().is_open:
        print("Market closed; exiting.")
        return
    session = now.replace(hour=9, minute=30, second=0, microsecond=0)
    opening_end = now.replace(hour=9, minute=35, second=0, microsecond=0)
    cutoff = now.replace(hour=11, minute=30, second=0, microsecond=0)
    if now < opening_end:
        print("First Candle FVG starts after the 9:30-9:35 New York opening candle.")
        return
    if now >= cutoff:
        print("First Candle FVG entry window ended at 11:30 New York time.")
        return

    orders = trading.get_orders(GetOrdersRequest(status=QueryOrderStatus.ALL, after=session))
    already = {o.symbol for o in orders if str(getattr(o, "client_order_id", "")).startswith("FirstCandleFVG-")}
    for symbol in SYMBOLS:
        if symbol in already:
            log(symbol, "skipped", note="First Candle FVG order already exists today")
            continue
        opening = minute_bars(symbol, session, opening_end)
        if len(opening) < 5:
            log(symbol, "skipped", note="Incomplete 9:30-9:35 opening candle data")
            continue
        opening_high, opening_low = float(opening.high.max()), float(opening.low.min())
        bars = minute_bars(symbol, opening_end, now)
        setup = find_first_candle_setup(bars, opening_high, opening_low, TICK_SIZE, REWARD_RISK)
        if not setup:
            continue
        side, entry, stop, target, note = setup
        risk = entry - stop if side == "buy" else stop - entry
        if risk <= 0:
            log(symbol, "skipped", side, note="Invalid stop distance")
            continue
        qty = min(MAX_QTY, int(RISK_USD / risk))
        if qty < 1:
            log(symbol, "skipped", side, qty, f"{entry:.2f}", f"{stop:.2f}", f"{target:.2f}",
                "Risk budget produces less than one share")
            continue
        request = LimitOrderRequest(
            symbol=symbol, qty=qty,
            side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
            time_in_force=TimeInForce.DAY, limit_price=round(entry, 2),
            client_order_id=f"FirstCandleFVG-{symbol}-{now.strftime('%Y%m%d-%H%M%S')}",
            order_class="bracket",
            take_profit=TakeProfitRequest(limit_price=round(target, 2)),
            stop_loss=StopLossRequest(stop_price=round(stop, 2)),
        )
        try:
            order = trading.submit_order(request)
            log(symbol, "order_placed", side, qty, f"{entry:.2f}", f"{stop:.2f}", f"{target:.2f}",
                f"{note}; broker order {getattr(order, 'id', '')}")
        except Exception as exc:
            log(symbol, "order_error", side, qty, f"{entry:.2f}", f"{stop:.2f}", f"{target:.2f}",
                f"{type(exc).__name__}: {exc}")
            print(f"{symbol}: order rejected/failed: {type(exc).__name__}: {exc}")
    print("First Candle FVG scan complete.")


if __name__ == "__main__":
    main()
