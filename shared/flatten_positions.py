"""Safely cancel strategy-owned orders and flatten tagged paper-trade exposure."""
import argparse
import sys
import time
from pathlib import Path
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

NY = ZoneInfo("America/New_York")
ACTIVE = {"new", "partially_filled", "accepted", "pending_new", "accepted_for_bidding",
          "pending_cancel", "pending_replace", "pending_review", "held", "stopped",
          "suspended", "calculated"}
TERMINAL = {"filled", "canceled", "expired", "rejected", "done_for_day"}


def value(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def norm(raw):
    return str(raw or "").lower().split(".")[-1]


def dec(raw):
    try:
        return Decimal(str(raw)) if raw not in (None, "") else Decimal("0")
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")


def active(order):
    return norm(value(order, "status")) in ACTIVE


def parents(orders, strategy):
    prefix = strategy + "-"
    return [
        order for order in orders
        if not value(order, "parent_order_id")
        and str(value(order, "client_order_id", "") or "").startswith(prefix)
    ]


def compute_exposure(orders, strategy):
    """Remaining filled bracket quantity, net of bracket exits and prior EOD closes."""
    result = {}
    for order in parents(orders, strategy):
        if norm(value(order, "order_class")) != "bracket":
            continue
        symbol, side = str(value(order, "symbol", "") or ""), norm(value(order, "side"))
        if not symbol or side not in ("buy", "sell"):
            continue
        exits = sum(
            (dec(value(leg, "filled_qty")) for leg in (value(order, "legs", None) or [])
             if norm(value(leg, "side")) != side),
            Decimal("0"),
        )
        remaining = max(Decimal("0"), dec(value(order, "filled_qty")) - exits)
        if remaining:
            result.setdefault(symbol, {}).setdefault(side, Decimal("0"))
            result[symbol][side] += remaining

    for order in orders:
        client_id = str(value(order, "client_order_id", "") or "")
        if not client_id.startswith(f"EOD-{strategy}-"):
            continue
        symbol, close_side = str(value(order, "symbol", "") or ""), norm(value(order, "side"))
        entry_side = "buy" if close_side == "sell" else "sell" if close_side == "buy" else ""
        if symbol in result and entry_side:
            result[symbol][entry_side] = max(
                Decimal("0"), result[symbol].get(entry_side, Decimal("0"))
                - dec(value(order, "filled_qty")),
            )
    return {
        symbol: {side: qty for side, qty in sides.items() if qty > 0}
        for symbol, sides in result.items() if any(qty > 0 for qty in sides.values())
    }


def safe_close_quantity(sides, position_side, position_qty):
    if len(sides) != 1:
        return None
    entry_side, tagged_qty = next(iter(sides.items()))
    expected = "long" if entry_side == "buy" else "short"
    if norm(position_side) != expected or abs(dec(position_qty)) < tagged_qty:
        return None
    return tagged_qty


def log_event(strategy, symbol, event, side="", qty="", note=""):
    """Best-effort audit logging: a Supabase outage must not block risk reduction."""
    try:
        from shared.supabase_store import insert_strategy_event
        now = datetime.now(NY)
        insert_strategy_event({
            "strategy": strategy, "timestamp_ny": now.isoformat(timespec="seconds"),
            "date": now.strftime("%Y-%m-%d"), "symbol": symbol, "event": event,
            "side": side, "qty": str(qty) if qty != "" else None, "note": note,
        })
        return True
    except Exception as exc:
        print(
            f"WARNING: could not write {event} audit event for "
            f"{strategy}/{symbol or '-'} ({type(exc).__name__}); continuing risk-control path.",
            file=sys.stderr,
        )
        return False


def fetch_orders(trading):
    from alpaca.trading.enums import QueryOrderStatus
    from alpaca.trading.requests import GetOrdersRequest
    from shared.alpaca_to_supabase import fetch_orders_in_windows
    return fetch_orders_in_windows(
        trading, GetOrdersRequest, QueryOrderStatus,
        datetime(2020, 1, 1, tzinfo=timezone.utc), datetime.now(timezone.utc),
    )


def wait_terminal(trading, order_id, timeout=30):
    deadline = time.monotonic() + timeout
    while True:
        order = trading.get_order_by_id(order_id)
        if norm(value(order, "status")) in TERMINAL:
            return order
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Order {order_id} did not settle after cancellation")
        time.sleep(1)


def cancel_strategy_orders(trading, strategy):
    """Cancel strategy orders independently; return fresh orders and blocked symbols."""
    blocked_symbols = set()

    # Cancel parent entries first. A timeout for one symbol must not stop others.
    for parent in parents(fetch_orders(trading), strategy):
        if not active(parent):
            continue
        symbol = str(value(parent, "symbol", "") or "")
        order_id = str(value(parent, "id", "") or "")
        try:
            if not order_id:
                raise RuntimeError("Active strategy order has no broker ID")
            log_event(strategy, symbol, "order_cancel_requested",
                      norm(value(parent, "side")), value(parent, "qty", ""),
                      f"Cancel strategy entry {order_id}")
            try:
                trading.cancel_order_by_id(order_id)
            except Exception:
                pass
            final_parent = wait_terminal(trading, order_id)
            parent_status = norm(value(final_parent, "status"))
            log_event(strategy, symbol,
                      "order_cancelled" if parent_status == "canceled" else "order_cancel_race_resolved",
                      norm(value(final_parent, "side")), value(final_parent, "qty", ""),
                      f"Entry order {order_id} ended as {parent_status}")
        except Exception as exc:
            blocked_symbols.add(symbol)
            print(f"{strategy} {symbol}: entry cancellation unresolved ({type(exc).__name__}); skipping this symbol.")

    # Filled parents may still have live take-profit/stop-loss legs.
    for parent in parents(fetch_orders(trading), strategy):
        symbol = str(value(parent, "symbol", "") or "")
        for leg in value(parent, "legs", None) or []:
            if not active(leg):
                continue
            order_id = str(value(leg, "id", "") or "")
            try:
                if not order_id:
                    raise RuntimeError("Active strategy bracket leg has no broker ID")
                log_event(strategy, symbol, "order_cancel_requested",
                          norm(value(leg, "side")), value(leg, "qty", ""),
                          f"Cancel bracket exit leg {order_id}")
                try:
                    trading.cancel_order_by_id(order_id)
                except Exception:
                    pass
                final = wait_terminal(trading, order_id)
                leg_status = norm(value(final, "status"))
                log_event(strategy, symbol,
                          "order_cancelled" if leg_status == "canceled" else "order_cancel_race_resolved",
                          norm(value(final, "side")), value(final, "qty", ""),
                          f"Bracket leg {order_id} ended as {leg_status}")
            except Exception as exc:
                blocked_symbols.add(symbol)
                print(f"{strategy} {symbol}: bracket-leg cancellation unresolved ({type(exc).__name__}); skipping this symbol.")

    orders = fetch_orders(trading)
    for parent in parents(orders, strategy):
        if active(parent) or any(active(leg) for leg in (value(parent, "legs", None) or [])):
            symbol = str(value(parent, "symbol", "") or "")
            blocked_symbols.add(symbol)
            print(f"{strategy} {symbol}: an order remains active after cancellation; skipping this symbol.")
    return orders, blocked_symbols


def next_close_attempt(prior_orders, close_prefix):
    """Return the next deterministic client-order attempt number for this session."""
    return len([
        order for order in prior_orders
        if str(value(order, "client_order_id", "") or "").startswith(close_prefix)
    ]) + 1


def unmanaged_order_exists(orders, symbol, strategy):
    own_prefixes = (strategy + "-", f"EOD-{strategy}-")
    for order in orders:
        if value(order, "parent_order_id"):
            continue  # Parent legs are inspected through the nested parent record.
        if value(order, "symbol", "") != symbol:
            continue
        client_id = str(value(order, "client_order_id", "") or "")
        if client_id.startswith(own_prefixes):
            continue
        if active(order) or any(active(leg) for leg in (value(order, "legs", None) or [])):
            return True
    return False


def run(strategy):
    import os
    from alpaca.trading.client import TradingClient
    from alpaca.trading.enums import OrderSide, TimeInForce
    from alpaca.trading.requests import MarketOrderRequest

    trading = TradingClient(os.environ["ALPACA_KEY"], os.environ["ALPACA_SECRET"], paper=True)
    now = datetime.now(NY)
    if now.weekday() >= 5:
        print(f"{strategy}: weekend; no flatten orders submitted.")
        return
    clock = trading.get_clock()
    if not clock.is_open:
        print(f"{strategy}: market is closed; no flatten orders submitted.")
        return
    next_close = value(clock, "next_close")
    if isinstance(next_close, str):
        next_close = datetime.fromisoformat(next_close.replace("Z", "+00:00"))
    if next_close.tzinfo is None:
        next_close = next_close.replace(tzinfo=timezone.utc)
    minutes_to_close = (next_close - datetime.now(timezone.utc)).total_seconds() / 60
    # Run during the final 35 minutes. Multiple scheduled attempts provide
    # resilience to delayed GitHub runners; post-close runs remain no-ops.
    if not 0 < minutes_to_close <= 35:
        print(f"{strategy}: {minutes_to_close:.1f} minutes to market close; outside flatten window.")
        return

    orders, blocked_symbols = cancel_strategy_orders(trading, strategy)
    exposure = compute_exposure(orders, strategy)
    positions = {str(value(p, "symbol", "")): p for p in trading.get_all_positions()}

    for symbol, sides in sorted(exposure.items()):
        if symbol in blocked_symbols:
            continue
        try:
            _flatten_symbol(trading, strategy, now, orders, positions, symbol, sides,
                            OrderSide, TimeInForce, MarketOrderRequest)
        except Exception as exc:
            print(f"{strategy} {symbol}: flatten attempt failed ({type(exc).__name__}); continuing with other symbols.")


def _flatten_symbol(trading, strategy, now, orders, positions, symbol, sides,
                OrderSide, TimeInForce, MarketOrderRequest):
    if len(sides) != 1:
        log_event(strategy, symbol, "flatten_skipped", qty=sum(sides.values()),
                  note="Conflicting long/short tagged exposure; Alpaca positions are netted by symbol")
        return
    entry_side, tagged_qty = next(iter(sides.items()))
    position = positions.get(symbol)
    if position is None:
        log_event(strategy, symbol, "flatten_skipped", entry_side, tagged_qty,
                  "Tagged open trade has no matching broker position")
        return
    close_qty = safe_close_quantity(sides, value(position, "side"), value(position, "qty"))
    if close_qty is None:
        log_event(strategy, symbol, "flatten_skipped", entry_side, tagged_qty,
                  "Net broker position side/quantity does not safely cover tagged strategy exposure")
        return
    if unmanaged_order_exists(orders, symbol, strategy):
        log_event(strategy, symbol, "flatten_skipped", entry_side, close_qty,
                  "Another non-strategy order is still working for this symbol")
        return

    close_prefix = f"EOD-{strategy}-{now.strftime('%Y%m%d')}-{symbol}-"
    all_prior_closes = [
        o for o in orders
        if str(value(o, "client_order_id", "") or "").startswith(f"EOD-{strategy}-")
        and value(o, "symbol", "") == symbol
    ]
    if any(active(o) for o in all_prior_closes):
        print(f"{strategy} {symbol}: an earlier end-of-day close order is still working")
        return
    prior = [o for o in all_prior_closes if str(value(o, "client_order_id", "") or "").startswith(close_prefix)]
    if any(active(o) for o in prior):
        print(f"{strategy} {symbol}: an end-of-day close order is already working")
        return
    attempt = next_close_attempt(prior, close_prefix)
    client_id = f"{close_prefix}{attempt}"
    request = MarketOrderRequest(
        symbol=symbol, qty=float(close_qty),
        side=OrderSide.SELL if entry_side == "buy" else OrderSide.BUY,
        time_in_force=TimeInForce.DAY, client_order_id=client_id,
    )
    log_event(strategy, symbol, "flatten_order_intent", entry_side, close_qty,
              f"Submit tagged market close {client_id}")
    try:
        close_order = trading.submit_order(request)
    except Exception as submit_error:
        # Reuse the deterministic ID if the broker accepted the request but
        # the response was lost; do not blindly submit a second close.
        try:
            close_order = trading.get_order_by_client_id(client_id)
        except Exception as lookup_error:
            log_event(
                strategy, symbol, "flatten_order_error", entry_side, close_qty,
                f"Submit failed ({type(submit_error).__name__}); order lookup failed "
                f"({type(lookup_error).__name__}) for client_order_id={client_id}",
            )
            raise RuntimeError(f"Could not confirm EOD close order {client_id}") from submit_error
    log_event(strategy, symbol, "flatten_order_submitted", entry_side, close_qty,
              f"Order {value(close_order, 'id', '')}; client_order_id={client_id}; "
              f"status={norm(value(close_order, 'status'))}")
    print(f"{strategy} {symbol}: submitted {close_qty} share close ({client_id})")


def main():
    parser = argparse.ArgumentParser(description="Strategy-scoped end-of-day paper-position flattening")
    parser.add_argument("--strategy", choices=("ORB", "VWAP", "FirstCandleFVG"), required=True)
    run(parser.parse_args().strategy)


if __name__ == "__main__":
    main()
