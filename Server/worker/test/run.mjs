// test/run.mjs — локальный прогон Worker без Cloudflare (Node 22+):
//   • D1 заменяется на встроенный node:sqlite (in-memory, схема из ../../d1/schema.sql)
//   • Pages заменяется заглушкой fetch (файлы из Map)
//   • подпись Ed25519 проверяется настоящим публичным ключом (node:crypto)
//
// Запуск:  cd Server/worker && node test/run.mjs
// Это dev-утилита, в деплой не попадает (wrangler собирает только src/).

import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { generateKeyPairSync, sign, verify } from "node:crypto";

import worker from "../src/index.js";

const HERE = dirname(fileURLToPath(import.meta.url));
const SCHEMA = readFileSync(join(HERE, "..", "..", "d1", "schema.sql"), "utf8");
const PAGES = "https://totally-files.pages.dev";
const BOT = { "X-Bot-Secret": "test-bot-secret" };

// ------------------------------------------------------------------ стенд

const db = new DatabaseSync(":memory:");
db.exec(SCHEMA);

function makeD1(database) {
    return {
        prepare(sql) {
            let args = [];
            const api = {
                bind(...a) { args = a; return api; },
                async first() { return database.prepare(sql).get(...args) ?? null; },
                async all() { return { results: database.prepare(sql).all(...args), success: true }; },
                async run() {
                    const info = database.prepare(sql).run(...args);
                    return { success: true, meta: { changes: Number(info.changes), last_row_id: Number(info.lastInsertRowid) } };
                },
            };
            return api;
        },
    };
}

const { publicKey, privateKey } = generateKeyPairSync("ed25519");
const seedHex = Buffer.from(privateKey.export({ format: "jwk" }).d, "base64url").toString("hex");
const pubHex = Buffer.from(publicKey.export({ format: "jwk" }).x, "base64url").toString("hex");

const env = {
    DB: makeD1(db),
    ED25519_PRIVATE_KEY: seedHex,
    BOT_SECRET: "test-bot-secret",
    PAGES_BASE_URL: PAGES,
    PUBLIC_KEY_HEX: pubHex,
    LAUNCHER_VERSION: "1.0.0",
    DLL_SHA256: "",
};

// Заглушка Cloudflare Pages: путь -> { body, type }
const pagesFiles = new Map();
let pagesDown = false;

const realFetch = globalThis.fetch;
globalThis.fetch = async (input, init) => {
    const url = new URL(typeof input === "string" ? input : input.url);
    if (url.origin !== PAGES) throw new Error("unexpected fetch: " + url.href);
    if (pagesDown) throw new Error("pages is down");
    const f = pagesFiles.get(url.pathname);
    if (!f) return new Response("<!DOCTYPE html><title>Not found</title>", { status: 404, headers: { "Content-Type": "text/html" } });
    return new Response(f.body, { status: 200, headers: { "Content-Type": f.type, "Content-Length": String(f.body.length), ETag: '"test-etag"' } });
};

const DLL_BYTES = Buffer.from("MZ-fake-dll-content-" + "x".repeat(200));
const dllSha = (await import("node:crypto")).createHash("sha256").update(DLL_BYTES).digest("hex");
const ZIP_BYTES = Buffer.from("PK-fake-zip");
const LATEST = {
    version: "1.1.0",
    published_at: "2026-12-30T10:00:00Z",
    url: PAGES + "/files/v1.1.0/region_cheat-1.1.0.zip",
    sha256: "a".repeat(64),
    size: ZIP_BYTES.length,
    dll_sha256: dllSha,
    notes: ["test note"],
    min_version: "1.0.0",
    launcher: { version: "1.0.0", url: PAGES + "/files/launcher/TotallyLauncher-1.0.0.zip", sha256: "b".repeat(64), size: 1234 },
};
pagesFiles.set("/latest.json", { body: Buffer.from(JSON.stringify(LATEST)), type: "application/json; charset=utf-8" });
pagesFiles.set("/files/v1.1.0/region_cheat-1.1.0.zip", { body: ZIP_BYTES, type: "application/zip" });
pagesFiles.set("/files/v1.1.0/region_cheat.dll", { body: DLL_BYTES, type: "application/octet-stream" });

// ------------------------------------------------------------------ помощники

