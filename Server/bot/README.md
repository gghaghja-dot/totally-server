# Server/bot — Telegram-бот Totally (Render, aiogram 3.x, long polling)

Продажа ключей за Telegram Stars, выдача ключа + ссылки на последний лаунчер, статус лицензии, админка.
Все обращения к бэкенду — через Worker (`X-Bot-Secret`); ключи/заказы хранятся в D1, локальной БД у бота нет.

```
bot/
├─ bot.py           # хендлеры: /start, меню Статус/Информация/Покупка, счёт Stars, pre_checkout, оплата, возврат, админка
├─ config.py        # env, тарифы (Standard 30 дн — 150 ⭐, Pro 180 дн — 700 ⭐), тексты
├─ api.py           # вызовы Worker (aiohttp, ретраи), проверка подписи latest.json (Ed25519, cryptography)
├─ health.py        # HTTP health-check для Render: GET / и GET /health -> 200 "OK" на 0.0.0.0:$PORT (daemon-поток)
├─ selftest.py      # локальные проверки без сети: тарифы, payload, маски, клавиатуры, подпись, health (32 проверки)
├─ requirements.txt # aiogram>=3.7,<4, aiohttp>=3.9, cryptography>=42
└─ README.md
```

## Что умеет

Меню (ReplyKeyboard, 3 кнопки в ряд): **Статус** · **Информация** · **Покупка**.

- **Статус** — ключ, тариф, статус (Активен / Срок истёк / Заблокирован), дата окончания, HWID (маска),
  кнопки «Скачать лаунчер» (`launcher.url` из `latest.json`) и «Обновить». Если ключа нет — подсказка купить.
- **Информация** — как запустить (скачать → запустить → ввести ключ → «Запустить чит» → INSERT в игре),
  ссылки на канал и поддержку.
- **Покупка** — inline-кнопки тарифов → `sendInvoice` (`currency: "XTR"`, `provider_token: ""`) →
  `pre_checkout_query` (сверка суммы/тарифа) → `successful_payment` → идемпотентность по
  `payment_charge_id` (повтор не выдаёт второй ключ) → `POST /api/v1/generate` → ключ в `<code>` +
  кнопка «Скопировать ключ» (`copy_text`) + ссылка на **последнюю** версию лаунчера + инструкция.
- **Возврат** (`refunded_payment`) → `POST /api/v1/refund`: заказ `refunded`, ключ `banned`, событие `key_refunded`.

Оплата — **только Telegram Stars (XTR)**, других провайдеров нет. Цены меняются в env
(`STARS_PRICE_STANDARD`, `STARS_PRICE_PRO`) и в `config.py`.

### Админ-команды (только `ADMIN_USER_ID`; остальным — «Нет доступа»)

| Команда | Действие |
|---|---|
| `/gen <standard\|pro> <дней> <user_id> [заметка]` | ручная выдача ключа (`source: "manual"`, звёзд 0, в продажи не попадает) |
| `/revoke <key>` | бан ключа |
| `/unban <key>` | разбан |
| `/reset_hwid <key>` | сброс HWID (перенос на другой ПК) |
| `/sales [N]` | последние N продаж (по умолчанию 10) |
| `/userinfo <user_id>` | ключ, статус, HWID и все заказы пользователя |
| `/stats` | продажи, звёзды, активные/забаненные/активированные ключи, возвраты |
| `/id` | показать свой Telegram ID (удобно для `ADMIN_USER_ID`) |

## Env Render

| Переменная | Обязательно | Значение |
|---|---|---|
| `BOT_TOKEN` | да | токен от @BotFather |
| `WORKER_URL` | да | `https://<worker>` (например `https://totally-api.<subdomain>.workers.dev` или `https://api.<домен>`) |
| `BOT_SECRET` | да | тот же `BOT_SECRET`, что в Worker (`wrangler secret put BOT_SECRET`) |
| `ADMIN_USER_ID` | да | ваш Telegram ID (несколько — через запятую) |
| `STARS_PRICE_STANDARD` | нет | `150` |
| `STARS_PRICE_PRO` | нет | `700` |
| `PUBLIC_KEY_HEX` | рекомендуется | публичный ключ Ed25519 — бот проверяет подпись `latest.json`; пусто = доверяет HTTPS до Worker |
| `SUPPORT_URL` / `SUPPORT_HANDLE` | нет | `https://t.me/totally_support` / `@totally_support` |
| `CHANNEL_URL` | нет | `https://t.me/totally_cheat` |
| `FALLBACK_LAUNCHER_URL` | нет | ссылка на лаунчер, если `latest.json` недоступен |
| `PORT` | нет | Render задаёт сам; health-check слушает `0.0.0.0:$PORT` (по умолчанию `10000`) |

## Деплой на Render

1. Репозиторий GitHub → Render → **New Web Service** → подключить репо.
2. Root Directory: `Server/bot`; Runtime: Python 3.11+.
3. Build Command: `pip install -r requirements.txt`; Start Command: `python bot.py`.
4. Environment → добавить переменные из таблицы; Instance Type — Free.
5. Deploy → в логах `health-check слушает http://0.0.0.0:10000 …`, затем `бот запущен (worker=…)`.
   Render сам подхватывает порт (`Detected service running on port 10000`) — деплой проходит.

> **Почему health-check.** Render Free Web Service обязан слушать `0.0.0.0:$PORT`, иначе деплой падает
> с `No open ports detected`. Бот работает на long polling, входящие соединения ему не нужны, поэтому
> `health.py` поднимает рядом минимальный HTTP-сервер в daemon-потоке: `GET /` и `GET /health` → `200 OK`,
> остальное → `404`. Polling он не затрагивает; если порт занять не удалось — пишется ошибка в лог,
> бот продолжает работать. Health-check можно использовать для внешнего мониторинга (UptimeRobot и т.п.).

## Локально

```bash
cd Server/bot
pip install -r requirements.txt
python selftest.py        # 32 проверки без сети
BOT_TOKEN=… WORKER_URL=http://127.0.0.1:8787 BOT_SECRET=dev-bot-secret ADMIN_USER_ID=… python bot.py
```
Для отладки без Telegram можно направить `WORKER_URL` на локальный mock:
`cd Server/mock && python server.py --reset --bot-secret dev-bot-secret` (порт 8787).

## Заметки

- Ключ и инструкция отправляются в HTML-разметке (`<code>` — моноширинный, копируется тапом; плюс
  кнопка `copy_text` в aiogram ≥ 3.15 / Bot API 7.11 — на старых версиях просто не добавляется).
- `latest.json` бот запрашивает через Worker при каждой выдаче ключа и при «Статус» → ссылка на
  лаунчер всегда последняя (новый релиз в Pages → бот сразу отправляет новую ссылку).
- Ошибки Worker: сеть/5xx — до 3 попыток с паузой; 409 `duplicate_charge` — показываем уже выданный
  ключ; прочие — сообщение пользователю + уведомление админу.
- Логи — stdout Render; ключи и `BOT_TOKEN`/`BOT_SECRET` не печатаются.
- Render Free засыпает после ~15 минут без HTTP-трафика. Long polling держит процесс живым только пока
  в него идут обновления Telegram; если бот «молчит» — его усыпят до следующего запроса к `https://<service>.onrender.com/health`.
  Для стабильной работы либо пингуйте `/health` внешним мониторингом, либо держите сервис на платном инстансе.
