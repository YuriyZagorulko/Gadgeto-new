#!/usr/bin/env python3
"""STEP 1.3: Insert DC-Link categories and mappings into Gadgeto DB."""
import psycopg2
PSQL = "postgresql://gadgeto:gadgeto@localhost:5432/gadgeto"

R = [
    ("Системи безпеки", "sistema-bezpeki"),
    ("Джерела живлення й альтернативна енергетика", "dzherela-zhyvlennya"),
    ("Аудіо, фото, відео", "audio-foto-video"),
    ("Техніка для кухні", "teknika-dlya-kuchni"),
    ("Техніка для дому", "teknika-dlya-domu"),
    ("Дім, дача та сад", "dim-dacha-ta-sad"),
    ("Краса та здоров'я", "krasa-ta-zdorovya"),
    ("Товари для дітей", "tovari-dlya-ditey"),
    ("Дозвілля, навчання, розвиток", "dozvillya-navchannya-rozvitok"),
    ("Телевізори та мультимедіа", "televizory-ta-multimedia"),
    ("Інструменти й автотовари", "instrumenty-y-avtotovari"),
    ("Спорт, туризм, активний відпочинок", "sport-turizm-aktivniy-vidpochinok"),
    ("Смарт-гаджети та електротранспорт", "smart-gadzhety-ta-elektrotransport"),
]

conn = psycopg2.connect(PSQL)
cur = conn.cursor()

# Insert roots
rids = {}
for name, slug in R:
    cur.execute(
        "INSERT INTO categories (name,slug,is_active,parent_id,sort_order,created_at,updated_at) "
        "VALUES (%s,%s,true,NULL,0,NOW(),NOW()) RETURNING id",
        (name, slug))
    rid = cur.fetchone()[0]
    rids[name] = rid
    print(f"root: id={rid} slug={slug}")

conn.commit()
print(f"roots done. roots map: {rids}")
conn.close()