let pass = 0, fail = 0;
function check(name, cond, detail = "") {
    if (cond) { pass++; console.log("  [PASS] " + name); }
    else { fail++; console.log("  [FAIL] " + name + (detail ? " — " + detail : "")); }
}

async function call(method, path, { body, headers } = {}) {
    const h = { ...(headers || {}) };
    let b;
    if (body !== undefined) {
        b = typeof body === "string" ? body : JSON.stringify(body);
        if (!h["Content-Type"]) h["Content-Type"] = "application/json";
    }
    const res = await worker.fetch(new Request("https://api.test" + path, { method, headers: h, body: b }), env);
    const buf = Buffer.from(await res.arrayBuffer());
    let json = null;
    try { json = JSON.parse(buf.toString("utf8")); } catch { /* бинарь/HTML */ }
    return { status: res.status, headers: res.headers, buf, json };
}

function sigOk(r) {
    const sig = r.headers.get("X-Signature");
    if (!sig || r.headers.get("X-Signature-Alg") !== "ed25519") return false;
    try { return verify(null, r.buf, publicKey, Buffer.from(sig, "hex")); } catch { return false; }
}

const HWID_A = "a".repeat(64);
const HWID_B = "b".repeat(64);

// ------------------------------------------------------------------ сценарии

console.log("1. health / pubkey / 404");
{
    const r = await call("GET", "/health");
    check("GET /health -> 200 ok + подпись", r.status === 200 && r.json && r.json.ok === true && sigOk(r));
    check("health: Cache-Control no-store", r.headers.get("Cache-Control") === "no-store");
    const p = await call("GET", "/api/v1/pubkey");
    check("GET /api/v1/pubkey -> PUBLIC_KEY_HEX", p.status === 200 && p.json.public_key_hex === pubHex && sigOk(p));
    const n = await call("GET", "/api/v1/nope");
    check("неизвестный путь -> 404 not_found + подпись", n.status === 404 && n.json.error === "not_found" && sigOk(n));
    const m = await call("GET", "/api/v1/verify");
    check("GET на POST-эндпоинт -> 404 + подпись", m.status === 404 && sigOk(m));
}

console.log("2. /api/v1/verify — ошибки запроса");
{
    const r1 = await call("POST", "/api/v1/verify", { body: "{bad json" });
    check("битый JSON -> 400 bad_request + подпись", r1.status === 400 && r1.json.error === "bad_request" && sigOk(r1));
    const r2 = await call("POST", "/api/v1/verify", { body: { key: "TOTL-DEMO-2026-0001", hwid: "zz", version: "1.0.0", stage: "stage-1" } });
    check("hwid не 64 hex -> 400 bad_hwid", r2.status === 400 && r2.json.error === "bad_hwid" && sigOk(r2));
    const r3 = await call("POST", "/api/v1/verify", { body: { key: "AAAA-BBBB-CCCC-DDDD", hwid: HWID_A, version: "1.0.0", stage: "stage-1" } });
    check("несуществующий ключ -> 401 invalid_key + подпись", r3.status === 401 && r3.json.error === "invalid_key" && sigOk(r3));
    const r4 = await call("POST", "/api/v1/verify", { body: { key: "short", hwid: HWID_A } });
    check("ключ неверного формата -> 401 invalid_key", r4.status === 401 && r4.json.error === "invalid_key");
    const r5 = await call("POST", "/api/v1/verify", { body: { key: "AAAA-BBBB-CCCC-DDDD", hwid: HWID_A, version: "1.0.0", stage: "stage-1", nonce: "0123456789abcdef" } });
    check("verify: nonce возвращается в подписанном теле (invalid_key)", r5.status === 401 && r5.json.error === "invalid_key" && r5.json.nonce === "0123456789abcdef" && sigOk(r5));
    const r6 = await call("POST", "/api/v1/verify", { body: { key: "AAAA-BBBB-CCCC-DDDD", hwid: HWID_A, nonce: "zz" } });
    check("verify: некорректный nonce не возвращается", r6.status === 401 && r6.json.nonce === undefined && sigOk(r6));

    const hb0 = await call("POST", "/api/v1/heartbeat", { body: "{bad json" });
    check("heartbeat: битый JSON -> 400 bad_request + подпись", hb0.status === 400 && hb0.json.error === "bad_request" && sigOk(hb0));
    const hb1 = await call("POST", "/api/v1/heartbeat", { body: { key: "AAAA-BBBB-CCCC-DDDD", hwid: HWID_A } });
    check("heartbeat: несуществующий ключ -> 401 invalid_key + подпись", hb1.status === 401 && hb1.json.error === "invalid_key" && sigOk(hb1));
    const hb2 = await call("POST", "/api/v1/heartbeat", { body: { key: "AAAA-BBBB-CCCC-DDDD", hwid: "zz" } });
    check("heartbeat: hwid не 64 hex -> 400 bad_hwid + подпись", hb2.status === 400 && hb2.json.error === "bad_hwid" && sigOk(hb2));
    const hbGet = await call("GET", "/api/v1/heartbeat");
    check("GET /api/v1/heartbeat -> 404 + подпись", hbGet.status === 404 && sigOk(hbGet));
}

