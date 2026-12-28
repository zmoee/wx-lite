"""Project bindings: which sessions a scoped feed URL may expose."""
from __future__ import annotations

import json
import os
import secrets
import threading
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from wx_lite.config import Config
from wx_lite.private_files import write_json_atomic

_lock = threading.Lock()


def _load(cfg: Config) -> List[dict]:
    p = cfg.bindings_file
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = raw.get("bindings") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    out = []
    for b in items:
        if (
            isinstance(b, dict)
            and isinstance(b.get("id"), str)
            and isinstance(b.get("token"), str)
            and isinstance(b.get("name"), str)
            and isinstance(b.get("sessions"), list)
        ):
            clean = [str(s) for s in b["sessions"] if s]
            if not clean:
                continue
            out.append(
                {
                    "id": b["id"],
                    "name": b["name"],
                    "token": b["token"],
                    # One subscription link binds exactly one conversation.
                    "sessions": [clean[0]],
                    "created_at": str(b.get("created_at") or ""),
                }
            )
    return out


def _save(cfg: Config, bindings: List[dict]) -> None:
    cfg.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_json_atomic(cfg.bindings_file, {"schema": "wx-lite.bindings.v1", "bindings": bindings})
    os.chmod(cfg.bindings_file, 0o600)


def list_bindings(cfg: Config) -> List[dict]:
    with _lock:
        return _load(cfg)


def get_binding(cfg: Config, binding_id: str) -> Optional[dict]:
    for b in list_bindings(cfg):
        if b["id"] == binding_id:
            return b
    return None


def find_by_token(cfg: Config, token: str) -> Optional[dict]:
    for b in list_bindings(cfg):
        if secrets.compare_digest(b["token"], token):
            return b
    return None


def create_binding(cfg: Config, name: str, sessions: List[str]) -> dict:
    name = name.strip()
    if not name:
        raise ValueError("项目名称不能为空")
    if len(name) > 60:
        raise ValueError("项目名称太长（最多 60 字符）")
    clean_sessions: List[str] = []
    for s in sessions:
        s = str(s).strip()
        if s and s not in clean_sessions:
            clean_sessions.append(s)
    if not clean_sessions:
        raise ValueError("请选择一个会话")
    if len(clean_sessions) != 1:
        raise ValueError("一个订阅链接只能绑定一个会话")
    with _lock:
        bindings = _load(cfg)
        # One project = one binding (one session): same name updates its session, token is kept.
        existing = next((b for b in bindings if b["name"] == name), None)
        if existing is not None:
            existing["sessions"] = clean_sessions
            _save(cfg, bindings)
            return existing
        binding = {
            "id": secrets.token_hex(6),
            "name": name,
            "token": secrets.token_urlsafe(24),
            "sessions": clean_sessions,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        bindings.append(binding)
        _save(cfg, bindings)
        return binding


def delete_binding(cfg: Config, binding_id: str) -> bool:
    with _lock:
        bindings = _load(cfg)
        remaining = [b for b in bindings if b["id"] != binding_id]
        if len(remaining) == len(bindings):
            return False
        _save(cfg, remaining)
        return True


def rotate_token(cfg: Config, binding_id: str) -> Optional[dict]:
    with _lock:
        bindings = _load(cfg)
        for b in bindings:
            if b["id"] == binding_id:
                b["token"] = secrets.token_urlsafe(24)
                _save(cfg, bindings)
                return b
    return None
