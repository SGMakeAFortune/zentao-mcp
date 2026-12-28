# zentao-mcp

禅道 21.7.7 的 MCP（Model Context Protocol）服务器，基于 FastMCP 4.2.10 / Python 3.14 构建。
通过 OpenAPI 规范自动生成禅道 REST v1 工具，并补充 REST 未覆盖的 Web 路由工具（如"我的任务/我的 Bug"）。

## 功能

- **REST v1 工具**：由 `src/zentao_mcp/zentao-openapi.json` 经 `FastMCP.from_openapi` 生成，覆盖产品、项目、执行、需求、任务、Bug、用例等接口；Token 认证（`POST /tokens`），401 自动续期。
- **Web 路由工具**（REST v1 未覆盖，基于 Web 会话 Cookie）：
  - `getMyAssignedTasks`：获取指派给当前用户的任务列表（`my-work-task-assignedTo.json`）
  - `getMyAssignedBugs`：获取指派给当前用户的 Bug 列表（`my-work-bug-assignedTo.json`）
  - 均支持分页（`pageID` / `recTotal`）；禅道 Web 路由忽略 query 分页参数，工具内部使用路径位置参数分页。
  - 返回 `data` 已从 JSON 字符串解析为对象，含列表、`pager` 分页信息和 `todoCount` 待办统计。

## 认证机制

每个 MCP 请求通过 HTTP 头携带加密的禅道凭据：

```
Authorization: Bearer <AES-256-GCM 加密的 {"account": "...", "password": "..."}>
```

- 加密密钥由环境变量 `ZENTAO_ENCRYPTION_KEY` 提供（Base64 编码的 32 字节）。
- 服务端中间件解密后建立请求级上下文，不同账号的 REST Token 与 Web 会话相互隔离。
- Web 会话复用 `POST /tokens` 登录下发的 `zentaosid` Cookie，失效时自动重登（仅幂等方法自动重试）。

生成加密凭据（在项目根目录、已配置 `.env` 的环境下）：

```python
import json
from zentao_mcp.config import cfg
from zentao_mcp.crypto import encrypt

print(encrypt(
    json.dumps({"account": "你的账号", "password": "你的密码"}),
    cfg.encryption_key.get_secret_value(),
))
```

> 更换 `ZENTAO_ENCRYPTION_KEY` 后，旧密钥加密的凭据全部失效，需重新生成。

## 快速开始

要求：Python ≥ 3.14，[uv](https://docs.astral.sh/uv/)。

```powershell
# 1. 安装依赖
uv sync

# 2. 准备配置
Copy-Item .env.example .env
# 编辑 .env，填写 ZENTAO_BASE_URL 和 ZENTAO_ENCRYPTION_KEY（必填）

# 3. 启动服务（仅支持 HTTP 传输）
.venv\Scripts\python.exe -m zentao_mcp --transport http
```

MCP 端点：`http://<host>:19091/mcp`（Streamable HTTP）。

> 注意：请使用 `python -m zentao_mcp` 启动。`pyproject.toml` 中的控制台脚本
> `zentao-mcp` 目前指向占位函数，不会启动服务。

MCP 客户端配置示例：

```json
{
  "mcpServers": {
    "zentao": {
      "type": "streamableHttp",
      "url": "http://127.0.0.1:19091/mcp",
      "headers": {
        "Authorization": "Bearer <加密凭据>"
      }
    }
  }
}
```

## 配置项

所有变量以 `ZENTAO_` 为前缀，支持 `.env` 文件或环境变量（详见 `.env.example`）：

| 变量 | 必填 | 默认值 | 说明 |
|---|---|---|---|
| `ZENTAO_BASE_URL` | 是 | — | 禅道 REST API 地址，必须以 `/api.php/v1` 结尾 |
| `ZENTAO_ENCRYPTION_KEY` | 是 | — | AES-256-GCM 密钥，Base64 编码的 32 字节 |
| `ZENTAO_SERVER_NAME` | 否 | `zentao-mcp` | MCP 服务显示名称 |
| `ZENTAO_HOST` | 否 | `0.0.0.0` | 监听地址 |
| `ZENTAO_PORT` | 否 | `19091` | 监听端口 |
| `ZENTAO_TIMEOUT` | 否 | `15.0` | 请求禅道的超时时间（秒） |

## Docker 部署

```powershell
# 构建并启动（自动从宿主机 .env 注入配置，密钥不打进镜像）
docker compose up -d --build

# 查看日志，出现「MCP 服务器构建完成」即启动成功
docker compose logs -f zentao-mcp
```

- 镜像基于 `python:3.14-slim`，用 uv 按 `uv.lock` 锁定安装依赖，非 root 运行。
- compose 强制 `ZENTAO_HOST=0.0.0.0`，端口映射 `19091:19091`。
- 容器需能访问禅道服务器地址（`ZENTAO_BASE_URL`）。
- 拉取基础镜像走 Docker Desktop 守护进程，如需代理请在 Docker Desktop → Settings → Resources → Proxies 配置，终端环境变量对其不生效。

## 项目结构

```
src/zentao_mcp/
├── __main__.py            # 服务入口（python -m zentao_mcp）
├── server.py              # FastMCP 构建与启动、凭据中间件
├── auth.py                # REST Token 认证与请求级凭据上下文
├── web_auth.py            # Web 会话（zentaosid Cookie）管理
├── web_tools.py           # Web 路由自定义工具（我的任务/我的 Bug）
├── config.py              # pydantic-settings 配置
├── crypto.py              # AES-256-GCM 凭据加解密
└── zentao-openapi.json    # 禅道 REST v1 OpenAPI 规范
```

## 已知限制

- 仅支持 HTTP 传输：凭据认证依赖 `Authorization` 请求头，STDIO 传输会直接报错。
- Web 路由工具的分页依赖禅道路径位置参数，`orderBy` 固定为 `id_desc`（与禅道页面默认排序一致）。
- 禅道 Web 会话失效时，非幂等请求（POST/PUT/PATCH/DELETE）不会自动重放，需调用方确认业务是否已执行。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。

Copyright (c) 2026 dxdstech