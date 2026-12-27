CREATE TABLE IF NOT EXISTS market_cache (
  key text PRIMARY KEY,
  payload text NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);
