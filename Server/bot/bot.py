# bot/bot.py — Telegram-бот Totally (aiogram 3.x, long polling).
#
# Меню: «Статус» / «Информация» / «Покупка». Оплата — только Telegram Stars (XTR).
# После оплаты: ключ (моноширинный + кнопка копирования) + ссылка на ПОСЛЕДНЮЮ версию
# лаунчера (launcher.url из latest.json, отдаётся Worker-ом).
# Админ-команды: /gen /revoke /unban /reset_hwid /sales /userinfo /stats (только ADMIN_USER_ID).
#
# Запуск: python bot.py   (env: BOT_TOKEN, WORKER_URL, BOT_SECRET, ADMIN_USER_ID, ...)

from __future__ import annotations

import asyncio
import html
import logging
import time
import uuid
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import BaseFilter, Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    ReplyKeyboardMarkup,
)

import api
import config
import health

log = logging.getLogger("totally-bot")
router = Router()

# ------------------------------------------------------------------ вспомогательное

def is_admin(user_id: int | None) -> bool:
    return user_id is not None and user_id in config.ADMIN_IDS


class IsAdmin(BaseFilter):
    async def __call__(self, message: Message) -> bool:
        return is_admin(message.from_user.id if message.from_user else None)


def main_menu(with_launcher: bool = False) -> ReplyKeyboardMarkup:
    """Главное меню. Кнопка «Лаунчер» — только у пользователей с активным ключом."""
    rows = [[
        KeyboardButton(text=config.BTN_STATUS),
        KeyboardButton(text=config.BTN_INFO),
        KeyboardButton(text=config.BTN_BUY),
    ]]
    if with_launcher:
        rows.append([KeyboardButton(text=config.BTN_LAUNCHER)])
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Выберите раздел",
    )


def license_active(lic: dict | None) -> bool:
    """Ключ активен: effective_status == 'active' (Worker уже учитывает expires_at)."""
    if not lic:
        return False
    return (lic.get("effective_status") or lic.get("status") or "") == "active"


def launcher_block_reason(lic: dict | None) -> str:
    """'' — лаунчер доступен; иначе причина отказа: no_key / expired / banned / inactive."""
    if not lic:
        return "no_key"
    eff = lic.get("effective_status") or lic.get("status") or ""
    if eff == "active":
        return ""
    if eff == "expired":
        return "expired"
    if eff == "banned":
        return "banned"
    return "inactive"


async def fetch_license(user_id: int) -> tuple[dict | None, dict]:
    """lookup по telegram_user_id → (лицензия или None, сырой ответ Worker)."""
    data = await api.lookup(telegram_user_id=user_id)
    if not data.get("ok"):
        return None, data
    return data.get("license"), data


async def menu_for(user_id: int) -> ReplyKeyboardMarkup:
    """Меню под текущий статус ключа: с кнопкой «Лаунчер» только при активном ключе."""
    try:
        lic, data = await fetch_license(user_id)
    except Exception:  # noqa: BLE001 — меню не должно падать из-за сети
        return main_menu(False)
    if not data.get("ok") and api.is_config_error(data):
        log.warning("menu_for: ошибка конфигурации Worker (401 unauthorized)")
    return main_menu(license_active(lic))


_last_config_alert = 0.0


async def alert_config_error(bot: Bot, where: str) -> None:
    """Сообщить админам об ошибке 401 unauthorized (не чаще раза в 5 минут)."""
    global _last_config_alert
    now = time.monotonic()
    if now - _last_config_alert < 300.0:
        return
    _last_config_alert = now
    log.error("ошибка конфигурации (%s): Worker отклонил X-Bot-Secret; BOT_SECRET бота: %s",
              where, api.secret_fingerprint(config.BOT_SECRET))
    try:
        await notify_admins(bot, config.ADMIN_CONFIG_ALERT_TEXT)
    except Exception:  # noqa: BLE001
        pass


def admin_error_text(res: dict) -> str:
    """Текст ошибки для админ-команд: для 401 — подсказка про BOT_SECRET, иначе код и сообщение."""
    if api.is_config_error(res):
        return config.ADMIN_CONFIG_ERROR_TEXT
    return f"Ошибка: <code>{html.escape(str(res.get('error')))}</code> {html.escape(str(res.get('message') or ''))}"


