"""Read-only Alpaca reconciliation for strategy trade and position records in Supabase.

Orders are tagged with strategy-specific client_order_id prefixes. This keeps
the two strategies separate even if their API keys access the same paper account.
This module never submits, replaces, or cancels orders.
"""
import argparse
import hashlib
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from shared.supabase_store import upsert_dashboard_records, replace_dashboard_records

def value(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def number(raw, default=0.0):
    try:
        return float(raw) if raw not in (None, "") else default
    except (TypeError, ValueError):
        return default


def order_trade_row(strategy, order):
    # Nested order queries may include child legs as separate records; only
    # reconcile top-level bracket parents to avoid counting exits as entries.
    if value(order, "parent_order_id"):
        return None
    client_id = str(value(order, "client_order_id", "") or "")
    if not client_id.startswith(strategy + "-"):
        return None
    if str(value(order, "order_class", "")).lower().split(".")[-1] != "bracket":
        return None
    entry_qty = number(value(order, "filled_qty"))
    entry_price = number(value(order, "filled_avg_price"))
    if entry_qty <= 0 or entry_price <= 0:
        return None
    side = str(value(order, "side", "")).lower().split(".")[-1]
    if side not in ("buy", "sell"):
        return None

    # Slippage cost is "adverse" per share: positive means the fill was worse than the
    # price the bracket order asked for, negative means price improvement.
    expected_entry = number(value(order, "limit_price"))
    entry_slippage = None
    if expected_entry > 0:
        adverse = (entry_price - expected_entry) if side == "buy" else (expected_entry - entry_price)
        entry_slippage = adverse * entry_qty

    raw_exit_qty = 0.0
    exit_notional = 0.0
    exit_times = []
    exit_slippage = None
    exit_reasons = set()
    for leg in value(order, "legs", None) or []:
        filled = number(value(leg, "filled_qty"))
        avg = number(value(leg, "filled_avg_price"))
        leg_side = str(value(leg, "side", "")).lower().split(".")[-1]
        if filled > 0 and avg > 0 and leg_side != side:
            raw_exit_qty += filled
            exit_notional += filled * avg
            if value(leg, "filled_at"):
                exit_times.append(str(value(leg, "filled_at")))
            # A stop leg carries stop_price; the take-profit leg carries only limit_price.
            stop_price = number(value(leg, "stop_price"))
            leg_limit = number(value(leg, "limit_price"))
            expected_exit = stop_price if stop_price > 0 else leg_limit
            if expected_exit > 0:
                adverse = (expected_exit - avg) if side == "buy" else (avg - expected_exit)
                exit_slippage = (exit_slippage or 0.0) + adverse * filled
                exit_reasons.add("stop_loss" if stop_price > 0 else "take_profit")

    exit_qty = min(raw_exit_qty, entry_qty)
    open_qty = max(0.0, entry_qty - exit_qty)
    exit_avg = exit_notional / raw_exit_qty if raw_exit_qty else 0.0
    realized = ((exit_avg - entry_price) if side == "buy" else (entry_price - exit_avg)) * exit_qty
    status = "closed" if open_qty <= 0 else ("partially_closed" if exit_qty > 0 else "open")
    raw_id = str(value(order, "id", "") or client_id)
    trade_id = hashlib.sha256((strategy + raw_id).encode()).hexdigest()[:16]
    created = value(order, "filled_at") or value(order, "submitted_at") or ""
    return {
        "strategy": strategy, "trade_id": trade_id, "symbol": value(order, "symbol", ""),
        "side": side, "entry_time": str(created), "entry_price": f"{entry_price:.4f}",
        "entry_qty": f"{entry_qty:g}", "exit_qty": f"{exit_qty:g}", "open_qty": f"{open_qty:g}",
        "exit_time": max(exit_times) if exit_times else "",
        "exit_avg_price": f"{exit_avg:.4f}" if exit_qty else "", "status": status,
        "realized_pnl_gross": f"{realized:.2f}" if exit_qty else "0.00",
        # Execution quality. Blank means the broker did not report an expected price.
        "expected_entry_price": f"{expected_entry:.4f}" if expected_entry > 0 else "",
        "entry_slippage_usd": "" if entry_slippage is None else f"{entry_slippage:.2f}",
        "exit_slippage_usd": "" if exit_slippage is None else f"{exit_slippage:.2f}",
        "eod_exit_qty": "0",
        "exit_reason": "mixed" if len(exit_reasons) > 1 else next(iter(exit_reasons), ""),
    }


def finalize_exit_reason(row):
    """Combine the bracket-leg reason with any end-of-day flatten fill."""
    reason = row.get("exit_reason", "")
    if number(row.get("eod_exit_qty")) > 0 and reason != "eod_flatten":
        row["exit_reason"] = "mixed" if reason else "eod_flatten"


def apply_flatten_fills(strategy, rows, orders):
    """Apply tagged standalone EOD market-order fills to open bracket trades.

    Alpaca positions are netted by symbol, so the close order is allocated FIFO
    across this strategy's matching open trade rows. Only broker-reported fills
    are applied; submitted or still-open close orders do not reduce open_qty.
    """
    close_prefix = f"EOD-{strategy}-"
    close_orders = sorted(
        (
            order for order in orders
            if str(value(order, "client_order_id", "") or "").startswith(close_prefix)
            and not value(order, "parent_order_id")
            and number(value(order, "filled_qty")) > 0
            and number(value(order, "filled_avg_price")) > 0
        ),
        key=lambda order: str(value(order, "filled_at", "") or ""),
    )
    for order in close_orders:
        symbol = str(value(order, "symbol", "") or "")
        close_side = str(value(order, "side", "")).lower().split(".")[-1]
        entry_side = "buy" if close_side == "sell" else "sell" if close_side == "buy" else ""
        if not symbol or not entry_side:
            continue
        remaining_fill = number(value(order, "filled_qty"))
        fill_price = number(value(order, "filled_avg_price"))
        filled_at = str(value(order, "filled_at", "") or "")
        # FIFO keeps allocation deterministic when a strategy has multiple
        # still-open trades in the same symbol and direction.
        candidates = sorted(
            (
                row for row in rows
                if row["symbol"] == symbol and row["side"] == entry_side
                and (not filled_at or row["entry_time"] <= filled_at)
            ),
            key=lambda row: (row["entry_time"], row["trade_id"]),
        )
        for trade in candidates:
            open_qty = number(trade["open_qty"])
            if open_qty <= 0 or remaining_fill <= 0:
                continue
            allocated = min(open_qty, remaining_fill)
            old_exit_qty = number(trade["exit_qty"])
            old_exit_avg = number(trade["exit_avg_price"])
            new_exit_qty = old_exit_qty + allocated
            new_exit_notional = old_exit_qty * old_exit_avg + allocated * fill_price
            new_exit_avg = new_exit_notional / new_exit_qty
            entry_price = number(trade["entry_price"])
            entry_qty = number(trade["entry_qty"])
            new_open_qty = max(0.0, entry_qty - new_exit_qty)
            realized = (
                (new_exit_avg - entry_price) if entry_side == "buy"
                else (entry_price - new_exit_avg)
            ) * new_exit_qty
            trade["eod_exit_qty"] = f"{number(trade.get('eod_exit_qty')) + allocated:g}"
            trade["exit_qty"] = f"{new_exit_qty:g}"
            trade["open_qty"] = f"{new_open_qty:g}"
            trade["exit_avg_price"] = f"{new_exit_avg:.4f}"
            trade["realized_pnl_gross"] = f"{realized:.2f}"
            trade["status"] = (
                "closed" if new_open_qty <= 0
                else "partially_closed" if new_exit_qty > 0
                else "open"
            )
            if filled_at:
                trade["exit_time"] = max(trade["exit_time"], filled_at)
            remaining_fill -= allocated
    return rows


def build_trade_rows(strategy, orders):
    rows = [row for order in orders if (row := order_trade_row(strategy, order))]
    rows = apply_flatten_fills(strategy, rows, orders)
    for row in rows:
        finalize_exit_reason(row)
    return sorted(rows, key=lambda row: (row["entry_time"], row["symbol"], row["trade_id"]))


def build_position_rows(strategy, trades, latest_trades, as_of):
    rows = []
    for trade in trades:
        qty = number(trade["open_qty"])
        if qty <= 0:
            continue
        latest = latest_trades.get(trade["symbol"])
        price = number(value(latest, "price")) if latest else 0.0
        if price > 0:
            entry = number(trade["entry_price"])
            pnl = ((price - entry) if trade["side"] == "buy" else (entry - price)) * qty
            current_price, unrealized = f"{price:.4f}", f"{pnl:.2f}"
        else:
            current_price, unrealized = "", ""
        rows.append({
            "strategy": strategy, "trade_id": trade["trade_id"], "symbol": trade["symbol"],
            "side": trade["side"], "qty": f"{qty:g}", "avg_entry_price": trade["entry_price"],
            "current_price": current_price, "unrealized_pnl": unrealized, "as_of_utc": as_of,
        })
    return rows



def fetch_orders_in_windows(trading, request_type, status_type, start, end, max_per_page=500):
    """Fetch complete order history, splitting saturated time windows."""
    from datetime import timedelta
    found = {}
    pending = [(start, end)]
    while pending:
        window_start, window_end = pending.pop()
        request = request_type(status=status_type.ALL, limit=max_per_page, nested=True,
                               after=window_start, until=window_end)
        batch = trading.get_orders(request)
        for order in batch:
            order_id = str(value(order, "id", "") or value(order, "client_order_id", ""))
            if order_id:
                found[order_id] = order
        if len(batch) >= max_per_page:
            span = window_end - window_start
            if span <= timedelta(seconds=1):
                raise RuntimeError("500 Alpaca orders in a one-second window; cannot safely paginate further.")
            midpoint = window_start + span / 2
            pending.extend([(window_start, midpoint), (midpoint, window_end)])
    return list(found.values())


def reconcile(strategy):
    # Local imports keep pure ledger functions testable without credentials.
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.requests import StockLatestTradeRequest
    from alpaca.trading.client import TradingClient
    from alpaca.trading.enums import QueryOrderStatus
    from alpaca.trading.requests import GetOrdersRequest

    key, secret = os.environ["ALPACA_KEY"], os.environ["ALPACA_SECRET"]
    trading = TradingClient(key, secret, paper=True)
    market_data = StockHistoricalDataClient(key, secret)
    history_start = datetime(2020, 1, 1, tzinfo=timezone.utc)
    history_end = datetime.now(timezone.utc)
    orders = fetch_orders_in_windows(trading, GetOrdersRequest, QueryOrderStatus, history_start, history_end)
    trades = build_trade_rows(strategy, orders)
    symbols = sorted({r["symbol"] for r in trades if number(r["open_qty"]) > 0})
    latest = {}
    if symbols:
        try:
            latest = market_data.get_stock_latest_trade(
                StockLatestTradeRequest(symbol_or_symbols=symbols, feed="iex")
            )
        except Exception as exc:
            # Preserve realized-fill reporting even when a current market mark is unavailable.
            print(f"Latest IEX trade marks unavailable ({type(exc).__name__}); unrealized P/L will be blank.")
    as_of = datetime.now(timezone.utc).isoformat(timespec="seconds")
    positions = build_position_rows(strategy, trades, latest, as_of)
    upsert_dashboard_records("trades", strategy, trades, "trade_id")
    replace_dashboard_records("positions", strategy, positions, "trade_id")
    print(f"{strategy}: synchronized {len(trades)} trade rows and {len(positions)} open trade marks to Supabase")


def main():
    parser = argparse.ArgumentParser(description="Read-only paper-trade reconciliation")
    parser.add_argument("--strategy", choices=("ORB", "VWAP"), required=True)
    reconcile(parser.parse_args().strategy)


if __name__ == "__main__":
    main()
