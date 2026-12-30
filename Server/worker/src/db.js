// src/db.js — запросы к D1 (таблицы licenses, orders, events — см. ../d1/schema.sql)

function changesOf(res) {
    if (!res || !res.meta) return 0;
    if (typeof res.meta.changes === "number") return res.meta.changes;
    if (typeof res.meta.rows_written === "number") return res.meta.rows_written;
    return 0;
}

// ------------------------------------------------------------------ licenses
export async function getLicense(env, key) {
    return await env.DB
        .prepare("SELECT key, plan, status, expires_at, hwid, created_at, activated_at, note, source FROM licenses WHERE key = ?")
        .bind(key)
        .first();
}

export async function insertLicense(env, lic) {
    try {
        await env.DB
            .prepare("INSERT INTO licenses (key, plan, status, expires_at, hwid, created_at, activated_at, note, source) VALUES (?, ?, ?, ?, NULL, ?, NULL, ?, ?)")
            .bind(lic.key, lic.plan, lic.status || "active", lic.expires_at, lic.created_at, lic.note || null, lic.source || null)
            .run();
        return true;
    } catch (e) {
        // UNIQUE constraint failed: licenses.key — коллизия ключа (retry) или иная ошибка
        const msg = String((e && e.message) || e);
        if (/UNIQUE|constraint/i.test(msg)) return false;
        throw e;
    }
}

// Атомарная привязка HWID: changes=1 — привязали; 0 — уже занят/не активен (перечитать строку).
export async function bindHwid(env, key, hwid, now) {
    const res = await env.DB
        .prepare("UPDATE licenses SET hwid = ?, activated_at = ? WHERE key = ? AND hwid IS NULL AND status = 'active' AND (expires_at IS NULL OR expires_at > ?)")
        .bind(hwid, now, key, now)
        .run();
    return changesOf(res) > 0;
}

export async function resetHwid(env, key) {
    const res = await env.DB
        .prepare("UPDATE licenses SET hwid = NULL, activated_at = NULL WHERE key = ?")
        .bind(key)
        .run();
    return changesOf(res) > 0;
}

export async function setStatus(env, key, status) {
    const res = await env.DB
        .prepare("UPDATE licenses SET status = ? WHERE key = ?")
        .bind(status, key)
        .run();
    return changesOf(res) > 0;
}

// Активная лицензия пользователя (по последнему оплаченному заказу) — для продления при повторной покупке.
export async function findActiveLicenseByUser(env, userId, now) {
    return await env.DB
        .prepare(`SELECT l.key, l.plan, l.status, l.expires_at, l.hwid, l.created_at, l.activated_at, l.note, l.source
                  FROM licenses l JOIN orders o ON o.license_key = l.key
                  WHERE o.telegram_user_id = ? AND o.status = 'paid' AND l.status = 'active'
                    AND (l.expires_at IS NULL OR l.expires_at > ?)
                  ORDER BY o.purchased_at DESC, o.created_at DESC LIMIT 1`)
        .bind(userId, now)
        .first();
}

// Продление: expires_at = max(текущий срок, now) + addSec (атомарно, в одном UPDATE).
export async function extendLicense(env, key, now, addSec, plan) {
    const res = await env.DB
        .prepare("UPDATE licenses SET expires_at = MAX(COALESCE(expires_at, ?), ?) + ?, plan = ? WHERE key = ? AND status = 'active'")
        .bind(now, now, addSec, plan, key)
        .run();
    return changesOf(res) > 0;
}

export async function setExpires(env, key, expiresAt) {
    const res = await env.DB
        .prepare("UPDATE licenses SET expires_at = ? WHERE key = ?")
        .bind(expiresAt, key)
        .run();
    return changesOf(res) > 0;
}

// ------------------------------------------------------------------ orders
const ORDER_COLS = "order_id, telegram_user_id, telegram_username, telegram_first_name, stars_amount, plan, duration_days, purchased_at, expires_at, license_key, payment_charge_id, status";

export async function getOrderByCharge(env, chargeId) {
    return await env.DB
        .prepare(`SELECT ${ORDER_COLS} FROM orders WHERE payment_charge_id = ?`)
        .bind(chargeId)
        .first();
}

export async function getOrder(env, orderId) {
    return await env.DB
        .prepare("SELECT order_id, license_key, telegram_user_id, status FROM orders WHERE order_id = ?")
        .bind(orderId)
        .first();
}