def fmt_date(iso: str | None) -> str:
    if not iso:
        return "—"
    try:
        dt = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        return dt.strftime("%d.%m.%Y")
    except Exception:
        return str(iso)


def fmt_dt(iso: str | None) -> str:
    if not iso:
        return "—"
    try:
        dt = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        return dt.strftime("%d.%m.%y %H:%M")
    except Exception:
        return str(iso)


def mask_key(key: str | None) -> str:
    if not key:
        return "—"
    k = key.strip().upper()
    return f"{k[:4]}-••••-••••-{k[-4:]}" if len(k) >= 8 else k


def mask_hwid(hwid: str | None) -> str:
    if not hwid:
        return "не активирован"
    return f"{hwid[:8]}…{hwid[-4:]}" if len(hwid) > 12 else hwid


def parse_payload(payload: str | None) -> tuple[dict | None, int, int]:
    """payload = '<plan_id>|<days>|<price>' → (план, дни, цена)."""
    try:
        plan_id, days, price = (payload or "").split("|")
        plan = config.PLANS_BY_ID.get(plan_id)
        return plan, int(days), int(price)
    except Exception:
        return None, 0, 0


def copy_button(text: str, label: str = "Скопировать ключ"):
    """Кнопка «копировать» (Bot API 7.11+ / aiogram 3.15+). Если недоступна — None."""
    try:
        from aiogram.types import CopyTextButton  # type: ignore
        return InlineKeyboardButton(text=label, copy_text=CopyTextButton(text=text))
    except Exception:
        return None


async def launcher_url() -> str:
    """Ссылка на ПОСЛЕДНЮЮ версию лаунчера: Worker latest.json → Pages latest.json → алиас Pages.

    Захардкоженной версии нет: при каждом показе ссылки берётся launcher.url из манифеста,
    поэтому бот по умолчанию раздаёт актуальный лаунчер (а он сам обновляется при запуске).
    """
    for latest in (await api.latest(), await api.latest_from_pages()):
        if latest:
            url = (latest.get("launcher") or {}).get("url")
            if isinstance(url, str) and url.startswith("http"):
                return url
    return config.FALLBACK_LAUNCHER_URL


async def notify_admins(bot: Bot, text: str) -> None:
    for uid in config.ADMIN_IDS:
        try:
            await bot.send_message(uid, text)
        except Exception as e:  # noqa: BLE001
            log.warning("notify admin %s failed: %s", uid, e)


# ------------------------------------------------------------------ /start, меню

@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(config.START_TEXT, reply_markup=await menu_for(message.from_user.id))


@router.message(Command("menu"))
async def cmd_menu(message: Message) -> None:
    await message.answer("Главное меню:", reply_markup=await menu_for(message.from_user.id))


# ------------------------------------------------------------------ Информация

