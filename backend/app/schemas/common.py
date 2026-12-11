"""Shared Pydantic response schemas."""

from pydantic import BaseModel


class PaginatedResponse[T](BaseModel):
    """Standard paginated list wrapper."""

    items: list[T]
    total: int
    limit: int
    offset: int


class HealthResponse(BaseModel):
    """Health check payload."""

    status: str
    database: str | None = None
    event_bus: str | None = None
    redis: str | None = None
