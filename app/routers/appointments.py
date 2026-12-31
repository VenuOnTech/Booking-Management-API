import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import JSONResponse
from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.core.limiter import limiter
from app.core.notifications import send_booking_event
from app.core.scheduling import (
    build_open_intervals,
    expire_pending_appointments,
    is_within_open_intervals,
    overlaps_busy_with_buffer,
    record_appointment_event,
)
from app.models.appointment import Appointment, AppointmentStatus
from app.models.appointment_event import AppointmentEvent
from app.models.availability_override import AvailabilityOverride
from app.models.availability_rule import AvailabilityRule
from app.models.idempotency_key import IdempotencyKey
from app.models.provider import Provider
from app.models.provider_service import ProviderService
from app.models.service import Service
from app.models.user import User, UserRole
from app.schemas.appointment import (
    AppointmentCreate,
    AppointmentEventRead,
    AppointmentPage,
    AppointmentRead,
    AppointmentReschedule,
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


def _encode_cursor(start_at: datetime, appointment_id: int) -> str:
    raw = f"{start_at.astimezone(UTC).isoformat()}|{appointment_id}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[datetime, int]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        ts_str, id_str = raw.split("|", 1)
        dt = datetime.fromisoformat(ts_str)
        if dt.tzinfo is None or dt.utcoffset() is None:
            raise ValueError("Missing timezone")
        return dt.astimezone(UTC), int(id_str)
    except Exception as exc:
        raise HTTPException(
            status_code=422,
            detail="Invalid pagination cursor.",
        ) from exc


def _hash_create_payload(appointment_in: AppointmentCreate) -> str:
    canonical = json.dumps(
        {
            "provider_id": appointment_in.provider_id,
            "service_id": appointment_in.service_id,
            "start_at": appointment_in.start_at.astimezone(UTC).isoformat(),
            "notes": appointment_in.notes,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_booking_window(start_at: datetime, now: datetime) -> None:
    if start_at <= now:
        raise HTTPException(
            status_code=422,
            detail="Appointment start time must be in the future.",
        )
    if start_at < now + timedelta(minutes=settings.min_lead_time_minutes):
        raise HTTPException(
            status_code=422,
            detail=(
                f"Appointments must be booked at least "
                f"{settings.min_lead_time_minutes} minutes in advance."
            ),
        )
    if start_at > now + timedelta(days=settings.max_booking_horizon_days):
        raise HTTPException(
            status_code=422,
            detail=(
                f"Appointments cannot be booked more than "
                f"{settings.max_booking_horizon_days} days in advance."
            ),
        )


def _check_schedule_and_buffer(
    db: Session,
    *,
    provider: Provider,
    start_at: datetime,
    end_at: datetime,
    exclude_appointment_id: int | None = None,
) -> None:
    tz = ZoneInfo(provider.timezone)
    anchor_date = start_at.astimezone(tz).date()
    buf = timedelta(minutes=max(0, settings.buffer_minutes))
    pad = timedelta(days=1)

    rules = list(
        db.scalars(
            select(AvailabilityRule)
            .where(
                AvailabilityRule.provider_id == provider.id,
                AvailabilityRule.is_active.is_(True),
            )
            .with_for_update(read=True)
        ).all()
    )
    overrides = list(
        db.scalars(
            select(AvailabilityOverride)
            .where(
                AvailabilityOverride.provider_id == provider.id,
                AvailabilityOverride.start_at < end_at + pad,
                AvailabilityOverride.end_at > start_at - pad,
            )
            .with_for_update(read=True)
        ).all()
    )

    open_intervals = build_open_intervals(anchor_date, tz, rules, overrides)
    if not is_within_open_intervals(start_at, end_at, open_intervals):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Requested time is outside the provider's availability.",
        )

    if settings.buffer_minutes > 0:
        busy_stmt = select(Appointment).where(
            Appointment.provider_id == provider.id,
            Appointment.status != AppointmentStatus.CANCELLED,
            Appointment.start_at < end_at + buf,
            Appointment.end_at > start_at - buf,
        )
        if exclude_appointment_id is not None:
            busy_stmt = busy_stmt.where(Appointment.id != exclude_appointment_id)
        busy_rows = list(db.scalars(busy_stmt).all())
        if overlaps_busy_with_buffer(
            start_at, end_at, busy_rows, settings.buffer_minutes
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Time slot violates the {settings.buffer_minutes}-minute buffer "
                    "between appointments."
                ),
            )


@router.get("", response_model=AppointmentPage)
def list_appointments(
    status_filter: AppointmentStatus | None = Query(default=None, alias="status"),
    provider_id: int | None = Query(default=None),
    from_at: datetime | None = Query(default=None),
    to_at: datetime | None = Query(default=None),
    order: Literal["asc", "desc"] = Query(default="desc"),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AppointmentPage:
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

    if from_at is not None:
        if from_at.tzinfo is None or from_at.utcoffset() is None:
            raise HTTPException(status_code=422, detail="from_at must include a timezone offset.")
        stmt = stmt.where(Appointment.start_at >= from_at.astimezone(UTC))

    if to_at is not None:
        if to_at.tzinfo is None or to_at.utcoffset() is None:
            raise HTTPException(status_code=422, detail="to_at must include a timezone offset.")
        stmt = stmt.where(Appointment.start_at <= to_at.astimezone(UTC))

    if cursor is not None:
        cursor_start, cursor_id = _decode_cursor(cursor)
        key_pair = tuple_(Appointment.start_at, Appointment.id)
        if order == "desc":
            stmt = stmt.where(key_pair < (cursor_start, cursor_id))
        else:
            stmt = stmt.where(key_pair > (cursor_start, cursor_id))

    if order == "desc":
        stmt = stmt.order_by(Appointment.start_at.desc(), Appointment.id.desc())
    else:
        stmt = stmt.order_by(Appointment.start_at.asc(), Appointment.id.asc())

    rows = list(db.scalars(stmt.limit(limit + 1)).all())
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    next_cursor = (
        _encode_cursor(page_rows[-1].start_at, page_rows[-1].id)
        if has_more and page_rows
        else None
    )
    return AppointmentPage(
        items=[AppointmentRead.model_validate(row) for row in page_rows],
        next_cursor=next_cursor,
    )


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


@router.get("/{appointment_id}/events", response_model=list[AppointmentEventRead])
def list_appointment_events(
    appointment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[AppointmentEvent]:
    appointment = db.get(Appointment, appointment_id)
    if appointment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Appointment not found.",
        )

    caller_provider = _get_provider_for_user(db, current_user)
    _ensure_appointment_access(appointment, current_user, caller_provider)

    stmt = (
        select(AppointmentEvent)
        .where(AppointmentEvent.appointment_id == appointment_id)
        .order_by(AppointmentEvent.created_at.asc(), AppointmentEvent.id.asc())
    )
    return list(db.scalars(stmt).all())


@router.post("", response_model=AppointmentRead, status_code=status.HTTP_201_CREATED)
@limiter.limit(lambda: settings.rate_limit_appointments)
def create_appointment(
    request: Request,
    response: Response,
    appointment_in: AppointmentCreate,
    background_tasks: BackgroundTasks,
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", max_length=128
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    idem_key: str | None = None
    req_hash: str | None = None
    if idempotency_key is not None:
        idem_key = idempotency_key.strip()
        if not idem_key:
            raise HTTPException(
                status_code=422,
                detail="Idempotency-Key header cannot be blank.",
            )
        req_hash = _hash_create_payload(appointment_in)
        existing_idem = db.scalar(
            select(IdempotencyKey).where(
                IdempotencyKey.user_id == current_user.id,
                IdempotencyKey.key == idem_key,
            )
        )
        if existing_idem is not None:
            if existing_idem.request_hash != req_hash:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency key reused with a different request payload.",
                )
            return JSONResponse(
                status_code=existing_idem.status_code,
                content=existing_idem.response_body,
            )

    now = datetime.now(UTC)
    _validate_booking_window(appointment_in.start_at, now)

    # Free stale pending holds before checking cap or inserting
    expire_pending_appointments(
        db,
        provider_id=appointment_in.provider_id,
        client_id=current_user.id,
        now=now,
    )

    # FOR UPDATE serializes bookings/reschedules/overrides/timezone updates per
    # provider so buffer_minutes checks and guards cannot race.
    provider = db.scalar(
        select(Provider)
        .where(Provider.id == appointment_in.provider_id)
        .with_for_update()
    )
    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Provider not found.",
        )

    # Re-check Idempotency-Key under the Provider lock so concurrent retries
    # replay 201 instead of tripping active_pending, is_active, or buffer checks.
    if idem_key is not None and req_hash is not None:
        replayed = db.scalar(
            select(IdempotencyKey).where(
                IdempotencyKey.user_id == current_user.id,
                IdempotencyKey.key == idem_key,
            )
        )
        if replayed is not None:
            replayed_hash = replayed.request_hash
            replayed_status = replayed.status_code
            replayed_body = replayed.response_body
            db.rollback()
            if replayed_hash != req_hash:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency key reused with a different request payload.",
                )
            return JSONResponse(
                status_code=replayed_status,
                content=replayed_body,
            )

    if not provider.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Provider is not accepting appointments.",
        )

    active_pending = (
        db.scalar(
            select(func.count(Appointment.id)).where(
                Appointment.client_id == current_user.id,
                Appointment.status == AppointmentStatus.PENDING,
                or_(
                    Appointment.expires_at.is_(None),
                    Appointment.expires_at > now,
                ),
            )
        )
        or 0
    )
    if active_pending >= settings.max_pending_per_client:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Maximum of {settings.max_pending_per_client} pending bookings allowed. "
                "Wait for confirmation or cancel an existing hold."
            ),
        )

    service = db.scalar(
        select(Service)
        .where(Service.id == appointment_in.service_id)
        .with_for_update(read=True)
    )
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

    offered = db.scalar(
        select(ProviderService)
        .where(
            ProviderService.provider_id == provider.id,
            ProviderService.service_id == service.id,
        )
        .with_for_update(read=True)
    )
    if offered is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Provider does not offer this service.",
        )

    start_at = appointment_in.start_at
    end_at = start_at + timedelta(minutes=service.duration_minutes)

    _check_schedule_and_buffer(
        db,
        provider=provider,
        start_at=start_at,
        end_at=end_at,
    )

    expires_at = now + timedelta(minutes=settings.pending_ttl_minutes)
    appointment = Appointment(
        client_id=current_user.id,
        provider_id=provider.id,
        service_id=service.id,
        start_at=start_at,
        end_at=end_at,
        status=AppointmentStatus.PENDING,
        price_cents=service.price_cents,
        currency=service.currency,
        expires_at=expires_at,
        notes=appointment_in.notes,
    )
    db.add(appointment)

    try:
        db.flush()
        record_appointment_event(
            db,
            appointment_id=appointment.id,
            from_status=None,
            to_status=AppointmentStatus.PENDING.value,
            actor_user_id=current_user.id,
            reason="created",
        )
        if idem_key is not None and req_hash is not None:
            serialized = AppointmentRead.model_validate(appointment).model_dump(
                mode="json"
            )
            db.add(
                IdempotencyKey(
                    user_id=current_user.id,
                    key=idem_key,
                    request_hash=req_hash,
                    status_code=status.HTTP_201_CREATED,
                    response_body=serialized,
                )
            )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if idem_key is not None and req_hash is not None:
            replayed = db.scalar(
                select(IdempotencyKey).where(
                    IdempotencyKey.user_id == current_user.id,
                    IdempotencyKey.key == idem_key,
                )
            )
            if replayed is not None:
                if replayed.request_hash != req_hash:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Idempotency key reused with a different request payload.",
                    ) from exc
                return JSONResponse(
                    status_code=replayed.status_code,
                    content=replayed.response_body,
                )
        constraint_name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if constraint_name == "ex_appointments_no_overlap":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This time slot overlaps with an existing appointment.",
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Appointment could not be created due to a constraint conflict.",
        ) from exc

    db.refresh(appointment)
    background_tasks.add_task(
        send_booking_event,
        "appointment.created",
        {
            "appointment_id": appointment.id,
            "client_id": appointment.client_id,
            "provider_id": appointment.provider_id,
            "start_at": appointment.start_at,
        },
    )
    return appointment


