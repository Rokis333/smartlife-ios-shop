import asyncio
import json
from datetime import timedelta
from pathlib import Path

from config import Content, Settings
from db import Database
from handlers.admin import AdminForm, build_admin_router
from utils import to_iso, utcnow

ROOT = Path(__file__).resolve().parents[1]


def make_db(tmp_path):
    db = Database(tmp_path / "admin_panel.db")
    payload = json.loads((ROOT / "data" / "catalog.json").read_text(encoding="utf-8"))
    db.import_catalog(payload)
    return db


def test_discounts_and_promo_limits(tmp_path):
    db = make_db(tmp_path)
    db.ensure_user(1, "buyer", "Покупатель")
    products = db.list_products(active_only=True)
    for product in products[:2]:
        db.toggle_cart(1, int(product["id"]))
    db.toggle_offer(1)
    base = sum(int(p["price_rub"]) for p in products[:2])

    db.set_global_discount(10)
    totals = db.calc_cart(1)
    assert totals.global_percent == 10 and totals.bulk_percent == 0
    assert totals.discount == base * 10 // 100

    db.upsert_bulk_discount(2, 5)
    assert db.list_bulk_discounts()[0]["min_items"] == 2
    totals = db.calc_cart(1)
    assert totals.bulk_percent == 5 and totals.bulk_min_items == 2
    assert totals.discount == base * 15 // 100

    db.upsert_promo("USES10", 10, max_uses=1, limit_type="uses")
    db.set_user_promo(1, "USES10")
    totals = db.calc_cart(1)
    assert totals.promo_percent == 10 and totals.discount == base * 25 // 100
    order_id = db.create_order_from_cart(1)
    order = db.get_order(order_id)
    assert int(order["discount"]) == base * 25 // 100
    assert int(order["total"]) == int(order["subtotal"]) - int(order["discount"])
    db.mark_order_paid(order_id, 14)
    assert db.get_active_promo_for_user(1) is None

    assert db.upsert_promo("FUTURE", 12, expires_at=to_iso(utcnow() + timedelta(days=2)), limit_type="until") == "FUTURE"
    db.set_user_promo(1, "FUTURE")
    assert db.get_active_promo_for_user(1) is not None
    db.upsert_promo("PAST", 12, expires_at=to_iso(utcnow() - timedelta(days=1)), limit_type="until")
    db.set_user_promo(1, "PAST")
    assert db.get_active_promo_for_user(1) is None

    assert db.set_promo_active("PAST", False) is True
    assert db.get_promo("PAST")["is_active"] == 0
    assert db.delete_promo("PAST") is True
    assert db.get_promo("PAST") is None

    level = db.list_bulk_discounts()[0]
    db.upsert_bulk_discount(2, 7)
    assert int(db.list_bulk_discounts()[0]["percent"]) == 7
    assert db.delete_bulk_discount(int(level["id"])) is True
    db.close()


def test_admin_panel_has_discount_and_promo_handlers(tmp_path):
    db = make_db(tmp_path)
    settings = Settings(admin_ids=(999,))
    router = build_admin_router(db, settings, Content(), ROOT / "data" / "catalog.json")
    message_names = {getattr(h.callback, "__name__", "") for h in router.message.handlers}
    callback_names = {getattr(h.callback, "__name__", "") for h in router.callback_query.handlers}
    for name in (
        "adm_price_step",
        "adm_global_step",
        "adm_bulk_step",
        "adm_promo_code_step",
        "adm_promo_percent_step",
        "adm_promo_uses_step",
        "adm_promo_until_step",
    ):
        assert name in message_names
    for name in (
        "cb_adm_discounts",
        "cb_adm_promos",
        "cb_adm_price",
        "cb_adm_global_set",
        "cb_adm_bulk_add",
        "cb_adm_bulk_edit",
        "cb_adm_bulk_del",
        "cb_adm_promo_new",
        "cb_adm_promo_type",
        "cb_adm_promo_toggle",
        "cb_adm_promo_del",
    ):
        assert name in callback_names
    assert hasattr(AdminForm, "waiting_price")
    assert hasattr(AdminForm, "promo_limit_until")
    db.close()
