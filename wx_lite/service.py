"""Sync service: extract/verify keys, decrypt snapshots, parse, archive."""
from __future__ import annotations

from pathlib import Path
from typing import Dict

from wx_lite.archive import merge_into_archive
from wx_lite.avatars import read_head_images, save_avatars
from wx_lite.config import Config
from wx_lite.images import ensure_image_keys
from wx_lite.keys import discover_core_dbs, ensure_keys
from wx_lite.parse import parse_snapshot
from wx_lite.snapshot import decrypted_workdir


def sync_once(cfg: Config, *, force_keys: bool = False) -> dict:
    """Run one full sync pass and return archive stats."""
    cfg.ensure_dirs()
    keys = ensure_keys(cfg, force_extract=force_keys)
    needed = discover_core_dbs(cfg.db_dir)
    with decrypted_workdir(cfg.db_dir, keys, needed) as work_dir:
        sessions_meta, messages, contacts_meta = parse_snapshot(work_dir, cfg)
        avatar_blobs = read_head_images(work_dir / "head_image" / "head_image.db")
    try:
        ensure_image_keys(cfg)
    except Exception:
        pass
    avatars_saved = 0
    try:
        avatars_saved = save_avatars(cfg, avatar_blobs)
    except Exception:
        pass
    stats = merge_into_archive(
        cfg.resolved_archive_dir,
        messages,
        sessions_meta,
        account=cfg.account_id,
        self_wxid=cfg.self_wxid,
        tz_name=cfg.timezone,
        contacts_meta=contacts_meta,
    )
    stats["parsed"] = len(messages)
    stats["sessions"] = len(sessions_meta)
    stats["avatars_saved"] = avatars_saved
    return stats


def source_fingerprint(db_dir: Path) -> Dict[str, tuple]:
    """Fingerprint of the source DB/WAL files used to decide whether to re-sync."""
    db_dir = Path(db_dir)
    fp: Dict[str, tuple] = {}
    for sub in ("session", "contact", "message", "head_image"):
        d = db_dir / sub
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            name = p.name
            if not (name.endswith(".db") or name.endswith(".db-wal")):
                continue
            if sub == "message" and name.endswith((".db", ".db-wal")):
                if not (name.startswith("message_") or name == "message.db" or name.startswith("message.db")):
                    continue
            try:
                st = p.stat()
            except OSError:
                continue
            fp[f"{sub}/{name}"] = (st.st_size, st.st_mtime_ns)
    return fp