console.log("3. бот-эндпоинты: авторизация и /generate");
let key1, key2;
{
    const noauth = await call("POST", "/api/v1/generate", { body: { order_id: "o1" } });
    check("generate без X-Bot-Secret -> 401 unauthorized + подпись", noauth.status === 401 && noauth.json.error === "unauthorized" && sigOk(noauth));
    const wrong = await call("POST", "/api/v1/generate", { headers: { "X-Bot-Secret": "wrong" }, body: { order_id: "o1" } });
    check("generate с неверным секретом -> 401", wrong.status === 401 && wrong.json.error === "unauthorized");
    {
        const saved = env.BOT_SECRET;
        env.BOT_SECRET = "test-bot-secret\n";
        const nl = await call("POST", "/api/v1/lookup", { headers: BOT, body: { telegram_user_id: 0 } });
        check("BOT_SECRET с хвостовым переводом строки в Worker всё равно принимается (trim)", nl.status === 200 && nl.json.ok === true, `status=${nl.status}`);
        env.BOT_SECRET = saved;
    }

    const bad = await call("POST", "/api/v1/generate", { headers: BOT, body: { order_id: "", plan: "RegionRP Standard", duration_days: 0, telegram_user_id: 1 } });
    check("generate: пустой order_id / days<=0 -> 400", bad.status === 400 && bad.json.error === "bad_request");

    const g1 = await call("POST", "/api/v1/generate", {
        headers: BOT,
        body: { order_id: "order-1", telegram_user_id: 555, telegram_username: "@u", telegram_first_name: "U", plan: "RegionRP Standard", duration_days: 30, stars_amount: 150, payment_charge_id: "charge-1" },
    });
    key1 = g1.json && g1.json.key;
    check("generate -> 200 {ok, key, expires_at, order_id} + подпись", g1.status === 200 && g1.json.ok === true && g1.json.order_id === "order-1" && sigOk(g1));
    check("ключ формата XXXX-XXXX-XXXX-XXXX (A-Z0-9)", /^[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}$/.test(key1 || ""), String(key1));

    const dup = await call("POST", "/api/v1/generate", {
        headers: BOT,
        body: { order_id: "order-2", telegram_user_id: 555, plan: "RegionRP Standard", duration_days: 30, stars_amount: 150, payment_charge_id: "charge-1" },
    });
    check("повтор payment_charge_id -> 409 duplicate_charge (+order_id)", dup.status === 409 && dup.json.error === "duplicate_charge" && dup.json.order_id === "order-1" && sigOk(dup));

    const dupOrder = await call("POST", "/api/v1/generate", {
        headers: BOT,
        body: { order_id: "order-1", telegram_user_id: 555, plan: "RegionRP Standard", duration_days: 30, stars_amount: 150 },
    });
    check("повтор order_id -> 409 duplicate_order", dupOrder.status === 409 && dupOrder.json.error === "duplicate_order");

    const g2 = await call("POST", "/api/v1/generate", {
        headers: BOT,
        body: { order_id: "manual-1", telegram_user_id: 777, plan: "RegionRP Pro", duration_days: 180, stars_amount: 0, source: "manual" },
    });
    key2 = g2.json && g2.json.key;
    check("generate (manual, без payment_charge_id) -> 200", g2.status === 200 && !!key2);
}

