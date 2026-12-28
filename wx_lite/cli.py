"""Command line interface for wx-lite."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Optional

from wx_lite import __version__
from wx_lite.config import Config, load_config
from wx_lite.service import source_fingerprint, sync_once


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_sync(cfg: Config, args: argparse.Namespace) -> int:
    try:
        stats = sync_once(cfg, force_keys=args.force_keys)
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"同步失败: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _print_json(stats)
    else:
        print(
            f"同步完成: 共 {stats['total']} 条消息（新增 {stats['added']}，更新 {stats['updated']}），"
            f"{stats['sessions']} 个会话，{len(stats['days'])} 天"
        )
    return 0


def cmd_keys(cfg: Config, args: argparse.Namespace) -> int:
    from wx_lite.keys import ensure_keys

    try:
        keys = ensure_keys(cfg, force_extract=args.force, timeout=args.timeout)
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"取密钥失败: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _print_json({"ok": True, "dbs": sorted(keys.keys()), "count": len(keys)})
    else:
        print(f"密钥有效: {len(keys)}/{len(keys)} 个核心数据库")
        for rel in sorted(keys):
            print(f"  {rel}")
    return 0


def cmd_serve(cfg: Config, args: argparse.Namespace) -> int:
    import uvicorn

    from wx_lite.server import create_app

    host = args.host or cfg.host
    port = int(args.port or cfg.port)
    print(f"wx-lite 管理页面: http://{host}:{port}/")
    uvicorn.run(create_app(cfg), host=host, port=port, log_level="info")
    return 0


def cmd_watch(cfg: Config, args: argparse.Namespace) -> int:
    interval = max(1.0, float(args.interval))
    last_fp: Optional[dict] = None
    print(f"wx-lite watch: 每 {interval:g}s 检查 {cfg.db_dir}（Ctrl+C 退出）")
    while True:
        fp = source_fingerprint(cfg.db_dir)
        if fp != last_fp:
            try:
                stats = sync_once(cfg, force_keys=False)
                print(
                    f"[{time.strftime('%H:%M:%S')}] 同步: 新增 {stats['added']}，更新 {stats['updated']}，"
                    f"共 {stats['total']} 条",
                    flush=True,
                )
                last_fp = fp
            except SystemExit as exc:
                print(f"[{time.strftime('%H:%M:%S')}] {exc}", file=sys.stderr, flush=True)
                time.sleep(min(interval * 5, 30))
                continue
            except Exception as exc:  # noqa: BLE001
                print(f"[{time.strftime('%H:%M:%S')}] 同步失败: {exc}", file=sys.stderr, flush=True)
                time.sleep(min(interval * 5, 30))
                continue
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\n已退出")
            return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wx-lite", description="轻量微信消息归档 + JSON 订阅")
    p.add_argument("--version", action="version", version=f"wx-lite {__version__}")
    p.add_argument("-c", "--config", type=Path, default=None, help="配置文件路径（默认 ~/.config/wx-lite/config.json）")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("keys", help="校验密钥，缺失时从微信进程内存提取")
    sp.add_argument("--force", action="store_true", help="强制重新提取")
    sp.add_argument("--timeout", type=int, default=90)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_keys)

    sp = sub.add_parser("sync", help="解密并同步到 JSON 归档")
    sp.add_argument("--force-keys", action="store_true", help="强制重新从微信进程提取密钥")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_sync)

    sp = sub.add_parser("watch", help="持续监听 DB 变化并增量同步")
    sp.add_argument("--interval", type=float, default=5.0, help="轮询间隔秒数（默认 5）")
    sp.set_defaults(func=cmd_watch)

    sp = sub.add_parser("serve", help="启动管理页面和 JSON 订阅接口")
    sp.add_argument("--host", default=None, help=f"监听地址（默认 {Config.__dataclass_fields__['host'].default}）")
    sp.add_argument("--port", type=int, default=None, help="监听端口（默认 8400）")
    sp.set_defaults(func=cmd_serve)
    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    return int(args.func(cfg, args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
