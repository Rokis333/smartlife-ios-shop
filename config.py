from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
COVER_PHOTO = BASE_DIR / "assets" / "cover.jpg"
WARNING_PHOTO = BASE_DIR / "assets" / "warning.jpg"

DEFAULT_START_TEXT = (
    "<b>{brand}</b>\n"
    "{tagline}\n"
    "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈\n"
    "• Устанавливаем приложения, которых нет в вашем App Store\n"
    "• Ссылка на установку и пошаговая инструкция приходят сразу после оплаты\n"
    "• Без компьютера и джейлбрейка\n"
    "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈\n"
    "Откройте каталог и выберите нужные приложения."
)

DEFAULT_HOW_IT_WORKS = (
    "<b>Как это работает</b>\n"
    "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈\n"
    "1. Выберите приложения в каталоге и добавьте их в корзину.\n"
    "2. При желании введите промокод.\n"
    "3. Примите условия оферты и оплатите заказ.\n"
    "4. После оплаты бот пришлёт ссылку на установку и инструкцию.\n"
    "5. Если приложение попросит код подтверждения, нажмите «Я отправил(а) код» — поддержка поможет.\n"
    "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈\n"
    "Установка идёт напрямую на устройство, компьютер и джейлбрейк не нужны."
)

DEFAULT_SUPPORT_TEXT = (
    "<b>Поддержка</b>\n"
    "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈\n"
    "Мы на связи {support_hours}.\n"
    "Поможем с установкой, повторно пришлём ссылку, подскажем по оплате и коду подтверждения.\n"
    "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈\n"
    "Опишите вопрос и укажите номер заказа, если он уже есть."
)

DEFAULT_OFFER_TEXT = (
    "<b>Публичная оферта</b>\n"
    "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈\n"
    "Условия оказания услуг, оплаты, возврата и обработки персональных данных.\n"
    "Оформляя заказ, вы соглашаетесь с условиями оказания услуг."
)

DEFAULT_DELIVERY_NOTE = (
    "Ссылка на установку временная. Если она перестала открываться, откройте «Мои заказы» "
    "и нажмите «Прислать ссылки ещё раз». Если приложение попросит код подтверждения, "
    "нажмите «Я отправил(а) код» под карточкой приложения."
)


def _resolve_path(value: str | None, default: Path) -> Path:
    if not value or not value.strip():
        return default
    path = Path(value).expanduser()
    return path if path.is_absolute() else BASE_DIR / path


def _parse_int(value: str | None, default: int, name: str, minimum: int = 1) -> int:
    if value is None or not value.strip():
        return default
    try:
        number = int(value.strip())
    except ValueError as exc:
        raise ValueError(f"{name}: ожидается целое число") from exc
    if number < minimum:
        raise ValueError(f"{name}: значение должно быть не меньше {minimum}")
    return number


