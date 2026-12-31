# Server/pages — публикация файлов в Cloudflare Pages

Файлы проекта (`latest.json` и exe лаунчера) хранятся в **Cloudflare Pages**:
проект `totally-files`, production URL **https://totally-files.pages.dev**
(не `*.totally-files.pages.dev` — это URL конкретного деплоя). R2 не используется.

```
pages/
├─ publish.py        # сборка pages-files/ (latest.json + exe лаунчера; zip и открытых DLL нет)
├─ releases/         # копии latest-<версия>.json для отката (создаётся publish.py, в .gitignore)
└─ README.md
```

## Что лежит в Pages

```
latest.json                                          # корень: манифест обновления (без подписи; Worker подписывает на лету)
files/launcher/TotallyLauncher-<ver>.exe             # единственный публикуемый файл: exe лаунчера (DLL чита вшита внутрь)
```

**Никаких zip-архивов и отдельных `region_cheat.dll` в Pages нет.** `--dll` в `publish.py` нужен только
чтобы сверить: именно эта DLL вшита в exe лаунчера (иначе скрипт остановится с ошибкой), и взять её
SHA-256 для манифеста. Обновление чита приходит только вместе с новым exe лаунчера (новый exe → новая
версия лаунчера в `config.hpp` → автообновление у клиентов).

`latest.json`:
```json
{
  "version": "1.1.4",
  "published_at": "2026-12-31T10:00:00Z",
  "url": null,
  "sha256": null,
  "size": 0,
  "dll_sha256": "<sha256 region_cheat.dll, вшитой в exe>",
  "dll_url": null,
  "notes": [],
  "min_version": "1.0.0",
  "launcher": {
    "version": "1.0.5",
    "url": "https://totally-files.pages.dev/files/launcher/TotallyLauncher-1.0.5.exe",
    "sha256": "<sha256 exe>",
    "size": 7600000
  }
}
```
`launcher.url` — **прямая ссылка на .exe** последней версии лаунчера: её берёт бот при выдаче ключа.
В корне `pages-files/` `publish.py` также пишет `_redirects`: `/files/launcher/TotallyLauncher-latest.exe`
→ 302 на exe текущей версии. Это постоянный алиас (не зависит от версии) — запасная ссылка бота по
умолчанию и удобная «всегда свежая» ссылка для сайта/канала.
`launcher.version` — версия лаунчера (берётся из `Launcher/src/config.hpp` автоматически): если она
больше версии запущенного exe, лаунчер сам скачивает новый exe, сверяет `sha256`, заменяет себя и
перезапускается. `dll_sha256` — SHA-256 актуальной `region_cheat.dll`: лаунчер сверяет с ним SHA-256
вшитой DLL перед внедрением (и `/verify` возвращает его же). `url`/`sha256`/`size`/`dll_url` оставлены
пустыми (`null`) для совместимости со старыми лаунчерами; «что нового» (`notes`) не отображается.

## Сборка

```bash
cd Server
python pages/publish.py --version 1.1.4
```

Аргументы:

| Аргумент | По умолчанию | Назначение |
|---|---|---|
| `--version` | (обязателен) | версия чита, semver `MAJOR.MINOR.PATCH` |
| `--notes` | пусто | не используется: «что нового» в обновлениях не пишется (поле `notes` пустое) |
| `--dll` | `чит/build/region_cheat.dll` | DLL для сверки со вшитой в exe и SHA-256 в манифесте (не публикуется) |
| `--min-version` | `1.0.0` | минимальная версия лаунчера (ниже — `launcher_too_old`) |
| `--launcher` | `Launcher/build/TotallyLauncher.exe` | exe лаунчера (единственный публикуемый файл) |
| `--launcher-version` | из `Launcher/src/config.hpp` | версия лаунчера (`kLauncherVersion`) |
| `--skip-launcher` | — | не обновлять exe (только `latest.json`; DLL должна совпадать с уже опубликованным exe) |
| `--allow-same-launcher` | — | разрешить изменившийся exe с той же версией (клиенты его не увидят!) |
| `--keep-old` | — | не удалять старые файлы из `pages-files` |
| `--base-url` | `https://totally-files.pages.dev` | production URL Pages |
| `--out` | `Server/pages-files` | папка, которую загружаем в Pages |
| `--no-dll-copy` | — | устарело и игнорируется (открытая DLL не публикуется никогда) |

Защитные проверки `publish.py`:
- в exe нет маркера вшитой DLL (`TOTALLY_DLL_EMBEDDED_v1`) → ошибка (пересобрать лаунчер);
- DLL из `--dll` не найдена внутри exe байт-в-байт → ошибка (DLL и лаунчер рассинхронизированы);
- exe изменился (sha256 другой), а `launcher.version` не выросла → ошибка (поднять `kLauncherVersion`);
- старые `files/v*` (zip/DLL прошлых версий) и старые exe/zip лаунчера **удаляются автоматически**.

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
curl -sI https://totally-files.pages.dev/files/launcher/TotallyLauncher-1.0.5.exe   # 200, application/octet-stream
curl -sI https://totally-files.pages.dev/files/v1.1.3/region_cheat-1.1.4.zip         # 404 (zip больше не публикуется)
curl -s https://<worker>/api/v1/latest.json                                          # то же тело + X-Signature
```

## Обновление чита (обычный цикл)

1. Пересобрать `чит/build/region_cheat.dll` (`bash чит/build.sh` — DLL подписывается Ed25519).
2. Поднять `kLauncherVersion` в `Launcher/src/config.hpp`, пересобрать лаунчер (`bash Launcher/build.sh`).
3. Если менялся Worker — задеплоить его первым: `cd Server/worker && npx wrangler deploy`.
4. `python pages/publish.py --version <новая версия чита>` (например `1.1.4`).
5. Загрузить `pages-files/` в Pages (A или B).
6. Готово: Worker отдаёт подписанный `latest.json`; старые лаунчеры видят новую версию, скачивают
   новый exe, заменяют себя и перезапускаются; бот отправляет новую ссылку на лаунчер.

## Откат

`pages/releases/latest-<версия>.json` хранит каждую собранную версию манифеста. Чтобы откатиться:
скопировать нужный файл как `pages-files/latest.json`, вернуть соответствующий exe в
`pages-files/files/launcher/` (если он был удалён — пересобрать из git/старой сборки) и заново
загрузить в Pages.

## Ограничения Pages

- Один файл — до 25 MiB (exe лаунчера ~7.5 МБ с вшитой DLL — с запасом).
- Pages отдаёт статику без подписи; подпись `X-Signature` добавляет Worker при проксировании
  (`GET /api/v1/latest.json`). Файлы лаунчер проверяет по SHA-256 из подписанного манифеста.
