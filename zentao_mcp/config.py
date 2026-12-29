"""
@File    : config.py
@Author  : zhibo.yin@dxdstech.com
@Date    : 2026-12-21 17:50:42
@explain :
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Config(BaseSettings):
    """服务器配置。"""

    server_name: str = "zentao-mcp"

    base_url: str = Field(
        description="禅道 V1.0 API 地址，如 http://zentao.example.com/api.php/v1"
    )

    host: str = "0.0.0.0"
    port: int = 19091
    timeout: float = 15.0

    spec_path: Path = Path(__file__).parent / "zentao-openapi.json"

    # SQLite 用户凭据库文件路径（账号与密码加密存储）。
    db_path: Path = Path("data/zentao-mcp.db")

    # 认证 token 有效期（小时），0 表示永不过期（默认）。
    # 需要临时 token 时可设为正数；签发新 token 会作废该账号的旧 token。
    token_ttl_hours: float = 0.0

    # AES 密钥，由环境变量提供。
    encryption_key: SecretStr = Field(description="AES-256-GCM 解密密钥，Base64 编码")
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="ZENTAO_",
        extra="ignore",
    )


cfg = Config()  # 全局配置实例
