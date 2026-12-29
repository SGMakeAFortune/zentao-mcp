"""
@File    : server.py
@Author  : zhibo.yin@dxdstech.com
@Date    : 2026-12-21
@explain : FastMCP 服务构建与启动
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_headers
from fastmcp.server.middleware import Middleware, MiddlewareContext
from starlette.requests import Request
from starlette.responses import JSONResponse

from .auth import (
    ZentaoTokenAuth,
    reset_request_credentials,
    set_request_credentials,
)
from .config import Config
from .crypto import decrypt
from .store import StoredIdentity, UserStore, UserStoreError
from .web_tools import register_web_tools

logger = logging.getLogger(__name__)

CREDENTIAL_HEADER = "authorization"


def _json_error(status_code: int, message: str) -> JSONResponse:
    """构造错误 JSON 响应。"""
    return JSONResponse(
        {"code": status_code, "msg": message, "data": None},
        status_code=status_code,
    )


class ZentaoCredentialsMiddleware(Middleware):
    """从 SQLite 凭据库解析 MCP 请求身份并建立请求上下文。

    支持两种 Bearer 凭据：
    1. MCP 认证 token（POST /auth/token 或 python migrate_users.py issue-token 分发）；
    2. AES-256-GCM 加密的 {"account": ..., "password": ...}（兼容旧调用方）。
    """

    def __init__(self, store: UserStore, encryption_key: str) -> None:
        self._store = store
        self._encryption_key = encryption_key

    async def on_call_tool(
        self,
        context: MiddlewareContext,
        call_next,
    ):
        """验证入站身份，并在工具执行期间设置请求上下文。"""
        try:
            headers = get_http_headers(
                include={CREDENTIAL_HEADER},
            )
        except Exception as exc:
            logger.warning("无法获取 MCP HTTP 请求头")
            raise RuntimeError(
                "当前传输方式不支持 Header 认证，请使用 HTTP 传输"
            ) from exc

        # HTTP Header 名称不区分大小写。
        authorization = ""

        for name, value in headers.items():
            if name.lower() == CREDENTIAL_HEADER:
                authorization = value or ""
                break

        if not authorization:
            raise ValueError(f"缺少请求头：{CREDENTIAL_HEADER}")

        scheme, separator, secret = authorization.partition(" ")

        if not separator or scheme.lower() != "bearer" or not secret.strip():
            raise ValueError(
                "Authorization 请求头格式错误，"
                "应使用 Bearer <token 或 encrypted_credentials>"
            )

        identity = self._resolve_identity(secret.strip())

        context_token = set_request_credentials(
            identity.account,
            identity.password,
            identity.is_admin,
        )

        try:
            return await call_next(context)
        finally:
            # 必须恢复 ContextVar，防止请求凭据污染其他请求。
            reset_request_credentials(context_token)

    def _resolve_identity(self, secret: str) -> StoredIdentity:
        """先按认证 token 解析，未命中再按加密凭据解析。"""
        try:
            identity = self._store.resolve_token(secret)
        except UserStoreError:
            logger.error("读取禅道凭据库失败")
            raise ValueError("禅道凭据库不可用") from None

        if identity is not None:
            return identity

        return self._resolve_encrypted_identity(secret)

    def _resolve_encrypted_identity(self, secret: str) -> StoredIdentity:
        """按 AES-256-GCM 加密凭据解析身份（兼容旧调用方）。"""
        try:
            plaintext = decrypt(secret, self._encryption_key)

            payload = json.loads(plaintext)

            if not isinstance(payload, dict):
                raise ValueError("凭据内容必须是 JSON 对象")

            account = payload.get("account")
            password = payload.get("password")

            if not isinstance(account, str) or not account.strip():
                raise ValueError("禅道账号不能为空")

            # 密码可选：不传时完全以凭据库为准。
            if password is not None and not isinstance(password, str):
                raise ValueError("禅道密码类型错误")

        except Exception:
            # 不输出密文、明文、账号密码或解密异常内容。
            logger.warning("MCP 请求中的凭据既不是有效 token，也无法解密为凭据")
            raise ValueError("禅道凭据无效") from None

        account = account.strip()

        try:
            identity = self._store.get_identity(account)
        except UserStoreError:
            logger.error("读取禅道凭据库失败")
            raise ValueError("禅道凭据库不可用") from None

        if identity is None:
            logger.warning("MCP 请求的禅道账号未登记")
            raise ValueError(f"禅道账号未登记：{account}，请先由管理员登记")

        # 请求头携带密码时要求与凭据库一致，避免密码过期后继续调用。
        if password and password != identity.password:
            logger.warning("MCP 请求中的禅道密码与凭据库不一致")
            raise ValueError("禅道凭据与凭据库不一致，请联系管理员更新密码")

        return identity


def register_auth_routes(
    mcp: FastMCP,
    cfg: Config,
    store: UserStore,
) -> None:
    """注册认证 token 分发与吊销的 HTTP 端点。"""

    @mcp.custom_route("/auth/token", methods=["POST"])
    async def issue_token(request: Request) -> JSONResponse:
        """用已登记账号密码换取 MCP 认证 token。

        签发的是连接本 MCP 服务的认证 token（放 Authorization: Bearer），
        不是禅道 API 的 Token；禅道 Token 由服务内部用库中该账号的密码登录换取。
        需要为指定账号签发时，用命令行：
        python migrate_users.py issue-token --account <账号>
        """
        try:
            payload = await request.json()
        except Exception:
            return _json_error(400, "请求体不是有效 JSON")

        if not isinstance(payload, dict):
            return _json_error(400, "请求体必须是 JSON 对象")

        account = payload.get("account")
        password = payload.get("password")

        if not isinstance(account, str) or not account.strip():
            return _json_error(400, "禅道账号不能为空")

        if not isinstance(password, str) or not password:
            return _json_error(400, "禅道密码不能为空")

        try:
            identity = store.get_identity(account.strip())
        except UserStoreError:
            logger.error("读取禅道凭据库失败")
            return _json_error(500, "禅道凭据库不可用")

        if identity is None or identity.password != password:
            logger.warning("认证 token 分发失败：账号或密码不正确")
            return _json_error(401, "账号或密码不正确")

        try:
            issued = store.issue_token(
                identity.account,
                int(cfg.token_ttl_hours * 3600),
            )
        except UserStoreError:
            logger.error("签发认证 token 失败")
            return _json_error(500, "签发认证 token 失败")

        if issued.expires_at:
            logger.info("已签发 MCP 认证 token，有效期 %s 秒", issued.expires_in)
        else:
            logger.info("已签发 MCP 认证 token，永不过期")

        return JSONResponse(
            {
                "code": 0,
                "msg": "ok",
                "data": {
                    "token": issued.token,
                    "account": identity.account,
                    "is_admin": identity.is_admin,
                    "expires_at": issued.expires_at,
                    "expires_in": issued.expires_in,
                    "never_expires": issued.expires_at is None,
                },
            },
            status_code=200,
        )

    @mcp.custom_route("/auth/revoke", methods=["POST"])
    async def revoke_token(request: Request) -> JSONResponse:
        """吊销请求头中携带的认证 token。"""
        authorization = request.headers.get("authorization", "")
        scheme, separator, secret = authorization.partition(" ")

        if not separator or scheme.lower() != "bearer" or not secret.strip():
            return _json_error(400, "缺少 Bearer token")

        try:
            revoked = store.revoke_token(secret.strip())
        except UserStoreError:
            logger.error("吊销认证 token 失败")
            return _json_error(500, "吊销认证 token 失败")

        if not revoked:
            return _json_error(404, "token 不存在或已失效")

        logger.info("已吊销一个认证 token")

        return JSONResponse({"code": 0, "msg": "ok", "data": {"revoked": True}})


def build_mcp(
    cfg: Config,
    http_client: httpx.AsyncClient | None = None,
) -> FastMCP:
    """加载 OpenAPI 规范并构建 MCP 服务器。

    Args:
        cfg: 禅道服务配置。
        http_client: 可选的 RESTful HTTP Client。
            如果由调用方传入，则由调用方负责关闭；
            如果未传入，则由 MCP Server 生命周期负责关闭。

    Returns:
        构建完成的 FastMCP 实例。
    """
    spec = json.loads(Path(cfg.spec_path).read_text(encoding="utf-8"))

    # 标记 HTTP Client 所有权。
    owns_http_client = http_client is None

    if http_client is None:
        auth = ZentaoTokenAuth(
            base_url=cfg.base_url,
            timeout=cfg.timeout,
        )

        http_client = httpx.AsyncClient(
            base_url=cfg.base_url,
            timeout=cfg.timeout,
            auth=auth,
        )

    # Web Session Registry 独立管理 Web Cookie。
    web_registry = None

    @asynccontextmanager
    async def app_lifespan(server) -> AsyncGenerator[dict]:
        """管理 MCP Server 级别的 HTTP 资源。"""
        logger.info("禅道 MCP 服务启动")

        try:
            yield {}
        finally:
            logger.info("正在关闭禅道 MCP 服务资源")

            if web_registry is not None:
                await web_registry.aclose()

            if owns_http_client:
                await http_client.aclose()

            logger.info("禅道 MCP 服务资源已关闭")

    try:
        # SQLite 用户凭据库（账号与密码加密存储）。
        store = UserStore(
            cfg.db_path,
            cfg.encryption_key.get_secret_value(),
        )

        mcp = FastMCP.from_openapi(
            openapi_spec=spec,
            client=http_client,
            name=cfg.server_name,
            validate_output=False,
            lifespan=app_lifespan,
        )

        mcp.add_middleware(
            ZentaoCredentialsMiddleware(
                store,
                cfg.encryption_key.get_secret_value(),
            )
        )

        # 注册 Web 内部接口工具，并保留 Registry 引用。
        web_registry = register_web_tools(mcp, cfg, store)

        # 注册认证 token 分发与吊销端点（HTTP 层，不走 MCP 工具认证）。
        register_auth_routes(mcp, cfg, store)

    except Exception as exc:
        # 构建阶段失败时，避免留下已创建的 RESTful Client。
        # 这里是同步构建函数，不能在此处直接 await 关闭。
        # 正常情况下，构建异常应由调用方处理；HTTP Client
        # 的异步清理由服务生命周期负责。
        raise RuntimeError("MCP 构建失败") from exc

    logger.info(
        "MCP 服务器构建完成: %s 个路径, base_url=%s",
        len(spec.get("paths", {})),
        cfg.base_url,
    )

    return mcp


async def inspect_registered_tools(mcp: FastMCP) -> None:
    """检查 MCP 已注册的工具。"""
    tool_get_my_assigned_tasks = await mcp.get_tool("getMyAssignedTasks")
    logger.info(f"已注册 MCP 工具：{tool_get_my_assigned_tasks}")
    tool_get_my_assigned_bugs = await mcp.get_tool("getMyAssignedBugs")
    logger.info(f"已注册 MCP 工具：{tool_get_my_assigned_bugs}")
    tool_assign_task = await mcp.get_tool("assignTask")
    logger.info(f"已注册 MCP 工具：{tool_assign_task}")
    tool_resolve_bug = await mcp.get_tool("resolveBug")
    logger.info(f"已注册 MCP 工具：{tool_resolve_bug}")
    tool_edit_task = await mcp.get_tool("editTask")
    logger.info(f"已注册 MCP 工具：{tool_edit_task}")
    tool_start_task = await mcp.get_tool("startTask")
    logger.info(f"已注册 MCP 工具：{tool_start_task}")
    tool_finish_task = await mcp.get_tool("finishTask")
    logger.info(f"已注册 MCP 工具：{tool_finish_task}")
    tool_get_my_finished_tasks = await mcp.get_tool("getMyFinishedTasks")
    logger.info(f"已注册 MCP 工具：{tool_get_my_finished_tasks}")
    tool_get_my_assigned_by_tasks = await mcp.get_tool("getMyAssignedByTasks")
    logger.info(f"已注册 MCP 工具：{tool_get_my_assigned_by_tasks}")
    tool_get_my_opened_tasks = await mcp.get_tool("getMyOpenedTasks")
    logger.info(f"已注册 MCP 工具：{tool_get_my_opened_tasks}")
    tool_get_my_resolved_bugs = await mcp.get_tool("getMyResolvedBugs")
    logger.info(f"已注册 MCP 工具：{tool_get_my_resolved_bugs}")
    tool_get_my_assigned_by_bugs = await mcp.get_tool("getMyAssignedByBugs")
    logger.info(f"已注册 MCP 工具：{tool_get_my_assigned_by_bugs}")


def run_server(
    cfg: Config,
    transport: str = "http",
) -> None:
    """启动 MCP 服务。

    当前认证方案依赖 HTTP Authorization 请求头，
    因此仅支持 HTTP 传输。
    """
    if transport != "http":
        raise ValueError(
            "当前禅道凭据认证依赖 HTTP Authorization 请求头，不支持 STDIO 传输"
        )

    mcp = build_mcp(cfg)
    asyncio.run(inspect_registered_tools(mcp))
    mcp.run(
        transport="http",
        host=cfg.host,
        port=cfg.port,
    )
