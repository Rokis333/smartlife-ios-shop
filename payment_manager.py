from __future__ import annotations

from config import Settings
from payments import (
    PLATEGA_PAYMENT_METHODS,
    CryptoBotClient,
    PaymentError,
    PlategaClient,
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
        self.platega: PlategaClient | None = None
        self.cryptobot: CryptoBotClient | None = None
        # Хуки платформенных адаптеров (VK Pay, MAX Pay): метод -> async callable.
        self._native_create: dict = {}
        self._native_check: dict = {}
        if settings.platega_configured:
            self.platega = PlategaClient(
                settings.platega_merchant_id,
                settings.platega_secret,
                settings.platega_api_url,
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
            if method in PLATEGA_PAYMENT_METHODS:
                ok = (not self.live) or self.platega is not None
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
            if method == "platega_card":
                label = f"💳 Карта (Platega) · {money(total_rub)}"
            elif method == "platega_qr":
                label = f"📱 QR / СБП (Platega) · {money(total_rub)}"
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
        if method in PLATEGA_PAYMENT_METHODS:
            if not self.platega:
                raise PaymentError(
                    "Platega не настроена: добавьте PLATEGA_MERCHANT_ID и PLATEGA_SECRET"
                )
            platform = ""
            if "platform" in order.keys():
                platform = str(order["platform"] or "").strip().lower()
            buyer_email = (
                f"{int(order['user_id'])}@telegram.org"
                if platform == "telegram"
                else f"{int(order['user_id'])}@mail.ru"
            )
            data = await self.platega.create_payment(
                amount_rub=int(order["total"]),
                description=f"Заказ #{int(order['id'])}",
                return_url=return_url,
                payment_method=PLATEGA_PAYMENT_METHODS[method],
                order_id=int(order["id"]),
                user_id=int(order["user_id"]),
                buyer_email=buyer_email,
            )
            transaction_id = data.get("transactionId") or data.get("id")
            if not transaction_id:
                raise PaymentError("Platega не вернула идентификатор платежа")
            url = data.get("redirect") or ""
            if not url and str(data.get("status") or "").upper() != "CONFIRMED":
                raise PaymentError("Platega не вернула ссылку на оплату")
            return str(transaction_id), str(url)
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
        if provider in PLATEGA_PAYMENT_METHODS:
            if not self.platega or not order["payment_id"]:
                return "pending"
            data = await self.platega.get_transaction(str(order["payment_id"]))
            status = str(data.get("status") or "").upper()
            if status == "CONFIRMED":
                return "paid"
            if status in ("CANCELED", "CHARGEBACKED"):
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
        if self.platega is not None:
            await self.platega.close()
        if self.cryptobot is not None:
            await self.cryptobot.close()
