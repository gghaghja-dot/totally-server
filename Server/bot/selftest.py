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

print("")
print(f"BOT SELFTEST: {'PASS' if failed == 0 else 'FAIL'} ({passed} pass, {failed} fail)")
sys.exit(0 if failed == 0 else 1)
