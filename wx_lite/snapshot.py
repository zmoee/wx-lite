"""Create decrypted SQLite snapshots (including committed WAL) from WeChat DBs."""
from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
import time
from pathlib import Path

from wx_lite.crypto.decrypt import decrypt_database
from wx_lite.crypto.wal import replay_wal_into_db


def snapshot_and_decrypt(src_db: Path, key_hex: str, dst_db: Path, *, retries: int = 4) -> bool:
    """Copy src_db (+ committed WAL frames) to a temp file and decrypt it to dst_db.

    Retries when the source changes underneath us. The source database is
    never opened for writing.
    """
    dst_db.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        tmp_db = dst_db.with_name(dst_db.name + f".{os.getpid()}.{attempt}.tmp")
        tmp_wal = Path(str(tmp_db) + "-wal")
        try:
            shutil.copyfile(src_db, tmp_db)
            os.chmod(tmp_db, 0o600)
            src_wal = Path(str(src_db) + "-wal")
            if src_wal.is_file() and src_wal.stat().st_size > 32:
                shutil.copyfile(src_wal, tmp_wal)
                try:
                    replay_wal_into_db(tmp_db, tmp_wal)
                except ValueError as exc:
                    last_error = exc
                    continue
            if decrypt_database(tmp_db, dst_db, key_hex):
                return True
            last_error = RuntimeError("SQLCipher 解密校验失败（快照不一致或密钥错误）")
            time.sleep(0.15 * attempt)
        except OSError as exc:
            last_error = exc
            time.sleep(0.15 * attempt)
        finally:
            with contextlib.suppress(OSError):
                tmp_db.unlink()
            with contextlib.suppress(OSError):
                tmp_wal.unlink()
    if last_error is not None:
        raise RuntimeError(f"解密 {src_db.name} 失败: {last_error}")
    return False


@contextlib.contextmanager
def decrypted_workdir(db_dir: Path, keys: dict[str, str], rel_paths: list[str]):
    """Yield a temporary directory containing decrypted copies of *rel_paths*."""
    base = Path(tempfile.mkdtemp(prefix="wx-lite-"))
    os.chmod(base, 0o700)
    try:
        for rel in rel_paths:
            dst = base / rel
            snapshot_and_decrypt(db_dir / rel, keys[rel], dst)
        yield base
    finally:
        shutil.rmtree(base, ignore_errors=True)