console.log("4. /api/v1/verify — привязка HWID, повтор, чужой HWID, гонка");
let activated1;
{
    const v1 = await call("POST", "/api/v1/verify", { body: { key: key1, hwid: HWID_A, version: "1.0.0", stage: "stage-1" } });
    activated1 = v1.json && v1.json.activated_at;
    const j = v1.json || {};
    check("новый ключ -> 200 + подпись", v1.status === 200 && j.ok === true && sigOk(v1));
    check("поля ответа (token/plan/expires_at/activated_at/key_masked/hwid/server_time/launcher_version)",
        /^[0-9a-f]{32}$/.test(j.token || "") && j.plan === "RegionRP Standard" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(j.expires_at || "") &&
        /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(j.activated_at || "") && j.key_masked === key1.slice(0, 4) + "-••••-••••-" + key1.slice(-4) &&
        j.hwid === HWID_A && j.launcher_version === "1.0.0");
    check("dll_sha256 и update_available из latest.json (Pages)", j.dll_sha256 === dllSha && j.update_available === "1.1.0");

    const v2 = await call("POST", "/api/v1/verify", { body: { key: key1, hwid: HWID_A, version: "1.0.0", stage: "stage-1" } });
    check("повтор с тем же HWID -> 200, activated_at не изменился", v2.status === 200 && v2.json.activated_at === activated1);

    const vnonce = await call("POST", "/api/v1/verify", { body: { key: key1, hwid: HWID_A, version: "1.0.0", stage: "stage-1", nonce: "a1b2c3d4e5f60718" } });
    check("verify: nonce возвращается в подписанном ответе", vnonce.status === 200 && vnonce.json.ok === true && vnonce.json.nonce === "a1b2c3d4e5f60718" && sigOk(vnonce));

    const v3 = await call("POST", "/api/v1/verify", { body: { key: key1, hwid: HWID_B, version: "1.0.0", stage: "stage-1" } });
    check("другой HWID -> 403 hwid_mismatch + подпись", v3.status === 403 && v3.json.error === "hwid_mismatch" && sigOk(v3));

    const noDash = key1.replace(/-/g, "").toLowerCase();
    const v4 = await call("POST", "/api/v1/verify", { body: { key: noDash, hwid: HWID_A, version: "1.0.0", stage: "stage-1" } });
    check("ключ без дефисов и в нижнем регистре -> 200", v4.status === 200 && v4.json.ok === true);

    // гонка: два одновременных verify ключа key2 с разными HWID
    const [ra, rb] = await Promise.all([
        call("POST", "/api/v1/verify", { body: { key: key2, hwid: HWID_A, version: "1.0.0", stage: "stage-1" } }),
        call("POST", "/api/v1/verify", { body: { key: key2, hwid: HWID_B, version: "1.0.0", stage: "stage-1" } }),
    ]);
    const codes = [ra.status, rb.status].sort();
    const winner = ra.status === 200 ? HWID_A : HWID_B;
    const row = db.prepare("SELECT hwid, activated_at FROM licenses WHERE key = ?").get(key2);
    check("гонка двух verify с разными HWID -> ровно один 200, второй 403 hwid_mismatch",
        codes[0] === 200 && codes[1] === 403 && [ra, rb].find((r) => r.status === 403).json.error === "hwid_mismatch",
        "codes=" + codes.join(","));
    check("в licenses.hwid — победитель, activated_at заполнен", row.hwid === winner && row.activated_at !== null);

    const hb = await call("POST", "/api/v1/heartbeat", { body: { key: key2, hwid: winner, version: "1.0.0", nonce: "0011223344556677" } });
    check("heartbeat: активный ключ -> 200 ok + nonce + подпись", hb.status === 200 && hb.json.ok === true && hb.json.nonce === "0011223344556677" && sigOk(hb));
    const hbNoNonce = await call("POST", "/api/v1/heartbeat", { body: { key: key2, hwid: winner } });
    check("heartbeat: без nonce -> 200 ok, nonce отсутствует", hbNoNonce.status === 200 && hbNoNonce.json.ok === true && hbNoNonce.json.nonce === undefined && sigOk(hbNoNonce));
    const hbBad = await call("POST", "/api/v1/heartbeat", { body: { key: key2, hwid: winner === HWID_A ? HWID_B : HWID_A } });
    check("heartbeat: чужой HWID -> 403 hwid_mismatch + подпись", hbBad.status === 403 && hbBad.json.error === "hwid_mismatch" && sigOk(hbBad));
}

