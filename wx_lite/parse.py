"""Parse decrypted WeChat 4.x snapshot databases into normalized messages."""
from __future__ import annotations

import hashlib
import io
import re
import sqlite3
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

import zstandard as zstd

from wx_lite.config import Config

_BASE_TYPE_MASK = 0xFFFFFFFF
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_MAX_CONTENT = 4 * 1024 * 1024
_WXID_PREFIX_RE = re.compile(
    r"^(?:wxid_[0-9A-Za-z]+|gh_[0-9A-Za-z]+|[0-9A-Za-z_-]+@chatroom|[0-9A-Za-z_.-]{3,}):\r?\n"
)
_TAG_RE = re.compile(r"<[^>]+>")

_KIND_BY_TYPE = {
    1: "text",
    3: "image",
    34: "voice",
    42: "card",
    43: "video",
    47: "emoji",
    48: "location",
    10000: "system",
    10002: "system",
}
_PLACEHOLDER = {
    "image": "[图片]",
    "voice": "[语音]",
    "video": "[视频]",
    "emoji": "[表情]",
    "card": "[名片]",
    "location": "[位置]",
}


def md5_table(username: str) -> str:
    return "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()


def decode_content(raw: Any, compression_type: Any = None) -> str:
    """Decode message_content / compress_content (possibly zstd-compressed)."""
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    try:
        data = bytes(raw)
    except Exception:
        return str(raw)
    if not data:
        return ""
    is_zstd = data[:4] == _ZSTD_MAGIC or compression_type == 4
    if is_zstd:
        try:
            out = zstd.ZstdDecompressor().decompress(data, max_output_size=_MAX_CONTENT)
            return out.decode("utf-8", errors="replace")
        except Exception:
            try:
                with zstd.ZstdDecompressor().stream_reader(io.BytesIO(data)) as reader:
                    out = reader.read(_MAX_CONTENT)
                return out.decode("utf-8", errors="replace")
            except Exception:
                pass
    return data.decode("utf-8", errors="replace")


def strip_sender_prefix(text: str, sender_wxid: Optional[str]) -> str:
    """Strip the leading 'wxid_xxx:\\n' sender prefix WeChat stores in message text."""
    if sender_wxid and text.startswith(sender_wxid + ":"):
        rest = text[len(sender_wxid) + 1 :]
        return rest[1:] if rest.startswith("\n") else rest
    m = _WXID_PREFIX_RE.match(text)
    if m:
        return text[m.end() :]
    return text


def _xml_root(text: str) -> Optional[ET.Element]:
    start = text.find("<")
    if start < 0:
        return None
    try:
        return ET.fromstring(text[start:])
    except ET.ParseError:
        return None


def _xml_plain(text: str) -> str:
    """Best-effort readable text from inner XML/escaped XML content."""
    s = text or ""
    if "<" in s:
        root = _xml_root(s)
        if root is not None:
            title = root.findtext(".//title")
            if title:
                return title.strip()
            s = "".join(root.itertext())
        else:
            s = _TAG_RE.sub("", s)
    return s.strip()


def _clean_sysmsg(body: str) -> str:
    """Turn a sysmsg XML body into one readable line."""
    root = _xml_root(body)
    if root is None:
        return body.strip()
    plain = (root.findtext(".//plain") or "").strip()
    template = (root.findtext(".//template") or "").strip()
    text = plain or template
    if not text:
        return " ".join(t.strip() for t in root.itertext() if t.strip())[:500] or "[系统消息]"
    members: List[str] = []
    names: List[str] = []
    for link in root.iter("link"):
        link_name = link.attrib.get("name") or ""
        link_members = []
        for member in link.iter("member"):
            nickname = (member.findtext("nickname") or member.findtext("username") or "").strip()
            if nickname:
                link_members.append(nickname)
        if link_name == "username" and link_members and not members:
            members = link_members
        elif link_name == "names" and link_members:
            names = link_members
    subs = {
        "$username$": members[0] if members else "",
        "$names$": "、".join(names or members[1:] or members),
    }
    for key, val in subs.items():
        text = text.replace(key, val)
    text = re.sub(r"\$[A-Za-z_][A-Za-z0-9_]*\$", "", text)
    return text.strip()[:1000] or "[系统消息]"


