from __future__ import annotations

PLATFORMS = ("telegram", "vk", "max")

# Внутренние user_id для БД: Telegram оставляем как есть, ВК/MAX уводим в
# отрицательный диапазон, чтобы ID пользователей разных площадок не пересекались.
MAX_NAMESPACE = 10**16


def internal_user_id(platform: str, external_id: int | str) -> int:
    platform = (platform or "telegram").lower()
    ext = int(external_id)
    if platform == "telegram":
        return ext
    if platform == "vk":
        return -abs(ext) if ext != 0 else 0
    if platform == "max":
        return -(MAX_NAMESPACE + abs(ext))
    raise ValueError(f"Неизвестная платформа: {platform}")


def platform_from_internal_id(user_id: int) -> str:
    uid = int(user_id)
    if uid >= 0:
        return "telegram"
    if uid > -MAX_NAMESPACE:
        return "vk"
    return "max"
