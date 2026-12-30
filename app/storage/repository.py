"""Abstract persistence protocol implemented by SQLite and Firestore backends."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from app.models.schemas import (
    AuditEvent,
    LeaseContract,
    OdometerReading,
    PlannedTrip,
)

ReadingBuilder = Callable[[LeaseContract, list[OdometerReading]], OdometerReading]
VoidBuilder = Callable[
    [LeaseContract, list[OdometerReading], OdometerReading],
    tuple[OdometerReading, OdometerReading | None, AuditEvent],
]


class LedgerRepository(Protocol):
  """User-scoped storage protocol for lease contracts, readings, trips, and audits."""

  async def init(self) -> None:
    """Initialize backend tables or connections."""

  async def create_contract(
      self,
      user_id: str,
      contract: LeaseContract,
      *,
      idempotency_key: str | None = None,
  ) -> tuple[LeaseContract, bool]:
    """Persist a contract idempotently, returning (contract, already_existed)."""

  async def get_contract(self, user_id: str, contract_id: str) -> LeaseContract | None:
    """Fetch a single contract owned by user_id, or None if missing/unauthorized."""

  async def list_contracts(self, user_id: str) -> list[LeaseContract]:
    """Return all contracts owned by user_id."""

  async def list_readings(
      self,
      user_id: str,
      contract_id: str,
      *,
      include_voided: bool = False,
  ) -> list[OdometerReading]:
    """Return readings for contract_id ordered by reading_date DESC."""

  async def record_reading_atomic(
      self,
      user_id: str,
      contract_id: str,
      builder: ReadingBuilder,
      *,
      idempotency_key: str | None = None,
  ) -> tuple[OdometerReading, bool]:
    """Verify contract/readings and insert a reading atomically in one transaction."""

  async def void_and_replace_atomic(
      self,
      user_id: str,
      contract_id: str,
      target_reading_id: str,
      builder: VoidBuilder,
      *,
      idempotency_key: str | None = None,
  ) -> tuple[OdometerReading, OdometerReading | None, AuditEvent, bool]:
    """Atomically void target_reading_id, record optional replacement, and write audit_log."""

  async def add_planned_trip(
      self,
      user_id: str,
      contract_id: str,
      trip: PlannedTrip,
      *,
      idempotency_key: str | None = None,
  ) -> tuple[PlannedTrip, bool]:
    """Persist a user-confirmed planned trip idempotently."""

  async def list_planned_trips(
      self,
      user_id: str,
      contract_id: str,
      *,
      include_inactive: bool = False,
  ) -> list[PlannedTrip]:
    """Return planned trips ordered by planned_date ASC."""

  async def list_audit_events(
      self, user_id: str, contract_id: str
  ) -> list[AuditEvent]:
    """Return audit events ordered chronologically descending."""
