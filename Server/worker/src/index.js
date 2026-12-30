// src/index.js — Cloudflare Worker «totally-api»: проверка ключей, выдача ключей ботом,
// подписанный latest.json (файлы лежат в Cloudflare Pages, см. PAGES_BASE_URL) и прокси файлов.
//
// Все ответы /api/v1/*, /health и ошибки подписываются Ed25519 (X-Signature, X-Signature-Alg).
// Контракт: handoff/03-server-requirements.md. R2 не используется.

import * as db from "./db.js";
import { signBytes } from "./sign.js";

const KEY_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
const KEY_CHARS = 16;
const LAUNCHER_VERSION_DEFAULT = "1.0.0";

const enc = new TextEncoder();
const dec = new TextDecoder();

const JSON_HEADERS = {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
};

// ------------------------------------------------------------------ утилиты

function isoFromUnix(sec) {
    if (sec === null || sec === undefined) return null;
    return new Date(Number(sec) * 1000).toISOString().replace(/\.\d{3}Z$/, "Z");
}

function nowSec() {
    return Math.floor(Date.now() / 1000);
}

function normalizeKey(raw) {
    const s = String(raw || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
    if (s.length !== KEY_CHARS) return null;
    for (const ch of s)
        if (!KEY_ALPHABET.includes(ch)) return null;
    return s.slice(0, 4) + "-" + s.slice(4, 8) + "-" + s.slice(8, 12) + "-" + s.slice(12, 16);
}

function maskKey(key) {
    return key.slice(0, 4) + "-••••-••••-" + key.slice(-4);
}

function randomHex(bytes) {
    const b = new Uint8Array(bytes);
    crypto.getRandomValues(b);
    let out = "";
    for (let i = 0; i < b.length; i++) out += b[i].toString(16).padStart(2, "0");
    return out;
}

// nonce из запроса (защита от повтора ответа): 8..64 hex-символа, иначе считаем, что его нет.
function validNonce(v) {
    const s = typeof v === "string" ? v : "";
    return /^[0-9a-fA-F]{8,64}$/.test(s) ? s : "";
}

function randomKey() {
    // rejection sampling: 36 * 7 = 252, байты >= 252 отбрасываем
    const chars = [];
    const buf = new Uint8Array(32);
    while (chars.length < KEY_CHARS) {
        crypto.getRandomValues(buf);
        for (let i = 0; i < buf.length && chars.length < KEY_CHARS; i++) {
            if (buf[i] < 252) chars.push(KEY_ALPHABET[buf[i] % KEY_ALPHABET.length]);
        }
    }
    const s = chars.join("");
    return s.slice(0, 4) + "-" + s.slice(4, 8) + "-" + s.slice(8, 12) + "-" + s.slice(12, 16);
}

function pagesBase(env) {
    return String(env.PAGES_BASE_URL || "https://totally-files.pages.dev").replace(/\/+$/, "");
}

async function readJson(request) {
    try {
        const text = await request.text();
        if (!text || text.length > 64 * 1024) return null;
        const obj = JSON.parse(text);
        return obj && typeof obj === "object" && !Array.isArray(obj) ? obj : null;
    } catch {
        return null;
    }
}

function clientIp(request) {
    return request.headers.get("CF-Connecting-IP") || request.headers.get("X-Forwarded-For") || "";
}

// Сравнение строк за постоянное время (по длине большего из значений).
function safeEqual(a, b) {
    const ea = enc.encode(String(a ?? ""));
    const eb = enc.encode(String(b ?? ""));
    const n = Math.max(ea.length, eb.length);
    let diff = ea.length ^ eb.length;
    for (let i = 0; i < n; i++) diff |= (ea[i] || 0) ^ (eb[i] || 0);
    return diff === 0;
}

// Отпечаток секрета для логов (длина + первые 8 hex SHA-256). Сам секрет не печатается.
async function secretFingerprint(s) {
    const d = await crypto.subtle.digest("SHA-256", enc.encode(String(s ?? "")));
    return [...new Uint8Array(d).slice(0, 4)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function botAuthorized(request, env) {
    // trim: секрет, заданный через `echo … | wrangler secret put`, может прийти с переводом строки/пробелом
    const got = (request.headers.get("X-Bot-Secret") || "").trim();
    const want = String(env.BOT_SECRET || "").trim();
    if (!want) {
        console.warn("bot auth: BOT_SECRET не задан в Worker — выполните wrangler secret put BOT_SECRET");
        return false;
    }
    if (safeEqual(got, want)) return true;
    // Видно в `wrangler tail`: сравните отпечаток с логом бота (BOT_SECRET: len=…, sha256[:8]=…)
    console.warn(
        `bot auth failed: got len=${got.length} sha256[:8]=${got ? await secretFingerprint(got) : "-"} ` +
        `| want len=${want.length} sha256[:8]=${await secretFingerprint(want)}`,
    );
    return false;
}

// ------------------------------------------------------------------ подписанные ответы

async function send(env, status, obj, extraHeaders = {}) {
    const bytes = enc.encode(JSON.stringify(obj));
    return await sendRaw(env, status, bytes, { ...JSON_HEADERS, ...extraHeaders });
}

async function sendRaw(env, status, bytes, headers) {
    const h = new Headers(headers || JSON_HEADERS);
    h.set("X-Signature-Alg", "ed25519");
    try {
        h.set("X-Signature", await signBytes(env.ED25519_PRIVATE_KEY, bytes));
    } catch (e) {
        console.error("sign failed:", (e && e.message) || e);
        // без подписи клиент всё равно отклонит ответ — отдаём 500, чтобы не маскировать проблему
        if (status < 500) {
            const body = enc.encode(JSON.stringify({ ok: false, error: "internal", message: "Внутренняя ошибка" }));
            return new Response(body, { status: 500, headers: JSON_HEADERS });
        }
    }
    return new Response(bytes, { status, headers: h });
}

function err(env, status, error, message, extra = {}) {
    return send(env, status, { ok: false, error, message, ...extra });
}

// ------------------------------------------------------------------ latest.json (Cloudflare Pages)

async function fetchPagesJson(env, name) {
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), 4000);
    try {
        // cache-buster по минутам: Pages/CDN отдаёт свежий latest.json не позже чем через минуту
        const url = `${pagesBase(env)}/${name}?ts=${Math.floor(Date.now() / 60000)}`;
        const r = await fetch(url, { signal: ctl.signal, headers: { "Cache-Control": "no-cache" } });
        if (!r.ok) return null;
        const text = await r.text();
        const obj = JSON.parse(text);
        return obj && typeof obj === "object" ? obj : null;
    } catch {
        return null;
    } finally {
        clearTimeout(t);
    }
}

async function handleLatest(env) {
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), 8000);
    try {
        const url = `${pagesBase(env)}/latest.json?ts=${Math.floor(Date.now() / 60000)}`;
        const r = await fetch(url, { signal: ctl.signal, headers: { "Cache-Control": "no-cache" } });
        if (!r.ok) return err(env, 503, "maintenance", "Сервис временно недоступен");
        const bytes = new Uint8Array(await r.arrayBuffer());
        // Pages на 404 может отдать HTML — проверяем, что это действительно JSON-манифест
        try {
            const parsed = JSON.parse(dec.decode(bytes));
            if (!parsed || typeof parsed !== "object" || typeof parsed.version !== "string")
                return err(env, 503, "maintenance", "Сервис временно недоступен");
        } catch {
            return err(env, 503, "maintenance", "Сервис временно недоступен");
        }
        return await sendRaw(env, 200, bytes, {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "public, max-age=60",
        });
    } catch {
        return err(env, 503, "maintenance", "Сервис временно недоступен");
    } finally {
        clearTimeout(t);
    }
}

