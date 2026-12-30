# Server/d1 — схема Cloudflare D1 (база `license-db`)

```
d1/
├─ schema.sql              # DDL: licenses, orders, events + 7 индексов (идемпотентно, IF NOT EXISTS)
└─ migrations/0001_init.sql# то же для `wrangler d1 migrations apply`
```

База `license-db` уже создана в Cloudflare, таблицы и индексы применены — файлы в репо нужны для
повторного развёртывания/нового окружения и как документация.

## Применение

```bash
cd Server/worker
npx wrangler d1 execute license-db --remote --file=../d1/schema.sql
# или миграциями:
npx wrangler d1 migrations apply license-db --remote
```

`database_id` для `wrangler.toml` — из `npx wrangler d1 list` (или Dashboard → D1 → license-db).

## Таблицы

- **licenses** — ключи: `key` (PK, `XXXX-XXXX-XXXX-XXXX`), `plan`, `status` (`active`/`banned`/`expired`/
  `maintenance`), `expires_at` (Unix UTC, NULL = бессрочный), `hwid` (64 hex, NULL = не активирован),
  `created_at`, `activated_at`, `note`, `source` (`order_id` или `manual`).
- **orders** — заказы Stars: `order_id` (PK), `telegram_user_id`, `telegram_username`,
  `telegram_first_name`, `stars_amount`, `plan`, `duration_days`, `purchased_at`, `expires_at`,
  `license_key`, `payment_charge_id` (идемпотентность), `status` (`paid`/`refunded`/`chargeback`), `created_at`.
- **events** — журнал: `license_key`, `telegram_user_id`, `hwid`, `event` (`key_generated`,
  `key_activated`, `key_verify_ok`, `key_verify_fail`, `key_hwid_mismatch`, `key_refunded`,
  `key_revoked`, `key_unbanned`, `key_hwid_reset`), `reason`, `ip`, `version`, `stage`, `timestamp`.

Время в D1 — Unix-секунды; в API — ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SSZ`), конвертация на границе Worker.

## Полезные запросы

```sql
-- последние события по ключу
SELECT event, reason, ip, version, stage, datetime(timestamp, 'unixepoch') AS at
FROM events WHERE license_key = 'XXXX-XXXX-XXXX-XXXX' ORDER BY id DESC LIMIT 20;

-- выдать ключ вручную (без бота) — срок +30 дней
INSERT INTO licenses (key, plan, status, expires_at, source)
VALUES ('TOTL-AAAA-BBBB-CCCC', 'RegionRP Standard', 'active', strftime('%s','now') + 30*86400, 'manual');

-- продлить ключ на 30 дней
UPDATE licenses SET expires_at = expires_at + 30*86400, status = 'active' WHERE key = 'XXXX-XXXX-XXXX-XXXX';
```

Срок хранения `events` — не меньше 180 дней (чистка по расписанию — опционально).
