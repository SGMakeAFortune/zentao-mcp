# zentao-mcp

禅道 21.7.7 的 MCP（Model Context Protocol）服务器，基于 FastMCP 4.2.10 / Python 3.14 构建。
通过 OpenAPI 规范自动生成禅道 REST v1 工具，并补充 REST 未覆盖的 Web 路由工具（如"我的任务/我的 Bug"）。

## 功能

- **REST v1 工具**：由 `zentao_mcp/zentao-openapi.json` 经 `FastMCP.from_openapi` 生成，覆盖产品、项目、执行、需求、任务、Bug、用例等接口；Token 认证（`POST /tokens`），401 自动续期。
- **Web 路由工具**（REST v1 未覆盖，基于 Web 会话 Cookie）：
  - `getMyAssignedTasks`：获取指派给当前用户的任务列表（`my-work-task-assignedTo.json`）
  - `getMyAssignedBugs`：获取指派给当前用户的 Bug 列表（`my-work-bug-assignedTo.json`）
  - 均支持分页（`pageID` / `recTotal`）；禅道 Web 路由忽略 query 分页参数，工具内部使用路径位置参数分页。
  - 返回 `data` 已从 JSON 字符串解析为对象，含列表、`pager` 分页信息和 `todoCount` 待办统计。

## 认证机制

禅道账号与密码保存在 SQLite 凭据库（默认 `data/zentao-mcp.db`）：账号名与密码都以
AES-256-GCM 加密后落库，账号名另存 SHA-256 指纹作为查询索引，库文件中不出现明文凭据。

### MCP 认证 token（推荐）

这里的 token 是**连接本 MCP 服务的认证 token**（放 `Authorization: Bearer`），
**不是禅道 API 的 Token**——禅道侧的 Token 由服务内部用凭据库里该账号的账号密码
登录禅道换取，调用方不需要也不应该自己拿禅道 Token。
token 绑定签发时的账号（`zentao_token.account_hash` → `zentao_user`），
用它调用工具时服务就取该账号的禅道凭据去访问禅道。

**有效期与更换**：token **永不过期**（返回 `expires_at` 为 `null`、`expires_in` 为 `0`）。
需要更换时重新签发即可——**签发新 token 会立即作废该账号原有的 token**；
也可以 `revoke-token` 直接吊销。想给临时 token 限时，把 `ZENTAO_TOKEN_TTL_HOURS`
设为正数（小时），或命令行加 `--ttl-hours N`。

先向服务换取 token，之后每个 MCP 请求带上它：

```powershell
# 1. 登记账号（密码交互输入不回显；加 --admin 登记为管理员）
.venv\Scripts\python.exe migrate_users.py add --account yzb

# 2. 用账号密码换取 token（默认永不过期；签发即更换，旧 token 立即作废）
curl -X POST http://127.0.0.1:19091/auth/token -H "Content-Type: application/json" -d "{\"account\":\"yzb\",\"password\":\"你的禅道密码\"}"
# 返回 {"code":0,"msg":"ok","data":{"token":"...","account":"yzb","is_admin":false,"expires_at":null,"expires_in":0,"never_expires":true}}
```

```
Authorization: Bearer <token>
```

- token 明文只在签发时返回，库中只保存 SHA-256 指纹；被吊销或被新 token 替换后立即失效。
- `POST /auth/revoke`（带 `Authorization: Bearer <token>`）吊销当前 token。
- 重新签发即更换：该账号原有 token 全部作废，只保留最新签发的那个。
- 账号未登记或密码不匹配时无法签发（返回 401）。

### 命令行签发 MCP 认证 token（可为任意已登记账号签发）

不经过 HTTP 服务，直接读凭据库为指定账号签发 MCP 认证 token，不需要该账号的密码：

```powershell
# 为指定账号签发（默认永不过期；签发即更换，旧 token 立即作废）
.venv\Scripts\python.exe migrate_users.py issue-token --account yzb

# 指定有效期（小时）；不指定则永不过期
.venv\Scripts\python.exe migrate_users.py issue-token --account yzb --ttl-hours 24

# 吊销该账号的全部 token
.venv\Scripts\python.exe migrate_users.py revoke-token --account yzb
```

- 输出包含明文 token 与过期时间；明文只显示这一次，库中只保存 SHA-256 指纹。
- 账号未登记时命令直接失败（`操作失败：账号未登记：xxx`）。

### 加密凭据（兼容旧调用方）

```
Authorization: Bearer <AES-256-GCM 加密的 {"account": "..."}>
```

- 加密密钥由环境变量 `ZENTAO_ENCRYPTION_KEY` 提供（Base64 编码的 32 字节）。
- 服务端中间件先按 token 校验，未命中再解密凭据：解密出账号后，从凭据库取该账号的
  禅道密码并建立请求级上下文；不同账号的 REST Token 与 Web 会话相互隔离。
- 请求头也可以带 `"password"`（与改造前一致的完整凭据）：此时要求与库中密码一致，
  不一致直接拒绝并提示管理员更新库中密码。
- 账号未登记时请求被拒绝，需先由管理员登记。
- Web 会话复用 `POST /tokens` 登录下发的 `zentaosid` Cookie，失效时自动重登（仅幂等方法自动重试）。

### 用户凭据库管理

```powershell
# 登记账号（密码交互输入不回显；--owner 填账号归属人中文姓名，--admin 登记为管理员）
.venv\Scripts\python.exe migrate_users.py add --account yzb --owner 张三 --admin

# 修改密码 / 设置归属人 / 设置或取消管理员 / 删除 / 列表
.venv\Scripts\python.exe migrate_users.py set-password --account yzb
.venv\Scripts\python.exe migrate_users.py set-owner --account yzb --owner 张三
.venv\Scripts\python.exe migrate_users.py set-admin --account yzb --off
.venv\Scripts\python.exe migrate_users.py delete --account yzb
.venv\Scripts\python.exe migrate_users.py list
```