def info_keyboard(active: bool, url: str = "") -> InlineKeyboardMarkup:
    """Кнопки «Информации»: «Скачать лаунчер» — только при активном ключе."""
    rows = []
    if active and url:
        rows.append([InlineKeyboardButton(text="Скачать лаунчер", url=url)])
    rows.append([
        InlineKeyboardButton(text="Канал", url=config.CHANNEL_URL),
        InlineKeyboardButton(text="Поддержка", url=config.SUPPORT_URL),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text == config.BTN_INFO)
@router.message(Command("help", "info"))
async def on_info(message: Message) -> None:
    lic, data = await fetch_license(message.from_user.id)
    if not data.get("ok") and api.is_config_error(data):
        await alert_config_error(message.bot, "lookup(info)")
    active = license_active(lic)
    url = await launcher_url() if active else ""
    await message.answer(config.INFO_TEXT, reply_markup=info_keyboard(active, url))


# ------------------------------------------------------------------ Статус

def status_view(lic: dict | None, url: str) -> tuple[str, InlineKeyboardMarkup | None]:
    if not lic:
        return config.STATUS_NO_KEY_TEXT, None
    eff = lic.get("effective_status") or lic.get("status") or ""
    active = eff == "active"
    if active:
        launcher_line = "Лаунчер: доступен — кнопка ниже"
    elif eff == "expired":
        launcher_line = "Лаунчер: недоступен — срок ключа истёк"
    elif eff == "banned":
        launcher_line = "Лаунчер: недоступен — ключ заблокирован"
    else:
        launcher_line = "Лаунчер: недоступен"
    lines = [
        "Статус лицензии",
        "",
        f"Ключ: <code>{html.escape(str(lic.get('key') or ''))}</code>",
        f"Тариф: {html.escape(str(lic.get('plan') or '—'))}",
        f"Статус: {config.STATUS_LABELS.get(eff, eff)}",
        f"Действует до: {fmt_date(lic.get('expires_at'))}",
        f"HWID: <code>{mask_hwid(lic.get('hwid'))}</code>",
        launcher_line,
    ]
    rows = []
    if active and url:
        rows.append([InlineKeyboardButton(text="Скачать лаунчер", url=url)])
    rows.append([InlineKeyboardButton(text="Обновить", callback_data="status:refresh")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text == config.BTN_STATUS)
@router.message(Command("status", "key"))
async def on_status(message: Message) -> None:
    lic, data = await fetch_license(message.from_user.id)
    if not data.get("ok"):
        if api.is_config_error(data):
            await alert_config_error(message.bot, "lookup(status)")
            await message.answer(config.STATUS_CONFIG_ERROR_TEXT)
        else:
            await message.answer(config.STATUS_ERROR_TEXT)
        return
    url = await launcher_url() if license_active(lic) else ""
    text, kb = status_view(lic, url)
    await message.answer(text, reply_markup=kb if kb else main_menu(False))


@router.callback_query(F.data == "status:refresh")
async def on_status_refresh(cb: CallbackQuery) -> None:
    lic, data = await fetch_license(cb.from_user.id)
    if not data.get("ok"):
        if api.is_config_error(data):
            await alert_config_error(cb.bot, "lookup(status:refresh)")
            await cb.answer(config.STATUS_CONFIG_ERROR_TEXT, show_alert=True)
        else:
            await cb.answer(config.STATUS_ERROR_TEXT, show_alert=True)
        return
    url = await launcher_url() if license_active(lic) else ""
    text, kb = status_view(lic, url)
    try:
        if kb:
            await cb.message.edit_text(text, reply_markup=kb)
        else:
            await cb.message.edit_text(text)
    except Exception:  # текст не изменился / сообщение старое
        pass
    await cb.answer("Обновлено")


# ------------------------------------------------------------------ Лаунчер (только с активным ключом)

@router.message(F.text == config.BTN_LAUNCHER)
@router.message(Command("launcher", "download"))
async def on_launcher(message: Message) -> None:
    lic, data = await fetch_license(message.from_user.id)
    if not data.get("ok"):
        if api.is_config_error(data):
            await alert_config_error(message.bot, "lookup(launcher)")
            await message.answer(config.STATUS_CONFIG_ERROR_TEXT)
        else:
            await message.answer(config.STATUS_ERROR_TEXT)
        return
    reason = launcher_block_reason(lic)
    if reason:
        # ключа нет / истёк / забанен — ссылки нет, кнопку «Лаунчер» из меню убираем
        await message.answer(config.LAUNCHER_DENY_TEXTS[reason], reply_markup=main_menu(False))
        return
    url = await launcher_url()
    if not url:
        await message.answer(config.LAUNCHER_UNAVAILABLE_TEXT)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Скачать лаунчер", url=url)],
        [InlineKeyboardButton(text="Поддержка", url=config.SUPPORT_URL)],
    ])
    until = fmt_date(lic.get("expires_at"))
    text = config.LAUNCHER_TEXT + (f"\n\nКлюч активен до: {until}" if until != "—" else "")
    await message.answer(text, reply_markup=kb)


# ------------------------------------------------------------------ Покупка (Stars / XTR)

def buy_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            text=f"{p['title']} — {p['days']} дн. — {p['price']} ⭐",
            callback_data=f"buy:{p['id']}",
        )]
        for p in config.PLANS
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text == config.BTN_BUY)
@router.message(Command("buy"))
async def on_buy(message: Message) -> None:
    if not config.PLANS:
        await message.answer(config.BUY_EMPTY_TEXT)
        return
    await message.answer(config.BUY_TEXT, reply_markup=buy_keyboard())


