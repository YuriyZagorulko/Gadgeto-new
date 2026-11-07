"""One executed storefront search. Append-only; no shopper identity."""
from sqlalchemy import Column, DateTime, Index, String

from app.models.base import Base


class SearchEvent(Base):
    __tablename__ = "search_events"
    __table_args__ = (
        Index("ix_search_events_created_at", "created_at"),
        Index(
            "ix_search_events_normalized_created",
            "query_normalized",
            "created_at",
        ),
    )

    query_text = Column(String(200), nullable=False)
    query_normalized = Column(String(200), nullable=False)
    source = Column(String(32), nullable=False)
    # Inherited created_at / updated_at stay naive timestamps, matching Base.
    # Inserts use NOW() so both columns are set without an ORM session.
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)
