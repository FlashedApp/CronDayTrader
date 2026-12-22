"""Shared Supabase client and persistence helpers for strategy/dashboard jobs."""
import os
import time
from datetime import datetime, timezone

import httpx
from supabase import Client, create_client

_client: Client | None = None

# Retry only failures that happen while establishing a connection. Retrying a
# read/write after a response is lost could duplicate a non-idempotent insert.
_RETRYABLE_CONNECTION_ERRORS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
)
_MAX_CONNECT_ATTEMPTS = 3


def _settings() -> tuple[str, str]:
    url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if not url or not key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required")
    return url, key


def get_client() -> Client:
    """Create the privileged Supabase client once per process."""
    global _client
    if _client is None:
        url, key = _settings()
        _client = create_client(url, key)
    return _client


def _execute_with_connection_retry(operation, description: str):
    """Retry transient connection-establishment failures with short backoff."""
    for attempt in range(1, _MAX_CONNECT_ATTEMPTS + 1):
        try:
            return operation()
        except _RETRYABLE_CONNECTION_ERRORS as exc:
            if attempt == _MAX_CONNECT_ATTEMPTS:
                raise
            delay = 2 ** (attempt - 1)
            print(
                f"Supabase {description} connection failed "
                f"({type(exc).__name__}); retrying in {delay}s "
                f"({attempt}/{_MAX_CONNECT_ATTEMPTS - 1})."
            )
            time.sleep(delay)


def insert_strategy_event(row: dict) -> str:
    import uuid

    record = dict(row)
    record["event_id"] = str(uuid.uuid4())
    record.setdefault(
        "created_at", datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    _execute_with_connection_retry(
        lambda: get_client().table("strategy_events").insert(record).execute(),
        "strategy event insert",
    )
    return record["event_id"]


def upsert_dashboard_records(
    record_type: str, strategy: str, rows: list[dict], key_field: str
) -> int:
    records = []
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for row in rows:
        key = str(row.get(key_field, "") or "")
        if not key:
            raise ValueError(f"Missing {key_field} for {record_type} record")
        records.append(
            {
                "record_type": record_type,
                "strategy": strategy,
                "record_key": key,
                "payload": row,
                "updated_at": now,
            }
        )
    if records:
        _execute_with_connection_retry(
            lambda: get_client().table("dashboard_records").upsert(
                records, on_conflict="record_type,strategy,record_key"
            ).execute(),
            "dashboard upsert",
        )
    return len(records)


def replace_dashboard_records(
    record_type: str, strategy: str, rows: list[dict], key_field: str
) -> int:
    """Atomically replace positions through a privileged PostgreSQL RPC."""
    if record_type != "positions" or key_field != "trade_id":
        raise ValueError("Atomic replacement is currently supported for positions only")
    for row in rows:
        if not row.get(key_field):
            raise ValueError(f"Missing {key_field} for {record_type} record")
    result = _execute_with_connection_retry(
        lambda: get_client().rpc(
            "replace_strategy_positions",
            {"p_strategy": strategy, "p_rows": rows},
        ).execute(),
        "position replacement",
    )
    return int(result.data or 0)
