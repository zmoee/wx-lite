"""Avatar cache: local head_image.db blobs + on-demand CDN fetch via contact URLs."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
import urllib.request
from pathlib import Path
from typing import Dict, Optional, Tuple

from wx_lite.archive import load_meta
from wx_lite.config import Config
from wx_lite.private_files import private_output, write_json_atomic

_lock = threading.Lock()
_FAIL_TTL = 600.0
_failed: Dict[str, float] = {}
_MAGIC_MIME = (
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"GIF8", "image/gif", "gif"),
    (b"RIFF", "image/webp", "webp"),
)
_MAX_AVATAR_BYTES = 3 * 1024 * 1024


def sniff_mime(data: bytes) -> Optional[Tuple[str, str]]:
    for magic, mime, ext in _MAGIC_MIME:
        if data.startswith(magic):
            return mime, ext
    return None


def read_head_images(db_path: Path) -> Dict[str, bytes]:
    """Read plain avatar blobs from a decrypted head_image.db."""
    out: Dict[str, bytes] = {}
    if not db_path.is_file():
        return out
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='head_image'"
        ).fetchone()
        if not has_table:
            return out
        for row in conn.execute("SELECT username, image_buffer FROM head_image"):
            username, blob = row
            if not username or not blob:
                continue
            data = bytes(blob)
            if sniff_mime(data) is None:
                continue
            out[str(username)] = data
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return out


def _dir(cfg: Config) -> Path:
    return cfg.data_dir / "avatars"


def _index_path(cfg: Config) -> Path:
    return _dir(cfg) / "index.json"


def _load_index(cfg: Config) -> dict:
    p = _index_path(cfg)
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_index(cfg: Config, index: dict) -> None:
    write_json_atomic(_index_path(cfg), index)


def save_avatars(cfg: Config, blobs: Dict[str, bytes]) -> int:
    """Persist avatar blobs from head_image.db into the private avatar cache."""
    if not blobs:
        return 0
    cfg.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    _dir(cfg).mkdir(parents=True, exist_ok=True, mode=0o700)
    with _lock:
        index = _load_index(cfg)
        saved = 0
        for username, data in blobs.items():
            info = sniff_mime(data)
            if info is None:
                continue
            mime, ext = info
            digest = hashlib.sha256(data).hexdigest()
            existing = index.get(username)
            if isinstance(existing, dict) and existing.get("sha256") == digest:
                continue
            fname = hashlib.sha1(username.encode("utf-8")).hexdigest() + "." + ext
            with private_output(_dir(cfg) / fname, "wb") as fh:
                fh.write(data)
            index[username] = {"file": fname, "sha256": digest, "mime": mime, "source": "cache", "updated_at": time.time()}
            saved += 1
        if saved:
            _save_index(cfg, index)
        return saved


def _download(url: str) -> Optional[bytes]:
    if not url.startswith(("http://", "https://")):
        return None
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) wx-lite/0.1"},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = resp.read(_MAX_AVATAR_BYTES + 1)
        if len(data) > _MAX_AVATAR_BYTES:
            return None
        if sniff_mime(data) is None:
            return None
        return data
    except Exception:
        return None


def get_avatar(cfg: Config, username: str) -> Optional[Tuple[bytes, str]]:
    """Return (bytes, mime) for a wxid / chatroom username; falls back to CDN download."""
    username = username.strip()
    if not username or "/" in username or ".." in username:
        return None
    index = _load_index(cfg)
    entry = index.get(username)
    if isinstance(entry, dict) and entry.get("file"):
        p = _dir(cfg) / str(entry["file"])
        if p.is_file():
            try:
                return p.read_bytes(), str(entry.get("mime") or "image/jpeg")
            except OSError:
                pass
    # Avoid hammering CDN after failures.
    now = time.time()
    if _failed.get(username, 0) > now - _FAIL_TTL:
        return None
    meta = load_meta(cfg.resolved_archive_dir)
    contacts = meta.get("contacts") if isinstance(meta, dict) else None
    contact = contacts.get(username) if isinstance(contacts, dict) else None
    url = contact.get("avatar_url") if isinstance(contact, dict) else None
    if not url:
        _failed[username] = now
        return None
    data = _download(str(url))
    if data is None:
        _failed[username] = now
        return None
    info = sniff_mime(data)
    if info is None:
        _failed[username] = now
        return None
    mime, ext = info
    _failed.pop(username, None)
    cfg.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    _dir(cfg).mkdir(parents=True, exist_ok=True, mode=0o700)
    with _lock:
        index = _load_index(cfg)
        fname = hashlib.sha1(username.encode("utf-8")).hexdigest() + "." + ext
        try:
            with private_output(_dir(cfg) / fname, "wb") as fh:
                fh.write(data)
            index[username] = {
                "file": fname,
                "sha256": hashlib.sha256(data).hexdigest(),
                "mime": mime,
                "source": "cdn",
                "updated_at": now,
            }
            _save_index(cfg, index)
        except OSError:
            pass
    return data, mime
