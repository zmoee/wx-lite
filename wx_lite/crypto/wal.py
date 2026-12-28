"""SQLite WAL replay for encrypted (SQLCipher) database snapshots.

WAL frames hold the encrypted database pages verbatim. Replaying the
committed frames into an encrypted snapshot before calling decrypt_database
therefore yields the latest committed state without needing a sqlcipher
binary.

Derived from chatvault-mcp crypto/sync.py (GPL-3.0-or-later,
Copyright (C) 2026 chatvault-mcp contributors).
"""
from __future__ import annotations

import os
import stat
import struct
from pathlib import Path
from typing import Dict, Optional, Tuple

PAGE_SZ = 4096

_WAL_MAGIC_LE = 0x377F0682
_WAL_MAGIC_BE = 0x377F0683
_WAL_VERSION = 3007000
_WAL_HDR_STRUCT = struct.Struct(">IIIIIIII")
_WAL_FRAME_HDR_STRUCT = struct.Struct(">IIIIII")
_WAL_WORDS_LE = struct.Struct("<II")
_WAL_WORDS_BE = struct.Struct(">II")
_WAL_WORDS_LE_64 = struct.Struct("<" + "II" * 8)
_WAL_WORDS_BE_64 = struct.Struct(">" + "II" * 8)
_NOFOLLOW_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_NONBLOCK", 0)
)


def _wal_checksum_bytes(
    data,
    little_endian_words: bool,
    s0: int = 0,
    s1: int = 0,
) -> Tuple[int, int]:
    """Compute SQLite walChecksumBytes over an 8-byte-aligned buffer."""
    if len(data) >= 64 and len(data) % 64 == 0:
        unpack64 = _WAL_WORDS_LE_64 if little_endian_words else _WAL_WORDS_BE_64
        for row in unpack64.iter_unpack(data):
            (
                w0, w1, w2, w3, w4, w5, w6, w7,
                w8, w9, w10, w11, w12, w13, w14, w15,
            ) = row
            s0 = (s0 + w0 + s1) & 0xFFFFFFFF
            s1 = (s1 + w1 + s0) & 0xFFFFFFFF
            s0 = (s0 + w2 + s1) & 0xFFFFFFFF
            s1 = (s1 + w3 + s0) & 0xFFFFFFFF
            s0 = (s0 + w4 + s1) & 0xFFFFFFFF
            s1 = (s1 + w5 + s0) & 0xFFFFFFFF
            s0 = (s0 + w6 + s1) & 0xFFFFFFFF
            s1 = (s1 + w7 + s0) & 0xFFFFFFFF
            s0 = (s0 + w8 + s1) & 0xFFFFFFFF
            s1 = (s1 + w9 + s0) & 0xFFFFFFFF
            s0 = (s0 + w10 + s1) & 0xFFFFFFFF
            s1 = (s1 + w11 + s0) & 0xFFFFFFFF
            s0 = (s0 + w12 + s1) & 0xFFFFFFFF
            s1 = (s1 + w13 + s0) & 0xFFFFFFFF
            s0 = (s0 + w14 + s1) & 0xFFFFFFFF
            s1 = (s1 + w15 + s0) & 0xFFFFFFFF
        return s0, s1
    unpacker = _WAL_WORDS_LE if little_endian_words else _WAL_WORDS_BE
    for w0, w1 in unpacker.iter_unpack(data):
        s0 = (s0 + w0 + s1) & 0xFFFFFFFF
        s1 = (s1 + w1 + s0) & 0xFFFFFFFF
    return s0, s1


def parse_committed_wal_frames(
    wal_path: Path,
    page_size: int = PAGE_SZ,
) -> Tuple[Dict[int, bytes], int]:
    """Validate SQLite WAL header/frames and return (committed_pages, committed_db_size)."""
    try:
        fd = os.open(wal_path, _NOFOLLOW_FLAGS)
    except FileNotFoundError:
        return {}, 0
    with os.fdopen(fd, "rb", buffering=1024 * 1024) as f_wal:
        st = os.fstat(f_wal.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Refusing non-regular WAL file: {wal_path.name}")
        if st.st_size < 32:
            return {}, 0
        hdr = f_wal.read(32)
        if len(hdr) < 32:
            return {}, 0

        magic, version, hdr_page_size, _seq, hdr_salt1, hdr_salt2, hdr_cksum1, hdr_cksum2 = (
            _WAL_HDR_STRUCT.unpack(hdr)
        )
        if magic == _WAL_MAGIC_LE:
            le_words = True
        elif magic == _WAL_MAGIC_BE:
            le_words = False
        else:
            raise ValueError(f"Invalid WAL magic: {hex(magic)}")
        if version != _WAL_VERSION:
            raise ValueError(f"Unsupported WAL version: {version}")
        if not (512 <= hdr_page_size <= 65536 and (hdr_page_size & (hdr_page_size - 1)) == 0):
            raise ValueError(f"Invalid WAL page_size: {hdr_page_size}")
        if hdr_page_size != page_size:
            raise ValueError(f"WAL page_size {hdr_page_size} != expected {page_size}")
        if _wal_checksum_bytes(hdr[:24], le_words) != (hdr_cksum1, hdr_cksum2):
            raise ValueError("Invalid WAL header checksum")

        s0, s1 = hdr_cksum1, hdr_cksum2
        hdr_salt = (hdr_salt1, hdr_salt2)
        frame_len = 24 + hdr_page_size
        pending: Dict[int, bytes] = {}
        committed_pages: Dict[int, bytes] = {}
        committed_db_size = 0

        while True:
            frame = f_wal.read(frame_len)
            if len(frame) < frame_len:
                break
            pgno, db_size, f_salt1, f_salt2, f_cksum1, f_cksum2 = _WAL_FRAME_HDR_STRUCT.unpack(
                frame[:24]
            )
            if pgno == 0 or (f_salt1, f_salt2) != hdr_salt:
                break
            s0, s1 = _wal_checksum_bytes(frame[:8], le_words, s0, s1)
            s0, s1 = _wal_checksum_bytes(memoryview(frame)[24:frame_len], le_words, s0, s1)
            if (s0, s1) != (f_cksum1, f_cksum2):
                break
            pending[pgno] = frame[24:frame_len]
            if db_size > 0:
                committed_pages.update(pending)
                pending.clear()
                committed_db_size = db_size

        if committed_db_size <= 0:
            return {}, 0
        filtered = {p: d for p, d in committed_pages.items() if 1 <= p <= committed_db_size}
        return filtered, committed_db_size


def wal_is_empty(wal_path: Path) -> bool:
    try:
        st = wal_path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size == 0


def replay_wal_into_db(snap_db: Path, snap_wal: Path, page_size: int = PAGE_SZ) -> bool:
    """Apply committed WAL frames (still encrypted) to the encrypted DB snapshot."""
    if wal_is_empty(snap_wal):
        return True
    committed_pages, committed_db_size = parse_committed_wal_frames(snap_wal, page_size=page_size)
    if committed_db_size <= 0:
        return False
    with open(snap_db, "r+b") as f_db:
        for pgno, page_data in sorted(committed_pages.items()):
            f_db.seek((pgno - 1) * page_size)
            f_db.write(page_data)
        f_db.truncate(committed_db_size * page_size)
        f_db.flush()
        os.fsync(f_db.fileno())
    return True
