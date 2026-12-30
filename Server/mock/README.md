# Server/mock — локальный mock-сервер (эталон контракта)

Python 3.8+, только стандартная библиотека. Реализует финальный контракт этапа 2
(`handoff/03-server-requirements.md`) и используется лаунчером для локальной разработки/тестов.

## Запуск

```bash
python server.py --reset                 # 127.0.0.1:8787, сброс state.json
python server.py --port 9000 --latency 600 --reset
python server.py --bot-secret dev-bot-secret   # или env BOT_SECRET
python server.py --show-pubkey           # напечатать публичный ключ Ed25519
```

Публичный ключ мока (`5e09a908…c3525`) вшит в `Launcher/src/config.hpp` (`kPublicKeyHex`).
Приватный ключ мока — `sha256("totally-launcher-stage1-mock-signing-key")` (только для тестов).

## Эндпоинты

| Метод | Путь | Авторизация | Назначение |
|---|---|---|---|
| POST | `/api/v1/verify` | — | проверка ключа, привязка HWID |
| POST | `/api/v1/generate` | `X-Bot-Secret` | генерация ключа (бот) |
| POST | `/api/v1/reset_hwid` | `X-Bot-Secret` | сброс HWID |
| POST | `/api/v1/revoke` | `X-Bot-Secret` | бан ключа |
| POST | `/api/v1/unban` | `X-Bot-Secret` | разбан ключа |
| GET | `/api/v1/latest.json` | — | манифест обновления |
| GET | `/files/<name>` | — | файл обновления |
| GET | `/health` | — | 200 `{ok:true}` |
| GET | `/api/v1/pubkey` | — | публичный ключ (hex) |

Все ответы API (включая 4xx/5xx и `latest.json`) подписаны Ed25519: `X-Signature: <hex>`,
`X-Signature-Alg: ed25519`. `Cache-Control: no-store` у `/api/v1/*`.

## Демо-ключи

| Ключ | Что проверяет | Ответ |
|---|---|---|
| `TOTL-DEMO-2026-0001` | обычный вход, привязка HWID (30 дней) | 200 ok, RegionRP Standard |
| `TOTL-DEMO-2026-0002` | тариф Pro (180 дней) | 200 ok, RegionRP Pro |
| `TOTL-DEMO-2026-0003` | истёкший срок | 403 `expired` |
| `TOTL-DEMO-2026-0004` | бан | 403 `banned` |
| `TOTL-DEMO-2026-0005` | привязан к другому HWID | 403 `hwid_mismatch` |
| `TOTL-DEMO-2026-0006` | тех. работы | 503 `maintenance` |
| `TOTL-DEMO-2026-0007` | слишком много попыток | 429 `rate_limited` |
| `TOTL-DEMO-2026-0008` | лаунчер устарел | 403 `launcher_too_old` |
| любой другой | неверный ключ | 401 `invalid_key` |

## `dll_sha256`

`/verify` и `latest.json` отдают `dll_sha256` — SHA-256 файла `files/region_cheat.dll`.
Сейчас там лежит текущая `region_cheat.dll` (4 781 831 б, как в `чит/build/`). Если пересобрать
чит — обновить файл в `files/`, иначе лаунчер честно покажет «Файл чита не прошёл проверку».
Если файла нет — `dll_sha256` пустой, лаунчер проверку пропускает.

## `latest.json`

`version 1.1.0`, `published_at`, `url` (`/files/region_cheat-1.1.0.zip`), `sha256`, `size`,
`dll_sha256`, `min_version 1.0.0`, `notes`. Файл обновления — заглушка
`files/region_cheat-1.1.0.zip` (110 592 б), создаётся автоматически.

## `state.json`

`licenses` (привязки HWID, статусы), `orders` (по `payment_charge_id`), `events` (последние 500),
`requests`. Сброс — `--reset`. Файл в git не нужен.

## Быстрые проверки

```bash
curl -s http://127.0.0.1:8787/health
curl -s -X POST http://127.0.0.1:8787/api/v1/verify -H "Content-Type: application/json" \
     -d '{"key":"TOTL-DEMO-2026-0001","hwid":"'$(printf 'a%.0s' {1..64})'","version":"1.0.0","stage":"stage-1"}'
curl -s -X POST http://127.0.0.1:8787/api/v1/generate -H "X-Bot-Secret: dev-bot-secret" \
     -H "Content-Type: application/json" \
     -d '{"order_id":"t1","plan":"RegionRP Standard","duration_days":30,"stars_amount":150,"payment_charge_id":"ch-t1"}'
curl -s -X POST http://127.0.0.1:8787/api/v1/reset_hwid -H "X-Bot-Secret: dev-bot-secret" \
     -H "Content-Type: application/json" -d '{"key":"XXXX-XXXX-XXXX-XXXX"}'
```

Сквозные проверки — `handoff/04-testing-checklist.md`, раздел 3.