// ------------------------------------------------------------------ /files/<path> (прокси Pages)

function isSafeFilePath(path) {
    if (!path || path.length > 512) return false;
    if (path.startsWith("/") || path.includes("\\") || path.includes("\0")) return false;
    if (/[\x00-\x1f\x7f]/.test(path)) return false;
    const parts = path.split("/");
    for (const p of parts) {
        if (!p || p === "." || p === "..") return false;
        if (!/^[A-Za-z0-9._-]+$/.test(p)) return false;
    }
    return true;
}

function isVersionedPath(path) {
    return /^v\d+\.\d+\.\d+\//.test(path) || path.startsWith("launcher/");
}

function guessContentType(path) {
    const p = path.toLowerCase();
    if (p.endsWith(".zip")) return "application/zip";
    if (p.endsWith(".json")) return "application/json; charset=utf-8";
    if (p.endsWith(".dll") || p.endsWith(".exe")) return "application/octet-stream";
    return "application/octet-stream";
}

async function handleFile(request, env, url) {
    const raw = url.pathname.slice("/files/".length);
    let path;
    try {
        path = decodeURIComponent(raw);
    } catch {
        return err(env, 400, "bad_request", "Некорректный путь");
    }
    if (!isSafeFilePath(path))
        return err(env, 400, "bad_request", "Некорректный путь");

    const target = `${pagesBase(env)}/files/${path.split("/").map(encodeURIComponent).join("/")}`;
    let r;
    try {
        r = await fetch(target);
    } catch {
        return err(env, 502, "upstream", "Файл временно недоступен");
    }
    if (r.status === 404) return err(env, 404, "not_found", "file not found");
    if (!r.ok) return err(env, 502, "upstream", "Файл временно недоступен");

    const headers = new Headers();
    headers.set("Content-Type", r.headers.get("Content-Type") || guessContentType(path));
    const len = r.headers.get("Content-Length");
    if (len) headers.set("Content-Length", len);
    const etag = r.headers.get("ETag");
    if (etag) headers.set("ETag", etag);
    headers.set("Cache-Control", isVersionedPath(path) ? "public, max-age=31536000, immutable" : "public, max-age=60");
    headers.set("X-Content-Type-Options", "nosniff");
    return new Response(r.body, { status: 200, headers });
}

