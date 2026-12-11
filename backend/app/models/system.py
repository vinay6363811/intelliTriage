"""System foundation probe model for verifying PostgreSQL read/write persistence."""

from datetime import datetime

from sqlalchemy import DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPrimaryKeyMixin


class FoundationCheck(Base, UUIDPrimaryKeyMixin):
    """Stores synthetic health verification records to prove PostgreSQL read/write."""

    __tablename__ = "foundation_checks"

    probe_key: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ok")
    message: Mapped[str] = mapped_column(String(255), nullable=False)
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
