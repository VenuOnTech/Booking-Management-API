from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.scheduling import (
    compute_available_slots,
    expire_pending_appointments,
    fits_rule,
)
from app.models.appointment import Appointment, AppointmentStatus
from app.models.availability_override import AvailabilityOverride
from app.models.availability_rule import AvailabilityRule
from app.models.provider import Provider
from app.models.provider_service import ProviderService
from app.models.service import Service
from app.models.user import User, UserRole
from app.schemas.provider import (
    AvailabilityOverrideCreate,
    AvailabilityOverrideRead,
    AvailabilityRuleCreate,
    AvailabilityRuleRead,
    ProviderCreate,
    ProviderRead,
    ProviderServiceRead,
    ProviderUpdate,
    SlotRead,
)
from app.schemas.service import ServiceRead

router = APIRouter(prefix="/providers", tags=["providers"])


def _get_provider_or_404(
    db: Session, provider_id: int, *, for_update: bool = False
) -> Provider:
    stmt = select(Provider).where(Provider.id == provider_id)
    if for_update:
        stmt = stmt.with_for_update()
    provider = db.scalar(stmt)
    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Provider not found.",
        )
    return provider


def _ensure_admin_or_owner(provider: Provider, current_user: User) -> None:
    if current_user.role != UserRole.ADMIN and provider.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to manage this provider.",
        )


def _count_upcoming_for_provider(
    db: Session, provider_id: int, *, service_id: int | None = None
) -> int:
    now = datetime.now(UTC)
    stmt = select(func.count(Appointment.id)).where(
        Appointment.provider_id == provider_id,
        Appointment.end_at > now,
        Appointment.status.in_(
            (AppointmentStatus.PENDING, AppointmentStatus.CONFIRMED)
        ),
    )
    if service_id is not None:
        stmt = stmt.where(Appointment.service_id == service_id)
    return db.scalar(stmt) or 0


@router.get("", response_model=list[ProviderRead])
def list_providers(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[Provider]:
    stmt = (
        select(Provider)
        .where(Provider.is_active.is_(True))
        .order_by(Provider.id)
        .offset(offset)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


@router.get("/{provider_id}", response_model=ProviderRead)
def get_provider(provider_id: int, db: Session = Depends(get_db)) -> Provider:
    return _get_provider_or_404(db, provider_id)


@router.post("", response_model=ProviderRead, status_code=status.HTTP_201_CREATED)
def create_provider(
    provider_in: ProviderCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> Provider:
    user = db.scalar(
        select(User).where(User.id == provider_in.user_id).with_for_update()
    )
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )

    existing = db.scalar(
        select(Provider).where(Provider.user_id == provider_in.user_id)
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Provider profile already exists for this user.",
        )

    provider = Provider(**provider_in.model_dump())
    db.add(provider)
    if user.role == UserRole.CLIENT:
        user.role = UserRole.PROVIDER

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Provider profile already exists for this user.",
        ) from exc

    db.refresh(provider)
    return provider


@router.patch("/{provider_id}", response_model=ProviderRead)
def update_provider(
    provider_id: int,
    provider_in: ProviderUpdate,
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Provider:
    provider = _get_provider_or_404(db, provider_id, for_update=True)
    _ensure_admin_or_owner(provider, current_user)

    updates = provider_in.model_dump(exclude_unset=True)
    if "is_active" in updates and current_user.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can change provider active status.",
        )

    for field in ("timezone", "is_active"):
        if field in updates and updates[field] is None:
            raise HTTPException(
                status_code=422,
                detail=f"Field '{field}' cannot be null.",
            )

    if updates.get("is_active") is False and provider.is_active and not force:
        upcoming = _count_upcoming_for_provider(db, provider_id)
        if upcoming > 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Provider has {upcoming} upcoming appointment(s). "
                    "Pass ?force=true to deactivate anyway."
                ),
            )

    if (
        "timezone" in updates
        and updates["timezone"] != provider.timezone
        and not force
    ):
        upcoming = _count_upcoming_for_provider(db, provider_id)
        if upcoming > 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Provider has {upcoming} upcoming appointment(s); changing timezone "
                    "shifts recurring availability windows. Pass ?force=true to update anyway."
                ),
            )

    if not updates:
        return provider

    for field, value in updates.items():
        setattr(provider, field, value)

    db.commit()
    db.refresh(provider)
    return provider


@router.delete("/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
def deactivate_provider(
    provider_id: int,
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> Response:
    provider = _get_provider_or_404(db, provider_id, for_update=True)
    if provider.is_active and not force:
        upcoming = _count_upcoming_for_provider(db, provider_id)
        if upcoming > 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Provider has {upcoming} upcoming appointment(s). "
                    "Pass ?force=true to deactivate anyway."
                ),
            )

    provider.is_active = False
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{provider_id}/services", response_model=list[ServiceRead])
def list_provider_services(
    provider_id: int,
    db: Session = Depends(get_db),
) -> list[Service]:
    _get_provider_or_404(db, provider_id)
    stmt = (
        select(Service)
        .join(ProviderService, ProviderService.service_id == Service.id)
        .where(
            ProviderService.provider_id == provider_id,
            Service.is_active.is_(True),
        )
        .order_by(Service.id)
    )
    return list(db.scalars(stmt).all())


