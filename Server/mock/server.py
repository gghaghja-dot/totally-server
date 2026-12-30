#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Totally Launcher — локальный mock-сервер для этапа 1.

Реализует те же эндпоинты, что позже будут у Cloudflare Worker / R2:
    POST /api/v1/verify        — проверка ключа (привязка HWID, срок, бан)
    POST /api/v1/generate      — генерация ключа (X-Bot-Secret, для бота)
    POST /api/v1/reset_hwid    — сброс HWID (X-Bot-Secret)
    POST /api/v1/revoke        — бан ключа (X-Bot-Secret)
    POST /api/v1/unban         — разбан ключа (X-Bot-Secret)
    GET  /api/v1/latest.json   — манифест обновления
    GET  /files/<name>         — файл обновления
    GET  /health               — проверка доступности

Каждый ответ API подписан Ed25519 (заголовок X-Signature = hex-подпись
над сырыми байтами тела ответа). Лаунчер проверяет подпись встроенным
публичным ключом до разбора JSON.

Запуск:
    python server.py                 # 127.0.0.1:8787
    python server.py --port 9000 --latency 600 --reset
    python server.py --show-pubkey   # только напечатать публичный ключ
    python server.py --bot-secret dev-bot-secret

Только стандартная библиотека Python 3.8+ (Ed25519 — эталонная
реализация RFC 8032 на чистом Python, нужна лишь для подписи).
"""

import argparse
import hashlib
import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# --------------------------------------------------------------------------
# Ed25519 (RFC 8032 reference, sign only)
# --------------------------------------------------------------------------
P = 2 ** 255 - 19
L = 2 ** 252 + 27742317777372353535851937790883648493
D = -121665 * pow(121666, P - 2, P) % P
BX = 15112221349535400772501151409588531511454012693041857206046113283949847762202
BY = 46316835694926478169428394003475163141307993866256225615783033603165251855960
BASE = (BX % P, BY % P, 1, BX * BY % P)


def _point_add(a, b):
    x1, y1, z1, t1 = a
    x2, y2, z2, t2 = b
    A = (y1 - x1) * (y2 - x2) % P
    B = (y1 + x1) * (y2 + x2) % P
    C = 2 * t1 * t2 * D % P
    Dd = 2 * z1 * z2 % P
    E, F, G, H = B - A, Dd - C, Dd + C, B + A
    return (E * F % P, G * H % P, F * G % P, E * H % P)


def _point_mul(s, pt):
    q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            q = _point_add(q, pt)
        pt = _point_add(pt, pt)
        s >>= 1
    return q


def _point_compress(pt):
    zinv = pow(pt[2], P - 2, P)
    x = pt[0] * zinv % P
    y = pt[1] * zinv % P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


class Ed25519:
    def __init__(self, seed: bytes):
        assert len(seed) == 32
        h = hashlib.sha512(seed).digest()
        a = int.from_bytes(h[:32], "little")
        a &= (1 << 254) - 8
        a |= 1 << 254
        self.a = a
        self.prefix = h[32:]
        self.public = _point_compress(_point_mul(a, BASE))

    def sign(self, msg: bytes) -> bytes:
        r = int.from_bytes(hashlib.sha512(self.prefix + msg).digest(), "little") % L
        R = _point_compress(_point_mul(r, BASE))
        k = int.from_bytes(hashlib.sha512(R + self.public + msg).digest(), "little") % L
        S = (r + k * self.a) % L
        return R + S.to_bytes(32, "little")


def selftest_ed25519():
    seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    ed = Ed25519(seed)
    assert ed.public.hex() == "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
    assert ed.sign(b"").hex() == (
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
    )
    seed2 = bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
    ed2 = Ed25519(seed2)
    assert ed2.public.hex() == "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c"
    assert ed2.sign(b"\x72").hex() == (
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
        "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
    )


# --------------------------------------------------------------------------
# Конфигурация mock-сервера
# --------------------------------------------------------------------------
HERE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(HERE, "state.json")
FILES_DIR = os.path.join(HERE, "files")
# Фиксированное зерно ТОЛЬКО для этапа 1. На этапе 2 приватный ключ
# генерируется один раз и хранится в секрете Cloudflare Worker (wrangler secret).
SEED = hashlib.sha256(b"totally-launcher-stage1-mock-signing-key").digest()
ED = Ed25519(SEED)

LAUNCHER_VERSION = "1.0.0"
UPDATE_VERSION = "1.1.0"
UPDATE_FILE = "region_cheat-1.1.0.zip"
DLL_FILE = "region_cheat.dll"          # если лежит в files/ — отдаём его sha256 как dll_sha256
DEFAULT_BOT_SECRET = "dev-bot-secret"  # для локальных тестов; в Worker — секрет BOT_SECRET


def dll_sha256():
    """SHA-256 region_cheat.dll из files/ (если файла нет — пустая строка: клиент проверку пропускает)."""
    p = os.path.join(FILES_DIR, DLL_FILE)
    if not os.path.isfile(p):
        return ""
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


KEY_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


def normalize_key(s):
    raw = "".join(ch for ch in str(s or "").upper() if ch in KEY_ALPHABET)
    if len(raw) != 16:
        return None
    return "-".join(raw[i:i + 4] for i in range(0, 16, 4))


def new_key():
    import secrets as _s
    raw = "".join(_s.choice(KEY_ALPHABET) for _ in range(16))
    return "-".join(raw[i:i + 4] for i in range(0, 16, 4))


def utcnow():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def default_licenses():
    now = utcnow()
    return {
        # действующий ключ, привязывается к первому HWID
        "TOTL-DEMO-2026-0001": {"plan": "RegionRP Standard", "status": "active", "expires": iso(now + timedelta(days=30)), "hwid": None, "created": iso(now)},
        # Pro-тариф
        "TOTL-DEMO-2026-0002": {"plan": "RegionRP Pro", "status": "active", "expires": iso(now + timedelta(days=180)), "hwid": None, "created": iso(now)},
        # истёкший ключ
        "TOTL-DEMO-2026-0003": {"plan": "RegionRP Standard", "status": "active", "expires": iso(now - timedelta(days=2)), "hwid": None, "created": iso(now - timedelta(days=32))},
        # заблокированный ключ
        "TOTL-DEMO-2026-0004": {"plan": "RegionRP Standard", "status": "banned", "expires": iso(now + timedelta(days=30)), "hwid": None, "created": iso(now)},
        # привязан к другому ПК
        "TOTL-DEMO-2026-0005": {"plan": "RegionRP Standard", "status": "active", "expires": iso(now + timedelta(days=30)), "hwid": "0000000000000000000000000000000000000000000000000000000000000000", "created": iso(now)},
        # имитация недоступности сервера (тех. работы)
        "TOTL-DEMO-2026-0006": {"plan": "RegionRP Standard", "status": "maintenance", "expires": iso(now + timedelta(days=30)), "hwid": None, "created": iso(now)},
        # имитация 429 rate_limited
        "TOTL-DEMO-2026-0007": {"plan": "RegionRP Standard", "status": "rate_limited", "expires": iso(now + timedelta(days=30)), "hwid": None, "created": iso(now)},
        # имитация launcher_too_old (403)
        "TOTL-DEMO-2026-0008": {"plan": "RegionRP Standard", "status": "launcher_too_old", "expires": iso(now + timedelta(days=30)), "hwid": None, "created": iso(now)},
    }


def default_state():
    return {"licenses": default_licenses(), "orders": {}, "events": [], "requests": 0}


class State:
    def __init__(self, reset=False):
        self.lock = threading.Lock()
        self.data = default_state()
        if not reset and os.path.exists(STATE_PATH):
            try:
                with open(STATE_PATH, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    self.data.update(loaded)
            except Exception:
                self.data = default_state()
        if reset or "licenses" not in self.data or not self.data["licenses"]:
            self.data = default_state()
        self.data.setdefault("orders", {})
        self.data.setdefault("events", [])
        self.save()

    def event(self, license_key, event, reason=None, hwid=None, version=None, stage=None, ip=None, tg=None):
        self.data.setdefault("events", []).append({
            "license_key": license_key, "event": event, "reason": reason, "hwid": hwid,
            "version": version, "stage": stage, "ip": ip, "telegram_user_id": tg,
            "timestamp": int(time.time()),
        })
        # не копим бесконечно в локальном моке
        if len(self.data["events"]) > 500:
            self.data["events"] = self.data["events"][-500:]

    def save(self):
        try:
            with open(STATE_PATH, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            log("не удалось сохранить state.json:", e)

    def license(self, key):
        return self.data["licenses"].get(key)


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


def sign_body(body: bytes) -> str:
    return ED.sign(body).hex()


def make_handler(state: State, latency_ms: int, bot_secret: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "TotallyMock/2.0"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        # ---- helpers -----------------------------------------------------
        def send_json(self, status, obj, sign=True):
            body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if sign:
                self.send_header("X-Signature", sign_body(body))
                self.send_header("X-Signature-Alg", "ed25519")
            self.end_headers()
            self.wfile.write(body)

        def send_file(self, path):
            if not os.path.isfile(path):
                self.send_json(404, {"ok": False, "error": "not_found", "message": "file not found"}, sign=False)
                return
            with open(path, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def read_body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(n) if n > 0 else b""

        def delay(self, factor=1.0):
            if latency_ms > 0:
                time.sleep(latency_ms * factor / 1000.0)

        # ---- routes ------------------------------------------------------
        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/health":
                self.send_json(200, {"ok": True, "service": "totally-mock", "version": LAUNCHER_VERSION, "time": iso(utcnow())}, sign=False)
            elif path == "/api/v1/latest.json":
                self.delay(0.5)
                self.handle_latest()
            elif path.startswith("/files/"):
                name = os.path.basename(path)
                log("GET", path)
                self.delay(0.2)
                self.send_file(os.path.join(FILES_DIR, name))
            elif path == "/api/v1/pubkey":
                self.send_json(200, {"ok": True, "public_key": ED.public.hex()}, sign=False)
            else:
                self.send_json(404, {"ok": False, "error": "not_found"}, sign=False)

        def do_POST(self):
            path = self.path.split("?")[0]
            raw = self.read_body()
            if path == "/api/v1/verify":
                self.delay(1.0)
                self.handle_verify(raw)
            elif path == "/api/v1/generate":
                self.delay(0.3)
                self.handle_generate(raw)
            elif path == "/api/v1/reset_hwid":
                self.delay(0.3)
                self.handle_reset_hwid(raw)
            elif path == "/api/v1/revoke":
                self.delay(0.3)
                self.handle_revoke(raw, True)
            elif path == "/api/v1/unban":
                self.delay(0.3)
                self.handle_revoke(raw, False)
            else:
                self.send_json(404, {"ok": False, "error": "not_found"}, sign=False)

        # ---- бот-эндпоинты (X-Bot-Secret) ---------------------------------
        def bot_auth(self):
            got = self.headers.get("X-Bot-Secret") or ""
            if got != bot_secret:
                self.send_json(401, {"ok": False, "error": "unauthorized", "message": "Неверный X-Bot-Secret"})
                return False
            return True

        def parse_json(self, raw):
            try:
                return json.loads(raw.decode("utf-8"))
            except Exception:
                self.send_json(400, {"ok": False, "error": "bad_request", "message": "invalid json"})
                return None

        def handle_generate(self, raw):
            if not self.bot_auth():
                return
            req = self.parse_json(raw)
            if req is None:
                return
            order_id = str(req.get("order_id") or "").strip()
            plan = str(req.get("plan") or "RegionRP Standard").strip()
            try:
                days = int(req.get("duration_days") or 0)
            except Exception:
                days = 0
            charge = str(req.get("payment_charge_id") or "").strip()
            tg_id = req.get("telegram_user_id")
            if not order_id or days <= 0:
                self.send_json(400, {"ok": False, "error": "bad_request", "message": "Нужны order_id и duration_days > 0"})
                return
            now = utcnow()
            with state.lock:
                if charge:
                    for o in state.data["orders"].values():
                        if o.get("payment_charge_id") == charge:
                            self.send_json(409, {"ok": False, "error": "duplicate_charge", "message": "Платёж уже обработан", "order_id": o.get("order_id")})
                            return
                key = new_key()
                for _ in range(5):
                    if key not in state.data["licenses"]:
                        break
                    key = new_key()
                expires = iso(now + timedelta(days=days))
                state.data["licenses"][key] = {
                    "plan": plan, "status": "active", "expires": expires, "hwid": None,
                    "created": iso(now), "activated_at": None, "source": order_id, "note": None,
                }
                state.data["orders"][order_id] = {
                    "order_id": order_id, "telegram_user_id": tg_id,
                    "telegram_username": req.get("telegram_username"),
                    "telegram_first_name": req.get("telegram_first_name"),
                    "stars_amount": req.get("stars_amount"), "plan": plan, "duration_days": days,
                    "purchased_at": int(now.timestamp()), "expires_at": int((now + timedelta(days=days)).timestamp()),
                    "license_key": key, "payment_charge_id": charge, "status": "paid",
                }
                state.event(key, "key_generated", reason=order_id, tg=tg_id)
                state.save()
            log("GENERATE key=%s plan=%s days=%d order=%s" % (key, plan, days, order_id))
            self.send_json(200, {"ok": True, "key": key, "expires_at": expires, "order_id": order_id})

        def handle_reset_hwid(self, raw):
            if not self.bot_auth():
                return
            req = self.parse_json(raw)
            if req is None:
                return
            key = normalize_key(req.get("key"))
            with state.lock:
                lic = state.data["licenses"].get(key) if key else None
                if lic is None:
                    self.send_json(404, {"ok": False, "error": "invalid_key", "message": "Ключ не найден"})
                    return
                lic["hwid"] = None
                lic["activated_at"] = None
                state.event(key, "key_hwid_reset")
                state.save()
            log("RESET_HWID key=%s" % key)
            self.send_json(200, {"ok": True, "key": key})

        def handle_revoke(self, raw, ban):
            if not self.bot_auth():
                return
            req = self.parse_json(raw)
            if req is None:
                return
            key = normalize_key(req.get("key"))
            with state.lock:
                lic = state.data["licenses"].get(key) if key else None
                if lic is None:
                    self.send_json(404, {"ok": False, "error": "invalid_key", "message": "Ключ не найден"})
                    return
                lic["status"] = "banned" if ban else "active"
                state.event(key, "key_revoked" if ban else "key_unbanned")
                state.save()
            log(("REVOKE" if ban else "UNBAN") + " key=%s" % key)
            self.send_json(200, {"ok": True, "key": key, "status": lic["status"]})

        # ---- verify ------------------------------------------------------
        def handle_verify(self, raw):
            try:
                req = json.loads(raw.decode("utf-8"))
            except Exception:
                self.send_json(400, {"ok": False, "error": "bad_request", "message": "invalid json"})
                return
            key = normalize_key(req.get("key")) or str(req.get("key", "")).strip().upper()
            hwid = str(req.get("hwid", "")).strip().lower()
            ver = str(req.get("version", ""))
            stage = str(req.get("stage", ""))
            log("VERIFY key=%s hwid=%s… ver=%s stage=%s" % (key, hwid[:12], ver, stage))

            with state.lock:
                state.data["requests"] = state.data.get("requests", 0) + 1
                lic = state.data["licenses"].get(key)
                now = utcnow()
                ip = self.client_address[0] if self.client_address else None
                if lic is None:
                    state.event(key, "key_verify_fail", reason="invalid_key", hwid=hwid, version=ver, stage=stage, ip=ip)
                    state.save()
                    self.send_json(401, {"ok": False, "error": "invalid_key", "message": "Ключ не найден"})
                    return
                st = lic.get("status")
                if st == "banned":
                    state.event(key, "key_verify_fail", reason="banned", hwid=hwid, version=ver, stage=stage, ip=ip)
                    state.save()
                    self.send_json(403, {"ok": False, "error": "banned", "message": "Лицензия заблокирована"})
                    return
                if st == "maintenance":
                    state.event(key, "key_verify_fail", reason="maintenance", hwid=hwid, version=ver, stage=stage, ip=ip)
                    state.save()
                    self.send_json(503, {"ok": False, "error": "maintenance", "message": "Сервер на техническом обслуживании"})
                    return
                if st == "rate_limited":
                    state.save()
                    self.send_json(429, {"ok": False, "error": "rate_limited", "message": "Слишком много попыток, попробуйте позже"})
                    return
                if st == "launcher_too_old":
                    state.save()
                    self.send_json(403, {"ok": False, "error": "launcher_too_old", "message": "Версия лаунчера устарела"})
                    return
                exp = datetime.strptime(lic["expires"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                if exp <= now:
                    state.event(key, "key_verify_fail", reason="expired", hwid=hwid, version=ver, stage=stage, ip=ip)
                    state.save()
                    self.send_json(403, {"ok": False, "error": "expired", "message": "Срок действия ключа истёк", "expires_at": lic["expires"]})
                    return
                if not hwid or len(hwid) != 64:
                    state.save()
                    self.send_json(400, {"ok": False, "error": "bad_hwid", "message": "Некорректный HWID"})
                    return
                bound = lic.get("hwid")
                if bound is None:
                    lic["hwid"] = hwid
                    lic["activated_at"] = iso(now)
                    state.event(key, "key_activated", hwid=hwid, version=ver, stage=stage, ip=ip)
                    log("  -> HWID привязан к ключу", key)
                elif bound != hwid:
                    state.event(key, "key_hwid_mismatch", hwid=hwid, version=ver, stage=stage, ip=ip)
                    state.save()
                    self.send_json(403, {"ok": False, "error": "hwid_mismatch", "message": "Ключ привязан к другому компьютеру"})
                    return
                state.event(key, "key_verify_ok", hwid=hwid, version=ver, stage=stage, ip=ip)
                token = hashlib.sha256((key + "|" + hwid + "|" + iso(now) + "|" + os.urandom(8).hex()).encode()).hexdigest()[:32]
                state.save()
            masked = key[:4] + "-••••-••••-" + key[-4:]
            self.send_json(200, {
                "ok": True,
                "token": token,
                "plan": lic["plan"],
                "expires_at": lic["expires"],
                "activated_at": lic.get("activated_at") or iso(now),
                "key_masked": masked,
                "hwid": hwid,
                "server_time": iso(now),
                "launcher_version": LAUNCHER_VERSION,
                "update_available": UPDATE_VERSION,
                "dll_sha256": dll_sha256(),
            })

        # ---- latest.json -------------------------------------------------
        def handle_latest(self):
            log("GET /api/v1/latest.json")
            fpath = os.path.join(FILES_DIR, UPDATE_FILE)
            if not os.path.isfile(fpath):
                os.makedirs(FILES_DIR, exist_ok=True)
                # заглушка файла обновления (на этапе 2 здесь будет реальный архив с DLL)
                with open(fpath, "wb") as f:
                    f.write(b"TOTALLY-UPDATE-STAGE1-STUB\n" * 4096)
            with open(fpath, "rb") as f:
                blob = f.read()
            sha = hashlib.sha256(blob).hexdigest()
            host = self.headers.get("Host") or "127.0.0.1:8787"
            self.send_json(200, {
                "version": UPDATE_VERSION,
                "published_at": "2026-12-29T18:00:00Z",
                "url": "http://%s/files/%s" % (host, UPDATE_FILE),
                "sha256": sha,
                "size": len(blob),
                "dll_sha256": dll_sha256(),
                "min_version": "1.0.0",
                "notes": [
                    "ESP Car: 3D Box теперь точно по кузову",
                    "Anim Break в категории Misc",
                    "Мелкие исправления стабильности",
                ],
            })

    return Handler


def main():
    ap = argparse.ArgumentParser(description="Totally Launcher mock server (stage 1)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--latency", type=int, default=350, help="доп. задержка ответа, мс (имитация сети)")
    ap.add_argument("--reset", action="store_true", help="сбросить привязки HWID и статистику")
    ap.add_argument("--bot-secret", default=os.environ.get("BOT_SECRET", DEFAULT_BOT_SECRET),
                    help="значение заголовка X-Bot-Secret для /generate, /reset_hwid, /revoke, /unban")
    ap.add_argument("--show-pubkey", action="store_true")
    args = ap.parse_args()

    selftest_ed25519()
    if args.show_pubkey:
        print(ED.public.hex())
        return

    state = State(reset=args.reset)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(state, args.latency, args.bot_secret))
    srv.daemon_threads = True
    print("=" * 62)
    print(" Totally mock server  http://%s:%d" % (args.host, args.port))
    print(" public key (hex):    %s" % ED.public.hex())
    print(" latency:             %d ms" % args.latency)
    print(" bot secret:          %s" % args.bot_secret)
    print(" keys:")
    for k, v in state.data["licenses"].items():
        print("   %-22s %-18s %s" % (k, v["status"], v["plan"]))
    print("=" * 62, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


if __name__ == "__main__":
    main()
