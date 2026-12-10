"""
Ma'lumotlar bazasi bilan ishlash.

- Serverda (Render) DATABASE_URL berilgan bo'ladi → ma'lumotlar Neon (PostgreSQL)
  bazasida doimiy saqlanadi. Render diski har qayta ishga tushganda tozalanadi,
  shuning uchun serverda faqat shu usul ishonchli.
- Kompyuterda DATABASE_URL yo'q bo'lsa → avvalgidek xarajatlar.db fayliga saqlanadi.
"""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
USE_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))
DB_PATH = Path(__file__).with_name("xarajatlar.db")

if USE_PG:
    import psycopg
    from psycopg.rows import dict_row

# Yangi foydalanuvchi uchun boshlang'ich kategoriyalar
DEFAULT_CATEGORIES = [
    "🚕 Yo'l kira",
    "🍽 Ovqatlanish",
    "🛒 Ro'zg'or",
    "🏠 Kommunal to'lovlar",
    "📱 Aloqa va internet",
    "💊 Sog'liq va dori",
    "👕 Kiyim-kechak",
    "💄 Go'zallik va gigiyena",
    "🎓 Ta'lim",
    "👶 Bolalar",
    "🚗 Avtomobil",
    "🎉 Dam olish",
    "🎁 Sovg'a va to'y-hasham",
    "💳 Qarz va kredit",
    "📦 Boshqa",
]

DT_FORMAT = "%Y-%m-%d %H:%M:%S"


class _Conn:
    """SQLite va PostgreSQL uchun bir xil ishlaydigan qobiq."""

    def __init__(self, raw):
        self.raw = raw

    @staticmethod
    def _sql(sql):
        return sql.replace("?", "%s") if USE_PG else sql

    def execute(self, sql, params=()):
        if USE_PG:
            cur = self.raw.cursor(row_factory=dict_row)
            cur.execute(self._sql(sql), params)
            return cur
        return self.raw.execute(sql, params)

    def executemany(self, sql, seq):
        if USE_PG:
            with self.raw.cursor() as cur:
                cur.executemany(self._sql(sql), seq)
        else:
            self.raw.executemany(sql, seq)

    def scalar(self, sql, params=()):
        row = self.execute(sql, params).fetchone()
        return list(row.values())[0] if USE_PG else row[0]


@contextmanager
def connect():
    if USE_PG:
        raw = psycopg.connect(DATABASE_URL)
    else:
        raw = sqlite3.connect(DB_PATH)
        raw.row_factory = sqlite3.Row
    try:
        yield _Conn(raw)
        raw.commit()
    finally:
        raw.close()


def init_db():
    if USE_PG:
        statements = [
            """CREATE TABLE IF NOT EXISTS categories (
                id        BIGSERIAL PRIMARY KEY,
                user_id   BIGINT  NOT NULL,
                name      TEXT    NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                position  INTEGER NOT NULL DEFAULT 0
            )""",
            """CREATE TABLE IF NOT EXISTS expenses (
                id          BIGSERIAL PRIMARY KEY,
                user_id     BIGINT  NOT NULL,
                category_id BIGINT  NOT NULL REFERENCES categories(id),
                amount      BIGINT  NOT NULL,
                note        TEXT,
                created_at  TEXT    NOT NULL
            )""",
            """CREATE INDEX IF NOT EXISTS idx_expenses_user_date
                ON expenses(user_id, created_at)""",
        ]
        with connect() as c:
            for st in statements:
                c.execute(st)
        return
    with connect() as c:
        c.raw.executescript(
            """
            CREATE TABLE IF NOT EXISTS categories (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id   INTEGER NOT NULL,
                name      TEXT    NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                position  INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS expenses (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id     INTEGER NOT NULL,
                category_id INTEGER NOT NULL REFERENCES categories(id),
                amount      INTEGER NOT NULL,
                note        TEXT,
                created_at  TEXT    NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_expenses_user_date
                ON expenses(user_id, created_at);
            """
        )


# ---------------------------- Kategoriyalar ----------------------------

def ensure_categories(user_id: int):
    """Foydalanuvchida kategoriya bo'lmasa, standart ro'yxatni qo'shadi."""
    with connect() as c:
        count = c.scalar("SELECT COUNT(*) FROM categories WHERE user_id = ?", (user_id,))
        if count == 0:
            c.executemany(
                "INSERT INTO categories (user_id, name, position) VALUES (?, ?, ?)",
                [(user_id, name, i) for i, name in enumerate(DEFAULT_CATEGORIES)],
            )


def get_categories(user_id: int):
    ensure_categories(user_id)
    with connect() as c:
        return c.execute(
            "SELECT id, name FROM categories "
            "WHERE user_id = ? AND is_active = 1 ORDER BY position, id",
            (user_id,),
        ).fetchall()


