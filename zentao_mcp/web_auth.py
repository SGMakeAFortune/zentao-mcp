"""
@File    : web_auth.py
@Author  : zhibo.yin@dxdstech.com
@Date    : 2026-12-21
@explain : 禅道 Web 会话认证（Cookie），供 REST v1 未覆盖的 *.json Web 路由使用
"""

from __future__ import annotations

import asyncio
from http.cookiejar import Cookie
from typing import Final

import httpx

from .auth import (
    ZenTaoAuthError,
    _credentials_key,
    get_request_credentials,
)

_MAX_LOGIN_ATTEMPTS: Final[int] = 3
_LOGIN_RETRY_INTERVAL: Final[float] = 0.5

# 禅道默认 Web Session Cookie 名称。
_SESSION_COOKIE: Final[str] = "zentaosid"

# 仅允许自动重试的 HTTP 方法。
# POST、PUT、PATCH、DELETE 等请求不自动重放，避免重复执行业务操作。
_RETRYABLE_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD", "OPTIONS"})


def web_root_url(base_url: str) -> str:
    """从 REST API 地址推导禅道 Web 根地址。

    Args:
        base_url: 禅道 REST API 地址，必须以 /api.php/v1 结尾。

    Returns:
        禅道 Web 根地址。

    Raises:
        ValueError: REST API 地址格式不正确。
    """
    url = base_url.rstrip("/")
    suffix = "/api.php/v1"

    if not url.endswith(suffix):
        raise ValueError("ZENTAO_BASE_URL 必须以 /api.php/v1 结尾，才能推导 Web 根地址")

    return url[: -len(suffix)]


