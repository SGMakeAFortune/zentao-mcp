"""
@File    : test.py
@Author  : zhibo.yin@dxdstech.com
@Date    : 2026-12-21 18:24:24
@explain :
"""

import base64

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def main() -> None:
    """生成并输出 AES-256-GCM 密钥。"""
    key = AESGCM.generate_key(bit_length=256)
    encoded_key = base64.b64encode(key).decode("ascii")

    print("AES-256-GCM 密钥（Base64）：")
    print(encoded_key)


if __name__ == "__main__":
    main()
