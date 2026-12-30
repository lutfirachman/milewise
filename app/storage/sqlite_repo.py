"""Parameterized SQLite LedgerRepository for local development and hermetic CI."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path

import aiosqlite

from app.models.schemas import (
    AuditEvent,
    ConflictError,
    LeaseContract,
    NotFoundError,
    OdometerReading,
    PlannedTrip,
)

from .repository import ReadingBuilder, VoidBuilder


def _row_to_contract(row: aiosqlite.Row) -> LeaseContract:
  """Convert a SQLite row into LeaseContract."""
  return LeaseContract(
      contract_id=row["contract_id"],
      user_id=row["user_id"],
      vehicle_name=row["vehicle_name"],
      start_date=date.fromisoformat(row["start_date"]),
      end_date=date.fromisoformat(row["end_date"]),
      duration_months=row["duration_months"],
      total_miles_allowed=row["total_miles_allowed"],
      excess_mile_rate_usd=row["excess_mile_rate_usd"],
      start_odometer=row["start_odometer"],
      residual_value_usd=row["residual_value_usd"],
      disposition_fee_usd=row["disposition_fee_usd"],
      purchase_option_fee_usd=row["purchase_option_fee_usd"],
      created_at=datetime.fromisoformat(row["created_at"]),
      idempotency_key=row["idempotency_key"],
  )


def _row_to_reading(row: aiosqlite.Row) -> OdometerReading:
  """Convert a SQLite row into OdometerReading."""
  return OdometerReading(
      reading_id=row["reading_id"],
      contract_id=row["contract_id"],
      user_id=row["user_id"],
      reading_miles=row["reading_miles"],
      reading_date=date.fromisoformat(row["reading_date"]),
      delta_miles=row["delta_miles"],
      days_since_last=row["days_since_last"],
      miles_per_day=row["miles_per_day"],
      status=row["status"],
      anomaly_flags=json.loads(row["anomaly_flags_json"]),
      note=row["note"],
      created_at=datetime.fromisoformat(row["created_at"]),
      voided_reason=row["voided_reason"],
      superseded_by_reading_id=row["superseded_by_reading_id"],
      idempotency_key=row["idempotency_key"],
  )


def _row_to_trip(row: aiosqlite.Row) -> PlannedTrip:
  """Convert a SQLite row into PlannedTrip."""
  return PlannedTrip(
      trip_id=row["trip_id"],
      contract_id=row["contract_id"],
      user_id=row["user_id"],
      title=row["title"],
      trip_miles=row["trip_miles"],
      planned_date=date.fromisoformat(row["planned_date"]),
      status=row["status"],
      created_at=datetime.fromisoformat(row["created_at"]),
      idempotency_key=row["idempotency_key"],
  )


def _row_to_audit(row: aiosqlite.Row) -> AuditEvent:
  """Convert a SQLite row into AuditEvent."""
  return AuditEvent(
      event_id=row["event_id"],
      contract_id=row["contract_id"],
      user_id=row["user_id"],
      action=row["action"],
      target_id=row["target_id"],
      reason=row["reason"],
      metadata=json.loads(row["metadata_json"]),
      created_at=datetime.fromisoformat(row["created_at"]),
  )


class SqliteLedgerRepository:
  """SQLite implementation of LedgerRepository using parameterized queries."""

  def __init__(self, db_path: str | Path, *, persistent: bool = True) -> None:
    self._db_path = Path(db_path)
    self._persistent = persistent
    self._shared_conn: aiosqlite.Connection | None = None
    self._schema_ready = False
    self._tx_lock = asyncio.Lock()
    self._init_lock = asyncio.Lock()

  async def close(self) -> None:
    """Close persistent SQLite connection if open."""
    if self._shared_conn is not None:
      await self._shared_conn.close()
      self._shared_conn = None

  @asynccontextmanager
  async def _connect(self) -> AsyncGenerator[aiosqlite.Connection, None]:
    """Yield persistent or per-operation SQLite connection, auto-initializing schema."""
    if not self._schema_ready or (self._persistent and self._shared_conn is None):
      await self.init()
    if self._persistent:
      assert self._shared_conn is not None
      yield self._shared_conn
      return
    async with aiosqlite.connect(self._db_path, isolation_level=None) as conn:
      conn.row_factory = aiosqlite.Row
      await conn.execute("PRAGMA foreign_keys=ON;")
      yield conn

  async def init(self) -> None:
    """Create schema tables/indexes idempotently and retain shared connection when persistent."""
    async with self._init_lock:
      if self._schema_ready and (not self._persistent or self._shared_conn is not None):
        return
      self._db_path.parent.mkdir(parents=True, exist_ok=True)
      conn = await aiosqlite.connect(self._db_path, isolation_level=None)
      conn.row_factory = aiosqlite.Row
      await conn.execute("PRAGMA journal_mode=WAL;")
      await conn.execute("PRAGMA foreign_keys=ON;")
      await conn.executescript(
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
              UNIQUE(user_id, idempotency_key),
              FOREIGN KEY(contract_id) REFERENCES contracts(contract_id)
          );
          CREATE INDEX IF NOT EXISTS idx_readings_lookup
              ON readings(user_id, contract_id, status, reading_date DESC);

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
              UNIQUE(user_id, idempotency_key),
              FOREIGN KEY(contract_id) REFERENCES contracts(contract_id)
          );
          CREATE INDEX IF NOT EXISTS idx_trips_lookup
              ON planned_trips(user_id, contract_id, status, planned_date ASC);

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
          """
      )
      self._schema_ready = True
      if self._persistent:
        self._shared_conn = conn
      else:
        await conn.close()

  async def create_contract(
      self,
      user_id: str,
      contract: LeaseContract,
      *,
      idempotency_key: str | None = None,
  ) -> tuple[LeaseContract, bool]:
    """Insert a lease contract with user-scoped idempotency support."""
    async with self._tx_lock, self._connect() as conn:
      await conn.execute("BEGIN IMMEDIATE")
      try:
        if idempotency_key:
          cur = await conn.execute(
              "SELECT * FROM contracts WHERE user_id = ? AND idempotency_key = ?",
              (user_id, idempotency_key),
          )
          existing = await cur.fetchone()
          if existing is not None:
            await conn.execute("COMMIT")
            return _row_to_contract(existing), True

        await conn.execute(
            """
            INSERT INTO contracts (
                contract_id, user_id, vehicle_name, start_date, end_date,
                duration_months, total_miles_allowed, excess_mile_rate_usd,
                start_odometer, residual_value_usd, disposition_fee_usd,
                purchase_option_fee_usd, created_at, idempotency_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                contract.contract_id,
                user_id,
                contract.vehicle_name,
                contract.start_date.isoformat(),
                contract.end_date.isoformat(),
                contract.duration_months,
                contract.total_miles_allowed,
                contract.excess_mile_rate_usd,
                contract.start_odometer,
                contract.residual_value_usd,
                contract.disposition_fee_usd,
                contract.purchase_option_fee_usd,
                contract.created_at.isoformat(),
                idempotency_key,
            ),
        )
        await conn.execute("COMMIT")
        return contract, False
      except Exception:
        await conn.execute("ROLLBACK")
        raise

  async def get_contract(self, user_id: str, contract_id: str) -> LeaseContract | None:
    """Fetch contract only if owned by user_id."""
    async with self._tx_lock, self._connect() as conn:
      cur = await conn.execute(
          "SELECT * FROM contracts WHERE user_id = ? AND contract_id = ?",
          (user_id, contract_id),
      )
      row = await cur.fetchone()
      return _row_to_contract(row) if row is not None else None

  async def list_contracts(self, user_id: str) -> list[LeaseContract]:
    """List contracts owned by user_id sorted newest first."""
    async with self._tx_lock, self._connect() as conn:
      cur = await conn.execute(
          "SELECT * FROM contracts WHERE user_id = ? ORDER BY created_at DESC",
          (user_id,),
      )
      rows = await cur.fetchall()
      return [_row_to_contract(row) for row in rows]

  async def list_readings(
      self,
      user_id: str,
      contract_id: str,
      *,
      include_voided: bool = False,
  ) -> list[OdometerReading]:
    """List readings owned by user_id for contract_id."""
    async with self._tx_lock, self._connect() as conn:
      if include_voided:
        cur = await conn.execute(
            """
            SELECT * FROM readings
            WHERE user_id = ? AND contract_id = ?
            ORDER BY reading_date DESC, created_at DESC
            """,
            (user_id, contract_id),
        )
      else:
        cur = await conn.execute(
            """
            SELECT * FROM readings
            WHERE user_id = ? AND contract_id = ? AND status != 'voided'
            ORDER BY reading_date DESC, created_at DESC
            """,
            (user_id, contract_id),
        )
      rows = await cur.fetchall()
      return [_row_to_reading(row) for row in rows]

  async def _insert_reading(
      self, conn: aiosqlite.Connection, reading: OdometerReading
  ) -> None:
    """Insert a reading row inside an open SQLite transaction."""
    await conn.execute(
        """
        INSERT INTO readings (
            reading_id, contract_id, user_id, reading_miles, reading_date,
            delta_miles, days_since_last, miles_per_day, status,
            anomaly_flags_json, note, created_at, voided_reason,
            superseded_by_reading_id, idempotency_key
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            reading.reading_id,
            reading.contract_id,
            reading.user_id,
            reading.reading_miles,
            reading.reading_date.isoformat(),
            reading.delta_miles,
            reading.days_since_last,
            reading.miles_per_day,
            reading.status,
            json.dumps(reading.anomaly_flags),
            reading.note,
            reading.created_at.isoformat(),
            reading.voided_reason,
            reading.superseded_by_reading_id,
            reading.idempotency_key,
        ),
    )

  async def record_reading_atomic(
      self,
      user_id: str,
      contract_id: str,
      builder: ReadingBuilder,
      *,
      idempotency_key: str | None = None,
  ) -> tuple[OdometerReading, bool]:
    """Read current ledger, compute anomalies/delta, and insert in one transaction."""
    async with self._tx_lock, self._connect() as conn:
      await conn.execute("BEGIN IMMEDIATE")
      try:
        if idempotency_key:
          cur = await conn.execute(
              "SELECT * FROM readings WHERE user_id = ? AND idempotency_key = ?",
              (user_id, idempotency_key),
          )
          existing = await cur.fetchone()
          if existing is not None:
            await conn.execute("COMMIT")
            return _row_to_reading(existing), True

        c_cur = await conn.execute(
            "SELECT * FROM contracts WHERE user_id = ? AND contract_id = ?",
            (user_id, contract_id),
        )
        c_row = await c_cur.fetchone()
        if c_row is None:
          raise NotFoundError(f"Contract '{contract_id}' not found.")
        contract = _row_to_contract(c_row)

        r_cur = await conn.execute(
            """
            SELECT * FROM readings
            WHERE user_id = ? AND contract_id = ? AND status != 'voided'
            ORDER BY reading_date DESC, created_at DESC
            """,
            (user_id, contract_id),
        )
        active = [_row_to_reading(row) for row in await r_cur.fetchall()]
        reading = builder(contract, active)
        await self._insert_reading(conn, reading)
        await conn.execute("COMMIT")
        return reading, False
      except Exception:
        await conn.execute("ROLLBACK")
        raise

  async def void_and_replace_atomic(
      self,
      user_id: str,
      contract_id: str,
      target_reading_id: str,
      builder: VoidBuilder,
      *,
      idempotency_key: str | None = None,
  ) -> tuple[OdometerReading, OdometerReading | None, AuditEvent, bool]:
    """Atomically void a reading, insert optional replacement, and emit an audit row."""
    async with self._tx_lock, self._connect() as conn:
      await conn.execute("BEGIN IMMEDIATE")
      try:
        if idempotency_key:
          a_cur = await conn.execute(
              "SELECT * FROM audit_log WHERE user_id = ? AND idempotency_key = ?",
              (user_id, idempotency_key),
          )
          existing_audit = await a_cur.fetchone()
          if existing_audit is not None:
            t_cur = await conn.execute(
                "SELECT * FROM readings WHERE user_id = ? AND reading_id = ?",
                (user_id, target_reading_id),
            )
            t_row = await t_cur.fetchone()
            assert t_row is not None
            voided = _row_to_reading(t_row)
            replacement = None
            if voided.superseded_by_reading_id:
              rep_cur = await conn.execute(
                  "SELECT * FROM readings WHERE user_id = ? AND reading_id = ?",
                  (user_id, voided.superseded_by_reading_id),
              )
              rep_row = await rep_cur.fetchone()
              if rep_row is not None:
                replacement = _row_to_reading(rep_row)
            await conn.execute("COMMIT")
            return voided, replacement, _row_to_audit(existing_audit), True

        c_cur = await conn.execute(
            "SELECT * FROM contracts WHERE user_id = ? AND contract_id = ?",
            (user_id, contract_id),
        )
        c_row = await c_cur.fetchone()
        if c_row is None:
          raise NotFoundError(f"Contract '{contract_id}' not found.")
        contract = _row_to_contract(c_row)

        t_cur = await conn.execute(
            """
            SELECT * FROM readings
            WHERE user_id = ? AND contract_id = ? AND reading_id = ?
            """,
            (user_id, contract_id, target_reading_id),
        )
        t_row = await t_cur.fetchone()
        if t_row is None:
          raise NotFoundError(f"Reading '{target_reading_id}' not found.")
        target = _row_to_reading(t_row)
        if target.status == "voided":
          raise ConflictError(f"Reading '{target_reading_id}' is already voided.")

        r_cur = await conn.execute(
            """
            SELECT * FROM readings
            WHERE user_id = ? AND contract_id = ? AND status != 'voided'
            ORDER BY reading_date DESC, created_at DESC
            """,
            (user_id, contract_id),
        )
        active = [_row_to_reading(row) for row in await r_cur.fetchall()]

        voided, replacement, audit = builder(contract, active, target)
        await conn.execute(
            """
            UPDATE readings
            SET status = 'voided', voided_reason = ?, superseded_by_reading_id = ?
            WHERE user_id = ? AND reading_id = ?
            """,
            (
                voided.voided_reason,
                voided.superseded_by_reading_id,
                user_id,
                voided.reading_id,
            ),
        )
        if replacement is not None:
          await self._insert_reading(conn, replacement)

        await conn.execute(
            """
            INSERT INTO audit_log (
                event_id, contract_id, user_id, action, target_id,
                reason, metadata_json, created_at, idempotency_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                audit.event_id,
                contract_id,
                user_id,
                audit.action,
                audit.target_id,
                audit.reason,
                json.dumps(audit.metadata),
                audit.created_at.isoformat(),
                idempotency_key,
            ),
        )
        await conn.execute("COMMIT")
        return voided, replacement, audit, False
      except Exception:
        await conn.execute("ROLLBACK")
        raise

  async def add_planned_trip(
      self,
      user_id: str,
      contract_id: str,
      trip: PlannedTrip,
      *,
      idempotency_key: str | None = None,
  ) -> tuple[PlannedTrip, bool]:
    """Insert a user-confirmed planned trip inside a transaction."""
    async with self._tx_lock, self._connect() as conn:
      await conn.execute("BEGIN IMMEDIATE")
      try:
        if idempotency_key:
          cur = await conn.execute(
              "SELECT * FROM planned_trips WHERE user_id = ? AND idempotency_key = ?",
              (user_id, idempotency_key),
          )
          existing = await cur.fetchone()
          if existing is not None:
            await conn.execute("COMMIT")
            return _row_to_trip(existing), True

        c_cur = await conn.execute(
            "SELECT contract_id FROM contracts WHERE user_id = ? AND contract_id = ?",
            (user_id, contract_id),
        )
        if await c_cur.fetchone() is None:
          raise NotFoundError(f"Contract '{contract_id}' not found.")

        await conn.execute(
            """
            INSERT INTO planned_trips (
                trip_id, contract_id, user_id, title, trip_miles,
                planned_date, status, created_at, idempotency_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trip.trip_id,
                contract_id,
                user_id,
                trip.title,
                trip.trip_miles,
                trip.planned_date.isoformat(),
                trip.status,
                trip.created_at.isoformat(),
                idempotency_key,
            ),
        )
        await conn.execute("COMMIT")
        return trip, False
      except Exception:
        await conn.execute("ROLLBACK")
        raise

  async def list_planned_trips(
      self,
      user_id: str,
      contract_id: str,
      *,
      include_inactive: bool = False,
  ) -> list[PlannedTrip]:
    """List planned trips owned by user_id for contract_id."""
    async with self._tx_lock, self._connect() as conn:
      if include_inactive:
        cur = await conn.execute(
            """
            SELECT * FROM planned_trips
            WHERE user_id = ? AND contract_id = ?
            ORDER BY planned_date ASC
            """,
            (user_id, contract_id),
        )
      else:
        cur = await conn.execute(
            """
            SELECT * FROM planned_trips
            WHERE user_id = ? AND contract_id = ? AND status = 'planned'
            ORDER BY planned_date ASC
            """,
            (user_id, contract_id),
        )
      rows = await cur.fetchall()
      return [_row_to_trip(row) for row in rows]

  async def list_audit_events(
      self, user_id: str, contract_id: str
  ) -> list[AuditEvent]:
    """List audit events for contract_id owned by user_id."""
    async with self._tx_lock, self._connect() as conn:
      cur = await conn.execute(
          """
          SELECT * FROM audit_log
          WHERE user_id = ? AND contract_id = ?
          ORDER BY created_at DESC
          """,
          (user_id, contract_id),
      )
      rows = await cur.fetchall()
      return [_row_to_audit(row) for row in rows]
