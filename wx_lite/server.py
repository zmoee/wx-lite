"""wx-lite HTTP server: management page + scoped read-only JSON feeds."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from wx_lite import archive, avatars, bindings, images, selection
from wx_lite.config import Config

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class BindingCreate(BaseModel):
    name: str
    sessions: List[str]


class AddedSessions(BaseModel):
    sessions: List[str]


def _json(data: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(content=data, status_code=status_code)


def _error(message: str, code: str = "error", status_code: int = 400) -> JSONResponse:
    return _json({"schema": "wxfeed.error.v1", "error": message, "code": code}, status_code)


def _now_iso(cfg: Config) -> str:
    return datetime.now(ZoneInfo(cfg.timezone)).isoformat(timespec="seconds")


def _sessions_payload(cfg: Config, session_ids: List[str]) -> List[dict]:
    wanted = set(session_ids)
    out = []
    for item in archive.sessions_with_counts(cfg.resolved_archive_dir):
        if item["id"] in wanted:
            out.append(
                {
                    "id": item["id"],
                    "name": item["name"],
                    "is_group": item["is_group"],
                }
            )
    return out


def _bound_messages(cfg: Config, binding: dict, dates: Optional[List[str]] = None) -> List[dict]:
    allowed = set(binding["sessions"])
    msgs = archive.load_messages(cfg.resolved_archive_dir, dates=dates)
    return [m for m in msgs if m.get("session_id") in allowed]


def _parse_time(value: Optional[str], tz: ZoneInfo) -> Optional[float]:
    if value is None or value == "":
        return None
    s = str(value).strip()
    try:
        return float(s)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.timestamp()


def _feed_envelope(cfg: Config, binding: dict, messages: List[dict], *, has_more: bool, next_cursor: Optional[str], extra: Optional[dict] = None) -> dict:
    payload: Dict[str, Any] = {
        "schema": "wxfeed.v1",
        "project": binding["name"],
        "generated_at": _now_iso(cfg),
        "sessions": _sessions_payload(cfg, binding["sessions"]),
        "count": len(messages),
        "has_more": has_more,
        "next_cursor": next_cursor,
        "messages": messages,
    }
    if extra:
        payload.update(extra)
    return payload


def _filter_after(messages: List[dict], cursor_tuple: Optional[Tuple[int, str, int]]) -> List[dict]:
    if cursor_tuple is None:
        return list(messages)
    return [m for m in messages if archive.sort_key(m) > cursor_tuple]


def create_app(cfg: Config) -> FastAPI:
    app = FastAPI(title="wx-lite", docs_url=None, redoc_url=None)
    static_dir = Path(__file__).parent / "static"
    index_html = (static_dir / "index.html").read_text(encoding="utf-8")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(index_html, headers={"Cache-Control": "no-store"})

    @app.get("/favicon.ico")
    def favicon() -> Response:
        return Response(status_code=204)

    # ---------- management API ----------

    @app.get("/api/overview")
    def api_overview() -> JSONResponse:
        meta = archive.load_meta(cfg.resolved_archive_dir)
        return _json(
            {
                "account": cfg.account_id,
                "base_url": f"http://{cfg.host}:{cfg.port}",
                "timezone": cfg.timezone,
                "last_sync_at": meta.get("last_sync_at"),
                "message_count": meta.get("message_count", 0),
                "days": archive.list_days(cfg.resolved_archive_dir),
                "session_count": len(archive.sessions_with_counts(cfg.resolved_archive_dir)),
            }
        )

    @app.get("/api/sessions")
    def api_sessions() -> JSONResponse:
        return _json({"sessions": archive.sessions_with_counts(cfg.resolved_archive_dir)})

    def _binding_view(b: dict) -> dict:
        token = b["token"]
        return {
            **b,
            "feed_path": f"/w/{token}/feed.json",
            "history_path": f"/w/{token}/history/{{date}}.json",
            "messages_path": f"/w/{token}/messages",
        }

    @app.get("/api/bindings")
    def api_bindings() -> JSONResponse:
        return _json({"bindings": [_binding_view(b) for b in bindings.list_bindings(cfg)]})

    @app.post("/api/bindings")
    def api_create_binding(body: BindingCreate) -> JSONResponse:
        available = {s["id"] for s in archive.sessions_with_counts(cfg.resolved_archive_dir)}
        unknown = [s for s in body.sessions if s not in available]
        if unknown:
            return _error(f"未知会话: {', '.join(unknown)}", "unknown_session", 400)
        try:
            created = bindings.create_binding(cfg, body.name, body.sessions)
        except ValueError as exc:
            return _error(str(exc), "invalid_binding", 400)
        return _json({"binding": _binding_view(created)}, 201)

    @app.delete("/api/bindings/{binding_id}")
    def api_delete_binding(binding_id: str) -> JSONResponse:
        if not bindings.delete_binding(cfg, binding_id):
            return _error("绑定不存在", "not_found", 404)
        return _json({"ok": True})

    @app.post("/api/bindings/{binding_id}/rotate")
    def api_rotate_binding(binding_id: str) -> JSONResponse:
        updated = bindings.rotate_token(cfg, binding_id)
        if updated is None:
            return _error("绑定不存在", "not_found", 404)
        return _json({"binding": _binding_view(updated)})

    # ---------- avatars & media ----------

    @app.get("/avatar/{username:path}")
    def avatar(username: str) -> Response:
        res = avatars.get_avatar(cfg, username)
        if res is None:
            return _error("没有头像", "not_found", 404)
        data, mime = res
        return Response(
            content=data,
            media_type=mime,
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.get("/media/{media_id}")
    def media_image(media_id: str) -> Response:
        res = images.get_image(cfg, media_id)
        if res is None:
            return _error("图片不存在或未缓存", "not_found", 404)
        data, mime = res
        return Response(
            content=data,
            media_type=mime,
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/video-thumb/{media_id}")
    def video_thumb(media_id: str) -> Response:
        res = images.get_video_thumb(cfg, media_id)
        if res is None:
            return _error("视频缩略图不存在", "not_found", 404)
        data, mime = res
        return Response(
            content=data,
            media_type=mime,
            headers={"Cache-Control": "public, max-age=86400"},
        )

    # ---------- management: added sessions & conversation view ----------

    def _all_sessions() -> List[dict]:
        return archive.sessions_with_counts(cfg.resolved_archive_dir)

    def _added_view() -> List[dict]:
        by_id = {s["id"]: s for s in _all_sessions()}
        out = []
        for sid in selection.load_added(cfg):
            item = by_id.get(sid)
            if item is None:
                item = {
                    "id": sid,
                    "name": sid,
                    "is_group": sid.endswith("@chatroom"),
                    "unread_count": 0,
                    "summary": "",
                    "last_timestamp": 0,
                    "message_count": 0,
                    "last_text": "",
                    "last_sender": "",
                }
            out.append(item)
        return out

    @app.get("/api/added")
    def api_added() -> JSONResponse:
        return _json({"sessions": _added_view()})

    @app.post("/api/added")
    def api_add_added(body: AddedSessions) -> JSONResponse:
        available = [s["id"] for s in _all_sessions()]
        selection.add_sessions(cfg, body.sessions, available)
        return _json({"sessions": _added_view()})

    @app.delete("/api/added/{session_id:path}")
    def api_remove_added(session_id: str) -> JSONResponse:
        selection.remove_session(cfg, session_id)
        return _json({"sessions": _added_view()})

    @app.get("/api/conversation")
    def api_conversation(session: str, limit: int = 200) -> JSONResponse:
        limit = max(1, min(int(limit or 200), 1000))
        sessions = _all_sessions()
        meta = next((s for s in sessions if s["id"] == session), None)
        if meta is None:
            return _error("会话不存在", "not_found", 404)
        msgs = [m for m in archive.load_messages(cfg.resolved_archive_dir) if m.get("session_id") == session]
        page = msgs[-limit:]
        return _json(
            {
                "schema": "wx-lite.conversation.v1",
                "session": {
                    "id": meta["id"],
                    "name": meta["name"],
                    "is_group": meta["is_group"],
                    "message_count": meta["message_count"],
                },
                "count": len(page),
                "has_more": len(msgs) > len(page),
                "messages": page,
            }
        )

    # ---------- scoped read-only feeds ----------

    def _binding_or_error(token: str) -> Tuple[Optional[dict], Optional[JSONResponse]]:
        b = bindings.find_by_token(cfg, token)
        if b is None:
            return None, _error("链接无效或已吊销", "not_found", 404)
        return b, None

    @app.get("/w/{token}/feed.json")
    def feed(token: str, since: Optional[str] = None, limit: int = 200, session: Optional[str] = None) -> JSONResponse:
        binding, err = _binding_or_error(token)
        if err is not None:
            return err
        assert binding is not None
        limit = max(1, min(int(limit or 200), 500))
        if session and session not in binding["sessions"]:
            return _error("该会话不在本链接的绑定范围内", "forbidden_session", 403)

        msgs = _bound_messages(cfg, binding)
        if session:
            msgs = [m for m in msgs if m.get("session_id") == session]

        if since:
            cur = archive.parse_cursor(since)
            if cur is None:
                return _error("since 游标格式错误（应为 next_cursor 原样传回）", "invalid_cursor", 400)
            candidates = _filter_after(msgs, cur)
            page = candidates[:limit]
            has_more = len(candidates) > limit
            next_cursor = archive.cursor_of(page[-1]) if page else since
        else:
            page = msgs[-limit:]
            has_more = len(msgs) > len(page)
            next_cursor = archive.cursor_of(page[-1]) if page else None

        return _json(
            _feed_envelope(cfg, binding, page, has_more=has_more, next_cursor=next_cursor)
        )

    @app.get("/w/{token}/history/{filename}")
    def history(
        token: str,
        filename: str,
        after: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> Response:
        binding, err = _binding_or_error(token)
        if err is not None:
            return err
        assert binding is not None

        if filename.endswith(".jsonl"):
            date = filename[: -len(".jsonl")]
            as_jsonl = True
        elif filename.endswith(".json"):
            date = filename[: -len(".json")]
            as_jsonl = False
        else:
            return _error("文件名应为 YYYY-MM-DD.json 或 YYYY-MM-DD.jsonl", "invalid_name", 400)
        if not _DATE_RE.match(date):
            return _error("日期格式应为 YYYY-MM-DD", "invalid_date", 400)

        msgs = _bound_messages(cfg, binding, dates=[date])
        max_limit = 5000
        lim = max_limit if limit is None else max(1, min(int(limit), max_limit))
        cur_tuple = None
        next_cursor = None
        if after:
            cur_tuple = archive.parse_cursor(after)
            if cur_tuple is None:
                return _error("after 游标格式错误", "invalid_cursor", 400)
        filtered = _filter_after(msgs, cur_tuple)
        page = filtered[:lim]
        has_more = len(filtered) > len(page)
        if page:
            next_cursor = archive.cursor_of(page[-1])

        if as_jsonl:
            body = "".join(json.dumps(m, ensure_ascii=False, separators=(",", ":")) + "\n" for m in page)
            return Response(
                content=body,
                media_type="application/x-ndjson; charset=utf-8",
                headers={"Cache-Control": "no-store"},
            )

        payload = _feed_envelope(
            cfg,
            binding,
            page,
            has_more=has_more,
            next_cursor=next_cursor,
            extra={"date": date},
        )
        return _json(payload)

    @app.get("/w/{token}/messages")
    def messages(
        token: str,
        since: Optional[str] = None,
        until: Optional[str] = None,
        after: Optional[str] = None,
        limit: int = 200,
        session: Optional[str] = None,
    ) -> JSONResponse:
        binding, err = _binding_or_error(token)
        if err is not None:
            return err
        assert binding is not None
        limit = max(1, min(int(limit or 200), 1000))
        if session and session not in binding["sessions"]:
            return _error("该会话不在本链接的绑定范围内", "forbidden_session", 403)

        tz = ZoneInfo(cfg.timezone)
        since_ts = _parse_time(since, tz)
        until_ts = _parse_time(until, tz)
        if since is not None and since_ts is None:
            return _error("since 时间格式错误（ISO 时间或 Unix 秒）", "invalid_time", 400)
        if until is not None and until_ts is None:
            return _error("until 时间格式错误（ISO 时间或 Unix 秒）", "invalid_time", 400)

        msgs = _bound_messages(cfg, binding)
        if session:
            msgs = [m for m in msgs if m.get("session_id") == session]
        if since_ts is not None:
            msgs = [m for m in msgs if int(m.get("ts") or 0) >= since_ts]
        if until_ts is not None:
            msgs = [m for m in msgs if int(m.get("ts") or 0) < until_ts]
        if after:
            cur_tuple = archive.parse_cursor(after)
            if cur_tuple is None:
                return _error("after 游标格式错误", "invalid_cursor", 400)
            msgs = _filter_after(msgs, cur_tuple)
        page = msgs[:limit]
        has_more = len(msgs) > len(page)
        next_cursor = archive.cursor_of(page[-1]) if page else after
        return _json(
            _feed_envelope(cfg, binding, page, has_more=has_more, next_cursor=next_cursor)
        )

    @app.get("/w/{token}/health.json")
    def health(token: str) -> JSONResponse:
        binding, err = _binding_or_error(token)
        if err is not None:
            return err
        assert binding is not None
        msgs = _bound_messages(cfg, binding)
        meta = archive.load_meta(cfg.resolved_archive_dir)
        return _json(
            {
                "schema": "wxfeed.health.v1",
                "project": binding["name"],
                "ok": True,
                "sessions": _sessions_payload(cfg, binding["sessions"]),
                "message_count": len(msgs),
                "last_sync_at": meta.get("last_sync_at"),
                "generated_at": _now_iso(cfg),
            }
        )

    return app
