"""Configuration and path discovery for wx-lite."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from wx_lite.crypto.linux_scan import discover_linux_db_storage

DEFAULT_CONFIG_FILE = Path("~/.config/wx-lite/config.json")
DEFAULT_DATA_DIR = Path("~/.local/share/wx-lite")
DEFAULT_KEYS_FILE = Path("~/.config/wx-lite/keys.json")

_WXID_ACCOUNT_RE = re.compile(r"^(wxid_[0-9A-Za-z]+)_[0-9]+$")


@dataclass
class Config:
    db_dir: Path
    data_dir: Path = field(default_factory=lambda: DEFAULT_DATA_DIR.expanduser())
    keys_file: Path = field(default_factory=lambda: DEFAULT_KEYS_FILE.expanduser())
    archive_dir: Optional[Path] = None
    host: str = "127.0.0.1"
    port: int = 8400
    timezone: str = "Asia/Shanghai"

    @property
    def account_dir(self) -> Path:
        return self.db_dir.parent

    @property
    def account_id(self) -> str:
        return self.account_dir.name

    @property
    def self_wxid(self) -> Optional[str]:
        m = _WXID_ACCOUNT_RE.match(self.account_id)
        return m.group(1) if m else None

    @property
    def resolved_archive_dir(self) -> Path:
        return self.archive_dir or (self.data_dir / "archive")

    @property
    def bindings_file(self) -> Path:
        return self.data_dir / "bindings.json"

    @property
    def meta_file(self) -> Path:
        return self.resolved_archive_dir / "meta.json"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.resolved_archive_dir, self.keys_file.parent):
            d.mkdir(parents=True, exist_ok=True, mode=0o700)


def _expand(value: str) -> Path:
    return Path(value).expanduser()


def load_config(path: Optional[Path] = None) -> Config:
    """Load config.json (optional) and fill in defaults."""
    cfg_path = Path(path).expanduser() if path else DEFAULT_CONFIG_FILE.expanduser()
    raw: dict = {}
    if cfg_path.is_file():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SystemExit(f"无法读取配置文件 {cfg_path}: {exc}")
        if not isinstance(raw, dict):
            raise SystemExit(f"配置文件格式错误（需要 JSON 对象）: {cfg_path}")

    db_dir_raw = raw.get("db_dir")
    if db_dir_raw:
        db_dir = _expand(db_dir_raw)
    else:
        discovered = discover_linux_db_storage()
        if discovered is None:
            raise SystemExit(
                "找不到微信 db_storage 目录。请在 ~/.config/wx-lite/config.json 中设置 db_dir。"
            )
        db_dir = discovered

    data_dir = _expand(raw["data_dir"]) if raw.get("data_dir") else DEFAULT_DATA_DIR.expanduser()
    keys_file = _expand(raw["keys_file"]) if raw.get("keys_file") else DEFAULT_KEYS_FILE.expanduser()
    archive_dir = _expand(raw["archive_dir"]) if raw.get("archive_dir") else None

    return Config(
        db_dir=db_dir,
        data_dir=data_dir,
        keys_file=keys_file,
        archive_dir=archive_dir,
        host=str(raw.get("host") or "127.0.0.1"),
        port=int(raw.get("port") or 8400),
        timezone=str(raw.get("timezone") or "Asia/Shanghai"),
    )
