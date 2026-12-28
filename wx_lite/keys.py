"""SQLCipher key loading, verification, and live extraction from WeChat."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional

from wx_lite.config import Config
from wx_lite.crypto.decrypt import PAGE_SZ, verify_page1_hmac
from wx_lite.crypto.linux_scan import extract_linux_keys
from wx_lite.private_files import write_json_atomic

_CHATVAULT_KEYS_FILE = Path("~/.config/chatvault-mcp/keys.json").expanduser()


def discover_core_dbs(db_dir: Path) -> List[str]:
    """Relative paths of the databases wx-lite needs (session, contact, message shards)."""
    rels: List[str] = []
    for rel in ("session/session.db", "contact/contact.db", "head_image/head_image.db"):
        if (db_dir / rel).is_file():
            rels.append(rel)
    msg_dir = db_dir / "message"
    if msg_dir.is_dir():
        for p in sorted(msg_dir.glob("message_*.db")):
            if p.is_file() and re.fullmatch(r"message_\d+\.db", p.name):
                rels.append(p.relative_to(db_dir).as_posix())
    return rels


def load_keys(keys_file: Path) -> Dict[str, dict]:
    if not keys_file.is_file():
        return {}
    try:
        raw = json.loads(keys_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(v, dict) and isinstance(v.get("enc_key"), str)}


def _key_valid(db_path: Path, key_hex: str) -> bool:
    try:
        with open(db_path, "rb") as fh:
            page1 = fh.read(PAGE_SZ)
        if len(page1) != PAGE_SZ:
            return False
        return verify_page1_hmac(page1, bytes.fromhex(key_hex))
    except (OSError, ValueError):
        return False


def import_chatvault_keys(cfg: Config) -> int:
    """Seed wx-lite's keys.json from an existing chatvault-mcp keys.json (same format)."""
    if not _CHATVAULT_KEYS_FILE.is_file():
        return 0
    try:
        raw = json.loads(_CHATVAULT_KEYS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(raw, dict):
        return 0
    merged = dict(raw)
    cfg.keys_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_json_atomic(cfg.keys_file, merged)
    os.chmod(cfg.keys_file, 0o600)
    return len(load_keys(cfg.keys_file))


def ensure_keys(cfg: Config, *, force_extract: bool = False, timeout: int = 90) -> Dict[str, str]:
    """Ensure every core database has a valid key, extracting from process memory if needed.

    Returns {rel_path: key_hex}.
    """
    db_dir = cfg.db_dir
    if not db_dir.is_dir():
        raise SystemExit(f"db_storage 目录不存在: {db_dir}")

    needed = discover_core_dbs(db_dir)
    if not needed:
        raise SystemExit(f"在 {db_dir} 里找不到 session/contact/message 数据库")

    if not cfg.keys_file.exists():
        import_chatvault_keys(cfg)

    raw = {}
    if cfg.keys_file.is_file():
        try:
            raw = json.loads(cfg.keys_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
    if not isinstance(raw, dict):
        raw = {}

    valid: Dict[str, str] = {}
    missing: List[str] = []
    key_updates: Dict[str, dict] = {}
    for rel in needed:
        if force_extract:
            missing.append(rel)
            continue
        entry = raw.get(rel) if isinstance(raw.get(rel), dict) else {}
        key_hex = entry.get("enc_key") if isinstance(entry, dict) else None
        if isinstance(key_hex, str) and _key_valid(db_dir / rel, key_hex):
            valid[rel] = key_hex
        else:
            missing.append(rel)

    if missing:
        extracted = extract_linux_keys(db_dir=db_dir, timeout_seconds=timeout)
        for rel, key_hex in extracted.items():
            if rel in missing:
                valid[rel] = key_hex
                key_updates[rel] = {"enc_key": key_hex}
        if key_updates:
            raw.update(key_updates)
            cfg.keys_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            write_json_atomic(cfg.keys_file, raw)
            os.chmod(cfg.keys_file, 0o600)
        still_missing = [rel for rel in needed if rel not in valid]
        if still_missing:
            raise SystemExit(
                "以下数据库的密钥取不到或校验失败（微信没在运行？密钥变了？）: "
                + ", ".join(still_missing)
            )

    return valid
