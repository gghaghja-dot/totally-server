#!/usr/bin/env python3
"""pages/publish.py — сборка папки pages-files/ для Cloudflare Pages (проект totally-files).

Что публикуется:
  • latest.json                          — манифест (version, dll_sha256, min_version, launcher{...});
  • files/launcher/TotallyLauncher-<lver>.exe — единственный файл для скачивания (DLL чита вшита в exe).
  НИКАКИХ zip-архивов и отдельных region_cheat.dll в Pages не выкладывается (--dll используется только
  для сверки: скрипт проверяет, что именно эта DLL вшита в exe лаунчера, и берёт её SHA-256 для манифеста).

Защита от ошибок публикации:
  • если DLL из --dll не вшита в exe лаунчера — ошибка (пересоберите лаунчер: cd Launcher && bash build.sh);
  • если exe лаунчера изменился, а версия лаунчера не выросла — ошибка (поднимите kLauncherVersion
    в Launcher/src/config.hpp, иначе клиенты не увидят обновление). Обойти: --allow-same-launcher.
  • старые версии из pages-files удаляются автоматически (кроме текущего exe лаунчера).

Затем (вручную, владельцем):
  • CLI: npx wrangler pages deploy pages-files --project-name totally-files --branch main
  • или drag-and-drop: Cloudflare Dashboard → Workers & Pages → totally-files → Create deployment →
    перетащить СОДЕРЖИМОЕ папки pages-files (latest.json и папку files), Deploy.

Порядок деплоя при обновлении: сначала Worker (npx wrangler deploy в Server/worker), потом Pages —
новый лаунчер требует от Worker'а поддержку nonce в /verify.

Пример:
  python pages/publish.py --version 1.1.2
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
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

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")

# Метка в exe (extern "C" g_totally_embed_marker из Launcher/src/core/embed.cpp):
# если её нет — DLL чита не вшита в exe, публиковать нечего (отдельный файл DLL мы не выкладываем).
EMBED_MARKER = b"TOTALLY_DLL_EMBEDDED_v1"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def semver_tuple(s: str) -> tuple[int, int, int]:
    a, b, c = s.split(".")
    return int(a), int(b), int(c)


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
    ap.add_argument("--dll", default=str(DEFAULT_DLL),
                    help="путь к region_cheat.dll (для сверки со вшитой в exe и SHA-256 в манифесте; не публикуется)")
    ap.add_argument("--version", required=True, help="версия чита, semver (например 1.1.2)")
    ap.add_argument("--notes", action="append", default=[], help="строка списка изменений (можно несколько раз)")
    ap.add_argument("--min-version", default="1.0.0", help="минимальная версия лаунчера (по умолчанию 1.0.0)")
    ap.add_argument("--launcher", default=str(DEFAULT_LAUNCHER), help="путь к TotallyLauncher.exe")
    ap.add_argument("--launcher-version", default=None,
                    help="версия лаунчера (по умолчанию берётся kLauncherVersion из Launcher/src/config.hpp)")
    ap.add_argument("--skip-launcher", action="store_true",
                    help="не обновлять exe лаунчера (только latest.json; DLL должна совпадать с уже опубликованной)")
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL, help="production URL проекта Pages")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="папка pages-files (что загружать в Pages)")
    ap.add_argument("--releases-dir", default=str(DEFAULT_RELEASES), help="куда сохранять копии latest.json")
    ap.add_argument("--allow-same-launcher", action="store_true",
                    help="разрешить публикацию изменившегося exe с той же версией лаунчера (клиенты его не увидят!)")
    ap.add_argument("--keep-old", action="store_true",
                    help="не удалять старые версии из pages-files (по умолчанию удаляются)")
    ap.add_argument("--no-dll-copy", action="store_true",
                    help="устарело и игнорируется: открытая DLL и zip больше не публикуются никогда")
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
    launcher_dir = out_dir / "files" / "launcher"
    launcher_dir.mkdir(parents=True, exist_ok=True)

    prev = read_previous_latest(out_dir)
    prev_launcher = prev.get("launcher") if isinstance(prev.get("launcher"), dict) else None
    launcher_block = prev_launcher

    # ---- 1. exe лаунчера (единственный публикуемый файл; DLL вшита внутрь)
    if not args.skip_launcher:
        exe_path = Path(args.launcher)
        if not exe_path.is_file():
            raise SystemExit(
                f"Ошибка: лаунчер не найден: {exe_path}\n"
                "Соберите его: cd Launcher && bash build.sh"
            )
        exe_bytes = exe_path.read_bytes()
        check_pe(exe_bytes, "TotallyLauncher.exe")
        if EMBED_MARKER not in exe_bytes:
            raise SystemExit(
                "Ошибка: в exe лаунчера нет вшитой DLL (маркер TOTALLY_DLL_EMBEDDED_v1 не найден).\n"
                "Отдельная DLL и zip не публикуются — пересоберите лаунчер: cd Launcher && bash build.sh"
            )
        if dll_bytes not in exe_bytes:
            raise SystemExit(
                "Ошибка: DLL из --dll не совпадает с вшитой в exe лаунчера.\n"
                "Соберите DLL и лаунчер заново: cd чит && bash build.sh; cd ../Launcher && bash build.sh"
            )
        lver = args.launcher_version
        exe_sha = sha256_bytes(exe_bytes)
        if prev_launcher and prev_launcher.get("sha256") and prev_launcher.get("sha256") != exe_sha:
            try:
                prev_ver = str(prev_launcher.get("version") or "0.0.0")
                if SEMVER_RE.match(prev_ver) and semver_tuple(lver) <= semver_tuple(prev_ver) and not args.allow_same_launcher:
                    raise SystemExit(
                        f"Ошибка: exe лаунчера изменился (sha256 {prev_launcher.get('sha256')[:12]}… → {exe_sha[:12]}…), "
                        f"а версия лаунчера не выросла ({prev_ver} → {lver}).\n"
                        "Клиенты не увидят обновление. Поднимите kLauncherVersion в Launcher/src/config.hpp, "
                        "пересоберите лаунчер или используйте --allow-same-launcher (не рекомендуется)."
                    )
            except ValueError:
                pass
        lexe_name = f"TotallyLauncher-{lver}.exe"
        (launcher_dir / lexe_name).write_bytes(exe_bytes)
        launcher_block = {
            "version": lver,
            "url": f"{base_url}/files/launcher/{lexe_name}",
            "sha256": exe_sha,
            "size": len(exe_bytes),
        }
        print(f" Лаунчер:          v{lver}, DLL вшита в exe (RCDATA, {len(exe_bytes)} б)")
    elif launcher_block is None:
        raise SystemExit(
            "Ошибка: --skip-launcher указан, но в pages-files/latest.json ещё нет секции launcher — "
            "соберите дистрибутив лаунчера (уберите --skip-launcher)."
        )
    else:
        # --skip-launcher: проверяем, что DLL совпадает с уже опубликованным exe (если он есть локально)
        prev_exe = launcher_dir / f"TotallyLauncher-{launcher_block.get('version')}.exe"
        if prev_exe.is_file():
            prev_bytes = prev_exe.read_bytes()
            if dll_bytes not in prev_bytes:
                raise SystemExit(
                    "Ошибка: --skip-launcher, но DLL из --dll не совпадает с уже опубликованным exe лаунчера.\n"
                    "Соберите DLL и лаунчер заново и публикуйте без --skip-launcher."
                )

    # ---- 1b. постоянный алиас для бота/сайта: /files/launcher/TotallyLauncher-latest.exe
    # всегда ведёт (302) на exe текущей версии. Ссылка не зависит от версии и не требует
    # правок env на Render — бот использует её как запасной вариант по умолчанию.
    if launcher_block and launcher_block.get("version"):
        alias_target = f"/files/launcher/TotallyLauncher-{launcher_block['version']}.exe"
        (out_dir / "_redirects").write_text(
            "# генерируется publish.py: постоянная ссылка на актуальный лаунчер\n"
            f"/files/launcher/TotallyLauncher-latest.exe {alias_target} 302\n",
            encoding="utf-8",
        )
        print(f" Алиас Pages:      /files/launcher/TotallyLauncher-latest.exe -> {alias_target} (302)")

    # ---- 2. latest.json (без ссылок на отдельную DLL/zip: их в Pages нет)
    latest = {
        "version": ver,
        "published_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "url": None,
        "sha256": None,
        "size": 0,
        "dll_sha256": dll_sha,
        "dll_url": None,
        "notes": list(args.notes),
        "min_version": args.min_version,
        "launcher": launcher_block,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "latest.json").write_text(json.dumps(latest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # ---- 3. чистка: в Pages остаются только latest.json и текущий exe лаунчера
    removed: list[str] = []
    if not args.keep_old:
        files_root = out_dir / "files"
        if files_root.is_dir():
            keep_exe = None
            if launcher_block:
                keep_exe = f"TotallyLauncher-{launcher_block['version']}.exe"
            for entry in sorted(files_root.iterdir()):
                if entry.name == "launcher":
                    ldir = files_root / "launcher"
                    for sub in sorted(ldir.iterdir()):
                        if sub.name != keep_exe:
                            if sub.is_dir():
                                shutil.rmtree(sub)
                            else:
                                sub.unlink()
                            removed.append(f"files/launcher/{sub.name}")
                    continue
                # любые каталоги/файлы версий чита (v1.1.1/region_cheat*.zip, region_cheat.dll и т.п.)
                if entry.is_dir():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
                removed.append(f"files/{entry.name}")

    # ---- 4. копия релиза (для отката)
    rel_dir = Path(args.releases_dir)
    rel_dir.mkdir(parents=True, exist_ok=True)
    (rel_dir / f"latest-{ver}.json").write_text(json.dumps(latest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # ---- итог
    print("=" * 68)
    print(f" Версия чита:      {ver}")
    print(f" DLL (вшита в exe): {dll_path}  ({len(dll_bytes)} б)")
    print(f" dll_sha256:       {dll_sha}")
    if launcher_block:
        print(f" Лаунчер:          v{launcher_block['version']}  ({launcher_block['size']} б)")
        print(f" launcher sha256:  {launcher_block['sha256']}")
        print(f" URL лаунчера:     {launcher_block['url']}  (прямой exe)")
    print(" Публикуемые файлы: latest.json + files/launcher/TotallyLauncher-*.exe (zip и открытых DLL нет)")
    print(f" latest.json:      {out_dir / 'latest.json'}")
    print(f" копия релиза:     {rel_dir / ('latest-' + ver + '.json')}")
    if removed:
        print(f" Удалены старые:   {', '.join(removed)}")
    elif args.keep_old:
        print(" Старые версии:    оставлены (--keep-old)")
    print("=" * 68)
    print("")
    print("Порядок деплоя (если менялся Worker):")
    print("  1) Worker:  cd Server/worker && npx wrangler deploy")
    print("  2) Pages:   npx wrangler pages deploy \"%s\" --project-name totally-files --branch main" % out_dir)
    print("")
    print("Проверка после загрузки:")
    print(f"  curl -s {base_url}/latest.json")
    print("  curl -s https://<worker>/api/v1/latest.json   # то же тело + заголовок X-Signature")
    print("")
    print("Откат: в releases/ лежат копии latest-<версия>.json — вернуть нужный как latest.json")
    print("        и заново загрузить в Pages.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
