"""
@File    : web_tools.py
@Author  : zhibo.yin@dxdstech.com
@Date    : 2026-12-21
@explain : 基于禅道 Web 会话的自定义 MCP 工具（REST v1 未覆盖的 Web 路由）
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated
from uuid import uuid4

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from .auth import ZenTaoAuthError, get_request_credentials, get_request_identity
from .config import Config
from .store import UserStore, UserStoreError
from .web_auth import WebSessionRegistry, web_root_url


def _form_str(value: object) -> str:
    """把 REST 字段值转成禅道表单可提交的字符串。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float):
        return format(value, "g")
    if isinstance(value, dict):
        return str(value.get("account") or "")
    if isinstance(value, list):
        return ",".join(_form_str(item) for item in value)
    return str(value)


def _to_form_datetime(value: object) -> str:
    """把禅道返回的时间转成编辑表单提交的本地时间字符串。

    REST 接口返回 ISO 8601（如 2026-12-28T06:54:58Z），而禅道编辑页的
    lastEditedDate 隐藏字段是本地时间 YYYY-MM-DD HH:MM:SS。
    无法解析时原样返回，避免丢失原始值。
    """
    if value is None:
        return ""

    text = str(value).strip()

    if not text:
        return ""

    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text

    if parsed.tzinfo is not None:
        parsed = parsed.astimezone()

    return parsed.strftime("%Y-%m-%d %H:%M:%S")


