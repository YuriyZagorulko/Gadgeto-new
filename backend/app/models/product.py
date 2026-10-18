from enum import Enum
from sqlalchemy import Boolean, Column, DateTime, Enum as SAEnum, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import relationship
from app.models.base import Base

class ProductStatus(str, Enum):
    DRAFT = "draft"
    PUBLISHED = "published"
    HIDDEN = "hidden"
    ARCHIVED = "archived"

class Product(Base):
    __tablename__ = "products"
    legacy_id = Column(Integer, nullable=True, index=True)
    supplier_id = Column(Integer, ForeignKey("suppliers.id"), nullable=True)
    supplier_sku = Column(String(255), nullable=True, index=True)
    sku = Column(String(255), nullable=True, index=True)
    name = Column(String(500), nullable=False)
    name_manual = Column(Boolean, default=False, nullable=False)
    slug = Column(String(500), unique=True, nullable=False, index=True)
    description = Column(Text, nullable=True)
    description_manual = Column(Boolean, default=False, nullable=False)
    short_description = Column(Text, nullable=True)
    short_description_manual = Column(Boolean, default=False, nullable=False)
    seo_title = Column(Text, nullable=True)
    seo_title_manual = Column(Boolean, default=False, nullable=False)
    seo_description = Column(Text, nullable=True)
    seo_description_manual = Column(Boolean, default=False, nullable=False)
    focus_keyphrase = Column(Text, nullable=True)
    focus_keyphrase_manual = Column(Boolean, default=False, nullable=False)
    brand_id = Column(Integer, ForeignKey("brands.id"), nullable=True)
    price = Column(Integer, nullable=False, default=0)
    old_price = Column(Integer, nullable=True)
    currency = Column(String(3), default="UAH", nullable=False)
    stock_status = Column(String(50), default="in_stock")
    stock_qty = Column(Integer, default=0, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    is_visible = Column(Boolean, default=True, nullable=False)
    status = Column(SAEnum(ProductStatus), default=ProductStatus.DRAFT, nullable=False)
    meta_json = Column(Text, nullable=True)
    # Added by migration 007; declared here so imported DTO fields and ORM
    # consumers have one consistent product schema.
    barcode = Column(String(64), nullable=True)
    warehouse = Column(String(255), nullable=True)
    search_vector = Column(Text, nullable=True)
    imported_at = Column(DateTime, nullable=True)

    supplier = relationship("Supplier", back_populates="products")
    brand = relationship("Brand", back_populates="products")
    images = relationship("ProductImage", back_populates="product")
    categories = relationship("ProductCategory", back_populates="product")
    attributes = relationship("ProductAttribute", back_populates="product")
    order_items = relationship("OrderItem", back_populates="product")

    __table_args__ = (UniqueConstraint('supplier_id', 'supplier_sku', name='uq_product_supplier'),)

class ProductImage(Base):
    __tablename__ = "product_images"
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False)
    url = Column(String(1000), nullable=False)
    path = Column(String(500), nullable=True)
    alt = Column(String(255), nullable=True)
    sort_order = Column(Integer, default=0, nullable=False)
    is_primary = Column(Boolean, default=False, nullable=False)
    is_supplier_image = Column(Boolean, default=False, nullable=False)
    is_suppressed = Column(Boolean, default=False, nullable=False)
    checksum = Column(String(64), nullable=True)
    media_id = Column(Integer, nullable=True)
    supplier_sort_order = Column(Integer, nullable=True)
    product = relationship("Product", back_populates="images")

class ProductCategory(Base):
    __tablename__ = "product_categories"
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False)
    category_id = Column(Integer, ForeignKey("categories.id"), nullable=False)
    product = relationship("Product", back_populates="categories")
    category = relationship("Category", back_populates="products")
    __table_args__ = (UniqueConstraint('product_id', 'category_id', name='uq_product_category'),)

