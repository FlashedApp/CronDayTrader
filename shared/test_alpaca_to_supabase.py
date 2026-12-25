import unittest
from types import SimpleNamespace

from alpaca_to_supabase import order_trade_row, build_position_rows, build_trade_rows


def order(strategy, side, legs):
    return SimpleNamespace(
        order_class="bracket", client_order_id=f"{strategy}-SPY-20261129-150000",
        filled_qty="10", filled_avg_price="100", side=side, symbol="SPY",
        id="sample-order-id", filled_at="2026-11-29T15:00:00Z", legs=legs,
    )


def leg(side, qty, price, when="2026-11-29T16:00:00Z"):
    return SimpleNamespace(side=side, filled_qty=str(qty), filled_avg_price=str(price), filled_at=when)


class ReconcileTests(unittest.TestCase):
    def test_long_closed_trade_profit(self):
        row = order_trade_row("ORB", order("ORB", "buy", [leg("sell", 10, 102)]))
        self.assertEqual(row["status"], "closed")
        self.assertEqual(row["realized_pnl_gross"], "20.00")
        self.assertEqual(row["open_qty"], "0")

    def test_short_closed_trade_profit(self):
        row = order_trade_row("VWAP", order("VWAP", "sell", [leg("buy", 10, 98)]))
        self.assertEqual(row["realized_pnl_gross"], "20.00")

    def test_partial_exit(self):
        row = order_trade_row("ORB", order("ORB", "buy", [leg("sell", 4, 99)]))
        self.assertEqual(row["status"], "partially_closed")
        self.assertEqual(row["realized_pnl_gross"], "-4.00")
        self.assertEqual(row["open_qty"], "6")

    def test_other_strategy_order_is_excluded(self):
        self.assertIsNone(order_trade_row("ORB", order("VWAP", "buy", [leg("sell", 10, 102)])))

    def test_tagged_eod_fill_reduces_open_trade_and_updates_realized_pnl(self):
        parent = order("ORB", "buy", [leg("sell", 2, 99)])
        close = SimpleNamespace(
            client_order_id="EOD-ORB-20261203-SPY-1", parent_order_id=None,
            symbol="SPY", side="sell", filled_qty="3", filled_avg_price="101",
            filled_at="2026-12-03T20:00:00Z", order_class="simple",
        )
        row = build_trade_rows("ORB", [parent, close])[0]
        self.assertEqual(row["exit_qty"], "5")
        self.assertEqual(row["open_qty"], "5")
        self.assertEqual(row["exit_avg_price"], "100.2000")
        self.assertEqual(row["realized_pnl_gross"], "1.00")
        self.assertEqual(row["status"], "partially_closed")

    def test_tagged_eod_fill_can_close_trade_completely(self):
        parent = order("ORB", "buy", [leg("sell", 2, 99)])
        close = SimpleNamespace(
            client_order_id="EOD-ORB-20261203-SPY-1", parent_order_id=None,
            symbol="SPY", side="sell", filled_qty="8", filled_avg_price="101",
            filled_at="2026-12-03T20:00:00Z", order_class="simple",
        )
        row = build_trade_rows("ORB", [parent, close])[0]
        self.assertEqual(row["exit_qty"], "10")
        self.assertEqual(row["open_qty"], "0")
        self.assertEqual(row["status"], "closed")

    def test_other_strategy_eod_fill_does_not_change_trade(self):
        parent = order("ORB", "buy", [])
        close = SimpleNamespace(
            client_order_id="EOD-VWAP-20261203-SPY-1", parent_order_id=None,
            symbol="SPY", side="sell", filled_qty="10", filled_avg_price="101",
            filled_at="2026-12-03T20:00:00Z", order_class="simple",
        )
        row = build_trade_rows("ORB", [parent, close])[0]
        self.assertEqual(row["exit_qty"], "0")
        self.assertEqual(row["open_qty"], "10")

    def test_missing_expected_prices_leave_slippage_blank(self):
        row = order_trade_row("ORB", order("ORB", "buy", [leg("sell", 10, 102)]))
        self.assertEqual(row["expected_entry_price"], "")
        self.assertEqual(row["entry_slippage_usd"], "")
        self.assertEqual(row["exit_slippage_usd"], "")
        self.assertEqual(row["exit_reason"], "")

    def test_long_entry_price_improvement_is_negative_slippage(self):
        parent = order("ORB", "buy", [])
        parent.limit_price = "100.05"  # filled at 100.00 for 10 shares
        row = order_trade_row("ORB", parent)
        self.assertEqual(row["expected_entry_price"], "100.0500")
        self.assertEqual(row["entry_slippage_usd"], "-0.50")

    def test_short_entry_fill_below_limit_is_adverse_slippage(self):
        parent = order("VWAP", "sell", [])
        parent.limit_price = "100.10"  # sold at 100.00, 0.10 worse, 10 shares
        row = order_trade_row("VWAP", parent)
        self.assertEqual(row["entry_slippage_usd"], "1.00")

    def test_long_stop_loss_slippage_and_reason(self):
        stop = leg("sell", 10, 98.8)
        stop.stop_price = "99"
        row = order_trade_row("ORB", order("ORB", "buy", [stop]))
        self.assertEqual(row["exit_slippage_usd"], "2.00")
        self.assertEqual(row["exit_reason"], "stop_loss")

    def test_long_take_profit_improvement_and_reason(self):
        target = leg("sell", 10, 102.1)
        target.limit_price = "102"
        row = order_trade_row("ORB", order("ORB", "buy", [target]))
        self.assertEqual(row["exit_slippage_usd"], "-1.00")
        self.assertEqual(row["exit_reason"], "take_profit")

    def test_short_stop_loss_slippage(self):
        stop = leg("buy", 10, 101.5)
        stop.stop_price = "101"
        row = order_trade_row("VWAP", order("VWAP", "sell", [stop]))
        self.assertEqual(row["exit_slippage_usd"], "5.00")
        self.assertEqual(row["exit_reason"], "stop_loss")

    def test_eod_flatten_reason_and_quantity(self):
        parent = order("ORB", "buy", [])
        close = SimpleNamespace(
            client_order_id="EOD-ORB-20261203-SPY-1", parent_order_id=None,
            symbol="SPY", side="sell", filled_qty="10", filled_avg_price="101",
            filled_at="2026-12-03T20:00:00Z", order_class="simple",
        )
        row = build_trade_rows("ORB", [parent, close])[0]
        self.assertEqual(row["eod_exit_qty"], "10")
        self.assertEqual(row["exit_reason"], "eod_flatten")
        self.assertEqual(row["exit_slippage_usd"], "")

    def test_bracket_exit_plus_eod_flatten_is_mixed(self):
        stop = leg("sell", 2, 99)
        stop.stop_price = "99"
        parent = order("ORB", "buy", [stop])
        close = SimpleNamespace(
            client_order_id="EOD-ORB-20261203-SPY-1", parent_order_id=None,
            symbol="SPY", side="sell", filled_qty="8", filled_avg_price="101",
            filled_at="2026-12-03T20:00:00Z", order_class="simple",
        )
        row = build_trade_rows("ORB", [parent, close])[0]
        self.assertEqual(row["exit_reason"], "mixed")
        self.assertEqual(row["exit_slippage_usd"], "0.00")

    def test_unfilled_parent_is_ignored(self):
        parent = order("ORB", "buy", [])
        parent.filled_qty = "0"
        self.assertIsNone(order_trade_row("ORB", parent))

    def test_non_bracket_is_ignored(self):
        parent = order("ORB", "buy", [])
        parent.order_class = "simple"
        self.assertIsNone(order_trade_row("ORB", parent))

    def test_nested_child_order_is_ignored(self):
        child = order("ORB", "buy", [])
        child.parent_order_id = "parent-order"
        self.assertIsNone(order_trade_row("ORB", child))

    def test_open_trade_mark_to_market(self):
        trade = {"trade_id": "abc", "symbol": "SPY", "side": "buy", "open_qty": "5", "entry_price": "100"}
        rows = build_position_rows("ORB", [trade], {"SPY": {"price": 103}}, "now")
        self.assertEqual(rows[0]["unrealized_pnl"], "15.00")
        self.assertEqual(rows[0]["current_price"], "103.0000")


if __name__ == "__main__":
    unittest.main()
