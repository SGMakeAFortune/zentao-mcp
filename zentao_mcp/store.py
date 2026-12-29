"""
@File    : store.py
@Author  : zhibo.yin@dxdstech.com
@Date    : 2026-12-29
@explain : SQLite 用户凭据存储（账号与密码均 AES-256-GCM 加密落库，含管理员标记）
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .crypto import CryptoError, decrypt, encrypt

_SCHEMA = """
CREATE TABLE IF NOT EXISTS zentao_user (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_hash TEXT NOT NULL UNIQUE,
    account_cipher TEXT NOT NULL,
    password_cipher TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS zentao_token (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    account_hash TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    created_at TEXT NOT NULL
)
"""

# 老库补列：owner = 账号归属人（中文姓名），2026-12-29 新增。
_USER_COLUMN_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("owner", "ALTER TABLE zentao_user ADD COLUMN owner TEXT NOT NULL DEFAULT ''"),
)


class UserStoreError(RuntimeError):
    """用户凭据存储操作失败。"""


@dataclass(frozen=True)
class StoredUser:
    """已登记的禅道用户。"""

    account: str
    owner: str
    is_admin: bool
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class StoredIdentity:
    """已登记用户的凭据与身份（密码已解密）。"""

    account: str
    password: str
    is_admin: bool


@dataclass(frozen=True)
class IssuedToken:
    """签发的 MCP 认证 token。"""

    token: str
    expires_at: str | None
    expires_in: int


class UserStore:
    """禅道用户凭据存储。

    账号名与密码都以 AES-256-GCM 加密后落库，账号名另存 SHA-256 指纹
    作为查询索引，因此数据库文件中不出现任何明文凭据。

    每次操作使用独立短连接，由实例内线程锁串行化写操作。
    """

    def __init__(self, db_path: str | Path, encryption_key: str) -> None:
        if not encryption_key:
            raise UserStoreError("加密密钥不能为空")

        self._db_path = Path(db_path)
        self._encryption_key = encryption_key
        self._lock = threading.Lock()

        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @property
    def db_path(self) -> Path:
        """SQLite 数据库文件路径。"""
        return self._db_path

    def _connect(self) -> sqlite3.Connection:
        """建立一个新的 SQLite 连接。"""
        connection = sqlite3.connect(self._db_path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        return connection

    def _init_schema(self) -> None:
        """初始化表结构，并为已有库补齐新增列。"""
        with self._lock, closing(self._connect()) as connection:
            connection.executescript(_SCHEMA)

            # 老库缺列时补列（SQLite 只支持 ALTER TABLE ADD COLUMN）。
            existing = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(zentao_user)")
            }

            for column, statement in _USER_COLUMN_MIGRATIONS:
                if column not in existing:
                    connection.execute(statement)

            connection.commit()

    @staticmethod
    def _account_hash(account: str) -> str:
        """计算账号名指纹，作为查询索引，避免明文账号名入库。"""
        return hashlib.sha256(account.strip().encode("utf-8")).hexdigest()

    @staticmethod
    def _now() -> str:
        """当前本地时间字符串。"""
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _to_user(self, row: sqlite3.Row) -> StoredUser:
        """把数据库行转换为 StoredUser。"""
        try:
            account = decrypt(row["account_cipher"], self._encryption_key)
        except CryptoError as exc:
            raise UserStoreError("账号解密失败，请检查加密密钥是否已更换") from exc

        return StoredUser(
            account=account,
            owner=row["owner"],
            is_admin=bool(row["is_admin"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def add_user(
        self,
        account: str,
        password: str,
        is_admin: bool = False,
        owner: str = "",
    ) -> None:
        """登记一个禅道用户。

        Args:
            account: 禅道账号。
            password: 禅道密码。
            is_admin: 是否管理员。
            owner: 账号归属人（中文姓名）。
        """
        account = account.strip()

        if not account:
            raise UserStoreError("禅道账号不能为空")

        if not password:
            raise UserStoreError("禅道密码不能为空")

        account_hash = self._account_hash(account)
        now = self._now()

        with self._lock, closing(self._connect()) as connection:
            exists = connection.execute(
                "SELECT 1 FROM zentao_user WHERE account_hash = ?",
                (account_hash,),
            ).fetchone()

            if exists is not None:
                raise UserStoreError(f"账号已登记：{account}")

            connection.execute(
                "INSERT INTO zentao_user ("
                "account_hash, account_cipher, password_cipher, owner, "
                "is_admin, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    account_hash,
                    encrypt(account, self._encryption_key),
                    encrypt(password, self._encryption_key),
                    owner.strip(),
                    1 if is_admin else 0,
                    now,
                    now,
                ),
            )
            connection.commit()

    def set_password(self, account: str, password: str) -> None:
        """更新指定账号的禅道密码。"""
        if not password:
            raise UserStoreError("禅道密码不能为空")

        account_hash = self._account_hash(account)

        with self._lock, closing(self._connect()) as connection:
            cursor = connection.execute(
                "UPDATE zentao_user SET password_cipher = ?, updated_at = ? "
                "WHERE account_hash = ?",
                (
                    encrypt(password, self._encryption_key),
                    self._now(),
                    account_hash,
                ),
            )

            if cursor.rowcount == 0:
                raise UserStoreError(f"账号未登记：{account.strip()}")

            connection.commit()

    def set_admin(self, account: str, is_admin: bool) -> None:
        """设置或取消管理员身份。"""
        account_hash = self._account_hash(account)

        with self._lock, closing(self._connect()) as connection:
            cursor = connection.execute(
                "UPDATE zentao_user SET is_admin = ?, updated_at = ? "
                "WHERE account_hash = ?",
                (1 if is_admin else 0, self._now(), account_hash),
            )

            if cursor.rowcount == 0:
                raise UserStoreError(f"账号未登记：{account.strip()}")

            connection.commit()

    def delete_user(self, account: str) -> None:
        """删除已登记的账号。"""
        account_hash = self._account_hash(account)

        with self._lock, closing(self._connect()) as connection:
            cursor = connection.execute(
                "DELETE FROM zentao_user WHERE account_hash = ?",
                (account_hash,),
            )

            if cursor.rowcount == 0:
                raise UserStoreError(f"账号未登记：{account.strip()}")

            connection.commit()

    def get_user(self, account: str) -> StoredUser | None:
        """查询用户信息，不存在时返回 None。"""
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT account_cipher, owner, is_admin, created_at, updated_at "
                "FROM zentao_user WHERE account_hash = ?",
                (self._account_hash(account),),
            ).fetchone()

        if row is None:
            return None

        return self._to_user(row)

    def list_users(self) -> list[StoredUser]:
        """列出全部已登记用户（按登记顺序）。"""
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT account_cipher, owner, is_admin, created_at, updated_at "
                "FROM zentao_user ORDER BY id"
            ).fetchall()

        return [self._to_user(row) for row in rows]

    def get_identity(self, account: str) -> StoredIdentity | None:
        """解密返回指定账号的禅道凭据与身份，未登记时返回 None。"""
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT account_cipher, password_cipher, is_admin FROM zentao_user "
                "WHERE account_hash = ?",
                (self._account_hash(account),),
            ).fetchone()

        if row is None:
            return None

        try:
            return StoredIdentity(
                account=decrypt(row["account_cipher"], self._encryption_key),
                password=decrypt(row["password_cipher"], self._encryption_key),
                is_admin=bool(row["is_admin"]),
            )
        except CryptoError as exc:
            raise UserStoreError("凭据解密失败，请检查加密密钥是否已更换") from exc

    @staticmethod
    def _token_hash(token: str) -> str:
        """计算 token 指纹，数据库只保存指纹不保存明文 token。"""
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def issue_token(
        self,
        account: str,
        ttl_seconds: int | None = None,
    ) -> IssuedToken:
        """为已登记账号签发 MCP 认证 token（签发即更换，旧 token 作废）。

        Args:
            account: 禅道账号。
            ttl_seconds: 有效期（秒）；None 或 <= 0 表示永不过期（默认）。

        Returns:
            IssuedToken，明文 token 仅在本次返回，库中只存指纹。
        """
        account = account.strip()
        account_hash = self._account_hash(account)

        with self._lock, closing(self._connect()) as connection:
            exists = connection.execute(
                "SELECT 1 FROM zentao_user WHERE account_hash = ?",
                (account_hash,),
            ).fetchone()

            if exists is None:
                raise UserStoreError(f"账号未登记：{account}")

            now = int(time.time())
            ttl = int(ttl_seconds) if ttl_seconds else 0
            expires_at = now + ttl if ttl > 0 else 0
            token = secrets.token_urlsafe(32)

            # 更换语义：该账号原有的 token 全部作废，只保留新签发的这个。
            connection.execute(
                "DELETE FROM zentao_token WHERE account_hash = ?",
                (account_hash,),
            )
            # 顺带清理其他账号已过期的 token，避免表无限增长。
            connection.execute(
                "DELETE FROM zentao_token WHERE expires_at > 0 AND expires_at <= ?",
                (now,),
            )
            connection.execute(
                "INSERT INTO zentao_token "
                "(token_hash, account_hash, expires_at, created_at) "
                "VALUES (?, ?, ?, ?)",
                (
                    self._token_hash(token),
                    account_hash,
                    expires_at,
                    self._now(),
                ),
            )
            connection.commit()

        return IssuedToken(
            token=token,
            expires_at=(
                datetime.fromtimestamp(expires_at).strftime("%Y-%m-%d %H:%M:%S")
                if expires_at
                else None
            ),
            expires_in=ttl,
        )

    def resolve_token(self, token: str) -> StoredIdentity | None:
        """校验 token 并返回对应账号的身份，无效或已过期返回 None。"""
        token_hash = self._token_hash(token)

        with self._lock, closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT account_hash, expires_at FROM zentao_token "
                "WHERE token_hash = ?",
                (token_hash,),
            ).fetchone()

            if row is None:
                return None

            expires_at = row["expires_at"]

            # expires_at = 0 表示永不过期。
            if expires_at > 0 and expires_at <= int(time.time()):
                connection.execute(
                    "DELETE FROM zentao_token WHERE token_hash = ?",
                    (token_hash,),
                )
                connection.commit()
                return None

            account_hash = row["account_hash"]

            user = connection.execute(
                "SELECT account_cipher, password_cipher, is_admin FROM zentao_user "
                "WHERE account_hash = ?",
                (account_hash,),
            ).fetchone()

            if user is None:
                # 账号已删除，同时清理其 token。
                connection.execute(
                    "DELETE FROM zentao_token WHERE account_hash = ?",
                    (account_hash,),
                )
                connection.commit()
                return None

        try:
            return StoredIdentity(
                account=decrypt(user["account_cipher"], self._encryption_key),
                password=decrypt(user["password_cipher"], self._encryption_key),
                is_admin=bool(user["is_admin"]),
            )
        except CryptoError as exc:
            raise UserStoreError("凭据解密失败，请检查加密密钥是否已更换") from exc

    def revoke_token(self, token: str) -> bool:
        """吊销单个 token，返回是否命中。"""
        with self._lock, closing(self._connect()) as connection:
            cursor = connection.execute(
                "DELETE FROM zentao_token WHERE token_hash = ?",
                (self._token_hash(token),),
            )
            connection.commit()

            return cursor.rowcount > 0

    def revoke_account_tokens(self, account: str) -> int:
        """吊销某账号的全部 token，返回吊销数量。"""
        with self._lock, closing(self._connect()) as connection:
            cursor = connection.execute(
                "DELETE FROM zentao_token WHERE account_hash = ?",
                (self._account_hash(account),),
            )
            connection.commit()

            return cursor.rowcount

    def set_owner(self, account: str, owner: str) -> None:
        """设置账号归属人（中文姓名）。"""
        account_hash = self._account_hash(account)

        with self._lock, closing(self._connect()) as connection:
            cursor = connection.execute(
                "UPDATE zentao_user SET owner = ?, updated_at = ? "
                "WHERE account_hash = ?",
                (owner.strip(), self._now(), account_hash),
            )

            if cursor.rowcount == 0:
                raise UserStoreError(f"账号未登记：{account.strip()}")

            connection.commit()

    def find_identities_by_owner(self, owner: str) -> list[StoredIdentity]:
        """按归属人（中文姓名）查找已登记账号的身份，未匹配时返回空列表。"""
        owner = owner.strip()

        if not owner:
            return []

        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT account_cipher, password_cipher, is_admin "
                "FROM zentao_user WHERE owner = ? ORDER BY id",
                (owner,),
            ).fetchall()

        identities: list[StoredIdentity] = []

        for row in rows:
            try:
                identities.append(
                    StoredIdentity(
                        account=decrypt(row["account_cipher"], self._encryption_key),
                        password=decrypt(row["password_cipher"], self._encryption_key),
                        is_admin=bool(row["is_admin"]),
                    )
                )
            except CryptoError as exc:
                raise UserStoreError("凭据解密失败，请检查加密密钥是否已更换") from exc

        return identities


__all__ = [
    "IssuedToken",
    "StoredIdentity",
    "StoredUser",
    "UserStore",
    "UserStoreError",
]
