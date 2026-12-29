"""
@File    : __main__.py
@Author  : zhibo.yin@dxdstech.com
@Date    : 2026-12-21 17:52:23
@explain : 禅道 MCP 服务入口
"""

from __future__ import annotations

import argparse
import logging

from zentao_mcp.config import cfg
from zentao_mcp.server import run_server


def main() -> None:
    """解析命令行参数并启动 MCP 服务。"""
    parser = argparse.ArgumentParser(
        prog="zentao-mcp",
        description="禅道 API MCP 服务器",
    )

    parser.add_argument(
        "--transport",
        choices=["http", "stdio"],
        default="http",
        help="传输方式：http=Streamable HTTP；stdio=标准输入输出",
    )

    args = parser.parse_args()

    # STDIO 模式下 stdout 是 JSON-RPC 通道，日志输出到 stderr。
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    run_server(cfg, transport=args.transport)


if __name__ == "__main__":
    main()