console.log("5. revoke / unban / reset_hwid / expired");
{
    const rv = await call("POST", "/api/v1/revoke", { headers: BOT, body: { key: key1 } });
    check("revoke -> 200 status=banned + подпись", rv.status === 200 && rv.json.status === "banned" && sigOk(rv));
    const vb = await call("POST", "/api/v1/verify", { body: { key: key1, hwid: HWID_A } });
    check("verify забаненного -> 403 banned + подпись", vb.status === 403 && vb.json.error === "banned" && sigOk(vb));
    const hbBanned = await call("POST", "/api/v1/heartbeat", { body: { key: key1, hwid: HWID_A } });
    check("heartbeat забаненного -> 403 banned + подпись", hbBanned.status === 403 && hbBanned.json.error === "banned" && sigOk(hbBanned));

    const ub = await call("POST", "/api/v1/unban", { headers: BOT, body: { key: key1 } });
    check("unban -> 200 status=active", ub.status === 200 && ub.json.status === "active");
    const vu = await call("POST", "/api/v1/verify", { body: { key: key1, hwid: HWID_A } });
    check("verify после разбана -> 200", vu.status === 200 && vu.json.ok === true);
    const hbUnb = await call("POST", "/api/v1/heartbeat", { body: { key: key1, hwid: HWID_A } });
    check("heartbeat после разбана -> 200 ok + подпись", hbUnb.status === 200 && hbUnb.json.ok === true && sigOk(hbUnb));

    const rs = await call("POST", "/api/v1/reset_hwid", { headers: BOT, body: { key: key1 } });
    check("reset_hwid -> 200, hwid=null", rs.status === 200 && rs.json.hwid === null && sigOk(rs));
    const vn = await call("POST", "/api/v1/verify", { body: { key: key1, hwid: HWID_B } });
    check("после сброса ключ привязывается к новому HWID -> 200", vn.status === 200 && vn.json.hwid === HWID_B && vn.json.ok === true);

    const r404 = await call("POST", "/api/v1/revoke", { headers: BOT, body: { key: "AAAA-BBBB-CCCC-DDDD" } });
    check("revoke несуществующего -> 404 invalid_key", r404.status === 404 && r404.json.error === "invalid_key");

    // истёкший ключ
    db.prepare("UPDATE licenses SET expires_at = ? WHERE key = ?").run(Math.floor(Date.now() / 1000) - 60, key1);
    const ve = await call("POST", "/api/v1/verify", { body: { key: key1, hwid: HWID_B } });
    check("истёкший ключ -> 403 expired (+expires_at) + подпись", ve.status === 403 && ve.json.error === "expired" && typeof ve.json.expires_at === "string" && sigOk(ve));
    const hbExp = await call("POST", "/api/v1/heartbeat", { body: { key: key1, hwid: HWID_B } });
    check("heartbeat истёкшего -> 403 expired + подпись", hbExp.status === 403 && hbExp.json.error === "expired" && sigOk(hbExp));
}

console.log("6. /api/v1/latest.json (подпись на лету) и /files/ (прокси Pages)");
{
    const l = await call("GET", "/api/v1/latest.json");
    check("latest.json -> 200, тело = latest.json из Pages", l.status === 200 && l.json && l.json.version === "1.1.0" && l.json.dll_sha256 === dllSha);
    check("latest.json подписан и Cache-Control: public, max-age=60", sigOk(l) && l.headers.get("Cache-Control") === "public, max-age=60");
    check("latest.json: секция launcher с url", l.json.launcher && l.json.launcher.url === PAGES + "/files/launcher/TotallyLauncher-1.0.0.zip");

    const f = await call("GET", "/files/v1.1.0/region_cheat-1.1.0.zip");
    check("GET /files/v1.1.0/...zip -> 200, байты совпадают", f.status === 200 && f.buf.equals(ZIP_BYTES));
    check("файл версии: Cache-Control immutable + Content-Type zip", f.headers.get("Cache-Control") === "public, max-age=31536000, immutable" && f.headers.get("Content-Type") === "application/zip");

    const nf = await call("GET", "/files/v1.1.0/missing.zip");
    check("несуществующий файл -> 404 not_found + подпись", nf.status === 404 && nf.json.error === "not_found" && sigOk(nf));

    const t1 = await call("GET", "/files/%2e%2e/latest.json");
    check("path traversal /files/%2e%2e/latest.json -> 400/404 (не 200)", (t1.status === 400 || t1.status === 404) && sigOk(t1), "status=" + t1.status);
    const t2 = await call("GET", "/files/v1.1.0/..%2f..%2flatest.json");
    check("path traversal /files/v1.1.0/..%2f..%2flatest.json -> 400", t2.status === 400);
    const t3 = await call("GET", "/files/v1.1.0//x.zip");
    check("пустой сегмент пути -> 400", t3.status === 400);
    const t4 = await call("GET", "/files/v1.1.0/..%5c..%5clatest.json");
    check("обратный слэш в пути -> 400", t4.status === 400);
}

