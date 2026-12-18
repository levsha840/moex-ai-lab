#!/usr/bin/env python3
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.moex_client import MoexClient
from app.indicator import build_terminal_layers, pivot_futoi_snapshots

c = MoexClient()
print("creds", c.has_credentials)
day = "2026-08-06"
rows = c.futoi("Si", from_date=day, till_date=day)
print("futoi", len(rows))
secid = c.front_contract("Si")
bars = c.aggregate_to_5m(c.candles(secid, day, day, 1))
layers = build_terminal_layers(pivot_futoi_snapshots(rows), bars)
print("layers", {k: len(v) for k, v in layers.items() if isinstance(v, list)})
