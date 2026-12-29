#!/usr/bin/env bash
set -u
while true; do
  curl -fsS -m 120 http://127.0.0.1:4318/api/tick >/tmp/btc_desk_tick.log 2>&1 || true
  sleep 60
done
