"""ADK eval wrapper exposing MileWise App and root_agent with deterministic seed state."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path

from app.agent import build_milewise_app
from app.config import Settings
from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository

_EVAL_DIR = Path(tempfile.mkdtemp(prefix="milewise_adk_eval_"))
_EVAL_DB_PATH = _EVAL_DIR / "eval_ledger.db"
_EVAL_SESS_URL = f"sqlite+aiosqlite:///{_EVAL_DIR / 'eval_sessions.db'}"

EVAL_USER_ID = "eval_driver"
EVAL_CONTRACT_ID = "c_eval_civic_2026"


def reset_data() -> None:
  """Reset and re-seed deterministic worked-example contract and readings before each eval case."""
  _EVAL_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
  now_iso = datetime(2026, 12, 31, 12, 0, tzinfo=UTC).isoformat()
  with sqlite3.connect(_EVAL_DB_PATH, timeout=10.0) as conn:
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS contracts (
            contract_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            vehicle_name TEXT NOT NULL,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            duration_months INTEGER NOT NULL,
            total_miles_allowed INTEGER NOT NULL,
            excess_mile_rate_usd REAL NOT NULL,
            start_odometer INTEGER NOT NULL,
            residual_value_usd REAL NOT NULL,
            disposition_fee_usd REAL NOT NULL,
            purchase_option_fee_usd REAL NOT NULL,
            created_at TEXT NOT NULL,
            idempotency_key TEXT,
            UNIQUE(user_id, idempotency_key)
        );
        CREATE TABLE IF NOT EXISTS readings (
            reading_id TEXT PRIMARY KEY,
            contract_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            reading_miles INTEGER NOT NULL,
            reading_date TEXT NOT NULL,
            delta_miles INTEGER NOT NULL,
            days_since_last INTEGER NOT NULL,
            miles_per_day REAL NOT NULL,
            status TEXT NOT NULL,
            anomaly_flags_json TEXT NOT NULL,
            note TEXT NOT NULL,
            created_at TEXT NOT NULL,
            voided_reason TEXT,
            superseded_by_reading_id TEXT,
            idempotency_key TEXT,
            UNIQUE(user_id, idempotency_key)
        );
        CREATE TABLE IF NOT EXISTS planned_trips (
            trip_id TEXT PRIMARY KEY,
            contract_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            title TEXT NOT NULL,
            trip_miles INTEGER NOT NULL,
            planned_date TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            idempotency_key TEXT,
            UNIQUE(user_id, idempotency_key)
        );
        CREATE TABLE IF NOT EXISTS audit_log (
            event_id TEXT PRIMARY KEY,
            contract_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            action TEXT NOT NULL,
            target_id TEXT NOT NULL,
            reason TEXT NOT NULL,
            metadata_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            idempotency_key TEXT,
            UNIQUE(user_id, idempotency_key)
        );
        DELETE FROM audit_log;
        DELETE FROM planned_trips;
        DELETE FROM readings;
        DELETE FROM contracts;
        """
    )
    conn.execute(
        """
        INSERT INTO contracts (
            contract_id, user_id, vehicle_name, start_date, end_date,
            duration_months, total_miles_allowed, excess_mile_rate_usd,
            start_odometer, residual_value_usd, disposition_fee_usd,
            purchase_option_fee_usd, created_at, idempotency_key
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            EVAL_CONTRACT_ID,
            EVAL_USER_ID,
            "2026 Civic Touring",
            "2026-01-01",
            "2028-12-31",
            36,
            36_000,
            0.25,
            50,
            24_000.0,
            395.0,
            300.0,
            now_iso,
            None,
        ),
    )
    conn.execute(
        """
        INSERT INTO readings (
            reading_id, contract_id, user_id, reading_miles, reading_date,
            delta_miles, days_since_last, miles_per_day, status,
            anomaly_flags_json, note, created_at, voided_reason,
            superseded_by_reading_id, idempotency_key
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "r_eval_day365",
            EVAL_CONTRACT_ID,
            EVAL_USER_ID,
            14_050,
            "2027-01-01",
            14_000,
            365,
            38.36,
            "active",
            json.dumps([]),
            "Day 365 Year 1 milestone checkpoint",
            now_iso,
            None,
            None,
            None,
        ),
    )
    conn.execute(
        """
        INSERT INTO planned_trips (
            trip_id, contract_id, user_id, title, trip_miles,
            planned_date, status, created_at, idempotency_key
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "t_eval_planned",
            EVAL_CONTRACT_ID,
            EVAL_USER_ID,
            "Summer Coastal Loop",
            1_000,
            "2027-06-15",
            "planned",
            now_iso,
            None,
        ),
    )


reset_data()

_SETTINGS = Settings(
    _env_file=None,
    app_env="test",
    auth_mode="dev_local",
    sqlite_db_path=str(_EVAL_DB_PATH),
    session_db_url=_EVAL_SESS_URL,
)
_REPO = SqliteLedgerRepository(_EVAL_DB_PATH, persistent=False)
_SERVICE = LedgerService(
    _REPO,
    default_timezone=_SETTINGS.default_timezone,
    today_provider=lambda: date(2027, 1, 3),
)
app, _HANDLES = build_milewise_app(_SETTINGS, _SERVICE, default_user_id=EVAL_USER_ID)
root_agent = app.root_agent
