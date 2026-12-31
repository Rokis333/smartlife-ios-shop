from __future__ import annotations

import aiohttp


class YandexDiskError(RuntimeError):
    pass


class YandexDiskClient:
    """Получает временную прямую ссылку на файл из публичной папки Яндекс.Диска."""

    API_URL = "https://cloud-api.yandex.net/v1/disk/public/resources/download"

    def __init__(self, public_url: str, timeout: float = 30.0) -> None:
        self.public_url = (public_url or "").strip()
        self.timeout = timeout

    async def get_download_url(self, path: str) -> str:
        if not self.public_url:
            raise YandexDiskError("Не настроен YANDEX_DISK_PUBLIC_URL")
        clean_path = str(path or "").strip()
        if not clean_path:
            raise YandexDiskError("Не указан путь к файлу на Яндекс.Диске")
        if not clean_path.startswith("/"):
            clean_path = "/" + clean_path
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    self.API_URL,
                    params={"public_key": self.public_url, "path": clean_path},
                ) as response:
                    if response.status != 200:
                        detail = (await response.text())[:300]
                        raise YandexDiskError(
                            f"Яндекс.Диск вернул HTTP {response.status}: {detail}"
                        )
                    data = await response.json(content_type=None)
        except YandexDiskError:
            raise
        except Exception as exc:
            raise YandexDiskError(f"Не удалось получить ссылку Яндекс.Диска: {exc}") from exc
        href = str((data or {}).get("href") or "").strip()
        if not href.startswith(("http://", "https://")):
            raise YandexDiskError("Яндекс.Диск не вернул ссылку на скачивание")
        return href
