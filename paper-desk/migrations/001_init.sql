CREATE TABLE IF NOT EXISTS account (
  id integer PRIMARY KEY,
  start_equity double precision NOT NULL,
  cash double precision NOT NULL,
  peak_equity double precision NOT NULL,
  started_on date NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS settled_days (
  day date PRIMARY KEY,
  equity double precision NOT NULL,
  pnl double precision NOT NULL
);

CREATE TABLE IF NOT EXISTS positions (
  secid text PRIMARY KEY,
  side integer NOT NULL,
  lots integer NOT NULL,
  entry double precision NOT NULL,
  entry_day date NOT NULL,
  go double precision NOT NULL,
  mult double precision NOT NULL,
  opened_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS fills (
  id serial PRIMARY KEY,
  day date NOT NULL,
  secid text NOT NULL,
  action text NOT NULL,
  side integer NOT NULL,
  lots integer NOT NULL,
  price double precision NOT NULL,
  fee double precision NOT NULL,
  pnl double precision NOT NULL,
  reason text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS decisions (
  id serial PRIMARY KEY,
  day date NOT NULL,
  secid text NOT NULL,
  side integer NOT NULL,
  lots integer NOT NULL,
  reason text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS equity_marks (
  id serial PRIMARY KEY,
  equity double precision NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
