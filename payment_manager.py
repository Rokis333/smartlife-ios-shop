from __future__ import annotations

from config import Settings
from payments import (
    CryptoBotClient,
    PaymentError,
    YooKassaClient,
    method_label,
    stars_for_rub,
)
from utils import money

# Методы, которые обрабатываются на стороне платформенных адаптеров (ВК/MAX).
PLATFORM_NATIVE_METHODS = {"vk_pay", "max_pay"}


def platform_methods_setting(settings: Settings, platform: str) -> str:
    if platform == "telegram":
        return settings.telegram_payment_methods
    if platform == "vk":
        return settings.vk_payment_methods
    if platform == "max":
        return settings.max_payment_methods
    return ""


class PaymentManager:
    """Единая точка создания/проверки платежей для всех площадок."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.live = settings.payment_mode == "live"
        self.yookassa: YooKassaClient | None = None
        self.cryptobot: CryptoBotClient | None = None
        # Хуки платформенных адаптеров (VK Pay, MAX Pay): метод -> async callable.
        self._native_create: dict = {}
        self._native_check: dict = {}
        if settings.yookassa_configured:
            self.yookassa = YooKassaClient(
                settings.yookassa_shop_id,
                settings.yookassa_secret_key,
                settings.yookassa_api_url,
                proxy_url=settings.proxy_url or None,
            )
        if settings.cryptobot_configured:
            self.cryptobot = CryptoBotClient(
                settings.cryptobot_token,
                settings.cryptobot_api_url,
                proxy_url=settings.proxy_url or None,
            )

    def register_native(self, method: str, create_handler, check_handler=None) -> None:
        """Регистрирует платформенный способ оплаты (vk_pay/max_pay) из адаптера площадки."""
        if method not in PLATFORM_NATIVE_METHODS:
            raise ValueError(f"Не платформенный метод: {method}")
        self._native_create[method] = create_handler
        if check_handler is not None:
            self._native_check[method] = check_handler

    def available_methods(self, platform: str = "telegram") -> list[str]:
        result: list[str] = []
        for method in platform_methods_setting(self.settings, platform).split(","):
            method = method.strip().lower()
            if not method or method in result:
                continue
            if method in ("yoomoney_card", "yoomoney_qr"):
                ok = (not self.live) or self.yookassa is not None
            elif method == "cryptobot":
                ok = platform == "telegram" and ((not self.live) or self.cryptobot is not None)
            elif method == "telegram_stars":
                ok = platform == "telegram" and self.settings.stars_per_rub > 0
            elif method in PLATFORM_NATIVE_METHODS:
                # Доступен, только если адаптер площадки зарегистрировал обработчик.
                ok = method in self._native_create and (
                    platform == "vk" if method == "vk_pay" else platform == "max"
                )
            else:
                ok = False
            if ok:
                result.append(method)
        return result

    def labels(self, platform: str, total_rub: int) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for method in self.available_methods(platform):
            if method == "yoomoney_card":
                label = f"💳 Карта (ЮMoney) · {money(total_rub)}"
            elif method == "yoomoney_qr":
                label = f"📱 QR / СБП (ЮMoney) · {money(total_rub)}"
            elif method == "telegram_stars":
                label = f"⭐ Звёзды Telegram · {stars_for_rub(self.settings.stars_per_rub, total_rub)} ⭐"
            elif method == "cryptobot":
                label = f"🪙 CryptoBot · {money(total_rub)}"
            else:
                label = f"{method_label(method)} · {money(total_rub)}"
            out.append((method, label))
        return out

    async def create_payment(self, method: str, order, return_url: str) -> tuple[str, str]:
        """Создаёт удалённый платёж (кроме Telegram Stars). Возвращает (payment_id, payment_url)."""
        if method in ("yoomoney_card", "yoomoney_qr"):
            if not self.yookassa:
                raise PaymentError("ЮMoney/ЮKassa не настроена: добавьте YOOKASSA_SHOP_ID и YOOKASSA_SECRET_KEY")
            data = await self.yookassa.create_payment(
                amount_rub=int(order["total"]),
                description=f"Заказ #{int(order['id'])}",
                return_url=return_url,
                metadata={"order_id": str(order["id"]), "user_id": str(order["user_id"])},
                payment_method_type="sbp" if method == "yoomoney_qr" else None,
            )
            if data.get("status") == "succeeded":
                return str(data.get("id") or ""), ""
            url = (data.get("confirmation") or {}).get("confirmation_url")
            if not url:
                raise PaymentError("ЮKassa не вернула ссылку на оплату")
            return str(data["id"]), str(url)
        if method == "cryptobot":
            if not self.cryptobot:
                raise PaymentError("CryptoBot не настроен: добавьте CRYPTOBOT_TOKEN")
            invoice = await self.cryptobot.create_invoice(
                amount_rub=int(order["total"]),
                description=f"Заказ #{int(order['id'])}",
                payload=f"order:{int(order['id'])}",
            )
            url = (
                invoice.get("bot_invoice_url")
                or invoice.get("mini_app_invoice_url")
                or invoice.get("web_app_invoice_url")
            )
            if not url:
                raise PaymentError("CryptoBot не вернул ссылку на оплату")
            return str(invoice.get("invoice_id")), str(url)
        if method in self._native_create:
            return await self._native_create[method](order, return_url)
        raise PaymentError("Этот способ оплаты пока не подключён")

    async def check_order(self, order) -> str:
        """Возвращает paid / pending / canceled для удалённых платежей."""
        provider = order["payment_provider"] if "payment_provider" in order.keys() else ""
        if provider in ("yoomoney_card", "yoomoney_qr"):
            if not self.yookassa or not order["payment_id"]:
                return "pending"
            data = await self.yookassa.get_payment(str(order["payment_id"]))
            status = data.get("status")
            if status == "succeeded":
                return "paid"
            if status == "canceled":
                return "canceled"
            return "pending"
        if provider == "cryptobot":
            if not self.cryptobot or not order["payment_id"]:
                return "pending"
            invoice = await self.cryptobot.get_invoice(str(order["payment_id"]))
            if not invoice:
                return "pending"
            status = invoice.get("status")
            if status == "paid":
                return "paid"
            if status in ("expired", "cancelled"):
                return "canceled"
            return "pending"
        if provider in self._native_check:
            return await self._native_check[provider](order)
        return "pending"

    async def close(self) -> None:
        if self.yookassa is not None:
            await self.yookassa.close()
        if self.cryptobot is not None:
            await self.cryptobot.close()
