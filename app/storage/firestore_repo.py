"""Native-mode Cloud Firestore LedgerRepository using named database scoping."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from google.cloud import firestore
from google.cloud.firestore_v1 import AsyncClient, AsyncTransaction, Query

from app.models.schemas import (
    AuditEvent,
    ConflictError,
    LeaseContract,
    NotFoundError,
    OdometerReading,
    PlannedTrip,
)

from .repository import ReadingBuilder, VoidBuilder


def _contract_to_doc(contract: LeaseContract) -> dict[str, Any]:
  """Serialize LeaseContract to Firestore-safe primitives."""
  data = contract.model_dump()
  data["start_date"] = contract.start_date.isoformat()
  data["end_date"] = contract.end_date.isoformat()
  data["created_at"] = contract.created_at.isoformat()
  return data


def _doc_to_contract(doc: dict[str, Any]) -> LeaseContract:
  """Deserialize Firestore contract document."""
  return LeaseContract.model_validate(
      {
          **doc,
          "start_date": date.fromisoformat(str(doc["start_date"])),
          "end_date": date.fromisoformat(str(doc["end_date"])),
          "created_at": datetime.fromisoformat(str(doc["created_at"])),
      }
  )


def _reading_to_doc(reading: OdometerReading) -> dict[str, Any]:
  """Serialize OdometerReading to Firestore-safe primitives."""
  data = reading.model_dump()
  data["reading_date"] = reading.reading_date.isoformat()
  data["created_at"] = reading.created_at.isoformat()
  return data


def _doc_to_reading(doc: dict[str, Any]) -> OdometerReading:
  """Deserialize Firestore reading document."""
  return OdometerReading.model_validate(
      {
          **doc,
          "reading_date": date.fromisoformat(str(doc["reading_date"])),
          "created_at": datetime.fromisoformat(str(doc["created_at"])),
      }
  )


def _trip_to_doc(trip: PlannedTrip) -> dict[str, Any]:
  """Serialize PlannedTrip to Firestore-safe primitives."""
  data = trip.model_dump()
  data["planned_date"] = trip.planned_date.isoformat()
  data["created_at"] = trip.created_at.isoformat()
  return data


def _doc_to_trip(doc: dict[str, Any]) -> PlannedTrip:
  """Deserialize Firestore trip document."""
  return PlannedTrip.model_validate(
      {
          **doc,
          "planned_date": date.fromisoformat(str(doc["planned_date"])),
          "created_at": datetime.fromisoformat(str(doc["created_at"])),
      }
  )


def _audit_to_doc(audit: AuditEvent, idempotency_key: str | None) -> dict[str, Any]:
  """Serialize AuditEvent to Firestore-safe primitives."""
  data = audit.model_dump()
  data["created_at"] = audit.created_at.isoformat()
  data["idempotency_key"] = idempotency_key
  return data


def _doc_to_audit(doc: dict[str, Any]) -> AuditEvent:
  """Deserialize Firestore audit document."""
  return AuditEvent.model_validate(
      {
          **doc,
          "created_at": datetime.fromisoformat(str(doc["created_at"])),
      }
  )


class FirestoreLedgerRepository:
  """Cloud Firestore implementation using named DB, subcollections, and transactions."""

  def __init__(
      self,
      *,
      project: str | None = None,
      database: str = "milewise",
      client: AsyncClient | None = None,
  ) -> None:
    self._project = project or None
    self._database = database
    self._client = client

  def _db(self) -> AsyncClient:
    """Return lazily constructed AsyncClient targeting the named database."""
    if self._client is None:
      self._client = firestore.AsyncClient(
          project=self._project,
          database=self._database,
      )
    return self._client

  def _contracts_col(self, user_id: str) -> Any:
    return self._db().collection("users").document(user_id).collection("contracts")

  def _contract_ref(self, user_id: str, contract_id: str) -> Any:
    return self._contracts_col(user_id).document(contract_id)

  def _readings_col(self, user_id: str, contract_id: str) -> Any:
    return self._contract_ref(user_id, contract_id).collection("readings")

  def _trips_col(self, user_id: str, contract_id: str) -> Any:
    return self._contract_ref(user_id, contract_id).collection("planned_trips")

  def _audit_col(self, user_id: str, contract_id: str) -> Any:
    return self._contract_ref(user_id, contract_id).collection("audit_log")

  async def init(self) -> None:
    """Ensure Firestore client is initialized."""
    self._db()

  async def create_contract(
      self,
      user_id: str,
      contract: LeaseContract,
      *,
      idempotency_key: str | None = None,
  ) -> tuple[LeaseContract, bool]:
    """Create a contract idempotently inside users/{user_id}/contracts."""
    col = self._contracts_col(user_id)
    if idempotency_key:
      existing_docs = [
          snap async for snap in col.where("idempotency_key", "==", idempotency_key).limit(1).stream()
      ]
      if existing_docs:
        return _doc_to_contract(existing_docs[0].to_dict() or {}), True

    await col.document(contract.contract_id).set(_contract_to_doc(contract))
    return contract, False

  async def get_contract(self, user_id: str, contract_id: str) -> LeaseContract | None:
    """Fetch contract document scoped to user_id."""
    snap = await self._contract_ref(user_id, contract_id).get()
    if not snap.exists:
      return None
    return _doc_to_contract(snap.to_dict() or {})

  async def list_contracts(self, user_id: str) -> list[LeaseContract]:
    """Return all contracts for user_id ordered newest first."""
    docs = [
        _doc_to_contract(snap.to_dict() or {})
        async for snap in self._contracts_col(user_id)
        .order_by("created_at", direction=Query.DESCENDING)
        .stream()
    ]
    return docs

  async def list_readings(
      self,
      user_id: str,
      contract_id: str,
      *,
      include_voided: bool = False,
  ) -> list[OdometerReading]:
    """List readings using composite-index-aligned status/date filters."""
    col = self._readings_col(user_id, contract_id)
    if include_voided:
      snaps = [
          _doc_to_reading(snap.to_dict() or {})
          async for snap in col.order_by("reading_date", direction=Query.DESCENDING).stream()
      ]
    else:
      snaps = [
          _doc_to_reading(snap.to_dict() or {})
          async for snap in col.where("status", "in", ["active", "anomalous"])
          .order_by("reading_date", direction=Query.DESCENDING)
          .stream()
      ]
    return snaps

  async def record_reading_atomic(
      self,
      user_id: str,
      contract_id: str,
      builder: ReadingBuilder,
      *,
      idempotency_key: str | None = None,
  ) -> tuple[OdometerReading, bool]:
    """Atomically inspect existing readings and write a new reading in a transaction."""
    tx = self._db().transaction()
    c_ref = self._contract_ref(user_id, contract_id)
    r_col = self._readings_col(user_id, contract_id)

    @firestore.async_transactional
    async def _run(transaction: AsyncTransaction) -> tuple[OdometerReading, bool]:
      if idempotency_key:
        dup_query = r_col.where("idempotency_key", "==", idempotency_key).limit(1)
        dup_snaps = [snap async for snap in dup_query.stream(transaction=transaction)]
        if dup_snaps:
          return _doc_to_reading(dup_snaps[0].to_dict() or {}), True

      c_snap = await c_ref.get(transaction=transaction)
      if not c_snap.exists:
        raise NotFoundError(f"Contract '{contract_id}' not found.")
      contract = _doc_to_contract(c_snap.to_dict() or {})

      active_query = r_col.where("status", "in", ["active", "anomalous"]).order_by(
          "reading_date", direction=Query.DESCENDING
      )
      active = [
          _doc_to_reading(snap.to_dict() or {})
          async for snap in active_query.stream(transaction=transaction)
      ]
      reading = builder(contract, active)
      transaction.set(r_col.document(reading.reading_id), _reading_to_doc(reading))
      return reading, False

    return await _run(tx)

  async def void_and_replace_atomic(
      self,
      user_id: str,
      contract_id: str,
      target_reading_id: str,
      builder: VoidBuilder,
      *,
      idempotency_key: str | None = None,
  ) -> tuple[OdometerReading, OdometerReading | None, AuditEvent, bool]:
    """Atomically void a reading, optionally insert replacement, and record audit event."""
    tx = self._db().transaction()
    c_ref = self._contract_ref(user_id, contract_id)
    r_col = self._readings_col(user_id, contract_id)
    a_col = self._audit_col(user_id, contract_id)

    @firestore.async_transactional
    async def _run(
        transaction: AsyncTransaction,
    ) -> tuple[OdometerReading, OdometerReading | None, AuditEvent, bool]:
      if idempotency_key:
        dup_a = [
            snap
            async for snap in a_col.where("idempotency_key", "==", idempotency_key)
            .limit(1)
            .stream(transaction=transaction)
        ]
        if dup_a:
          target_snap = await r_col.document(target_reading_id).get(transaction=transaction)
          voided_existing = _doc_to_reading(target_snap.to_dict() or {})
          rep_existing = None
          if voided_existing.superseded_by_reading_id:
            rep_snap = await r_col.document(
                voided_existing.superseded_by_reading_id
            ).get(transaction=transaction)
            if rep_snap.exists:
              rep_existing = _doc_to_reading(rep_snap.to_dict() or {})
          return voided_existing, rep_existing, _doc_to_audit(dup_a[0].to_dict() or {}), True

      c_snap = await c_ref.get(transaction=transaction)
      if not c_snap.exists:
        raise NotFoundError(f"Contract '{contract_id}' not found.")
      contract = _doc_to_contract(c_snap.to_dict() or {})

      target_ref = r_col.document(target_reading_id)
      target_snap = await target_ref.get(transaction=transaction)
      if not target_snap.exists:
        raise NotFoundError(f"Reading '{target_reading_id}' not found.")
      target = _doc_to_reading(target_snap.to_dict() or {})
      if target.status == "voided":
        raise ConflictError(f"Reading '{target_reading_id}' is already voided.")

      active_query = r_col.where("status", "in", ["active", "anomalous"]).order_by(
          "reading_date", direction=Query.DESCENDING
      )
      active = [
          _doc_to_reading(snap.to_dict() or {})
          async for snap in active_query.stream(transaction=transaction)
      ]

      voided, replacement, audit = builder(contract, active, target)
      transaction.update(
          target_ref,
          {
              "status": "voided",
              "voided_reason": voided.voided_reason,
              "superseded_by_reading_id": voided.superseded_by_reading_id,
          },
      )
      if replacement is not None:
        transaction.set(r_col.document(replacement.reading_id), _reading_to_doc(replacement))
      transaction.set(a_col.document(audit.event_id), _audit_to_doc(audit, idempotency_key))
      return voided, replacement, audit, False

    return await _run(tx)

  async def add_planned_trip(
      self,
      user_id: str,
      contract_id: str,
      trip: PlannedTrip,
      *,
      idempotency_key: str | None = None,
  ) -> tuple[PlannedTrip, bool]:
    """Persist a user-confirmed planned trip inside Firestore."""
    contract = await self.get_contract(user_id, contract_id)
    if contract is None:
      raise NotFoundError(f"Contract '{contract_id}' not found.")

    col = self._trips_col(user_id, contract_id)
    if idempotency_key:
      existing = [
          snap async for snap in col.where("idempotency_key", "==", idempotency_key).limit(1).stream()
      ]
      if existing:
        return _doc_to_trip(existing[0].to_dict() or {}), True

    await col.document(trip.trip_id).set(_trip_to_doc(trip))
    return trip, False

  async def list_planned_trips(
      self,
      user_id: str,
      contract_id: str,
      *,
      include_inactive: bool = False,
  ) -> list[PlannedTrip]:
    """List planned trips using composite-index-aligned status/planned_date query."""
    col = self._trips_col(user_id, contract_id)
    if include_inactive:
      return [
          _doc_to_trip(snap.to_dict() or {})
          async for snap in col.order_by("planned_date", direction=Query.ASCENDING).stream()
      ]
    return [
        _doc_to_trip(snap.to_dict() or {})
        async for snap in col.where("status", "==", "planned")
        .order_by("planned_date", direction=Query.ASCENDING)
        .stream()
    ]

  async def list_audit_events(
      self, user_id: str, contract_id: str
  ) -> list[AuditEvent]:
    """Return audit events ordered chronologically descending."""
    return [
        _doc_to_audit(snap.to_dict() or {})
        async for snap in self._audit_col(user_id, contract_id)
        .order_by("created_at", direction=Query.DESCENDING)
        .stream()
    ]