// ------------------------------------------------------------------ POST /api/v1/verify

async function handleVerify(request, env) {
    const body = await readJson(request);
    if (!body) return err(env, 400, "bad_request", "Некорректный запрос");

    const ip = clientIp(request);
    const version = String(body.version || "");
    const stage = String(body.stage || "");
    const hwid = String(body.hwid || "").toLowerCase();
    const key = normalizeKey(body.key);
    const nonce = validNonce(body.nonce);
    const now = nowSec();

    const fail = async (status, error, message, reason, extra = {}, eventName = "key_verify_fail") => {
        await db.addEvent(env, { license_key: key, hwid: hwid || null, event: eventName, reason: reason || error, ip, version, stage, timestamp: now });
        return err(env, status, error, message, nonce ? { ...extra, nonce } : extra);
    };

    if (!key) return await fail(401, "invalid_key", "Ключ не найден", "invalid_key");
    if (!/^[0-9a-f]{64}$/.test(hwid)) return err(env, 400, "bad_hwid", "Некорректный HWID");

    const lic = await db.getLicense(env, key);
    if (!lic) return await fail(401, "invalid_key", "Ключ не найден", "invalid_key");
    if (lic.status === "banned") return await fail(403, "banned", "Лицензия заблокирована", "banned");
    if (lic.status === "maintenance") return await fail(503, "maintenance", "Сервер на техническом обслуживании", "maintenance");
    if (lic.status === "expired" || (lic.expires_at !== null && lic.expires_at !== undefined && Number(lic.expires_at) <= now)) {
        return await fail(403, "expired", "Срок действия ключа истёк", "expired", { expires_at: isoFromUnix(lic.expires_at) });
    }

    // привязка HWID: атомарный условный UPDATE + повторное чтение при changes=0 (защита от гонки)
    let activatedAt = lic.activated_at;
    let bound = false;
    if (lic.hwid === null || lic.hwid === undefined) {
        if (await db.bindHwid(env, key, hwid, now)) {
            activatedAt = now;
            bound = true;
            await db.addEvent(env, { license_key: key, hwid, event: "key_activated", ip, version, stage, timestamp: now });
        } else {
            const again = await db.getLicense(env, key);
            if (!again) return await fail(401, "invalid_key", "Ключ не найден", "invalid_key");
            if (again.hwid !== hwid)
                return await fail(403, "hwid_mismatch", "Ключ привязан к другому компьютеру", "hwid_mismatch", {}, "key_hwid_mismatch");
            activatedAt = again.activated_at;
        }
    } else if (lic.hwid !== hwid) {
        return await fail(403, "hwid_mismatch", "Ключ привязан к другому компьютеру", "hwid_mismatch", {}, "key_hwid_mismatch");
    }

    await db.addEvent(env, { license_key: key, hwid, event: "key_verify_ok", ip, version, stage, timestamp: now });

    // актуальная версия чита/лаунчера и dll_sha256 — из latest.json в Pages (если Pages недоступен — пусто)
    const latest = await fetchPagesJson(env, "latest.json");
    const updateAvailable = latest && typeof latest.version === "string" ? latest.version : "";
    let dllSha = "";
    if (latest && typeof latest.dll_sha256 === "string" && /^[0-9a-f]{64}$/.test(latest.dll_sha256))
        dllSha = latest.dll_sha256;
    else if (typeof env.DLL_SHA256 === "string" && /^[0-9a-f]{64}$/.test(env.DLL_SHA256))
        dllSha = env.DLL_SHA256;

    return await send(env, 200, {
        ok: true,
        token: randomHex(16),
        plan: lic.plan,
        expires_at: isoFromUnix(lic.expires_at),
        activated_at: isoFromUnix(activatedAt !== null && activatedAt !== undefined ? activatedAt : now),
        key_masked: maskKey(key),
        hwid,
        server_time: isoFromUnix(now),
        launcher_version: env.LAUNCHER_VERSION || LAUNCHER_VERSION_DEFAULT,
        update_available: updateAvailable,
        dll_sha256: dllSha,
        ...(nonce ? { nonce } : {}),
    });
}

