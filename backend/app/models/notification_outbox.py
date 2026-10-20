"""Durable outbox for order admin notifications."""
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint

from app.models.base import Base


class OrderNotificationOutbox(Base):
    __tablename__ = "order_notification_outbox"
    __table_args__ = (
        UniqueConstraint("order_id", "event_type", name="uq_order_notification_outbox"),
    )

    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False, index=True)
    event_type = Column(String(50), nullable=False)
    status = Column(String(20), nullable=False, default="pending")
    next_attempt_at = Column(DateTime, nullable=False)
    attempt_count = Column(Integer, nullable=False, default=0)
    last_error = Column(Text, nullable=True)