@router.callback_query(F.data.startswith("buy:"))
async def on_plan_chosen(cb: CallbackQuery) -> None:
    plan = config.PLANS_BY_ID.get((cb.data or "").split(":", 1)[-1])
    if not plan:
        await cb.answer("Тариф не найден", show_alert=True)
        return
    await cb.message.answer_invoice(
        title=f"{plan['title']} · {plan['days']} дней",
        description=plan["desc"],
        payload=f"{plan['id']}|{plan['days']}|{plan['price']}",
        provider_token="",          # для Telegram Stars не нужен
        currency="XTR",
        prices=[LabeledPrice(label=f"{plan['title']} ({plan['days']} дн.)", amount=plan["price"])],
        start_parameter=f"buy-{plan['id']}",
    )
    await cb.answer()


@router.pre_checkout_query()
async def on_pre_checkout(q: PreCheckoutQuery) -> None:
    plan, days, price = parse_payload(q.invoice_payload)
    ok = (
        plan is not None
        and q.currency == "XTR"
        and q.total_amount == plan["price"]
        and days == plan["days"]
        and price == plan["price"]
    )
    if ok:
        await q.answer(ok=True)
    else:
        await q.answer(ok=False, error_message="Тариф изменился. Выберите тариф заново в разделе «Покупка».")


