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

from .auth import (
    ZentaoTokenAuth,
    reset_request_credentials,
    set_request_credentials,
)
from .config import Config
from .crypto import decrypt
from .web_tools import register_web_tools

logger = logging.getLogger(__name__)

CREDENTIAL_HEADER = "authorization"


class ZentaoCredentialsMiddleware(Middleware):
    """获取 MCP 请求中的加密禅道凭据并建立请求上下文。"""

    def __init__(self, encryption_key: str) -> None:
        self._encryption_key = encryption_key

    async def on_call_tool(
        self,
        context: MiddlewareContext,
        call_next,
    ):
        """验证入站凭据，并在工具执行期间设置请求上下文。"""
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

        scheme, separator, encrypted_credentials = authorization.partition(" ")

        if (
            not separator
            or scheme.lower() != "bearer"
            or not encrypted_credentials.strip()
        ):
            raise ValueError(
                "Authorization 请求头格式错误，应使用 Bearer <encrypted_credentials>"
            )

        try:
            plaintext = decrypt(
                encrypted_credentials.strip(),
                self._encryption_key,
            )

            credentials = json.loads(plaintext)

            if not isinstance(credentials, dict):
                raise ValueError("凭据内容必须是 JSON 对象")

            account = credentials.get("account")
            password = credentials.get("password")

            if not isinstance(account, str) or not account.strip():
                raise ValueError("禅道账号不能为空")

            if not isinstance(password, str) or not password:
                raise ValueError("禅道密码不能为空")

        except Exception:
            # 不输出密文、明文、账号密码或解密异常内容。
            logger.warning("MCP 请求中的禅道凭据解密或校验失败")
            raise ValueError("禅道凭据无效") from None

        context_token = set_request_credentials(
            account.strip(),
            password,
        )

        try:
            return await call_next(context)
        finally:
            # 必须恢复 ContextVar，防止请求凭据污染其他请求。
            reset_request_credentials(context_token)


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
        mcp = FastMCP.from_openapi(
            openapi_spec=spec,
            client=http_client,
            name=cfg.server_name,
            validate_output=False,
            lifespan=app_lifespan,
        )

        mcp.add_middleware(
            ZentaoCredentialsMiddleware(cfg.encryption_key.get_secret_value())
        )

        # 注册 Web 内部接口工具，并保留 Registry 引用。
        web_registry = register_web_tools(mcp, cfg)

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
