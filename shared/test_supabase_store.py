"""Offline tests for transient Supabase connection retry behavior."""
import unittest
from unittest.mock import Mock, patch

import httpx

from shared import supabase_store


class SupabaseConnectionRetryTests(unittest.TestCase):
    def test_retries_connection_error_and_returns_success(self):
        operation = Mock(side_effect=[httpx.ConnectError("DNS lookup failed"), "ok"])

        with patch.object(supabase_store.time, "sleep") as sleep:
            result = supabase_store._execute_with_connection_retry(operation, "test")

        self.assertEqual(result, "ok")
        self.assertEqual(operation.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_stops_after_three_connection_attempts(self):
        operation = Mock(side_effect=httpx.ConnectError("DNS lookup failed"))

        with patch.object(supabase_store.time, "sleep") as sleep:
            with self.assertRaises(httpx.ConnectError):
                supabase_store._execute_with_connection_retry(operation, "test")

        self.assertEqual(operation.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])

    def test_does_not_retry_non_connection_errors(self):
        operation = Mock(side_effect=ValueError("invalid payload"))

        with patch.object(supabase_store.time, "sleep") as sleep:
            with self.assertRaisesRegex(ValueError, "invalid payload"):
                supabase_store._execute_with_connection_retry(operation, "test")

        operation.assert_called_once()
        sleep.assert_not_called()

    def test_position_replacement_retries_connection_failure(self):
        response = Mock(data=[{"trade_id": "trade-1"}])
        builder = Mock()
        builder.execute.side_effect = [httpx.ConnectError("temporary DNS failure"), response]
        client = Mock()
        client.rpc.return_value = builder

        with patch.object(supabase_store, "get_client", return_value=client):
            with patch.object(supabase_store.time, "sleep"):
                count = supabase_store.replace_dashboard_records(
                    "positions", "ORB", [{"trade_id": "trade-1"}], "trade_id"
                )

        self.assertEqual(count, 1)
        self.assertEqual(builder.execute.call_count, 2)
        client.rpc.assert_called_with(
            "replace_strategy_positions",
            {"p_strategy": "ORB", "p_rows": [{"trade_id": "trade-1"}]},
        )


if __name__ == "__main__":
    unittest.main()
