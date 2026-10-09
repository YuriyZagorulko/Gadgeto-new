"""Marketplace mapping remediation — consolidated migration.

Consolidates the following previously standalone revisions (063–066):
  063  Prom.ua category mapping remediation
  064  Create channel_category_fallback_policies table
  065  Populate fallback policies from audit data
  066  Rozetka category mapping remediation (8 confirmed corrections)

Revision ID: 063_marketplace_mapping_remediation
Revises: 062_orders_backfill_run_type
Create Date: 2026-10-09
"""

from __future__ import annotations
from alembic import op
from sqlalchemy import text as _text
import sqlalchemy as sa

revision = "063_marketplace_mapping_remediation"
down_revision = "062_orders_backfill_run_type"
branch_labels = None
depends_on = None

PROM_CHANNEL_ID = 2
ROZETKA_CHANNEL_ID = 1

# ── Prom.ua constants ─────────────────────────────────────────────
PRECONDITIONS = {875: (108, "2035"), 894: (20, "2035"), 927: (31, "144117055"),
                 930: (75, "144117055"), 1009: (150, "2037")}
REUSE_PRECONDITIONS = {904: "2035", 1507: None, 1369: None}
REQUIRED_PARENTS = (234, 1375)
REQUIRED_FREE_SLUGS = ("aerogryli", "morozylni-kamery", "shiny-vantazhni")

NEW_CATEGORIES = (
    ("Аерогрилі", "aerogryli", 234, (131412,), "64310", "аерогрилі", 15.05),
    ("Морозильні камери", "morozylni-kamery", 234,
     (131271, 131324, 131374, 131397, 131409, 131423, 131557, 131564,
      131614, 131615, 131635, 135279, 135282, 135314, 139002),
     "62701", "морозильні камери", 9.58),
    ("Шини вантажні", "shiny-vantazhni", 1375,
     (131005, 131006, 131007, 131008, 131009, 131010, 131011, 131013,
      131014, 131015, 131016, 131017, 131018, 131025, 131026, 131027,
      131028, 131029, 131030, 131031, 131032),
     "801228", "вантажні шини", 6.60),
)

MOVE_TO_EXISTING = (
    (894, 904, (126844, 127259, 127269, 127270, 127271)),
    (927, 1507, (131069, 131136, 131141, 131368, 131464, 131595,
                 131629, 131677, 131725)),
    (930, 1369,
     (137869, 137870, 160748, 160749, 160750, 160751, 160772, 160773,
      160775, 160806, 160807, 160808, 161661, 161679, 161680, 161682,
      161699, 161700, 161702, 162087, 162088, 162089, 162094, 162095,
      162120, 162121, 162130, 162131, 162797, 162798, 162819, 162820,
      162822, 162839, 162840, 162841, 162842, 162864, 162865, 162866,
      162884, 162885, 162886, 165745, 165753, 165754, 166880, 166881,
      166925, 167825, 167826)),
)

KEEP_REMAP = {
    875: ("6300424", "мультипечі", 15.65),
    927: ("63006", "відпарювачі для одягу", 15.18),
    930: ("63023", "роботи-пилососи", 12.83),
    1009: ("341005", "автомобільні оливи і мастила, загальне", 25.00),
}
REUSE_TARGETS = {
    904: ("64311", "йогуртниці, морозивниці", 12.55),
    1507: ("63020", "машинки для видалення ковтунців з одягу", 15.54),
    1369: ("2614", "конструктори", 19.67),
}
EMPTY_CATEGORIES = (894,)
NO_SAFE_CATEGORY = {863: ("1012", 2), 920: ("144117055", 2)}
_ORIGINAL_MAPPINGS = {
    875: ("2035", "Кухонна техніка"),
    894: ("2035", "Кухонна техніка"),
    904: ("2035", "Кухонна техніка"),
    927: ("144117055", "Корневая группа"),
    930: ("144117055", "Корневая группа"),
    1009: ("2037", "Інструменти"),
    863: ("1012", None),
    920: ("144117055", None),
}

# ── Rozetka constants ────────────────────────────────────────────
ROZETKA_CURRENT_MAPPINGS = {968: "80009", 899: "80179", 934: "80119",
                             982: "80059", 1040: "80181", 939: "80119",
                             812: "80186", 224: "80256"}
ROZETKA_TARGET_MAPPINGS = {968: "80037", 899: "80125", 934: "80108",
                            982: "90423", 1040: "80124", 939: "152564",
                            812: "4671531", 224: "80004"}

