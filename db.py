from __future__ import annotations

import secrets
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from utils import parse_iso, to_iso, utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    emoji TEXT NOT NULL DEFAULT '',
    sort INTEGER NOT NULL DEFAULT 100
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL UNIQUE,
    category_id INTEGER NOT NULL REFERENCES categories(id),
    name TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT '',
    ios_min TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    price_rub INTEGER NOT NULL DEFAULT 0 CHECK(price_rub >= 0),
    install_url TEXT NOT NULL DEFAULT '',
    masked_name TEXT NOT NULL DEFAULT '',
    yandex_path TEXT NOT NULL DEFAULT '',
    bundle_id TEXT NOT NULL DEFAULT '',
    bundle_version TEXT NOT NULL DEFAULT '',
    instruction TEXT NOT NULL DEFAULT '',
    is_hit INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    sort INTEGER NOT NULL DEFAULT 100,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    username TEXT NOT NULL DEFAULT '',
    first_name TEXT NOT NULL DEFAULT '',
    promo_code TEXT,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cart_items (
    user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    added_at TEXT NOT NULL,
    PRIMARY KEY (user_id, product_id)
);

CREATE TABLE IF NOT EXISTS offer_acceptances (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
    accepted_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS promos (
    code TEXT PRIMARY KEY,
    percent INTEGER NOT NULL CHECK(percent BETWEEN 1 AND 99),
    max_uses INTEGER,
    used_count INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    limit_type TEXT NOT NULL DEFAULT 'uses',
    expires_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bulk_discounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    min_items INTEGER NOT NULL UNIQUE CHECK(min_items >= 2),
    percent INTEGER NOT NULL CHECK(percent BETWEEN 1 AND 99)
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    subtotal INTEGER NOT NULL,
    discount INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL,
    promo_code TEXT,
    payment_id TEXT,
    payment_url TEXT,
    created_at TEXT NOT NULL,
    paid_at TEXT,
    support_until TEXT,
    payment_provider TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT 'telegram',
    public_token TEXT,
    apple_account TEXT NOT NULL DEFAULT '',
    code_value TEXT,
    code_requested_at TEXT,
    code_sent_at TEXT
);

CREATE TABLE IF NOT EXISTS order_items (
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    price_rub INTEGER NOT NULL,
    PRIMARY KEY (order_id, product_id)
);

CREATE TABLE IF NOT EXISTS code_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    apple_account TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    code_value TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL DEFAULT '',
    sent_at TEXT,
    answered_by INTEGER
);

CREATE TABLE IF NOT EXISTS code_request_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER NOT NULL REFERENCES code_requests(id) ON DELETE CASCADE,
    admin_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(request_id, admin_id, chat_id, message_id)
);

CREATE TABLE IF NOT EXISTS support_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    user_message_id INTEGER,
    admin_id INTEGER NOT NULL,
    admin_chat_id INTEGER NOT NULL,
    admin_message_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(admin_chat_id, admin_message_id)
);

CREATE TABLE IF NOT EXISTS support_tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS support_ticket_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL REFERENCES support_tickets(id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL DEFAULT 0,
    direction TEXT NOT NULL DEFAULT 'user',
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS support_ticket_admin_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL REFERENCES support_tickets(id) ON DELETE CASCADE,
    admin_id INTEGER NOT NULL,
    admin_chat_id INTEGER NOT NULL,
    admin_message_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(admin_chat_id, admin_message_id)
);

CREATE INDEX IF NOT EXISTS idx_products_category ON products(category_id, sort, id);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS idx_code_requests ON code_requests(order_id, created_at);
CREATE INDEX IF NOT EXISTS idx_code_request_messages_lookup
    ON code_request_messages(chat_id, message_id);
CREATE INDEX IF NOT EXISTS idx_support_messages_lookup
    ON support_messages(admin_chat_id, admin_message_id);
