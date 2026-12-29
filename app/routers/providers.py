from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.models.availability_rule import AvailabilityRule
from app.models.provider import Provider
from app.models.provider_service import ProviderService
from app.models.service import Service
from app.models.user import User, UserRole
from app.schemas.provider import (
    AvailabilityRuleCreate,
    AvailabilityRuleRead,
    ProviderCreate,
    ProviderRead,
    ProviderServiceRead,
    ProviderUpdate,
)
from app.schemas.service import ServiceRead

router = APIRouter(prefix="/providers", tags=["providers"])


def _get_provider_or_404(db: Session, provider_id: int) -> Provider:
    provider = db.get(Provider, provider_id)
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
    user = db.get(User, provider_in.user_id)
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
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Provider profile already exists for this user.",
        )

    db.refresh(provider)
    return provider


@router.patch("/{provider_id}", response_model=ProviderRead)
def update_provider(
    provider_id: int,
    provider_in: ProviderUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Provider:
    provider = _get_provider_or_404(db, provider_id)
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
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> Response:
    provider = _get_provider_or_404(db, provider_id)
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

    service = db.get(Service, service_id)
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
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Provider already offers this service.",
        )

    db.refresh(link)
    return link


@router.delete(
    "/{provider_id}/services/{service_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_service_from_provider(
    provider_id: int,
    service_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    provider = _get_provider_or_404(db, provider_id)
    _ensure_admin_or_owner(provider, current_user)

    link = db.get(
        ProviderService, {"provider_id": provider_id, "service_id": service_id}
    )
    if link is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Service link not found for this provider.",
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
    db.commit()
    db.refresh(rule)
    return rule


@router.delete(
    "/{provider_id}/availability/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def deactivate_availability_rule(
    provider_id: int,
    rule_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    provider = _get_provider_or_404(db, provider_id)
    _ensure_admin_or_owner(provider, current_user)

    rule = db.get(AvailabilityRule, rule_id)
    if rule is None or rule.provider_id != provider_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Availability rule not found for this provider.",
        )

    rule.is_active = False
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)