"""047: Strictly supplier-specific attributes."""
from alembic import op
from sqlalchemy import text
revision = '047_supplier_scoped_attributes'
down_revision = '046_supplier_scoped_category_mappings'

def upgrade():
    bind = op.get_bind()
    # Record before counts
    bg = _c(bind, "SELECT count(*) FROM supplier_attributes WHERE supplier_id IS NULL")
    bs = _c(bind, "SELECT count(*) FROM supplier_attributes WHERE supplier_id IS NOT NULL")
    bm = _c(bind, "SELECT count(*) FROM attribute_mappings")
    bv = _c(bind, "SELECT count(*) FROM supplier_attribute_values")
    ba = _c(bind, "SELECT count(*) FROM attribute_value_mappings")
    # Execute the PL/pgSQL migration script
    bind.execute(text(MIGRATE_SQL))
    # Drop legacy indexes
    bind.execute(text("DROP INDEX IF EXISTS uq_supplier_attributes_global_name"))
    bind.execute(text("DROP INDEX IF EXISTS uq_supplier_attributes_global_external_id"))
    # Make supplier_id NOT NULL
    bind.execute(text("ALTER TABLE supplier_attributes ALTER COLUMN supplier_id SET NOT NULL"))
    # Post counts
    ag = _c(bind, "SELECT count(*) FROM supplier_attributes WHERE supplier_id IS NULL")
    a = _c(bind, "SELECT count(*) FROM supplier_attributes")
    am = _c(bind, "SELECT count(*) FROM attribute_mappings")
    av = _c(bind, "SELECT count(*) FROM supplier_attribute_values")
    aa = _c(bind, "SELECT count(*) FROM attribute_value_mappings")
    print(f"[047] {bg} global + {bs} specific -> {ag} global + {a-ag} specific. Mappings: {bm}->{am}. Vals: {bv}->{av}. ValMaps: {ba}->{aa}")

def downgrade():
    bind = op.get_bind()
    bind.execute(text("ALTER TABLE supplier_attributes ALTER COLUMN supplier_id DROP NOT NULL"))
    bind.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_supplier_attributes_global_name ON supplier_attributes (supplier_name) WHERE supplier_id IS NULL"))
    bind.execute(text("INSERT INTO supplier_attributes (supplier_id, supplier_name, is_removed, created_at, updated_at) SELECT DISTINCT NULL::integer, ss.supplier_name, FALSE, NOW(), NOW() FROM supplier_attributes ss WHERE ss.supplier_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM supplier_attributes g WHERE g.supplier_id IS NULL AND g.supplier_name = ss.supplier_name)"))
    bind.execute(text("UPDATE attribute_mappings m SET supplier_attribute_id = g.id FROM supplier_attributes ss JOIN supplier_attributes g ON g.supplier_name = ss.supplier_name AND g.supplier_id IS NULL WHERE m.supplier_attribute_id = ss.id"))
    print("[047] downgraded")

def _c(bind, sql):
    return bind.execute(text(sql)).scalar() or 0

MIGRATE_SQL = """
DO $$
DECLARE
    gid INT; sid INT; gsa_id INT; ssa_id INT; gname TEXT; cnt INT;
BEGIN
    -- Create mapping of global -> specific supplier_attributes by name
    CREATE TEMP TABLE _gs_map ON COMMIT DROP AS
    SELECT g.id AS gid, ss.id AS sid, g.supplier_name AS gname
    FROM supplier_attributes g
    JOIN supplier_attributes ss ON ss.supplier_name = g.supplier_name AND ss.supplier_id IS NOT NULL AND g.supplier_id IS NULL;
    
    -- Phase A: Delete attribute_mappings from global rows that duplicate specific mappings
    DELETE FROM attribute_mappings m
    WHERE EXISTS (
        SELECT 1 FROM _gs_map gs
        JOIN attribute_mappings m2 ON m2.supplier_attribute_id = gs.sid
            AND (m2.category_id IS NOT DISTINCT FROM m.category_id)
        WHERE m.supplier_attribute_id = gs.gid
    );
    GET DIAGNOSTICS cnt = ROW_COUNT;
    RAISE NOTICE 'Deleted % duplicate attribute_mappings', cnt;
    
    -- Phase B: Re-point remaining attribute_mappings from global to specific
    UPDATE attribute_mappings m SET supplier_attribute_id = gs.sid, updated_at = NOW()
    FROM _gs_map gs
    WHERE m.supplier_attribute_id = gs.gid;
    GET DIAGNOSTICS cnt = ROW_COUNT;
    RAISE NOTICE 'Repointed % attribute_mappings', cnt;
    
    -- Phase C: Handle supplier_attribute_values
    -- For each global value, if a matching value exists in specific: delete value_mappings then value
    -- Otherwise: repoint the value to the specific supplier_attribute
    FOR gid, sid, gsa_id, ssa_id, gname IN
        SELECT gs.gid, gs.sid, gs.gid, gs.sid, gs.gname
        FROM _gs_map gs
    LOOP
        -- Delete value_mappings that point to specific-side values (they'll be replaced)
        DELETE FROM attribute_value_mappings WHERE supplier_attribute_value_id IN (
            SELECT sav_target.id FROM supplier_attribute_values sav_target
            WHERE sav_target.supplier_attribute_id = ssa_id
        );
        -- Re-point value_mappings from global values to matching specific values
        UPDATE attribute_value_mappings avm SET supplier_attribute_value_id = sav_target.id
        FROM supplier_attribute_values sav
        JOIN supplier_attribute_values sav_target ON sav_target.supplier_attribute_id = ssa_id
            AND sav_target.supplier_value = sav.supplier_value
        WHERE avm.supplier_attribute_value_id = sav.id AND sav.supplier_attribute_id = gsa_id;
        -- Delete global values that have a match in specific
        DELETE FROM supplier_attribute_values sav
        USING supplier_attribute_values sav_target
        WHERE sav.supplier_attribute_id = gsa_id
          AND sav_target.supplier_attribute_id = ssa_id
          AND sav_target.supplier_value = sav.supplier_value;
        -- Re-point remaining (unique) global values to specific
        UPDATE supplier_attribute_values SET supplier_attribute_id = ssa_id
        WHERE supplier_attribute_id = gsa_id;
    END LOOP;
    
    -- Phase D: Delete orphaned global rows (no mappings, no values)
    DELETE FROM supplier_attributes WHERE id IN (
        SELECT gs.gid FROM _gs_map gs
        WHERE NOT EXISTS (SELECT 1 FROM attribute_mappings WHERE supplier_attribute_id = gs.gid)
          AND NOT EXISTS (SELECT 1 FROM supplier_attribute_values WHERE supplier_attribute_id = gs.gid)
    );
    GET DIAGNOSTICS cnt = ROW_COUNT;
    RAISE NOTICE 'Deleted % orphaned global rows', cnt;
    
    -- Phase E: Assign remaining NULL supplier_id rows to DC-Link (supplier_id=2)
    UPDATE supplier_attributes SET supplier_id = 2 WHERE supplier_id IS NULL;
    GET DIAGNOSTICS cnt = ROW_COUNT;
    RAISE NOTICE 'Assigned % unique-named rows to DC-Link', cnt;
END $$;
"""
