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
PAGES_URL = os.getenv("PAGES_URL", "https://totally-files.pages.dev").strip().rstrip("/")
BOT_SECRET = os.getenv("BOT_SECRET", "").strip()
ADMIN_IDS: list[int] = _admins(os.getenv("ADMIN_USER_ID", ""))

# Публичный ключ Ed25519 (hex) для проверки подписи latest.json.
# Если пуст — бот доверяет ответу Worker по HTTPS (подпись не проверяется).
PUBLIC_KEY_HEX = os.getenv("PUBLIC_KEY_HEX", "").strip().lower()

SUPPORT_HANDLE = os.getenv("SUPPORT_HANDLE", "@totally_supp")
SUPPORT_URL = os.getenv("SUPPORT_URL", "https://t.me/totally_supp")
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/totally_cheat")
# Запасная ссылка на лаунчер, если latest.json недоступен (обычно не используется —
# актуальная ссылка берётся из latest.json, секция launcher.url).
FALLBACK_LAUNCHER_URL = os.getenv(
    "FALLBACK_LAUNCHER_URL",
    "https://totally-files.pages.dev/files/launcher/TotallyLauncher-1.0.0.exe",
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
BTN_LAUNCHER = "Лаунчер"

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
    "Скачать лаунчер можно после покупки ключа — кнопка появится в меню и в разделе «Статус».\n\n"
    "Выберите раздел на клавиатуре ниже."
)

INFO_TEXT = (
    "Как это работает\n\n"
    "1. Купите ключ в разделе «Покупка» — он придёт в этот чат сразу после оплаты.\n"
    "2. Скачайте лаунчер: кнопка «Скачать лаунчер» появится в сообщении с ключом, "
    "в разделе «Статус» и отдельной кнопкой «Лаунчер» в меню — пока ключ активен.\n"
    "3. Запустите TotallyLauncher.exe (скачивается готовым exe, DLL чита уже внутри).\n"
    "4. Введите ключ — лаунчер проверит его и запомнит.\n"
    "5. Запустите игру и нажмите «Запустить чит» в лаунчере.\n"
    "6. В игре нажмите INSERT — откроется меню.\n\n"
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

# Ошибка конфигурации: Worker отклонил X-Bot-Secret (401 unauthorized) или не задан WORKER_URL.
# Показывается пользователю вместо «Попробуйте позже», админам уходит алерт.
STATUS_CONFIG_ERROR_TEXT = (
    "Ошибка конфигурации сервера. Мы уже получили уведомление — "
    f"попробуйте позже или напишите в поддержку: {SUPPORT_HANDLE}."
)

ADMIN_CONFIG_ERROR_TEXT = (
    "Ошибка конфигурации: Worker отклонил X-Bot-Secret (401 unauthorized).\n"
    "Проверьте, что BOT_SECRET в Render env совпадает с секретом Worker "
    "(wrangler secret put BOT_SECRET) — иначе не работают /gen, /stats, /sales, /userinfo, "
    "/revoke, /reset_hwid и выдача ключей после оплаты."
)

ADMIN_CONFIG_ALERT_TEXT = (
    "⚠️ Ошибка конфигурации бота: Worker отклонил X-Bot-Secret (401 unauthorized).\n"
    "BOT_SECRET в Render env не совпадает с секретом Worker (wrangler secret put BOT_SECRET).\n"
    "Статус, покупка и выдача ключей сейчас не работают."
)

# ------------------------------------------------------------------ доступ к лаунчеру
# Ссылка на лаунчер (launcher.url из latest.json) показывается только пользователям
# с активным ключом (effective_status == "active", срок не истёк). Причины отказа:
LAUNCHER_DENY_TEXTS = {
    "no_key": (
        "Лаунчер доступен только с активным ключом.\n"
        "Купите ключ в разделе «Покупка» — после оплаты кнопка «Скачать лаунчер» появится здесь."
    ),
    "expired": (
        "Срок действия ключа истёк — скачивание лаунчера недоступно.\n"
        "Продлите доступ в разделе «Покупка»."
    ),
    "banned": (
        "Ключ заблокирован — скачивание лаунчера недоступно.\n"
        f"Напишите в поддержку: {SUPPORT_HANDLE}."
    ),
    "inactive": (
        "Ключ не активен — скачивание лаунчера недоступно.\n"
        f"Подробнее — в разделе «Статус» или в поддержке: {SUPPORT_HANDLE}."
    ),
}

LAUNCHER_TEXT = (
    "Лаунчер доступен по вашей лицензии.\n\n"
    "1. Нажмите «Скачать лаунчер» — скачается готовый TotallyLauncher.exe.\n"
    "2. Запустите TotallyLauncher.exe (DLL чита уже вшита в него).\n"
    "3. Введите ключ из раздела «Статус» — лаунчер проверит его и запомнит.\n"
    "4. Запустите игру и нажмите «Запустить чит» в лаунчере.\n"
    "5. В игре нажмите INSERT — откроется меню."
)

LAUNCHER_UNAVAILABLE_TEXT = "Не удалось получить ссылку на лаунчер. Попробуйте позже."

