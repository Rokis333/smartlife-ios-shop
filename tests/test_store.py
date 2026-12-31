import json
from pathlib import Path

import pytest

from db import Database

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "test.db")
    payload = json.loads((ROOT / "data" / "catalog.json").read_text(encoding="utf-8"))
    database.import_catalog(payload)
    yield database
    database.close()


def first_product(db, index=0):
    return db.list_products(active_only=True)[index]


def test_catalog_import_and_validation(db):
    assert len(db.get_categories_with_counts()) == 3
    assert db.count_products() == 12
    assert len(db.list_hits()) == 3
    with pytest.raises(ValueError):
        db.import_catalog(
            {
                "categories": [{"slug": "a", "title": "A"}],
                "products": [{"sku": "x", "name": "X", "category": "missing"}],
            }
        )


def test_cart_toggle_add_remove(db):
    db.ensure_user(1, "u", "User")
    p1, p2 = first_product(db, 0), first_product(db, 1)
    assert db.toggle_cart(1, int(p1["id"])) is True
    assert db.toggle_cart(1, int(p2["id"])) is True
    totals = db.calc_cart(1)
    assert totals.count == 2
    assert totals.subtotal == int(p1["price_rub"]) + int(p2["price_rub"])
    assert totals.discount == 0
    assert totals.total == totals.subtotal
    assert db.toggle_cart(1, int(p1["id"])) is False
    totals = db.calc_cart(1)
    assert totals.count == 1
    assert totals.subtotal == int(p2["price_rub"])


def test_promo_and_paid_order_flow(db):
    db.ensure_user(1, "u", "User")
    p1, p2 = first_product(db, 0), first_product(db, 1)
    db.toggle_cart(1, int(p1["id"]))
    db.toggle_cart(1, int(p2["id"]))
    db.upsert_promo("NEWYEAR", 15, max_uses=1)
    db.set_user_promo(1, "NEWYEAR")
    totals = db.calc_cart(1)
    subtotal = int(p1["price_rub"]) + int(p2["price_rub"])
    expected_discount = subtotal * 15 // 100
    assert totals.subtotal == subtotal
    assert totals.discount == expected_discount
    assert totals.total == subtotal - expected_discount
    assert totals.promo_code == "NEWYEAR"

    assert db.toggle_offer(1) is True
    assert db.is_offer_accepted(1) is True
    order_id = db.create_order_from_cart(1)
    order = db.get_order(order_id)
    assert order["status"] == "pending"
    assert order["subtotal"] == subtotal
    assert order["discount"] == expected_discount
    assert order["total"] == subtotal - expected_discount
    assert order["promo_code"] == "NEWYEAR"
    assert db.calc_cart(1).is_empty
    assert db.is_offer_accepted(1) is False
    items = db.get_order_items(order_id)
    assert [int(i["product_id"]) for i in items] == [int(p1["id"]), int(p2["id"])]
    assert db.get_promo("NEWYEAR")["used_count"] == 0

    assert db.mark_order_paid(order_id, 14, "pay-1") is True
    order = db.get_order(order_id)
    assert order["status"] == "paid"
    assert order["paid_at"] and order["support_until"]
    assert order["payment_id"] == "pay-1"
    assert db.get_promo("NEWYEAR")["used_count"] == 1
    assert db.mark_order_paid(order_id, 14) is False

    stats = db.get_user_stats(1)
    assert stats["paid_orders"] == 1
    assert stats["spent"] == subtotal - expected_discount
    assert stats["active_links"] == 2
    overall = db.get_stats()
    assert overall["paid_orders"] == 1
    assert overall["revenue"] == subtotal - expected_discount
    assert overall["products"] == 12


def test_promo_limit_and_inactive(db):
    db.ensure_user(1, "u1", "User1")
    db.ensure_user(2, "u2", "User2")
    db.upsert_promo("ONCE", 10, max_uses=1)
    db.set_user_promo(1, "ONCE")
    db.set_user_promo(2, "ONCE")
    assert db.get_active_promo_for_user(1) is not None
    db.toggle_cart(1, int(first_product(db)["id"]))
    order_id = db.create_order_from_cart(1)
    db.mark_order_paid(order_id, 14)
    assert db.get_active_promo_for_user(1) is None
    assert db.get_active_promo_for_user(2) is None
    totals = db.calc_cart(2)
    assert totals.promo_percent == 0


def test_order_without_clearing_cart_and_cancel(db):
    db.ensure_user(1, "u", "User")
    db.toggle_cart(1, int(first_product(db)["id"]))
    db.toggle_offer(1)
    order_id = db.create_order_from_cart(1, clear_cart=False, clear_offer=False)
    assert db.calc_cart(1).count == 1
    assert db.is_offer_accepted(1) is True
    assert db.cancel_order(order_id) is True
    assert db.cancel_order(order_id) is False
    assert db.get_order(order_id)["status"] == "canceled"
    assert db.mark_order_paid(order_id, 14) is False


def test_live_product_link_used_for_order_items(db):
    db.ensure_user(1, "u", "User")
    product = first_product(db)
    db.toggle_cart(1, int(product["id"]))
    order_id = db.create_order_from_cart(1)
    db.mark_order_paid(order_id, 14)
    new_url = "https://example.com/fresh-link"
    assert db.update_product(int(product["id"]), install_url=new_url) is True
    items = db.get_order_items(order_id)
    assert items[0]["install_url"] == new_url
    assert items[0]["name"] == product["name"]


def test_code_request_rate_limit(db):
    db.ensure_user(1, "u", "User")
    db.toggle_cart(1, int(first_product(db)["id"]))
    order_id = db.create_order_from_cart(1)
    db.mark_order_paid(order_id, 14)
    results = [db.add_code_request(order_id, 1) for _ in range(6)]
    assert results == [True, True, True, True, True, False]


def test_reimport_updates_products(db):
    db.ensure_user(1, "u", "User")
    payload = json.loads((ROOT / "data" / "catalog.json").read_text(encoding="utf-8"))
    payload["products"][0]["price_rub"] = 500
    payload["products"][0]["name"] = "Обновлённое имя"
    cats, prods = db.import_catalog(payload)
    assert cats == 3 and prods == 12
    product = db.get_product(1)
    assert product["price_rub"] == 500
    assert product["name"] == "Обновлённое имя"
    assert db.count_products() == 12


def test_reimport_deactivates_products_missing_from_catalog(db):
    payload = json.loads((ROOT / "data" / "catalog.json").read_text(encoding="utf-8"))
    payload["products"] = [p for p in payload["products"] if p["sku"] == "sber"]
    cats, prods = db.import_catalog(payload)
    assert cats == 3 and prods == 1
    active = db.list_products(active_only=True)
    assert [p["sku"] for p in active] == ["sber"]
    assert db.count_products(active_only=False) == 12
    counts = {c["slug"]: int(c["product_count"]) for c in db.get_categories_with_counts()}
    assert counts == {"banks": 1, "russian": 0, "foreign": 0}