class ProductAttribute(Base):
    __tablename__ = "product_attributes"
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False)
    attribute_id = Column(Integer, ForeignKey("attributes.id"), nullable=False)
    attribute_value_id = Column(Integer, ForeignKey("attribute_values.id"), nullable=True)
    value_text = Column(String(500), nullable=True)
    product = relationship("Product", back_populates="attributes")
    attribute = relationship("Attribute", back_populates="product_attributes")
    attribute_value = relationship("AttributeValue", back_populates="product_attributes")
    # Identity is (product, attribute, value): a product may hold SEVERAL
    # distinct values for one attribute (e.g. a phone with a 200 Mп main and a
    # 10 Мп auxiliary camera, both -> "Роздільна здатність катери, Мп"), while
    # the same value can never be stored twice.  Two partial indexes are used
    # rather than one UNIQUE because attribute_value_id is nullable and
    # PostgreSQL treats NULLs as distinct in a plain UNIQUE constraint.
    # See migration 059.
    __table_args__ = (
        Index("uq_pa_product_attr_value", "product_id", "attribute_id",
              "attribute_value_id", unique=True,
              postgresql_where=text("attribute_value_id IS NOT NULL")),
        Index("uq_pa_product_attr_text", "product_id", "attribute_id",
              unique=True,
              postgresql_where=text("attribute_value_id IS NULL")),
    )


class ReviewStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class ProductReview(Base):
    """Customer review for a product.

    Supports two creation paths:
    - Admin-created reviews (author_name/author_email, no user_id)
    - Customer storefront submissions (user_id populated, status starts PENDING)
    """
    __tablename__ = "product_reviews"
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    author_name = Column(String(255), nullable=False)
    author_email = Column(String(255), nullable=True)
    rating = Column(Integer, nullable=False, default=5)
    content = Column(Text, nullable=True)
    status = Column(String(20), nullable=False, default='PENDING')
    moderated_at = Column(DateTime, nullable=True)
    moderated_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    product = relationship("Product", backref="reviews", foreign_keys=[product_id])
    user = relationship("User", foreign_keys=[user_id])
    moderator = relationship("User", foreign_keys=[moderated_by])


class ProductVariationGroup(Base):
    """Product variation group: a named set of products treated as variants."""

    __tablename__ = "product_variation_groups"
    __table_args__ = (
        Index("ix_product_variation_groups_main_variant_id", "main_variant_id"),
    )

    id = Column(Integer, primary_key=True)
    group_name = Column(String(255), nullable=False)
    main_variant_id = Column(
        Integer,
        ForeignKey("products.id", name="fk_product_variation_groups_main_variant_id_products", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(DateTime, nullable=False, server_default=text("NOW()"))
    updated_at = Column(DateTime, nullable=False, server_default=text("NOW()"))

    main_variant = relationship("Product", foreign_keys=[main_variant_id])


class ProductVariationGroupMember(Base):
    """Membership linking a product to a variation group with sort order.

    A product can belong to at most one group (UNIQUE on product_id).
    """

    __tablename__ = "product_variation_group_members"
    __table_args__ = (
        Index("ix_product_variation_group_members_group_id", "group_id"),
        Index("ix_product_variation_group_members_product_id", "product_id"),
        UniqueConstraint(
            "product_id", name="uq_product_variation_group_members_product_id"
        ),
    )

    id = Column(Integer, primary_key=True)
    group_id = Column(
        Integer,
        ForeignKey("product_variation_groups.id", name="fk_product_variation_group_members_group_id", ondelete="CASCADE"),
        nullable=False,
    )
    product_id = Column(
        Integer,
        ForeignKey("products.id", name="fk_product_variation_group_members_product_id", ondelete="CASCADE"),
        nullable=False,
    )
    sort_order = Column(Integer, nullable=False, server_default=text("0"))

    group = relationship("ProductVariationGroup", foreign_keys=[group_id])
    product = relationship("Product", foreign_keys=[product_id])