def register_web_tools(
    mcp: FastMCP,
    cfg: Config,
    store: UserStore,
) -> WebSessionRegistry:
    """在 MCP 服务器上注册基于 Web 会话认证的工具。

    Args:
        mcp: FastMCP 实例。
        cfg: 禅道服务配置。
        store: SQLite 用户凭据库，管理员查询他人数据时用于解析对方凭据。

    Returns:
        WebSessionRegistry 实例，供 MCP Server 生命周期管理。
    """
    registry = WebSessionRegistry(
        base_url=cfg.base_url,
        timeout=cfg.timeout,
    )

    def resolve_credentials(
        account: str | None,
        owner: str | None,
    ) -> tuple[str, str]:
        """解析本次查询使用的禅道凭据。

        不指定 account/owner 或指定当前登录账号时，使用当前请求身份；
        管理员可用 account（禅道账号）或 owner（归属人中文姓名）指定其他
        已登记账号，使用对方凭据查询。
        """
        identity = get_request_identity()

        account_text = account.strip() if isinstance(account, str) else ""
        owner_text = owner.strip() if isinstance(owner, str) else ""

        if account_text and owner_text:
            raise ToolError("account 与 owner 只能指定一个")

        if owner_text:
            if not identity.is_admin:
                raise ToolError("只有管理员可以查询其他用户的禅道数据")

            try:
                matches = store.find_identities_by_owner(owner_text)
            except UserStoreError as exc:
                raise ToolError("读取禅道凭据库失败，请联系管理员") from exc

            if not matches:
                raise ToolError(f"没有归属人为「{owner_text}」的已登记账号")

            if len(matches) > 1:
                accounts = "、".join(item.account for item in matches)
                raise ToolError(
                    f"归属人「{owner_text}」对应多个账号：{accounts}，"
                    "请改用 account 指定"
                )

            return matches[0].account, matches[0].password

        if not account_text:
            return identity.account, identity.password

        if account_text == identity.account:
            return identity.account, identity.password

        if not identity.is_admin:
            raise ToolError("只有管理员可以查询其他用户的禅道数据")

        try:
            stored = store.get_identity(account_text)
        except UserStoreError as exc:
            raise ToolError("读取禅道凭据库失败，请联系管理员") from exc

        if stored is None:
            raise ToolError(f"禅道账号未登记：{account_text}")

        return stored.account, stored.password

    async def fetch_web_list(
        path: str,
        action: str,
        account: str | None = None,
        owner: str | None = None,
    ) -> dict:
        """请求禅道 Web 列表路由并解析 data 字段。

        Args:
            path: 禅道 Web 列表路由。
            action: 失败提示中的动作名称。
            account: 可选的目标禅道账号，仅管理员可指定他人。
            owner: 可选的目标账号归属人（中文姓名），仅管理员可指定他人。
        """
        try:
            target_account, target_password = resolve_credentials(account, owner)

            manager = await registry.get_manager(
                target_account,
                target_password,
            )

            response = await manager.request("GET", path)

        except ToolError:
            raise

        except ZenTaoAuthError as exc:
            raise ToolError(f"禅道认证失败：{exc}") from exc

        except Exception as exc:
            raise ToolError(f"{action}失败：{type(exc).__name__}") from exc

        try:
            if response.status_code != 200:
                raise ToolError(
                    f"禅道 Web 接口返回 HTTP {response.status_code}，"
                    "请检查接口权限或登录状态"
                )

            try:
                payload = response.json()
            except ValueError:
                raise ToolError("禅道 Web 接口响应不是有效 JSON")
            except UnicodeDecodeError:
                raise ToolError("禅道 Web 接口响应不是有效 JSON")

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
        account: Annotated[
            str | None,
            Field(
                description="要查询的禅道账号，留空为当前登录账号；仅管理员可指定他人"
            ),
        ] = None,
        owner: Annotated[
            str | None,
            Field(
                description=(
                    "要查询的账号归属人（中文姓名），与 account 只能传一个；"
                    "仅管理员可指定他人"
                )
            ),
        ] = None,
    ) -> dict:
        """获取指派给当前用户的任务列表。"""
        # 禅道忽略 query 分页参数，必须使用路径位置参数。
        # orderBy=id_desc：保持禅道页面默认排序。
        # recPerPage=20：使用服务端默认分页大小。
        total = recTotal if recTotal is not None else 0
        path = f"/my-work-task-assignedTo--id_desc-{total}-20-{pageID}.json"
        return await fetch_web_list(path, "获取禅道指派任务", account, owner)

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
        account: Annotated[
            str | None,
            Field(
                description="要查询的禅道账号，留空为当前登录账号；仅管理员可指定他人"
            ),
        ] = None,
        owner: Annotated[
            str | None,
            Field(
                description=(
                    "要查询的账号归属人（中文姓名），与 account 只能传一个；"
                    "仅管理员可指定他人"
                )
            ),
        ] = None,
    ) -> dict:
        """获取指派给当前用户的 Bug 列表。"""
        # 禅道忽略 query 分页参数，必须使用路径位置参数。
        # orderBy=id_desc：保持禅道页面默认排序。
        # recPerPage=20：使用服务端默认分页大小。
        total = recTotal if recTotal is not None else 0
        path = f"/my-work-bug-assignedTo--id_desc-{total}-20-{pageID}.json"
        return await fetch_web_list(path, "获取禅道指派 Bug", account, owner)

    @mcp.tool(
        name="assignTask",
        description=(
            "指派禅道任务（Web 路由 task-assignTo-<execution>-<task>.json，"
            "multipart/form-data）。必填 taskID、executionID、assignedTo（账号）；"
            "left 为预计剩余工时，comment 为备注。返回禅道 Web 接口的原始 JSON 响应。"
        ),
    )
    async def assign_task(
        taskID: Annotated[int, Field(ge=1, description="任务 ID")],
        executionID: Annotated[int, Field(ge=1, description="执行（迭代）ID")],
        assignedTo: Annotated[
            str, Field(min_length=1, description="指派给（账号），如 yzb")
        ],
        left: Annotated[float, Field(ge=0, description="预计剩余工时")] = 0,
        comment: Annotated[str, Field(description="指派备注")] = "",
    ) -> dict:
        """指派禅道任务。"""
        try:
            account, password = get_request_credentials()

            manager = await registry.get_manager(
                account,
                password,
            )

            root = web_root_url(cfg.base_url)

            # 禅道 ZUI 弹窗表单的随机 uid，与页面提交保持一致。
            uid = uuid4().hex[:13]

            path = f"/task-assignTo-{executionID}-{taskID}.json"

            response = await manager.request(
                "POST",
                path,
                files={
                    "assignedTo": (None, assignedTo),
                    "left": (None, format(left, "g")),
                    "comment": (None, comment),
                    "uid": (None, uid),
                },
                headers={
                    "Accept": "*/*",
                    "Origin": root,
                    "Referer": f"{root}/my.html",
                    "X-Requested-With": "XMLHttpRequest",
                    "X-ZUI-Modal": "true",
                },
            )

        except ZenTaoAuthError as exc:
            raise ToolError(f"禅道认证失败：{exc}") from exc

        except Exception as exc:
            # 这里只处理工具边界上的非预期异常。
            # 不输出账号密码、Cookie 或 Authorization。
            raise ToolError(f"指派禅道任务失败：{type(exc).__name__}") from exc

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

            if isinstance(payload, dict):
                return payload

            return {"data": payload}

        finally:
            await response.aclose()

    @mcp.tool(
        name="resolveBug",
        description=(
            "解决禅道 Bug（Web 路由 bug-resolve-<bugID>.json，multipart/form-data）。"
            "必填 bugID；resolution 默认 fixed，resolvedBuild/buildExecution 为解决版本，"
            "assignedTo 为指派给（账号），resolvedDate 默认当前时间（YYYY-MM-DD HH:MM），"
            "comment 为富文本备注。返回禅道 Web 接口的原始 JSON 响应。"
        ),
    )
    async def resolve_bug(
        bugID: Annotated[int, Field(ge=1, description="Bug ID")],
        resolution: Annotated[
            str, Field(min_length=1, description="解决方案，如 fixed")
        ] = "fixed",
        resolvedBuild: Annotated[str, Field(description="解决版本（build ID）")] = "",
        buildExecution: Annotated[
            int, Field(ge=0, description="解决版本所属执行 ID")
        ] = 0,
        assignedTo: Annotated[str, Field(description="指派给（账号）")] = "",
        resolvedDate: Annotated[
            str, Field(description="解决日期，格式 YYYY-MM-DD HH:MM，默认当前时间")
        ] = "",
        comment: Annotated[str, Field(description="解决备注（富文本 HTML）")] = "",
        duplicateBug: Annotated[str, Field(description="重复 Bug 的 ID")] = "",
        buildName: Annotated[str, Field(description="版本名称")] = "",
    ) -> dict:
        """解决禅道 Bug。"""
        try:
            account, password = get_request_credentials()

            manager = await registry.get_manager(
                account,
                password,
            )

            root = web_root_url(cfg.base_url)

            # 禅道 ZUI 弹窗表单的随机 uid，与页面提交保持一致。
            uid = uuid4().hex[:13]

            if not resolvedDate:
                resolvedDate = datetime.now().strftime("%Y-%m-%d %H:%M")

            path = f"/bug-resolve-{bugID}.json"

            response = await manager.request(
                "POST",
                path,
                files={
                    "resolution": (None, resolution),
                    "duplicateBug": (None, duplicateBug),
                    "buildExecution": (None, str(buildExecution)),
                    "resolvedBuild": (None, str(resolvedBuild)),
                    "buildName": (None, buildName),
                    "resolvedDate": (None, resolvedDate),
                    "assignedTo": (None, assignedTo),
                    # 页面固定带一个空附件占位，保持与抓包一致。
                    "files[]": ("", b"", "application/octet-stream"),
                    "comment": (None, comment),
                    "uid": (None, uid),
                },
                headers={
                    "Accept": "*/*",
                    "Origin": root,
                    "Referer": f"{root}/my.html",
                    "X-Requested-With": "XMLHttpRequest",
                    "X-ZUI-Modal": "true",
                },
            )

        except ZenTaoAuthError as exc:
            raise ToolError(f"禅道认证失败：{exc}") from exc

        except Exception as exc:
            # 这里只处理工具边界上的非预期异常。
            # 不输出账号密码、Cookie 或 Authorization。
            raise ToolError(f"解决禅道 Bug 失败：{type(exc).__name__}") from exc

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

            if isinstance(payload, dict):
                return payload

            return {"data": payload}

        finally:
            await response.aclose()

    @mcp.tool(
        name="editTask",
        description=(
            "修改禅道任务（Web 路由 task-edit-<taskID>.html?zin=1，multipart/form-data）。"
            "只需传要改的字段，其余字段自动取当前任务值补齐（禅道编辑表单是全量提交，"
            "字段集合与提交顺序与编辑页一致，lastEditedDate 取任务当前值回传）。"
            "常用字段：name、assignedTo、type、status、pri、estimate、consumed、left、"
            "estStarted、deadline、desc、keywords、module、parent、execution、color、openedBuild。"
            "返回禅道 Web 接口的原始 JSON 响应。"
        ),
    )
    async def edit_task(
        taskID: Annotated[int, Field(ge=1, description="任务 ID")],
        name: Annotated[str | None, Field(description="任务名称")] = None,
        assignedTo: Annotated[str | None, Field(description="指派给（账号）")] = None,
        type: Annotated[str | None, Field(description="任务类型，如 devel")] = None,
        status: Annotated[
            str | None, Field(description="任务状态，如 wait/doing/done")
        ] = None,
        pri: Annotated[int | None, Field(description="优先级 1-4")] = None,
        estimate: Annotated[float | None, Field(description="预计工时")] = None,
        consumed: Annotated[float | None, Field(description="已消耗工时")] = None,
        left: Annotated[float | None, Field(description="预计剩余工时")] = None,
        estStarted: Annotated[
            str | None, Field(description="预计开始日期 YYYY-MM-DD")
        ] = None,
        deadline: Annotated[
            str | None, Field(description="截止日期 YYYY-MM-DD")
        ] = None,
        desc: Annotated[str | None, Field(description="任务描述")] = None,
        keywords: Annotated[str | None, Field(description="关键词")] = None,
        module: Annotated[int | None, Field(description="所属模块 ID")] = None,
        parent: Annotated[int | None, Field(description="父任务 ID")] = None,
        execution: Annotated[int | None, Field(description="所属执行 ID")] = None,
        color: Annotated[str | None, Field(description="颜色")] = None,
        openedBuild: Annotated[str | None, Field(description="影响版本")] = None,
    ) -> dict:
        """修改禅道任务。"""
        try:
            account, password = get_request_credentials()

            manager = await registry.get_manager(
                account,
                password,
            )

            root = web_root_url(cfg.base_url)

            # 1. 读取当前任务，作为全量表单的底稿。
            current_resp = await manager.request("GET", f"/api.php/v1/tasks/{taskID}")
            try:
                if current_resp.status_code != 200:
                    raise ToolError(
                        f"读取任务 {taskID} 失败：HTTP {current_resp.status_code}"
                    )

                try:
                    task = current_resp.json()
                except (ValueError, UnicodeDecodeError) as exc:
                    raise ToolError("读取任务的响应不是有效 JSON") from exc
            finally:
                await current_resp.aclose()

            if not isinstance(task, dict):
                raise ToolError("读取任务的响应格式异常")

            # 2. 当前值 + 传入值合并（未传的字段保持原值）。
            fields: dict[str, object] = {
                "name": task.get("name", ""),
                "color": task.get("color", ""),
                "desc": task.get("desc", ""),
                "story": task.get("story") or "",
                "execution": task.get("execution", ""),
                "module": task.get("module", ""),
                "parent": task.get("parent", ""),
                # 串行/并行模式：REST 可能返回空串，编辑页默认提交 single。
                "mode": task.get("mode") or "single",
                "system": task.get("system", ""),
                "menuDesc": task.get("menuDesc", ""),
                "menuId": task.get("menuId", ""),
                "assignedTo": task.get("assignedTo", ""),
                "type": task.get("type", ""),
                "status": task.get("status", ""),
                "pri": task.get("pri", ""),
                "keywords": task.get("keywords", ""),
                "estStarted": task.get("estStarted", ""),
                "deadline": task.get("deadline", ""),
                "estimate": task.get("estimate", ""),
                "consumed": task.get("consumed", ""),
                "left": task.get("left", ""),
                "realStarted": task.get("realStarted", ""),
                "finishedBy": task.get("finishedBy", ""),
                "finishedDate": task.get("finishedDate", ""),
                "canceledBy": task.get("canceledBy", ""),
                "canceledDate": task.get("canceledDate", ""),
                "closedBy": task.get("closedBy", ""),
                "closedReason": task.get("closedReason", ""),
                "closedDate": task.get("closedDate", ""),
                "openedBuild[]": task.get("openedBuild", ""),
            }

            overrides: dict[str, object] = {
                "name": name,
                "assignedTo": assignedTo,
                "type": type,
                "status": status,
                "pri": pri,
                "estimate": estimate,
                "consumed": consumed,
                "left": left,
                "estStarted": estStarted,
                "deadline": deadline,
                "desc": desc,
                "keywords": keywords,
                "module": module,
                "parent": parent,
                "execution": execution,
                "color": color,
                "openedBuild[]": openedBuild,
            }

            for key, value in overrides.items():
                if value is not None:
                    fields[key] = value

            # 组装 multipart 表单。字段集合与顺序对齐禅道编辑页实际提交的表单：
            # name/color/desc → uid → story → files[] → lastEditedDate
            # → 任务字段 → keywords → mailto[]/contactList/team[n]
            # → 工时与日期 → openedBuild[]。
            files: list[tuple[str, tuple]] = []

            for key in ("name", "color", "desc"):
                files.append((key, (None, _form_str(fields[key]))))

            # uid：禅道前端为本次提交生成的随机标识。
            files.append(("uid", (None, uuid4().hex[:13])))

            files.append(("story", (None, _form_str(fields["story"]))))
            # 编辑页总是携带一个空的 files[] 文件字段。
            files.append(("files[]", ("", b"", "application/octet-stream")))

            # lastEditedDate 是编辑页回传的任务当前最后编辑时间（本地时间），
            # REST 返回 ISO UTC，需要转换；取不到时退回当前时间。
            last_edited_date = _to_form_datetime(task.get("lastEditedDate"))
            if not last_edited_date:
                last_edited_date = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            files.append(("lastEditedDate", (None, last_edited_date)))

            for key in (
                "execution",
                "module",
                "parent",
                "mode",
                "system",
                "menuDesc",
                "menuId",
                "assignedTo",
                "type",
                "status",
                "pri",
                "keywords",
            ):
                files.append((key, (None, _form_str(fields[key]))))

            # 抄送人从任务当前值回填，避免全量表单把它清空。
            mailto = task.get("mailto")
            mailto_accounts = (
                [str(item) for item in mailto if item]
                if isinstance(mailto, list)
                else []
            )

            if mailto_accounts:
                for mail_account in mailto_accounts:
                    files.append(("mailto[]", (None, mail_account)))
            else:
                files.append(("mailto[]", (None, "")))

            files.append(("contactList", (None, _form_str(task.get("contactList")))))

            # 团队成员：任务返回列表时回填，否则按页面默认提交 3 组空值。
            team = task.get("team")
            team_rows = team if isinstance(team, list) else []

            if team_rows:
                for idx, member in enumerate(team_rows, start=1):
                    if not isinstance(member, dict):
                        continue
                    files.append(
                        (f"team[{idx}]", (None, _form_str(member.get("account"))))
                    )
                    files.append(
                        (
                            f"teamEstimate[{idx}]",
                            (None, _form_str(member.get("estimate"))),
                        )
                    )
                    files.append(
                        (f"teamSource[{idx}]", (None, _form_str(member.get("source"))))
                    )
            else:
                for idx in (1, 2, 3):
                    files.append((f"team[{idx}]", (None, "")))
                    files.append((f"teamEstimate[{idx}]", (None, "")))
                    files.append((f"teamSource[{idx}]", (None, "")))

            for key in (
                "estStarted",
                "deadline",
                "estimate",
                "consumed",
                "left",
                "realStarted",
                "finishedBy",
                "finishedDate",
                "canceledBy",
                "canceledDate",
                "closedBy",
                "closedReason",
                "closedDate",
                "openedBuild[]",
            ):
                files.append((key, (None, _form_str(fields[key]))))

            response = await manager.request(
                "POST",
                f"/task-edit-{taskID}.json",
                params={"zin": "1"},
                files=files,
                headers={
                    "Accept": "*/*",
                    "Origin": root,
                    "Referer": f"{root}/task-edit-{taskID}.html",
                    "X-Requested-With": "XMLHttpRequest",
                },
            )

        except ToolError:
            raise

        except ZenTaoAuthError as exc:
            raise ToolError(f"禅道认证失败：{exc}") from exc

        except Exception as exc:
            # 这里只处理工具边界上的非预期异常。
            # 不输出账号密码、Cookie 或 Authorization。
            raise ToolError(f"修改禅道任务失败：{type(exc).__name__}") from exc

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

            if isinstance(payload, dict):
                return payload

            return {"data": payload}

        finally:
            await response.aclose()

    @mcp.tool(
        name="finishTask",
        description=(
            "完成任务（Web 路由 task-finish-<taskID>.json，multipart/form-data）。"
            "必填 taskID；currentConsumed 为本次消耗工时，realStarted 为实际开始时间"
            "（YYYY-MM-DD HH:MM:SS，留空取任务当前值），finishedDate 为完成时间"
            "（YYYY-MM-DD HH:MM，留空取当前时间），comment 为富文本备注。"
            "返回禅道 Web 接口的原始 JSON 响应。"
        ),
    )
    async def finish_task(
        taskID: Annotated[int, Field(ge=1, description="任务 ID")],
        currentConsumed: Annotated[float, Field(ge=0, description="本次消耗工时")] = 0,
        realStarted: Annotated[
            str, Field(description="实际开始时间 YYYY-MM-DD HH:MM:SS，留空取任务当前值")
        ] = "",
        finishedDate: Annotated[
            str, Field(description="完成时间 YYYY-MM-DD HH:MM，留空取当前时间")
        ] = "",
        comment: Annotated[str, Field(description="完成备注（富文本 HTML）")] = "",
    ) -> dict:
        """完成禅道任务。"""
        try:
            account, password = get_request_credentials()

            manager = await registry.get_manager(
                account,
                password,
            )

            root = web_root_url(cfg.base_url)

            # 缺省值：realStarted 取任务当前值，finishedDate 取当前时间。
            if not realStarted:
                current_resp = await manager.request(
                    "GET", f"/api.php/v1/tasks/{taskID}"
                )
                try:
                    if current_resp.status_code != 200:
                        raise ToolError(
                            f"读取任务 {taskID} 失败：HTTP {current_resp.status_code}"
                        )

                    try:
                        task = current_resp.json()
                    except ValueError:
                        raise ToolError("读取任务的响应不是有效 JSON")
                    except UnicodeDecodeError:
                        raise ToolError("读取任务的响应不是有效 JSON")
                finally:
                    await current_resp.aclose()

                if isinstance(task, dict):
                    realStarted = _form_str(task.get("realStarted"))

            if not realStarted:
                realStarted = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            if not finishedDate:
                finishedDate = datetime.now().strftime("%Y-%m-%d %H:%M")

            response = await manager.request(
                "POST",
                f"/task-finish-{taskID}.json",
                files={
                    "currentConsumed": (None, format(currentConsumed, "g")),
                    "realStarted": (None, realStarted),
                    "finishedDate": (None, finishedDate),
                    # 页面固定带一个空附件占位，保持与抓包一致。
                    "files[]": ("", b"", "application/octet-stream"),
                    "comment": (None, comment),
                    "uid": (None, uuid4().hex[:13]),
                },
                headers={
                    "Accept": "*/*",
                    "Origin": root,
                    "Referer": f"{root}/my.html",
                    "X-Requested-With": "XMLHttpRequest",
                    "X-ZUI-Modal": "true",
                },
            )

        except ToolError:
            raise

        except ZenTaoAuthError as exc:
            raise ToolError(f"禅道认证失败：{exc}") from exc

        except Exception as exc:
            # 这里只处理工具边界上的非预期异常。
            # 不输出账号密码、Cookie 或 Authorization。
            raise ToolError(f"完成禅道任务失败：{type(exc).__name__}") from exc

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

            if isinstance(payload, dict):
                return payload

            return {"data": payload}

        finally:
            await response.aclose()

    @mcp.tool(
        name="startTask",
        description=(
            "开始任务（Web 路由 task-start-<taskID>.json，multipart/form-data）。"
            "必填 taskID；assignedTo 留空取任务当前指派，realStarted 为实际开始时间"
            "（YYYY-MM-DD HH:MM，留空取当前时间），consumed 为已消耗工时，"
            "left 为预计剩余工时（留空取任务当前值），comment 为备注。"
            "返回禅道 Web 接口的原始 JSON 响应。"
        ),
    )
    async def start_task(
        taskID: Annotated[int, Field(ge=1, description="任务 ID")],
        assignedTo: Annotated[
            str, Field(description="指派给（账号），留空取任务当前指派")
        ] = "",
        realStarted: Annotated[
            str, Field(description="实际开始时间 YYYY-MM-DD HH:MM，留空取当前时间")
        ] = "",
        consumed: Annotated[float, Field(ge=0, description="已消耗工时")] = 0,
        left: Annotated[
            float | None, Field(description="预计剩余工时，留空取任务当前值")
        ] = None,
        comment: Annotated[str, Field(description="备注")] = "",
    ) -> dict:
        """开始禅道任务。"""
        try:
            account, password = get_request_credentials()

            manager = await registry.get_manager(
                account,
                password,
            )

            root = web_root_url(cfg.base_url)

            # 缺省值：assignedTo / left 取任务当前值。
            if not assignedTo or left is None:
                current_resp = await manager.request(
                    "GET", f"/api.php/v1/tasks/{taskID}"
                )
                try:
                    if current_resp.status_code != 200:
                        raise ToolError(
                            f"读取任务 {taskID} 失败：HTTP {current_resp.status_code}"
                        )

                    try:
                        task = current_resp.json()
                    except ValueError:
                        raise ToolError("读取任务的响应不是有效 JSON")
                    except UnicodeDecodeError:
                        raise ToolError("读取任务的响应不是有效 JSON")
                finally:
                    await current_resp.aclose()

                if isinstance(task, dict):
                    if not assignedTo:
                        assignedTo = _form_str(task.get("assignedTo"))
                    if left is None:
                        left = task.get("left")

            if left is None:
                left = 0

            if not realStarted:
                realStarted = datetime.now().strftime("%Y-%m-%d %H:%M")

            response = await manager.request(
                "POST",
                f"/task-start-{taskID}.json",
                files={
                    "assignedTo": (None, assignedTo),
                    "realStarted": (None, realStarted),
                    "consumed": (None, _form_str(consumed)),
                    "left": (None, _form_str(left)),
                    "comment": (None, comment),
                    "uid": (None, uuid4().hex[:13]),
                },
                headers={
                    "Accept": "*/*",
                    "Origin": root,
                    "Referer": f"{root}/my.html",
                    "X-Requested-With": "XMLHttpRequest",
                    "X-ZUI-Modal": "true",
                },
            )

        except ToolError:
            raise

        except ZenTaoAuthError as exc:
            raise ToolError(f"禅道认证失败：{exc}") from exc

        except Exception as exc:
            # 这里只处理工具边界上的非预期异常。
            # 不输出账号密码、Cookie 或 Authorization。
            raise ToolError(f"开始禅道任务失败：{type(exc).__name__}") from exc

        try:
            if response.status_code != 200:
                raise ToolError(
                    f"禅道 Web 接口返回 HTTP {response.status_code}，"
                    "请检查接口权限或登录状态"
                )

            try:
                payload = response.json()
            except ValueError:
                raise ToolError("禅道 Web 接口响应不是有效 JSON")
            except UnicodeDecodeError:
                raise ToolError("禅道 Web 接口响应不是有效 JSON")

            if isinstance(payload, dict):
                return payload

            return {"data": payload}

        finally:
            await response.aclose()

    @mcp.tool(
        name="getMyFinishedTasks",
        description=(
            "获取由我完成的任务列表"
            "（Web 路由 my-contribute-task-finishedBy.json），支持分页。"
            "返回 data 中包含任务列表、pager 分页信息和 todoCount 统计。"
        ),
    )
    async def get_my_finished_tasks(
        pageID: Annotated[
            int,
            Field(ge=1, description="当前页码"),
        ] = 1,
        recTotal: Annotated[
            int | None,
            Field(ge=0, description="记录总数（可选）"),
        ] = None,
        account: Annotated[
            str | None,
            Field(
                description="要查询的禅道账号，留空为当前登录账号；仅管理员可指定他人"
            ),
        ] = None,
        owner: Annotated[
            str | None,
            Field(
                description=(
                    "要查询的账号归属人（中文姓名），与 account 只能传一个；"
                    "仅管理员可指定他人"
                )
            ),
        ] = None,
    ) -> dict:
        """获取由我完成的任务列表。"""
        # 禅道忽略 query 分页参数，必须使用路径位置参数。
        total = recTotal if recTotal is not None else 0
        path = f"/my-contribute-task-finishedBy--id_desc-{total}-20-{pageID}.json"
        return await fetch_web_list(path, "获取禅道由我完成的任务", account, owner)

    @mcp.tool(
        name="getMyOpenedTasks",
        description=(
            "获取由我创建的任务列表"
            "（Web 路由 my-contribute-task-openedBy.json），支持分页。"
            "返回 data 中包含任务列表、pager 分页信息和 todoCount 统计。"
        ),
    )
    async def get_my_opened_tasks(
        pageID: Annotated[
            int,
            Field(ge=1, description="当前页码"),
        ] = 1,
        recTotal: Annotated[
            int | None,
            Field(ge=0, description="记录总数（可选）"),
        ] = None,
        account: Annotated[
            str | None,
            Field(
                description="要查询的禅道账号，留空为当前登录账号；仅管理员可指定他人"
            ),
        ] = None,
        owner: Annotated[
            str | None,
            Field(
                description=(
                    "要查询的账号归属人（中文姓名），与 account 只能传一个；"
                    "仅管理员可指定他人"
                )
            ),
        ] = None,
    ) -> dict:
        """获取由我创建的任务列表。"""
        total = recTotal if recTotal is not None else 0
        path = f"/my-contribute-task-openedBy--id_desc-{total}-20-{pageID}.json"
        return await fetch_web_list(path, "获取禅道由我创建的任务", account, owner)

    @mcp.tool(
        name="getMyAssignedByTasks",
        description=(
            "获取由我指派的任务列表"
            "（Web 路由 my-contribute-task-assignedBy.json），支持分页。"
            "返回 data 中包含任务列表、pager 分页信息和 todoCount 统计。"
        ),
    )
    async def get_my_assigned_by_tasks(
        pageID: Annotated[
            int,
            Field(ge=1, description="当前页码"),
        ] = 1,
        recTotal: Annotated[
            int | None,
            Field(ge=0, description="记录总数（可选）"),
        ] = None,
        account: Annotated[
            str | None,
            Field(
                description="要查询的禅道账号，留空为当前登录账号；仅管理员可指定他人"
            ),
        ] = None,
        owner: Annotated[
            str | None,
            Field(
                description=(
                    "要查询的账号归属人（中文姓名），与 account 只能传一个；"
                    "仅管理员可指定他人"
                )
            ),
        ] = None,
    ) -> dict:
        """获取由我指派的任务列表。"""
        total = recTotal if recTotal is not None else 0
        path = f"/my-contribute-task-assignedBy--id_desc-{total}-20-{pageID}.json"
        return await fetch_web_list(path, "获取禅道由我指派的任务", account, owner)

    @mcp.tool(
        name="getMyResolvedBugs",
        description=(
            "获取由我解决的 Bug 列表"
            "（Web 路由 my-contribute-bug-resolvedBy.json），支持分页。"
            "返回 data 中包含 Bug 列表、pager 分页信息和 todoCount 统计。"
        ),
    )
    async def get_my_resolved_bugs(
        pageID: Annotated[
            int,
            Field(ge=1, description="当前页码"),
        ] = 1,
        recTotal: Annotated[
            int | None,
            Field(ge=0, description="记录总数（可选）"),
        ] = None,
        account: Annotated[
            str | None,
            Field(
                description="要查询的禅道账号，留空为当前登录账号；仅管理员可指定他人"
            ),
        ] = None,
        owner: Annotated[
            str | None,
            Field(
                description=(
                    "要查询的账号归属人（中文姓名），与 account 只能传一个；"
                    "仅管理员可指定他人"
                )
            ),
        ] = None,
    ) -> dict:
        """获取由我解决的 Bug 列表。"""
        total = recTotal if recTotal is not None else 0
        path = f"/my-contribute-bug-resolvedBy--id_desc-{total}-20-{pageID}.json"
        return await fetch_web_list(path, "获取禅道由我解决的 Bug", account, owner)

    @mcp.tool(
        name="getMyAssignedByBugs",
        description=(
            "获取由我指派的 Bug 列表"
            "（Web 路由 my-contribute-bug-assignedBy.json），支持分页。"
            "返回 data 中包含 Bug 列表、pager 分页信息和 todoCount 统计。"
        ),
    )
    async def get_my_assigned_by_bugs(
        pageID: Annotated[
            int,
            Field(ge=1, description="当前页码"),
        ] = 1,
        recTotal: Annotated[
            int | None,
            Field(ge=0, description="记录总数（可选）"),
        ] = None,
        account: Annotated[
            str | None,
            Field(
                description="要查询的禅道账号，留空为当前登录账号；仅管理员可指定他人"
            ),
        ] = None,
        owner: Annotated[
            str | None,
            Field(
                description=(
                    "要查询的账号归属人（中文姓名），与 account 只能传一个；"
                    "仅管理员可指定他人"
                )
            ),
        ] = None,
    ) -> dict:
        """获取由我指派的 Bug 列表。"""
        total = recTotal if recTotal is not None else 0
        path = f"/my-contribute-bug-assignedBy--id_desc-{total}-20-{pageID}.json"
        return await fetch_web_list(path, "获取禅道由我指派的 Bug", account, owner)

    return registry