// ------------------------------------------------------------------ POST /api/v1/heartbeat
// Периодическая проверка лицензии из DLL чита во время игры (~каждые 3 минуты).
// Ответ подписан Ed25519; nonce из запроса возвращается в теле ответа (защита от повтора).
// События в D1 не пишем, чтобы не тратить квоту на частые опросы.
async function handleHeartbeat(request, env) {
    const body = await readJson(request);
    if (!body) return err(env, 400, "bad_request", "Некорректный запрос");

    const nonce = validNonce(body.nonce);
    const key = normalizeKey(body.key);
    const hwid = String(body.hwid || "").toLowerCase();
    const now = nowSec();
    const withNonce = (extra = {}) => (nonce ? { ...extra, nonce } : extra);

    if (!key) return err(env, 401, "invalid_key", "Ключ не найден", withNonce());
    if (!/^[0-9a-f]{64}$/.test(hwid)) return err(env, 400, "bad_hwid", "Некорректный HWID", withNonce());

    const lic = await db.getLicense(env, key);
    if (!lic) return err(env, 401, "invalid_key", "Ключ не найден", withNonce());
    if (lic.status === "banned") return err(env, 403, "banned", "Лицензия заблокирована", withNonce());
    if (lic.status === "maintenance") return err(env, 503, "maintenance", "Сервер на техническом обслуживании", withNonce());
    if (lic.status === "expired" || (lic.expires_at !== null && lic.expires_at !== undefined && Number(lic.expires_at) <= now)) {
        return err(env, 403, "expired", "Срок действия ключа истёк",
            withNonce({ expires_at: isoFromUnix(lic.expires_at) }));
    }
    if (lic.hwid !== hwid)
        return err(env, 403, "hwid_mismatch", "Ключ привязан к другому компьютеру", withNonce());

    return await send(env, 200, {
        ok: true,
        server_time: isoFromUnix(now),
        expires_at: isoFromUnix(lic.expires_at),
        ...(nonce ? { nonce } : {}),
    });
}

// ------------------------------------------------------------------ POST /api/v1/generate (бот)

