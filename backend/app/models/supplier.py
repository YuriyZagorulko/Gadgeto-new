from datetime import datetime
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship
from app.models.base import Base

class Supplier(Base):
    __tablename__ = "suppliers"
    code = Column(String(50), unique=True, nullable=False)
    name = Column(String(255), nullable=False)
    config_json = Column(Text, nullable=True)
    enabled = Column(Boolean, default=True, nullable=False)
    products = relationship("Product", back_populates="supplier")
    supplier_categories = relationship("SupplierCategory", back_populates="supplier")
    supplier_attributes = relationship("SupplierAttribute", back_populates="supplier")
    import_jobs = relationship("ImportJob", back_populates="supplier")

class SupplierCategory(Base):
    __tablename__ = "supplier_categories"
    # Every category dictionary row belongs to exactly one supplier
    # (NOT NULL since migration 046 — no global category rows exist).
    supplier_id = Column(Integer, ForeignKey("suppliers.id"), nullable=False)
    external_id = Column(String(255), nullable=True, index=True)
    parent_external_id = Column(String(255), nullable=True, index=True)
    supplier_name = Column(String(500), nullable=False, index=True)
    is_removed = Column(Boolean, default=False, nullable=False)
    supplier = relationship("Supplier", back_populates="supplier_categories")
    category_mappings = relationship("CategoryMapping", back_populates="supplier_category")

class SupplierAttribute(Base):
    __tablename__ = "supplier_attributes"
    supplier_id = Column(Integer, ForeignKey("suppliers.id"), nullable=False)
    external_id = Column(String(255), nullable=True, index=True)
    supplier_name = Column(String(500), nullable=False, index=True)
    is_removed = Column(Boolean, default=False, nullable=False)
    supplier = relationship("Supplier", back_populates="supplier_attributes")
    attribute_mappings = relationship("AttributeMapping", back_populates="supplier_attribute")
    supplier_attribute_values = relationship("SupplierAttributeValue", back_populates="supplier_attribute")

class SupplierAttributeValue(Base):
    __tablename__ = "supplier_attribute_values"
    supplier_attribute_id = Column(Integer, ForeignKey("supplier_attributes.id"), nullable=False)
    external_id = Column(String(255), nullable=True, index=True)
    supplier_value = Column(String(500), nullable=False, index=True)
    is_removed = Column(Boolean, default=False, nullable=False)
    supplier_attribute = relationship("SupplierAttribute", back_populates="supplier_attribute_values")
    attribute_value_mappings = relationship("AttributeValueMapping", back_populates="supplier_attribute_value")

class SupplierProduct(Base):
    __tablename__ = "supplier_products"
    supplier_id = Column(Integer, ForeignKey("suppliers.id"), nullable=False)
    supplier_sku = Column(String(255), nullable=False, index=True)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=True)
    raw_json = Column(Text, nullable=True)
    last_price = Column(Integer, nullable=True)
    last_stock = Column(Integer, nullable=True)
    last_seen_at = Column(DateTime, nullable=True)
    is_removed_from_feed = Column(Boolean, default=False, nullable=False)
    # Supplier snapshot for protected content fields (migration 050).
    # Last values received from the supplier feed; products.* holds the
    # effective value, products.<field>_manual marks manual overrides.
    name = Column(String(500), nullable=True)
    description = Column(Text, nullable=True)
    short_description = Column(Text, nullable=True)
    seo_title = Column(Text, nullable=True)
    seo_description = Column(Text, nullable=True)
    focus_keyphrase = Column(Text, nullable=True)
    last_import_job_id = Column(Integer, nullable=True)
    purchase_cost_usd = Column(Numeric(14, 4), nullable=True)
    source_purchase_amount = Column(Numeric(14, 4), nullable=True)
    source_purchase_currency = Column(String(3), nullable=True)
    purchase_usd_rate = Column(Numeric(14, 6), nullable=True)
    purchase_cost_recorded_at = Column(DateTime, nullable=True)
    purchase_cost_status = Column(String(20), nullable=True)
    purchase_cost_source = Column(String(64), nullable=True)
    purchase_cost_unconfirmed_reason = Column(String(64), nullable=True)
    supplier = relationship("Supplier")
    product = relationship("Product")
    __table_args__ = (UniqueConstraint('supplier_id', 'supplier_sku'),)
