from __future__ import annotations

import json
import math
from typing import Any

import aiohttp

PLATEGA_PAYMENT_METHODS = {
    "platega_card": 11,
    "platega_qr": 2,
}

METHOD_LABELS = {
    "platega_card": "Карта (Platega)",
    "platega_qr": "QR / СБП (Platega)",
    "telegram_stars": "Звёзды Telegram",
    "cryptobot": "CryptoBot",
    "vk_pay": "VK Pay",
    "max_pay": "MAX Pay",
}


class PaymentError(Exception):
    """Ошибка при обращении к платёжному API."""


def method_label(method: str | None) -> str:
    return METHOD_LABELS.get(method or "", method or "—")


def stars_for_rub(rate: float, total_rub: int) -> int:
    if rate <= 0:
        raise PaymentError("Курс звёзд STARS_PER_RUB не настроен")
    return max(1, int(math.ceil(int(total_rub) * float(rate))))


def _proxy_connector(proxy_url: str | None):
    if not proxy_url:
        return None
    from aiohttp_socks import ProxyConnector

    return ProxyConnector.from_url(proxy_url)


class PlategaClient:
    """Клиент Platega API (карты и СБП/QR)."""

    def __init__(
        self,
        merchant_id: str,
        secret: str,
        api_url: str = "https://api.payplatform.cc",
        timeout: float = 25.0,
        proxy_url: str | None = None,
    ) -> None:
        self.merchant_id = merchant_id
        self.secret = secret
        self.api_url = api_url.rstrip("/")
        self.timeout = timeout
        self.proxy_url = proxy_url
        self._session: aiohttp.ClientSession | None = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                connector=_proxy_connector(self.proxy_url),
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                headers={
                    "X-MerchantId": self.merchant_id,
                    "X-Secret": self.secret,
                    "Content-Type": "application/json",
                },
            )
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.api_url}{path}"
        try:
            async with self._get_session().request(method, url, json=payload) as response:
                text = await response.text()
                try:
                    data = json.loads(text) if text else {}
                except ValueError:
                    data = {"raw": text}
                if response.status >= 400:
                    description = (
                        data.get("message")
                        or data.get("description")
                        or f"HTTP {response.status}"
                    )
                    raise PaymentError(str(description))
                if not isinstance(data, dict):
                    raise PaymentError("Неожиданный ответ Platega API")
                return data
        except PaymentError:
            raise
        except aiohttp.ClientError as exc:
            raise PaymentError(f"Нет связи с Platega API: {exc}") from exc
        except TimeoutError as exc:
            raise PaymentError("Platega API не ответил вовремя") from exc

    async def create_payment(
        self,
        *,
        amount_rub: int,
        description: str,
        return_url: str,
        payment_method: int,
        order_id: int,
        user_id: int,
        buyer_email: str,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "paymentMethod": int(payment_method),
            "paymentDetails": {"amount": int(amount_rub), "currency": "RUB"},
            "description": description[:255],
            "return": return_url,
            "failedUrl": return_url,
            "payload": f"order:{int(order_id)}",
            "orderId": str(int(order_id)),
            "metadata": {
                "user_email": buyer_email,
                "userId": str(int(user_id)),
            },
        }
        return await self._request("POST", "/transaction/process", payload=payload)

    async def get_transaction(self, transaction_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/transaction/{transaction_id}")


class CryptoBotClient:
    """Клиент Crypto Pay API (@CryptoBot)."""

    def __init__(
        self,
        token: str,
        api_url: str = "https://pay.crypt.bot/api",
        timeout: float = 25.0,
        proxy_url: str | None = None,
    ) -> None:
        self.token = token
        self.api_url = api_url.rstrip("/")
        self.timeout = timeout
        self.proxy_url = proxy_url
        self._session: aiohttp.ClientSession | None = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                connector=_proxy_connector(self.proxy_url),
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                headers={"Crypto-Pay-API-Token": self.token},
            )
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.api_url}{path}"
        try:
            async with self._get_session().request(method, url, params=params, json=payload) as response:
                text = await response.text()
                try:
                    data = json.loads(text) if text else {}
                except ValueError:
                    data = {}
                if response.status >= 400 or not data.get("ok"):
                    error = data.get("error") or {}
                    message = error.get("message") if isinstance(error, dict) else None
                    raise PaymentError(str(message or f"HTTP {response.status}"))
                result = data.get("result")
                if not isinstance(result, dict):
                    raise PaymentError("Неожиданный ответ CryptoBot API")
                return result
        except PaymentError:
            raise
        except aiohttp.ClientError as exc:
            raise PaymentError(f"Нет связи с CryptoBot API: {exc}") from exc
        except TimeoutError as exc:
            raise PaymentError("CryptoBot API не ответил вовремя") from exc

    async def create_invoice(
        self,
        *,
        amount_rub: int,
        description: str,
        payload: str,
        expires_in: int = 3600,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "currency_type": "fiat",
            "fiat": "RUB",
            "amount": str(int(amount_rub)),
            "description": description[:256],
            "payload": payload[:128],
            "expires_in": int(expires_in),
        }
        return await self._request("POST", "/createInvoice", payload=body)

    async def get_invoice(self, invoice_id: str) -> dict[str, Any] | None:
        result = await self._request("GET", "/getInvoices", params={"invoice_ids": str(invoice_id)})
        items = result.get("items") or []
        return items[0] if items else None
