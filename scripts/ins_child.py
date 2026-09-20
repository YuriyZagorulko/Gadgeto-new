import psycopg2, re, sys
c = psycopg2.connect("postgresql://gadgeto:gadgeto@localhost:5432/gadgeto")
cur = c.cursor()
pid = int(sys.argv[1])
names = sys.argv[2:]

def slugify(n):
    s = n.strip().lower()
    s = re.sub(r"[^a-z0-9а-я\s-]", "", s)
    return re.sub(r"[\s_]+", "-", s).strip("-") or "cat"

for name in names:
    slug = slugify(name)
    base = slug; i = 2
    while True:
        cur.execute("SELECT 1 FROM categories WHERE slug=%s", (slug,))
        if not cur.fetchone(): break
        slug = f"{base}-{i}"; i += 1
    cur.execute("INSERT INTO categories (name,slug,is_active,parent_id) VALUES (%s,%s,true,%s)", (name, slug, pid))
print(f"Inserted {len(names)} under parent {pid}")
c.commit()
c.close()