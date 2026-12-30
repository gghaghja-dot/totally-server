#!/usr/bin/env python3
"""pages/publish.py — сборка папки pages-files/ для Cloudflare Pages (проект totally-files).

Что делает:
  1. Собирает zip (ZIP_STORED) с region_cheat.dll  -> pages-files/files/v<ver>/region_cheat-<ver>.zip
  2. Копирует саму DLL                              -> pages-files/files/v<ver>/region_cheat.dll
  3. Собирает дистрибутив лаунчера (exe + dll + README.txt)
                                                    -> pages-files/files/launcher/TotallyLauncher-<lver>.zip
  4. Пишет манифест                                 -> pages-files/latest.json
     (version, url, sha256, size, dll_sha256, notes, min_version, launcher{version,url,sha256,size})
  5. Печатает итог и инструкцию по загрузке в Cloudflare Pages.

Затем (вручную, владельцем):
  • drag-and-drop: Cloudflare Dashboard → Workers & Pages → totally-files → Create deployment →
    перетащить СОДЕРЖИМОЕ папки pages-files (latest.json и папку files), Deploy;
  • или CLI: npx wrangler pages deploy pages-files --project-name totally-files --branch main

После загрузки Worker (api) начнёт отдавать новый latest.json с подписью, лаунчер увидит
обновление, а бот — новую ссылку на лаунчер (секция launcher.url).

Пример:
  python pages/publish.py --version 1.1.0 --notes "Улучшен Silent Aim" --notes "Исправлен Anim Break"
  python pages/publish.py --version 1.1.0 --skip-launcher      # только DLL, launcher-секцию не трогать
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent          # Server/pages
SERVER = HERE.parent                            # Server
REPO = SERVER.parent                            # F:/VES

DEFAULT_DLL = REPO / "чит" / "build" / "region_cheat.dll"
DEFAULT_LAUNCHER = REPO / "Launcher" / "build" / "TotallyLauncher.exe"
LAUNCHER_CONFIG_HPP = REPO / "Launcher" / "src" / "config.hpp"
DEFAULT_OUT = SERVER / "pages-files"
DEFAULT_RELEASES = HERE / "releases"
DEFAULT_BASE_URL = "https://totally-files.pages.dev"

FIXED_ZIP_TIME = (2020, 1, 1, 0, 0, 0)  # детерминированный zip: одинаковый sha256 при пересборке
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")

LAUNCHER_README = (
    "Totally Launcher\r\n"
    "=================\r\n\r\n"
    "1. Запустите TotallyLauncher.exe (DLL чита уже вшита в exe, отдельный файл не нужен).\r\n"
    "2. Введите ключ из бота и нажмите «Войти».\r\n"
    "3. Запустите игру, затем нажмите «Запустить чит» в лаунчере.\r\n"
    "4. В игре нажмите INSERT — откроется меню.\r\n\r\n"
    "Настройки, лицензия и логи лежат в папке config рядом с лаунчером.\r\n"
    "Обновления лаунчер ставит сам при запуске (скачивает новый exe, заменяет себя и перезапускается).\r\n"
)

# Метка в exe (extern "C" g_totally_embed_marker из Launcher/src/core/embed.cpp):
# если она есть — DLL чита вшита в exe ресурсом RCDATA (Вариант A) и отдельный файл в архиве не нужен.
EMBED_MARKER = b"TOTALLY_DLL_EMBEDDED_v1"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def add_file(zf: zipfile.ZipFile, arcname: str, data: bytes) -> None:
    """Добавить файл в zip без сжатия и с фиксированной датой (детерминированно)."""
    zi = zipfile.ZipInfo(arcname, date_time=FIXED_ZIP_TIME)
    zi.compress_type = zipfile.ZIP_STORED
    zi.external_attr = 0o644 << 16
    zf.writestr(zi, data)


def build_zip(files: list[tuple[str, bytes]]) -> bytes:
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        for arcname, data in files:
            add_file(zf, arcname, data)
    return buf.getvalue()


def check_pe(data: bytes, what: str) -> None:
    if len(data) < 64 or data[:2] != b"MZ":
        raise SystemExit(f"Ошибка: {what} не похож на PE-файл (нет сигнатуры MZ)")


def read_previous_latest(out_dir: Path) -> dict:
    p = out_dir / "latest.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def read_launcher_version_from_source() -> str | None:
    """Версия лаунчера из Launcher/src/config.hpp (kLauncherVersion) — чтобы не забывать --launcher-version."""
    if not LAUNCHER_CONFIG_HPP.is_file():
        return None
    try:
        text = LAUNCHER_CONFIG_HPP.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return None
    m = re.search(r'kLauncherVersion\s*=\s*"(\d+\.\d+\.\d+)"', text)
    return m.group(1) if m else None


def main() -> int:
    ap = argparse.ArgumentParser(description="Сборка pages-files/ для Cloudflare Pages (Totally)")
    ap.add_argument("--dll", default=str(DEFAULT_DLL), help="путь к region_cheat.dll")
    ap.add_argument("--version", required=True, help="версия чита, semver (например 1.1.0)")
    ap.add_argument("--notes", action="append", default=[], help="строка списка изменений (можно несколько раз)")
    ap.add_argument("--min-version", default="1.0.0", help="минимальная версия лаунчера (по умолчанию 1.0.0)")
    ap.add_argument("--launcher", default=str(DEFAULT_LAUNCHER), help="путь к TotallyLauncher.exe")
    ap.add_argument("--launcher-version", default=None,
                    help="версия лаунчера (по умолчанию берётся kLauncherVersion из Launcher/src/config.hpp)")
    ap.add_argument("--skip-launcher", action="store_true", help="не пересобирать дистрибутив лаунчера")
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL, help="production URL проекта Pages")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="папка pages-files (что загружать в Pages)")
    ap.add_argument("--releases-dir", default=str(DEFAULT_RELEASES), help="куда сохранять копии latest.json")
    ap.add_argument("--no-dll-copy", action="store_true", help="не класть region_cheat.dll рядом с zip")
    ap.add_argument("--keep-old", action="store_true",
                    help="не удалять старые версии чита/лаунчера из pages-files (по умолчанию удаляются)")
    args = ap.parse_args()

    if args.launcher_version is None:
        args.launcher_version = read_launcher_version_from_source() or "1.0.0"

    if not SEMVER_RE.match(args.version):
        raise SystemExit(f"Ошибка: --version должен быть semver MAJOR.MINOR.PATCH, получено: {args.version!r}")
    if not SEMVER_RE.match(args.min_version):
        raise SystemExit(f"Ошибка: --min-version должен быть semver, получено: {args.min_version!r}")
    if not SEMVER_RE.match(args.launcher_version):
        raise SystemExit(f"Ошибка: --launcher-version должен быть semver, получено: {args.launcher_version!r}")

    base_url = args.base_url.rstrip("/")
    out_dir = Path(args.out)
    dll_path = Path(args.dll)

    if not dll_path.is_file():
        raise SystemExit(f"Ошибка: DLL не найдена: {dll_path}")
    dll_bytes = dll_path.read_bytes()
    check_pe(dll_bytes, "region_cheat.dll")
    dll_sha = sha256_bytes(dll_bytes)

    ver = args.version
    ver_dir = out_dir / "files" / f"v{ver}"
    ver_dir.mkdir(parents=True, exist_ok=True)
    launcher_dir = out_dir / "files" / "launcher"
    launcher_dir.mkdir(parents=True, exist_ok=True)

    # ---- 1. zip чита (внутри region_cheat.dll)
    zip_name = f"region_cheat-{ver}.zip"
    zip_bytes = build_zip([("region_cheat.dll", dll_bytes)])
    zip_path = ver_dir / zip_name
    zip_path.write_bytes(zip_bytes)
    zip_sha = sha256_bytes(zip_bytes)

    # контрольная распаковка
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        if names != ["region_cheat.dll"]:
            raise SystemExit(f"Ошибка: неожиданное содержимое архива: {names}")
        if sha256_bytes(zf.read("region_cheat.dll")) != dll_sha:
            raise SystemExit("Ошибка: DLL внутри архива не совпадает с исходной")

    # ---- 2. копия DLL (для справки/прямых ссылок)
    if not args.no_dll_copy:
        (ver_dir / "region_cheat.dll").write_bytes(dll_bytes)

    cheat_url = f"{base_url}/files/v{ver}/{zip_name}"
    dll_url = None if args.no_dll_copy else f"{base_url}/files/v{ver}/region_cheat.dll"

    # ---- 3. дистрибутив лаунчера
    prev = read_previous_latest(out_dir)
    launcher_block = prev.get("launcher") if isinstance(prev.get("launcher"), dict) else None

    if not args.skip_launcher:
        exe_path = Path(args.launcher)
        if not exe_path.is_file():
            raise SystemExit(
                f"Ошибка: лаунчер не найден: {exe_path}\n"
                "Соберите его (cd Launcher && bash build.sh) или запустите с --skip-launcher, "
                "если launcher-секция в latest.json уже актуальна."
            )
        exe_bytes = exe_path.read_bytes()
        check_pe(exe_bytes, "TotallyLauncher.exe")
        lver = args.launcher_version
        lzip_name = f"TotallyLauncher-{lver}.zip"
        embedded = EMBED_MARKER in exe_bytes
        if embedded:
            # Вариант A: DLL уже внутри exe (RCDATA) — отдельный файл в дистрибутив не кладём
            lfiles = [
                ("TotallyLauncher.exe", exe_bytes),
                ("README.txt", LAUNCHER_README.encode("utf-8")),
            ]
        else:
            lfiles = [
                ("TotallyLauncher.exe", exe_bytes),
                ("region_cheat.dll", dll_bytes),
                ("README.txt", LAUNCHER_README.encode("utf-8")),
            ]
        lzip_bytes = build_zip(lfiles)
        print(f" Лаунчер:          DLL {'вшита в exe (RCDATA)' if embedded else 'отдельным файлом в архиве'}")
        # прямой exe (бот отдаёт ссылку на него — скачивается сразу, без распаковки) + zip (запасной вариант)
        lexe_name = f"TotallyLauncher-{lver}.exe"
        (launcher_dir / lexe_name).write_bytes(exe_bytes)
        (launcher_dir / lzip_name).write_bytes(lzip_bytes)
        launcher_block = {
            "version": lver,
            "url": f"{base_url}/files/launcher/{lexe_name}",
            "sha256": sha256_bytes(exe_bytes),
            "size": len(exe_bytes),
            "zip_url": f"{base_url}/files/launcher/{lzip_name}",
            "zip_sha256": sha256_bytes(lzip_bytes),
            "zip_size": len(lzip_bytes),
        }
    elif launcher_block is None:
        raise SystemExit(
            "Ошибка: --skip-launcher указан, но в pages-files/latest.json ещё нет секции launcher — "
            "соберите дистрибутив лаунчера (уберите --skip-launcher)."
        )

    # ---- 4. latest.json
    # «что нового» в обновлениях не пишем: notes пустой (поле оставлено для совместимости)
    latest = {
        "version": ver,
        "published_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "url": cheat_url,
        "sha256": zip_sha,
        "size": len(zip_bytes),
        "dll_sha256": dll_sha,
        "dll_url": dll_url,
        "notes": list(args.notes),
        "min_version": args.min_version,
        "launcher": launcher_block,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "latest.json").write_text(json.dumps(latest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # ---- 4b. чистка старых файлов: в Pages остаются только актуальные версии чита и лаунчера,
    #          чтобы старые (в т.ч. неподписанные/уязвимые) сборки нельзя было скачать по URL
    removed: list[str] = []
    if not args.keep_old:
        files_root = out_dir / "files"
        cur_ver_dir = f"v{ver}"
        if files_root.is_dir():
            for entry in sorted(files_root.iterdir()):
                if entry.name == "launcher":
                    continue
                if entry.name != cur_ver_dir:
                    if entry.is_dir():
                        shutil.rmtree(entry)
                    else:
                        entry.unlink()
                    removed.append(f"files/{entry.name}")
        ldir = files_root / "launcher"
        if ldir.is_dir() and launcher_block:
            keep = {f"TotallyLauncher-{launcher_block['version']}.exe",
                    f"TotallyLauncher-{launcher_block['version']}.zip"}
            for entry in sorted(ldir.iterdir()):
                if entry.name not in keep:
                    if entry.is_dir():
                        shutil.rmtree(entry)
                    else:
                        entry.unlink()
                    removed.append(f"files/launcher/{entry.name}")

    # ---- 5. копия релиза (для отката)
    rel_dir = Path(args.releases_dir)
    rel_dir.mkdir(parents=True, exist_ok=True)
    (rel_dir / f"latest-{ver}.json").write_text(json.dumps(latest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # ---- итог
    print("=" * 68)
    print(f" Версия чита:      {ver}")
    print(f" DLL:              {dll_path}  ({len(dll_bytes)} б)")
    print(f" dll_sha256:       {dll_sha}")
    print(f" ZIP:              {zip_path}  ({len(zip_bytes)} б)")
    print(f" zip sha256:       {zip_sha}")
    print(f" URL чита:         {cheat_url}")
    if launcher_block:
        print(f" Лаунчер:          v{launcher_block['version']}  ({launcher_block['size']} б)")
        print(f" launcher sha256:  {launcher_block['sha256']}")
        print(f" URL лаунчера:     {launcher_block['url']}  (прямой exe)")
        if launcher_block.get("zip_url"):
            print(f" ZIP лаунчера:     {launcher_block['zip_url']}  ({launcher_block['zip_size']} б)")
    print(f" latest.json:      {out_dir / 'latest.json'}")
    print(f" копия релиза:     {rel_dir / ('latest-' + ver + '.json')}")
    if removed:
        print(f" Удалены старые:   {', '.join(removed)}")
    elif args.keep_old:
        print(" Старые версии:    оставлены (--keep-old)")
    print("=" * 68)
    print("")
    print("Дальше — загрузить в Cloudflare Pages (проект totally-files):")
    print("  A) Dashboard → Workers & Pages → totally-files → Create deployment →")
    print(f"     перетащить СОДЕРЖИМОЕ папки: {out_dir}")
    print("  B) npx wrangler pages deploy \"%s\" --project-name totally-files --branch main" % out_dir)
    print("")
    print("Проверка после загрузки:")
    print(f"  curl -s {base_url}/latest.json | head -20")
    print("  curl -s https://<worker>/api/v1/latest.json   # то же тело + заголовок X-Signature")
    print("")
    print("Откат: в releases/ лежат копии latest-<версия>.json — вернуть нужный как latest.json")
    print("        и заново загрузить в Pages (файлы старой версии в files/ остаются).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
