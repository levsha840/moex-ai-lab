#!/usr/bin/env bash
set -u
while true; do
  curl -fsS -m 120 http://127.0.0.1:4317/api/tick >/tmp/paper_desk_tick.log 2>&1 || true
  sleep 60
done