def _public_base_url() -> str:
    value = (os.getenv("PUBLIC_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
    if not value:
        domain = (os.getenv("DOMAIN") or "").strip().strip("/")
        if domain:
            value = domain if domain.startswith(("http://", "https://")) else "https://" + domain
    return value.rstrip("/")


def _parse_float(value: str | None, default: float, name: str) -> float:
    if value is None or not value.strip():
        return default
    try:
        number = float(value.strip().replace(",", "."))
    except ValueError as exc:
        raise ValueError(f"{name}: ожидается число") from exc
    if number < 0:
        raise ValueError(f"{name}: значение не может быть отрицательным")
    return number


@dataclass
class Settings:
    bot_token: str = ""
    admin_ids: tuple[int, ...] = ()
    db_path: Path = BASE_DIR / "data" / "shop.db"
    catalog_path: Path = BASE_DIR / "data" / "catalog.json"
    content_path: Path = BASE_DIR / "data" / "content.json"
    payment_mode: str = "demo"  # demo | live
    platega_merchant_id: str = ""
    platega_secret: str = ""
    platega_api_url: str = "https://api.payplatform.cc"
    cryptobot_token: str = ""
    cryptobot_api_url: str = "https://pay.crypt.bot/api"
    stars_per_rub: float = 0.5
    telegram_payment_methods: str = "platega_card,platega_qr,telegram_stars,cryptobot"
    vk_payment_methods: str = "platega_card,platega_qr,vk_pay"
    max_payment_methods: str = "platega_card,platega_qr,max_pay"
    payment_poll_interval: int = 10
    link_ttl_hours: int = 24
    code_ttl_minutes: int = 10
    support_days: int = 14
    proxy_url: str = ""
    public_base_url: str = ""
    support_url: str = ""
    web_host: str = "0.0.0.0"
    web_port: int = 8080
    yandex_disk_public_url: str = ""
    apple_id_login: str = ""
    apple_id_password: str = ""
    apple_id_accounts: dict[str, tuple[str, str]] = field(default_factory=dict)
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> "Settings":
        load_dotenv(env_file or (BASE_DIR / ".env"))
        mode = (os.getenv("PAYMENT_MODE") or "demo").strip().lower()
        if mode == "yookassa":
            mode = "live"
        if mode not in ("demo", "live"):
            raise ValueError("PAYMENT_MODE должен быть demo или live")
        admin_ids: list[int] = []
        raw_ids = os.getenv("ADMIN_IDS", "")
        for part in raw_ids.replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            if not part.lstrip("-").isdigit():
                raise ValueError("ADMIN_IDS: укажите числовые Telegram ID через запятую")
            admin_ids.append(int(part))
        data_dir = (os.getenv("DATA_DIR") or "").strip()
        default_db = Path(data_dir) / "shop.db" if data_dir else BASE_DIR / "data" / "shop.db"
        env_upper = {key.upper(): value for key, value in os.environ.items()}
        apple_accounts: dict[str, tuple[str, str]] = {}
        for key, value in env_upper.items():
            if not (key.startswith("APPLE_ID_") and key.endswith("_LOGIN")):
                continue
            sku = key[len("APPLE_ID_") : -len("_LOGIN")].strip().lower()
            login = (value or "").strip()
            if not sku or not login:
                continue
            password = (env_upper.get(f"APPLE_ID_{sku.upper()}_PASSWORD") or "").strip()
            apple_accounts[sku] = (login, password)
        return cls(
            bot_token=(os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN") or "").strip(),
            admin_ids=tuple(admin_ids),
            db_path=_resolve_path(os.getenv("DB_PATH"), default_db),
            catalog_path=_resolve_path(os.getenv("CATALOG_PATH"), BASE_DIR / "data" / "catalog.json"),
            content_path=_resolve_path(os.getenv("CONTENT_PATH"), BASE_DIR / "data" / "content.json"),
            payment_mode=mode,
            platega_merchant_id=(os.getenv("PLATEGA_MERCHANT_ID") or "").strip(),
            platega_secret=(os.getenv("PLATEGA_SECRET") or "").strip(),
            platega_api_url=(os.getenv("PLATEGA_API_URL") or "https://api.payplatform.cc").strip().rstrip("/"),
            cryptobot_token=(os.getenv("CRYPTOBOT_TOKEN") or "").strip(),
            cryptobot_api_url=(os.getenv("CRYPTOBOT_API_URL") or "https://pay.crypt.bot/api").strip().rstrip("/"),
            stars_per_rub=_parse_float(os.getenv("STARS_PER_RUB"), 0.5, "STARS_PER_RUB"),
            telegram_payment_methods=(os.getenv("TELEGRAM_PAYMENT_METHODS") or "platega_card,platega_qr,telegram_stars,cryptobot").strip(),
            vk_payment_methods=(os.getenv("VK_PAYMENT_METHODS") or "platega_card,platega_qr,vk_pay").strip(),
            max_payment_methods=(os.getenv("MAX_PAYMENT_METHODS") or "platega_card,platega_qr,max_pay").strip(),
            payment_poll_interval=_parse_int(os.getenv("PAYMENT_POLL_INTERVAL"), 10, "PAYMENT_POLL_INTERVAL", 5),
            link_ttl_hours=_parse_int(os.getenv("LINK_TTL_HOURS"), 24, "LINK_TTL_HOURS", 1),
            code_ttl_minutes=_parse_int(os.getenv("CODE_TTL_MINUTES"), 10, "CODE_TTL_MINUTES", 1),
            support_days=_parse_int(os.getenv("SUPPORT_DAYS"), 14, "SUPPORT_DAYS", 1),
            proxy_url=(os.getenv("PROXY_URL") or "").strip(),
            public_base_url=_public_base_url(),
            support_url=(os.getenv("SUPPORT_URL") or "").strip(),
            web_host=(os.getenv("WEB_HOST") or "0.0.0.0").strip(),
            web_port=_parse_int(os.getenv("PORT") or os.getenv("WEB_PORT"), 8080, "PORT", 1),
            yandex_disk_public_url=(os.getenv("YANDEX_DISK_PUBLIC_URL") or "").strip(),
            apple_id_login=(os.getenv("APPLE_ID_LOGIN") or "").strip(),
            apple_id_password=(os.getenv("APPLE_ID_PASSWORD") or "").strip(),
            apple_id_accounts=apple_accounts,
            log_level=(os.getenv("LOG_LEVEL") or "INFO").strip().upper(),
        )

    @property
    def platega_configured(self) -> bool:
        return bool(self.platega_merchant_id and self.platega_secret)

    @property
    def cryptobot_configured(self) -> bool:
        return bool(self.cryptobot_token)

    def validate(self) -> list[str]:
        errors: list[str] = []
        if not self.bot_token:
            errors.append("BOT_TOKEN не заполнен. Получите токен у @BotFather и укажите его в .env")
        elif self.bot_token.startswith("123456"):
            errors.append("BOT_TOKEN всё ещё содержит пример из .env.example — замените его на настоящий")
        if not self.admin_ids:
            errors.append("ADMIN_IDS не заполнен — админ-раздел будет недоступен")
        if self.payment_mode == "live" and not (
            self.platega_configured or self.cryptobot_configured or self.stars_per_rub > 0
        ):
            errors.append("Для PAYMENT_MODE=live не настроен ни один способ оплаты")
        return errors


@dataclass
class Content:
    brand_name: str = "smartLife"
    tagline: str = "Приложения для iPhone, которых нет в вашем App Store"
    start_text: str = DEFAULT_START_TEXT
    how_it_works: str = DEFAULT_HOW_IT_WORKS
    support_text: str = DEFAULT_SUPPORT_TEXT
    offer_text: str = DEFAULT_OFFER_TEXT
    delivery_note: str = DEFAULT_DELIVERY_NOTE
    support_url: str = ""
    offer_url: str = ""
    site_url: str = ""
    privacy_url: str = ""
    terms_url: str = ""
    support_hours: str = "Ежедневно 10:00–22:00 (МСК)"

    @classmethod
    def load(cls, path: Path) -> "Content":
        data: dict = {}
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
        allowed = {f.name for f in fields(cls)}
        clean = {k: v for k, v in data.items() if k in allowed and isinstance(v, str)}
        return cls(**clean)