@router.post(
    "/{provider_id}/services/{service_id}",
    response_model=ProviderServiceRead,
    status_code=status.HTTP_201_CREATED,
)
def add_service_to_provider(
    provider_id: int,
    service_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ProviderService:
    provider = _get_provider_or_404(db, provider_id)
    _ensure_admin_or_owner(provider, current_user)

    # FOR SHARE prevents a concurrent deactivate_service between check and commit
    service = db.scalar(
        select(Service)
        .where(Service.id == service_id)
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
            detail="Cannot link an inactive service.",
        )

    existing = db.get(
        ProviderService, {"provider_id": provider_id, "service_id": service_id}
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Provider already offers this service.",
        )

    link = ProviderService(provider_id=provider_id, service_id=service_id)
    db.add(link)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Provider already offers this service.",
        ) from exc

    db.refresh(link)
    return link


@router.delete(
    "/{provider_id}/services/{service_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_service_from_provider(
    provider_id: int,
    service_id: int,
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    provider = _get_provider_or_404(db, provider_id)
    _ensure_admin_or_owner(provider, current_user)

    link = db.scalar(
        select(ProviderService)
        .where(
            ProviderService.provider_id == provider_id,
            ProviderService.service_id == service_id,
        )
        .with_for_update()
    )
    if link is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Service link not found for this provider.",
        )

    if not force:
        upcoming = _count_upcoming_for_provider(
            db, provider_id, service_id=service_id
        )
        if upcoming > 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Provider has {upcoming} upcoming appointment(s) for this service. "
                    "Pass ?force=true to unlink anyway."
                ),
            )

    db.delete(link)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{provider_id}/availability",
    response_model=list[AvailabilityRuleRead],
)
def list_provider_availability(
    provider_id: int,
    db: Session = Depends(get_db),
) -> list[AvailabilityRule]:
    _get_provider_or_404(db, provider_id)
    stmt = (
        select(AvailabilityRule)
        .where(
            AvailabilityRule.provider_id == provider_id,
            AvailabilityRule.is_active.is_(True),
        )
        .order_by(AvailabilityRule.day_of_week, AvailabilityRule.start_time)
    )
    return list(db.scalars(stmt).all())


@router.post(
    "/{provider_id}/availability",
    response_model=AvailabilityRuleRead,
    status_code=status.HTTP_201_CREATED,
)
def create_availability_rule(
    provider_id: int,
    rule_in: AvailabilityRuleCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AvailabilityRule:
    provider = _get_provider_or_404(db, provider_id)
    _ensure_admin_or_owner(provider, current_user)

    rule = AvailabilityRule(provider_id=provider_id, **rule_in.model_dump())
    db.add(rule)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Availability rule violated a database constraint.",
        ) from exc
    db.refresh(rule)
    return rule


