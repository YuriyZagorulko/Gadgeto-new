import psycopg2, re
PSQL = "postgresql://gadgeto:gadgeto@localhost:5432/gadgeto"
def slugify(n):
    s = n.strip().lower()
    s = re.sub(r"[^a-z0-9\s-]", "", s)
    return re.sub(r"[\s_]+", "-", s).strip("-") or "cat"
def pid(cur, slug):
    cur.execute("SELECT id FROM categories WHERE slug=%s", (slug,))
    r = cur.fetchone()
    if r: return r[0]
    raise ValueError(f"not found: {slug}")
def ins(cur, name, parent_slug):
    p = pid(cur, parent_slug)
conn = psycopg2.connect(PSQL)
cur = conn.cursor()

# Data: (name, parent_slug) pairs grouped by root
data = [
    # Системи безпеки - sistema-bezpeki
    "Камери відеоспостереження,sistema-bezpeki", "Відеореєстратори,sistema-bezpeki",
    "Кожухи кронштейни,sistema-bezpeki", "Замки засувки,sistema-bezpeki",
    "Кнопки входу виходу,sistema-bezpeki", "Датчики для охоронних сигналізацій,sistema-bezpeki",
    "Зчитувачі,sistema-bezpeki", "Домофони,sistema-bezpeki",
    "Викличні панелі,sistema-bezpeki", "Системи оповіщення,sistema-bezpeki",
    "Тепловізори,sistema-bezpeki", "Пульти управління,sistema-bezpeki",
    # Дім дача сад - dim-dacha-ta-sad
    "Лампочки,dim-dacha-ta-sad", "Сковороди сотейники,dim-dacha-ta-sad",
    "Світильники,dim-dacha-ta-sad", "Шланги,dim-dacha-ta-sad",
    # Техніка для кухні - teknika-dlya-kuchni
    "Електрочайники,teknika-dlya-kuchni", "Кавоварки,teknika-dlya-kuchni",
    "Тостери,teknika-dlya-kuchni", "Міксери,teknika-dlya-kuchni",
]

for entry in data:
    name, parent = entry.split(",", 1)
    cid = ins(cur, name.strip(), parent.strip())
    print(f"  {cid} {name}")

conn.commit()
cur.execute("SELECT COUNT(*) FROM categories")
print(f"Total categories: {cur.fetchone()[0]}")
conn.close()
    slug = slugify(name)
    base = slug; i = 2
    while True:
        cur.execute("SELECT 1 FROM categories WHERE slug=%s", (slug,))
        if not cur.fetchone(): break
        slug = f"{base}-{i}"; i += 1
    cur.execute("INSERT INTO categories (name,slug,is_active,parent_id,sort_order,created_at,updated_at) VALUES (%s,%s,true,%s,0,NOW(),NOW()) RETURNING id", (name, slug, p))
    return cur.fetchone()[0]
print("ready")
def slugify(n):
    s = n.strip().lower()
    s = re.sub(r"[^a-z0-9\s-]", "", s)
    return re.sub(r"[\s_ re.sub(r\"[\\s_]+\\", \"-\", s).strip(\"-\") or \"cat\"\nprint(\"append test\")\nPYEOF\necho ok"]