- `zentao_user.owner` 是「账号归属人」（中文姓名）：登记时用 `--owner` 填写，事后用 `set-owner` 修改，`list` 会显示。
  已有库打开时自动补这一列（`ALTER TABLE ... ADD COLUMN owner`），旧记录该列为空串。

### 管理员查询他人数据

管理员的 7 个列表工具（`getMyAssignedTasks`、`getMyAssignedBugs`、
`getMyFinishedTasks`、`getMyOpenedTasks`、`getMyAssignedByTasks`、
`getMyResolvedBugs`、`getMyAssignedByBugs`）支持两个可选参数，**二者只能传一个**：

| 参数 | 说明 | 例子 |
|---|---|---|
| `account` | 禅道账号 | `account="XXX"` |
| `owner` | 账号归属人（中文姓名），按 `zentao_user.owner` 匹配 | `owner="XXX"` |

都留空则查自己；传了就改用**对方凭据**查询其数据。非管理员传他人会被拒绝。
`owner` 匹配到多个账号时会报错并列出候选账号（改用 `account` 指定）；
匹配不到时报「没有归属人为「xxx」的已登记账号」。
写操作类工具（`assignTask`、`editTask`、`startTask`、`finishTask`、`resolveBug`）不支持代他人执行。

生成加密身份（在项目根目录、已配置 `.env` 的环境下）：

```python
import json
from zentao_mcp.config import cfg
from zentao_mcp.crypto import encrypt

print(encrypt(
    json.dumps({"account": "你的账号"}),
    cfg.encryption_key.get_secret_value(),
))
```

> 更换 `ZENTAO_ENCRYPTION_KEY` 后，旧密钥加密的请求头与库内凭据全部失效，
> 需重新生成请求头并重新登记账号。

## 快速开始

要求：Python ≥ 3.14，[uv](https://docs.astral.sh/uv/)。

```powershell
# 1. 安装依赖
uv sync

# 2. 准备配置
Copy-Item .env.example .env
# 编辑 .env，填写 ZENTAO_BASE_URL 和 ZENTAO_ENCRYPTION_KEY（必填）

# 3. 启动服务（仅支持 HTTP 传输）
.venv\Scripts\python.exe main.py --transport http
```

MCP 端点：`http://<host>:19091/mcp`（Streamable HTTP）。

> 注意：请使用 `python main.py` 启动。`pyproject.toml` 中的控制台脚本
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
| `ZENTAO_DB_PATH` | 否 | `database/zentao-mcp.db` | SQLite 用户凭据库文件路径（账号与密码加密存储） |
| `ZENTAO_TOKEN_TTL_HOURS` | 否 | `0` | MCP 认证 token 有效期（小时），`0` 表示永不过期 |

## Docker 部署

```powershell
# 构建并启动（自动从宿主机 .env 注入配置，密钥不打进镜像）
docker compose up -d --build

# 查看日志，出现「MCP 服务器构建完成」即启动成功
docker compose logs -f zentao-mcp
```

- 镜像基于 `python:3.14-slim`，用 uv 按 `uv.lock` 锁定安装依赖；工作目录 `/app`，
  入口为 `python main.py --transport http`（`zentao_mcp/` 包与 `main.py`、`migrate_users.py` 一并复制进镜像）。
- compose 强制 `ZENTAO_HOST=0.0.0.0`，端口映射 `19091:19091`。
- SQLite 凭据库默认在容器内 `/app/data/zentao-mcp.db`，compose 已把 `./data` 挂到
  `/app/data`，重建容器不丢账号；宿主机可用同一 `data/` 目录执行 `python migrate_users.py` 管理账号，
  也可在容器内签发 token：`docker compose exec zentao-mcp python migrate_users.py issue-token --account <账号>`。
- 容器需能访问禅道服务器地址（`ZENTAO_BASE_URL`）。
- 拉取基础镜像走 Docker Desktop 守护进程，如需代理请在 Docker Desktop → Settings → Resources → Proxies 配置，终端环境变量对其不生效。

## 项目结构

```
.
├── main.py                  # 服务入口（python main.py）
├── migrate_users.py         # 凭据库管理命令行（登记/改密/管理员/token/中文名）
└── zentao_mcp/
    ├── server.py            # FastMCP 构建与启动、凭据中间件、token 端点
    ├── auth.py              # REST Token 认证与请求级凭据上下文
    ├── web_auth.py          # Web 会话（zentaosid Cookie）管理
    ├── web_tools.py         # Web 路由自定义工具（我的任务/我的 Bug）
    ├── store.py             # SQLite 凭据库（加密账号密码 + 管理员标记 + token + 中文名字典）
    ├── config.py            # pydantic-settings 配置
    ├── crypto.py            # AES-256-GCM 凭据加解密
    └── zentao-openapi.json  # 禅道 REST v1 OpenAPI 规范
```

## 已知限制

- 仅支持 HTTP 传输：凭据认证依赖 `Authorization` 请求头，STDIO 传输会直接报错。
- Web 路由工具的分页依赖禅道路径位置参数，`orderBy` 固定为 `id_desc`（与禅道页面默认排序一致）。
- 禅道 Web 会话失效时，非幂等请求（POST/PUT/PATCH/DELETE）不会自动重放，需调用方确认业务是否已执行。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。

Copyright (c) 2026 dxdstech