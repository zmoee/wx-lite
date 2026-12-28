# wx-lite

轻量微信 4.x 消息归档 + 按会话绑定的只读 JSON 订阅，用于让 AI Agent 通过链接读取指定聊天。
只读：不修改微信数据库、不发送消息。

> Linux only（依赖本机运行的 Linux 微信 4.x 进程内存与 `db_storage` 目录）。

## 功能

- `wx-lite keys`：校验数据库密钥，缺失/失效时从运行中的微信进程内存（`/proc/<pid>/mem`）提取
- `wx-lite sync`：解密 session / contact / message / head_image（含已提交的 WAL），解析后按天写入 JSONL 归档
- `wx-lite watch`：每 N 秒检查源库变化并增量同步（按 `session:server_id` 幂等去重）
- `wx-lite serve`：管理页面 + 按绑定隔离的只读 JSON 接口
  - 左侧会话列表（添加/移除），右侧聊天记录（真实头像、图片、引用、链接、系统消息）
  - 导出订阅链接：**一个链接只绑定一个会话**，链接实时反映归档内容
- 图片：解码本地缓存的 V2 `.dat` 图片并页内放大预览（仅本地已缓存的分辨率）
- 头像：本地 `head_image.db` 缓存优先，缺失时从 `contact.db` 的 `big_head_url` 拉取并缓存

## 归档格式

`~/.local/share/wx-lite/archive/messages-YYYY-MM-DD.jsonl`，一行一条：

```json
{"id":"52673941194@chatroom:4626228126304144217","session_id":"52673941194@chatroom","session_name":"神秘の交流群","is_group":true,"server_id":"4626228126304144217","local_id":1,"ts":1798424669,"time":"2026-12-28T10:24:29+08:00","date":"2026-12-28","sender":{"wxid":"wxid_0vi3uhv6h3v622","name":"孤城学长","is_self":false},"kind":"text","text":"研点论文换域名了？","raw_type":1}
```

`kind`：`text` / `image` / `voice` / `video` / `emoji` / `quote` / `link` / `file` / `appmsg` / `card` / `location` / `system` / `other`。引用消息带 `reply_to`，链接带 `url`，图片/视频带 `media_id`。

## 快速开始（Docker，推荐）

镜像通过 GitHub Actions 构建（见 `.github/workflows/docker.yml`），产物是 workflow artifact `wx-lite-image`（`wx-lite-image.tar.gz`）。

```bash
# 1. 准备配置
mkdir -p ~/.config/wx-lite
cat > ~/.config/wx-lite/config.json <<'EOF'
{
  "db_dir": "/home/你的用户名/文档/xwechat_files/<wxid_xxx>/db_storage",
  "data_dir": "/home/你的用户名/.local/share/wx-lite",
  "keys_file": "/home/你的用户名/.config/wx-lite/keys.json",
  "host": "<本机 Tailscale IP 或 127.0.0.1>",
  "port": 8400,
  "timezone": "Asia/Shanghai"
}
EOF

# 2. 部署目录
mkdir -p ~/docker/wx-lite && cd ~/docker/wx-lite
cp /path/to/wx-lite/docker-compose.yml .
cat > .env <<EOF
WX_HOME=/home/你的用户名
WX_UID=$(id -u)
WX_GID=$(id -g)
WX_TZ=Asia/Shanghai
EOF

# 3. 导入镜像并启动（镜像由 Actions 构建后下载/传输到本机）
gunzip -c wx-lite-image.tar.gz | docker load
docker compose up -d
```

容器参数说明：

- `pid: host` + `cap_add: [SYS_PTRACE]` + `security_opt: [apparmor=unconfined]`：读取宿主机微信进程内存以提取密钥（Docker 默认 AppArmor 会拦截 `/proc/<pid>/maps` 与 `mem`）
- `network_mode: host`：直接绑定配置里的 Tailscale IP / 127.0.0.1
- 卷挂载：`文档/xwechat_files`、`.xwechat`（只读，kvcomm 用于图片密钥推导）、`.config/wx-lite`、`.local/share/wx-lite`

首次在容器里验证取密钥：

```bash
docker compose run --rm wx-lite-watch keys --force --json
```

## 本地运行（开发）

```bash
uv venv && uv pip install -e .
.venv/bin/wx-lite sync
.venv/bin/wx-lite watch --interval 5
.venv/bin/wx-lite serve
```

## 接口

管理页面：`http://<host>:8400/`

每个绑定一个令牌，所有接口只返回该绑定那个会话的消息，`Content-Type: application/json`，直接返回 JSON：

| 路径 | 说明 |
| --- | --- |
| `GET /w/<token>/feed.json?since=<cursor>&limit=200` | 最新/增量消息，返回 `next_cursor` |
| `GET /w/<token>/history/2026-12-28.json` / `.jsonl` | 某天完整记录（支持 `after`、`limit`） |
| `GET /w/<token>/messages?since=&until=&session=&after=&limit=` | 时间区间查询 |
| `GET /w/<token>/health.json` | 绑定状态 |

其它：`/avatar/{wxid}`、`/media/{media_id}`、`/video-thumb/{media_id}`。

## 已知限制

- 图片消息只解码本地缓存的 `.dat`（通常是缩略图）；原图需要微信客户端自行下载到缓存（`<id>.dat` / `<id>_h.dat`），有更高清变体时才会更清晰
- 视频只有本地缩略图
- 密钥在微信重新登录/换 key 后需重新提取（`wx-lite keys --force` 或下次同步自动）
- 管理页面没有登录鉴权，请只在可信网络（如 Tailscale）内暴露

## 许可

GPL-3.0-or-later。`wx_lite/crypto/decrypt.py`、`kdf.py`、`codec_recovery.py`、`linux_scan.py` 及 `wal.py` 的部分逻辑改编自
[chatvault-mcp](https://github.com/zmoee/chatvault-mcp)（GPL-3.0-or-later，Copyright (C) 2026 chatvault-mcp contributors）。
