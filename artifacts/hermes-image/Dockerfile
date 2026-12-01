FROM python:3.12-slim

ARG HERMES_VERSION=v2026.4.23
ARG IMAGE_VERSION=v0.9.0
ARG PIP_INDEX_URL=""
ARG PIP_TRUSTED_HOST=""
ARG APT_MIRROR=""

ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST} \
    HERMES_HOME=/root/.hermes

RUN if [ -n "$APT_MIRROR" ]; then \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; \
    fi && \
    apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl git procps && \
    rm -rf /var/lib/apt/lists/*

COPY bridges/hermes/ /tmp/hermes-staffos-bridge/
COPY artifacts/hermes-image/python-constraints.txt /opt/hermes/python-constraints.txt

RUN git clone --depth 1 --branch "${HERMES_VERSION}" https://github.com/NousResearch/hermes-agent.git /tmp/hermes-agent && \
    pip install --no-cache-dir --constraint /opt/hermes/python-constraints.txt "/tmp/hermes-agent[homeassistant,cron,messaging,dingtalk,feishu]" && \
    pip install --no-cache-dir --constraint /opt/hermes/python-constraints.txt /tmp/hermes-staffos-bridge && \
    rm -rf /tmp/hermes-agent /tmp/hermes-staffos-bridge

RUN mkdir -p /root/.hermes/{logs,skills,scripts,cron,sessions,memories}

COPY artifacts/hermes-image/docker-entrypoint.sh /opt/hermes/docker-entrypoint.sh
RUN chmod +x /opt/hermes/docker-entrypoint.sh

# 构建期自检（P1-E-4）：平台写进实例的密钥放在 .env.staffos，靠 entrypoint
# 并进进程环境；引擎侧取值走 custom provider 的 key_env -> os.getenv。任一端
# 没了，实例就会静默拿不到凭证——两边都在构建期钉住。
RUN grep -q ".env.staffos" /opt/hermes/docker-entrypoint.sh \
    && grep -q "key_env" /usr/local/lib/python3.12/site-packages/agent/auxiliary_client.py

RUN echo "${IMAGE_VERSION}" > /opt/hermes/.hermes-version

EXPOSE 8642
WORKDIR /root

ENTRYPOINT ["/opt/hermes/docker-entrypoint.sh"]
