# bot/selftest.py — быстрые локальные проверки бота без Telegram и без сети.
# Запуск: cd Server/bot && python selftest.py   (нужны aiogram и cryptography из requirements.txt)

import os
import sys

os.environ.setdefault("BOT_TOKEN", "000000:TEST")
os.environ.setdefault("WORKER_URL", "https://api.test")
os.environ.setdefault("BOT_SECRET", "test-secret")
os.environ.setdefault("ADMIN_USER_ID", "1,2")

import config  # noqa: E402
import api     # noqa: E402
import bot     # noqa: E402

passed = 0
failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  [PASS] {name}")
    else:
        failed += 1
        print(f"  [FAIL] {name}" + (f" — {detail}" if detail else ""))


print("1. Тарифы и payload")
check("два тарифа: standard / pro", [p["id"] for p in config.PLANS] == ["standard", "pro"])
check("цены по умолчанию 150 / 700", [p["price"] for p in config.PLANS] == [150, 700], str([p["price"] for p in config.PLANS]))
plan, days, price = bot.parse_payload("pro|180|700")
check("parse_payload('pro|180|700')", plan is not None and plan["id"] == "pro" and days == 180 and price == 700)
check("parse_payload(мусор) -> None", bot.parse_payload("xxx")[0] is None and bot.parse_payload(None)[0] is None)

print("2. Форматирование")
check("mask_key", bot.mask_key("TOTL-DEMO-2026-0001") == "TOTL-••••-••••-0001")
check("mask_hwid(None)", bot.mask_hwid(None) == "не активирован")
check("mask_hwid(64 hex)", bot.mask_hwid("a" * 64) == "aaaaaaaa…aaaa")
check("fmt_date", bot.fmt_date("2027-01-29T08:11:06Z") == "29.01.2027")
check("fmt_date(None)", bot.fmt_date(None) == "—")

print("3. Клавиатуры и кнопки")
kb = bot.main_menu()
texts = [b.text for row in kb.keyboard for b in row]
check("меню: Статус / Информация / Покупка", texts == ["Статус", "Информация", "Покупка"], str(texts))
buy = bot.buy_keyboard()
labels = [b.text for row in buy.inline_keyboard for b in row]
check("кнопки тарифов содержат цену в звёздах", any("150 ⭐" in s for s in labels) and any("700 ⭐" in s for s in labels), str(labels))
check("callback_data тарифов: buy:standard / buy:pro",
      [b.callback_data for row in buy.inline_keyboard for b in row] == ["buy:standard", "buy:pro"])
cbtn = bot.copy_button("TOTL-AAAA-BBBB-CCCC")
check("кнопка «Скопировать ключ» создаётся (copy_text)", cbtn is not None and getattr(cbtn, "copy_text", None) is not None)

print("4. Статус")
text, kb2 = bot.status_view({"key": "TOTL-AAAA-BBBB-CCCC", "plan": "RegionRP Pro", "effective_status": "active",
                             "expires_at": "2027-06-01T00:00:00Z", "hwid": "b" * 64}, "https://example.test/l.zip")
check("статус: ключ/тариф/статус/дата/HWID", "TOTL-AAAA-BBBB-CCCC" in text and "RegionRP Pro" in text and "Активен" in text and "01.06.2027" in text and "bbbbbbbb…bbbb" in text)
check("статус: кнопки «Скачать лаунчер» и «Обновить»",
      any(b.url == "https://example.test/l.zip" for row in kb2.inline_keyboard for b in row)
      and any(b.callback_data == "status:refresh" for row in kb2.inline_keyboard for b in row))
text2, kb3 = bot.status_view(None, "x")
check("статус без ключа -> подсказка про «Покупка»", "Покупка" in text2 and kb3 is None)

print("5. Подпись latest.json (Ed25519)")
try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    priv = Ed25519PrivateKey.generate()
    pub_hex = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()
    body = b'{"version":"1.1.0","launcher":{"url":"https://totally-files.pages.dev/files/launcher/TotallyLauncher-1.0.0.zip"}}'
    sig_hex = priv.sign(body).hex()

    old = config.PUBLIC_KEY_HEX
    config.PUBLIC_KEY_HEX = pub_hex
    check("валидная подпись -> True", api.verify_signature(body, sig_hex) is True)
    check("подменённое тело -> False", api.verify_signature(body + b" ", sig_hex) is False)
    check("битая подпись -> False", api.verify_signature(body, "00" * 64) is False)
    check("пустая подпись при заданном ключе -> False", api.verify_signature(body, "") is False)
    config.PUBLIC_KEY_HEX = ""
    check("ключ не задан -> доверяем (True)", api.verify_signature(body, "") is True)
    config.PUBLIC_KEY_HEX = old