def get_category(user_id: int, category_id: int):
    with connect() as c:
        return c.execute(
            "SELECT id, name, is_active FROM categories WHERE user_id = ? AND id = ?",
            (user_id, category_id),
        ).fetchone()


def add_category(user_id: int, name: str) -> bool:
    """Yangi kategoriya qo'shadi. Shu nom allaqachon bo'lsa False qaytaradi."""
    with connect() as c:
        existing = c.execute(
            "SELECT id, is_active FROM categories "
            "WHERE user_id = ? AND lower(name) = lower(?)",
            (user_id, name),
        ).fetchone()
        if existing:
            if existing["is_active"]:
                return False
            # Avval o'chirilgan bo'lsa — qayta tiklaymiz
            c.execute("UPDATE categories SET is_active = 1 WHERE id = ?", (existing["id"],))
            return True
        max_pos = c.scalar(
            "SELECT COALESCE(MAX(position), 0) FROM categories WHERE user_id = ?",
            (user_id,),
        )
        c.execute(
            "INSERT INTO categories (user_id, name, position) VALUES (?, ?, ?)",
            (user_id, name, max_pos + 1),
        )
        return True


def deactivate_category(user_id: int, category_id: int):
    """Kategoriyani yashiradi. Eski xarajatlar hisobotlarda qoladi."""
    with connect() as c:
        c.execute(
            "UPDATE categories SET is_active = 0 WHERE user_id = ? AND id = ?",
            (user_id, category_id),
        )


# ---------------------------- Xarajatlar ----------------------------

def add_expense(user_id: int, category_id: int, amount: int, note: str = "",
                created_at: datetime | None = None) -> int:
    created_at = created_at or datetime.now()
    params = (user_id, category_id, amount, note or None, created_at.strftime(DT_FORMAT))
    sql = ("INSERT INTO expenses (user_id, category_id, amount, note, created_at) "
           "VALUES (?, ?, ?, ?, ?)")
    with connect() as c:
        if USE_PG:
            return c.scalar(sql + " RETURNING id", params)
        return c.execute(sql, params).lastrowid


def delete_expense(user_id: int, expense_id: int) -> bool:
    with connect() as c:
        cur = c.execute(
            "DELETE FROM expenses WHERE user_id = ? AND id = ?", (user_id, expense_id)
        )
        return cur.rowcount > 0


def last_expenses(user_id: int, limit: int = 10):
    with connect() as c:
        return c.execute(
            "SELECT e.id, e.amount, e.note, e.created_at, c.name "
            "FROM expenses e JOIN categories c ON c.id = e.category_id "
            "WHERE e.user_id = ? ORDER BY e.created_at DESC, e.id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()


def _period_filter(user_id, start: datetime, end: datetime, category_id=None):
    sql = "e.user_id = ? AND e.created_at >= ? AND e.created_at < ?"
    params = [user_id, start.strftime(DT_FORMAT), end.strftime(DT_FORMAT)]
    if category_id is not None:
        sql += " AND e.category_id = ?"
        params.append(category_id)
    return sql, params


def sum_between(user_id: int, start: datetime, end: datetime, category_id=None) -> int:
    where, params = _period_filter(user_id, start, end, category_id)
    with connect() as c:
        return int(c.scalar(
            f"SELECT COALESCE(SUM(e.amount), 0) FROM expenses e WHERE {where}", params
        ))


def totals_by_category(user_id: int, start: datetime, end: datetime):
    where, params = _period_filter(user_id, start, end)
    with connect() as c:
        return c.execute(
            "SELECT c.name, CAST(SUM(e.amount) AS BIGINT) AS total, COUNT(*) AS cnt "
            "FROM expenses e JOIN categories c ON c.id = e.category_id "
            f"WHERE {where} GROUP BY e.category_id, c.name ORDER BY total DESC",
            params,
        ).fetchall()


def daily_totals(user_id: int, start: datetime, end: datetime, category_id=None):
    where, params = _period_filter(user_id, start, end, category_id)
    with connect() as c:
        return c.execute(
            "SELECT substr(e.created_at, 1, 10) AS day, CAST(SUM(e.amount) AS BIGINT) AS total "
            f"FROM expenses e WHERE {where} "
            "GROUP BY substr(e.created_at, 1, 10) ORDER BY day",
            params,
        ).fetchall()


def expenses_between(user_id: int, start: datetime, end: datetime, category_id=None):
    where, params = _period_filter(user_id, start, end, category_id)
    with connect() as c:
        return c.execute(
            "SELECT e.id, e.amount, e.note, e.created_at, c.name "
            "FROM expenses e JOIN categories c ON c.id = e.category_id "
            f"WHERE {where} ORDER BY e.created_at, e.id",
            params,
        ).fetchall()