def classify_message(base_type: int, body: str) -> Tuple[str, str, Optional[dict], Optional[str]]:
    """Return (kind, text, reply_to, url) for a decoded message body."""
    if base_type in (10000, 10002):
        return "system", _clean_sysmsg(body), None, None
    if base_type in _KIND_BY_TYPE:
        kind = _KIND_BY_TYPE[base_type]
        if kind in _PLACEHOLDER:
            return kind, _PLACEHOLDER[kind], None, None
        return kind, body.strip(), None, None

    if base_type == 49:
        root = _xml_root(body)
        if root is None:
            title = body.strip()
            return "appmsg", title[:500] or "[卡片]", None, None
        appmsg = root.find("appmsg")
        title = (appmsg.findtext("title") if appmsg is not None else None) or ""
        title = title.strip()
        share_type = (appmsg.findtext("type") if appmsg is not None else "") or ""
        url = ""
        refer = None
        if appmsg is not None:
            raw_url = appmsg.findtext("url") or ""
            if raw_url.startswith(("http://", "https://")):
                url = raw_url.strip()
            refer_el = appmsg.find("refermsg")
            if refer_el is not None:
                refer = {
                    "sender": (refer_el.findtext("displayname") or "").strip(),
                    "text": _xml_plain(refer_el.findtext("content") or "")[:300],
                }
        if refer is not None:
            return "quote", title or "[引用]", refer, None
        if share_type == "5" or (url and share_type in ("", "5")):
            return "link", title or url or "[链接]", None, url or None
        if share_type in ("6", "74"):
            return "file", title or "[文件]", None, None
        return "appmsg", title or "[卡片]", None, url or None

    text = body.strip()
    if text and not text.startswith("<") and len(text) < 4000:
        return "other", text, None, None
    return "other", f"[消息类型{base_type}]", None, None


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def _num(value: Any, default: int = 0) -> int:
    try:
        if isinstance(value, bytes):
            value = value.decode("ascii", errors="ignore")
        return int(value)
    except (TypeError, ValueError):
        return default


def _contact_display(remark: Optional[str], nick: Optional[str], username: str = "") -> str:
    for val in (remark, nick):
        if val and str(val).strip():
            return str(val).strip()
    return username


def load_contacts(contact_db: Path) -> Dict[str, dict]:
    """Return {username: {display, remark, nick, alias, type}}."""
    out: Dict[str, dict] = {}
    if not contact_db.is_file():
        return out
    conn = sqlite3.connect(f"file:{contact_db}?mode=ro", uri=True)
    try:
        if _table_exists(conn, "contact"):
            for row in conn.execute(
                "SELECT username, nick_name, remark, alias, local_type, big_head_url, small_head_url FROM contact"
            ):
                username, nick, remark, alias, local_type, big_url, small_url = row
                if not username:
                    continue
                avatar_url = ""
                for u in (big_url, small_url):
                    if isinstance(u, str) and u.strip().startswith(("http://", "https://")):
                        avatar_url = u.strip()
                        break
                out[str(username)] = {
                    "username": str(username),
                    "nick": (nick or "").strip() if isinstance(nick, str) else "",
                    "remark": (remark or "").strip() if isinstance(remark, str) else "",
                    "alias": (alias or "").strip() if isinstance(alias, str) else "",
                    "display": _contact_display(
                        remark if isinstance(remark, str) else None,
                        nick if isinstance(nick, str) else None,
                        str(username),
                    ),
                    "local_type": _num(local_type),
                    "avatar_url": avatar_url,
                }
    finally:
        conn.close()
    return out