except ImportError:
    check("cryptography установлена", False, "pip install cryptography")

print("6. Роутер")
check("есть обработчик pre_checkout_query", len(bot.router.pre_checkout_query.handlers) == 1)
check("есть обработчики message (>= 15)", len(bot.router.message.handlers) >= 15, str(len(bot.router.message.handlers)))
check("есть обработчики callback_query", len(bot.router.callback_query.handlers) >= 2, str(len(bot.router.callback_query.handlers)))

print("7. Health-check (Render)")
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402

import health  # noqa: E402

_old_port = os.environ.get("PORT")
os.environ["PORT"] = "12345"
check("PORT из env -> 12345", health.port_from_env() == 12345)
os.environ["PORT"] = "мусор"
check("битый PORT -> 10000", health.port_from_env() == 10000)
os.environ.pop("PORT", None)
check("PORT не задан -> 10000", health.port_from_env() == 10000)
if _old_port is not None:
    os.environ["PORT"] = _old_port

srv = health.start("127.0.0.1", 0)
check("health-сервер стартует в фоновом потоке", srv is not None)
if srv is not None:
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    for path in ("/", "/health"):
        try:
            with urllib.request.urlopen(base + path, timeout=3) as r:
                body = r.read()
                check(f"GET {path} -> 200 OK", r.status == 200 and body == b"OK", f"{r.status} {body!r}")
        except Exception as e:  # noqa: BLE001
            check(f"GET {path} -> 200 OK", False, str(e))
    try:
        with urllib.request.urlopen(base + "/nope", timeout=3) as r:
            check("GET /nope -> 404", False, str(r.status))
    except urllib.error.HTTPError as e:
        check("GET /nope -> 404", e.code == 404, str(e.code))
    except Exception as e:  # noqa: BLE001
        check("GET /nope -> 404", False, str(e))
    check("health-сервер работает в daemon-потоке",
          any(t.name == "health-http" and t.daemon for t in __import__("threading").enumerate()))
    health.stop(srv)

print("8. Доступ к лаунчеру (только с активным ключом)")
ACTIVE = {"key": "TOTL-AAAA-BBBB-CCCC", "plan": "RegionRP Standard", "effective_status": "active",
          "expires_at": "2027-01-29T00:00:00Z", "hwid": None}
EXPIRED = dict(ACTIVE, effective_status="expired", expires_at="2026-01-01T00:00:00Z")
BANNED = dict(ACTIVE, effective_status="banned")
check("license_active: active -> True", bot.license_active(ACTIVE) is True)
check("license_active: expired/banned/None -> False",
      bot.license_active(EXPIRED) is False and bot.license_active(BANNED) is False and bot.license_active(None) is False)
check("launcher_block_reason: active -> ''", bot.launcher_block_reason(ACTIVE) == "")
check("launcher_block_reason: expired/banned/no_key",
      bot.launcher_block_reason(EXPIRED) == "expired" and bot.launcher_block_reason(BANNED) == "banned"
      and bot.launcher_block_reason(None) == "no_key")
check("меню без ключа: 3 кнопки, без «Лаунчер»",
      [b.text for row in bot.main_menu(False).keyboard for b in row] == ["Статус", "Информация", "Покупка"])
check("меню с активным ключом: добавлена кнопка «Лаунчер»",
      [b.text for row in bot.main_menu(True).keyboard for b in row] == ["Статус", "Информация", "Покупка", "Лаунчер"])
kb_active = bot.info_keyboard(True, "https://example.test/l.zip")
check("«Информация» с активным ключом: есть «Скачать лаунчер»",
      any(b.url == "https://example.test/l.zip" for row in kb_active.inline_keyboard for b in row))
kb_no = bot.info_keyboard(False, "https://example.test/l.zip")
check("«Информация» без ключа: ссылки на лаунчер нет",
      all(b.url != "https://example.test/l.zip" for row in kb_no.inline_keyboard for b in row))
