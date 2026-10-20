from datetime import datetime
from enum import Enum
from sqlalchemy import Boolean, Column, DateTime, Enum as SAEnum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship
from app.models.base import Base

class OrderStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    PAID = "paid"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"
    REFUNDED = "refunded"

class OrderChannel(str, Enum):
    """Canonical order-source discriminator (``orders.channel_code``).

    Mirrors ``channels.code`` for the marketplace channels.  ``WEBSITE`` is the
    Gadgeto storefront itself and is deliberately NOT a row in ``channels`` --
    it is the absence of a marketplace, not a fourth marketplace.
    """
    WEBSITE = "website"
    PROM = "prom"
    ROZETKA = "rozetka"


#: Internal statuses that represent a completed, countable sale.
#:
#: This is the SINGLE source of truth for "is this order revenue?" and is
#: imported by the marketplace sync engines and (later) the analytics layer.
#:
#: It is derived from the existing application convention, not invented:
#: ``app/api/admin/dashboard.py`` already computed revenue as
#: ``status IN ('PAID','SHIPPED','DELIVERED')`` before any marketplace sync
#: existed.  PENDING/PROCESSING are not money received, CANCELLED/REFUNDED are
#: not a sale.
SALE_STATUSES: tuple[str, ...] = (
    OrderStatus.PAID.name,
    OrderStatus.SHIPPED.name,
    OrderStatus.DELIVERED.name,
)

#: Statuses that positively cancel or reverse a sale.
NON_SALE_STATUSES: tuple[str, ...] = (
    OrderStatus.CANCELLED.name,
    OrderStatus.REFUNDED.name,
)


class Order(Base):
    __tablename__ = "orders"
    number = Column(String(50), unique=True, nullable=False)
    # Marketplace id used for idempotent re-sync. NULL for website orders, which
    # are the system of record for their own numbering.
    external_order_id = Column(String(100), nullable=True)
    channel_code = Column(
        SAEnum(
            OrderChannel,
            name="orderchannel",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=OrderChannel.WEBSITE,
        server_default="website",
    )
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    buyer_name = Column(String(255), nullable=False)
    email = Column(String(255), nullable=False)
    phone = Column(String(50), nullable=False)
    status = Column(SAEnum(OrderStatus), default=OrderStatus.PENDING, nullable=False)
    total_amount = Column(Integer, nullable=False)
    subtotal_amount = Column(Integer, nullable=False)
    shipping_amount = Column(Integer, default=0, nullable=False)
    payment_method = Column(String(50), nullable=True)
    payment_status = Column(String(50), default="pending")
    shipping_address_json = Column(Text, nullable=True)
    city_ref = Column(String(255), nullable=True)
    city_name = Column(String(255), nullable=True)
    warehouse_ref = Column(String(255), nullable=True)
    warehouse_number = Column(String(50), nullable=True)
    area_name = Column(String(255), nullable=True)
    delivery_address = Column(String(500), nullable=True)
    recipient_name = Column(String(255), nullable=True)
    notes = Column(Text, nullable=True)
    ip_address = Column(String(45), nullable=True)
    user_agent = Column(Text, nullable=True)
    # Lifecycle instants, populated ONLY when a marketplace actually exposes the
    # corresponding event. Never inferred from a status name -- see
    # migrations/versions/061_orders_marketplace_source.py.
    paid_at = Column(DateTime, nullable=True)
    delivered_at = Column(DateTime, nullable=True)
    # Traffic-source attribution (first-touch + latest/session).
    # All nullable: missing attribution must never break order creation.
    first_source = Column(String(100), nullable=True)
    first_medium = Column(String(100), nullable=True)
    first_campaign = Column(String(255), nullable=True)
    first_term = Column(String(255), nullable=True)
    first_content = Column(String(255), nullable=True)
    first_landing_page = Column(String(500), nullable=True)
    first_gclid = Column(String(255), nullable=True)
    last_source = Column(String(100), nullable=True)
    last_medium = Column(String(100), nullable=True)
    last_campaign = Column(String(255), nullable=True)
    last_term = Column(String(255), nullable=True)
    last_content = Column(String(255), nullable=True)
    last_landing_page = Column(String(500), nullable=True)
    last_gclid = Column(String(255), nullable=True)
    user = relationship("User", back_populates="orders")
    items = relationship("OrderItem", back_populates="order", cascade="all, delete-orphan")
    events = relationship("OrderEvent", back_populates="order", cascade="all, delete-orphan")
    payments = relationship("Payment", back_populates="order", cascade="all, delete-orphan")

class OrderItem(Base):
    __tablename__ = "order_items"
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=True)
    product_name = Column(String(500), nullable=False)
    product_sku = Column(String(255), nullable=True)
    qty = Column(Integer, default=1, nullable=False)
    # Historical sale price of ONE unit at the moment of sale, in kopiyky.
    # This -- never products.price -- is the only valid basis for revenue.
    price = Column(Integer, nullable=False)
    # Historical line total (qty * price, marketplace discounts included).
    total = Column(Integer, nullable=False)
    # The marketplace's own product/listing id, kept even when the line could
    # not be resolved to products.id so the item stays auditable/re-mappable.
    external_product_id = Column(String(255), nullable=True)
    order = relationship("Order", back_populates="items")
    product = relationship("Product")

class OrderEvent(Base):
    __tablename__ = "order_events"
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False)
    event = Column(String(100), nullable=False)
    actor = Column(String(50), nullable=True)
    payload_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    order = relationship("Order", back_populates="events")

class Payment(Base):
    __tablename__ = "payments"
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False)
    payment_id = Column(String(255), unique=True, nullable=False)
    liqpay_order_id = Column(String(255), nullable=True)
    status = Column(String(50), default="pending")
    amount = Column(Integer, nullable=False)
    currency = Column(String(3), default="UAH")
    card_mask = Column(String(20), nullable=True)
    card_type = Column(String(50), nullable=True)
    raw_callback_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    order = relationship("Order", back_populates="payments")

class ShippingAddress(Base):
    __tablename__ = "shipping_addresses"
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    name = Column(String(255), nullable=True)
    phone = Column(String(50), nullable=True)
    city = Column(String(255), nullable=True)
    city_ref = Column(String(255), nullable=True)
    warehouse = Column(String(255), nullable=True)
    warehouse_ref = Column(String(255), nullable=True)
    warehouse_number = Column(String(50), nullable=True)
    area_name = Column(String(255), nullable=True)
    address = Column(String(500), nullable=True)
    is_default = Column(Boolean, default=False, nullable=False)
    user = relationship("User", back_populates="shipping_addresses")