@router.patch("/{appointment_id}/reschedule", response_model=AppointmentRead)
def reschedule_appointment(
    appointment_id: int,
    reschedule_in: AppointmentReschedule,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Appointment:
    appointment = db.scalar(
        select(Appointment)
        .where(Appointment.id == appointment_id)
        .with_for_update()
    )
    if appointment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Appointment not found.",
        )

    caller_provider = _get_provider_for_user(db, current_user)
    _ensure_appointment_access(appointment, current_user, caller_provider)

    if appointment.status not in (
        AppointmentStatus.PENDING,
        AppointmentStatus.CONFIRMED,
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot reschedule an appointment with status '{appointment.status}'.",
        )

    now = datetime.now(UTC)
    _validate_booking_window(reschedule_in.start_at, now)

    # FOR UPDATE serializes concurrent bookings/reschedules per provider for buffer_minutes
    provider = db.scalar(
        select(Provider)
        .where(Provider.id == appointment.provider_id)
        .with_for_update()
    )
    if provider is None or not provider.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Provider is not accepting appointments.",
        )

    service = db.scalar(
        select(Service)
        .where(Service.id == appointment.service_id)
        .with_for_update(read=True)
    )
    if service is None or not service.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Service is not active.",
        )

    new_start = reschedule_in.start_at
    new_end = new_start + timedelta(minutes=service.duration_minutes)

    _check_schedule_and_buffer(
        db,
        provider=provider,
        start_at=new_start,
        end_at=new_end,
        exclude_appointment_id=appointment.id,
    )

    old_start = appointment.start_at
    current_status = (
        appointment.status.value
        if hasattr(appointment.status, "value")
        else str(appointment.status)
    )
    appointment.start_at = new_start
    appointment.end_at = new_end

    reason = (
        f"rescheduled from {old_start.astimezone(UTC).isoformat()} "
        f"to {new_start.isoformat()}"
    )
    if reschedule_in.reason:
        reason = f"{reason} ({reschedule_in.reason})"

    record_appointment_event(
        db,
        appointment_id=appointment.id,
        from_status=current_status,
        to_status=current_status,
        actor_user_id=current_user.id,
        reason=reason[:500],
    )

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        constraint_name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if constraint_name == "ex_appointments_no_overlap":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This time slot overlaps with an existing appointment.",
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Appointment could not be rescheduled due to a constraint conflict.",
        ) from exc

    db.refresh(appointment)
    background_tasks.add_task(
        send_booking_event,
        "appointment.rescheduled",
        {
            "appointment_id": appointment.id,
            "old_start_at": old_start,
            "new_start_at": appointment.start_at,
        },
    )
    return appointment


