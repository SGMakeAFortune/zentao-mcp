# 禅道 MCP 服务镜像
# 构建：docker build -t zentao-mcp .
# 运行：docker compose up -d（推荐，自动注入 .env）

FROM python:3.14-slim

# 从官方 uv 镜像复制 uv 二进制，按 uv.lock 锁定版本安装依赖
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

# 先只复制依赖清单，利用构建缓存（源码变动不重装依赖）
COPY pyproject.toml uv.lock README.md ./

# 仅安装第三方依赖，不安装项目本身（项目无 [build-system]，按虚拟项目处理）
RUN uv sync --frozen --no-install-project --no-dev

# 再复制源码（含 zentao-openapi.json，spec_path 按包内相对路径解析）
COPY src ./src

# 依赖来自 /app/.venv；源码通过 PYTHONPATH 以包形式导入，
# 保证 python -m zentao_mcp 的相对导入可用
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app/src

# 认证依赖 HTTP Authorization 头，仅支持 http 传输（server.py 会拒绝 stdio）
CMD ["python", "-m", "zentao_mcp", "--transport", "http"]