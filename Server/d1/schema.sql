-- D1 schema для проекта Totally (база license-db).
-- Применение: wrangler d1 execute license-db --remote --file=d1/schema.sql
-- Идемпотентно (IF NOT EXISTS) — можно запускать повторно.

CREATE TABLE IF NOT EXISTS licenses (
  key TEXT PRIMARY KEY,                  -- XXXX-XXXX-XXXX-XXXX, upper
  plan TEXT NOT NULL DEFAULT 'RegionRP Standard',
  status TEXT NOT NULL DEFAULT 'active', -- active / banned / expired / maintenance
  expires_at INTEGER,                    -- Unix UTC, NULL = бессрочный
  hwid TEXT,                             -- 64 hex, NULL = не активирован
  created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')),
  activated_at INTEGER,
  note TEXT,
  source TEXT                            -- order_id или 'manual'
);
CREATE INDEX IF NOT EXISTS idx_licenses_hwid ON licenses(hwid);
CREATE INDEX IF NOT EXISTS idx_licenses_status ON licenses(status);

CREATE TABLE IF NOT EXISTS orders (
  order_id TEXT PRIMARY KEY,
  telegram_user_id INTEGER NOT NULL,
  telegram_username TEXT,
  telegram_first_name TEXT,
  stars_amount INTEGER NOT NULL,
  plan TEXT NOT NULL,
  duration_days INTEGER NOT NULL,
  purchased_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  license_key TEXT NOT NULL,
  payment_charge_id TEXT,
  status TEXT NOT NULL DEFAULT 'paid',   -- paid / refunded / chargeback
  created_at INTEGER NOT NULL DEFAULT (strftime('%s','now'))
);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(telegram_user_id);
CREATE INDEX IF NOT EXISTS idx_orders_date ON orders(purchased_at);
CREATE INDEX IF NOT EXISTS idx_orders_key ON orders(license_key);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  license_key TEXT,
  telegram_user_id INTEGER,
  hwid TEXT,
  event TEXT NOT NULL,                   -- key_generated / key_activated / key_verify_ok / key_verify_fail /
                                         -- key_hwid_mismatch / key_refunded / key_revoked / key_unbanned /
                                         -- key_hwid_reset
  reason TEXT,
  ip TEXT,
  version TEXT,
  stage TEXT,
  timestamp INTEGER NOT NULL DEFAULT (strftime('%s','now'))
);
CREATE INDEX IF NOT EXISTS idx_events_key ON events(license_key);
CREATE INDEX IF NOT EXISTS idx_events_time ON events(timestamp);