async function handleGenerate(request, env) {
    if (!(await botAuthorized(request, env)))
        return err(env, 401, "unauthorized", "Неверный X-Bot-Secret");

    const body = await readJson(request);
    if (!body) return err(env, 400, "bad_request", "Некорректный запрос");

    const orderId = String(body.order_id || "").trim();
    const plan = String(body.plan || "").trim();
    const days = Number(body.duration_days);
    const tgId = body.telegram_user_id;
    const stars = Number(body.stars_amount ?? 0);
    const charge = body.payment_charge_id ? String(body.payment_charge_id) : null;
    const manual = body.source === "manual";
    const source = manual ? "manual" : orderId;

    if (!orderId || !plan || !Number.isInteger(days) || days <= 0)
        return err(env, 400, "bad_request", "Нужны order_id, plan и duration_days > 0");
    if (tgId === undefined || tgId === null || !Number.isFinite(Number(tgId)))
        return err(env, 400, "bad_request", "Нужен telegram_user_id");
    if (orderId.length > 128 || plan.length > 64)
        return err(env, 400, "bad_request", "Слишком длинные поля");

    if (charge) {
        const dup = await db.getOrderByCharge(env, charge);
        if (dup)
            return err(env, 409, "duplicate_charge", "Платёж уже обработан", { order_id: dup.order_id });
    }
    const existing = await db.getOrder(env, orderId);
    if (existing)
        return err(env, 409, "duplicate_order", "Заказ уже обработан", { order_id: existing.order_id });

    const now = nowSec();

    // Повторная покупка / выдача при активном ключе: не создаём второй ключ, а продлеваем
    // существующий — срок прибавляется к текущему (30 + 30 = 60 дней).
    let key = null;
    let expires = null;
    let extended = false;
    const active = await db.findActiveLicenseByUser(env, Number(tgId), now);
    if (active) {
        key = active.key;
        extended = true;
        if (active.expires_at === null || active.expires_at === undefined) {
            expires = null;   // бессрочный ключ не меняем
        } else {
            if (!(await db.extendLicense(env, key, now, days * 86400, plan)))
                return err(env, 500, "internal", "Не удалось продлить ключ");
            const upd = await db.getLicense(env, key);
            expires = upd && upd.expires_at !== null && upd.expires_at !== undefined
                ? Number(upd.expires_at)
                : Number(active.expires_at) + days * 86400;
        }
    } else {
        expires = now + days * 86400;
        for (let i = 0; i < 5 && !key; i++) {
            const cand = randomKey();
            if (await db.insertLicense(env, { key: cand, plan, status: "active", expires_at: expires, created_at: now, note: body.note || null, source }))
                key = cand;
        }
        if (!key) return err(env, 500, "internal", "Не удалось сгенерировать ключ");
    }

    await db.insertOrder(env, {
        order_id: orderId,
        telegram_user_id: Number(tgId),
        telegram_username: body.telegram_username || null,
        telegram_first_name: body.telegram_first_name || null,
        stars_amount: Number.isFinite(stars) ? stars : 0,
        plan,
        duration_days: days,
        purchased_at: now,
        expires_at: expires === null ? now : expires,
        license_key: key,
        payment_charge_id: charge,
        status: "paid",
        created_at: now,
    });
    await db.addEvent(env, {
        license_key: key,
        telegram_user_id: Number(tgId),
        event: extended ? "key_extended" : "key_generated",
        reason: source,
        timestamp: now,
    });

    return await send(env, 200, {
        ok: true,
        key,
        expires_at: expires === null ? null : isoFromUnix(expires),
        order_id: orderId,
        extended,
    });
}

// ------------------------------------------------------------------ POST /api/v1/reset_hwid | revoke | unban

async function handleResetHwid(request, env) {
    if (!(await botAuthorized(request, env))) return err(env, 401, "unauthorized", "Неверный X-Bot-Secret");
    const body = await readJson(request);
    if (!body) return err(env, 400, "bad_request", "Некорректный запрос");
    const key = normalizeKey(body.key);
    if (!key) return err(env, 404, "invalid_key", "Ключ не найден");
    if (!(await db.resetHwid(env, key))) return err(env, 404, "invalid_key", "Ключ не найден");
    await db.addEvent(env, { license_key: key, event: "key_hwid_reset", reason: body.reason || null });
    return await send(env, 200, { ok: true, key, hwid: null });
}