@router.delete(
    "/{provider_id}/availability/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def deactivate_availability_rule(
    provider_id: int,
    rule_id: int,
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    provider = _get_provider_or_404(db, provider_id)
    _ensure_admin_or_owner(provider, current_user)

    rule = db.scalar(
        select(AvailabilityRule)
        .where(
            AvailabilityRule.id == rule_id,
            AvailabilityRule.provider_id == provider_id,
        )
        .with_for_update()
    )
    if rule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Availability rule not found for this provider.",
        )

    if rule.is_active and not force:
        now = datetime.now(UTC)
        tz = ZoneInfo(provider.timezone)
        upcoming_rows = list(
            db.scalars(
                select(Appointment).where(
                    Appointment.provider_id == provider_id,
                    Appointment.end_at > now,
                    Appointment.status.in_(
                        (AppointmentStatus.PENDING, AppointmentStatus.CONFIRMED)
                    ),
                )
            ).all()
        )
        affected = sum(
            1 for appt in upcoming_rows if fits_rule(appt.start_at, appt.end_at, rule, tz)
        )
        if affected > 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"{affected} upcoming appointment(s) fall inside this availability rule. "
                    "Pass ?force=true to deactivate anyway."
                ),
            )

    rule.is_active = False
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{provider_id}/overrides",
    response_model=list[AvailabilityOverrideRead],
)
def list_provider_overrides(
    provider_id: int,
    from_at: datetime | None = Query(default=None),
    to_at: datetime | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[AvailabilityOverride]:
    _get_provider_or_404(db, provider_id)
    stmt = select(AvailabilityOverride).where(
        AvailabilityOverride.provider_id == provider_id
    )
    if from_at is not None:
        if from_at.tzinfo is None or from_at.utcoffset() is None:
            raise HTTPException(status_code=422, detail="from_at must include a timezone offset.")
        stmt = stmt.where(AvailabilityOverride.end_at > from_at.astimezone(UTC))
    if to_at is not None:
        if to_at.tzinfo is None or to_at.utcoffset() is None:
            raise HTTPException(status_code=422, detail="to_at must include a timezone offset.")
        stmt = stmt.where(AvailabilityOverride.start_at < to_at.astimezone(UTC))
    stmt = stmt.order_by(AvailabilityOverride.start_at.asc())
    return list(db.scalars(stmt).all())


@router.post(
    "/{provider_id}/overrides",
    response_model=AvailabilityOverrideRead,
    status_code=status.HTTP_201_CREATED,
)
def create_provider_override(
    provider_id: int,
    override_in: AvailabilityOverrideCreate,
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AvailabilityOverride:
    provider = _get_provider_or_404(db, provider_id, for_update=True)
    _ensure_admin_or_owner(provider, current_user)

    if not override_in.is_available and not force:
        now = datetime.now(UTC)
        conflict_start = max(override_in.start_at, now)
        if conflict_start < override_in.end_at:
            overlapping = (
                db.scalar(
                    select(func.count(Appointment.id)).where(
                        Appointment.provider_id == provider_id,
                        Appointment.status.in_(
                            (AppointmentStatus.PENDING, AppointmentStatus.CONFIRMED)
                        ),
                        Appointment.start_at < override_in.end_at,
                        Appointment.end_at > conflict_start,
                    )
                )
                or 0
            )
            if overlapping > 0:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"{overlapping} upcoming appointment(s) overlap this blocked override. "
                        "Pass ?force=true to block this time anyway."
                    ),
                )

    ov = AvailabilityOverride(provider_id=provider_id, **override_in.model_dump())
    db.add(ov)
    db.commit()
    db.refresh(ov)
    return ov


@router.delete(
    "/{provider_id}/overrides/{override_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_provider_override(
    provider_id: int,
    override_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    provider = _get_provider_or_404(db, provider_id)
    _ensure_admin_or_owner(provider, current_user)

    ov = db.scalar(
        select(AvailabilityOverride).where(
            AvailabilityOverride.id == override_id,
            AvailabilityOverride.provider_id == provider_id,
        )
    )
    if ov is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Availability override not found for this provider.",
        )

    db.delete(ov)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{provider_id}/slots", response_model=list[SlotRead])
def list_available_slots(
    provider_id: int,
    service_id: int = Query(...),
    target_date: date = Query(..., alias="date"),
    step_minutes: int | None = Query(default=None, ge=5, le=240),
    db: Session = Depends(get_db),
) -> list[dict]:
    provider = _get_provider_or_404(db, provider_id)
    if not provider.is_active:
        return []

    service = db.get(Service, service_id)
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Service not found.",
        )
    if not service.is_active:
        return []

    offered = db.get(
        ProviderService, {"provider_id": provider.id, "service_id": service.id}
    )
    if offered is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Provider does not offer this service.",
        )

    now = datetime.now(UTC)
    expire_pending_appointments(db, provider_id=provider.id, now=now)

    tz = ZoneInfo(provider.timezone)
    window_start = datetime.combine(
        target_date - timedelta(days=1), time.min, tzinfo=tz
    ).astimezone(UTC)
    window_end = datetime.combine(
        target_date + timedelta(days=2), time.min, tzinfo=tz
    ).astimezone(UTC)

    rules = list(
        db.scalars(
            select(AvailabilityRule).where(
                AvailabilityRule.provider_id == provider.id,
                AvailabilityRule.is_active.is_(True),
            )
        ).all()
    )
    overrides = list(
        db.scalars(
            select(AvailabilityOverride).where(
                AvailabilityOverride.provider_id == provider.id,
                AvailabilityOverride.start_at < window_end,
                AvailabilityOverride.end_at > window_start,
            )
        ).all()
    )
    busy = list(
        db.scalars(
            select(Appointment).where(
                Appointment.provider_id == provider.id,
                Appointment.status != AppointmentStatus.CANCELLED,
                Appointment.start_at < window_end,
                Appointment.end_at > window_start,
            )
        ).all()
    )

    resolved_step = step_minutes or min(
        settings.default_slot_step_minutes, service.duration_minutes
    )
    return compute_available_slots(
        target_date=target_date,
        tz=tz,
        rules=rules,
        overrides=overrides,
        busy_appointments=busy,
        duration_minutes=service.duration_minutes,
        step_minutes=resolved_step,
        buffer_minutes=settings.buffer_minutes,
        now=now,
        min_lead_time_minutes=settings.min_lead_time_minutes,
        max_booking_horizon_days=settings.max_booking_horizon_days,
    )