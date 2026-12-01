FROM python:3.12-slim

ARG PIP_INDEX_URL=""
ARG PIP_TRUSTED_HOST=""
ARG APT_MIRROR=""

ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST} \
    UV_INDEX_URL=${PIP_INDEX_URL}

WORKDIR /app

RUN if [ -n "$APT_MIRROR" ]; then \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; \
    fi && \
    DOCKER_APT_HOST="${APT_MIRROR:+${APT_MIRROR}/docker-ce}" && \
    DOCKER_APT_HOST="${DOCKER_APT_HOST:-download.docker.com}" && \
    pip install --no-cache-dir uv && \
    apt-get update && \
    apt-get install -y --no-install-recommends curl ca-certificates gnupg && \
    install -m 0755 -d /etc/apt/keyrings && \
    curl -fsSL https://${DOCKER_APT_HOST}/linux/debian/gpg \
      | gpg --dearmor -o /etc/apt/keyrings/docker.gpg && \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
      https://${DOCKER_APT_HOST}/linux/debian \
      $(. /etc/os-release && echo $VERSION_CODENAME) stable" \
      > /etc/apt/sources.list.d/docker.list && \
    apt-get update && \
    apt-get install -y --no-install-recommends docker-ce-cli docker-compose-plugin && \
    rm -rf /var/lib/apt/lists/*

COPY services/backend/pyproject.toml services/backend/uv.lock ./
RUN uv sync --frozen --no-dev

COPY services/backend/ .
COPY services/backend/app/data/builtin_skills/ ./app/data/builtin_skills/

# 内置 embedding 模型的权重（bge-small-zh-v1.5 int8 ONNX，约 23MB）。不进版本库，
# 构建时从 ModelScope 拉并校验 sha256。
#
# --allow-offline：拉不到就放行。内置 embedding 会降级到哈希袋（词面匹配），检索
# 质量下降但服务照常起 —— 断网环境下不该因为一个可降级的增强项而构建不出镜像。
#
# 显式给 --target-dir：容器里的 /app 就是 backend 根目录，没有仓库那层
# services/backend/，脚本自己按相对路径推不出来。
COPY scripts/fetch_embedding_model.py /app/scripts/fetch_embedding_model.py
RUN python /app/scripts/fetch_embedding_model.py \
      --target-dir /app/app/data/embedding/bge-small-zh-v1.5 \
      --allow-offline
COPY plugins/channel-staffos/ ./channel-staffos/
COPY plugins/channel-dingtalk/ ./channel-dingtalk/

RUN mkdir -p /app/data

COPY services/backend/entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

ENV STAFFOS_ROOT=/app
ENV PYTHONUNBUFFERED=1
ARG APP_VERSION=dev
ENV APP_VERSION=$APP_VERSION
EXPOSE 8000
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["/bin/sh", "-c", ".venv/bin/alembic upgrade head && .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000"]
