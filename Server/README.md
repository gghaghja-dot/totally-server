# Server — бэкенд Totally (Worker + D1 + бот + Cloudflare Pages)

Бэкенд проекта Totally: Cloudflare Worker (API и подпись), Cloudflare D1 (лицензии, заказы, события),
Telegram-бот на Render (продажа ключей за Stars), **Cloudflare Pages** для файлов (обновления чита,
дистрибутив лаунчера, `latest.json`). **R2 не используется.**

```
Server/
├─ mock/        локальный mock-сервер (Python stdlib) — эталон контракта для тестов лаунчера
├─ worker/      Cloudflare Worker: /api/v1/verify, /generate, /reset_hwid, /revoke, /unban,
│               /refund, /lookup, /stats, /sales, /latest.json (подпись Ed25519), /files/<path> (прокси Pages)
├─ d1/          schema.sql + migrations/0001_init.sql (база license-db уже создана)
├─ bot/         Telegram-бот (aiogram 3.x, long polling на Render): Статус / Информация / Покупка (Stars)
├─ pages/       publish.py — сборка pages-files/ (zip чита, zip лаунчера, latest.json)
├─ .gitignore
└─ README.md    этот файл
```

Документы контракта: `../handoff/03-server-requirements.md` (ТЗ), `../handoff/04-testing-checklist.md`
(сквозной чек-лист), `../handoff/01-architect-answers.md` (ответы архитектора).

## Как всё работает

```
Лаунчер ──HTTPS──► Worker (api.<домен> или *.workers.dev)
                     ├─ POST /api/v1/verify      ──► D1 (licenses, events) + latest.json из Pages
                     ├─ GET  /api/v1/latest.json ──► Pages latest.json → подпись Ed25519 на лету
                     ├─ GET  /files/<path>       ──► Pages files/<path> (прокси)
                     └─ POST /generate|reset_hwid|revoke|unban|refund|lookup|stats|sales ◄── бот (X-Bot-Secret)

Бот (Render) ──HTTPS──► Worker (X-Bot-Secret), latest.json читает через Worker и берёт launcher.url

Владелец: pages/publish.py → pages-files/ → загрузка в Cloudflare Pages (проект totally-files)
          https://totally-files.pages.dev/latest.json  → Worker отдаёт его с подписью
```

## Деплой по шагам

### 1. D1
База `license-db` уже создана (таблицы `licenses`, `orders`, `events` + 7 индексов). Схема в репо:
`d1/schema.sql` (идемпотентна). Проверить/применить при необходимости:
```bash
cd Server/worker
npx wrangler d1 execute license-db --remote --file=../d1/schema.sql
npx wrangler d1 list            # взять database_id для wrangler.toml
```
В `worker/wrangler.toml` вставить `database_id = "<uuid>"`.

### 2. Ключ Ed25519 (один раз)
```bash
cd Server/worker
node tools/gen-ed25519.mjs      # печатает ED25519_PRIVATE_KEY (seed) и PUBLIC_KEY_HEX
npx wrangler secret put ED25519_PRIVATE_KEY   # вставить seed
npx wrangler secret put BOT_SECRET            # случайная строка 32+ символа
```
`PUBLIC_KEY_HEX` → `[vars]` в `wrangler.toml` (для отладки) **и** `kPublicKeyHex` в
`Launcher/src/config.hpp` (после этого пересобрать лаунчер и загрузить новый дистрибутив в Pages).
`BOT_SECRET` — тот же, что в env Render.

### 3. Worker
```bash
cd Server/worker
npm install                      # только wrangler (dev)
npx wrangler deploy
curl https://<worker>/health     # 200 + X-Signature
```
Свой домен (опционально): `routes = [{ pattern = "api.<домен>", custom_domain = true }]` в `wrangler.toml`.
Локальный прогон без Cloudflare: `node test/run.mjs` (76 проверок, D1 через node:sqlite, Pages — заглушка).

### 4. Файлы в Cloudflare Pages
```bash
cd Server
python pages/publish.py --version 1.1.1 --notes "Что изменилось"
# → Server/pages-files/ : latest.json, files/v1.1.1/region_cheat-1.1.1.zip,
#   files/launcher/TotallyLauncher-1.0.0.exe (прямая ссылка launcher.url) + .zip (запасной)
```
Загрузить **содержимое** `pages-files/` в проект Pages `totally-files`:
- Dashboard → Workers & Pages → `totally-files` → Create deployment → drag-and-drop;
- или `npx wrangler pages deploy pages-files --project-name totally-files --branch main`.

Production URL: **https://totally-files.pages.dev** (не использовать `*.totally-files.pages.dev` —
это URL конкретного деплоя). Проверка: `curl https://totally-files.pages.dev/latest.json`.