t_act, k_act = bot.status_view(ACTIVE, "https://example.test/l.zip")
check("статус active: кнопка «Скачать лаунчер» + «Обновить»",
      any(b.url == "https://example.test/l.zip" for row in k_act.inline_keyboard for b in row)
      and any(b.callback_data == "status:refresh" for row in k_act.inline_keyboard for b in row))
t_exp, k_exp = bot.status_view(EXPIRED, "https://example.test/l.zip")
check("статус expired: кнопки скачивания нет, текст про истёкший срок",
      all(b.url is None for row in k_exp.inline_keyboard for b in row)
      and "истёк" in t_exp and any(b.callback_data == "status:refresh" for row in k_exp.inline_keyboard for b in row))
t_ban, k_ban = bot.status_view(BANNED, "https://example.test/l.zip")
check("статус banned: кнопки скачивания нет, текст про блокировку",
      all(b.url is None for row in k_ban.inline_keyboard for b in row) and "заблокирован" in t_ban)
check("тексты отказа для всех причин заданы",
      all(r in config.LAUNCHER_DENY_TEXTS for r in ("no_key", "expired", "banned", "inactive")))

print("9. Ошибка конфигурации (401 unauthorized) и отпечаток секрета")
fp = api.secret_fingerprint("super-secret-value")
check("отпечаток не содержит сам секрет", "super-secret-value" not in fp and "len=18" in fp and "sha256[:8]=" in fp, fp)
check("отпечаток пустого секрета", api.secret_fingerprint("") == "не задан (len=0)")
check("is_config_error: unauthorized/config -> True", api.is_config_error({"error": "unauthorized"}) is True
      and api.is_config_error({"error": "config"}) is True)
check("is_config_error: network/invalid_key -> False", api.is_config_error({"error": "network"}) is False
      and api.is_config_error({"error": "invalid_key"}) is False and api.is_config_error(None) is False)
check("пользовательский текст 401 — «Ошибка конфигурации», а не «Попробуйте позже»",
      "конфигурации" in config.STATUS_CONFIG_ERROR_TEXT and "Попробуйте позже" not in config.STATUS_CONFIG_ERROR_TEXT)
check("текст для админа при 401 содержит подсказку про BOT_SECRET",
      "BOT_SECRET" in bot.admin_error_text({"error": "unauthorized"}) and "401" in bot.admin_error_text({"error": "unauthorized"}))
check("обычная ошибка в админ-команде: код и сообщение",
      "invalid_key" in bot.admin_error_text({"error": "invalid_key", "message": "Ключ не найден"}))
check("INFO_TEXT не обещает ссылку без ключа",
      "Скачать лаунчер" in config.INFO_TEXT and "активен" in config.INFO_TEXT)

print("10. Поддержка и админ-выдача ключа (любые дни)")
check("тег поддержки @totally_supp", config.SUPPORT_HANDLE == "@totally_supp" and config.SUPPORT_URL == "https://t.me/totally_supp",
      f"{config.SUPPORT_HANDLE} / {config.SUPPORT_URL}")
_all_texts = " ".join(str(getattr(config, n, "")) for n in (
    "START_TEXT", "INFO_TEXT", "STATUS_NO_KEY_TEXT", "STATUS_ERROR_TEXT", "LAUNCHER_TEXT",
    "LAUNCHER_UNAVAILABLE_TEXT", "STATUS_CONFIG_ERROR_TEXT", "ADMIN_CONFIG_ERROR_TEXT"))
check("в текстах нет старого тега totally_support и «распакуйте архив»",
      "totally_support" not in _all_texts and "распак" not in _all_texts.lower())
kb_plans = bot._agen_plans_kb()
check("мастер /gen: выбор тарифа", len(kb_plans.inline_keyboard) >= 2
      and any((b.callback_data or "").startswith("agen:plan:") for row in kb_plans.inline_keyboard for b in row))
kb_days = bot._agen_days_kb()
days_cb = [b.callback_data for row in kb_days.inline_keyboard for b in row]
check("мастер /gen: пресеты дней + «своё число»", "agen:days:custom" in days_cb and "agen:days:1" in days_cb and "agen:days:30" in days_cb)
check("в тексте выдачи лаунчера — готовый .exe", ".exe" in config.LAUNCHER_TEXT and "Скачать лаунчер" in config.LAUNCHER_TEXT)

print("")
print(f"BOT SELFTEST: {'PASS' if failed == 0 else 'FAIL'} ({passed} pass, {failed} fail)")
sys.exit(0 if failed == 0 else 1)