async function handleSetBanned(request, env, banned) {
    if (!(await botAuthorized(request, env))) return err(env, 401, "unauthorized", "Неверный X-Bot-Secret");
    const body = await readJson(request);
    if (!body) return err(env, 400, "bad_request", "Некорректный запрос");
    const key = normalizeKey(body.key);
    if (!key) return err(env, 404, "invalid_key", "Ключ не найден");
    const status = banned ? "banned" : "active";
    if (!(await db.setStatus(env, key, status))) return err(env, 404, "invalid_key", "Ключ не найден");
    await db.addEvent(env, { license_key: key, event: banned ? "key_revoked" : "key_unbanned", reason: body.reason || null });
    return await send(env, 200, { ok: true, key, status });
}

// ------------------------------------------------------------------ POST /api/v1/refund (бот, refunded_payment)

async function handleRefund(request, env) {
    if (!(await botAuthorized(request, env))) return err(env, 401, "unauthorized", "Неверный X-Bot-Secret");
    const body = await readJson(request);
    if (!body) return err(env, 400, "bad_request", "Некорректный запрос");
    const charge = String(body.payment_charge_id || "").trim();
    if (!charge) return err(env, 400, "bad_request", "Нужен payment_charge_id");
    const order = await db.getOrderByCharge(env, charge);
    if (!order) return err(env, 404, "not_found", "Платёж не найден");
    await db.markOrderRefunded(env, charge);

    // Если на ключе остались другие оплаченные заказы (повторные покупки суммируются) —
    // не баним ключ целиком, а вычитаем дни возвращённого заказа из срока.
    const allOrders = await db.ordersByKey(env, order.license_key, 100);
    const remaining = allOrders.filter((o) => o.status === "paid");
    let status = "banned";
    if (remaining.length > 0) {
        const lic = await db.getLicense(env, order.license_key);
        if (lic && lic.expires_at !== null && lic.expires_at !== undefined) {
            const now = nowSec();
            const newExp = Math.max(now, Number(lic.expires_at) - Number(order.duration_days || 0) * 86400);
            await db.setExpires(env, order.license_key, newExp);
        }
        status = "active";
    } else {
        await db.setStatus(env, order.license_key, "banned");
    }
    await db.addEvent(env, { license_key: order.license_key, telegram_user_id: order.telegram_user_id, event: "key_refunded", reason: charge });
    return await send(env, 200, { ok: true, order_id: order.order_id, key: order.license_key, status });
}

// ------------------------------------------------------------------ POST /api/v1/lookup (бот: статус, /userinfo)

function licenseView(lic) {
    if (!lic) return null;
    const now = nowSec();
    let eff = lic.status;
    if (eff === "active" && lic.expires_at !== null && lic.expires_at !== undefined && Number(lic.expires_at) <= now) eff = "expired";
    return {
        key: lic.key,
        key_masked: maskKey(lic.key),
        plan: lic.plan,
        status: lic.status,
        effective_status: eff,
        expires_at: isoFromUnix(lic.expires_at),
        activated_at: isoFromUnix(lic.activated_at),
        created_at: isoFromUnix(lic.created_at),
        hwid: lic.hwid || null,
        source: lic.source || null,
        note: lic.note || null,
    };
}

function orderView(o) {
    return {
        order_id: o.order_id,
        telegram_user_id: o.telegram_user_id,
        plan: o.plan,
        duration_days: o.duration_days,
        stars_amount: o.stars_amount,
        purchased_at: isoFromUnix(o.purchased_at),
        expires_at: isoFromUnix(o.expires_at),
        status: o.status,
        payment_charge_id: o.payment_charge_id || null,
        license_key: o.license_key,
    };
}

