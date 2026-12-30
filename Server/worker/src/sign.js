// src/sign.js — Ed25519-подпись ответов Worker.
//
// Основной путь: WebCrypto (crypto.subtle, алгоритм "Ed25519"), приватный ключ — 32-байтовый
// seed (hex, 64 символа) из секрета ED25519_PRIVATE_KEY, заворачивается в PKCS#8 DER.
// Запасной путь: @noble/ed25519 — если WebCrypto в вашем регионе/рантайме не умеет Ed25519
// (тогда: cd worker && npm i @noble/ed25519 и передеплой).
//
// Подписываются ровно те байты, которые уходят в тело ответа (см. index.js).

const PKCS8_PREFIX = "302e020100300506032b657004220420"; // SEQUENCE { version 0, OID 1.3.101.112, OCTET STRING(seed) }

export function bytesToHex(bytes) {
    let out = "";
    for (let i = 0; i < bytes.length; i++)
        out += bytes[i].toString(16).padStart(2, "0");
    return out;
}

export function hexToBytes(hex) {
    const h = String(hex || "").trim().toLowerCase();
    if (h.length === 0 || h.length % 2 !== 0 || /[^0-9a-f]/.test(h))
        throw new Error("некорректный hex");
    const out = new Uint8Array(h.length / 2);
    for (let i = 0; i < out.length; i++)
        out[i] = parseInt(h.substr(i * 2, 2), 16);
    return out;
}

let cache = null; // { seedHex, kind: "webcrypto" | "noble", key }

async function loadKey(seedHex) {
    if (cache && cache.seedHex === seedHex)
        return cache;
    const seed = hexToBytes(seedHex);
    if (seed.length !== 32)
        throw new Error("ED25519_PRIVATE_KEY: нужен 32-байтовый seed (64 hex-символа)");
    let webErr = null;
    try {
        const der = hexToBytes(PKCS8_PREFIX + seedHex);
        const key = await crypto.subtle.importKey("pkcs8", der, { name: "Ed25519" }, false, ["sign"]);
        cache = { seedHex, kind: "webcrypto", key };
        return cache;
    } catch (e) {
        webErr = e;
    }
    try {
        const noble = await import("@noble/ed25519");
        cache = { seedHex, kind: "noble", key: noble };
        return cache;
    } catch (e2) {
        throw new Error("Ed25519 недоступен: WebCrypto: " + (webErr && webErr.message) + "; @noble/ed25519: " + (e2 && e2.message));
    }
}

// Возвращает hex-подпись (128 символов) над bytes.
export async function signBytes(seedHex, bytes) {
    if (!seedHex)
        throw new Error("ED25519_PRIVATE_KEY не задан");
    const k = await loadKey(seedHex);
    const data = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
    if (k.kind === "webcrypto") {
        const sig = await crypto.subtle.sign({ name: "Ed25519" }, k.key, data);
        return bytesToHex(new Uint8Array(sig));
    }
    const sig = await k.key.signAsync(data, hexToBytes(seedHex));
    return bytesToHex(sig);
}