def load_session_rows(session_db: Path) -> List[dict]:
    rows: List[dict] = []
    if not session_db.is_file():
        return rows
    conn = sqlite3.connect(f"file:{session_db}?mode=ro", uri=True)
    try:
        if not _table_exists(conn, "SessionTable"):
            return rows
        cols = {r[1] for r in conn.execute("PRAGMA table_info(SessionTable)")}
        wanted = [
            "username",
            "unread_count",
            "summary",
            "last_timestamp",
            "last_msg_type",
            "is_hidden",
            "last_sender_display_name",
        ]
        select = ", ".join(c if c in cols else f"NULL AS {c}" for c in wanted)
        for row in conn.execute(f"SELECT {select} FROM SessionTable"):
            username = row[0]
            if not username:
                continue
            rows.append(
                {
                    "username": str(username),
                    "unread_count": _num(row[1]),
                    "summary": (row[2] or "") if isinstance(row[2], str) else "",
                    "last_timestamp": _num(row[3]),
                    "last_msg_type": _num(row[4]),
                    "is_hidden": bool(_num(row[5])),
                    "last_sender_display_name": (row[6] or "")
                    if isinstance(row[6], str)
                    else "",
                }
            )
    finally:
        conn.close()
    return rows


def _session_names(session_rows: Iterable[dict], contacts: Dict[str, dict]) -> Dict[str, str]:
    names: Dict[str, str] = {}
    for row in session_rows:
        username = row["username"]
        contact = contacts.get(username)
        if contact and contact["display"]:
            names[username] = contact["display"]
        elif row.get("last_sender_display_name"):
            names[username] = row["last_sender_display_name"]
        else:
            names[username] = username
    return names


def _resolve_table_session(
    table: str,
    session_usernames: Iterable[str],
    shard_name2id: Dict[int, str],
) -> Optional[str]:
    suffix = table[len("Msg_") :] if table.startswith("Msg_") else ""
    for username in session_usernames:
        if hashlib.md5(username.encode("utf-8")).hexdigest() == suffix:
            return username
    return None


def parse_message_db(
    db_path: Path,
    *,
    self_wxid: Optional[str],
    contacts: Dict[str, dict],
    session_rows: List[dict],
    session_names: Dict[str, str],
    tz: ZoneInfo,
) -> List[dict]:
    """Parse one decrypted message shard database into normalized message dicts."""
    messages: List[dict] = []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'"
            )
        ]
        if not tables:
            return messages

        name2id: Dict[int, str] = {}
        if _table_exists(conn, "Name2Id"):
            for rowid, user_name in conn.execute("SELECT rowid, user_name FROM Name2Id"):
                if user_name:
                    name2id[_num(rowid)] = str(user_name)

        session_usernames = list({row["username"] for row in session_rows} | set(name2id.values()))
        # Prefer session candidates from Name2Id rows flagged as sessions when available.
        session_candidates: List[str] = list(session_usernames)

        for table in tables:
            session = _resolve_table_session(table, session_candidates, name2id)
            if session is None:
                continue
            is_group = session.endswith("@chatroom")
            session_name = session_names.get(session) or session
            cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
            wanted = [
                "local_id",
                "server_id",
                "local_type",
                "real_sender_id",
                "create_time",
                "message_content",
                "compress_content",
                "WCDB_CT_message_content",
                "packed_info_data",
            ]
            select = ", ".join(
                f'"{c}"' if c in cols else f"NULL AS {c}" for c in wanted
            )
            rows = conn.execute(f'SELECT {select} FROM "{table}"')
            for row in rows:
                (
                    local_id,
                    server_id,
                    local_type,
                    real_sender_id,
                    create_time,
                    message_content,
                    compress_content,
                    ct_content,
                    packed_info,
                ) = row
                if server_id is None:
                    continue
                raw_bytes = message_content if message_content is not None else compress_content
                body = decode_content(raw_bytes, ct_content)
                if not body and compress_content is not None:
                    body = decode_content(compress_content)
                sender_wxid = name2id.get(_num(real_sender_id))
                body = strip_sender_prefix(body, sender_wxid)
                base_type = _num(local_type) & _BASE_TYPE_MASK
                kind, text, reply_to, url = classify_message(base_type, body)
                media_id = ""
                if kind in ("image", "video") and isinstance(packed_info, (bytes, bytearray)):
                    m_media = re.search(rb"[0-9a-f]{32}", bytes(packed_info))
                    if m_media:
                        media_id = m_media.group(0).decode("ascii")

                is_self = bool(sender_wxid and self_wxid and sender_wxid == self_wxid)
                if kind == "system" and not sender_wxid:
                    sender_name = "系统"
                elif is_self:
                    sender_name = "我"
                elif sender_wxid:
                    sender_name = contacts.get(sender_wxid, {}).get("display") or sender_wxid
                else:
                    sender_name = session_name if not is_group else "未知"

                ts = _num(create_time)
                dt = datetime.fromtimestamp(ts, tz=tz)
                msg: Dict[str, Any] = {
                    "id": f"{session}:{_num(server_id)}",
                    "session_id": session,
                    "session_name": session_name,
                    "is_group": is_group,
                    "server_id": str(_num(server_id)),
                    "local_id": _num(local_id),
                    "ts": ts,
                    "time": dt.isoformat(timespec="seconds"),
                    "date": dt.strftime("%Y-%m-%d"),
                    "sender": {
                        "wxid": sender_wxid or "",
                        "name": sender_name,
                        "is_self": is_self,
                    },
                    "kind": kind,
                    "text": text,
                    "raw_type": base_type,
                }
                if reply_to:
                    msg["reply_to"] = reply_to
                if url:
                    msg["url"] = url
                if media_id:
                    msg["media_id"] = media_id
                messages.append(msg)
    finally:
        conn.close()
    return messages