### 5. Бот (Render)
Env: `BOT_TOKEN`, `WORKER_URL` (https://<worker>), `BOT_SECRET`, `ADMIN_USER_ID` (через запятую),
`STARS_PRICE_STANDARD=150`, `STARS_PRICE_PRO=700`, опционально `PUBLIC_KEY_HEX` (проверка подписи
`latest.json`), `SUPPORT_URL`, `CHANNEL_URL`. Build: `pip install -r requirements.txt`, Start: `python bot.py`.
Подробности — `bot/README.md`.

## Как выпускать обновление чита / лаунчера

1. Собрать `чит/build/region_cheat.dll` (новый `-O2 -s`): `bash чит/build.sh` — после линковки DLL
   автоматически подписывается Ed25519-трейлером (`TLINTG01`, ключ `Launcher/keys/integrity_priv.hex`);
   без подписи чит не запустится (проверка в `DllMain`). Для обновления самого лаунчера —
   поднять `kLauncherVersion` в `Launcher/src/config.hpp` и собрать `bash Launcher/build.sh`.
   `build.sh` сам подписывает exe Ed25519-трейлером целостности ключом `Launcher/keys/integrity_priv.hex`
   (локальный секрет — не публиковать и не терять; публичный ключ зашит обфусцированным в
   `Launcher/src/core/protect.cpp`). Адрес Worker, публичный ключ подписи ответов и ссылки тоже
   лежат в `protect.cpp` (XOR-обфусцированы), в `settings.ini`/`config.hpp` их нет.
2. `python pages/publish.py --version 1.2.0` — пересоберёт zip чита, прямую DLL (`dll_url`),
   `TotallyLauncher-<ver>.exe/.zip` (версия лаунчера берётся из `config.hpp`) и `latest.json`
   (`dll_sha256`, `dll_url`, `sha256`, `size`, `launcher.version/url/sha256`). «Что нового» (`notes`) не пишется.
   Старые версии из `pages-files/files/` (прошлые `v*` и `TotallyLauncher-<old>.exe/.zip`) при этом
   **удаляются автоматически** — в Pages остаются только актуальные файлы (нужно `--keep-old`, чтобы оставить).
3. Загрузить `pages-files/` в Pages (drag-and-drop или `wrangler pages deploy`).
4. Готово: Worker отдаёт новый подписанный `latest.json`; лаунчер при запуске сам проверяет:
   - `launcher.version` > его версии → скачивает новый exe по `launcher.url`, сверяет SHA-256,
     заменяет себя (`exe.old` → новый exe) и перезапускается (`--updated`);
   - SHA-256 локальной DLL (вшитой или `region_cheat.dll` рядом) != `dll_sha256` → скачивает DLL
     по `dll_url`, сверяет SHA-256 и кладёт `region_cheat.dll` рядом с лаунчером (или в папку чита);
   - всё совпадает → «У вас последняя версия». Бот при оплате отправляет новую ссылку на лаунчер.
   Старые файлы в `files/` можно не удалять (откат = вернуть старый `latest.json` из `pages/releases/`).

Настройки, лицензия, логи и загрузки лаунчера хранятся в папке `config` рядом с `TotallyLauncher.exe`
(если писать туда нельзя — `%APPDATA%\Totally Launcher`).

## Секреты

| Где | Имя | Что это |
|---|---|---|
| Worker secret | `ED25519_PRIVATE_KEY` | hex seed 32 байта — подпись ответов (никогда не коммитить) |
| Worker secret | `BOT_SECRET` | общий секрет бота и Worker (заголовок `X-Bot-Secret`) |
| Worker var | `PAGES_BASE_URL` | `https://totally-files.pages.dev` |
| Worker var | `PUBLIC_KEY_HEX` | публичный ключ Ed25519 (для отладки) |
| Worker var | `LAUNCHER_VERSION` | версия лаунчера (поле `launcher_version`) |
| Worker var | `DLL_SHA256` | (опционально) резервный SHA-256 DLL, если Pages недоступен |
| D1 binding | `DB` | база `license-db` (`database_id` в `wrangler.toml`) |
| Render env | `BOT_TOKEN` | токен @BotFather |
| Render env | `WORKER_URL` | URL Worker |
| Render env | `BOT_SECRET` | тот же секрет, что в Worker |
| Render env | `ADMIN_USER_ID` | Telegram ID админа (можно несколько через запятую) |
| Render env | `STARS_PRICE_STANDARD` / `STARS_PRICE_PRO` | 150 / 700 |
| Render env | `PUBLIC_KEY_HEX` | (опционально) проверка подписи latest.json |

Проверка, что секреты не попали в git: `git grep -n "ED25519_PRIVATE_KEY\|BOT_SECRET"` — должны быть
только имена переменных/инструкции, не значения.

## Защита от кряка (честно, по уровням)

100% защиты от кряка не существует — клиент можно пропатчить. Задача — поднять порог и держать
всё ценное на сервере.

**Уровень 1 — обязательно, уже работает (серверная защита):**
- подпись **каждого** ответа Worker (200/4xx/5xx, `latest.json`, `/health`) Ed25519; приватный ключ
  только в секрете Worker; лаунчер проверяет подпись **до** разбора JSON;
- HTTPS (WinHTTP в лаунчере);
- проверка ключа/статуса/срока/HWID на сервере; атомарная привязка HWID (гонка двух входов не ломает данные);
- `dll_sha256` в `/verify` и `latest.json` — лаунчер сверяет SHA-256 `region_cheat.dll` перед внедрением;
- `license.dat` в лаунчере — DPAPI (привязка к пользователю Windows);
- `X-Bot-Secret` на бот-эндпоинтах, сравнение за постоянное время;
- Cloudflare Rate Limiting (100 req/min на IP) → 429 `rate_limited` (правило в Dashboard).

**Уровень 2 — частично уже сделано (клиент, 30.12):**
- DLL чита вшита в exe ресурсом `RCDATA` (Вариант A): SHA-256 сверяется по байтам до записи на диск,
  временный файл `%TEMP%\region_cheat.dll` открыт с `FILE_FLAG_DELETE_ON_CLOSE` и удаляется после
  выхода игры / при следующем запуске лаунчера;
- привязка DLL к лаунчеру: DLL в `DllMain` проверяет сессию лаунчера (мьютекс + метка в разделяемой
  памяти, имена и метка обфусцированы XOR); без запущенного лаунчера модуль не инициализируется —
  «тупое» копирование DLL и сторонний инжектор не работают;
- `dll_sha256` перед внедрением (как и раньше);
- reflective DLL injection сознательно не используется (MinGW C++ со статическим runtime: TLS/.pdata/SEH —
  ручной маппинг хрупок, см. `../Launcher/README.md`).

Осталось из уровня 2 (этап 3):
- пиннинг сертификата в лаунчере (WinHTTP: проверка отпечатка/публичного ключа цепочки);
- самопроверка SHA-256 своего exe против зашитого значения;
- обфускация строк (URL, публичный ключ, тексты ошибок) — XOR/Base64;
- антиотладка (`IsDebuggerPresent`, `CheckRemoteDebuggerPresent`, PEB `BeingDebugged`, `NtGlobalFlag`);
- проверка целостности критичных функций (CRC/хеш участков кода);
- задержка/рандомизация при неудачной проверке (не мгновенный выход);
- проверка родительского процесса (не отладчик/песочница).

**Уровень 3 — бесплатные упаковщики:**
- UPX (осторожно: повышает детект антивирусов), Obfuscator-LLVM (если собирать clang);
- для MinGW g++: `-O2 -s` + `strip` (уже применяется).

**Уровень 4 — платно, позже (если пойдут продажи):**
- VMProtect (~$100+), Themida, Enigma Protector.

Подробнее про клиентскую часть — `../Launcher/README.md` («Защита»).

## DLL в exe (Вариант A) — реализовано

`region_cheat.dll` вшивается в `TotallyLauncher.exe` ресурсом `RCDATA` (`build.sh` берёт
`../чит/build/region_cheat.dll`); `publish.py` видит маркер `TOTALLY_DLL_EMBEDDED_v1` и кладёт в
`TotallyLauncher-<ver>.exe` (ссылка `launcher.url`, её отдаёт бот — скачивается сразу exe) и запасной
`TotallyLauncher-<ver>.zip` только с exe + `README.txt` (без отдельного файла DLL).
При «Запустить чит»: если рядом с exe есть `region_cheat.dll` с нужным SHA-256 — используется она,
иначе DLL извлекается из ресурса в `%TEMP%\region_cheat.dll` (SHA-256 по байтам ресурса сверяется до
записи, `DELETE_ON_CLOSE`), внедряется и удаляется после выхода игры / при следующем запуске лаунчера.
Обновление чита = новый exe лаунчера: после смены DLL пересобрать лаунчер (`bash build.sh`) и
опубликовать (`publish.py --version <ver>`); старый лаунчер сам скачает новый exe, заменит себя и
перезапустится (см. «Как выпускать обновление»). `latest.json` по-прежнему несёт `dll_sha256`
актуальной DLL. Повторная покупка/выдача при активном ключе не создаёт второй ключ, а продлевает
существующий (`POST /api/v1/generate` возвращает `extended: true`, срок прибавляется к текущему).

## Локальные проверки (без Cloudflare)

```bash
cd Server/worker && node test/run.mjs      # Worker: 76 проверок (D1=node:sqlite, Pages=заглушка)
cd Server/bot && python selftest.py        # бот: 24 проверки (тарифы, подписи, клавиатуры)
cd Server && python pages/publish.py --version 1.1.0 --notes "..."   # сборка pages-files/
cd Server/mock && python server.py --reset # mock для лаунчера (порт 8787)
```
