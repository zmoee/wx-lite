"""JSONL archive storage and queries for wx-lite."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from wx_lite.private_files import private_output, write_json_atomic

ARCHIVE_SCHEMA = "wx-lite.archive.v1"
META_SCHEMA = "wx-lite.meta.v1"
_DAY_FILE_RE = "messages-*.jsonl"


def sort_key(msg: dict) -> Tuple[int, str, int]:
    return (int(msg.get("ts") or 0), str(msg.get("session_id") or ""), _int(msg.get("server_id")))


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def cursor_of(msg: dict) -> str:
    return f"{int(msg.get('ts') or 0)}|{msg.get('session_id', '')}|{_int(msg.get('server_id'))}"


def parse_cursor(cursor: Optional[str]) -> Optional[Tuple[int, str, int]]:
    if not cursor:
        return None
    parts = str(cursor).split("|")
    if len(parts) != 3:
        return None
    try:
        return int(parts[0]), parts[1], int(parts[2])
    except ValueError:
        return None


def day_file(archive_dir: Path, date: str) -> Path:
    return Path(archive_dir) / f"messages-{date}.jsonl"


def list_days(archive_dir: Path) -> List[str]:
    p = Path(archive_dir)
    if not p.is_dir():
        return []
    days = []
    for f in sorted(p.glob(_DAY_FILE_RE)):
        day = f.stem[len("messages-") :]
        if len(day) == 10:
            days.append(day)
    return days


def load_messages(archive_dir: Path, dates: Optional[Iterable[str]] = None) -> List[dict]:
    """Load archived messages (optionally only some dates), sorted chronologically."""
    p = Path(archive_dir)
    files: List[Path] = []
    if dates is None:
        if p.is_dir():
            files = sorted(p.glob(_DAY_FILE_RE))
    else:
        for date in dates:
            f = day_file(p, date)
            if f.is_file():
                files.append(f)
    out: List[dict] = []
    for f in files:
        try:
            with open(f, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        m = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(m, dict) and m.get("id"):
                        out.append(m)
        except OSError:
            continue
    out.sort(key=sort_key)
    return out


def load_day(archive_dir: Path, date: str) -> List[dict]:
    return load_messages(archive_dir, dates=[date])


def _write_day(path: Path, messages: List[dict]) -> None:
    with private_output(path, "w") as fh:
        for m in messages:
            fh.write(json.dumps(m, ensure_ascii=False, separators=(",", ":")))
            fh.write("\n")


def merge_into_archive(
    archive_dir: Path,
    parsed_messages: List[dict],
    sessions_meta: Dict[str, dict],
    *,
    account: str,
    self_wxid: Optional[str],
    tz_name: str,
    contacts_meta: Optional[Dict[str, dict]] = None,
) -> dict:
    """Upsert parsed messages into per-day JSONL files; idempotent by message id."""
    archive_dir = Path(archive_dir).resolve()
    archive_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    existing_by_id: Dict[str, dict] = {}
    existing_days: set[str] = set(list_days(archive_dir))
    for m in load_messages(archive_dir):
        existing_by_id[m["id"]] = m

    added = 0
    updated = 0
    for m in parsed_messages:
        mid = m["id"]
        old = existing_by_id.get(mid)
        if old is None:
            added += 1
        elif old != m:
            updated += 1
        existing_by_id[mid] = m

    # Load existing session meta (if any) and merge in fresh metadata.
    meta_path = archive_dir / "meta.json"
    old_meta: dict = {}
    if meta_path.is_file():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                old_meta = loaded
        except (OSError, ValueError):
            old_meta = {}
    merged_sessions: Dict[str, dict] = dict(old_meta.get("sessions") or {})
    for sid, info in sessions_meta.items():
        merged_sessions[sid] = info

    # Group all messages by local date (recompute only days touched by new data).
    touched_days = {m.get("date") for m in parsed_messages if m.get("date")}
    all_by_day: Dict[str, List[dict]] = {}
    for m in existing_by_id.values():
        day = m.get("date")
        if not day:
            day = str(m.get("time", ""))[:10]
            m["date"] = day
        all_by_day.setdefault(day, []).append(m)

    for day, msgs in all_by_day.items():
        if day in touched_days or day not in existing_days:
            msgs.sort(key=sort_key)
            _write_day(day_file(archive_dir, day), msgs)

    meta = {
        "schema": META_SCHEMA,
        "account": account,
        "self_wxid": self_wxid,
        "timezone": tz_name,
        "last_sync_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "message_count": len(existing_by_id),
        "days": len(all_by_day),
        "sessions": merged_sessions,
    }
    if contacts_meta is not None:
        merged_contacts: Dict[str, dict] = dict(old_meta.get("contacts") or {})
        for username, info in contacts_meta.items():
            merged_contacts[username] = info
        meta["contacts"] = merged_contacts
    write_json_atomic(meta_path, meta)

    return {
        "total": len(existing_by_id),
        "added": added,
        "updated": updated,
        "days": sorted(all_by_day),
    }


def load_meta(archive_dir: Path) -> dict:
    meta_path = Path(archive_dir) / "meta.json"
    if not meta_path.is_file():
        return {}
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def sessions_with_counts(archive_dir: Path) -> List[dict]:
    """Session list merged with archive message counts, most recent first."""
    meta = load_meta(archive_dir)
    sessions: Dict[str, dict] = {}
    for sid, info in (meta.get("sessions") or {}).items():
        if not isinstance(info, dict):
            continue
        sessions[sid] = {
            "id": sid,
            "name": info.get("name") or sid,
            "is_group": bool(info.get("is_group")),
            "unread_count": int(info.get("unread_count") or 0),
            "summary": info.get("summary") or "",
            "last_timestamp": int(info.get("last_timestamp") or 0),
            "message_count": 0,
            "last_text": "",
            "last_sender": "",
        }
    for m in load_messages(archive_dir):
        sid = m.get("session_id")
        if not sid:
            continue
        entry = sessions.setdefault(
            sid,
            {
                "id": sid,
                "name": m.get("session_name") or sid,
                "is_group": bool(m.get("is_group")),
                "unread_count": 0,
                "summary": "",
                "last_timestamp": 0,
                "message_count": 0,
                "last_text": "",
                "last_sender": "",
            },
        )
        entry["message_count"] += 1
        entry["name"] = m.get("session_name") or entry["name"]
        ts = int(m.get("ts") or 0)
        if ts >= entry["last_timestamp"]:
            entry["last_timestamp"] = ts
            entry["last_text"] = (m.get("text") or "")[:80]
            entry["last_sender"] = (m.get("sender") or {}).get("name") or ""
    out = list(sessions.values())
    out.sort(key=lambda s: (-s["last_timestamp"], s["id"]))
    return out