# ── Helpers ───────────────────────────────────────────────────────

def _scalar(conn, sql, params=None):
    row = conn.execute(_text(sql), params or {}).fetchone()
    return row[0] if row is not None else None

def _fail(msg):
    raise RuntimeError("[063_marketplace_mapping_remediation] " + msg)

def _upsert_mapping(conn, icid, eid, ename, conf):
    for sql in [
        "UPDATE channel_category_mappings SET external_category_id=:e,"
        " external_category_name=:n, status='accepted',"
        " source='prom_map_remediation', confidence=:c,"
        " updated_at=now()"
        " WHERE channel_id=2 AND internal_category_id=:i",
        "INSERT INTO channel_category_mappings"
        " (channel_id, internal_category_id, external_category_id,"
        " external_category_name, status, source, confidence,"
        " created_at, updated_at)"
        " SELECT 2, :i, :e, :n, 'accepted',"
        " 'prom_map_remediation', :c, now(), now()"
        " WHERE NOT EXISTS (SELECT 1 FROM channel_category_mappings"
        " WHERE channel_id=2 AND internal_category_id=:i)",
    ]:
        conn.execute(_text(sql), {"i": icid, "e": eid, "n": ename, "c": conf})

def _clear_mapping(conn, icid):
    conn.execute(_text(
        "UPDATE channel_category_mappings"
        " SET external_category_id=NULL, external_category_name=NULL,"
        " status='proposed', source='prom_map_remediation',"
        " confidence=NULL, updated_at=now()"
        " WHERE channel_id=2 AND internal_category_id=:i"
    ), {"i": icid})

def _move_products(conn, pids, src, tgt):
    for pid in pids:
        conn.execute(_text("DELETE FROM product_categories"
                           " WHERE product_id=:p AND category_id=:c"),
                     {"p": pid, "c": src})
        conn.execute(_text("INSERT INTO product_categories"
                           " (product_id, category_id, created_at, updated_at)"
                           " VALUES (:p, :c, now(), now())"),
                     {"p": pid, "c": tgt})

def _refresh_counts(conn, cids):
    for c in cids:
        conn.execute(_text(
            "UPDATE categories SET product_count=agg.cnt, updated_at=now()"
            " FROM (SELECT count(*) AS cnt FROM product_categories"
            " WHERE category_id=:c) agg WHERE id=:c"
        ), {"c": c})

def _upsert_policy(conn, ch, cid, pct, r, n, a):
    conn.execute(_text(
        "INSERT INTO channel_category_fallback_policies"
        " (channel_id, internal_category_id, fallback_percent,"
        " reason, note, audit_reference)"
        " VALUES (:ch, :c, :p, :r, :n, :a)"
        " ON CONFLICT (channel_id, internal_category_id) DO UPDATE"
        " SET fallback_percent=EXCLUDED.fallback_percent,"
        " reason=EXCLUDED.reason, note=EXCLUDED.note,"
        " audit_reference=EXCLUDED.audit_reference, updated_at=NOW()"
    ), {"ch": ch, "c": cid, "p": pct, "r": r, "n": n, "a": a})