@router.patch("/{appointment_id}/status", response_model=AppointmentRead)
def update_appointment_status(
    appointment_id: int,
    status_in: AppointmentStatusUpdate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Appointment:
    appointment = db.scalar(
        select(Appointment)
        .where(Appointment.id == appointment_id)
        .with_for_update()
    )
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

    old_status = (
        appointment.status.value
        if hasattr(appointment.status, "value")
        else str(appointment.status)
    )
    allowed_next = ALLOWED_TRANSITIONS.get(appointment.status, set())
    if new_status not in allowed_next:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot change appointment status from '{appointment.status}' to '{new_status.value}'.",
        )

    appointment.status = new_status
    if new_status in (
        AppointmentStatus.CONFIRMED,
        AppointmentStatus.COMPLETED,
        AppointmentStatus.CANCELLED,
    ):
        appointment.expires_at = None

    record_appointment_event(
        db,
        appointment_id=appointment.id,
        from_status=old_status,
        to_status=new_status.value,
        actor_user_id=current_user.id,
        reason=status_in.reason,
    )
    db.commit()
    db.refresh(appointment)

    background_tasks.add_task(
        send_booking_event,
        f"appointment.{new_status.value}",
        {
            "appointment_id": appointment.id,
            "from_status": old_status,
            "to_status": new_status.value,
            "actor_user_id": current_user.id,
        },
    )
    return appointment