"""Tracks admin notification deliveries for idempotency."""
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, UniqueConstraint

from app.models.base import Base


class OrderNotificationDelivery(Base):
    __tablename__ = "order_notification_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "order_id",
            "event_type",
            "recipient_email",
            name="uq_order_notification_delivery",
        ),
    )

    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False, index=True)
    event_type = Column(String(50), nullable=False)
    recipient_email = Column(String(255), nullable=False)
    status = Column(String(20), nullable=False, default="sent")
    claimed_at = Column(DateTime, nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)