async function handleLookup(request, env) {
    if (!(await botAuthorized(request, env))) return err(env, 401, "unauthorized", "Неверный X-Bot-Secret");
    const body = await readJson(request);
    if (!body) return err(env, 400, "bad_request", "Некорректный запрос");

    let lic = null;
    let orders = [];

    if (body.payment_charge_id) {
        const o = await db.getOrderByCharge(env, String(body.payment_charge_id));
        if (o) {
            orders = [o];
            lic = await db.getLicense(env, o.license_key);
        }
    } else if (body.key) {
        const key = normalizeKey(body.key);
        if (!key) return err(env, 404, "invalid_key", "Ключ не найден");
        lic = await db.getLicense(env, key);
        if (!lic) return err(env, 404, "invalid_key", "Ключ не найден");
        orders = await db.ordersByKey(env, key, 20);
    } else if (body.telegram_user_id !== undefined && body.telegram_user_id !== null) {
        const uid = Number(body.telegram_user_id);
        if (!Number.isFinite(uid)) return err(env, 400, "bad_request", "Некорректный telegram_user_id");
        orders = await db.ordersByUser(env, uid, 20);
        if (orders.length) lic = await db.getLicense(env, orders[0].license_key);
    } else {
        return err(env, 400, "bad_request", "Нужен key, telegram_user_id или payment_charge_id");
    }

    return await send(env, 200, { ok: true, license: licenseView(lic), orders: orders.map(orderView) });
}

// ------------------------------------------------------------------ POST /api/v1/stats | /api/v1/sales (бот)

async function handleStats(request, env) {
    if (!(await botAuthorized(request, env))) return err(env, 401, "unauthorized", "Неверный X-Bot-Secret");
    const s = await db.stats(env);
    return await send(env, 200, { ok: true, ...s });
}

async function handleSales(request, env) {
    if (!(await botAuthorized(request, env))) return err(env, 401, "unauthorized", "Неверный X-Bot-Secret");
    const body = (await readJson(request)) || {};
    let limit = Number(body.limit ?? 10);
    if (!Number.isFinite(limit)) limit = 10;
    limit = Math.max(1, Math.min(50, Math.trunc(limit)));
    const rows = await db.recentOrders(env, limit);
    return await send(env, 200, { ok: true, orders: rows.map(orderView) });
}

// ------------------------------------------------------------------ роутер

export default {
    async fetch(request, env) {
        const url = new URL(request.url);
        const path = url.pathname.length > 1 ? url.pathname.replace(/\/+$/, "") : "/";
        const method = request.method.toUpperCase();

        try {
            if (method === "OPTIONS") return new Response(null, { status: 204 });

            if (path === "/health" && method === "GET") {
                return await send(env, 200, {
                    ok: true,
                    service: "totally-api",
                    version: env.LAUNCHER_VERSION || LAUNCHER_VERSION_DEFAULT,
                    time: isoFromUnix(nowSec()),
                });
            }
            if (path === "/api/v1/pubkey" && method === "GET") {
                return await send(env, 200, { ok: true, public_key_hex: env.PUBLIC_KEY_HEX || "", alg: "ed25519" });
            }
            if (path === "/api/v1/verify" && method === "POST") return await handleVerify(request, env);
            if (path === "/api/v1/heartbeat" && method === "POST") return await handleHeartbeat(request, env);
            if (path === "/api/v1/generate" && method === "POST") return await handleGenerate(request, env);
            if (path === "/api/v1/reset_hwid" && method === "POST") return await handleResetHwid(request, env);
            if (path === "/api/v1/revoke" && method === "POST") return await handleSetBanned(request, env, true);
            if (path === "/api/v1/unban" && method === "POST") return await handleSetBanned(request, env, false);
            if (path === "/api/v1/refund" && method === "POST") return await handleRefund(request, env);
            if (path === "/api/v1/lookup" && method === "POST") return await handleLookup(request, env);
            if (path === "/api/v1/stats" && method === "POST") return await handleStats(request, env);
            if (path === "/api/v1/sales" && method === "POST") return await handleSales(request, env);
            if (path === "/api/v1/latest.json" && method === "GET") return await handleLatest(env);
            if (path.startsWith("/files/") && method === "GET") return await handleFile(request, env, url);

            return await err(env, 404, "not_found", "Не найдено");
        } catch (e) {
            console.error("worker error:", (e && e.stack) || e);
            try {
                return await err(env, 500, "internal", "Внутренняя ошибка");
            } catch {
                return new Response(JSON.stringify({ ok: false, error: "internal", message: "Внутренняя ошибка" }), {
                    status: 500,
                    headers: JSON_HEADERS,
                });
            }
        }
    },
};
