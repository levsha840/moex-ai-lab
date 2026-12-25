"""JSON trader state. A plan refresh must not rewrite the loop heartbeat."""
from __future__ import annotations

import json
from pathlib import Path
from threading import Lock
from typing import Any, Callable


def load_state(path: Path, lock: Lock, empty: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    with lock:
        return _load_unlocked(path, empty)


def save_state(path: Path, lock: Lock, state: dict[str, Any]) -> None:
    with lock:
        _save_unlocked(path, state)


def update_state(
    path: Path,
    lock: Lock,
    empty: Callable[[], dict[str, Any]],
    mutator: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    """Load, change, and save under one lock so a concurrent reader cannot roll the file back."""
    with lock:
        state = _load_unlocked(path, empty)
        mutator(state)
        _save_unlocked(path, state)
        return state


def _load_unlocked(path: Path, empty: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    if not path.exists():
        return empty()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty()
    if not isinstance(data, dict):
        return empty()
    base = empty()
    base.update(data)
    return base


def _save_unlocked(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
