"""048: Remove internal attributes.is_global, populate category_attributes."""
from alembic import op
from sqlalchemy import text
revision = '048_remove_internal_is_global'
down_revision = '047_supplier_scoped_attributes'

def upgrade():
    bind = op.get_bind()
    before = _c(bind, "SELECT count(*) FROM category_attributes")
    before_global = _c(bind, "SELECT count(*) FROM attributes WHERE is_global = TRUE")
    
    bind.execute(text("""
        INSERT INTO category_attributes (category_id, attribute_id, created_at, updated_at)
        SELECT DISTINCT pc.category_id, pa.attribute_id, NOW(), NOW()
        FROM attributes a
        JOIN product_attributes pa ON pa.attribute_id = a.id
        JOIN product_categories pc ON pc.product_id = pa.product_id
        WHERE a.is_global = TRUE
          AND NOT EXISTS (
              SELECT 1 FROM category_attributes ca
              WHERE ca.attribute_id = a.id AND ca.category_id = pc.category_id
          )
        ON CONFLICT (category_id, attribute_id) DO NOTHING
    """))
    created = _c(bind, "SELECT count(*) FROM category_attributes") - before
    
    # Fix: Яскравiсть дисплея (is_global=FALSE but no categories)
    bind.execute(text("""
        INSERT INTO category_attributes (category_id, attribute_id, created_at, updated_at)
        SELECT DISTINCT pc.category_id, pa.attribute_id, NOW(), NOW()
        FROM attributes a
        JOIN product_attributes pa ON pa.attribute_id = a.id
        JOIN product_categories pc ON pc.product_id = pa.product_id
        WHERE a.id = 358
          AND NOT EXISTS (
              SELECT 1 FROM category_attributes ca
              WHERE ca.attribute_id = a.id AND ca.category_id = pc.category_id
          )
        ON CONFLICT (category_id, attribute_id) DO NOTHING
    """))
    
    op.drop_column('attributes', 'is_global')
    
    after = _c(bind, "SELECT count(*) FROM category_attributes")
    print(f"[048] category_attributes: {before} -> {after} (+{created}); is_global dropped")

def downgrade():
    bind = op.get_bind()
    op.add_column('attributes', text('is_global'))
    bind.execute(text("UPDATE attributes SET is_global = TRUE"))
    bind.execute(text("ALTER TABLE attributes ALTER COLUMN is_global SET NOT NULL"))
    print("[048] downgraded")

def _c(bind, sql):
    return bind.execute(text(sql)).scalar() or 0