def parse_snapshot(work_dir: Path, cfg: Config) -> Tuple[Dict[str, dict], List[dict], Dict[str, dict]]:
    """Parse all core decrypted DBs in *work_dir*.

    Returns (sessions_meta, messages, contacts_meta).
    """
    tz = ZoneInfo(cfg.timezone)
    contacts = load_contacts(work_dir / "contact" / "contact.db")
    session_rows = load_session_rows(work_dir / "session" / "session.db")
    session_names = _session_names(session_rows, contacts)

    all_messages: List[dict] = []
    msg_dir = work_dir / "message"
    if msg_dir.is_dir():
        for db_path in sorted(msg_dir.glob("message_*.db")):
            all_messages.extend(
                parse_message_db(
                    db_path,
                    self_wxid=cfg.self_wxid,
                    contacts=contacts,
                    session_rows=session_rows,
                    session_names=session_names,
                    tz=tz,
                )
            )

    # dedupe by (session, server_id)
    by_id: Dict[str, dict] = {}
    for m in all_messages:
        by_id[m["id"]] = m

    sessions_meta: Dict[str, dict] = {}
    seen_sessions = {row["username"] for row in session_rows}
    for row in session_rows:
        username = row["username"]
        sessions_meta[username] = {
            "id": username,
            "name": session_names.get(username) or username,
            "is_group": username.endswith("@chatroom"),
            "unread_count": row["unread_count"],
            "summary": row["summary"],
            "last_timestamp": row["last_timestamp"],
            "is_hidden": row["is_hidden"],
        }
    for m in by_id.values():
        sid = m["session_id"]
        if sid in seen_sessions:
            continue
        seen_sessions.add(sid)
        sessions_meta[sid] = {
            "id": sid,
            "name": m["session_name"],
            "is_group": m["is_group"],
            "unread_count": 0,
            "summary": "",
            "last_timestamp": m["ts"],
            "is_hidden": False,
        }
    contacts_meta: Dict[str, dict] = {}
    for username, info in contacts.items():
        contacts_meta[username] = {
            "name": info.get("display") or username,
            "avatar_url": info.get("avatar_url") or "",
        }
    return sessions_meta, list(by_id.values()), contacts_meta
