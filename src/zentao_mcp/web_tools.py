"""
@File    : web_tools.py
@Author  : zhibo.yin@dxdstech.com
@Date    : 2026-12-21
@explain : 基于禅道 Web 会话的自定义 MCP 工具（REST v1 未覆盖的 Web 路由）
"""

from __future__ import annotations

import json
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from .auth import ZenTaoAuthError, get_request_credentials
from .config import Config
from .web_auth import WebSessionRegistry


def register_web_tools(mcp: FastMCP, cfg: Config) -> WebSessionRegistry:
    """在 MCP 服务器上注册基于 Web 会话认证的工具。

    Args:
        mcp: FastMCP 实例。
        cfg: 禅道服务配置。

    Returns:
        WebSessionRegistry 实例，供 MCP Server 生命周期管理。
    """
    registry = WebSessionRegistry(
        base_url=cfg.base_url,
        timeout=cfg.timeout,
    )

    @mcp.tool(
        name="getMyAssignedTasks",
        description=(
            "获取当前登录用户在禅道中被指派的任务列表"
            "（Web 路由 my-work-task-assignedTo.json），支持分页。"
            "返回 data 中包含 tasks 任务列表、pager 分页信息和 todoCount 待办统计。"
        ),
    )
    async def get_my_assigned_tasks(
        pageID: Annotated[
            int,
            Field(ge=1, description="当前页码"),
        ] = 1,
        recTotal: Annotated[
            int | None,
            Field(ge=0, description="记录总数（可选）"),
        ] = None,
    ) -> dict:
        """获取指派给当前用户的任务列表。"""
        try:
            account, password = get_request_credentials()

            manager = await registry.get_manager(
                account,
                password,
            )

            # 禅道忽略 query 分页参数，必须使用路径位置参数。
            # orderBy=id_desc：保持禅道页面默认排序。
            # recPerPage=20：使用服务端默认分页大小。
            total = recTotal if recTotal is not None else 0

            path = f"/my-work-task-assignedTo--id_desc-{total}-20-{pageID}.json"

            response = await manager.request(
                "GET",
                path,
            )

        except ZenTaoAuthError as exc:
            raise ToolError(f"禅道认证失败：{exc}") from exc

        except Exception as exc:
            # 这里只处理工具边界上的非预期异常。
            # 不输出账号密码、Cookie 或 Authorization。
            raise ToolError(f"获取禅道指派任务失败：{type(exc).__name__}") from exc

        try:
            if response.status_code != 200:
                raise ToolError(
                    f"禅道 Web 接口返回 HTTP {response.status_code}，"
                    "请检查接口权限或登录状态"
                )

            try:
                payload = response.json()
            except (ValueError, UnicodeDecodeError) as exc:
                raise ToolError("禅道 Web 接口响应不是有效 JSON") from exc

            if not isinstance(payload, dict):
                raise ToolError("禅道 Web 接口响应格式异常：预期为 JSON 对象")

            # 禅道将业务数据放在 data 字段的 JSON 字符串中。
            data = payload.get("data")

            if isinstance(data, str):
                try:
                    payload["data"] = json.loads(data)
                except ValueError:
                    # 保留原始字符串，避免改变原有响应行为。
                    pass

            return payload

        finally:
            await response.aclose()

    @mcp.tool(
        name="getMyAssignedBugs",
        description=(
            "获取当前登录用户在禅道中被指派的 Bug 列表"
            "（Web 路由 my-work-bug-assignedTo.json），支持分页。"
            "返回 data 中包含 bugs 缺陷列表、pager 分页信息和 todoCount 待办统计。"
        ),
    )
    async def get_my_assigned_bugs(
        pageID: Annotated[
            int,
            Field(ge=1, description="当前页码"),
        ] = 1,
        recTotal: Annotated[
            int | None,
            Field(ge=0, description="记录总数（可选）"),
        ] = None,
    ) -> dict:
        """获取指派给当前用户的 Bug 列表。"""
        try:
            account, password = get_request_credentials()

            manager = await registry.get_manager(
                account,
                password,
            )

            # 禅道忽略 query 分页参数，必须使用路径位置参数。
            # orderBy=id_desc：保持禅道页面默认排序。
            # recPerPage=20：使用服务端默认分页大小。
            total = recTotal if recTotal is not None else 0

            path = f"/my-work-bug-assignedTo--id_desc-{total}-20-{pageID}.json"

            response = await manager.request(
                "GET",
                path,
            )

        except ZenTaoAuthError as exc:
            raise ToolError(f"禅道认证失败：{exc}") from exc

        except Exception as exc:
            # 这里只处理工具边界上的非预期异常。
            # 不输出账号密码、Cookie 或 Authorization。
            raise ToolError(f"获取禅道指派 Bug 失败：{type(exc).__name__}") from exc

        try:
            if response.status_code != 200:
                raise ToolError(
                    f"禅道 Web 接口返回 HTTP {response.status_code}，"
                    "请检查接口权限或登录状态"
                )

            try:
                payload = response.json()
            except (ValueError, UnicodeDecodeError) as exc:
                raise ToolError("禅道 Web 接口响应不是有效 JSON") from exc

            if not isinstance(payload, dict):
                raise ToolError("禅道 Web 接口响应格式异常：预期为 JSON 对象")

            # 禅道将业务数据放在 data 字段的 JSON 字符串中。
            data = payload.get("data")

            if isinstance(data, str):
                try:
                    payload["data"] = json.loads(data)
                except ValueError:
                    # 保留原始字符串，避免改变原有响应行为。
                    pass

            return payload

        finally:
            await response.aclose()

    return registry