export async function insertOrder(env, o) {
    await env.DB
        .prepare("INSERT INTO orders (order_id, telegram_user_id, telegram_username, telegram_first_name, stars_amount, plan, duration_days, purchased_at, expires_at, license_key, payment_charge_id, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")
        .bind(o.order_id, o.telegram_user_id, o.telegram_username || null, o.telegram_first_name || null,
              o.stars_amount, o.plan, o.duration_days, o.purchased_at, o.expires_at, o.license_key,
              o.payment_charge_id || null, o.status || "paid", o.created_at)
        .run();
}

export async function ordersByUser(env, userId, limit = 20) {
    const r = await env.DB
        .prepare("SELECT order_id, telegram_user_id, telegram_username, telegram_first_name, stars_amount, plan, duration_days, purchased_at, expires_at, license_key, payment_charge_id, status FROM orders WHERE telegram_user_id = ? ORDER BY purchased_at DESC LIMIT ?")
        .bind(userId, limit)
        .all();
    return (r && r.results) || [];
}

export async function ordersByKey(env, key, limit = 20) {
    const r = await env.DB
        .prepare("SELECT order_id, telegram_user_id, telegram_username, telegram_first_name, stars_amount, plan, duration_days, purchased_at, expires_at, license_key, payment_charge_id, status FROM orders WHERE license_key = ? ORDER BY purchased_at DESC LIMIT ?")
        .bind(key, limit)
        .all();
    return (r && r.results) || [];
}

export async function recentOrders(env, limit = 10) {
    const r = await env.DB
        .prepare("SELECT order_id, telegram_user_id, telegram_username, telegram_first_name, stars_amount, plan, duration_days, purchased_at, expires_at, license_key, payment_charge_id, status FROM orders ORDER BY purchased_at DESC LIMIT ?")
        .bind(limit)
        .all();
    return (r && r.results) || [];
}

export async function markOrderRefunded(env, chargeId) {
    const res = await env.DB
        .prepare("UPDATE orders SET status = 'refunded' WHERE payment_charge_id = ?")
        .bind(chargeId)
        .run();
    return changesOf(res) > 0;
}

// ------------------------------------------------------------------ events
export async function addEvent(env, ev) {
    try {
        await env.DB
            .prepare("INSERT INTO events (license_key, telegram_user_id, hwid, event, reason, ip, version, stage, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)")
            .bind(ev.license_key || null, ev.telegram_user_id || null, ev.hwid || null, ev.event,
                  ev.reason || null, ev.ip || null, ev.version || null, ev.stage || null,
                  ev.timestamp || Math.floor(Date.now() / 1000))
            .run();
    } catch (e) {
        // журнал не должен ломать основной ответ
        console.error("db.addEvent failed:", (e && e.message) || e);
    }
}

// ------------------------------------------------------------------ статистика (бот, X-Bot-Secret)
export async function stats(env) {
    const now = Math.floor(Date.now() / 1000);
    const dayStart = now - (now % 86400);
    const one = async (sql, ...args) => {
        const row = await env.DB.prepare(sql).bind(...args).first();
        return row ? Number(Object.values(row)[0] || 0) : 0;
    };
    return {
        keys_total: await one("SELECT COUNT(*) AS n FROM licenses"),
        keys_active: await one("SELECT COUNT(*) AS n FROM licenses WHERE status = 'active' AND (expires_at IS NULL OR expires_at > ?)", now),
        keys_banned: await one("SELECT COUNT(*) AS n FROM licenses WHERE status = 'banned'"),
        keys_activated: await one("SELECT COUNT(*) AS n FROM licenses WHERE hwid IS NOT NULL"),
        sales_total: await one("SELECT COUNT(*) AS n FROM orders WHERE status = 'paid' AND stars_amount > 0"),
        stars_total: await one("SELECT COALESCE(SUM(stars_amount), 0) AS n FROM orders WHERE status = 'paid' AND stars_amount > 0"),
        sales_today: await one("SELECT COUNT(*) AS n FROM orders WHERE status = 'paid' AND stars_amount > 0 AND purchased_at >= ?", dayStart),
        stars_today: await one("SELECT COALESCE(SUM(stars_amount), 0) AS n FROM orders WHERE status = 'paid' AND stars_amount > 0 AND purchased_at >= ?", dayStart),
        refunds: await one("SELECT COUNT(*) AS n FROM orders WHERE status = 'refunded'"),
    };
}
