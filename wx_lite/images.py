"""V2 DAT image decoding + local media lookup (images and video thumbnails)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import threading
from pathlib import Path
from typing import Optional, Tuple

from Crypto.Cipher import AES

from wx_lite.config import Config
from wx_lite.private_files import private_output

V2_MAGIC = b"\x07\x08V2"
_MEDIA_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_UIN_RE = re.compile(r"^(?:key_)?(?:reportnow_)?(\d{1,12})_.*\.(?:statistic|monitor)$|^monitordata_(\d{1,12})_[0-9]+$")
_lock = threading.Lock()


def _sniff(data: bytes) -> Optional[Tuple[str, str]]:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg", "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png", "png"
    if data[:4] == b"GIF8":
        return "image/gif", "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None


def decode_dat_image(data: bytes, aes_key: str, xor_key: int) -> bytes:
    """Decode a WeChat 4.1+ V2 encrypted .dat image to plain image bytes."""
    if not data or not data.startswith(V2_MAGIC) or len(data) < 15:
        raise ValueError("不是 V2 加密图片")
    aes_size, xor_size = struct.unpack("<II", data[6:14])
    aes_enc_len = aes_size + (16 - (aes_size % 16)) if aes_size > 0 else 0
    if 15 + aes_enc_len + xor_size > len(data):
        raise ValueError("DAT 图片长度字段异常")
    head = b""
    if aes_enc_len > 0:
        key = bytes.fromhex(aes_key) if len(aes_key) == 32 else aes_key.encode("latin-1")
        dec = AES.new(key, AES.MODE_ECB).decrypt(data[15 : 15 + aes_enc_len])
        head = dec[:aes_size]
    mid = data[15 + aes_enc_len : len(data) - xor_size if xor_size > 0 else len(data)]
    tail = b""
    if xor_size > 0:
        xk = int(xor_key) & 0xFF
        tail = bytes(b ^ xk for b in data[-xor_size:])
    out = head + mid + tail
    if _sniff(out) is None:
        raise ValueError("解密结果不是可识别的图片")
    return out


def _candidate_dats(base: Path, media_id: str) -> list[Path]:
    out: list[Path] = []
    attach = base / "msg" / "attach"
    if not attach.is_dir():
        return out
    for p in attach.glob(f"*/*/Img/{media_id}*.dat"):
        if p.is_file() and not p.is_symlink():
            out.append(p)
    return out


def _load_keys_raw(cfg: Config) -> dict:
    if not cfg.keys_file.is_file():
        return {}
    try:
        raw = json.loads(cfg.keys_file.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _collect_uins() -> list[str]:
    uins: list[str] = []
    roots = [
        Path("~/.xwechat/net/kvcomm").expanduser(),
        Path("~/.xwechat/ilink/kvcomm").expanduser(),
    ]
    radium = Path("~/.xwechat/radium/ilink").expanduser()
    if radium.is_dir():
        roots.extend(p / "kvcomm" for p in radium.iterdir() if p.is_dir())
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for p in sorted(root.iterdir()):
                m = _UIN_RE.match(p.name)
                if not m:
                    continue
                u = m.group(1) or m.group(2)
                if u and u not in uins:
                    uins.append(u)
        except OSError:
            continue
    return uins


def _aes_head_ok(sample: bytes, key_hex: str) -> bool:
    try:
        aes_size, _ = struct.unpack("<II", sample[6:14])
        n = aes_size + (16 - (aes_size % 16))
        head = AES.new(bytes.fromhex(key_hex), AES.MODE_ECB).decrypt(sample[15 : 15 + n])[:aes_size]
        return _sniff(head) is not None
    except Exception:
        return False


def ensure_image_keys(cfg: Config) -> dict:
    """Ensure image AES/XOR keys exist (normally already in keys.json; derive otherwise)."""
    raw = _load_keys_raw(cfg)
    aes = raw.get("_image_aes_key")
    xor = raw.get("_image_xor_key")
    if isinstance(aes, str) and len(aes) in (32, 16) and xor is not None:
        return {"_image_aes_key": aes, "_image_xor_key": xor}
    base = cfg.account_dir
    samples: list[bytes] = []
    try:
        for p in sorted((base / "msg" / "attach").glob("*/*/Img/*.dat"))[:5]:
            data = p.read_bytes()
            if data.startswith(V2_MAGIC):
                samples.append(data)
    except OSError:
        pass
    if not samples:
        return {}
    wxids = []
    for w in (cfg.self_wxid, cfg.account_id):
        if w and w not in wxids:
            wxids.append(w)
    for u in _collect_uins():
        for w in wxids:
            for seed in (f"{u}{w}", f"{w}{u}", u):
                key_hex = hashlib.md5(seed.encode("utf-8")).hexdigest()[:16]
                if not all(_aes_head_ok(s, key_hex) for s in samples):
                    continue
                xor_key = None
                for candidate in range(256):
                    try:
                        ok = all(_sniff(decode_dat_image(s, key_hex, candidate)) is not None for s in samples)
                    except Exception:
                        ok = False
                    if ok:
                        xor_key = candidate
                        break
                if xor_key is None:
                    continue
                with _lock:
                    raw = _load_keys_raw(cfg)
                    raw["_image_aes_key"] = key_hex
                    raw["_image_xor_key"] = xor_key
                    from wx_lite.private_files import write_json_atomic

                    cfg.keys_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    write_json_atomic(cfg.keys_file, raw)
                    os.chmod(cfg.keys_file, 0o600)
                return {"_image_aes_key": key_hex, "_image_xor_key": xor_key}
    return {}


def get_image(cfg: Config, media_id: str) -> Optional[Tuple[bytes, str]]:
    """Return decoded image bytes + mime for a media_id (cached after first decode)."""
    if not _MEDIA_ID_RE.match(media_id):
        return None
    cache_dir = cfg.data_dir / "media"
    cache_path = cache_dir / f"{media_id}.img"
    if cache_path.is_file():
        try:
            data = cache_path.read_bytes()
            info = _sniff(data)
            if info:
                return data, info[0]
        except OSError:
            pass
    dats = _candidate_dats(cfg.account_dir, media_id)
    if not dats:
        return None
    raw = _load_keys_raw(cfg)
    aes = raw.get("_image_aes_key")
    xor = raw.get("_image_xor_key")
    if not isinstance(aes, str) or xor is None:
        return None
    for dat in dats:
        try:
            decoded = decode_dat_image(dat.read_bytes(), aes, int(xor))
        except Exception:
            continue
        info = _sniff(decoded)
        if info is None:
            continue
        try:
            cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            with private_output(cache_path, "wb") as fh:
                fh.write(decoded)
        except OSError:
            pass
        return decoded, info[0]
    return None


def get_video_thumb(cfg: Config, media_id: str) -> Optional[Tuple[bytes, str]]:
    if not _MEDIA_ID_RE.match(media_id):
        return None
    video_dir = cfg.account_dir / "msg" / "video"
    if not video_dir.is_dir():
        return None
    for p in video_dir.glob(f"*/{media_id}_thumb.jpg"):
        if p.is_file() and not p.is_symlink():
            try:
                return p.read_bytes(), "image/jpeg"
            except OSError:
                return None
    return None
