from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from config import Settings

DEFAULT_ACCOUNT_KEY = "default"


def normalize_account_key(login: str) -> str:
    clean = str(login or "").strip().lower()
    return clean or DEFAULT_ACCOUNT_KEY


def apple_account_for_sku(settings: Settings, sku: Any) -> tuple[str, str]:
    key = str(sku or "").strip().lower()
    if key:
        account = settings.apple_id_accounts.get(key)
        if account and str(account[0] or "").strip():
            return str(account[0]).strip(), str(account[1] or "")
    return (settings.apple_id_login or "").strip(), settings.apple_id_password or ""


def apple_account_for_item(item: Any, settings: Settings) -> tuple[str, str]:
    try:
        sku = item["sku"]
    except (KeyError, IndexError, TypeError):
        sku = getattr(item, "sku", "") if not isinstance(item, dict) else item.get("sku", "")
    return apple_account_for_sku(settings, sku)


@dataclass
class AppleAccountGroup:
    key: str
    login: str
    password: str
    items: list[Any]

    @property
    def label(self) -> str:
        return self.login or "Apple ID не настроен"


def group_items_by_apple_account(items: list[Any], settings: Settings) -> list[AppleAccountGroup]:
    groups: dict[str, AppleAccountGroup] = {}
    for item in items:
        login, password = apple_account_for_item(item, settings)
        key = normalize_account_key(login)
        group = groups.get(key)
        if group is None:
            group = AppleAccountGroup(key=key, login=login, password=password, items=[])
            groups[key] = group
        group.items.append(item)
        if not group.login and login:
            group.login = login
        if not group.password and password:
            group.password = password
    return list(groups.values())


def account_for_cart_items(items: list[Any], settings: Settings) -> dict[int, str]:
    """Возвращает карту product_id -> Apple ID (логин) для разбивки заказа."""
    result: dict[int, str] = {}
    for item in items:
        login, _ = apple_account_for_item(item, settings)
        result[int(item["id"])] = login
    return result
