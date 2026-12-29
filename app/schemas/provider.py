from datetime import datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _validate_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Invalid IANA timezone: '{value}'.") from exc
    return value


class ProviderCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    user_id: int
    bio: str | None = None
    timezone: str = Field(default="UTC", min_length=1, max_length=64)

    @field_validator("timezone")
    @classmethod
    def check_timezone(cls, value: str) -> str:
        return _validate_timezone(value)


class ProviderUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    bio: str | None = None
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    is_active: bool | None = None

    @field_validator("timezone")
    @classmethod
    def check_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return value
        return _validate_timezone(value)


class ProviderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    bio: str | None
    timezone: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class ProviderServiceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    provider_id: int
    service_id: int
    created_at: datetime


class AvailabilityRuleCreate(BaseModel):
    day_of_week: int = Field(ge=0, le=6)
    start_time: time
    end_time: time

    @field_validator("start_time", "end_time")
    @classmethod
    def reject_timezone_offset(cls, value: time) -> time:
        if value.tzinfo is not None:
            raise ValueError(
                "Provide local wall-clock time without a timezone offset (e.g. '09:00:00')."
            )
        return value

    @model_validator(mode="after")
    def check_time_order(self) -> "AvailabilityRuleCreate":
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be after start_time.")
        return self


class AvailabilityRuleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    provider_id: int
    day_of_week: int
    start_time: time
    end_time: time
    is_active: bool
    created_at: datetime
    updated_at: datetime