console.log("7. lookup / refund / stats / sales");
{
    const lk = await call("POST", "/api/v1/lookup", { headers: BOT, body: { telegram_user_id: 555 } });
    check("lookup по telegram_user_id -> license + orders", lk.status === 200 && lk.json.license && lk.json.license.key === key1 && lk.json.orders.length === 1 && lk.json.orders[0].order_id === "order-1" && sigOk(lk));
    check("lookup: effective_status = expired (ключ истёк выше)", lk.json.license.effective_status === "expired");

    const lc = await call("POST", "/api/v1/lookup", { headers: BOT, body: { payment_charge_id: "charge-1" } });
    check("lookup по payment_charge_id -> order + license", lc.status === 200 && lc.json.license.key === key1 && lc.json.orders[0].payment_charge_id === "charge-1");

    const lk2 = await call("POST", "/api/v1/lookup", { headers: BOT, body: { key: key2 } });
    check("lookup по ключу -> license", lk2.status === 200 && lk2.json.license.key === key2);

    const lno = await call("POST", "/api/v1/lookup", { body: { telegram_user_id: 1 } });
    check("lookup без секрета -> 401", lno.status === 401);

    const rf = await call("POST", "/api/v1/refund", { headers: BOT, body: { payment_charge_id: "charge-1" } });
    check("refund -> 200, ключ забанен", rf.status === 200 && rf.json.status === "banned" && rf.json.key === key1);
    const vrb = await call("POST", "/api/v1/verify", { body: { key: key1, hwid: HWID_B } });
    check("после возврата verify -> 403 banned", vrb.status === 403 && vrb.json.error === "banned");
    const ord = db.prepare("SELECT status FROM orders WHERE order_id = 'order-1'").get();
    check("orders.status = refunded", ord.status === "refunded");

    const st = await call("POST", "/api/v1/stats", { headers: BOT, body: {} });
    check("stats -> 200 с полями", st.status === 200 && st.json.ok && typeof st.json.keys_total === "number" && typeof st.json.stars_total === "number" && sigOk(st));
    check("stats: 2 ключа, продаж 1 (возврат не считается)", st.json.keys_total === 2 && st.json.sales_total === 0 && st.json.refunds === 1, JSON.stringify(st.json));

    const sl = await call("POST", "/api/v1/sales", { headers: BOT, body: { limit: 5 } });
    check("sales -> 200, список заказов", sl.status === 200 && Array.isArray(sl.json.orders) && sl.json.orders.length === 2);
    const slNo = await call("POST", "/api/v1/sales", { body: {} });
    check("sales без секрета -> 401", slNo.status === 401);
}

