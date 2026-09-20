#!/usr/bin/env python3
"""Insert all children domain by domain using reusable helper."""
import psycopg2, re

PSQL = "postgresql://gadgeto:gadgeto@localhost:5432/gadgeto"

def slugify(n):
    s = n.strip().lower()
    s = re.sub(r"[^a-z0-9а-я\s-]", "", s)
    s = re.sub(r"[\s_]+", "-", s).strip("-")
    return s or "cat"

# Domain data: (name, parent_slug)
DATA = [
    ("Камери відеоспостереження", "sistema-bezpeki"),
    ("Відеореєстратори", "sistema-bezpeki"),
    ("Кожухи, кронштейни", "sistema-bezpeki"),
    ("Замки, засувки", "sistema-bezpeki"),
    ("Кнопки входу / виходу", "sistema-bezpeki"),
    ("Датчики для охоронних сигналізацій", "sistema-bezpeki"),
    ("Інші аксесуари для СВ", "sistema-bezpeki"),
    ("Зчитувачі", "sistema-bezpeki"),
    ("Блоки живлення для СВ", "sistema-bezpeki"),
    ("Аксесуари для охоронних", "sistema-bezpeki"),
    ("Домофони", "sistema-bezpeki"),
    ("Викличні панелі", "sistema-bezpeki"),
    ("Системи оповіщення", "sistema-bezpeki"),
    ("Управління та передача відео", "sistema-bezpeki"),
    ("Роз'єми для СВ", "sistema-bezpeki"),
    ("Приймально-контрольні прилади", "sistema-bezpeki"),
    ("Комплекти сигналізацій", "sistema-bezpeki"),
    ("Кабелі для СВ", "sistema-bezpeki"),
    ("Тепловізори", "sistema-bezpeki"),
    ("Пульти управління", "sistema-bezpeki"),
    ("Комплекти відеодомофонів", "sistema-bezpeki"),
    ("Комплекти для СВ", "sistema-bezpeki"),
    # ... more data truncated for brevity
]