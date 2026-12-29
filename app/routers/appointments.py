from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.appointment import Appointment, AppointmentStatus
from app.models.availability_rule import AvailabilityRule
from app.models.provider import Provider
from app.models.provider_service import ProviderService
from app.models.service import Service
from app.models.user import User, UserRole
from app.schemas.appointment import (
    AppointmentCreate,
    AppointmentRead,
    AppointmentStatusUpdate,
)

router = APIRouter(prefix="/appointments", tags=["appointments"])

ALLOWED_TRANSITIONS: dict[str, set[AppointmentStatus]] = {
    AppointmentStatus.PENDING: {
        AppointmentStatus.CONFIRMED,
        AppointmentStatus.CANCELLED,
    },
    AppointmentStatus.CONFIRMED: {
        AppointmentStatus.COMPLETED,
        AppointmentStatus.CANCELLED,
    },
    AppointmentStatus.CANCELLED: set(),
    AppointmentStatus.COMPLETED: set(),
}

PROVIDER_OR_ADMIN_TARGET_STATUSES = {
    AppointmentStatus.CONFIRMED,
    AppointmentStatus.COMPLETED,
}


def _get_provider_for_user(db: Session, user: User) -> Provider | None:
    return db.scalar(select(Provider).where(Provider.user_id == user.id))


def _ensure_appointment_access(
    appointment: Appointment,
    current_user: User,
    caller_provider: Provider | None,
) -> None:
    is_admin = current_user.role == UserRole.ADMIN
    is_client = appointment.client_id == current_user.id
    is_provider_owner = (
        caller_provider is not None and appointment.provider_id == caller_provider.id
    )
    if not (is_admin or is_client or is_provider_owner):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to access this appointment.",
        )


@router.get("", response_model=list[AppointmentRead])
def list_appointments(
    status_filter: AppointmentStatus | None = Query(default=None, alias="status"),
    provider_id: int | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[Appointment]:
    stmt = select(Appointment)

    if current_user.role == UserRole.ADMIN:
        if provider_id is not None:
            stmt = stmt.where(Appointment.provider_id == provider_id)
    else:
        caller_provider = _get_provider_for_user(db, current_user)
        if caller_provider is not None:
            stmt = stmt.where(
                or_(
                    Appointment.client_id == current_user.id,
                    Appointment.provider_id == caller_provider.id,
                )
            )
        else:
            stmt = stmt.where(Appointment.client_id == current_user.id)

        if provider_id is not None:
            stmt = stmt.where(Appointment.provider_id == provider_id)

    if status_filter is not None:
        stmt = stmt.where(Appointment.status == status_filter)

    stmt = stmt.order_by(Appointment.start_at.desc()).offset(offset).limit(limit)
    return list(db.scalars(stmt).all())


@router.get("/{appointment_id}", response_model=AppointmentRead)
def get_appointment(
    appointment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Appointment:
    appointment = db.get(Appointment, appointment_id)
    if appointment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Appointment not found.",
        )

    caller_provider = _get_provider_for_user(db, current_user)
    _ensure_appointment_access(appointment, current_user, caller_provider)
    return appointment


@router.post("", response_model=AppointmentRead, status_code=status.HTTP_201_CREATED)
def create_appointment(
    appointment_in: AppointmentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Appointment:
    if appointment_in.start_at <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=422,
            detail="Appointment start time must be in the future.",
        )

    provider = db.get(Provider, appointment_in.provider_id)
    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Provider not found.",
        )
    if not provider.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Provider is not accepting appointments.",
        )

    service = db.get(Service, appointment_in.service_id)
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Service not found.",
        )
    if not service.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Service is not active.",
        )

    offered = db.get(
        ProviderService,
        {"provider_id": provider.id, "service_id": service.id},
    )
    if offered is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Provider does not offer this service.",
        )

    start_at = appointment_in.start_at
    end_at = start_at + timedelta(minutes=service.duration_minutes)

    tz = ZoneInfo(provider.timezone)
    local_start = start_at.astimezone(tz)
    local_end = end_at.astimezone(tz)

    if local_start.date() != local_end.date():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Appointment must start and end on the same day in the provider's timezone.",
        )

    matching_rule = db.scalar(
        select(AvailabilityRule).where(
            AvailabilityRule.provider_id == provider.id,
            AvailabilityRule.day_of_week == local_start.weekday(),
            AvailabilityRule.is_active.is_(True),
            AvailabilityRule.start_time <= local_start.time(),
            AvailabilityRule.end_time >= local_end.time(),
        )
    )
    if matching_rule is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Requested time is outside the provider's availability.",
        )

    appointment = Appointment(
        client_id=current_user.id,
        provider_id=provider.id,
        service_id=service.id,
        start_at=start_at,
        end_at=end_at,
        status=AppointmentStatus.PENDING,
        price_cents=service.price_cents,
        notes=appointment_in.notes,
    )
    db.add(appointment)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        constraint_name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if constraint_name == "ex_appointments_no_overlap":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This time slot overlaps with an existing appointment.",
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Appointment could not be created due to a constraint conflict.",
        )

    db.refresh(appointment)
    return appointment


@router.patch("/{appointment_id}/status", response_model=AppointmentRead)
def update_appointment_status(
    appointment_id: int,
    status_in: AppointmentStatusUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Appointment:
    appointment = db.get(Appointment, appointment_id)
    if appointment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Appointment not found.",
        )

    caller_provider = _get_provider_for_user(db, current_user)
    _ensure_appointment_access(appointment, current_user, caller_provider)

    new_status = status_in.status
    is_admin = current_user.role == UserRole.ADMIN
    is_provider_owner = (
        caller_provider is not None and appointment.provider_id == caller_provider.id
    )

    if new_status in PROVIDER_OR_ADMIN_TARGET_STATUSES and not (
        is_admin or is_provider_owner
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the provider or an admin can confirm or complete appointments.",
        )

    allowed_next = ALLOWED_TRANSITIONS.get(appointment.status, set())
    if new_status not in allowed_next:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot change appointment status from '{appointment.status}' to '{new_status.value}'.",
        )

    appointment.status = new_status
    db.commit()
    db.refresh(appointment)
    return appointment