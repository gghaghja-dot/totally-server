#!/usr/bin/env node
// tools/gen-ed25519.mjs — генерация боевой пары Ed25519 для Worker.
//
// Запуск:  cd Server/worker && node tools/gen-ed25519.mjs   (Node 18+)
//
// Что делать с выводом:
//   ED25519_PRIVATE_KEY -> wrangler secret put ED25519_PRIVATE_KEY   (секрет Worker, НЕ коммитить)
//   PUBLIC_KEY_HEX      -> [vars] PUBLIC_KEY_HEX в wrangler.toml (для отладки)
//                          и Launcher/src/config.hpp kPublicKeyHex (пересборка лаунчера!)
//
// Скрипт сам проверяет, что подпись seed-ом сходится с публичным ключом.

import { generateKeyPairSync, sign, verify } from "node:crypto";

const { publicKey, privateKey } = generateKeyPairSync("ed25519");
const pubJwk = publicKey.export({ format: "jwk" });
const privJwk = privateKey.export({ format: "jwk" });

const b64uToHex = (s) => Buffer.from(s, "base64url").toString("hex");
const seedHex = b64uToHex(privJwk.d);
const pubHex = b64uToHex(pubJwk.x);

// самопроверка: подпись seed-ом проверяется публичным ключом
const msg = Buffer.from("totally-selfcheck");
const sig = sign(null, msg, privateKey);
if (!verify(null, msg, publicKey, sig)) {
    console.error("selfcheck failed: подпись не проверяется публичным ключом");
    process.exit(1);
}

console.log("ED25519_PRIVATE_KEY (hex seed, 32 байта):");
console.log(seedHex);
console.log("");
console.log("PUBLIC_KEY_HEX (hex, 32 байта):");
console.log(pubHex);
console.log("");
console.log("Дальше:");
console.log("  cd Server/worker");
console.log("  npx wrangler secret put ED25519_PRIVATE_KEY   # вставить seed");
console.log("  # PUBLIC_KEY_HEX -> [vars] в wrangler.toml и kPublicKeyHex в Launcher/src/config.hpp");
console.log("  npx wrangler deploy");