console.log("7b. повторная покупка продлевает существующий ключ");
{
    const b1 = await call("POST", "/api/v1/generate", {
        headers: BOT,
        body: { order_id: "ext-1", telegram_user_id: 888, plan: "RegionRP Standard", duration_days: 30, stars_amount: 150, payment_charge_id: "charge-ext-1" },
    });
    check("первая покупка: новый ключ, extended=false", b1.status === 200 && b1.json.ok === true && b1.json.extended === false, JSON.stringify(b1.json));
    const exp1 = Date.parse(b1.json.expires_at) / 1000;
    const b2 = await call("POST", "/api/v1/generate", {
        headers: BOT,
        body: { order_id: "ext-2", telegram_user_id: 888, plan: "RegionRP Standard", duration_days: 30, stars_amount: 150, payment_charge_id: "charge-ext-2" },
    });
    const exp2 = Date.parse(b2.json.expires_at) / 1000;
    check("вторая покупка: тот же ключ, extended=true", b2.status === 200 && b2.json.extended === true && b2.json.key === b1.json.key, JSON.stringify(b2.json));
    check("срок прибавлен (+30 дней к текущему), а не начат заново", Math.abs((exp2 - exp1) - 30 * 86400) <= 2, `delta=${exp2 - exp1}`);
    const lk = await call("POST", "/api/v1/lookup", { headers: BOT, body: { telegram_user_id: 888 } });
    check("lookup: тот же ключ, 2 заказа", lk.status === 200 && lk.json.license.key === b1.json.key && lk.json.orders.length === 2, `orders=${lk.json.orders && lk.json.orders.length}`);
    const licRow = db.prepare("SELECT COUNT(*) AS n FROM licenses WHERE key = ?").get(b1.json.key);
    const ordRow = db.prepare("SELECT COUNT(*) AS n FROM orders WHERE telegram_user_id = 888").get();
    check("ключ один, заказов два", licRow.n === 1 && ordRow.n === 2);
    const g3 = await call("POST", "/api/v1/generate", {
        headers: BOT,
        body: { order_id: "manual-ext", telegram_user_id: 888, plan: "RegionRP Pro", duration_days: 7, stars_amount: 0, source: "manual" },
    });
    const exp3 = Date.parse(g3.json.expires_at) / 1000;
    check("ручная выдача активному пользователю тоже продлевает (+7 дней)", g3.status === 200 && g3.json.extended === true && g3.json.key === b1.json.key && Math.abs((exp3 - exp2) - 7 * 86400) <= 2);

    const rf1 = await call("POST", "/api/v1/refund", { headers: BOT, body: { payment_charge_id: "charge-ext-1" } });
    const licAfter = db.prepare("SELECT status, expires_at FROM licenses WHERE key = ?").get(b1.json.key);
    check("возврат одного из заказов: ключ активен, срок уменьшен на 30 дней",
        rf1.status === 200 && rf1.json.status === "active" && licAfter.status === "active"
        && Math.abs((exp3 - Number(licAfter.expires_at)) - 30 * 86400) <= 2,
        `status=${licAfter.status} delta=${exp3 - Number(licAfter.expires_at)}`);
}

console.log("8. события в D1");
{
    const names = new Set(db.prepare("SELECT DISTINCT event FROM events").all().map((r) => r.event));
    for (const ev of ["key_generated", "key_activated", "key_verify_ok", "key_verify_fail", "key_hwid_mismatch", "key_revoked", "key_unbanned", "key_hwid_reset", "key_refunded"])
        check("events: " + ev, names.has(ev));
    const fail = db.prepare("SELECT reason, ip, version, stage FROM events WHERE event = 'key_verify_fail' LIMIT 1").get();
    check("key_verify_fail пишет reason/ip/version/stage", fail && fail.reason === "invalid_key" && fail.version === "1.0.0" && fail.stage === "stage-1");
}

console.log("9. Pages недоступен");
{
    pagesDown = true;
    const l = await call("GET", "/api/v1/latest.json");
    check("latest.json при недоступном Pages -> 503 maintenance + подпись", l.status === 503 && l.json.error === "maintenance" && sigOk(l));
    const g = await call("POST", "/api/v1/generate", { headers: BOT, body: { order_id: "order-9", telegram_user_id: 9, plan: "RegionRP Standard", duration_days: 30, stars_amount: 150 } });
    const v = await call("POST", "/api/v1/verify", { body: { key: g.json.key, hwid: "c".repeat(64), version: "1.0.0", stage: "stage-1" } });
    check("verify при недоступном Pages -> 200, dll_sha256 пустой, update_available пустой", v.status === 200 && v.json.dll_sha256 === "" && v.json.update_available === "" && sigOk(v));
    pagesDown = false;
}

console.log("10. подмена тела ломает подпись");
{
    const r = await call("GET", "/health");
    const tampered = Buffer.from(r.buf.toString("utf8").replace('"ok":true', '"ok":false'));
    const ok = (() => { try { return verify(null, tampered, publicKey, Buffer.from(r.headers.get("X-Signature"), "hex")); } catch { return false; } })();
    check("изменённое тело не проходит проверку подписи", ok === false);
}

globalThis.fetch = realFetch;
console.log("");
console.log(`WORKER TEST: ${fail === 0 ? "PASS" : "FAIL"} (${pass} pass, ${fail} fail)`);
process.exit(fail === 0 ? 0 : 1);
