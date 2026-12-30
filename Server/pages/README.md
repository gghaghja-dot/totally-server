# Server/pages — публикация файлов в Cloudflare Pages

Файлы проекта (обновления чита, дистрибутив лаунчера, `latest.json`) хранятся в **Cloudflare Pages**:
проект `totally-files`, production URL **https://totally-files.pages.dev**
(не `*.totally-files.pages.dev` — это URL конкретного деплоя). R2 не используется.

```
pages/
├─ publish.py        # сборка pages-files/ (zip чита, exe + zip лаунчера, latest.json)
├─ releases/         # копии latest-<версия>.json для отката (создаётся publish.py, в .gitignore)
└─ README.md
```

## Что лежит в Pages

```
latest.json                                          # корень: манифест обновления (без подписи; Worker подписывает на лету)
files/v1.1.1/region_cheat-1.1.1.zip                  # zip (ZIP_STORED) с region_cheat.dll
files/v1.1.1/region_cheat.dll                        # копия DLL (прямая ссылка dll_url для обновления чита)
files/launcher/TotallyLauncher-1.0.1.exe             # лаунчер напрямую (бот отдаёт ссылку на него; launcher.url)
files/launcher/TotallyLauncher-1.0.1.zip             # запасной дистрибутив: exe + README.txt (DLL вшита в exe)
```

`latest.json`:
```json
{
  "version": "1.1.1",
  "published_at": "2026-12-30T10:16:28Z",
  "url": "https://totally-files.pages.dev/files/v1.1.1/region_cheat-1.1.1.zip",
  "sha256": "<sha256 zip>",
  "size": 4785885,
  "dll_sha256": "<sha256 region_cheat.dll>",
  "dll_url": "https://totally-files.pages.dev/files/v1.1.1/region_cheat.dll",
  "notes": [],
  "min_version": "1.0.0",
  "launcher": {
    "version": "1.0.1",
    "url": "https://totally-files.pages.dev/files/launcher/TotallyLauncher-1.0.1.exe",
    "sha256": "<sha256 exe>",
    "size": 7520797,
    "zip_url": "https://totally-files.pages.dev/files/launcher/TotallyLauncher-1.0.1.zip",
    "zip_sha256": "<sha256 zip>",
    "zip_size": 7521749
  }
}
```
`launcher.url` — **прямая ссылка на .exe** последней версии лаунчера: её берёт бот при выдаче ключа
(кнопка «Скачать лаунчер» отдаёт файл сразу, без распаковки zip). `launcher.version` — версия
лаунчера (берётся из `Launcher/src/config.hpp` автоматически): если она больше версии запущенного
exe, лаунчер сам скачивает новый exe, сверяет `sha256`, заменяет себя и перезапускается.
`dll_sha256` / `dll_url` — SHA-256 и прямая ссылка на актуальную `region_cheat.dll`: если SHA-256
локальной DLL (вшитой в exe или лежащей рядом) не совпадает с манифестом, лаунчер скачивает DLL
по `dll_url` и кладёт рядом с собой. «Что нового» (`notes`) не отображается — список пустой.

## Сборка

```bash
cd Server
python pages/publish.py --version 1.1.1
```

Аргументы:

| Аргумент | По умолчанию | Назначение |
|---|---|---|
| `--version` | (обязателен) | версия чита, semver `MAJOR.MINOR.PATCH` |
| `--notes` | пусто | не используется: «что нового» в обновлениях не пишется (поле `notes` пустое) |
| `--dll` | `чит/build/region_cheat.dll` | исходная DLL |
| `--min-version` | `1.0.0` | минимальная версия лаунчера (ниже — `launcher_too_old`) |
| `--launcher` | `Launcher/build/TotallyLauncher.exe` | exe лаунчера для дистрибутива |
| `--launcher-version` | из `Launcher/src/config.hpp` | версия лаунчера (`kLauncherVersion`) в `files/launcher/TotallyLauncher-<ver>.exe/.zip` |
| `--skip-launcher` | — | не пересобирать дистрибутив (секция `launcher` остаётся из прошлого `latest.json`) |
| `--base-url` | `https://totally-files.pages.dev` | production URL Pages |
| `--out` | `Server/pages-files` | папка, которую загружаем в Pages |
| `--no-dll-copy` | — | не копировать `region_cheat.dll` рядом с zip |

Скрипт детерминирован: zip собирается с фиксированной датой и `ZIP_STORED`, поэтому одинаковые
входные файлы дают одинаковый `sha256` (проверено повторной сборкой). После сборки скрипт сам
распаковывает zip и сверяет SHA-256 DLL внутри.

## Загрузка в Pages

**Вариант A — drag-and-drop (без CLI):**
Cloudflare Dashboard → Workers & Pages → `totally-files` → **Create deployment** → перетащить
**содержимое** папки `Server/pages-files` (`latest.json` и папку `files`) → **Deploy**.
Важно: перетаскивать именно содержимое (а не саму папку `pages-files`), иначе `latest.json`
окажется по пути `/pages-files/latest.json`.

**Вариант B — CLI:**
```bash
cd Server
npx wrangler pages deploy pages-files --project-name totally-files --branch main
```

Проверка:
```bash
curl -s https://totally-files.pages.dev/latest.json
curl -sI https://totally-files.pages.dev/files/launcher/TotallyLauncher-1.0.1.exe   # 200, application/octet-stream
curl -sI https://totally-files.pages.dev/files/v1.1.1/region_cheat-1.1.1.zip       # 200, application/zip
curl -s https://<worker>/api/v1/latest.json                                    # то же тело + X-Signature
```

## Обновление чита (обычный цикл)

1. Пересобрать `чит/build/region_cheat.dll`.
2. `python pages/publish.py --version 1.2.0`
3. Загрузить `pages-files/` в Pages (A или B).
4. Всё: Worker отдаёт подписанный `latest.json` (свежесть ≤ 1 мин из-за кэша Worker),
   лаунчер видит обновление и `dll_sha256`, бот отправляет новую ссылку на лаунчер.

## Откат

`pages/releases/latest-<версия>.json` хранит каждую собранную версию манифеста. Чтобы откатиться:
скопировать нужный файл как `pages-files/latest.json` (файлы старых версий в `files/` не удаляются)
и заново загрузить в Pages.

## Ограничения Pages

- Один файл — до 25 MiB (exe лаунчера ~7.5 МБ с вшитой DLL, DLL ~4.8 МБ, zip лаунчера ~7.5 МБ — с запасом).
- До 20 000 файлов на деплой; старые версии можно чистить вручную.
- Pages отдаёт статику без подписи; подпись `X-Signature` добавляет Worker при проксировании
  (`GET /api/v1/latest.json`). Файлы лаунчер проверяет по SHA-256 из подписанного манифеста.
