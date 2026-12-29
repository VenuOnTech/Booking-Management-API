from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.appointment import AppointmentStatus


class AppointmentCreate(BaseModel):
    provider_id: int
    service_id: int
    start_at: datetime
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("start_at")
    @classmethod
    def require_timezone_and_convert_to_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(
                "start_at must include a timezone offset (e.g. 'Z' or '+05:30')."
            )
        return value.astimezone(timezone.utc)


class AppointmentStatusUpdate(BaseModel):
    status: AppointmentStatus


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
    notes: str | None
    created_at: datetime
    updated_at: datetime