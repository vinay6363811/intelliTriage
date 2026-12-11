"""Operational analytics and audit log endpoints."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantContext, get_tenant_context, require_tenant_roles
from app.db.session import get_db
from app.models.notification import AuditLog
from app.schemas.common import PaginatedResponse
from app.schemas.push import AnalyticsSummaryOut, AuditLogOut
from app.services.analytics_service import get_analytics_summary

router = APIRouter(tags=["analytics"])


@router.get("/analytics/summary", response_model=AnalyticsSummaryOut)
async def analytics_summary(
    window_hours: int = Query(default=24, ge=1, le=720),
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> AnalyticsSummaryOut:
    return await get_analytics_summary(
        db,
        window_hours=window_hours,
        organization_id=tenant.organization_id,
    )


@router.get("/audit-logs", response_model=PaginatedResponse[AuditLogOut])
async def list_audit_logs(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[AuditLogOut]:
    total = int(
        (
            await db.execute(
                select(func.count(AuditLog.id)).where(
                    AuditLog.organization_id == tenant.organization_id
                )
            )
        ).scalar_one()
    )
    res = await db.execute(
        select(AuditLog)
        .where(AuditLog.organization_id == tenant.organization_id)
        .order_by(AuditLog.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    items = [AuditLogOut.model_validate(row) for row in res.scalars().all()]
    return PaginatedResponse(items=items, total=total, limit=limit, offset=offset)
