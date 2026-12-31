from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_roles
from app.models.appointment import Appointment, AppointmentStatus
from app.models.service import Service
from app.models.user import User, UserRole
from app.schemas.service import ServiceCreate, ServiceRead, ServiceUpdate

router = APIRouter(prefix="/services", tags=["services"])

NON_NULLABLE_UPDATE_FIELDS = (
    "name",
    "duration_minutes",
    "price_cents",
    "currency",
    "is_active",
)


def _count_upcoming_for_service(db: Session, service_id: int) -> int:
    now = datetime.now(UTC)
    return (
        db.scalar(
            select(func.count(Appointment.id)).where(
                Appointment.service_id == service_id,
                Appointment.end_at > now,
                Appointment.status.in_(
                    (AppointmentStatus.PENDING, AppointmentStatus.CONFIRMED)
                ),
            )
        )
        or 0
    )


@router.get("", response_model=list[ServiceRead])
def list_services(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[Service]:
    stmt = (
        select(Service)
        .where(Service.is_active.is_(True))
        .order_by(Service.id)
        .offset(offset)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


@router.get("/{service_id}", response_model=ServiceRead)
def get_service(service_id: int, db: Session = Depends(get_db)) -> Service:
    service = db.get(Service, service_id)
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Service not found.",
        )
    return service


@router.post("", response_model=ServiceRead, status_code=status.HTTP_201_CREATED)
def create_service(
    service_in: ServiceCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> Service:
    existing = db.scalar(select(Service).where(Service.name == service_in.name))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Service name already exists.",
        )

    service = Service(**service_in.model_dump())
    db.add(service)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Service name already exists.",
        ) from exc

    db.refresh(service)
    return service


@router.patch("/{service_id}", response_model=ServiceRead)
def update_service(
    service_id: int,
    service_in: ServiceUpdate,
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> Service:
    service = db.scalar(
        select(Service).where(Service.id == service_id).with_for_update()
    )
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Service not found.",
        )

    updates = service_in.model_dump(exclude_unset=True)
    for field in NON_NULLABLE_UPDATE_FIELDS:
        if field in updates and updates[field] is None:
            raise HTTPException(
                status_code=422,
                detail=f"Field '{field}' cannot be null.",
            )

    if updates.get("is_active") is False and service.is_active and not force:
        upcoming = _count_upcoming_for_service(db, service_id)
        if upcoming > 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Service has {upcoming} upcoming appointment(s). "
                    "Pass ?force=true to deactivate anyway."
                ),
            )

    if not updates:
        return service

    for field, value in updates.items():
        setattr(service, field, value)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Service name already exists.",
        ) from exc

    db.refresh(service)
    return service


@router.delete("/{service_id}", status_code=status.HTTP_204_NO_CONTENT)
def deactivate_service(
    service_id: int,
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> Response:
    service = db.scalar(
        select(Service).where(Service.id == service_id).with_for_update()
    )
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Service not found.",
        )

    if service.is_active and not force:
        upcoming = _count_upcoming_for_service(db, service_id)
        if upcoming > 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Service has {upcoming} upcoming appointment(s). "
                    "Pass ?force=true to deactivate anyway."
                ),
            )

    service.is_active = False
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)