# ── Fallback policy data ──────────────────────────────────────────
# 3a. Rozetka active policies
_ROZETKA_POLICIES = [
    (1, 810, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 94, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 77, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 988, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 987, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 135, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 27, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 110, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 990, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 1015, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 131, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 1001, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 126, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 26, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 139, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 868, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 37, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 884, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 1017, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 95, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 882, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 52, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 834, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 896, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 96, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 98, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 140, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 888, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 914, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 811, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 133, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 45, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 230, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 900, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 99, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 68, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 890, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 119, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 79, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 905, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 1339, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 1, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 40, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 54, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 55, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 56, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 57, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 83, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 105, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 129, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 148, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 214, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 218, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 781, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 799, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 804, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 908, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 910, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 917, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 928, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 973, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 978, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 999, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 1043, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 1044, 30.0, "MEDIUM_CONFIDENCE", "audit confidence MEDIUM; no confirmed target", "rozetka_mapping_full_reaudit.csv"),
    (1, 1024, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Аксесуари для волосся' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 911, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Аксесуари для волосся' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 849, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Спортивні товари' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 1007, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Автомобільні диски' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 838, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Настільні ігри' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 966, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Ігрові килимки' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 1331, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Аксесуари для волосся' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 1338, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Кріплення для ТВ і моніторів' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 986, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Автомобільні диски' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 847, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Посуд для чаю та кави' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 992, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Аксесуари для волосся' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 955, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Оптичні прилади' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 964, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Планшети' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 825, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Морозильні камери' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 866, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Мікрофонні аксесуари' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 788, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Мікрофонні аксесуари' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 796, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Для найменших' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 802, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Для найменших' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 980, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Товари для реабілітації' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 1046, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target 'Аксесуари для волосся' rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 977, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 1020, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 1002, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 997, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 101, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 112, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 41, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 108, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 22, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 23, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 8, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 879, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 154, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 7, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
]

# 3b. NO_SAFE_CATEGORY
_ROZETKA_NO_SAFE = [
    779,
    783,
    784,
    785,
    786,
    787,
    789,
    790,
    792,
    793,
    794,
    795,
    798,
    801,
    803,
    805,
    807,
    808,
    813,
    816,
    817,
    824,
    827,
    828,
    830,
    831,
    832,
    833,
    835,
    837,
    839,
    843,
    845,
    848,
    850,
    851,
    852,
    858,
    860,
    862,
    863,
    871,
    873,
    916,
    918,
    919,
    920,
    921,
    922,
    923,
    930,
    936,
    937,
    938,
    940,
    941,
    943,
    944,
    945,
    946,
    947,
    948,
    949,
    951,
    953,
    954,
    956,
    957,
    958,
    960,
    962,
    963,
    965,
    976,
    983,
    984,
    993,
    994,
    1008,
    1009,
    1023,
    1037,
    1047,
    1048,
    1332,
    1337
]

# 3c. WRONG_MAPPING_UNRESOLVED
_ROZETKA_WRONG_UNRESOLVED = [
    (1, 1024, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 911, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 849, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 1007, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 838, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 966, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 1331, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 1338, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 986, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 847, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 992, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 955, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 964, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 825, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 866, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 788, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 796, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 802, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 980, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
    (1, 1046, 30.0, "WRONG_MAPPING_UNRESOLVED", "current mapping wrong; automated target rejected on semantic review", "rozetka_mapping_full_reaudit.csv"),
]

# 3d. SPLIT_REQUIRED
_ROZETKA_SPLIT_REQUIRED = [
    (1, 101, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 112, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 41, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 108, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 22, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 23, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 8, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 154, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 7, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 977, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 1020, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 1002, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 997, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
    (1, 879, 30.0, "SPLIT_REQUIRED", "mixed internal category; split not yet applied", "rozetka_mapping_full_reaudit.csv"),
]

# 3e. Prom.ua active policies (25%)
_PROM_POLICIES = [
    (2, 37, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended настільні комп'ютери not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 126, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended офісний та поліграфічний папір not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 812, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended портативні колонки not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 826, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended фотоальбоми not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 830, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended стельові світильники not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 836, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended каструлі not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 855, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended ємності для зберігання харчових продуктів not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 864, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended кавники та заварювальні чайники not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 873, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended засоби від комах not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 884, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended електричні грилі та барбекю not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 919, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended квадрокоптери not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 930, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended роботи-пилососи not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 932, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended електричні подовжувачі not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 947, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended прилади для укладання волосся not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 1001, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended будівельні рівні not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 1011, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended електричні гайковерти not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 1016, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended струбцини і затискачі not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 1324, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended кріплення та ліфти для побутової, цифрової техніки not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 209, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended gps-навігатори not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 210, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended скарбнички not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 226, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended монітори not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 931, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended вентилятори not auto-applied", "prom_category_mapping_full_reaudit.csv"),
    (2, 974, 25.0, "MEDIUM_CONFIDENCE", "mixed/uncertain; recommended кронштейни not auto-applied", "prom_category_mapping_full_reaudit.csv"),
]

# 3f. ACCEPTED_ROZETKA_MAPPING (audit-only)
_ACCEPTED_ROZETKA_MAPPING = [
    (1, 782, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 637", "rz_changes.json"),
    (1, 968, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 420", "rz_changes.json"),
    (1, 899, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 411", "rz_changes.json"),
    (1, 934, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 334", "rz_changes.json"),
    (1, 982, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 300", "rz_changes.json"),
    (1, 1040, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 222", "rz_changes.json"),
    (1, 939, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 217", "rz_changes.json"),
    (1, 812, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 170", "rz_changes.json"),
    (1, 907, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 155", "rz_changes.json"),
    (1, 224, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 131", "rz_changes.json"),
    (1, 13, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 111", "rz_changes.json"),
    (1, 814, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 92", "rz_changes.json"),
    (1, 979, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 89", "rz_changes.json"),
    (1, 961, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 83", "rz_changes.json"),
    (1, 1324, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 77", "rz_changes.json"),
    (1, 925, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 70", "rz_changes.json"),
    (1, 935, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 68", "rz_changes.json"),
    (1, 1335, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 65", "rz_changes.json"),
    (1, 950, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 62", "rz_changes.json"),
    (1, 1039, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 53", "rz_changes.json"),
    (1, 791, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 40", "rz_changes.json"),
    (1, 971, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 35", "rz_changes.json"),
    (1, 800, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 33", "rz_changes.json"),
    (1, 1343, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 20", "rz_changes.json"),
    (1, 926, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 16", "rz_changes.json"),
    (1, 815, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 14", "rz_changes.json"),
    (1, 823, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 7", "rz_changes.json"),
    (1, 820, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 6", "rz_changes.json"),
    (1, 959, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 5", "rz_changes.json"),
    (1, 972, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 5", "rz_changes.json"),
    (1, 822, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 4", "rz_changes.json"),
    (1, 975, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 4", "rz_changes.json"),
    (1, 981, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 1", "rz_changes.json"),
    (1, 217, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 0", "rz_changes.json"),
    (1, 240, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 0", "rz_changes.json"),
    (1, 780, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 0", "rz_changes.json"),
    (1, 806, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 0", "rz_changes.json"),
    (1, 931, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 0", "rz_changes.json"),
    (1, 942, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 0", "rz_changes.json"),
    (1, 967, 30.0, "ACCEPTED_ROZETKA_MAPPING", "accepted rozetka mapping change; product count 0", "rz_changes.json"),
]

# ── Precondition checks ────────────────────────────────────────────

def _planned_product_moves():
    """Product IDs this migration moves, grouped by source category."""
    by_src: dict[int, set[int]] = {}
    for src, _tgt, pids in MOVE_TO_EXISTING:
        by_src.setdefault(src, set()).update(pids)
    for (_name, _slug, _parent, pids, *_rest), src in zip(
        NEW_CATEGORIES, (875, 894, 1009),
    ):
        by_src.setdefault(src, set()).update(pids)
    return by_src


def _check_category_mapping(conn, channel_id: int, cid: int, expected_ext: str | None):
    row = conn.execute(_text("SELECT name FROM categories WHERE id=:c"), {"c": cid}).fetchone()
    if row is None:
        _fail(f"category {cid} not found")
    got = conn.execute(_text(
        "SELECT external_category_id FROM channel_category_mappings"
        " WHERE channel_id=:ch AND internal_category_id=:c"
    ), {"ch": channel_id, "c": cid}).scalar()
    if got != expected_ext:
        _fail(f"cat {cid} ({row[0]}) maps to {got!r}, expected {expected_ext!r}")


def _check_move_products(conn, by_src: dict[int, set[int]]):
    """Each listed product must exist and be linked only to its source category."""
    for src, pids in by_src.items():
        for pid in pids:
            links = _scalar(conn, "SELECT count(*) FROM product_categories WHERE product_id=:p", {"p": pid})
            linked = _scalar(
                conn,
                "SELECT count(*) FROM product_categories"
                " WHERE product_id=:p AND category_id=:c",
                {"p": pid, "c": src},
            )
            if links != 1 or linked != 1:
                _fail(f"product {pid} has {links} links ({linked} to src {src})")


def _check_preconditions(conn):
    """Abort unless invariants required for DML hold (not brittle audit counts).

    Exact product totals (e.g. 108 in category 875) were audit snapshots only.
    This migration moves explicit product IDs and remaps categories; extra
    products in a source category do not invalidate the remediation.
    """
    ch_p = _scalar(conn, "SELECT id FROM channels WHERE code='prom'")
    if ch_p != 2:
        _fail(f"prom channel id is {ch_p!r}")
    ai = _scalar(conn, "SELECT count(*) FROM prom_pricing_imports WHERE is_active=true")
    if not ai:
        _fail("no active prom_pricing_imports")
    wanted = {KEEP_REMAP[c][0] for c in KEEP_REMAP}
    wanted |= {REUSE_TARGETS[c][0] for c in REUSE_TARGETS}
    wanted |= {nc[4] for nc in NEW_CATEGORIES}
    for pid in sorted(wanted):
        cnt = _scalar(conn,
            "SELECT count(*) FROM prom_category_pricing_rules r"
            " JOIN prom_pricing_imports i ON i.id=r.import_id"
            " WHERE i.is_active=true AND r.external_category_id=:p",
            {"p": pid})
        if cnt != 1:
            _fail(f"prom cat {pid!r} has {cnt} active rules")
    for cid, (_ep, ee) in PRECONDITIONS.items():
        _check_category_mapping(conn, PROM_CHANNEL_ID, cid, ee)
    _check_move_products(conn, _planned_product_moves())
    for cid, ee in REUSE_PRECONDITIONS.items():
        row = conn.execute(_text("SELECT name FROM categories WHERE id=:c"), {"c": cid}).fetchone()
        if row is None:
            _fail(f"reuse target {cid} not found")
        got = conn.execute(_text(
            "SELECT external_category_id FROM channel_category_mappings"
            " WHERE channel_id=2 AND internal_category_id=:c"
        ), {"c": cid}).scalar()
        if got != ee:
            _fail(f"reuse target {cid} ({row[0]}) maps to {got!r}")
    for pid in REQUIRED_PARENTS:
        if conn.execute(_text("SELECT id FROM categories WHERE id=:p"), {"p": pid}).fetchone() is None:
            _fail(f"parent {pid} not found")
    for slug in REQUIRED_FREE_SLUGS:
        if _scalar(conn, "SELECT count(*) FROM categories WHERE slug=:s", {"s": slug}):
            _fail(f"slug {slug!r} taken")
    for name, slug, *_ in NEW_CATEGORIES:
        if _scalar(conn, "SELECT count(*) FROM categories WHERE name=:n OR slug=:s", {"n": name, "s": slug}):
            _fail(f"cat {name} / slug {slug!r} exists")
    for cid, (ee, _ep) in NO_SAFE_CATEGORY.items():
        _check_category_mapping(conn, PROM_CHANNEL_ID, cid, ee)
    for cid, ee in ROZETKA_CURRENT_MAPPINGS.items():
        got = conn.execute(_text(
            "SELECT external_category_id FROM channel_category_mappings"
            " WHERE channel_id=1 AND internal_category_id=:c"
        ), {"c": cid}).scalar()
        if got != ee:
            _fail(f"Rozetka: cat {cid} has external={got}, expected {ee}")


# ── Upgrade ────────────────────────────────────────────────────────

def upgrade() -> None:
    conn = op.get_bind()
    _check_preconditions(conn)

    # Step A — Prom.ua category remediation
    new_ids = {}
    for name, slug, parent_id, _pids, prom_id, prom_name, commission in NEW_CATEGORIES:
        row = conn.execute(_text(
            "INSERT INTO categories (name,slug,parent_id,description,is_active,"
            " sort_order,product_count,created_at,updated_at)"
            " VALUES (:n,:s,:p,:d,true,0,0,now(),now()) RETURNING id"
        ), {"n": name, "s": slug, "p": parent_id,
            "d": "Videleno iz smishanoy kategorii (rev. 063)."}).fetchone()
        new_ids[name] = row[0]
    for src, tgt, pids in MOVE_TO_EXISTING:
        _move_products(conn, pids, src, tgt)
    for (name, _s, _p, pids, *_r), src in zip(NEW_CATEGORIES, (875, 894, 1009)):
        _move_products(conn, pids, src, new_ids[name])
    for cid, (pid, pn, comm) in KEEP_REMAP.items():
        _upsert_mapping(conn, cid, pid, pn, comm)
    for cid, (pid, pn, comm) in REUSE_TARGETS.items():
        _upsert_mapping(conn, cid, pid, pn, comm)
    for name, _s, _p, _pd, pid, pn, comm in NEW_CATEGORIES:
        _upsert_mapping(conn, new_ids[name], pid, pn, comm)
    for cid in EMPTY_CATEGORIES:
        _clear_mapping(conn, cid)
    for cid in NO_SAFE_CATEGORY:
        _clear_mapping(conn, cid)
    _refresh_counts(conn, list(KEEP_REMAP) + list(REUSE_TARGETS) + list(new_ids.values()))

    # Step B — Create fallback-policies table
    op.create_table(
        "channel_category_fallback_policies",
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("internal_category_id", sa.Integer(), nullable=False),
        sa.Column("fallback_percent", sa.Numeric(5, 2), nullable=False),
        sa.Column("reason", sa.String(40), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("audit_reference", sa.String(120), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("channel_id", "internal_category_id"),
        sa.UniqueConstraint("channel_id", "internal_category_id"),
    )

    # Step C — Rozetka mapping corrections
    for cid, new_eid in ROZETKA_TARGET_MAPPINGS.items():
        conn.execute(_text(
            "UPDATE channel_category_mappings SET external_category_id=:e"
            " WHERE channel_id=1 AND internal_category_id=:c"
        ), {"e": new_eid, "c": cid})

    # Step D — Populate fallback policies
    for row in _ROZETKA_POLICIES:
        _upsert_policy(conn, *row)
    for cid in _ROZETKA_NO_SAFE:
        _upsert_policy(conn, 1, cid, 30.0, "NO_SAFE_CATEGORY",
                       "no confirmed Rozetka category; conservative fallback",
                       "rozetka_mapping_full_reaudit.csv")
    for row in _ROZETKA_WRONG_UNRESOLVED:
        _upsert_policy(conn, *row)
    for row in _ROZETKA_SPLIT_REQUIRED:
        _upsert_policy(conn, *row)
    for row in _PROM_POLICIES:
        _upsert_policy(conn, *row)
    for row in _ACCEPTED_ROZETKA_MAPPING:
        _upsert_policy(conn, *row)

    # Postcondition: Rozetka mappings
    for cid, new_eid in ROZETKA_TARGET_MAPPINGS.items():
        got = conn.execute(_text(
            "SELECT external_category_id FROM channel_category_mappings"
            " WHERE channel_id=1 AND internal_category_id=:c"
        ), {"c": cid}).scalar()
        if got != new_eid:
            raise RuntimeError(f"Postcondition: cat {cid} external={got}, expected {new_eid}")


# ── Downgrade ──────────────────────────────────────────────────────

def downgrade() -> None:
    conn = op.get_bind()

    # Reverse Rozetka mappings
    for cid, old_eid in ROZETKA_CURRENT_MAPPINGS.items():
        conn.execute(_text(
            "UPDATE channel_category_mappings SET external_category_id=:e"
            " WHERE channel_id=1 AND internal_category_id=:c"
        ), {"e": old_eid, "c": cid})

    # Drop fallback-policies table
    op.drop_table("channel_category_fallback_policies")

    # Reverse Prom remediation
    created = []
    for name, slug, _p, pids, *_ in NEW_CATEGORIES:
        row = conn.execute(_text(
            "SELECT id FROM categories WHERE name=:n AND slug=:s"
        ), {"n": name, "s": slug}).fetchone()
        if row is not None:
            created.append((name, row[0], pids))
    _CAT_SRC = {NEW_CATEGORIES[0][0]: 875,
                NEW_CATEGORIES[1][0]: 894,
                NEW_CATEGORIES[2][0]: 1009}
    for name, cid, pids in created:
        _move_products(conn, pids, cid, _CAT_SRC[name])
    for src, tgt, pids in MOVE_TO_EXISTING:
        _move_products(conn, pids, tgt, src)
    for cid, (eid, en) in _ORIGINAL_MAPPINGS.items():
        conn.execute(_text(
            "UPDATE channel_category_mappings"
            " SET external_category_id=:e, external_category_name=:n,"
            " status='accepted', source='gapfill_restored',"
            " confidence=NULL, updated_at=now()"
            " WHERE channel_id=2 AND internal_category_id=:c"
        ), {"e": eid, "n": en, "c": cid})
    for cid in list(REUSE_TARGETS) + [c for _n, c, _p in created]:
        conn.execute(_text(
            "DELETE FROM channel_category_mappings"
            " WHERE channel_id=2 AND internal_category_id=:c"
            " AND source='prom_map_remediation'"
        ), {"c": cid})
    for name, cid, _p in created:
        conn.execute(_text(
            "DELETE FROM categories WHERE id=:c AND slug=:s"
        ), {"c": cid, "s": dict((nc[0], nc[1]) for nc in NEW_CATEGORIES)[name]})
    _refresh_counts(conn, list(_ORIGINAL_MAPPINGS) + list(REUSE_TARGETS))
