"""
@File    : crypto.py
@Author  : zhibo.yin@dxdstech.com
@Date    : 2026-12-21 18:09:43
@explain :
"""

from __future__ import annotations

import base64

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_NONCE_SIZE = 12
_KEY_SIZE = 32


class CryptoError(RuntimeError):
    """加密或解密失败。"""


def get_key(encoded_key: str) -> bytes:
    """解析 AES-256 密钥。"""
    try:
        key = base64.b64decode(encoded_key, validate=True)
    except Exception as exc:
        raise CryptoError("AES 密钥不是有效的 Base64 编码") from exc

    if len(key) != _KEY_SIZE:
        raise CryptoError("AES-256 密钥必须为 32 字节")

    return key


def encrypt(plaintext: str, encoded_key: str) -> str:
    """AES-256-GCM 加密。"""
    if not plaintext:
        raise ValueError("加密内容不能为空")

    nonce = __import__("os").urandom(_NONCE_SIZE)
    ciphertext = AESGCM(get_key(encoded_key)).encrypt(
        nonce,
        plaintext.encode("utf-8"),
        None,
    )

    return base64.b64encode(nonce + ciphertext).decode("ascii")


def decrypt(ciphertext: str, encoded_key: str) -> str:
    """AES-256-GCM 解密。"""
    try:
        payload = base64.b64decode(ciphertext, validate=True)

        if len(payload) <= _NONCE_SIZE:
            raise CryptoError("密文格式不正确")

        nonce = payload[:_NONCE_SIZE]
        encrypted_data = payload[_NONCE_SIZE:]

        plaintext = AESGCM(get_key(encoded_key)).decrypt(
            nonce,
            encrypted_data,
            None,
        )

        return plaintext.decode("utf-8")

    except InvalidTag as exc:
        raise CryptoError("密钥错误或密文已被篡改") from exc
    except CryptoError:
        raise
    except Exception as exc:
        raise CryptoError("密文格式错误或解密失败") from exc


if __name__ == "__main__":
    # 测试加解密
    import sys
    from pathlib import Path

    # 将 src 目录加入 Python 模块搜索路径
    SRC_DIR = Path(__file__).resolve().parents[1] / "zentao_mcp"
    print(SRC_DIR)
    sys.path.insert(0, str(SRC_DIR))
    import json

    from zentao_mcp.config import cfg

    credentials = {
        "account": "qiuj",
        "password": "1qaz2wsx#edC",
    }

    plaintext = json.dumps(credentials, ensure_ascii=False)

    encrypted = encrypt(
        plaintext,
        cfg.encryption_key.get_secret_value(),
    )
    print(encrypted)