CREATE INDEX IF NOT EXISTS idx_support_tickets_user
    ON support_tickets(user_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_support_ticket_messages_ticket
    ON support_ticket_messages(ticket_id, id);
CREATE INDEX IF NOT EXISTS idx_support_ticket_admin_lookup
    ON support_ticket_admin_messages(admin_chat_id, admin_message_id);
"""

PRODUCT_FIELDS = {
    "category_id",
    "name",
    "masked_name",
    "version",
    "ios_min",
    "note",
    "price_rub",
    "install_url",
    "yandex_path",
    "bundle_id",
    "bundle_version",
    "instruction",
    "is_hit",
    "is_active",
    "sort",
}


@dataclass
class CartTotals:
    items: list[sqlite3.Row]
    subtotal: int
    discount: int
    total: int
    promo_code: str | None
    promo_percent: int
    global_percent: int = 0
    bulk_percent: int = 0
    bulk_min_items: int = 0

    @property
    def count(self) -> int:
        return len(self.items)

    @property
    def is_empty(self) -> bool:
        return not self.items


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._migrate()

    def _migrate(self) -> None:
        with self._lock:
            self._conn.executescript(SCHEMA)
            product_columns = {
                row["name"] for row in self._conn.execute("PRAGMA table_info(products)").fetchall()
            }
            for name, ddl in {
                "masked_name": "TEXT NOT NULL DEFAULT ''",
                "yandex_path": "TEXT NOT NULL DEFAULT ''",
                "bundle_id": "TEXT NOT NULL DEFAULT ''",
                "bundle_version": "TEXT NOT NULL DEFAULT ''",
            }.items():
                if name not in product_columns:
                    self._conn.execute(f"ALTER TABLE products ADD COLUMN {name} {ddl}")
            order_columns = {
                row["name"] for row in self._conn.execute("PRAGMA table_info(orders)").fetchall()
            }
            for name, ddl in {
                "payment_provider": "TEXT NOT NULL DEFAULT ''",
                "platform": "TEXT NOT NULL DEFAULT 'telegram'",
                "public_token": "TEXT",
                "apple_account": "TEXT NOT NULL DEFAULT ''",
                "code_value": "TEXT",
                "code_requested_at": "TEXT",
                "code_sent_at": "TEXT",
            }.items():
                if name not in order_columns:
                    self._conn.execute(f"ALTER TABLE orders ADD COLUMN {name} {ddl}")
            request_columns = {
                row["name"] for row in self._conn.execute("PRAGMA table_info(code_requests)").fetchall()
            }
            for name, ddl in {
                "apple_account": "TEXT NOT NULL DEFAULT ''",
                "status": "TEXT NOT NULL DEFAULT 'pending'",
                "code_value": "TEXT",
                "expires_at": "TEXT NOT NULL DEFAULT ''",
                "sent_at": "TEXT",
                "answered_by": "INTEGER",
            }.items():
                if name not in request_columns:
                    self._conn.execute(f"ALTER TABLE code_requests ADD COLUMN {name} {ddl}")
            self._conn.execute(
                "UPDATE code_requests SET status = 'expired' "
                "WHERE status IN ('pending', 'fulfilled') AND expires_at = ''"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_code_requests_account "
                "ON code_requests(order_id, apple_account, created_at)"
            )
            self._conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_public_token ON orders(public_token)"
            )
            promo_columns = {
                row["name"] for row in self._conn.execute("PRAGMA table_info(promos)").fetchall()
            }
            for name, ddl in {
                "limit_type": "TEXT NOT NULL DEFAULT 'uses'",
                "expires_at": "TEXT NOT NULL DEFAULT ''",
            }.items():
                if name not in promo_columns:
                    self._conn.execute(f"ALTER TABLE promos ADD COLUMN {name} {ddl}")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------- users ----------

    def ensure_user(self, user_id: int, username: str = "", first_name: str = "") -> None:
        now = to_iso(utcnow())
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO users(user_id, username, first_name, created_at, last_seen_at)
                VALUES(?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    username = excluded.username,
                    first_name = excluded.first_name,
                    last_seen_at = excluded.last_seen_at
                """,
                (int(user_id), username or "", first_name or "", now, now),
            )

    def get_user(self, user_id: int) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM users WHERE user_id = ?", (int(user_id),)).fetchone()

    # ---------- categories ----------

    def get_categories_with_counts(self) -> list[sqlite3.Row]:
        return self._conn.execute(
            """
            SELECT c.*, (
                SELECT COUNT(*) FROM products p
                WHERE p.category_id = c.id AND p.is_active = 1
            ) AS product_count
            FROM categories c
            ORDER BY c.sort, c.id
            """
        ).fetchall()

    def get_category(self, category_id: int) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM categories WHERE id = ?", (int(category_id),)).fetchone()

    def get_or_create_category(self, title: str) -> int:
        clean = " ".join(str(title or "").split()).strip()
        if not clean:
            raise ValueError("Пустое название категории")
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT id FROM categories WHERE lower(title) = lower(?)", (clean,)
            ).fetchone()
            if row:
                return int(row["id"])
            slug = "cat-" + uuid.uuid4().hex[:8]
            cur = self._conn.execute(
                "INSERT INTO categories(slug, title, emoji, sort) VALUES(?, ?, '', "
                "(SELECT COALESCE(MAX(sort), 0) + 10 FROM categories))",
                (slug, clean[:80]),
            )
            return int(cur.lastrowid)

    # ---------- catalog import ----------

    def import_catalog(self, payload: dict[str, Any]) -> tuple[int, int]:
        categories = payload.get("categories") or []
        products = payload.get("products") or []
        now = to_iso(utcnow())
        with self._lock, self._conn:
            slug_to_id: dict[str, int] = {}
            for category in categories:
                slug = str(category.get("slug") or "").strip()
                title = str(category.get("title") or "").strip()
                if not slug or not title:
                    raise ValueError("У категории должны быть поля slug и title")
                self._conn.execute(
                    """
                    INSERT INTO categories(slug, title, emoji, sort) VALUES(?, ?, ?, ?)
                    ON CONFLICT(slug) DO UPDATE SET
                        title = excluded.title, emoji = excluded.emoji, sort = excluded.sort
                    """,
                    (slug, title, str(category.get("emoji") or ""), int(category.get("sort") or 100)),
                )
                row = self._conn.execute("SELECT id FROM categories WHERE slug = ?", (slug,)).fetchone()
                slug_to_id[slug] = int(row["id"])
            count = 0
            for product in products:
                sku = str(product.get("sku") or "").strip()
                name = str(product.get("name") or "").strip()
                if not sku or not name:
                    raise ValueError("У товара должны быть поля sku и name")
                category_slug = str(product.get("category") or "").strip()
                category_id = slug_to_id.get(category_slug)
                if category_id is None:
                    row = self._conn.execute(
                        "SELECT id FROM categories WHERE slug = ?", (category_slug,)
                    ).fetchone()
                    if not row:
                        raise ValueError(f"Товар {sku}: категория {category_slug!r} не найдена")
                    category_id = int(row["id"])
                price = int(product.get("price_rub") or 0)
                if price < 0:
                    raise ValueError(f"Товар {sku}: цена не может быть отрицательной")
                self._conn.execute(
                    """
                    INSERT INTO products(
                        sku, category_id, name, masked_name, version, ios_min, note, price_rub,
                        install_url, yandex_path, bundle_id, bundle_version, instruction, is_hit, is_active, sort, created_at
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(sku) DO UPDATE SET
                        category_id = excluded.category_id,
                        name = excluded.name,
                        masked_name = excluded.masked_name,
                        version = excluded.version,
                        ios_min = excluded.ios_min,
                        note = excluded.note,
                        price_rub = excluded.price_rub,
                        install_url = excluded.install_url,
                        yandex_path = excluded.yandex_path,
                        bundle_id = excluded.bundle_id,
                        bundle_version = excluded.bundle_version,
                        instruction = excluded.instruction,
                        is_hit = excluded.is_hit,
                        is_active = excluded.is_active,
                        sort = excluded.sort
                    """,
                    (
                        sku,
                        category_id,
                        name,
                        str(product.get("masked_name") or ""),
                        str(product.get("version") or ""),
                        str(product.get("ios_min") or product.get("ios") or ""),
                        str(product.get("note") or ""),
                        price,
                        str(product.get("install_url") or ""),
                        str(product.get("yandex_path") or ""),
                        str(product.get("bundle_id") or ""),
                        str(product.get("bundle_version") or ""),
                        str(product.get("instruction") or ""),
                        int(bool(product.get("is_hit"))),
                        int(bool(product.get("is_active", True))),
                        int(product.get("sort") or 100),
                        now,
                    ),
                )
                count += 1
            listed_skus = [
                str(item.get("sku") or "").strip()
                for item in products
                if str(item.get("sku") or "").strip()
            ]
            if listed_skus:
                placeholders = ",".join("?" for _ in listed_skus)
                self._conn.execute(
                    f"UPDATE products SET is_active = 0 "
                    f"WHERE is_active = 1 AND sku NOT IN ({placeholders})",
                    listed_skus,
                )
            else:
                self._conn.execute("UPDATE products SET is_active = 0 WHERE is_active = 1")
            return len(categories), count

    # ---------- products ----------

    def create_product(
        self,
        *,
        category_id: int,
        name: str,
        price_rub: int,
        install_url: str,
        instruction: str,
        version: str = "",
        ios_min: str = "",
        note: str = "",
        masked_name: str = "",
        yandex_path: str = "",
        bundle_id: str = "",
        bundle_version: str = "",
        is_hit: bool = False,
        sort: int = 100,
    ) -> int:
        sku = "p-" + uuid.uuid4().hex[:10]
        now = to_iso(utcnow())
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO products(
                    sku, category_id, name, masked_name, version, ios_min, note, price_rub,
                    install_url, yandex_path, bundle_id, bundle_version, instruction, is_hit, is_active, sort, created_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    sku,
                    int(category_id),
                    name,
                    masked_name,
                    version,
                    ios_min,
                    note,
                    int(price_rub),
                    install_url,
                    yandex_path,
                    bundle_id,
                    bundle_version,
                    instruction,
                    int(bool(is_hit)),
                    int(sort),
                    now,
                ),
            )
            return int(cur.lastrowid)

    def get_product(self, product_id: int) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM products WHERE id = ?", (int(product_id),)).fetchone()

    def get_product_by_sku(self, sku: str) -> sqlite3.Row | None:
        clean = str(sku or "").strip()
        if not clean:
            return None
        return self._conn.execute("SELECT * FROM products WHERE sku = ?", (clean,)).fetchone()

    def list_hits(self, limit: int = 4) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM products WHERE is_active = 1 AND is_hit = 1 ORDER BY sort, id LIMIT ?",
            (int(limit),),
        ).fetchall()

    def count_products(self, category_id: int | None = None, active_only: bool = True) -> int:
        sql = "SELECT COUNT(*) FROM products WHERE 1 = 1"
        params: list[Any] = []
        if category_id is not None:
            sql += " AND category_id = ?"
            params.append(int(category_id))
        if active_only:
            sql += " AND is_active = 1"
        return int(self._conn.execute(sql, params).fetchone()[0])

    def list_products(
        self,
        category_id: int | None = None,
        *,
        active_only: bool = True,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[sqlite3.Row]:
        sql = "SELECT * FROM products WHERE 1 = 1"
        params: list[Any] = []
        if category_id is not None:
            sql += " AND category_id = ?"
            params.append(int(category_id))
        if active_only:
            sql += " AND is_active = 1"
        sql += " ORDER BY sort, id"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([int(limit), int(offset)])
        return self._conn.execute(sql, params).fetchall()

    def update_product(self, product_id: int, **fields: Any) -> bool:
        unknown = set(fields) - PRODUCT_FIELDS
        if unknown:
            raise ValueError(f"Неизвестные поля товара: {', '.join(sorted(unknown))}")
        if not fields:
            return False
        assignments = []
        params: list[Any] = []
        for key, value in fields.items():
            assignments.append(f"{key} = ?")
            params.append(int(bool(value)) if key in ("is_hit", "is_active") else value)
        params.append(int(product_id))
        with self._lock, self._conn:
            cur = self._conn.execute(
                f"UPDATE products SET {', '.join(assignments)} WHERE id = ?", params
            )
            return cur.rowcount > 0

    # ---------- cart ----------

    def toggle_cart(self, user_id: int, product_id: int) -> bool:
        """Returns True if the product was added, False if it was removed."""
        with self._lock, self._conn:
            exists = self._conn.execute(
                "SELECT 1 FROM cart_items WHERE user_id = ? AND product_id = ?",
                (int(user_id), int(product_id)),
            ).fetchone()
            if exists:
                self._conn.execute(
                    "DELETE FROM cart_items WHERE user_id = ? AND product_id = ?",
                    (int(user_id), int(product_id)),
                )
                return False
            product = self._conn.execute(
                "SELECT id FROM products WHERE id = ? AND is_active = 1", (int(product_id),)
            ).fetchone()
            if not product:
                raise ValueError("Товар недоступен")
            self._conn.execute(
                "INSERT INTO cart_items(user_id, product_id, added_at) VALUES(?, ?, ?)",
                (int(user_id), int(product_id), to_iso(utcnow())),
            )
            return True

    def remove_from_cart(self, user_id: int, product_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM cart_items WHERE user_id = ? AND product_id = ?",
                (int(user_id), int(product_id)),
            )
            return cur.rowcount > 0

    def clear_cart(self, user_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM cart_items WHERE user_id = ?", (int(user_id),))

    def get_cart_product_ids(self, user_id: int) -> set[int]:
        rows = self._conn.execute(
            "SELECT product_id FROM cart_items WHERE user_id = ?", (int(user_id),)
        ).fetchall()
        return {int(row["product_id"]) for row in rows}

    def get_cart_items(self, user_id: int) -> list[sqlite3.Row]:
        return self._conn.execute(
            """
            SELECT p.*, c.title AS category_title, c.emoji AS category_emoji
            FROM cart_items ci
            JOIN products p ON p.id = ci.product_id
            JOIN categories c ON c.id = p.category_id
            WHERE ci.user_id = ? AND p.is_active = 1
            ORDER BY p.sort, p.id
            """,
            (int(user_id),),
        ).fetchall()

    # ---------- promos ----------

    def upsert_promo(
        self,
        code: str,
        percent: int,
        max_uses: int | None = None,
        is_active: bool = True,
        expires_at: str | None = None,
        limit_type: str | None = None,
    ) -> str:
        clean = " ".join(str(code or "").split()).upper()
        if not clean:
            raise ValueError("Пустой промокод")
        percent = int(percent)
        if percent < 1 or percent > 99:
            raise ValueError("Скидка должна быть от 1 до 99 процентов")
        kind = str(limit_type or "").strip().lower()
        if kind not in ("uses", "until"):
            kind = "until" if expires_at else "uses"
        if kind == "uses":
            expires_clean = ""
            if max_uses is not None:
                max_uses = int(max_uses)
                if max_uses < 1:
                    raise ValueError("Лимит использований должен быть положительным")
        else:
            max_uses = None
            raw_expires = str(expires_at or "").strip()
            if not raw_expires:
                raise ValueError("Укажите срок действия промокода")
            parsed = parse_iso(raw_expires)
            if parsed is None:
                raise ValueError("Неверный формат срока действия")
            expires_clean = to_iso(parsed)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO promos(
                    code, percent, max_uses, used_count, is_active, created_at,
                    limit_type, expires_at
                )
                VALUES(?, ?, ?, 0, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    percent = excluded.percent,
                    max_uses = excluded.max_uses,
                    is_active = excluded.is_active,
                    limit_type = excluded.limit_type,
                    expires_at = excluded.expires_at
                """,
                (
                    clean,
                    percent,
                    max_uses,
                    int(bool(is_active)),
                    to_iso(utcnow()),
                    kind,
                    expires_clean,
                ),
            )
            return clean

    def get_promo(self, code: str) -> sqlite3.Row | None:
        clean = " ".join(str(code or "").split()).upper()
        return self._conn.execute("SELECT * FROM promos WHERE code = ?", (clean,)).fetchone()

    def list_promos(self, limit: int = 30) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM promos ORDER BY is_active DESC, code LIMIT ?", (int(limit),)
        ).fetchall()

    def set_promo_active(self, code: str, active: bool) -> bool:
        clean = " ".join(str(code or "").split()).upper()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE promos SET is_active = ? WHERE code = ?",
                (int(bool(active)), clean),
            )
            return cur.rowcount > 0

    def delete_promo(self, code: str) -> bool:
        clean = " ".join(str(code or "").split()).upper()
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM promos WHERE code = ?", (clean,))
            return cur.rowcount > 0

    def _promo_is_valid(self, promo: sqlite3.Row | None) -> bool:
        if not promo or not int(promo["is_active"] or 0):
            return False
        if promo["max_uses"] is not None and int(promo["used_count"]) >= int(promo["max_uses"]):
            return False
        columns = promo.keys()
        limit_type = str(promo["limit_type"] or "uses") if "limit_type" in columns else "uses"
        expires = str(promo["expires_at"] or "").strip() if "expires_at" in columns else ""
        if limit_type == "until":
            if not expires:
                return False
            parsed = parse_iso(expires)
            if parsed is None or parsed <= utcnow():
                return False
        elif expires:
            parsed = parse_iso(expires)
            if parsed is not None and parsed <= utcnow():
                return False
        return True

    def set_user_promo(self, user_id: int, code: str | None) -> None:
        clean = " ".join(str(code or "").split()).upper() or None
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE users SET promo_code = ? WHERE user_id = ?", (clean, int(user_id))
            )

    def get_active_promo_for_user(self, user_id: int) -> sqlite3.Row | None:
        row = self._conn.execute(
            """
            SELECT p.* FROM users u
            JOIN promos p ON p.code = u.promo_code
            WHERE u.user_id = ?
            """,
            (int(user_id),),
        ).fetchone()
        return row if self._promo_is_valid(row) else None

    # ---------- discounts: settings, bulk, calculation ----------

    def get_global_discount(self) -> int:
        row = self._conn.execute(
            "SELECT value FROM app_settings WHERE key = 'global_discount_percent'"
        ).fetchone()
        try:
            value = int(row["value"]) if row else 0
        except (TypeError, ValueError):
            value = 0
        return max(0, min(99, value))

    def set_global_discount(self, percent: int) -> None:
        percent = int(percent)
        if percent < 0 or percent > 99:
            raise ValueError("Общая скидка должна быть от 0 до 99 процентов")
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO app_settings(key, value) VALUES('global_discount_percent', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (str(percent),),
            )

    def list_bulk_discounts(self) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM bulk_discounts ORDER BY min_items"
        ).fetchall()

    def upsert_bulk_discount(self, min_items: int, percent: int) -> int:
        min_items = int(min_items)
        percent = int(percent)
        if min_items < 2:
            raise ValueError("Минимальное количество — от 2 приложений")
        if percent < 1 or percent > 99:
            raise ValueError("Скидка должна быть от 1 до 99 процентов")
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT id FROM bulk_discounts WHERE min_items = ?", (min_items,)
            ).fetchone()
            if row:
                self._conn.execute(
                    "UPDATE bulk_discounts SET percent = ? WHERE id = ?",
                    (percent, int(row["id"])),
                )
                return int(row["id"])
            cur = self._conn.execute(
                "INSERT INTO bulk_discounts(min_items, percent) VALUES(?, ?)",
                (min_items, percent),
            )
            return int(cur.lastrowid)

    def delete_bulk_discount(self, discount_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM bulk_discounts WHERE id = ?", (int(discount_id),)
            )
            return cur.rowcount > 0

    def bulk_discount_for_count(self, count: int) -> sqlite3.Row | None:
        return self._conn.execute(
            """
            SELECT * FROM bulk_discounts
            WHERE min_items <= ?
            ORDER BY min_items DESC, percent DESC
            LIMIT 1
            """,
            (int(count),),
        ).fetchone()

    def _discount_percentages(
        self, item_count: int, promo_percent: int
    ) -> tuple[int, int, int, int]:
        global_percent = self.get_global_discount()
        bulk = self.bulk_discount_for_count(item_count)
        bulk_percent = int(bulk["percent"]) if bulk else 0
        bulk_min = int(bulk["min_items"]) if bulk else 0
        total_percent = min(99, max(0, int(promo_percent)) + global_percent + bulk_percent)
        return global_percent, bulk_percent, bulk_min, total_percent

    # ---------- offer acceptance ----------

    def is_offer_accepted(self, user_id: int) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM offer_acceptances WHERE user_id = ?", (int(user_id),)
        ).fetchone()
        return bool(row)

    def toggle_offer(self, user_id: int) -> bool:
        with self._lock, self._conn:
            exists = self._conn.execute(
                "SELECT 1 FROM offer_acceptances WHERE user_id = ?", (int(user_id),)
            ).fetchone()
            if exists:
                self._conn.execute(
                    "DELETE FROM offer_acceptances WHERE user_id = ?", (int(user_id),)
                )
                return False
            self._conn.execute(
                "INSERT INTO offer_acceptances(user_id, accepted_at) VALUES(?, ?)",
                (int(user_id), to_iso(utcnow())),
            )
            return True

    def clear_offer(self, user_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM offer_acceptances WHERE user_id = ?", (int(user_id),)
            )

    # ---------- cart totals ----------

    def calc_cart(self, user_id: int) -> CartTotals:
        items = self.get_cart_items(user_id)
        subtotal = sum(int(item["price_rub"]) for item in items)
        promo = self.get_active_promo_for_user(user_id)
        promo_percent = int(promo["percent"]) if promo else 0
        global_percent, bulk_percent, bulk_min, total_percent = self._discount_percentages(
            len(items), promo_percent
        )
        discount = (subtotal * total_percent) // 100 if total_percent else 0
        return CartTotals(
            items=items,
            subtotal=subtotal,
            discount=discount,
            total=subtotal - discount,
            promo_code=str(promo["code"]) if promo else None,
            promo_percent=promo_percent,
            global_percent=global_percent,
            bulk_percent=bulk_percent,
            bulk_min_items=bulk_min,
        )

    # ---------- orders ----------

    def _cart_items_for_checkout(self, user_id: int) -> list[sqlite3.Row]:
        return self._conn.execute(
            """
            SELECT p.* FROM cart_items ci
            JOIN products p ON p.id = ci.product_id
            WHERE ci.user_id = ? AND p.is_active = 1
            ORDER BY p.sort, p.id
            """,
            (int(user_id),),
        ).fetchall()

    def _promo_for_checkout(self, user_id: int) -> tuple[sqlite3.Row | None, int]:
        promo = self._conn.execute(
            """
            SELECT p.* FROM users u JOIN promos p ON p.code = u.promo_code
            WHERE u.user_id = ?
            """,
            (int(user_id),),
        ).fetchone()
        if not self._promo_is_valid(promo):
            promo = None
        return promo, (int(promo["percent"]) if promo else 0)

    def _insert_order_locked(
        self,
        *,
        user_id: int,
        items: list[sqlite3.Row],
        subtotal: int,
        discount: int,
        promo_code: str | None,
        platform: str,
        apple_account: str,
        now: str,
    ) -> int:
        total = subtotal - discount
        cur = self._conn.execute(
            """
            INSERT INTO orders(
                user_id, status, subtotal, discount, total, promo_code,
                created_at, platform, apple_account
            ) VALUES(?, 'pending', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(user_id),
                subtotal,
                discount,
                total,
                promo_code,
                now,
                platform,
                apple_account,
            ),
        )
        order_id = int(cur.lastrowid)
        self._conn.executemany(
            "INSERT INTO order_items(order_id, product_id, name, price_rub) VALUES(?, ?, ?, ?)",
            [(order_id, int(item["id"]), item["name"], int(item["price_rub"])) for item in items],
        )
        return order_id

    def create_order_from_cart(
        self,
        user_id: int,
        *,
        clear_cart: bool = True,
        clear_offer: bool = True,
        platform: str = "telegram",
    ) -> int:
        now = to_iso(utcnow())
        with self._lock, self._conn:
            items = self._cart_items_for_checkout(user_id)
            if not items:
                raise ValueError("Корзина пуста")
            subtotal = sum(int(item["price_rub"]) for item in items)
            promo, promo_percent = self._promo_for_checkout(user_id)
            _, _, _, total_percent = self._discount_percentages(len(items), promo_percent)
            discount = (subtotal * total_percent) // 100 if total_percent else 0
            order_id = self._insert_order_locked(
                user_id=user_id,
                items=items,
                subtotal=subtotal,
                discount=discount,
                promo_code=str(promo["code"]) if promo else None,
                platform=platform,
                apple_account="",
                now=now,
            )
            if clear_cart:
                self._conn.execute("DELETE FROM cart_items WHERE user_id = ?", (int(user_id),))
            if clear_offer:
                self._conn.execute(
                    "DELETE FROM offer_acceptances WHERE user_id = ?", (int(user_id),)
                )
            return order_id

    def create_orders_by_apple_account(
        self,
        user_id: int,
        accounts_by_product: dict[int, str] | None,
        *,
        clear_cart: bool = True,
        clear_offer: bool = True,
        platform: str = "telegram",
    ) -> list[int]:
        """Создаёт отдельный заказ на каждую группу приложений одного Apple ID."""
        now = to_iso(utcnow())
        mapping = accounts_by_product or {}
        with self._lock, self._conn:
            items = self._cart_items_for_checkout(user_id)
            if not items:
                raise ValueError("Корзина пуста")

            groups: dict[str, list[sqlite3.Row]] = {}
            labels: dict[str, str] = {}
            for item in items:
                raw = str(mapping.get(int(item["id"]), "") or "").strip()
                key = raw.lower() or "__default__"
                labels.setdefault(key, raw)
                groups.setdefault(key, []).append(item)

            subtotal_all = sum(int(item["price_rub"]) for item in items)
            promo, promo_percent = self._promo_for_checkout(user_id)
            _, _, _, total_percent = self._discount_percentages(len(items), promo_percent)
            total_discount = (subtotal_all * total_percent) // 100 if total_percent else 0
            entries = list(groups.items())
            order_ids: list[int] = []
            remaining_discount = total_discount
            for index, (key, group_items) in enumerate(entries):
                subtotal = sum(int(item["price_rub"]) for item in group_items)
                if index == len(entries) - 1:
                    discount = remaining_discount
                elif total_percent:
                    discount = min((subtotal * total_percent) // 100, remaining_discount)
                else:
                    discount = 0
                remaining_discount -= discount
                order_ids.append(
                    self._insert_order_locked(
                        user_id=user_id,
                        items=group_items,
                        subtotal=subtotal,
                        discount=discount,
                        promo_code=str(promo["code"]) if promo else None,
                        platform=platform,
                        apple_account=labels.get(key, ""),
                        now=now,
                    )
                )
            if clear_cart:
                self._conn.execute("DELETE FROM cart_items WHERE user_id = ?", (int(user_id),))
            if clear_offer:
                self._conn.execute(
                    "DELETE FROM offer_acceptances WHERE user_id = ?", (int(user_id),)
                )
            return order_ids

    def set_order_payment(
        self,
        order_id: int,
        payment_id: str | None,
        payment_url: str | None,
        provider: str | None = None,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE orders
                SET payment_id = COALESCE(?, payment_id),
                    payment_url = COALESCE(?, payment_url),
                    payment_provider = COALESCE(?, payment_provider)
                WHERE id = ?
                """,
                (payment_id, payment_url, provider, int(order_id)),
            )

    def get_order(self, order_id: int) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM orders WHERE id = ?", (int(order_id),)).fetchone()

    def get_order_by_public_token(self, token: str) -> sqlite3.Row | None:
        clean = str(token or "").strip()
        if not clean:
            return None
        return self._conn.execute(
            "SELECT * FROM orders WHERE public_token = ?", (clean,)
        ).fetchone()

    def get_order_by_payment_id(self, payment_id: str) -> sqlite3.Row | None:
        clean = str(payment_id or "").strip()
        if not clean:
            return None
        return self._conn.execute(
            "SELECT * FROM orders WHERE payment_id = ? ORDER BY id DESC LIMIT 1",
            (clean,),
        ).fetchone()

    def ensure_public_token(self, order_id: int) -> str:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT public_token FROM orders WHERE id = ?", (int(order_id),)
            ).fetchone()
            if not row:
                return ""
            token = str(row["public_token"] or "").strip()
            if token:
                return token
            for _ in range(5):
                token = "ord_" + secrets.token_urlsafe(9).replace("-", "").replace("_", "")
                exists = self._conn.execute(
                    "SELECT 1 FROM orders WHERE public_token = ?", (token,)
                ).fetchone()
                if not exists:
                    break
            self._conn.execute(
                "UPDATE orders SET public_token = ? WHERE id = ?", (token, int(order_id))
            )
            return token

    def mark_code_requested(self, order_id: int) -> None:
        now = to_iso(utcnow())
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE orders
                SET code_requested_at = ?, code_value = NULL, code_sent_at = NULL
                WHERE id = ?
                """,
                (now, int(order_id)),
            )

    def set_order_code(self, order_id: int, code: str) -> bool:
        """Совместимость со старым API: пишет код в активную заявку или создаёт её."""
        clean = "".join(str(code or "").split())
        if not clean:
            return False
        clean = clean[:32]
        now_dt = utcnow()
        now = to_iso(now_dt)
        expires = to_iso(now_dt + timedelta(minutes=10))
        with self._lock, self._conn:
            order = self._conn.execute(
                "SELECT * FROM orders WHERE id = ?", (int(order_id),)
            ).fetchone()
            if not order:
                return False
            self._expire_code_requests_locked(now)
            row = self._conn.execute(
                """
                SELECT * FROM code_requests
                WHERE order_id = ? AND status IN ('pending', 'fulfilled')
                ORDER BY id DESC LIMIT 1
                """,
                (int(order_id),),
            ).fetchone()
            if row:
                self._conn.execute(
                    """
                    UPDATE code_requests
                    SET code_value = ?, status = 'fulfilled', sent_at = ?
                    WHERE id = ?
                    """,
                    (clean, now, int(row["id"])),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO code_requests(
                        order_id, user_id, apple_account, status, code_value,
                        created_at, expires_at, sent_at
                    ) VALUES(?, ?, ?, 'fulfilled', ?, ?, ?, ?)
                    """,
                    (
                        int(order_id),
                        int(order["user_id"]),
                        str(order["apple_account"] or ""),
                        clean,
                        now,
                        expires,
                        now,
                    ),
                )
            self._conn.execute(
                "UPDATE orders SET code_value = ?, code_sent_at = ? WHERE id = ?",
                (clean, now, int(order_id)),
            )
            return True

    def get_order_items(self, order_id: int) -> list[sqlite3.Row]:
        return self._conn.execute(
            """
            SELECT oi.product_id, oi.name, oi.price_rub,
                   p.sku, p.version, p.ios_min, p.note, p.masked_name,
                   p.install_url, p.yandex_path, p.bundle_id, p.bundle_version, p.instruction,
                   p.is_active, p.category_id
            FROM order_items oi
            LEFT JOIN products p ON p.id = oi.product_id
            WHERE oi.order_id = ?
            ORDER BY oi.rowid
            """,
            (int(order_id),),
        ).fetchall()

    def mark_order_paid(
        self,
        order_id: int,
        support_days: int = 14,
        payment_id: str | None = None,
        allow_canceled: bool = False,
    ) -> bool:
        with self._lock, self._conn:
            order = self._conn.execute("SELECT * FROM orders WHERE id = ?", (int(order_id),)).fetchone()
            if not order:
                return False
            status = order["status"]
            allowed = status == "pending" or (allow_canceled and status == "canceled")
            if not allowed:
                return False
            now = utcnow()
            cur = self._conn.execute(
                """
                UPDATE orders
                SET status = 'paid', paid_at = ?, support_until = ?, payment_id = COALESCE(?, payment_id)
                WHERE id = ? AND status = ?
                """,
                (
                    to_iso(now),
                    to_iso(now + timedelta(days=int(support_days))),
                    payment_id,
                    int(order_id),
                    status,
                ),
            )
            if cur.rowcount == 0:
                return False
            if order["promo_code"]:
                self._conn.execute(
                    "UPDATE promos SET used_count = used_count + 1 WHERE code = ?",
                    (order["promo_code"],),
                )
            return True

    def cancel_order(self, order_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE orders SET status = 'canceled' WHERE id = ? AND status = 'pending'",
                (int(order_id),),
            )
            return cur.rowcount > 0

    def get_user_orders(self, user_id: int, limit: int = 10, offset: int = 0) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
            (int(user_id), int(limit), int(offset)),
        ).fetchall()

    def count_user_orders(self, user_id: int) -> int:
        return int(
            self._conn.execute(
                "SELECT COUNT(*) FROM orders WHERE user_id = ?", (int(user_id),)
            ).fetchone()[0]
        )

    def get_recent_orders(self, limit: int = 8, offset: int = 0) -> list[sqlite3.Row]:
        return self._conn.execute(
            """
            SELECT o.*, u.username, u.first_name
            FROM orders o LEFT JOIN users u ON u.user_id = o.user_id
            ORDER BY o.id DESC LIMIT ? OFFSET ?
            """,
            (int(limit), int(offset)),
        ).fetchall()

    def count_orders(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0])

    def get_pending_payment_orders(self, max_age_hours: int = 48) -> list[sqlite3.Row]:
        cutoff = to_iso(utcnow() - timedelta(hours=int(max_age_hours)))
        return self._conn.execute(
            """
            SELECT * FROM orders
            WHERE status = 'pending' AND payment_id IS NOT NULL AND created_at >= ?
            ORDER BY id
            """,
            (cutoff,),
        ).fetchall()

    def _expire_code_requests_locked(self, now: str) -> None:
        self._conn.execute(
            """
            UPDATE code_requests SET status = 'expired'
            WHERE status IN ('pending', 'fulfilled')
              AND expires_at != '' AND expires_at <= ?
            """,
            (now,),
        )

    def _expire_code_requests(self) -> None:
        with self._lock, self._conn:
            self._expire_code_requests_locked(to_iso(utcnow()))

    def create_code_request(
        self,
        order_id: int,
        user_id: int,
        apple_account: str = "",
        ttl_minutes: int = 10,
        max_per_hour: int = 5,
    ) -> sqlite3.Row | None:
        now_dt = utcnow()
        now = to_iso(now_dt)
        expires = to_iso(now_dt + timedelta(minutes=max(0, int(ttl_minutes))))
        cutoff = to_iso(now_dt - timedelta(hours=1))
        account = str(apple_account or "").strip()
        with self._lock, self._conn:
            count = self._conn.execute(
                """
                SELECT COUNT(*) FROM code_requests
                WHERE order_id = ? AND apple_account = ? AND created_at >= ?
                """,
                (int(order_id), account, cutoff),
            ).fetchone()[0]
            if int(count) >= int(max_per_hour):
                return None
            self._expire_code_requests_locked(now)
            self._conn.execute(
                """
                UPDATE code_requests SET status = 'replaced'
                WHERE order_id = ? AND apple_account = ?
                  AND status IN ('pending', 'fulfilled')
                """,
                (int(order_id), account),
            )
            cur = self._conn.execute(
                """
                INSERT INTO code_requests(
                    order_id, user_id, apple_account, status, created_at, expires_at
                ) VALUES(?, ?, ?, 'pending', ?, ?)
                """,
                (int(order_id), int(user_id), account, now, expires),
            )
            request_id = int(cur.lastrowid)
            self._conn.execute(
                """
                UPDATE orders
                SET code_requested_at = ?, code_value = NULL, code_sent_at = NULL
                WHERE id = ?
                """,
                (now, int(order_id)),
            )
            return self._conn.execute(
                "SELECT * FROM code_requests WHERE id = ?", (request_id,)
            ).fetchone()

    def get_code_request(self, request_id: int) -> sqlite3.Row | None:
        self._expire_code_requests()
        return self._conn.execute(
            "SELECT * FROM code_requests WHERE id = ?", (int(request_id),)
        ).fetchone()

    def get_latest_code_request(
        self, order_id: int, apple_account: str = ""
    ) -> sqlite3.Row | None:
        self._expire_code_requests()
        return self._conn.execute(
            """
            SELECT * FROM code_requests
            WHERE order_id = ? AND apple_account = ?
            ORDER BY id DESC LIMIT 1
            """,
            (int(order_id), str(apple_account or "").strip()),
        ).fetchone()

    def get_active_code_request(
        self, order_id: int, apple_account: str = ""
    ) -> sqlite3.Row | None:
        self._expire_code_requests()
        return self._conn.execute(
            """
            SELECT * FROM code_requests
            WHERE order_id = ? AND apple_account = ?
              AND status IN ('pending', 'fulfilled')
            ORDER BY id DESC LIMIT 1
            """,
            (int(order_id), str(apple_account or "").strip()),
        ).fetchone()

    def fulfill_code_request(
        self, request_id: int, code: str, admin_id: int | None = None
    ) -> tuple[str, sqlite3.Row | None]:
        clean = str(code or "").strip()[:32]
        if not clean:
            return "invalid", None
        now_dt = utcnow()
        now = to_iso(now_dt)
        with self._lock, self._conn:
            self._expire_code_requests_locked(now)
            row = self._conn.execute(
                "SELECT * FROM code_requests WHERE id = ?", (int(request_id),)
            ).fetchone()
            if not row:
                return "missing", None
            status = str(row["status"] or "")
            if status == "expired":
                return "expired", row
            if status not in ("pending", "fulfilled"):
                return "closed", row
            expires_dt = parse_iso(row["expires_at"]) if row["expires_at"] else None
            if expires_dt is None or expires_dt <= now_dt:
                self._conn.execute(
                    "UPDATE code_requests SET status = 'expired' WHERE id = ?",
                    (int(request_id),),
                )
                row = self._conn.execute(
                    "SELECT * FROM code_requests WHERE id = ?", (int(request_id),)
                ).fetchone()
                return "expired", row
            result_status = "updated" if status == "fulfilled" else "ok"
            self._conn.execute(
                """
                UPDATE code_requests
                SET code_value = ?, status = 'fulfilled', sent_at = ?,
                    answered_by = COALESCE(?, answered_by)
                WHERE id = ?
                """,
                (clean, now, admin_id, int(request_id)),
            )
            self._conn.execute(
                "UPDATE orders SET code_value = ?, code_sent_at = ? WHERE id = ?",
                (clean, now, int(row["order_id"])),
            )
            updated = self._conn.execute(
                "SELECT * FROM code_requests WHERE id = ?", (int(request_id),)
            ).fetchone()
            return result_status, updated

    def add_code_request(self, order_id: int, user_id: int, max_per_hour: int = 5) -> bool:
        return (
            self.create_code_request(order_id, user_id, max_per_hour=max_per_hour) is not None
        )

    def add_code_request_message(
        self,
        request_id: int,
        admin_id: int,
        chat_id: int,
        message_id: int,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO code_request_messages(
                    request_id, admin_id, chat_id, message_id, created_at
                ) VALUES(?, ?, ?, ?, ?)
                ON CONFLICT(request_id, admin_id, chat_id, message_id) DO NOTHING
                """,
                (
                    int(request_id),
                    int(admin_id),
                    int(chat_id),
                    int(message_id),
                    to_iso(utcnow()),
                ),
            )

    def get_code_request_messages(self, request_id: int) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM code_request_messages WHERE request_id = ? ORDER BY id",
            (int(request_id),),
        ).fetchall()

    def find_code_request_by_message(
        self, chat_id: int, message_id: int
    ) -> sqlite3.Row | None:
        return self._conn.execute(
            """
            SELECT cr.*, crm.chat_id AS reply_chat_id, crm.message_id AS reply_message_id
            FROM code_request_messages crm
            JOIN code_requests cr ON cr.id = crm.request_id
            WHERE crm.chat_id = ? AND crm.message_id = ?
            ORDER BY crm.id DESC LIMIT 1
            """,
            (int(chat_id), int(message_id)),
        ).fetchone()

    # ---------- support ----------

    def save_support_message(
        self,
        user_id: int,
        user_message_id: int | None,
        admin_id: int,
        admin_chat_id: int,
        admin_message_id: int,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO support_messages (
                    user_id, user_message_id, admin_id,
                    admin_chat_id, admin_message_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    int(user_id),
                    int(user_message_id) if user_message_id is not None else None,
                    int(admin_id),
                    int(admin_chat_id),
                    int(admin_message_id),
                    to_iso(utcnow()),
                ),
            )

    def find_support_request(
        self, chat_id: int, message_id: int
    ) -> sqlite3.Row | None:
        return self._conn.execute(
            """
            SELECT * FROM support_messages
            WHERE admin_chat_id = ? AND admin_message_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (int(chat_id), int(message_id)),
        ).fetchone()

    # ---------- support tickets ----------

    def create_support_ticket(self, user_id: int, text: str, subject: str = "") -> int:
        clean = (text or "").strip()
        if not clean:
            raise ValueError("Текст обращения не может быть пустым")
        now = to_iso(utcnow())
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO support_tickets (user_id, subject, status, created_at, updated_at)
                VALUES (?, ?, 'open', ?, ?)
                """,
                (int(user_id), (subject or "").strip()[:200], now, now),
            )
            ticket_id = int(cur.lastrowid)
            self._conn.execute(
                """
                INSERT INTO support_ticket_messages
                    (ticket_id, author_id, direction, text, created_at)
                VALUES (?, ?, 'user', ?, ?)
                """,
                (ticket_id, int(user_id), clean, now),
            )
        return ticket_id

    def get_user_support_tickets(
        self, user_id: int, limit: int = 10
    ) -> list[sqlite3.Row]:
        return self._conn.execute(
            """
            SELECT * FROM support_tickets
            WHERE user_id = ?
            ORDER BY updated_at DESC, id DESC
            LIMIT ?
            """,
            (int(user_id), int(limit)),
        ).fetchall()

    def get_support_ticket(self, ticket_id: int) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM support_tickets WHERE id = ?",
            (int(ticket_id),),
        ).fetchone()

    def get_support_ticket_for_user(
        self, ticket_id: int, user_id: int
    ) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM support_tickets WHERE id = ? AND user_id = ?",
            (int(ticket_id), int(user_id)),
        ).fetchone()

    def get_support_ticket_messages(
        self, ticket_id: int, limit: int = 5
    ) -> list[sqlite3.Row]:
        return self._conn.execute(
            """
            SELECT * FROM (
                SELECT * FROM support_ticket_messages
                WHERE ticket_id = ?
                ORDER BY id DESC
                LIMIT ?
            )
            ORDER BY id ASC
            """,
            (int(ticket_id), max(1, int(limit))),
        ).fetchall()

    def add_support_ticket_message(
        self, ticket_id: int, author_id: int, direction: str, text: str
    ) -> bool:
        clean = (text or "").strip()
        if not clean:
            return False
        now = to_iso(utcnow())
        status = "answered" if direction == "admin" else "open"
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE support_tickets SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, int(ticket_id)),
            )
            if cur.rowcount == 0:
                return False
            self._conn.execute(
                """
                INSERT INTO support_ticket_messages
                    (ticket_id, author_id, direction, text, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (int(ticket_id), int(author_id), direction, clean, now),
            )
        return True

    def close_support_ticket(self, ticket_id: int, user_id: int) -> bool:
        now = to_iso(utcnow())
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                UPDATE support_tickets
                SET status = 'closed', updated_at = ?
                WHERE id = ? AND user_id = ? AND status != 'closed'
                """,
                (now, int(ticket_id), int(user_id)),
            )
            return cur.rowcount > 0

    def save_support_ticket_admin_notification(
        self,
        ticket_id: int,
        admin_id: int,
        admin_chat_id: int,
        admin_message_id: int,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO support_ticket_admin_messages (
                    ticket_id, admin_id, admin_chat_id, admin_message_id, created_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    int(ticket_id),
                    int(admin_id),
                    int(admin_chat_id),
                    int(admin_message_id),
                    to_iso(utcnow()),
                ),
            )

    def find_support_ticket_by_admin_message(
        self, chat_id: int, message_id: int
    ) -> sqlite3.Row | None:
        return self._conn.execute(
            """
            SELECT t.*
            FROM support_ticket_admin_messages m
            JOIN support_tickets t ON t.id = m.ticket_id
            WHERE m.admin_chat_id = ? AND m.admin_message_id = ?
            ORDER BY m.id DESC LIMIT 1
            """,
            (int(chat_id), int(message_id)),
        ).fetchone()

    # ---------- stats ----------

    def get_user_stats(self, user_id: int) -> dict[str, int]:
        now = to_iso(utcnow())
        paid = self._conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(total), 0) AS spent FROM orders "
            "WHERE user_id = ? AND status = 'paid'",
            (int(user_id),),
        ).fetchone()
        active = self._conn.execute(
            """
            SELECT COUNT(*) FROM orders o JOIN order_items oi ON oi.order_id = o.id
            WHERE o.user_id = ? AND o.status = 'paid' AND o.support_until >= ?
            """,
            (int(user_id), now),
        ).fetchone()[0]
        return {
            "paid_orders": int(paid["cnt"]),
            "spent": int(paid["spent"]),
            "active_links": int(active),
        }

    def get_stats(self) -> dict[str, int]:
        users = int(self._conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
        products = int(self._conn.execute("SELECT COUNT(*) FROM products WHERE is_active = 1").fetchone()[0])
        paid = self._conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(total), 0) AS revenue FROM orders WHERE status = 'paid'"
        ).fetchone()
        pending = int(
            self._conn.execute("SELECT COUNT(*) FROM orders WHERE status = 'pending'").fetchone()[0]
        )
        total = int(self._conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0])
        return {
            "users": users,
            "products": products,
            "orders_total": total,
            "paid_orders": int(paid["cnt"]),
            "revenue": int(paid["revenue"]),
            "pending_orders": pending,
        }