async def send_key(message: Message, key: str, expires_at: str | None, plan_title: str | None,
                   extended: bool = False) -> None:
    url = await launcher_url()
    rows = []
    cb = copy_button(key)
    if cb is not None:
        rows.append([cb])
    if url:
        rows.append([InlineKeyboardButton(text="Скачать лаунчер", url=url)])
    rows.append([InlineKeyboardButton(text="Поддержка", url=config.SUPPORT_URL)])
    lines = [
        "Оплата получена — срок действия ключа продлён." if extended else "Оплата получена — ключ готов.",
        "",
        f"Ключ: <code>{html.escape(key)}</code>",
    ]
    if plan_title:
        lines.append(f"Тариф: {html.escape(plan_title)}")
    lines += [
        f"Действует до: {fmt_date(expires_at)}",
        "",
        "Как запустить:",
        "1. Скачайте лаунчер по кнопке ниже — это готовый TotallyLauncher.exe.",
        "2. Запустите TotallyLauncher.exe и введите ключ.",
        "3. Запустите игру и нажмите «Запустить чит» в лаунчере.",
        "4. В игре нажмите INSERT — откроется меню.",
        "",
        f"Вопросы: {config.SUPPORT_HANDLE}",
    ]
    await message.answer("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    # ключ активен — закрепляем кнопку «Лаунчер» в меню
    await message.answer("Ключ активирован — кнопка «Лаунчер» добавлена в меню.", reply_markup=main_menu(True))


@router.message(F.successful_payment)
async def on_successful_payment(message: Message) -> None:
    sp = message.successful_payment
    charge = sp.telegram_payment_charge_id
    plan, days, price = parse_payload(sp.invoice_payload)
    if plan is None or plan["price"] != sp.total_amount:
        plan = next((p for p in config.PLANS if p["price"] == sp.total_amount), None)
    if plan is None:
        await message.answer(
            "Платёж получен, но тариф не распознан. Напишите в поддержку " + config.SUPPORT_HANDLE
        )
        await notify_admins(message.bot, f"Неизвестный платёж: charge={charge}, amount={sp.total_amount}, user={message.from_user.id}")
        return

    user = message.from_user
    res = await api.generate(
        order_id=str(uuid.uuid4()),
        user_id=user.id,
        username=f"@{user.username}" if user.username else None,
        first_name=user.first_name,
        plan=plan["title"],
        days=plan["days"],
        stars=sp.total_amount,
        charge=charge,
    )

    if res.get("ok"):
        log.info("ключ выдан: user=%s plan=%s charge=%s extended=%s", user.id, plan["id"], charge, res.get("extended"))
        await send_key(message, res["key"], res.get("expires_at"), plan["title"], bool(res.get("extended")))
        return

    if res.get("error") == "duplicate_charge":
        # платёж уже обработан ранее — повторно ключ не выдаём, показываем существующий
        look = await api.lookup(payment_charge_id=charge)
        if api.is_config_error(look):
            await alert_config_error(message.bot, "lookup(duplicate_charge)")
            await message.answer(config.STATUS_CONFIG_ERROR_TEXT)
            return
        lic = (look or {}).get("license")
        if lic and lic.get("key"):
            await send_key(message, lic["key"], lic.get("expires_at"), lic.get("plan"))
        else:
            await message.answer("Этот платёж уже обработан.")
        return

    log.error("не удалось выдать ключ: charge=%s error=%s", charge, res.get("error"))
    if api.is_config_error(res):
        await alert_config_error(message.bot, "generate(payment)")
    await message.answer(
        "Платёж прошёл, но ключ не выдался автоматически. Напишите в поддержку "
        f"{config.SUPPORT_HANDLE} — мы выдадим ключ вручную."
    )
    hint = "\n" + config.ADMIN_CONFIG_ERROR_TEXT if api.is_config_error(res) else ""
    await notify_admins(
        message.bot,
        f"Ошибка выдачи ключа: charge={charge}, user={user.id}, plan={plan['id']}, error={res.get('error')}{hint}",
    )


@router.message(lambda m: getattr(m, "refunded_payment", None) is not None)
async def on_refunded_payment(message: Message) -> None:
    rp = message.refunded_payment
    charge = getattr(rp, "telegram_payment_charge_id", "") or ""
    res = await api.refund(charge)
    if res.get("ok"):
        await message.answer("Возврат платежа обработан. Ключ заблокирован.")
        log.info("возврат: charge=%s key=%s", charge, res.get("key"))
    else:
        log.error("возврат не обработан: charge=%s error=%s", charge, res.get("error"))
        await notify_admins(message.bot, f"Не удалось обработать возврат: charge={charge}, error={res.get('error')}")


# ------------------------------------------------------------------ служебное

@router.message(Command("id"))
async def cmd_id(message: Message) -> None:
    await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>")


# ------------------------------------------------------------------ админка

# ------------------------------------------------------------------ админка: выдача ключа

# Пошаговая выдача ключа: /gen → тариф → дни (пресеты или своё число) → user_id.
# Дни — любые от 1 до 3650. Если у пользователя уже есть активный ключ, Worker не создаёт
# второй, а продлевает существующий (срок прибавляется к текущему).
ADMIN_GEN: dict[int, dict] = {}
ADMIN_DAY_PRESETS = [1, 3, 7, 14, 30, 60, 90, 180, 365]


class InAdminGen(BaseFilter):
    async def __call__(self, message: Message) -> bool:
        return message.from_user is not None and message.from_user.id in ADMIN_GEN


def _agen_plans_kb() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"{p['title']} ({p['days']} дн.)", callback_data=f"agen:plan:{p['id']}")]
        for p in config.PLANS
    ]
    rows.append([InlineKeyboardButton(text="Отмена", callback_data="agen:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _agen_days_kb() -> InlineKeyboardMarkup:
    btns = [InlineKeyboardButton(text=f"{d} дн.", callback_data=f"agen:days:{d}") for d in ADMIN_DAY_PRESETS]
    rows = [btns[i:i + 3] for i in range(0, len(btns), 3)]
    rows.append([InlineKeyboardButton(text="Своё число дней…", callback_data="agen:days:custom")])
    rows.append([InlineKeyboardButton(text="Отмена", callback_data="agen:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _issue_manual_key(message: Message, plan: dict, days: int, user_id: int, note: str | None = None) -> None:
    res = await api.generate(
        order_id=f"manual-{uuid.uuid4()}",
        user_id=user_id,
        username=None,
        first_name=None,
        plan=plan["title"],
        days=days,
        stars=0,
        charge=None,
        source="manual",
        note=note,
    )
    if not res.get("ok"):
        await message.answer(admin_error_text(res))
        return
    extended = bool(res.get("extended"))
    head = "Ключ продлён (срок прибавлен к текущему):" if extended else "Ключ выдан:"
    extra = "Прибавлено дней: " if extended else "Срок: "
    await message.answer(
        f"{head}\n"
        f"<code>{html.escape(res['key'])}</code>\n"
        f"Тариф: {html.escape(plan['title'])}\n"
        f"{extra}{days} дн.\n"
        f"До: {fmt_date(res.get('expires_at'))}\n"
        f"User ID: <code>{user_id}</code>"
    )


@router.message(Command("gen"), IsAdmin())
async def cmd_gen(message: Message, command: CommandObject) -> None:
    args = (command.args or "").split()
    if not args:
        ADMIN_GEN[message.from_user.id] = {"step": "plan"}
        await message.answer(
            "Выдача ключа.\n\n"
            "Шаг 1/3 — выберите тариф:",
            reply_markup=_agen_plans_kb(),
        )
        return
    # прямая форма: /gen <standard|pro> <дней> <user_id> [заметка] — дней любое от 1 до 3650
    if len(args) < 3:
        await message.answer(
            "Использование:\n"
            "<code>/gen</code> — пошаговая выдача (тариф → дни → user_id)\n"
            "<code>/gen &lt;standard|pro&gt; &lt;дней&gt; &lt;user_id&gt; [заметка]</code> — сразу, дней любое (1–3650)"
        )
        return
    plan = config.PLANS_BY_ID.get(args[0].lower())
    if plan is None:
        await message.answer("Тариф: <code>standard</code> или <code>pro</code>")
        return
    try:
        days = int(args[1])
        user_id = int(args[2])
    except ValueError:
        await message.answer("Дни и user_id должны быть числами.")
        return
    if days <= 0 or days > 3650:
        await message.answer("Число дней должно быть от 1 до 3650.")
        return
    note = " ".join(args[3:]) or None
    await _issue_manual_key(message, plan, days, user_id, note)


@router.callback_query(F.data.startswith("agen:"))
async def on_admin_gen_cb(cb: CallbackQuery) -> None:
    if not is_admin(cb.from_user.id):
        await cb.answer("Нет доступа.", show_alert=True)
        return
    parts = (cb.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    if action == "cancel":
        ADMIN_GEN.pop(cb.from_user.id, None)
        try:
            await cb.message.edit_text("Выдача ключа отменена.")
        except Exception:  # noqa: BLE001
            pass
        await cb.answer()
        return
    if action == "plan" and len(parts) > 2:
        plan = config.PLANS_BY_ID.get(parts[2])
        if not plan:
            await cb.answer("Тариф не найден", show_alert=True)
            return
        ADMIN_GEN[cb.from_user.id] = {"step": "days", "plan": plan["id"]}
        try:
            await cb.message.edit_text(
                f"Тариф: {html.escape(plan['title'])}.\n\n"
                "Шаг 2/3 — сколько дней выдать? Выберите пресет или нажмите «Своё число дней…».",
                reply_markup=_agen_days_kb(),
            )
        except Exception:  # noqa: BLE001
            pass
        await cb.answer()
        return
    if action == "days" and len(parts) > 2:
        st = ADMIN_GEN.get(cb.from_user.id) or {}
        plan = config.PLANS_BY_ID.get(str(st.get("plan", "")))
        if not plan:
            await cb.answer("Начните заново: /gen", show_alert=True)
            return
        val = parts[2]
        if val == "custom":
            ADMIN_GEN[cb.from_user.id] = {"step": "custom_days", "plan": plan["id"]}
            try:
                await cb.message.edit_text(
                    f"Тариф: {html.escape(plan['title'])}.\n\n"
                    "Введите количество дней числом (любое от 1 до 3650):"
                )
            except Exception:  # noqa: BLE001
                pass
            await cb.answer()
            return
        try:
            days = int(val)
        except ValueError:
            await cb.answer("Некорректное число дней", show_alert=True)
            return
        if days <= 0 or days > 3650:
            await cb.answer("Число дней должно быть от 1 до 3650", show_alert=True)
            return
        ADMIN_GEN[cb.from_user.id] = {"step": "user_id", "plan": plan["id"], "days": days}
        try:
            await cb.message.edit_text(
                f"Тариф: {html.escape(plan['title'])}, {days} дн.\n\n"
                "Шаг 3/3 — отправьте Telegram ID пользователя числом.\n"
                "Если ключ без получателя — отправьте 0."
            )
        except Exception:  # noqa: BLE001
            pass
        await cb.answer()
        return
    await cb.answer()


@router.message(IsAdmin(), InAdminGen(), F.text, ~F.text.startswith("/"))
async def on_admin_gen_input(message: Message) -> None:
    uid = message.from_user.id
    st = ADMIN_GEN.get(uid)
    if not st:
        return
    plan = config.PLANS_BY_ID.get(str(st.get("plan", "")))
    if not plan:
        ADMIN_GEN.pop(uid, None)
        await message.answer("Тариф не найден — начните заново: /gen")
        return
    text = (message.text or "").strip()
    if st.get("step") == "custom_days":
        try:
            days = int(text)
        except ValueError:
            await message.answer("Введите целое число дней (от 1 до 3650).")
            return
        if days <= 0 or days > 3650:
            await message.answer("Число дней должно быть от 1 до 3650.")
            return
        ADMIN_GEN[uid] = {"step": "user_id", "plan": plan["id"], "days": days}
        await message.answer(
            f"Тариф: {html.escape(plan['title'])}, {days} дн.\n\n"
            "Шаг 3/3 — отправьте Telegram ID пользователя числом.\n"
            "Если ключ без получателя — отправьте 0."
        )
        return
    if st.get("step") == "user_id":
        try:
            user_id = int(text)
        except ValueError:
            await message.answer("Telegram ID должен быть числом. Попробуйте ещё раз или введите /gen для отмены.")
            return
        days = int(st.get("days", 0))
        ADMIN_GEN.pop(uid, None)
        await _issue_manual_key(message, plan, days, user_id)
        return
    # шаг "plan" или "days" — ждём нажатия на кнопку
    await message.answer("Выберите вариант на кнопках выше или введите /gen заново.")


@router.message(Command("revoke"), IsAdmin())
async def cmd_revoke(message: Message, command: CommandObject) -> None:
    key = (command.args or "").strip()
    if not key:
        await message.answer("Использование: <code>/revoke XXXX-XXXX-XXXX-XXXX</code>")
        return
    res = await api.revoke(key)
    if res.get("ok"):
        await message.answer(f"Ключ заблокирован: <code>{html.escape(res.get('key', key))}</code>")
    else:
        await message.answer(admin_error_text(res))


@router.message(Command("unban"), IsAdmin())
async def cmd_unban(message: Message, command: CommandObject) -> None:
    key = (command.args or "").strip()
    if not key:
        await message.answer("Использование: <code>/unban XXXX-XXXX-XXXX-XXXX</code>")
        return
    res = await api.unban(key)
    if res.get("ok"):
        await message.answer(f"Ключ разблокирован: <code>{html.escape(res.get('key', key))}</code>")
    else:
        await message.answer(admin_error_text(res))


@router.message(Command("reset_hwid"), IsAdmin())
async def cmd_reset_hwid(message: Message, command: CommandObject) -> None:
    key = (command.args or "").strip()
    if not key:
        await message.answer("Использование: <code>/reset_hwid XXXX-XXXX-XXXX-XXXX</code>")
        return
    res = await api.reset_hwid(key)
    if res.get("ok"):
        await message.answer(f"HWID сброшен: <code>{html.escape(res.get('key', key))}</code>\nКлюч можно активировать на другом ПК.")
    else:
        await message.answer(admin_error_text(res))


@router.message(Command("sales"), IsAdmin())
async def cmd_sales(message: Message, command: CommandObject) -> None:
    raw = (command.args or "").strip()
    try:
        limit = max(1, min(50, int(raw))) if raw else 10
    except ValueError:
        limit = 10
    res = await api.sales(limit)
    if not res.get("ok"):
        await message.answer(admin_error_text(res))
        return
    orders = res.get("orders") or []
    if not orders:
        await message.answer("Продаж пока нет.")
        return
    lines = [f"Последние продажи ({len(orders)}):", ""]
    for o in orders:
        mark = "" if o.get("status") == "paid" else f" [{o.get('status')}]"
        lines.append(
            f"{fmt_dt(o.get('purchased_at'))} · {o.get('stars_amount')} ⭐ · {html.escape(str(o.get('plan')))} · "
            f"<code>{mask_key(o.get('license_key'))}</code> · user <code>{o.get('telegram_user_id')}</code>{mark}"
        )
    await message.answer("\n".join(lines))


@router.message(Command("userinfo"), IsAdmin())
async def cmd_userinfo(message: Message, command: CommandObject) -> None:
    raw = (command.args or "").strip()
    if not raw.lstrip("-").isdigit():
        await message.answer("Использование: <code>/userinfo &lt;user_id&gt;</code>")
        return
    res = await api.lookup(telegram_user_id=int(raw))
    if not res.get("ok"):
        await message.answer(admin_error_text(res))
        return
    lic = res.get("license")
    orders = res.get("orders") or []
    lines = [f"Пользователь <code>{int(raw)}</code>", ""]
    if lic:
        eff = lic.get("effective_status") or lic.get("status")
        lines += [
            f"Ключ: <code>{html.escape(str(lic.get('key')))}</code>",
            f"Тариф: {html.escape(str(lic.get('plan')))}",
            f"Статус: {config.STATUS_LABELS.get(eff, eff)}",
            f"До: {fmt_date(lic.get('expires_at'))}",
            f"HWID: <code>{lic.get('hwid') or 'не активирован'}</code>",
            "",
        ]
    if orders:
        lines.append(f"Заказы ({len(orders)}):")
        for o in orders:
            lines.append(
                f"{fmt_dt(o.get('purchased_at'))} · {o.get('stars_amount')} ⭐ · {html.escape(str(o.get('plan')))} · "
                f"{o.get('duration_days')} дн. · {o.get('status')}"
            )
    else:
        lines.append("Заказов нет.")
    await message.answer("\n".join(lines))


@router.message(Command("stats"), IsAdmin())
async def cmd_stats(message: Message) -> None:
    res = await api.stats()
    if not res.get("ok"):
        await message.answer(admin_error_text(res))
        return
    await message.answer(
        "Статистика\n\n"
        f"Продаж всего: {res.get('sales_total', 0)} (возвратов: {res.get('refunds', 0)})\n"
        f"Звёзд получено: {res.get('stars_total', 0)} ⭐\n"
        f"Сегодня: {res.get('sales_today', 0)} продаж, {res.get('stars_today', 0)} ⭐\n\n"
        f"Ключей всего: {res.get('keys_total', 0)}\n"
        f"Активных: {res.get('keys_active', 0)}\n"
        f"Активированных (есть HWID): {res.get('keys_activated', 0)}\n"
        f"Заблокированных: {res.get('keys_banned', 0)}"
    )


# нет доступа к админ-командам для остальных (регистрируется ПОСЛЕ админских)
@router.message(Command("gen", "revoke", "unban", "reset_hwid", "sales", "userinfo", "stats"))
async def cmd_admin_denied(message: Message) -> None:
    await message.answer("Нет доступа.")


# ------------------------------------------------------------------ запуск

async def startup_auth_check(bot: Bot) -> None:
    """Фоновая проверка при старте: принимает ли Worker наш X-Bot-Secret (без вывода секрета)."""
    res = await api.auth_check()
    if res.get("ok"):
        log.info("проверка X-Bot-Secret: OK — Worker принял секрет (BOT_SECRET: %s)",
                 api.secret_fingerprint(config.BOT_SECRET))
    elif api.is_config_error(res):
        log.error(
            "проверка X-Bot-Secret: 401 unauthorized — BOT_SECRET бота (%s) НЕ совпадает с секретом Worker. "
            "Задайте одинаковый секрет: wrangler secret put BOT_SECRET и Render env BOT_SECRET",
            api.secret_fingerprint(config.BOT_SECRET),
        )
        await alert_config_error(bot, "startup")
    else:
        log.warning("проверка X-Bot-Secret: не удалось выполнить (%s: %s)",
                    res.get("error"), res.get("message"))


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not config.BOT_TOKEN:
        raise SystemExit("BOT_TOKEN не задан")
    if not config.WORKER_URL:
        raise SystemExit("WORKER_URL не задан")
    if not config.BOT_SECRET:
        log.warning("BOT_SECRET не задан — бот-эндпоинты Worker будут отвечать 401")
    if not config.ADMIN_IDS:
        log.warning("ADMIN_USER_ID не задан — админ-команды недоступны")

    # Render Web Service требует открытый порт (иначе "No open ports detected"):
    # health-check поднимается в daemon-потоке ДО старта polling.
    health_srv = health.start()

    # Отпечатки для сверки секретов: сам секрет в лог не попадает.
    log.info("worker=%s", config.WORKER_URL)
    log.info("BOT_SECRET: %s", api.secret_fingerprint(config.BOT_SECRET))
    if config.PUBLIC_KEY_HEX:
        log.info("PUBLIC_KEY_HEX: %s…", config.PUBLIC_KEY_HEX[:16])

    bot = Bot(token=config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)

    try:
        await bot.set_my_commands([
            BotCommand(command="start", description="Главное меню"),
            BotCommand(command="buy", description="Купить ключ"),
            BotCommand(command="status", description="Статус лицензии"),
            BotCommand(command="help", description="Информация и помощь"),
        ])
        log.info("бот запущен (worker=%s)", config.WORKER_URL)
        asyncio.create_task(startup_auth_check(bot))
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await bot.session.close()
        health.stop(health_srv)


if __name__ == "__main__":
    asyncio.run(main())
