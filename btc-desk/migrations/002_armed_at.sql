alter table account add column if not exists armed_at timestamptz not null default now();
