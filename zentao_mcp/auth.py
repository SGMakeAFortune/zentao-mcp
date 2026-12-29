"""
@File    : auth.py
@Author  : zhibo.yin@dxdstech.com
@Date    : 2026-12-21
@explain : 禅道认证、Token 缓存及自动续期
"""

from __future__ import annotations

import asyncio
import hashlib
from contextvars import ContextVar
from contextvars import Token as ContextToken
from dataclasses import dataclass

import httpx

_MAX_LOGIN_ATTEMPTS = 3


class ZenTaoAuthError(RuntimeError):
    """禅道认证失败。"""


@dataclass(frozen=True)
class RequestCredentials:
    """当前 MCP 请求的禅道凭据与身份。"""

    account: str
    password: str
    is_admin: bool = False


# 当前 MCP 请求的禅道凭据。
# ContextVar 保证 asyncio 并发请求之间相互隔离。
_request_credentials: ContextVar[RequestCredentials | None] = ContextVar(
    "zentao_request_credentials",
    default=None,
)


def set_request_credentials(
    account: str,
    password: str,
    is_admin: bool = False,
) -> ContextToken:
    """设置当前请求的禅道凭据与身份。"""
    return _request_credentials.set(
        RequestCredentials(
            account=account,
            password=password,
            is_admin=is_admin,
        )
    )


def reset_request_credentials(token: ContextToken) -> None:
    """恢复当前请求之前的凭据上下文。"""
    _request_credentials.reset(token)


def get_request_identity() -> RequestCredentials:
    """获取当前请求的禅道凭据与身份。"""
    credentials = _request_credentials.get()

    if credentials is None:
        raise ZenTaoAuthError("当前 MCP 请求没有提供禅道认证凭据")

    return credentials


def get_request_credentials() -> tuple[str, str]:
    """获取当前请求的禅道凭据（账号, 密码）。"""
    identity = get_request_identity()

    return identity.account, identity.password


def _credentials_key(account: str, password: str) -> str:
    """生成账号凭据指纹，避免直接使用明文作为缓存键。"""
    raw = f"{account}\0{password}".encode()
    return hashlib.sha256(raw).hexdigest()


class TokenManager:
    """管理单个禅道账号的 Token。"""

    def __init__(
        self,
        base_url: str,
        account: str,
        password: str,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._account = account
        self._password = password

        self._client = httpx.AsyncClient(
            timeout=timeout,
            transport=transport,
        )

        self._token: str | None = None
        self._lock = asyncio.Lock()

    async def get_token(self) -> str:
        """获取缓存 Token，没有缓存时执行登录。"""
        if self._token is not None:
            return self._token

        async with self._lock:
            if self._token is not None:
                return self._token

            return await self._login()

    async def refresh_token(self, rejected_token: str) -> str:
        """刷新失效 Token，避免并发请求重复登录。"""
        async with self._lock:
            # 如果其他请求已经刷新，则直接使用新 Token。
            if self._token and self._token != rejected_token:
                return self._token

            return await self._login()

    async def _login(self) -> str:
        """使用账号密码获取新 Token。"""
        last_error: Exception | None = None

        for attempt in range(1, _MAX_LOGIN_ATTEMPTS + 1):
            try:
                response = await self._client.post(
                    f"{self._base_url}/tokens",
                    json={
                        "account": self._account,
                        "password": self._password,
                    },
                )

                if response.status_code in (200, 201):
                    try:
                        data = response.json()
                    except ValueError as exc:
                        raise ZenTaoAuthError("禅道登录响应不是有效 JSON") from exc

                    token = data.get("token") if isinstance(data, dict) else None

                    if not isinstance(token, str) or not token:
                        raise ZenTaoAuthError("禅道登录响应缺少有效的 token 字段")

                    self._token = token
                    return token

                if response.status_code in (401, 403):
                    self._token = None
                    raise ZenTaoAuthError(
                        f"禅道登录失败（HTTP {response.status_code}），"
                        "请检查账号密码及登录权限。"
                    )

                last_error = RuntimeError(f"禅道登录 HTTP {response.status_code}")

            except ZenTaoAuthError:
                raise

            except httpx.HTTPError as exc:
                last_error = exc

            if attempt < _MAX_LOGIN_ATTEMPTS:
                await asyncio.sleep(0.5 * attempt)

        raise ZenTaoAuthError(
            f"获取禅道 Token 失败，已重试 {_MAX_LOGIN_ATTEMPTS} 次：{last_error}"
        ) from last_error

    async def aclose(self) -> None:
        """关闭 HTTP 客户端并清理凭据。"""
        await self._client.aclose()
        self._token = None
        self._password = ""


class TokenManagerRegistry:
    """按账号凭据隔离管理 TokenManager。"""

    def __init__(
        self,
        base_url: str,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url
        self._timeout = timeout
        self._transport = transport

        self._managers: dict[str, TokenManager] = {}
        self._lock = asyncio.Lock()

    async def get_manager(
        self,
        account: str,
        password: str,
    ) -> TokenManager:
        """获取对应账号的 TokenManager。"""
        key = _credentials_key(account, password)

        manager = self._managers.get(key)
        if manager is not None:
            return manager

        async with self._lock:
            manager = self._managers.get(key)

            if manager is None:
                manager = TokenManager(
                    base_url=self._base_url,
                    account=account,
                    password=password,
                    timeout=self._timeout,
                    transport=self._transport,
                )
                self._managers[key] = manager

            return manager

    async def aclose(self) -> None:
        """关闭所有账号的 TokenManager。"""
        async with self._lock:
            managers = list(self._managers.values())
            self._managers.clear()

        await asyncio.gather(
            *(manager.aclose() for manager in managers),
            return_exceptions=True,
        )


class ZentaoTokenAuth(httpx.Auth):
    """根据当前请求凭据注入 Token，401 时自动续期。"""

    def __init__(
        self,
        base_url: str,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._registry = TokenManagerRegistry(
            base_url=base_url,
            timeout=timeout,
            transport=transport,
        )

    async def async_auth_flow(self, request: httpx.Request):
        """执行认证及一次 401 重试。"""
        account, password = get_request_credentials()

        manager = await self._registry.get_manager(account, password)

        token = await manager.get_token()
        request.headers["Token"] = token

        response = yield request

        if response.status_code == 401:
            await response.aclose()

            token = await manager.refresh_token(token)
            request.headers["Token"] = token

            yield request

    async def aclose(self) -> None:
        """关闭所有账号的 TokenManager。"""
        await self._registry.aclose()
