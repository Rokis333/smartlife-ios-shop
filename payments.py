from __future__ import annotations

import json
import math
import uuid
from typing import Any

import aiohttp

METHOD_LABELS = {
    "yoomoney_card": "Карта (ЮMoney)",
    "yoomoney_qr": "QR / СБП (ЮMoney)",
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


class YooKassaClient:
    """Клиент ЮKassa/ЮMoney API (карты и СБП/QR)."""

    def __init__(
        self,
        shop_id: str,
        secret_key: str,
        api_url: str = "https://api.yookassa.ru/v3",
        timeout: float = 25.0,
        proxy_url: str | None = None,
    ) -> None:
        self.shop_id = shop_id
        self.secret_key = secret_key
        self.api_url = api_url.rstrip("/")
        self.timeout = timeout
        self.proxy_url = proxy_url
        self._session: aiohttp.ClientSession | None = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                connector=_proxy_connector(self.proxy_url),
                auth=aiohttp.BasicAuth(self.shop_id, self.secret_key),
                timeout=aiohttp.ClientTimeout(total=self.timeout),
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
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.api_url}{path}"
        try:
            async with self._get_session().request(method, url, json=payload, headers=headers) as response:
                text = await response.text()
                try:
                    data = json.loads(text) if text else {}
                except ValueError:
                    data = {"raw": text}
                if response.status >= 400:
                    description = data.get("description") or data.get("message") or f"HTTP {response.status}"
                    raise PaymentError(str(description))
                if not isinstance(data, dict):
                    raise PaymentError("Неожиданный ответ платёжного API")
                return data
        except PaymentError:
            raise
        except aiohttp.ClientError as exc:
            raise PaymentError(f"Нет связи с платёжным API: {exc}") from exc
        except TimeoutError as exc:
            raise PaymentError("Платёжный API не ответил вовремя") from exc

    async def create_payment(
        self,
        *,
        amount_rub: int,
        description: str,
        return_url: str,
        metadata: dict[str, Any] | None = None,
        idempotence_key: str | None = None,
        payment_method_type: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "amount": {"value": f"{int(amount_rub)}.00", "currency": "RUB"},
            "capture": True,
            "confirmation": {"type": "redirect", "return_url": return_url},
            "description": description[:128],
        }
        if payment_method_type:
            # Для СБП/QR: payment_method_data.type = sbp, подтверждение redirect.
            payload["payment_method_data"] = {"type": payment_method_type}
        if metadata:
            payload["metadata"] = {str(k): str(v) for k, v in metadata.items()}
        headers = {
            "Idempotence-Key": idempotence_key or str(uuid.uuid4()),
            "Content-Type": "application/json",
        }
        return await self._request("POST", "/payments", payload=payload, headers=headers)

    async def get_payment(self, payment_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/payments/{payment_id}")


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
