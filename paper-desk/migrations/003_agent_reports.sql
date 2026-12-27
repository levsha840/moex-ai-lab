CREATE TABLE IF NOT EXISTS agent_reports (
  id serial PRIMARY KEY,
  created_at timestamptz NOT NULL DEFAULT now(),
  payload text NOT NULL
);
