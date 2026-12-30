# Server/worker — Cloudflare Worker «totally-api»

JS-модуль без сборки и рантайм-зависимостей (Ed25519 — WebCrypto; запасной путь — `@noble/ed25519`).
Файлы (обновления, дистрибутив лаунчера, `latest.json`) живут в **Cloudflare Pages**
(`PAGES_BASE_URL`, проект `totally-files`), R2 не используется.

```
worker/
├─ wrangler.toml        # DB (D1 license-db), vars: PAGES_BASE_URL, PUBLIC_KEY_HEX, LAUNCHER_VERSION, DLL_SHA256
├─ package.json         # scripts: dev / deploy / test / genkey; devDependency: wrangler
├─ src/index.js         # роутер + обработчики + подпись каждого ответа
├─ src/sign.js          # Ed25519-подпись сырых байт тела (PKCS#8 из seed → WebCrypto)
├─ src/db.js            # запросы к D1 (licenses, orders, events, stats)
├─ tools/gen-ed25519.mjs# генерация пары: seed → ED25519_PRIVATE_KEY, публичный ключ → PUBLIC_KEY_HEX
└─ test/run.mjs         # локальный прогон без Cloudflare (node:sqlite как D1, fetch-заглушка Pages)
```

## Эндпоинты

| Метод | Путь | Авторизация | Назначение |
|---|---|---|---|
| POST | `/api/v1/verify` | нет | проверка ключа, привязка HWID, отдаёт `dll_sha256`/`update_available` из latest.json |
| POST | `/api/v1/generate` | `X-Bot-Secret` | генерация ключа (бот, `source: "manual"` для ручной выдачи) |
| POST | `/api/v1/reset_hwid` | `X-Bot-Secret` | сброс HWID |
| POST | `/api/v1/revoke` | `X-Bot-Secret` | бан ключа |
| POST | `/api/v1/unban` | `X-Bot-Secret` | разбан ключа |
| POST | `/api/v1/refund` | `X-Bot-Secret` | возврат Stars: заказ `refunded`, ключ `banned` |
| POST | `/api/v1/lookup` | `X-Bot-Secret` | лицензия/заказы по `key`, `telegram_user_id` или `payment_charge_id` |
| POST | `/api/v1/stats` | `X-Bot-Secret` | сводка для `/stats` |
| POST | `/api/v1/sales` | `X-Bot-Secret` | последние N заказов для `/sales` |
| GET | `/api/v1/latest.json` | нет | `latest.json` из Pages + подпись Ed25519 на лету, `Cache-Control: public, max-age=60` |
| GET | `/files/<path>` | нет | прокси `PAGES_BASE_URL/files/<path>` (защита от path traversal) |
| GET | `/health` | нет | `{ok:true, service, version, time}` |
| GET | `/api/v1/pubkey` | нет | `PUBLIC_KEY_HEX` (отладка) |

Все ответы (включая ошибки 4xx/5xx и `/health`) несут `X-Signature: <hex>` и `X-Signature-Alg: ed25519`;
`/api/v1/*` (кроме latest.json) — `Cache-Control: no-store`. Ошибки:
`{"ok":false,"error":"<code>","message":"<русский текст>"}`.

`lookup` / `refund` / `stats` / `sales` — служебные эндпоинты бота (в исходном контракте их не было;
нужны для кнопки «Статус» и админ-команд, закрыты тем же `X-Bot-Secret`).

## Деплой

```bash
cd Server/worker
node tools/gen-ed25519.mjs                    # один раз: seed и публичный ключ
npx wrangler secret put ED25519_PRIVATE_KEY   # seed (64 hex)
printf '%s' "$BOT_SECRET" | npx wrangler secret put BOT_SECRET   # 32+ символа, тот же, что в Render env бота
# database_id из `npx wrangler d1 list` → wrangler.toml; PUBLIC_KEY_HEX → [vars]
npm install
npx wrangler deploy
```

## Локальная проверка

```bash
cd Server/worker && node test/run.mjs    # Node 22+: 76 проверок, D1 = node:sqlite, Pages = заглушка
```
Проверяются: подпись всех ответов, verify (200/401/403/400/expired/banned/hwid_mismatch),
гонка двух verify с разными HWID, generate + дубли charge/order, reset_hwid/revoke/unban/refund,
lookup/stats/sales, latest.json (подпись на лету, секция `launcher`), прокси файлов и path traversal,
поведение при недоступном Pages, подмена тела ломает подпись.

## Заметки

- **`BOT_SECRET` должен совпадать с `BOT_SECRET` в Render env бота.** Если Worker отклоняет секрет
  (`401 unauthorized`), в `wrangler tail` видно строку
  `bot auth failed: got len=… sha256[:8]=… | want len=… sha256[:8]=…` — сравните её с логом бота при
  старте (`BOT_SECRET: len=…, sha256[:8]=…`). Сам секрет не логируется. После `wrangler secret put`
  сделайте `npx wrangler deploy` и перезапустите Render-сервис. Хвостовые пробелы/перевод строки в
  секрете Worker обрезаются (`trim`), так что `echo … | wrangler secret put` не ломает авторизацию.

- `ED25519_PRIVATE_KEY` — 32-байтовый seed (hex). Если WebCrypto в вашем регионе не поддерживает
  Ed25519, установите `npm i @noble/ed25519` — `sign.js` переключится на него автоматически.
- Подпись считается над теми же байтами, что уходят в тело; JSON после подписи не пересобирается.
- `latest.json` берётся из Pages с cache-buster по минутам (свежесть ≤ 1 мин).
- `/files/<path>`: отклоняет `..`, `.`, пустые сегменты, `\`, ведущий `/`, недопустимые символы;
  версионированные пути (`v1.2.3/...`, `launcher/...`) отдаются с `immutable`, остальные — `max-age=60`.
- Рейт-лимит 100 req/min на IP настраивается правилом Cloudflare Rate Limiting в Dashboard
  (тело 429 `{"ok":false,"error":"rate_limited","message":"..."}`).
