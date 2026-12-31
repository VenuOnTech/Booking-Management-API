from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.appointment import AppointmentStatus


def _require_tz_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(
            "start_at must include a timezone offset (e.g. 'Z' or '+05:30')."
        )
    return value.astimezone(timezone.utc)


class AppointmentCreate(BaseModel):
    provider_id: int
    service_id: int
    start_at: datetime
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("start_at")
    @classmethod
    def require_timezone_and_convert_to_utc(cls, value: datetime) -> datetime:
        return _require_tz_utc(value)


class AppointmentStatusUpdate(BaseModel):
    status: AppointmentStatus
    reason: str | None = Field(default=None, max_length=500)


class AppointmentReschedule(BaseModel):
    start_at: datetime
    reason: str | None = Field(default=None, max_length=500)

    @field_validator("start_at")
    @classmethod
    def require_timezone_and_convert_to_utc(cls, value: datetime) -> datetime:
        return _require_tz_utc(value)


class AppointmentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    client_id: int
    provider_id: int
    service_id: int
    start_at: datetime
    end_at: datetime
    status: AppointmentStatus
    price_cents: int
    currency: str
    expires_at: datetime | None
    notes: str | None
    created_at: datetime
    updated_at: datetime


class AppointmentPage(BaseModel):
    items: list[AppointmentRead]
    next_cursor: str | None = None


class AppointmentEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    appointment_id: int
    actor_user_id: int | None
    from_status: str | None
    to_status: str
    reason: str | None
    created_at: datetime