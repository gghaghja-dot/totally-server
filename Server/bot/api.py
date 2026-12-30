# bot/api.py — вызовы Cloudflare Worker (X-Bot-Secret) и проверка подписи latest.json.
#
# Все POST-эндпоинты бота (/generate, /reset_hwid, /revoke, /unban, /refund, /lookup, /stats,
# /sales) требуют заголовок X-Bot-Secret. latest.json отдаётся Worker-ом с подписью Ed25519
# (X-Signature); если задан PUBLIC_KEY_HEX — подпись проверяется (cryptography), иначе
# доверяем HTTPS-каналу до Worker.

from __future__ import annotations

import asyncio
import json
from typing import Any

import aiohttp

import config


class WorkerError(Exception):
    pass


def verify_signature(body: bytes, sig_hex: str) -> bool:
    """True, если подпись валидна (или проверка не настроена — PUBLIC_KEY_HEX пуст)."""
    if not config.PUBLIC_KEY_HEX:
        return True  # проверка не настроена — доверяем HTTPS-каналу до Worker
    if not sig_hex:
        return False
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except Exception:  # cryptography не установлена — доверяем HTTPS до Worker
        return True
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(config.PUBLIC_KEY_HEX)).verify(
            bytes.fromhex(sig_hex), body
        )
        return True
    except Exception:
        return False


async def _request(method: str, path: str, payload: dict | None = None, retries: int = 3) -> dict[str, Any]:
    """Запрос к Worker с ретраями. Возвращает распарсенный JSON (dict) или {ok: False, error: ...}."""
    if not config.WORKER_URL:
        return {"ok": False, "error": "config", "message": "WORKER_URL не задан"}
    url = config.WORKER_URL + path
    headers = {"Accept": "application/json"}
    if config.BOT_SECRET:
        headers["X-Bot-Secret"] = config.BOT_SECRET

    last_err = "network"
    for attempt in range(retries):
        try:
            timeout = aiohttp.ClientTimeout(total=20)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                if method == "GET":
                    async with session.get(url, headers=headers) as resp:
                        status = resp.status
                        raw = await resp.read()
                        sig = resp.headers.get("X-Signature", "")
                else:
                    async with session.post(url, json=payload or {}, headers=headers) as resp:
                        status = resp.status
                        raw = await resp.read()
                        sig = resp.headers.get("X-Signature", "")

            if method == "GET" and path.endswith("latest.json"):
                if not verify_signature(raw, sig):
                    return {"ok": False, "error": "bad_signature", "message": "Подпись latest.json не прошла проверку"}

            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                data = {"ok": False, "error": "bad_response", "message": "Некорректный ответ сервера"}

            if status >= 500 and attempt < retries - 1:
                last_err = f"http {status}"
                await asyncio.sleep(1.0 + attempt)
                continue
            if not isinstance(data, dict):
                return {"ok": False, "error": "bad_response", "message": "Некорректный ответ сервера"}
            if "ok" not in data and method == "GET":
                data["ok"] = status == 200
            return data
        except Exception as e:  # сеть/таймаут
            last_err = type(e).__name__
            if attempt < retries - 1:
                await asyncio.sleep(1.0 + attempt)

    return {"ok": False, "error": "network", "message": "Сервер недоступен, попробуйте позже", "detail": last_err}


# ------------------------------------------------------------------ бот-эндпоинты

async def generate(
    *,
    order_id: str,
    user_id: int,
    username: str | None,
    first_name: str | None,
    plan: str,
    days: int,
    stars: int,
    charge: str | None = None,
    source: str | None = None,
    note: str | None = None,
) -> dict:
    payload: dict[str, Any] = {
        "order_id": order_id,
        "telegram_user_id": user_id,
        "telegram_username": username,
        "telegram_first_name": first_name,
        "plan": plan,
        "duration_days": days,
        "stars_amount": stars,
        "payment_charge_id": charge,
    }
    if source:
        payload["source"] = source
    if note:
        payload["note"] = note
    return await _request("POST", "/api/v1/generate", payload)


async def reset_hwid(key: str) -> dict:
    return await _request("POST", "/api/v1/reset_hwid", {"key": key})


async def revoke(key: str) -> dict:
    return await _request("POST", "/api/v1/revoke", {"key": key})


async def unban(key: str) -> dict:
    return await _request("POST", "/api/v1/unban", {"key": key})


async def refund(payment_charge_id: str) -> dict:
    return await _request("POST", "/api/v1/refund", {"payment_charge_id": payment_charge_id})


async def lookup(
    *,
    telegram_user_id: int | None = None,
    key: str | None = None,
    payment_charge_id: str | None = None,
) -> dict:
    payload: dict[str, Any] = {}
    if telegram_user_id is not None:
        payload["telegram_user_id"] = telegram_user_id
    if key:
        payload["key"] = key
    if payment_charge_id:
        payload["payment_charge_id"] = payment_charge_id
    return await _request("POST", "/api/v1/lookup", payload)


async def stats() -> dict:
    return await _request("POST", "/api/v1/stats", {})


async def sales(limit: int = 10) -> dict:
    return await _request("POST", "/api/v1/sales", {"limit": limit})


async def latest() -> dict | None:
    """Манифест обновлений (подписан Worker-ом). None — если недоступен/невалиден."""
    data = await _request("GET", "/api/v1/latest.json")
    if not data or data.get("error") or not isinstance(data.get("version"), str):
        return None
    return data
