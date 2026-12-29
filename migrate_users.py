"""
@File    : migrate_users.py
@Author  : zhibo.yin@dxdstech.com
@Date    : 2026-12-29
@explain : 禅道 MCP 用户凭据库管理命令行（登记 / 改密 / 设管理员 / 删除 / 列表）
"""

from __future__ import annotations

import argparse
import getpass
import sys

from zentao_mcp.config import Config
from zentao_mcp.store import UserStore, UserStoreError


def _prompt_password(account: str) -> str:
    """交互式输入禅道密码（不回显，需二次确认）。"""
    first = getpass.getpass(f"请输入 {account} 的禅道密码：")

    if not first:
        raise UserStoreError("禅道密码不能为空")

    second = getpass.getpass("请再次输入确认：")

    if first != second:
        raise UserStoreError("两次输入的密码不一致")

    return first


def _resolve_password(account: str, password: str | None) -> str:
    """取命令行传入的密码，未传时交互输入。"""
    if password:
        return password

    return _prompt_password(account)


def _build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="python migrate_users.py",
        description="禅道 MCP 用户凭据库管理（账号与密码加密存储在 SQLite）",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    add_parser = subparsers.add_parser("add", help="登记禅道账号")
    add_parser.add_argument("--account", required=True, help="禅道账号")
    add_parser.add_argument(
        "--password",
        help="禅道密码，留空则交互输入（推荐，避免明文进入命令历史）",
    )
    add_parser.add_argument(
        "--admin",
        action="store_true",
        help="登记为管理员（可用所有已登记账号的凭据查询其任务与 Bug）",
    )
    add_parser.add_argument(
        "--owner",
        default="",
        help="账号归属人（中文姓名），如 张三",
    )

    password_parser = subparsers.add_parser(
        "set-password",
        help="修改已登记账号的禅道密码",
    )
    password_parser.add_argument("--account", required=True, help="禅道账号")
    password_parser.add_argument(
        "--password",
        help="新密码，留空则交互输入（推荐）",
    )

    admin_parser = subparsers.add_parser("set-admin", help="设置或取消管理员身份")
    admin_parser.add_argument("--account", required=True, help="禅道账号")
    admin_parser.add_argument(
        "--off",
        action="store_true",
        help="取消管理员身份",
    )

    delete_parser = subparsers.add_parser("delete", help="删除已登记账号")
    delete_parser.add_argument("--account", required=True, help="禅道账号")

    subparsers.add_parser("list", help="列出已登记账号")

    token_parser = subparsers.add_parser(
        "issue-token",
        help=(
            "为已登记账号签发 MCP 认证 token（连接本 MCP 服务用，"
            "不是禅道 API 的 Token）"
        ),
    )
    token_parser.add_argument("--account", required=True, help="禅道账号")
    token_parser.add_argument(
        "--ttl-hours",
        type=float,
        default=None,
        help=("有效期（小时）；默认取配置 ZENTAO_TOKEN_TTL_HOURS，0 表示永不过期"),
    )

    revoke_parser = subparsers.add_parser(
        "revoke-token",
        help="吊销某账号的全部 MCP 认证 token",
    )
    revoke_parser.add_argument("--account", required=True, help="禅道账号")

    owner_parser = subparsers.add_parser(
        "set-owner",
        help="设置账号归属人（中文姓名）",
    )
    owner_parser.add_argument("--account", required=True, help="禅道账号")
    owner_parser.add_argument(
        "--owner",
        required=True,
        help="账号归属人（中文姓名），如 张三",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    """执行用户凭据库管理命令。"""
    args = _build_parser().parse_args(argv)

    cfg = Config()
    store = UserStore(cfg.db_path, cfg.encryption_key.get_secret_value())

    try:
        if args.command == "add":
            password = _resolve_password(args.account, args.password)
            store.add_user(args.account, password, args.admin, args.owner)
            print(
                f"已登记账号：{args.account.strip()}"
                f"（归属人：{args.owner.strip() or '未填写'}，"
                f"管理员：{'是' if args.admin else '否'}）"
            )

        elif args.command == "set-password":
            password = _resolve_password(args.account, args.password)
            store.set_password(args.account, password)
            print(f"已更新密码：{args.account.strip()}")

        elif args.command == "set-admin":
            store.set_admin(args.account, not args.off)
            print(f"已{'取消' if args.off else '设置'}管理员：{args.account.strip()}")

        elif args.command == "delete":
            store.delete_user(args.account)
            print(f"已删除账号：{args.account.strip()}")

        elif args.command == "issue-token":
            ttl_hours = (
                args.ttl_hours if args.ttl_hours is not None else cfg.token_ttl_hours
            )
            issued = store.issue_token(args.account, int(ttl_hours * 3600))
            expires = (
                f"{issued.expires_at}（有效期 {issued.expires_in} 秒）"
                if issued.expires_at
                else "永不过期"
            )
            print(f"已签发 MCP 认证 token（账号：{args.account.strip()}）：")
            print(issued.token)
            print(f"过期时间：{expires}")
            print("该账号原有 token 已作废（签发即更换）；需要更换时重新执行本命令。")
            print(
                "用途：MCP 客户端请求头 Authorization: Bearer <token>，"
                "用于连接本 MCP 服务。"
            )
            print(
                "      不是禅道 API 的 Token；禅道 Token 由服务内部用库中"
                "该账号的密码登录禅道换取。"
            )

        elif args.command == "revoke-token":
            count = store.revoke_account_tokens(args.account)
            print(f"已吊销 {count} 个 MCP 认证 token（账号：{args.account.strip()}）")

        elif args.command == "set-owner":
            store.set_owner(args.account, args.owner)
            print(f"已设置归属人：{args.account.strip()} -> {args.owner.strip()}")

        else:
            users = store.list_users()

            if not users:
                print("凭据库为空")

            for user in users:
                print(
                    f"{user.account}\t"
                    f"归属人={user.owner or '未填写'}\t"
                    f"管理员={'是' if user.is_admin else '否'}\t"
                    f"更新时间={user.updated_at}"
                )

    except UserStoreError as exc:
        print(f"操作失败：{exc}", file=sys.stderr)
        return 1

    print(f"凭据库：{store.db_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