class WebSessionManager:
    """管理单个禅道账号的 Web 会话。

    复用 RESTful POST /tokens 登录产生的 zentaosid Cookie。
    Web 路由请求使用独立 HTTP Client 和 Cookie Jar。

    每个 Manager 只服务一个账号，不能跨账号共享。
    """

    def __init__(
        self,
        base_url: str,
        account: str,
        password: str,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_base = base_url.rstrip("/")
        self._web_base = web_root_url(base_url)
        self._account = account
        self._password = password

        self._client = httpx.AsyncClient(
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
        )

        # 0 表示尚未登录。
        # 每次成功登录后递增，用于并发续期去重。
        self._generation = 0

        self._lock = asyncio.Lock()
        self._closed = False

    def _check_open(self) -> None:
        """检查 HTTP Client 是否已经关闭。"""
        if self._closed:
            raise ZenTaoAuthError("禅道 Web Session Manager 已关闭")

    def _has_session_cookie(self) -> bool:
        """检查 Cookie Jar 中是否存在适用于 Web 根地址的 Session Cookie。

        同时检查 Cookie 的 Domain、Path、Secure 属性。
        """
        target = httpx.URL(self._web_base)
        target_host = target.host.lower()
        # Web 路由均位于 Web 根目录之下，路径匹配以目录形式（带尾斜杠）为基准。
        # 否则子路径部署时 Cookie Path=/zentao/ 会因根路径 /zentao 缺少尾斜杠被误判。
        target_path = target.path or "/"
        if not target_path.endswith("/"):
            target_path += "/"
        is_https = target.scheme == "https"

        for cookie in self._client.cookies.jar:
            if cookie.name != _SESSION_COOKIE or not cookie.value:
                continue

            if not self._cookie_domain_matches(cookie, target_host):
                continue

            if not self._cookie_path_matches(cookie, target_path):
                continue

            if cookie.secure and not is_https:
                continue

            return True

        return False

    @staticmethod
    def _cookie_domain_matches(
        cookie: Cookie,
        target_host: str,
    ) -> bool:
        """判断 Cookie Domain 是否匹配目标主机。"""
        domain = (cookie.domain or "").lstrip(".").lower()

        if not domain:
            return True

        if cookie.domain_specified:
            return target_host == domain or target_host.endswith("." + domain)

        return target_host == domain

    @staticmethod
    def _cookie_path_matches(
        cookie: Cookie,
        target_path: str,
    ) -> bool:
        """判断 Cookie Path 是否匹配目标路径。"""
        cookie_path = cookie.path or "/"

        if not target_path.startswith(cookie_path):
            return False

        if cookie_path.endswith("/"):
            return True

        if len(target_path) == len(cookie_path):
            return True

        return target_path[len(cookie_path)] == "/"

    async def ensure_login(self) -> None:
        """确保已经建立 Web Session。"""
        self._check_open()

        if self._generation:
            return

        async with self._lock:
            self._check_open()

            if self._generation == 0:
                await self._login()

    async def _refresh(self, stale_generation: int) -> None:
        """刷新失效 Session，避免并发请求重复登录。

        Args:
            stale_generation: 请求使用的旧 Session 代数。
        """
        self._check_open()

        async with self._lock:
            self._check_open()

            # 其他请求已经完成续期，无须再次登录。
            if self._generation != stale_generation:
                return

            await self._login()

    async def _login(self) -> None:
        """通过 RESTful Token 接口建立 Web Session。

        禅道登录成功后，HTTP Client 自动接收 Set-Cookie。
        """
        self._check_open()

        last_error: Exception | None = None

        for attempt in range(1, _MAX_LOGIN_ATTEMPTS + 1):
            response: httpx.Response | None = None

            try:
                response = await self._client.post(
                    f"{self._api_base}/tokens",
                    json={
                        "account": self._account,
                        "password": self._password,
                    },
                )

                if response.status_code in (200, 201):
                    if not self._has_session_cookie():
                        raise ZenTaoAuthError(
                            "禅道登录成功，但未获得适用于 Web 路由的 zentaosid Cookie"
                        )

                    self._generation += 1
                    return

                if response.status_code in (401, 403):
                    raise ZenTaoAuthError(
                        f"禅道登录失败（HTTP {response.status_code}），"
                        "请检查账号密码及登录权限。"
                    )

                last_error = RuntimeError(f"禅道登录 HTTP {response.status_code}")

            except ZenTaoAuthError:
                raise

            except httpx.HTTPError as exc:
                last_error = exc

            finally:
                if response is not None:
                    await response.aclose()

            if attempt < _MAX_LOGIN_ATTEMPTS:
                await asyncio.sleep(_LOGIN_RETRY_INTERVAL * attempt)

        raise ZenTaoAuthError(
            f"建立禅道 Web Session 失败，已重试 {_MAX_LOGIN_ATTEMPTS} 次：{last_error}"
        ) from last_error

    @staticmethod
    def _need_relogin(response: httpx.Response) -> bool:
        """判断响应是否表示 Web Session 已失效。"""
        if response.status_code == 401:
            return True

        if response.status_code in (301, 302, 303, 307, 308):
            location = response.headers.get("location", "").lower()

            return "user-login" in location

        return False

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        data: dict | None = None,
        files: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """携带 Web Session Cookie 请求禅道内部接口。

        GET、HEAD、OPTIONS 请求在 Session 失效时自动续期并重试一次。

        非幂等请求不会自动重放，避免业务操作重复执行。

        Args:
            method: HTTP 请求方法。
            path: Web 接口路径，例如
                /my-work-task-assignedTo.json。
            params: URL 查询参数。
            data: 表单字段（application/x-www-form-urlencoded）。
            files: multipart/form-data 字段，形如
                {"assignedTo": (None, "yzb")}。
            headers: 额外请求头。

        Returns:
            HTTP 响应对象，由调用方负责关闭。

        Raises:
            ZenTaoAuthError: Session 无效、续期失败或请求不能安全重试。
        """
        self._check_open()

        if not path.startswith("/"):
            raise ValueError("Web 接口 path 必须以 / 开头")

        await self.ensure_login()

        method = method.upper()
        url = f"{self._web_base}{path}"

        extra: dict[str, object] = {}
        if data is not None:
            extra["data"] = data
        if files is not None:
            extra["files"] = files
        if headers is not None:
            extra["headers"] = headers

        generation = self._generation

        response = await self._client.request(
            method,
            url,
            params=params,
            **extra,
        )

        if not self._need_relogin(response):
            return response

        # 释放失效响应。
        await response.aclose()

        if method not in _RETRYABLE_METHODS:
            raise ZenTaoAuthError(
                f"禅道 Web Session 已失效，"
                f"当前请求方法 {method} 不允许自动重试。"
                "请确认本次业务请求是否已经执行，再决定是否重新提交。"
            )

        await self._refresh(generation)

        self._check_open()

        # 续期后只重试一次。
        response = await self._client.request(
            method,
            url,
            params=params,
            **extra,
        )

        if self._need_relogin(response):
            await response.aclose()

            raise ZenTaoAuthError(
                "禅道 Web Session 续期后仍然无效，"
                "请检查账号状态、Cookie 配置及登录状态。"
            )

        return response

    async def aclose(self) -> None:
        """关闭 HTTP Client 并清理会话资源。"""
        async with self._lock:
            if self._closed:
                return

            self._closed = True
            self._generation = 0

            try:
                await self._client.aclose()
            finally:
                self._client.cookies.clear()
                self._password = ""


class WebSessionRegistry:
    """按账号凭据隔离管理 WebSessionManager。

    不同账号使用独立 HTTP Client 和 Cookie Jar。
    同一账号凭据重复请求时复用已有 Manager。
    """

    def __init__(
        self,
        base_url: str,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url
        self._timeout = timeout
        self._transport = transport

        self._managers: dict[str, WebSessionManager] = {}
        self._lock = asyncio.Lock()
        self._closed = False

    async def get_manager(
        self,
        account: str,
        password: str,
    ) -> WebSessionManager:
        """获取对应账号的 WebSessionManager。

        Args:
            account: 禅道账号。
            password: 禅道密码。

        Returns:
            当前账号对应的 WebSessionManager。
        """
        if self._closed:
            raise ZenTaoAuthError("禅道 Web Session Registry 已关闭")

        key = _credentials_key(account, password)

        manager = self._managers.get(key)

        if manager is not None:
            return manager

        async with self._lock:
            if self._closed:
                raise ZenTaoAuthError("禅道 Web Session Registry 已关闭")

            manager = self._managers.get(key)

            if manager is None:
                manager = WebSessionManager(
                    base_url=self._base_url,
                    account=account,
                    password=password,
                    timeout=self._timeout,
                    transport=self._transport,
                )

                self._managers[key] = manager

            return manager

    async def aclose(self) -> None:
        """关闭所有账号的 WebSessionManager。"""
        async with self._lock:
            if self._closed:
                return

            self._closed = True

            managers = list(self._managers.values())
            self._managers.clear()

        await asyncio.gather(
            *(manager.aclose() for manager in managers),
            return_exceptions=True,
        )


__all__ = [
    "WebSessionManager",
    "WebSessionRegistry",
    "get_request_credentials",
    "web_root_url",
]
