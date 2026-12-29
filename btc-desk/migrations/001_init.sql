create table if not exists account (
  id integer primary key,
  start_equity double precision not null,
  cash double precision not null,
  peak_equity double precision not null,
  started_on date not null,
  updated_at timestamptz not null default now()
);

create table if not exists positions (
  secid text primary key,
  side integer not null,
  lots integer not null,
  entry double precision not null,
  entry_day date not null,
  go double precision not null,
  mult double precision not null
);

create table if not exists fills (
  id serial primary key,
  day date not null,
  secid text not null,
  action text not null,
  side integer not null,
  lots integer not null,
  price double precision not null,
  fee double precision not null,
  pnl double precision not null,
  reason text not null,
  created_at timestamptz not null default now()
);

create table if not exists settled_days (
  day date primary key,
  equity double precision not null,
  pnl double precision not null
);

create table if not exists equity_marks (
  id serial primary key,
  equity double precision not null,
  created_at timestamptz not null default now()
);
