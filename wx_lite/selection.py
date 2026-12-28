"""Persistent management-page state: sessions the user has added to the workspace."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import List

from wx_lite.config import Config
from wx_lite.private_files import write_json_atomic

_lock = threading.Lock()


def _file(cfg: Config) -> Path:
    return cfg.data_dir / "selection.json"


def load_added(cfg: Config) -> List[str]:
    p = _file(cfg)
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    sessions = raw.get("sessions") if isinstance(raw, dict) else None
    if not isinstance(sessions, list):
        return []
    out: List[str] = []
    for s in sessions:
        if isinstance(s, str) and s and s not in out:
            out.append(s)
    return out


def _save(cfg: Config, sessions: List[str]) -> None:
    cfg.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_json_atomic(_file(cfg), {"schema": "wx-lite.selection.v1", "sessions": sessions})


def add_sessions(cfg: Config, sessions: List[str], available: List[str]) -> List[str]:
    avail = set(available)
    with _lock:
        current = load_added(cfg)
        for s in sessions:
            s = str(s).strip()
            if s in avail and s not in current:
                current.append(s)
        _save(cfg, current)
        return current


def remove_session(cfg: Config, session: str) -> List[str]:
    with _lock:
        current = [s for s in load_added(cfg) if s != session]
        _save(cfg, current)
        return current
