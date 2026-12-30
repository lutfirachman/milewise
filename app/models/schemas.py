"""Strict Pydantic v2 schemas and domain exceptions for MileWise."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class DomainError(Exception):
  """Base class for deterministic MileWise domain errors."""


class NotFoundError(DomainError):
  """Raised when a contract, reading, or trip does not exist for the caller."""


class ConflictError(DomainError):
  """Raised when state changed concurrently or violates an immutable constraint."""


class ValidationDomainError(DomainError):
  """Raised when domain arguments fail invariant validation."""


class PayloadTooLargeError(DomainError):
  """Raised when uploaded file size exceeds configured bounds."""


class InvalidPdfError(DomainError):
  """Raised when uploaded bytes fail PDF magic-byte, encryption, or page checks."""


class InvalidImageError(DomainError):
  """Raised when uploaded bytes fail camera/odometer image validation."""


class LeaseContractInput(BaseModel):
  """Validated input required to create a lease contract."""

  vehicle_name: str = Field(..., min_length=1, max_length=120)
  start_date: date
  end_date: date
  duration_months: int = Field(..., ge=1, le=84)
  total_miles_allowed: int = Field(..., gt=0, le=500_000)
  excess_mile_rate_usd: float = Field(..., ge=0.0, le=10.0)
  start_odometer: int = Field(default=0, ge=0, le=999_999)
  residual_value_usd: float = Field(default=0.0, ge=0.0, le=500_000.0)
  disposition_fee_usd: float = Field(default=0.0, ge=0.0, le=10_000.0)
  purchase_option_fee_usd: float = Field(default=0.0, ge=0.0, le=10_000.0)

  @model_validator(mode="after")
  def _check_dates(self) -> LeaseContractInput:
    """Ensure end_date strictly follows start_date and matches duration_months."""
    if self.end_date <= self.start_date:
      raise ValueError("end_date must be strictly after start_date.")
    approx_months = (self.end_date - self.start_date).days / 30.4375
    if abs(approx_months - self.duration_months) > 1.5:
      raise ValueError(
          f"duration_months ({self.duration_months}) conflicts with date span "
          f"(~{round(approx_months)} months between {self.start_date} and {self.end_date})."
      )
    return self


class LeaseContract(LeaseContractInput):
  """Stored lease contract owned by an authenticated user."""

  contract_id: str
  user_id: str
  created_at: datetime
  idempotency_key: str | None = None


class ExtractedLeaseTerms(BaseModel):
  """Structured lease fields parsed ephemerally from PDF or contract text."""

  vehicle_name: str | None = None
  start_date: date | None = None
  end_date: date | None = None
  duration_months: int | None = None
  total_miles_allowed: int | None = None
  excess_mile_rate_usd: float | None = None
  start_odometer: int | None = None
  residual_value_usd: float | None = None
  disposition_fee_usd: float | None = None
  purchase_option_fee_usd: float | None = None
  missing_fields: list[str] = Field(default_factory=list)
  injection_blocked: bool = False
  notes: str = ""


class SavedContractResult(BaseModel):
  """Summary returned after saving a lease contract."""

  contract_id: str
  annual_allowance: float
  daily_budget_miles: float
  already_existed: bool = False


class OdometerEntryInput(BaseModel):
  """Input schema for logging a new odometer checkpoint."""

  contract_id: str = Field(..., min_length=1)
  reading_miles: int = Field(..., ge=0, le=999_999)
  reading_date: date
  note: str = Field(default="", max_length=500)


class OdometerReading(BaseModel):
  """Stored odometer checkpoint record."""

  reading_id: str
  contract_id: str
  user_id: str
  reading_miles: int
  reading_date: date
  delta_miles: int
  days_since_last: int
  miles_per_day: float
  status: Literal["active", "anomalous", "voided"]
  anomaly_flags: list[str] = Field(default_factory=list)
  note: str = ""
  created_at: datetime
  voided_reason: str | None = None
  superseded_by_reading_id: str | None = None
  idempotency_key: str | None = None


class RecordedReadingResult(BaseModel):
  """Result returned after logging an odometer checkpoint."""

  reading_id: str
  delta_miles: int
  days_since_last: int
  miles_per_day: float
  anomaly_flags: list[str] = Field(default_factory=list)
  already_existed: bool = False


class VoidCorrectionInput(BaseModel):
  """Input schema for voiding and optionally replacing an odometer reading."""

  contract_id: str = Field(..., min_length=1)
  target_reading_id: str = Field(..., min_length=1)
  reason: str = Field(..., min_length=3, max_length=300)
  corrected_miles: int | None = Field(default=None, ge=0, le=999_999)
  corrected_date: date | None = None


class VoidCorrectionResult(BaseModel):
  """Audit result after voiding and optionally replacing a reading."""

  voided_reading_id: str
  replacement_reading_id: str | None = None
  audit_event_id: str
  already_existed: bool = False


class PlannedTripInput(BaseModel):
  """Input schema for adding a user-confirmed future road trip."""

  contract_id: str = Field(..., min_length=1)
  title: str = Field(..., min_length=1, max_length=120)
  trip_miles: int = Field(..., gt=0, le=50_000)
  planned_date: date


class PlannedTrip(PlannedTripInput):
  """Stored future planned trip row."""

  trip_id: str
  user_id: str
  status: Literal["planned", "cancelled", "completed"] = "planned"
  created_at: datetime
  idempotency_key: str | None = None


class PlannedTripResult(BaseModel):
  """Result returned after recording a confirmed planned trip."""

  trip_id: str
  updated_projected_end_miles: float
  already_existed: bool = False


class MileageProjection(BaseModel):
  """Deterministic mileage pace and overage projection."""

  contract_id: str
  as_of_date: date
  status: Literal["on_track", "caution", "over_cap"]
  miles_driven: int
  total_days: int
  elapsed_days: int
  remaining_days: int
  prorated_allowance_miles: float
  daily_budget_miles: float
  trailing_daily_pace: float
  baseline_projected_miles: float
  future_planned_miles: int
  projected_end_miles: float
  projected_overage_miles: float
  estimated_overage_cost_usd: float
  is_stale_reading: bool
  days_since_last_reading: int
  readings_count: int
  notice: str = ""
  remaining_miles_allowed: float = 0.0
  remaining_daily_budget_miles: float = 0.0
  remaining_monthly_budget_miles: float = 0.0


class TripImpactComparison(BaseModel):
  """Comparison of leased vehicle trip cost vs. rental or second vehicle."""

  contract_id: str
  trip_miles: int
  incremental_lease_cost_usd: float
  rental_estimate_usd: float
  rental_net_delta_usd: float
  second_car_mpg_delta_usd: float
  recommended_vehicle: Literal["leased_vehicle", "rental_vehicle", "second_vehicle"]
  breakeven_miles: float


class LeaseOptionsMatrix(BaseModel):
  """End-of-lease 4-path financial estimate comparison."""

  contract_id: str
  projected_overage_miles: float
  turn_in_cost_usd: float
  prebuy_cost_usd: float
  buyout_total_cost_usd: float
  buyout_net_equity_usd: float
  third_party_buyout_allowed: bool
  recommendation: str
  warnings: list[str] = Field(default_factory=list)
  estimate_disclaimer: str


class DraftActionArtifact(BaseModel):
  """Generated text draft or calendar event requiring manual user action."""

  action_type: Literal["ics_reminder", "lessor_prebuy_email"]
  contract_id: str
  artifact_text: str
  requires_manual_send: Literal[True] = True


class AuditEvent(BaseModel):
  """Immutable audit log event for ledger mutations."""

  event_id: str
  contract_id: str
  user_id: str
  action: str
  target_id: str
  reason: str
  metadata: dict[str, Any] = Field(default_factory=dict)
  created_at: datetime


class ExtractedOdometerPhoto(BaseModel):
  """Ephemeral odometer reading extracted from a dashboard photo without persistence."""

  reading_miles: int | None = Field(default=None, ge=0, le=999_999)
  raw_value: int | None = Field(default=None, ge=0, le=2_000_000)
  unit: Literal["miles", "km", "unknown"] = "unknown"
  confidence: Literal["high", "medium", "low"] = "low"
  converted_from_km: bool = False
  warning: str = ""
  notes: str = ""
