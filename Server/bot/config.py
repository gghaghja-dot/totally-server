# bot/config.py — конфигурация бота Totally: переменные окружения, тарифы, тексты.
# Все секреты — только из env Render (см. bot/README.md). В git секреты не попадают.

import os


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)).strip())
    except (TypeError, ValueError):
        return default


def _admins(raw: str) -> list[int]:
    out: list[int] = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.append(int(part))
    return out


# ------------------------------------------------------------------ окружение
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WORKER_URL = os.getenv("WORKER_URL", "").strip().rstrip("/")
BOT_SECRET = os.getenv("BOT_SECRET", "").strip()
ADMIN_IDS: list[int] = _admins(os.getenv("ADMIN_USER_ID", ""))

# Публичный ключ Ed25519 (hex) для проверки подписи latest.json.
# Если пуст — бот доверяет ответу Worker по HTTPS (подпись не проверяется).
PUBLIC_KEY_HEX = os.getenv("PUBLIC_KEY_HEX", "").strip().lower()

SUPPORT_HANDLE = os.getenv("SUPPORT_HANDLE", "@totally_support")
SUPPORT_URL = os.getenv("SUPPORT_URL", "https://t.me/totally_support")
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/totally_cheat")
# Запасная ссылка на лаунчер, если latest.json недоступен (обычно не используется —
# актуальная ссылка берётся из latest.json, секция launcher.url).
FALLBACK_LAUNCHER_URL = os.getenv(
    "FALLBACK_LAUNCHER_URL",
    "https://totally-files.pages.dev/files/launcher/TotallyLauncher-1.0.0.zip",
)

# ------------------------------------------------------------------ тарифы (оплата только Telegram Stars, XTR)
PLANS: list[dict] = [
    {
        "id": "standard",
        "title": "RegionRP Standard",
        "days": 30,
        "price": _int("STARS_PRICE_STANDARD", 150),
        "desc": "Доступ к меню Totally на 30 дней: Aimbot, Silent Aim, ESP, Vehicle, Misc и др. "
                "Ключ привязывается к одному компьютеру.",
    },
    {
        "id": "pro",
        "title": "RegionRP Pro",
        "days": 180,
        "price": _int("STARS_PRICE_PRO", 700),
        "desc": "Тот же функционал на 180 дней — выгоднее (≈117 ⭐ за 30 дней). "
                "Ключ привязывается к одному компьютеру.",
    },
]
PLANS_BY_ID = {p["id"]: p for p in PLANS}

# ------------------------------------------------------------------ кнопки меню
BTN_STATUS = "Статус"
BTN_INFO = "Информация"
BTN_BUY = "Покупка"

STATUS_LABELS = {
    "active": "Активен",
    "expired": "Срок истёк",
    "banned": "Заблокирован",
    "maintenance": "Технические работы",
}

# ------------------------------------------------------------------ тексты
START_TEXT = (
    "Totally — приватный чит для RegionRP.\n\n"
    "Что здесь:\n"
    "• Статус — проверить ключ, срок и скачать лаунчер\n"
    "• Информация — что умеет чит и как его запустить\n"
    "• Покупка — купить ключ за Telegram Stars\n\n"
    "Выберите раздел на клавиатуре ниже."
)

INFO_TEXT = (
    "Как это работает\n\n"
    "1. Нажмите «Скачать лаунчер» — скачается архив с лаунчером.\n"
    "2. Распакуйте архив и запустите TotallyLauncher.exe.\n"
    "3. Введите ключ из покупки — лаунчер проверит его и запомнит.\n"
    "4. Запустите игру, нажмите «Запустить чит» в лаунчере.\n"
    "5. В игре нажмите INSERT — откроется меню.\n\n"
    "Ключ привязывается к одному компьютеру. Для переноса на другой ПК "
    f"напишите в поддержку: {SUPPORT_HANDLE}.\n\n"
    "Обновления лаунчер ставит сам — при запуске он проверяет новую версию."
)

BUY_TEXT = (
    "Выберите тариф.\n\n"
    "Оплата — Telegram Stars. Ключ придёт в этот чат сразу после оплаты."
)

BUY_EMPTY_TEXT = "Тарифы временно недоступны. Попробуйте позже."

STATUS_NO_KEY_TEXT = (
    "У вас пока нет ключа.\n"
    "Нажмите «Покупка», чтобы выбрать тариф."
)

STATUS_ERROR_TEXT = "Не удалось получить данные. Попробуйте позже."
